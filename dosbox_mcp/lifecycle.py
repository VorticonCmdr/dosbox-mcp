# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

"""Spawn and manage a dosbox instance owned by this bridge.

Security posture (design doc, self-audit 2026-07-17):
- The binary path comes from the human-authored config only; nothing
  here accepts a path from tool arguments.
- Spawn success is an authenticated attach with a token this manager
  generates itself and hands to the child via DOSBOX_API_TOKEN - a port
  squatter cannot pass that check.
- The child is held as a Popen handle, never a raw PID, so stop() is
  immune to PID reuse.
- The token never appears on a command line; it travels via the child's
  environment only, never a file or an argv element.
"""

import logging
import os
import secrets
import shutil
import subprocess  # nosec B404 - spawning the engine is this module's purpose
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

from .config import Config, engine_config_dir

log = logging.getLogger(__name__)

_TRUNCATION_MARK = "..."
_STOP_GRACE_SECONDS = 5.0
_POLL_INTERVAL = 0.05
# Hosts a spawned instance answers on: it always binds 127.0.0.1
# (build_argv never sets a bind address), and these all reach it.
_SPAWN_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class LifecycleError(Exception):
    pass


class SpawnError(LifecycleError):
    pass


class AlreadyExited(LifecycleError):
    """stop() found the managed child already gone (it exited on its
    own) and only released what it left behind."""


class RingLog:
    """Bounded line buffer for child output: capped per line, in line
    count, and in total bytes, so a chatty guest cannot grow memory."""

    def __init__(self, max_lines: int = 200, max_line_bytes: int = 2048,
                 max_total_bytes: int = 131072):
        if max_lines < 1 or max_line_bytes < 1 or max_total_bytes < 1:
            raise ValueError("RingLog caps must be positive")
        self._max_line_bytes = max_line_bytes
        self._max_total_bytes = max_total_bytes
        self._lines: deque[str] = deque(maxlen=max_lines)
        self._total = 0
        self._lock = threading.Lock()

    def append(self, line: str) -> None:
        data = line.encode("utf-8")
        if len(data) > self._max_line_bytes:
            line = (data[: self._max_line_bytes].decode("utf-8", errors="ignore")
                    + _TRUNCATION_MARK)
        with self._lock:
            if len(self._lines) == self._lines.maxlen:
                self._total -= len(self._lines[0].encode("utf-8"))
            self._lines.append(line)
            self._total += len(line.encode("utf-8"))
            while self._total > self._max_total_bytes and len(self._lines) > 1:
                self._total -= len(self._lines.popleft().encode("utf-8"))

    def tail(self, n: int | None = None) -> list[str]:
        with self._lock:
            lines = list(self._lines)
        return lines if n is None else lines[-n:]


class InstanceManager:
    """Lifecycle of at most one engine instance spawned by this bridge.

    `attach` is injected (a callable (base_url, token) -> info dict that
    performs the authenticated probe) so the process handling stays
    testable without a network.

    `reload` is an optional callable () -> Config. When given, `start`
    calls it before every spawn and copies the spawn-relevant settings
    onto the shared config object, so edits to the config file
    (bridge_setup, or a human editing binary/mount policy) take effect
    at the next bridge_start instead of only after the MCP server
    restarts.
    """

    # Settings that shape a spawn and are safe to pick up at runtime.
    # `mode` is excluded on purpose: it decides which tools are
    # registered, which is fixed for the server's lifetime. `token` and
    # `token_file` are excluded because a spawn generates its own token.
    RELOADED_FIELDS = (
        "binary", "port", "base_url", "headless", "mute", "protocol",
        "mount_allowed_bases", "mount_allowed_image_roots",
        "webserver_require_auth",
    )

    def __init__(self, config: Config, attach, reload=None):
        self._config = config
        self._attach = attach
        self._reload = reload
        self._proc: subprocess.Popen | None = None
        self._state_dir: Path | None = None
        self._ring: RingLog | None = None
        self._readers: list[threading.Thread] = []
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def pid(self) -> int | None:
        # Only a live child's pid is reported: bridge_status shows
        # running and pid side by side, and once the child has exited
        # (crash, guest-side dosbox_shutdown) its number is free for the
        # OS to hand to an unrelated process.
        return self._proc.pid if self.running else None

    def build_argv(self) -> list[str]:
        if self._config.binary is None:
            raise LifecycleError(
                "no binary configured - set `binary` in the config file "
                "(human-edited; it is deliberately not settable via tools)"
            )
        return [
            str(self._config.binary),
            # Ignore whatever primary/local config the operator's own
            # dosbox-automation setup has: a spawned instance is fully
            # specified by the --set overrides below, plus whatever
            # _write_policy_config() placed at the resolved config-dir
            # path (get_or_create_config_dir(), src/misc/cross.cpp).
            # These flags gate the Setup/Property system's own config
            # bootstrap, not the mount-policy loader - WEBSERVER_Init()
            # reads the primary config's [webserver] section for
            # mount_allowed_bases/mount_allowed_image_roots
            # unconditionally, regardless of --noprimaryconf.
            "--noprimaryconf",
            "--nolocalconf",
            "--set", "webserver_enabled=true",
            "--set", f"webserver_port={self._config.port}",
            *self._auth_args(),
        ]

    def _auth_args(self) -> list[str]:
        """--set webserver_require_auth=false, only when the human-edited
        config opted out (default stays the engine's own true - no flag
        needed then, so the common case leaves argv unchanged).

        The engine refuses to honor require_auth=false unless bound to a
        loopback address with webserver_allow_remote=false
        (src/webserver/webserver.cpp). Nothing here ever sets
        webserver_bind_address or webserver_allow_remote - there is no
        config key for either - so a spawned instance always satisfies
        that guard and this is safe to pass unconditionally when
        configured. It is still an unauthenticated webserver on
        127.0.0.1: any other process on the machine can reach it too.
        """
        if self._config.webserver_require_auth:
            return []
        return ["--set", "webserver_require_auth=false"]

    def _write_policy_config(self, state_dir: Path) -> None:
        """Write a primary config the engine reads regardless of
        --noprimaryconf/--nolocalconf: WEBSERVER_Init() unconditionally
        calls InitPolicyConfig(get_primary_config_path())
        (src/webserver/webserver.cpp) - a separate, bespoke parser from
        the Setup/Property system those flags actually gate. start()
        below points both HOME and XDG_CONFIG_HOME at state_dir, so
        engine_config_dir(state_dir) is exactly where the engine will
        look. Writes nothing when neither list is configured, matching
        the engine's own out-of-the-box (deny-all) policy."""
        lines = []
        if self._config.mount_allowed_bases:
            bases = ";".join(str(p) for p in self._config.mount_allowed_bases)
            lines.append(f"mount_allowed_bases = {bases}")
        if self._config.mount_allowed_image_roots:
            roots = ";".join(str(p) for p in self._config.mount_allowed_image_roots)
            lines.append(f"mount_allowed_image_roots = {roots}")
        if not lines:
            return
        config_dir = engine_config_dir(state_dir)
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "dosbox-automation.conf").write_text(
            "[webserver]\n" + "\n".join(lines) + "\n", encoding="utf-8"
        )

    def _check_attach_target(self) -> None:
        """Refuse to spawn when base_url (the attach target) is not the
        address the child will listen on. The child always gets plain
        http on 127.0.0.1:`port`, but DOSBOX_API_URL overrides base_url
        independently of `port` - a mismatch would spawn a child and
        then retry the attach against the wrong address until the
        deadline, with nothing in the error pointing at the cause."""
        url = self._config.base_url
        parsed = urlparse(url)
        try:
            port = parsed.port or (80 if parsed.scheme == "http" else None)
        except ValueError:
            port = None
        if (parsed.scheme == "http" and parsed.hostname in _SPAWN_HOSTS
                and port == self._config.port
                and parsed.path.rstrip("/") == ""):
            return
        raise LifecycleError(
            f"attach URL {url} does not match the spawn target "
            f"http://127.0.0.1:{self._config.port} (config `port` "
            f"{self._config.port}) - a spawned instance only listens "
            f"there. Unset DOSBOX_API_URL, or make it match `port`."
        )

    def _reload_config(self) -> None:
        """Re-read the config file and update the shared config object
        in place (it is the same object the connection reads base_url
        from, so a changed port is followed by the attach too)."""
        if self._reload is None:
            return
        try:
            fresh = self._reload()
        except ValueError as e:
            raise LifecycleError(f"cannot reload config: {e}") from e
        for name in self.RELOADED_FIELDS:
            setattr(self._config, name, getattr(fresh, name))

    def start(self, deadline_seconds: float = 30.0) -> dict:
        """Spawn the configured binary and complete an authenticated
        attach with a token generated up front and handed to the child
        via DOSBOX_API_TOKEN. Returns the /info payload."""
        with self._lock:
            if self.running:
                raise LifecycleError(
                    f"an instance is already managed (pid {self.pid}) - "
                    "stop it before starting another"
                )
            # A previous child that exited on its own still holds its
            # pipes, reader threads and state dir; release them before
            # the fields below are overwritten, or the old state dir
            # would leak for the rest of the bridge's lifetime.
            self._reap_exited()
            self._reload_config()
            argv = self.build_argv()
            # After the reload: base_url and port both come fresh from
            # it, and DOSBOX_API_URL may disagree with a just-changed port.
            self._check_attach_target()

            self._state_dir = Path(tempfile.mkdtemp(prefix="dosbox-mcp-"))
            try:
                self._write_policy_config(self._state_dir)
            except OSError as e:
                self._cleanup()
                raise SpawnError(
                    f"cannot write mount policy config for the spawned "
                    f"instance: {e}"
                ) from e
            token = secrets.token_hex(32)
            env = dict(os.environ)
            # HOME redirects the engine's config dir on POSIX,
            # XDG_CONFIG_HOME does it on Windows too
            # (get_or_create_config_dir() in src/misc/cross.cpp). Neither
            # is actually read for configuration given --noprimaryconf
            # --nolocalconf above; both are still set so a spawned
            # instance never touches the operator's real home directory
            # for the other paths it resolves outside config (mapper
            # file, save states).
            env["HOME"] = str(self._state_dir)
            env["XDG_CONFIG_HOME"] = str(self._state_dir)
            # A launcher-supplied token via env var (webserver.cpp
            # "channel A"): nothing here needs to read a file back from
            # the child or scrape its log output for one.
            env["DOSBOX_API_TOKEN"] = token
            if self._config.headless:
                # The engine has no dedicated headless flag; SDL's dummy
                # video driver is the portable way to run windowless.
                # Verified against a real build: SDL3's "offscreen"
                # driver, which dosbox-automation's own integration
                # harness uses on Linux, aborts on macOS
                # (SDL_CreateRenderer fails to get a GL context with no
                # real display) - "dummy" is the one that actually
                # starts here.
                env["SDL_VIDEODRIVER"] = "dummy"
            if self._config.mute:
                # Same idiom as headless, one layer down: SDL's dummy
                # audio driver takes no real device, so nothing is heard
                # and no OS audio subsystem is touched - the mixer still
                # runs (this is not the engine's own [mixer] nosound,
                # which keeps a real device open and just discards what
                # it writes). dosbox-automation's own integration harness
                # already pairs SDL_VIDEODRIVER=dummy with
                # SDL_AUDIODRIVER=dummy this same way for every headless
                # test instance it spawns.
                env["SDL_AUDIODRIVER"] = "dummy"

            self._ring = RingLog()
            try:
                self._proc = subprocess.Popen(  # nosec B603 - argv list, binary from human-authored config only
                    argv,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except OSError as e:
                self._cleanup()
                raise SpawnError(f"cannot spawn {argv[0]}: {e}") from e
            self._readers = [
                self._start_reader(self._proc.stdout),
                self._start_reader(self._proc.stderr),
            ]
            # The lock is released for the attach (it can take up to
            # deadline_seconds), so a concurrent stop()/shutdown() may
            # tear this child down meanwhile. Everything below works on
            # this local handle and checks it is still the managed one,
            # rather than re-reading self._proc.
            proc = self._proc

        try:
            return self._attach_with_retry(proc, token, deadline_seconds)
        except SpawnError:
            raise
        except Exception as e:
            self._abandon(proc)
            raise SpawnError(
                f"spawned pid did not pass the authenticated attach: {e}. "
                f"Engine output:\n{self._stderr_tail()}"
            ) from e

    def stop(self) -> None:
        with self._lock:
            if self._proc is None:
                raise LifecycleError(
                    "no managed instance to stop - this bridge only stops "
                    "what it spawned, never an instance it merely attached to"
                )
            pid = self._proc.pid
            code = self._reap_exited()
            if code is not None:
                # Still an error, not a quiet success: bridge_stop would
                # otherwise report "managed instance stopped" for a
                # child this call never stopped. The leftovers are
                # released either way, so a retry is not needed.
                raise AlreadyExited(
                    f"the managed instance (pid {pid}) had already exited "
                    f"on its own (code {code}) - released what it left "
                    "behind; bridge_logs still shows its output"
                )
            self._terminate_child()
            self._cleanup()

    def shutdown(self) -> None:
        """Best-effort teardown for bridge exit: stop the child this
        bridge spawned (if any, alive or not) and remove its state dir.
        Never raises and is idempotent - it runs from finally blocks,
        atexit and a signal handler, possibly more than once.

        Only ever touches self._proc, which is set solely by start():
        an instance this bridge merely attached to is never stopped.
        """
        # Bounded wait for the lock: a concurrent stop() may hold it for
        # the terminate-then-kill grace. Past that, proceed anyway -
        # leaving the child running at exit is worse than racing a
        # stop() that is itself stuck.
        acquired = self._lock.acquire(timeout=_STOP_GRACE_SECONDS + 2.0)
        try:
            self._terminate_child()
            self._cleanup()
        except Exception:  # noqa: BLE001 - best-effort at exit
            log.exception("shutting down the managed instance failed")
        finally:
            if acquired:
                self._lock.release()

    def logs(self, n: int | None = None) -> list[str]:
        if self._ring is None:
            raise LifecycleError(
                "no output captured - logs cover only an instance this "
                "bridge spawned"
            )
        return self._ring.tail(n)

    def _start_reader(self, pipe) -> threading.Thread:
        def drain():
            for line in pipe:
                self._ring.append(line.rstrip("\n"))
        thread = threading.Thread(target=drain, daemon=True)
        thread.start()
        return thread

    def _attach_with_retry(self, proc: subprocess.Popen, token: str,
                           deadline_seconds: float) -> dict:
        """Retry the authenticated attach until it succeeds or
        `deadline_seconds` elapses: the child needs a moment after
        spawning before its listener is up, and there is no separate
        readiness signal to wait on."""
        deadline = time.monotonic() + deadline_seconds
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if self._proc is not proc:
                # stop()/shutdown() ran while the lock was released;
                # they already terminated and cleaned up this child.
                raise SpawnError(
                    "the spawned instance was stopped while it was still "
                    "starting - nothing is running now"
                )
            if proc.poll() is not None:
                code = proc.returncode
                self._abandon(proc)
                raise SpawnError(
                    f"engine exited during startup (code {code}). "
                    f"Engine output:\n{self._stderr_tail()}"
                )
            try:
                return self._attach(self._config.base_url, token)
            except Exception as e:  # noqa: BLE001
                # Broad on purpose: `attach` raises NotConnected for both
                # "not listening yet" (expected, retry) and "answered but
                # rejected the token" (should not happen - we generated
                # it - but is not worth a special case here). Either way
                # the deadline below is the actual bound.
                last_error = e
                time.sleep(_POLL_INTERVAL)
        self._abandon(proc)
        raise SpawnError(
            f"engine did not accept the authenticated attach within "
            f"{deadline_seconds:.1f}s ({last_error}). "
            f"Engine output:\n{self._stderr_tail()}"
        )

    def _stderr_tail(self) -> str:
        # Give the reader threads a beat to drain the pipes after exit.
        for thread in self._readers:
            thread.join(timeout=1.0)
        return "\n".join(self._ring.tail(20)) if self._ring else ""

    def _abandon(self, proc: subprocess.Popen) -> None:
        """Tear down a child whose start failed - unless a concurrent
        stop()/shutdown() already did (and maybe a newer start() since
        replaced it), in which case there is nothing of ours left."""
        with self._lock:
            if self._proc is not proc:
                return
            self._terminate_child()
            self._cleanup()

    def _reap_exited(self) -> int | None:
        """Caller holds the lock. If the managed child has exited by
        itself, release its pipes, reader threads and state dir and
        return its exit code; otherwise do nothing and return None.
        The RingLog is kept on purpose: its output is how an operator
        finds out why the child died, so bridge_logs serves it until
        the next start() replaces it."""
        proc = self._proc
        if proc is None or proc.poll() is None:
            return None
        self._cleanup()
        return proc.returncode

    def _terminate_child(self) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=_STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            log.warning("child %d ignored terminate, killing", proc.pid)
            proc.kill()
            proc.wait()

    def _cleanup(self) -> None:
        for thread in self._readers:
            thread.join(timeout=1.0)
        self._readers = []
        if self._proc is not None:
            for pipe in (self._proc.stdout, self._proc.stderr):
                if pipe is not None:
                    pipe.close()
        self._proc = None
        if self._state_dir is not None:
            shutil.rmtree(self._state_dir, ignore_errors=True)
            self._state_dir = None
