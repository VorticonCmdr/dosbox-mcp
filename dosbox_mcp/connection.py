# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import logging
import threading

import httpx
import mcp.types as types

from .client import DosboxClient, DosboxError
from .config import Config, default_token_path, read_token
from .protocol import IncompatiblePeer, effective_version

log = logging.getLogger(__name__)

HELLO_PATH = "/api/v1/hello"
INFO_PATH = "/api/v1/dosbox/info"


class Connection:
    """Lazy connector to a running dosbox instance.

    Starts disconnected. On the first tool call (or an explicit
    bridge_connect), reads the token, probes the instance, and
    negotiates the effective protocol version. Reconnects automatically
    if the instance restarts (new token) or comes back after going away.

    `transport` is an httpx transport injection point so tests never
    touch the network.
    """

    def __init__(self, config: Config, transport=None):
        self._config = config
        self._transport = transport
        self._client: DosboxClient | None = None
        self._features: dict = {}
        self._capabilities: dict = {}
        self._engine_info: dict = {}
        self._effective: tuple[int, int] | None = None
        # Identifies the engine process behind the last successful
        # attach (None against an engine that predates 3.6, or before
        # the first attach). Used to tell a genuinely stale token apart
        # from the token now belonging to a different process - see
        # EngineRestarted.
        self._instance_id: str | None = None
        # 3.7 (anyio.to_thread.run_sync) means concurrent tool calls
        # genuinely run in parallel OS threads now, not just nominally
        # concurrent asyncio tasks serialized by a blocking call. Two
        # threads hitting a 401 at once must not each run their own
        # detach()/reconnect independently: the second one would read
        # _instance_id as None (the first already cleared it) and
        # compare it against the reconnected id, raising a spurious
        # EngineRestarted for an engine that never restarted. _lock
        # guards state transitions only - never the request itself, so
        # a slow call still can't stall an unrelated one.
        self._lock = threading.Lock()
        self._generation = 0

    @property
    def config(self) -> Config:
        return self._config

    @property
    def connected(self) -> bool:
        return self._client is not None

    @property
    def base_url(self) -> str:
        return self._config.base_url

    @property
    def features(self) -> dict:
        return self._features

    @property
    def capabilities(self) -> dict:
        """{group: {state, reason, limits}} from an engine new enough to
        send it (1.2+); {} against an older engine, in which case guard()
        falls back to the plain features boolean."""
        return self._capabilities

    @property
    def engine_info(self) -> dict:
        return self._engine_info

    @property
    def effective_protocol(self) -> str | None:
        if self._effective is None:
            return None
        return f"{self._effective[0]}.{self._effective[1]}"

    def status(self) -> dict:
        """Connection state for bridge_status. Reports token presence,
        never the token value (design rule: tokens stay out of
        transcripts)."""
        token = self._config.token or read_token(self._config.token_file)
        return {
            "connected": self.connected,
            "base_url": self.base_url,
            "engine_name": self._engine_info.get("name"),
            "engine_version": self._engine_info.get("version"),
            "instance_id": self._instance_id,
            "protocol": self.effective_protocol,
            "features": dict(self._features),
            "capabilities": dict(self._capabilities),
            "token": "present" if token else "absent",
        }

    def probe_hello(self) -> tuple[bool, dict | None]:
        """Unauthenticated hello probe: (something listens, hello payload
        or None when the engine predates the route)."""
        try:
            with httpx.Client(transport=self._transport, timeout=5.0) as probe:
                resp = probe.get(self._config.base_url.rstrip("/") + HELLO_PATH)
        except httpx.HTTPError:
            return False, None
        if resp.status_code == 200:
            try:
                return True, resp.json()
            except ValueError:
                return True, None
        return True, None

    def _no_token_message(self) -> str:
        looked_in = (
            "looked in DOSBOX_API_TOKEN and "
            f"{self._config.token_file or default_token_path()}"
        )
        listening, hello = self.probe_hello()
        if hello is not None:
            return (
                f"Instance found at {self.base_url} "
                f"(version {hello.get('version', '?')}, "
                f"protocol {hello.get('mcp_protocol', '?')}) "
                f"but no usable token - {looked_in}."
            )
        if listening:
            return (
                f"Something answers at {self.base_url} but no usable "
                f"token - {looked_in}."
            )
        return f"No API token available and nothing answers at {self.base_url} - is dosbox running?"

    def _tokenless_allowed(self) -> bool:
        """With no token anywhere, still try an unauthenticated attach when
        the human-edited config sets webserver_require_auth=false and the
        target is loopback - the only bind the engine honors that setting
        on. This covers an instance started outside bridge_start (no token
        file is ever written for it)."""
        if self._config.webserver_require_auth:
            return False
        host = httpx.URL(self._config.base_url).host
        return host in ("127.0.0.1", "localhost", "::1")

    def _probe(self, token: str | None):
        """Authenticate against /info with exactly `token` and negotiate
        the protocol. Returns (client, info, effective) without touching
        any connection state; the caller installs it. On failure the
        probe client is closed (it used to leak) and the error is
        re-raised: DosboxError for an HTTP refusal (so the caller can
        decide what a 401 means), NotConnected for everything else."""
        client = DosboxClient(self._config.base_url, token,
                              transport=self._transport)
        try:
            try:
                info = client.get(INFO_PATH)
            except ValueError as e:
                # A 200 labelled application/json whose body does not
                # parse (JSONDecodeError is a ValueError). Caught here,
                # not by the generic ValueError clause below, so the
                # message names the real problem instead of a bare
                # "Expecting value: line 1 column 1".
                raise NotConnected(
                    self._not_an_engine(f"a body that is not valid JSON ({e})")
                ) from None
            if not isinstance(info, dict):
                # Something other than the engine holds the port and
                # answers 200 on this route (a web server's HTML page,
                # a JSON list, ...). DosboxClient hands back bytes for
                # non-JSON content types and whatever resp.json() yields
                # otherwise; without this check info.get() below raised
                # a raw AttributeError straight past guard().
                what = ("non-JSON content" if isinstance(info, bytes)
                        else f"a JSON {type(info).__name__}")
                raise NotConnected(self._not_an_engine(what))
            effective = effective_version(info, pin=self._config.protocol)
        except httpx.TransportError as e:
            client.close()
            raise NotConnected(
                f"Cannot reach dosbox at {self._config.base_url}: {e}"
            ) from None
        except (IncompatiblePeer, ValueError) as e:
            client.close()
            raise NotConnected(str(e)) from e
        except BaseException:
            # Also covers the NotConnected raised above for a body that
            # is not a JSON object.
            client.close()
            raise
        return client, info, effective

    def _not_an_engine(self, what: str) -> str:
        return (
            f"the server at {self._config.base_url} answered {INFO_PATH} "
            f"with {what} instead of a JSON object - it does not look like "
            "a dosbox-automation engine (is another program using the port?)"
        )

    def _install(self, client, info, effective):
        """Make a probed client the live connection. Caller holds _lock."""
        self._client = client
        self._engine_info = info
        self._features = info.get("features", {})
        self._capabilities = info.get("capabilities", {})
        self._effective = effective
        self._instance_id = info.get("instance_id")
        self._generation += 1
        log.info("attached to %s (%s, protocol %s)", self._config.base_url,
                 info.get("version", "?"), self.effective_protocol)

    def _try_connect(self):
        """Attach with whatever token the normal lookup yields. Caller
        holds _lock."""
        token = self._config.token or read_token(self._config.token_file)
        if token is None and not self._tokenless_allowed():
            raise NotConnected(self._no_token_message())

        try:
            client, info, effective = self._probe(token)
        except DosboxError as e:
            if e.status == 401 and token is None:
                # Tokenless attach was allowed by config but this engine
                # still checks auth: report it like any missing token.
                raise NotConnected(
                    self._no_token_message()
                    + " (webserver_require_auth=false is set, but this"
                    " instance still requires a token)"
                ) from None
            if e.status == 401 and self._config.token:
                # A remembered token (e.g. from a stopped spawned
                # instance) went stale: drop it and retry once via the
                # normal token lookup.
                self._config.token = None
                return self._try_connect()
            raise NotConnected(
                f"attach to {self._config.base_url} failed: {e.message}"
            ) from e
        self._install(client, info, effective)

    def attach_exact(self, token: str) -> dict:
        """bridge_start's spawn-identity check: drop any current
        connection and attach with exactly `token`, never falling back
        to config.token, the token file or DOSBOX_API_TOKEN. Success is
        meant to prove the answering process is the child that was
        handed this token; _try_connect's stale-token fallback would
        instead let a pre-existing instance already holding the port
        (whose token file is readable) pass as the spawn.

        config.token is only set to `token` once the attach succeeds:
        a spawn token the child never accepted must not be left behind
        to shadow the real token file for later ordinary attaches.

        With webserver_require_auth=false the engine accepts any token,
        so there this proves nothing about identity - inherent to that
        opt-out, not something a token check can fix."""
        with self._lock:
            old = self._detach_locked()
            try:
                try:
                    client, info, effective = self._probe(token)
                except DosboxError as e:
                    if e.status == 401:
                        raise NotConnected(
                            f"the instance at {self._config.base_url} "
                            "rejected the spawn token - it is not the "
                            "process bridge_start launched (another "
                            "instance may hold the port)"
                        ) from None
                    raise NotConnected(
                        f"attach to {self._config.base_url} failed: {e.message}"
                    ) from e
                self._install(client, info, effective)
                self._config.token = token
                return info
            finally:
                if old is not None:
                    old.close()

    def ensure_connected(self):
        if self._client is not None:
            return
        with self._lock:
            # Double-checked: another thread may have connected while
            # this one was waiting for the lock.
            if self._client is None:
                self._try_connect()

    def _snapshot(self):
        """Connect if needed and return a consistent (client,
        instance_id, generation) triple read under the lock. call() uses
        this local client for the whole request instead of re-reading
        self._client, which another thread may set to None (detach) or
        replace (reconnect) at any moment."""
        with self._lock:
            if self._client is None:
                self._try_connect()
            return self._client, self._instance_id, self._generation

    def _detach_locked(self):
        """Clear connection state; caller holds _lock. Returns the old
        client for the caller to close *after* releasing the lock -
        close() is cheap, but there is no reason to hold the lock for it."""
        old = self._client
        self._client = None
        self._features = {}
        self._capabilities = {}
        self._engine_info = {}
        self._effective = None
        self._instance_id = None
        if old is not None:
            log.info("detached from dosbox")
        return old

    def detach(self):
        with self._lock:
            old = self._detach_locked()
        if old is not None:
            # Another thread may be mid-request on this client. Closing
            # it under them is fine: call() recognises that its client is
            # no longer the current one and reports NotConnected instead
            # of whatever httpx raises (ReadError, or RuntimeError for a
            # request started on an already-closed client).
            old.close()

    def _detach_if_current(self, client) -> bool:
        """Detach only if `client` is still the live connection. A thread
        whose own request failed must not tear down a newer connection
        another thread already established. Returns whether it did."""
        with self._lock:
            if self._client is not client:
                return False
            old = self._detach_locked()
        old.close()
        return True

    def _invoke(self, client, method, path, kwargs):
        """One request on `client`, with transport failures sorted into
        what they actually mean. DosboxError (an HTTP-level refusal) is
        left for the caller."""
        try:
            return getattr(client, method)(path, **kwargs)
        except DosboxError:
            raise
        except (httpx.TransportError, RuntimeError) as e:
            if self._client is not client:
                # Lost a race: another thread detached or reconnected
                # while this request was in flight (or before it was
                # sent - httpx raises RuntimeError for a request on a
                # closed client). Not this call's failure to act on.
                raise NotConnected(
                    "the connection was closed or replaced by a concurrent "
                    "operation (bridge_connect/bridge_disconnect/reconnect) "
                    "during the call - it is unknown whether the engine "
                    f"applied it; retry if safe ({type(e).__name__})"
                ) from e
            if isinstance(e, httpx.ConnectTimeout):
                # Could not even open a connection: treated as gone,
                # like ConnectError below. Checked before
                # TimeoutException, which it subclasses.
                pass
            elif isinstance(e, httpx.TimeoutException):
                # Read/write/pool timeout on an established connection:
                # the engine is slow (paused, long wait_for), not gone.
                # Dropping the shared client here used to close it under
                # every other in-flight call. Not retried: the request
                # may be mutating and may already have been applied.
                raise CallTimedOut(
                    f"{method.upper()} {path} timed out ({type(e).__name__}) "
                    "- it is unknown whether the engine applied it; the "
                    "connection was kept. Check state before repeating a "
                    "mutating call."
                ) from e
            elif isinstance(e, httpx.LocalProtocolError):
                # The request itself was malformed client-side (e.g. an
                # illegal header value built from caller input) - the
                # engine never saw it and is fine.
                raise BadRequest(
                    f"{method.upper()} {path}: request could not be sent: {e}"
                ) from e
            elif isinstance(e, RuntimeError):
                raise
            self._detach_if_current(client)
            raise NotConnected(
                f"dosbox went away or stopped responding during the call: {e}"
            ) from e

    def call(self, method, path, **kwargs):
        """Execute an HTTP call, reconnecting once on a stale-token 401."""
        client, old_id, my_generation = self._snapshot()
        try:
            return self._invoke(client, method, path, kwargs)
        except DosboxError as e:
            if e.status != 401:
                raise
            with self._lock:
                # If another thread already reconnected on our
                # behalf (it hit the same 401 and got the lock
                # first), _generation has moved past what we
                # observed before the call - reuse its result
                # instead of detaching and reattaching again,
                # which is what produced a spurious EngineRestarted
                # under concurrent load: the second thread would
                # otherwise read _instance_id as None (the first
                # thread's detach() already cleared it) and compare
                # that against the freshly reconnected id. A plain
                # detach since then (client None) still needs an attach.
                old = None
                if self._generation == my_generation or self._client is None:
                    old = self._detach_locked()
                    try:
                        self._try_connect()
                    finally:
                        if old is not None:
                            old.close()
                client = self._client
                new_id = self._instance_id
            # Only "both None" is ambiguous (neither side supports
            # instance_id, so we genuinely cannot tell). Any other
            # change - including one side None and the other set,
            # which can only happen if the responding binary
            # changed - is a restart signal: the 401 was not a
            # stale token on the same process, it was a different
            # process behind the same URL. Replaying a mutating
            # request into a fresh guest session is worse than
            # surfacing the restart, so don't retry the call at all.
            if (old_id is not None or new_id is not None) \
                    and old_id != new_id:
                raise EngineRestarted(old_id, new_id) from e
            return self._invoke(client, method, path, kwargs)

    def get(self, path, **kwargs):
        return self.call("get", path, **kwargs)

    def post(self, path, **kwargs):
        return self.call("post", path, **kwargs)

    def post_text(self, path, text, **kwargs):
        return self.call("post_text", path, text=text, **kwargs)

    def put(self, path, **kwargs):
        return self.call("put", path, **kwargs)

    def delete(self, path, **kwargs):
        return self.call("delete", path, **kwargs)


class NotConnected(Exception):
    pass


class CallTimedOut(Exception):
    """A request on an established connection timed out (read, write or
    pool timeout). The connection is kept - a slow engine is not a gone
    one - and the request is not retried, because whether the engine
    applied it is unknown."""


class BadRequest(Exception):
    """The request could not be sent at all because it was malformed on
    the bridge side (httpx.LocalProtocolError, e.g. an illegal header
    value). The engine never saw it; the connection is unaffected."""


class EngineRestarted(Exception):
    """Raised instead of replaying a request when a mid-call 401 turns
    out to be a different engine process (a restart), not a stale
    token on the same one. Everything the old process held - freeze
    registry, loaded script, breakpoints, guest state - is gone; the
    caller must not assume the request it was making ran.

    Either id can be None: that means the engine on that side of the
    restart predates 3.6 and never sent instance_id at all - still a
    provable restart, since a running process's support for the field
    cannot change without the binary itself changing."""

    def __init__(self, old_instance_id: str | None, new_instance_id: str | None):
        super().__init__(
            f"engine restarted (was {old_instance_id or 'unknown, pre-3.6 engine'}, "
            f"now {new_instance_id or 'unknown, pre-3.6 engine'}) - "
            "the request was not retried"
        )
        self.old_instance_id = old_instance_id
        self.new_instance_id = new_instance_id


# error_code -> what to do about it, for codes whose engine message
# says what went wrong but not which tool gets the agent out of it.
_CODE_HINTS = {
    "unauthorized":
        "The token may be stale; bridge_connect will re-attach with a fresh one.",
    "not_connected":
        "Call bridge_status to check reachability, or bridge_start to spawn an instance.",
    "page_not_present":
        "The guest has paging on and has not mapped that range; nothing "
        "was read or written. Use an address the guest has mapped, or "
        "try again once it has touched the page.",
    "shutting_down":
        "The emulator is exiting. Check bridge_status, then bridge_start "
        "for a new instance.",
    "forbidden_host":
        "The engine did not accept the request's Host header. Point the "
        "bridge at 127.0.0.1 or localhost, without a proxy in between.",
    "forbidden_origin":
        "The engine refuses requests that carry a foreign Origin header. "
        "The bridge sends none, so something between it and the engine "
        "adds one - connect to the engine directly.",
    "forbidden_fetch_site":
        "The engine refuses cross-site browser requests. The bridge "
        "sends no Sec-Fetch-Site header, so something between it and "
        "the engine adds one - connect to the engine directly.",
    "breakpoint_limit":
        "Remove some with debug_breakpoint_delete (debug_breakpoint_list "
        "shows them).",
    "breakpoint_conflict":
        "debug_breakpoint_list shows the breakpoint already at that "
        "address; delete it with debug_breakpoint_delete first.",
    "watch_limit":
        "Remove some with debug_watch_delete (debug_watch_list shows them).",
    "watch_exists":
        "debug_watch_list shows it; debug_watch_delete it first to rename it.",
    "mcb_chain_corrupt":
        "dos_memory_map shows where the chain stops. Nothing was "
        "allocated; the guest has to repair or restart before CONV/UMA "
        "allocations work again.",
    "umb_unavailable":
        "Use area CONV or XMS instead.",
    "owner_changed":
        "The guest changed or freed that block itself; it is off the "
        "mem_allocations list now and needs no mem_free.",
    "virtual_drive":
        "Pick another drive letter; drive_list shows which are free.",
    "unmount_refused":
        "drive_list shows what is mounted there. Use another letter.",
    "unsupported_image_type":
        "drive_swap takes floppy and hard disk images only, not CD-ROM "
        "images.",
    "unknown_geometry":
        "The image needs a boot signature in its first sector and a "
        "size that is a whole number of cylinders (16 heads, 63 sectors "
        "per track).",
    "selector_rejected":
        "The register is unchanged. In protected mode a segment "
        "register only takes a selector the guest's own MOV could "
        "load; cpu_read_registers shows the selectors in use now.",
    "cs_write_unsupported":
        "CS cannot be written while the guest is in protected mode. "
        "To run code elsewhere use debug_run_to or debug_call.",
    "path_too_long":
        "Mount a directory with a shorter resolved path (at most 511 "
        "bytes), for example a parent closer to the root of an allowed "
        "base; mount_status lists the bases.",
    "outside_whitelist":
        "mount_status lists the allowed roots. Pass a canonical path "
        "under one of them: a symlinked alias of a root does not count.",
    "invalid_drive_letter":
        "'drive' is a single letter A-Z, optionally followed by a colon.",
    "event_queue_full":
        "Nothing was sent and nothing is held. The emulator's event "
        "queue drains by itself; send the same call again shortly.",
    "too_many_waiters":
        "Four waits are blocked already. Let one of them return (or "
        "time out) before starting another.",
    "insufficient_scope":
        "The engine's webserver_token_scopes setting does not grant "
        "this call. wait_for also needs the scope of what it waits on "
        "(media for text/screen_change, input for replay_done, debug "
        "for stopped, script for script_done), and batch_execute needs "
        "read for any op that returns data. Only the operator can "
        "change the setting.",
}


def _hint_for(code: str | None, retryable: bool) -> str | None:
    """A short, actionable suggestion for the agent - only for cases
    where the message text alone does not already make the remedy
    obvious (a retryable engine message like bridge_timeout's already
    says "the emulator may be paused" itself)."""
    hint = _CODE_HINTS.get(code)
    if hint:
        return hint
    if retryable:
        return "This may be transient - the same call can succeed on retry."
    return None


def to_error_result(message: str, *, tool: str | None = None,
                    route: str | None = None, code: str | None = None,
                    retryable: bool = False,
                    retry_after: str | None = None) -> types.CallToolResult:
    """Build a CallToolResult(isError=True). This is the only way to get
    isError set at all: the MCP SDK's call_tool wrapper hardcodes
    isError=False for any handler return value that is not already a
    CallToolResult (see mcp.server.lowlevel.server.Server.call_tool).
    That passthrough needs mcp>=1.19 (pyproject.toml's floor) - below
    it, call_tool has no CallToolResult special case, and pydantic's
    own BaseModel.__iter__ makes one look like an iterable of
    (field_name, value) tuples instead, which the wrapper then tries to
    rebuild into content blocks and fails with a wall of validation
    errors instead of the clean message built here."""
    bits = [b for b in (tool, route) if b]
    prefix = f"[{' '.join(bits)}] " if bits else ""
    text = f"{prefix}{message}"
    if retry_after:
        # More specific than the generic retryable hint below, so it
        # replaces rather than joins it: "may be transient" is a much
        # weaker signal than an exact wait time from the server itself.
        text = f"{text} Retry after {retry_after}s."
        # The wait time says when, a hint for the code says what else
        # has to happen first.
        hint = _CODE_HINTS.get(code)
        if hint:
            text = f"{text} {hint}"
    else:
        hint = _hint_for(code, retryable)
        if hint:
            # Engine messages come with and without a full stop.
            if text and text[-1] not in ".!?":
                text += "."
            text = f"{text} {hint}"
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        isError=True,
    )


# Everything Connection.call() (and so get/post/...) can raise for a
# failure that is the engine's or the connection's, not a bridge bug.
# guard() maps these for every guarded tool; an unguarded handler that
# still talks to the engine (bridge_swagger) catches the same tuple and
# goes through call_error_result, so both report a failure identically.
CALL_ERRORS = (NotConnected, CallTimedOut, BadRequest, EngineRestarted,
               DosboxError)


def call_error_result(e: Exception, *, tool: str | None = None
                      ) -> types.CallToolResult:
    """The error result for one of CALL_ERRORS."""
    if isinstance(e, NotConnected):
        return to_error_result(str(e), tool=tool, code="not_connected")
    if isinstance(e, CallTimedOut):
        return to_error_result(str(e), tool=tool, code="timeout")
    if isinstance(e, BadRequest):
        return to_error_result(str(e), tool=tool, code="bad_request")
    if isinstance(e, EngineRestarted):
        return to_error_result(
            f"{e} - guest state (breakpoints, freezes, loaded "
            "script, recording) is gone; call bridge_status or "
            "dosbox_status before continuing.",
            tool=tool, code="engine_restarted",
        )
    if isinstance(e, DosboxError):
        return to_error_result(e.message, tool=tool, route=e.route,
                               code=e.code, retryable=e.retryable,
                               retry_after=e.retry_after)
    raise TypeError(f"not a call error: {e!r}") from e


def guard(connection: Connection, handler, feature=None, tool_name=None):
    """Wrap a tool handler with connection and feature checks. Failures
    return CallToolResult(isError=True): an agent must be able to tell
    a refusal from a success without parsing the text."""
    def guarded(args):
        try:
            connection.ensure_connected()
            if feature:
                cap = connection.capabilities.get(feature)
                if cap is not None:
                    # 1.2+ engine: the capability's own state is
                    # authoritative. 'degraded' still allows the call
                    # through (the group is at least partially usable,
                    # matching what features[feature] would already say);
                    # only 'off' refuses.
                    if cap.get("state") == "off":
                        reason = cap.get("reason") or "not enabled in the running instance"
                        return to_error_result(
                            f"Feature '{feature}' is off: {reason}",
                            tool=tool_name, code="feature_disabled",
                        )
                elif not connection.features.get(feature):
                    return to_error_result(
                        f"Feature '{feature}' is not enabled in the running instance.",
                        tool=tool_name, code="feature_disabled",
                    )
            return handler(args)
        except CALL_ERRORS as e:
            return call_error_result(e, tool=tool_name)
    return guarded
