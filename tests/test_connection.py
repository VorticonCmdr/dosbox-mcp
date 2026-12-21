# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import threading
import time

import httpx
import mcp.types as types
import pytest

from dosbox_mcp.client import DosboxClient, DosboxError
from dosbox_mcp.config import Config
from dosbox_mcp.connection import (
    BadRequest,
    CallTimedOut,
    Connection,
    EngineRestarted,
    NotConnected,
    call_error_result,
    guard,
    to_error_result,
)


TOKEN = "0" * 64


def _refused(request):
    raise httpx.ConnectError("connection refused")


def _make_conn(token=None, features=None, capabilities=None):
    config = Config(base_url="http://127.0.0.1:8386", token=token)
    # Unit tests never touch the network: even the hello probe runs
    # against a transport that simulates "nothing is listening".
    conn = Connection(config, transport=httpx.MockTransport(_refused))
    if features is not None:
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"ok": True})
        )
        conn._client = DosboxClient(
            config.base_url, token or TOKEN, transport=transport
        )
        conn._features = features
        if capabilities is not None:
            conn._capabilities = capabilities
    return conn


def _routes(info=None, hello=None, require_token=TOKEN):
    """MockTransport standing in for a running engine: /info behind the
    bearer token, /hello unauthenticated (404 when the engine predates
    the route)."""
    def handler(request):
        if request.url.path == "/api/v1/hello":
            if hello is None:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json=hello)
        if request.url.path == "/api/v1/dosbox/info":
            if request.headers.get("authorization") != f"Bearer {require_token}":
                return httpx.Response(401, json={"error": "unauthorized"})
            return httpx.Response(200, json=info)
        return httpx.Response(404, json={"error": "not found"})
    return httpx.MockTransport(handler)


def _connectable(info, token=TOKEN, hello=None, protocol_pin=None):
    config = Config(base_url="http://127.0.0.1:8386", token=token,
                    protocol=protocol_pin)
    return Connection(config, transport=_routes(info=info, hello=hello))


def test_starts_disconnected():
    conn = _make_conn()
    assert not conn.connected
    assert conn.features == {}


def test_no_token_raises_not_connected():
    conn = _make_conn(token=None)
    with pytest.raises(NotConnected, match="No API token"):
        conn.ensure_connected()


def test_connected_with_features():
    conn = _make_conn(token="0" * 64, features={"memory": True, "freeze": True})
    assert conn.connected
    assert conn.features["memory"] is True


def test_detach_clears_state():
    conn = _make_conn(token="0" * 64, features={"memory": True},
                      capabilities={"memory": {"state": "on"}})
    assert conn.connected
    conn.detach()
    assert not conn.connected
    assert conn.features == {}
    assert conn.capabilities == {}


def test_guard_returns_error_when_not_connected():
    conn = _make_conn()

    def handler(args):
        return [types.TextContent(type="text", text="ok")]

    guarded = guard(conn, handler)
    result = guarded({})
    assert isinstance(result, types.CallToolResult)
    assert result.isError
    assert len(result.content) == 1
    assert "No API token" in result.content[0].text


def test_guard_returns_error_when_feature_disabled():
    conn = _make_conn(token="0" * 64, features={"memory": True, "freeze": False})

    def handler(args):
        return [types.TextContent(type="text", text="ok")]

    guarded = guard(conn, handler, feature="freeze")
    result = guarded({})
    assert isinstance(result, types.CallToolResult)
    assert result.isError
    assert len(result.content) == 1
    assert "not enabled" in result.content[0].text


def test_guard_passes_through_when_feature_enabled():
    conn = _make_conn(token="0" * 64, features={"memory": True})

    def handler(args):
        return [types.TextContent(type="text", text="ok")]

    guarded = guard(conn, handler, feature="memory")
    result = guarded({})
    assert result[0].text == "ok"


def test_guard_passes_through_when_no_feature_gate():
    conn = _make_conn(token="0" * 64, features={})

    def handler(args):
        return [types.TextContent(type="text", text="ok")]

    guarded = guard(conn, handler, feature=None)
    result = guarded({})
    assert result[0].text == "ok"


def test_guard_off_capability_refuses_with_the_engines_reason():
    conn = _make_conn(
        token="0" * 64,
        features={"debugger": False},
        capabilities={"debugger": {"state": "off",
                                   "reason": "debugger not built into this binary"}},
    )

    def handler(args):
        return [types.TextContent(type="text", text="ok")]

    guarded = guard(conn, handler, feature="debugger")
    result = guarded({})
    assert isinstance(result, types.CallToolResult)
    assert result.isError
    assert "debugger not built into this binary" in result.content[0].text


def test_guard_degraded_capability_still_passes_through():
    conn = _make_conn(
        token="0" * 64,
        features={"debugger": True},
        capabilities={"debugger": {"state": "degraded",
                                   "reason": "memory breakpoints unavailable"}},
    )

    def handler(args):
        return [types.TextContent(type="text", text="ok")]

    guarded = guard(conn, handler, feature="debugger")
    result = guarded({})
    assert result[0].text == "ok"


def test_guard_falls_back_to_features_boolean_without_a_capabilities_block():
    # An engine older than 1.2 sends 'features' but no 'capabilities' at
    # all - guard() must behave exactly as it did before this existed.
    conn = _make_conn(token="0" * 64, features={"freeze": False})

    def handler(args):
        return [types.TextContent(type="text", text="ok")]

    guarded = guard(conn, handler, feature="freeze")
    result = guarded({})
    assert isinstance(result, types.CallToolResult)
    assert result.isError
    assert "not enabled" in result.content[0].text


class TestVersionNegotiation:
    def test_connect_computes_effective_version(self):
        conn = _connectable({"version": "0.84-da3", "features": {"memory": True},
                             "mcp_protocol": "1.0"})
        conn.ensure_connected()
        assert conn.effective_protocol == "1.0"
        assert conn.engine_info["version"] == "0.84-da3"

    def test_legacy_info_without_advertisement_is_implicit_1_0(self):
        conn = _connectable({"version": "0.84-da2", "features": {"memory": True}})
        conn.ensure_connected()
        assert conn.effective_protocol == "1.0"

    def test_non_peer_rejected(self):
        conn = _connectable({"version": "not ours"})
        with pytest.raises(NotConnected, match="protocol peer"):
            conn.ensure_connected()

    def test_major_mismatch_rejected(self):
        conn = _connectable({"features": {}, "mcp_protocol": "99.0"})
        with pytest.raises(NotConnected, match="major"):
            conn.ensure_connected()

    def test_bad_pin_reported(self):
        conn = _connectable({"features": {}, "mcp_protocol": "1.0"},
                            protocol_pin="99.9")
        with pytest.raises(NotConnected, match="pin"):
            conn.ensure_connected()


class TestNoTokenDiagnostics:
    def test_hello_makes_the_error_precise(self):
        conn = _connectable(
            {"features": {}},
            token=None,
            hello={"name": "dosbox-automation", "version": "0.84-da3",
                   "mcp_protocol": "1.0"},
        )
        with pytest.raises(NotConnected, match="0.84-da3") as exc:
            conn.ensure_connected()
        assert "token" in str(exc.value).lower()

    def test_listener_without_hello_still_mentions_token(self):
        conn = _connectable({"features": {}}, token=None)
        with pytest.raises(NotConnected, match="token"):
            conn.ensure_connected()

    def test_nothing_listening_keeps_the_generic_message(self):
        conn = _make_conn(token=None)
        with pytest.raises(NotConnected, match="No API token"):
            conn.ensure_connected()


class TestTokenlessAttach:
    """webserver_require_auth=false in config: attach with no token when
    the engine really answers unauthenticated, on loopback only."""

    def _conn(self, base_url="http://127.0.0.1:8386", require_auth=False,
              engine_checks_auth=False):
        def handler(request):
            if request.url.path == "/api/v1/dosbox/info":
                if engine_checks_auth or "authorization" in request.headers:
                    return httpx.Response(401, json={"error": "unauthorized"})
                return httpx.Response(200, json={"features": {"memory": True}})
            return httpx.Response(404, json={"error": "not found"})
        config = Config(base_url=base_url, token=None,
                        webserver_require_auth=require_auth)
        return Connection(config, transport=httpx.MockTransport(handler))

    def test_attaches_without_a_token_or_authorization_header(self, monkeypatch, tmp_path):
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        monkeypatch.setenv("DOSBOX_TOKEN_FILE", str(tmp_path / "none"))
        conn = self._conn()
        conn.ensure_connected()
        assert conn.connected
        assert conn.features == {"memory": True}

    def test_default_config_still_requires_a_token(self, monkeypatch, tmp_path):
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        monkeypatch.setenv("DOSBOX_TOKEN_FILE", str(tmp_path / "none"))
        with pytest.raises(NotConnected, match="token"):
            self._conn(require_auth=True).ensure_connected()

    def test_non_loopback_never_attaches_tokenless(self, monkeypatch, tmp_path):
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        monkeypatch.setenv("DOSBOX_TOKEN_FILE", str(tmp_path / "none"))
        with pytest.raises(NotConnected):
            self._conn(base_url="http://192.168.1.5:8386").ensure_connected()

    def test_engine_that_still_checks_auth_reports_the_token(self, monkeypatch, tmp_path):
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        monkeypatch.setenv("DOSBOX_TOKEN_FILE", str(tmp_path / "none"))
        with pytest.raises(NotConnected, match="still requires a token"):
            self._conn(engine_checks_auth=True).ensure_connected()


class TestStatus:
    def test_status_when_connected(self):
        conn = _connectable({"version": "0.84-da3", "features": {"memory": True},
                             "mcp_protocol": "1.0"})
        conn.ensure_connected()
        status = conn.status()
        assert status["connected"] is True
        assert status["engine_version"] == "0.84-da3"
        assert status["protocol"] == "1.0"
        assert status["features"] == {"memory": True}
        assert status["token"] == "present"

    def test_status_passes_through_the_capabilities_block(self):
        conn = _connectable({
            "version": "0.84-da3", "mcp_protocol": "1.0",
            "features": {"debugger": True},
            "capabilities": {"debugger": {"state": "degraded",
                                          "reason": "memory breakpoints unavailable"}},
        })
        conn.ensure_connected()
        status = conn.status()
        assert status["capabilities"]["debugger"]["state"] == "degraded"

    def test_status_capabilities_is_empty_dict_against_an_older_engine(self):
        conn = _connectable({"version": "0.84-da2", "features": {"memory": True}})
        conn.ensure_connected()
        assert conn.status()["capabilities"] == {}

    def test_status_when_disconnected(self):
        conn = _make_conn()
        status = conn.status()
        assert status["connected"] is False
        assert status["token"] == "absent"

    def test_status_never_contains_the_token_value(self):
        conn = _connectable({"features": {}, "mcp_protocol": "1.0"})
        conn.ensure_connected()
        assert TOKEN not in repr(conn.status())

    def test_status_reports_instance_id(self):
        conn = _connectable({"features": {}, "mcp_protocol": "1.0",
                             "instance_id": "a" * 32})
        conn.ensure_connected()
        assert conn.status()["instance_id"] == "a" * 32

    def test_status_instance_id_is_none_against_an_engine_that_predates_3_6(self):
        conn = _connectable({"features": {}, "mcp_protocol": "1.0"})
        conn.ensure_connected()
        assert conn.status()["instance_id"] is None

    def test_status_instance_id_is_none_while_disconnected(self):
        conn = _make_conn()
        assert conn.status()["instance_id"] is None


class TestStaleTokenRetry:
    def test_retries_on_status_not_message_substring(self, tmp_path, monkeypatch):
        """Regression test for the exact bug 1.5 fixes: detecting a
        stale token used to check '"401" in str(e)'. A 401 whose
        message never contains the digits '401' must still trigger the
        reattach."""
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        fresh_token = "1" * 64
        token_file = tmp_path / "api_token"
        token_file.write_text(fresh_token)

        calls = []

        def handler(request):
            auth = request.headers.get("authorization")
            calls.append(auth)
            if auth == f"Bearer {fresh_token}":
                return httpx.Response(200, json={
                    "version": "0.84-test", "features": {},
                    "mcp_protocol": "1.0",
                })
            # No literal "401" substring anywhere in this body.
            return httpx.Response(401, json={
                "error": "token rejected", "error_code": "unauthorized",
            })

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN,
                        token_file=token_file)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        conn.ensure_connected()

        assert conn.connected
        assert calls == [f"Bearer {TOKEN}", f"Bearer {fresh_token}"]

    def test_non_401_error_does_not_retry(self):
        # A 4xx/5xx that is not literally a stale-token 401 must not be
        # swallowed into a silent reattach loop.
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(403, json={
                "error": "forbidden", "error_code": "forbidden_host",
            })

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        with pytest.raises(NotConnected):
            conn.ensure_connected()
        assert len(calls) == 1


class TestRestartDetection:
    """3.6: a mid-call 401 can mean either a stale token on the same
    engine process (replay is safe) or a different process behind the
    same URL, i.e. a restart (replay would run a mutating request
    against a fresh guest session - worse than an error)."""

    def _restart_transport(self, old_token, new_token, token_file, *,
                           old_instance="aaaa" * 8, new_instance="bbbb" * 8):
        # The first request to any authenticated path other than the
        # initial /info attach 401s once (simulating the restart);
        # after that, both /info and the retried path key their
        # response on which token the caller now presents.
        state = {"restarted": False}

        def handler(request):
            auth = request.headers.get("authorization")
            path = request.url.path
            if path == "/api/v1/dosbox/info":
                if not state["restarted"] and auth == f"Bearer {old_token}":
                    return httpx.Response(200, json={
                        "version": "0.84-test", "features": {},
                        "mcp_protocol": "1.0", "instance_id": old_instance,
                    })
                if state["restarted"] and auth == f"Bearer {new_token}":
                    return httpx.Response(200, json={
                        "version": "0.84-test", "features": {},
                        "mcp_protocol": "1.0", "instance_id": new_instance,
                    })
                return httpx.Response(401, json={
                    "error": "unauthorized", "error_code": "unauthorized",
                })
            if not state["restarted"]:
                state["restarted"] = True
                return httpx.Response(401, json={
                    "error": "unauthorized", "error_code": "unauthorized",
                })
            if auth == f"Bearer {new_token}":
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(401, json={
                "error": "unauthorized", "error_code": "unauthorized",
            })

        return httpx.MockTransport(handler)

    def test_call_raises_engine_restarted_when_the_instance_id_changes(
            self, tmp_path, monkeypatch):
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        old_token, new_token = "0" * 64, "1" * 64
        token_file = tmp_path / "api_token"
        token_file.write_text(new_token)

        config = Config(base_url="http://127.0.0.1:8386", token=old_token,
                        token_file=token_file)
        conn = Connection(config, transport=self._restart_transport(
            old_token, new_token, token_file))
        conn.ensure_connected()
        assert conn.status()["instance_id"] == "aaaa" * 8

        with pytest.raises(EngineRestarted) as exc_info:
            conn.get("/api/v1/status")
        assert exc_info.value.old_instance_id == "aaaa" * 8
        assert exc_info.value.new_instance_id == "bbbb" * 8
        # The failed call was not silently retried into success.
        assert conn.status()["instance_id"] == "bbbb" * 8

    def test_guard_turns_engine_restarted_into_an_error_result(
            self, tmp_path, monkeypatch):
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        old_token, new_token = "0" * 64, "1" * 64
        token_file = tmp_path / "api_token"
        token_file.write_text(new_token)

        config = Config(base_url="http://127.0.0.1:8386", token=old_token,
                        token_file=token_file)
        conn = Connection(config, transport=self._restart_transport(
            old_token, new_token, token_file))
        conn.ensure_connected()

        guarded = guard(conn, lambda args: conn.get("/api/v1/status"),
                        tool_name="dosbox_status")
        result = guarded({})
        assert result.isError
        text = result.content[0].text
        readable, trailer = text.rsplit("\n", 1)
        assert "engine_restarted" not in readable  # the code is the trailer's
        assert "restarted" in readable
        assert "dosbox_status" in readable
        assert trailer == "[error_code=engine_restarted retryable=false]"

    def test_same_instance_id_across_reattach_still_replays_normally(self):
        # No restart: same process, same instance_id both times - the
        # pre-3.6 stale-token-retry behavior must be unchanged.
        calls = []

        def handler(request):
            auth = request.headers.get("authorization")
            calls.append((request.url.path, auth))
            if request.url.path == "/api/v1/dosbox/info":
                return httpx.Response(200, json={
                    "version": "0.84-test", "features": {},
                    "mcp_protocol": "1.0", "instance_id": "same" * 8,
                })
            if len(calls) == 2:  # first hit on /status: simulate a stale token
                return httpx.Response(401, json={
                    "error": "unauthorized", "error_code": "unauthorized",
                })
            return httpx.Response(200, json={"ok": True})

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        conn.ensure_connected()

        result = conn.get("/api/v1/status")
        assert result == {"ok": True}

    def test_no_restart_detection_against_an_engine_that_predates_3_6(self):
        # Neither info response carries instance_id - both stay None,
        # so the "different id" check never fires and the pre-3.6
        # replay-on-401 behavior is preserved for older engines.
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if request.url.path == "/api/v1/dosbox/info":
                return httpx.Response(200, json={
                    "version": "0.84-da2", "features": {}, "mcp_protocol": "1.0",
                })
            if calls.count("/api/v1/status") == 1:
                return httpx.Response(401, json={
                    "error": "unauthorized", "error_code": "unauthorized",
                })
            return httpx.Response(200, json={"ok": True})

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        conn.ensure_connected()

        assert conn.get("/api/v1/status") == {"ok": True}

    def test_engine_restarted_when_instance_id_appears_across_the_boundary(self):
        # An engine straddling the 1.13.0 boundary (upgraded and
        # restarted) is still a restart even though the *old* side has
        # no instance_id to compare against: the field going from
        # absent to present can only happen if the responding binary
        # changed.
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if request.url.path == "/api/v1/dosbox/info":
                if len(calls) == 1:  # initial attach: pre-3.6 engine
                    return httpx.Response(200, json={
                        "version": "0.84-da2", "features": {}, "mcp_protocol": "1.0",
                    })
                return httpx.Response(200, json={  # reattach: upgraded engine
                    "version": "0.84-da3", "features": {}, "mcp_protocol": "1.0",
                    "instance_id": "cccc" * 8,
                })
            if calls.count("/api/v1/status") == 1:
                return httpx.Response(401, json={
                    "error": "unauthorized", "error_code": "unauthorized",
                })
            return httpx.Response(200, json={"ok": True})

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        conn.ensure_connected()
        assert conn.status()["instance_id"] is None

        with pytest.raises(EngineRestarted) as exc_info:
            conn.get("/api/v1/status")
        assert exc_info.value.old_instance_id is None
        assert exc_info.value.new_instance_id == "cccc" * 8

    def test_engine_restarted_when_instance_id_disappears_across_the_boundary(self):
        # Symmetric case: a downgrade/rollback to a pre-3.6 build.
        calls = []

        def handler(request):
            calls.append(request.url.path)
            if request.url.path == "/api/v1/dosbox/info":
                if len(calls) == 1:  # initial attach: 3.6+ engine
                    return httpx.Response(200, json={
                        "version": "0.84-da3", "features": {}, "mcp_protocol": "1.0",
                        "instance_id": "dddd" * 8,
                    })
                return httpx.Response(200, json={  # reattach: rolled back
                    "version": "0.84-da2", "features": {}, "mcp_protocol": "1.0",
                })
            if calls.count("/api/v1/status") == 1:
                return httpx.Response(401, json={
                    "error": "unauthorized", "error_code": "unauthorized",
                })
            return httpx.Response(200, json={"ok": True})

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        conn.ensure_connected()
        assert conn.status()["instance_id"] == "dddd" * 8

        with pytest.raises(EngineRestarted) as exc_info:
            conn.get("/api/v1/status")
        assert exc_info.value.old_instance_id == "dddd" * 8
        assert exc_info.value.new_instance_id is None

    def _make_stale_then_tokenless_conn(self, tmp_path, monkeypatch):
        # A connected Connection whose remembered token has just gone
        # bad (simulating a restart with a fresh token) and whose
        # token file is also gone by the time the reattach falls back
        # to it - the reattach has nothing left to try.
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        token_file = tmp_path / "api_token"
        token_file.write_text(TOKEN)
        state = {"stale": False}

        def handler(request):
            auth = request.headers.get("authorization")
            if request.url.path == "/api/v1/dosbox/info":
                if not state["stale"] and auth == f"Bearer {TOKEN}":
                    return httpx.Response(200, json={
                        "version": "0.84-test", "features": {}, "mcp_protocol": "1.0",
                    })
                return httpx.Response(401, json={
                    "error": "unauthorized", "error_code": "unauthorized",
                })
            state["stale"] = True
            return httpx.Response(401, json={
                "error": "unauthorized", "error_code": "unauthorized",
            })

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN,
                        token_file=token_file)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        conn.ensure_connected()
        token_file.unlink()  # the reattach's fallback will find nothing
        return conn

    def test_reattach_failing_for_lack_of_a_token_still_surfaces_as_not_connected(
            self, tmp_path, monkeypatch):
        # If the 401-triggered reattach inside call() can't find any
        # token at all, _try_connect() raises NotConnected from inside
        # call()'s except block. That must propagate as NotConnected,
        # not get swallowed or turned into something confusing.
        conn = self._make_stale_then_tokenless_conn(tmp_path, monkeypatch)
        with pytest.raises(NotConnected):
            conn.get("/api/v1/status")

    def test_guard_turns_that_not_connected_into_a_clean_error_result(
            self, tmp_path, monkeypatch):
        conn = self._make_stale_then_tokenless_conn(tmp_path, monkeypatch)
        guarded = guard(conn, lambda args: conn.get("/api/v1/status"),
                        tool_name="dosbox_status")
        result = guarded({})
        assert result.isError
        assert "dosbox_status" in result.content[0].text


class TestConcurrentReattach:
    """3.7 (anyio.to_thread.run_sync) makes concurrent tool calls run in
    genuine OS threads instead of nominally-concurrent asyncio tasks a
    blocking call serializes in practice. Two threads hitting a 401 on
    the same, never-actually-restarted engine must not race each
    other's detach()/reconnect into a spurious EngineRestarted."""

    def test_two_concurrent_401s_against_the_same_engine_do_not_spuriously_restart(self):
        instance_id = "aaaa" * 8
        info_calls = {"n": 0}
        calls_lock = threading.Lock()

        def handler(request):
            if request.url.path == "/api/v1/dosbox/info":
                with calls_lock:
                    info_calls["n"] += 1
                    n = info_calls["n"]
                if n == 2:
                    # Stagger the second reattach so it lands while the
                    # first thread's detach()/_try_connect() is still
                    # in flight - the exact window the race needs.
                    time.sleep(0.05)
                return httpx.Response(200, json={
                    "version": "0.84-test", "features": {},
                    "mcp_protocol": "1.0", "instance_id": instance_id,
                })
            if request.url.path == "/api/v1/status":
                time.sleep(0.01)
                return httpx.Response(401, json={
                    "error": "unauthorized", "error_code": "unauthorized",
                })
            return httpx.Response(404, json={"error": "not found"})

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        conn.ensure_connected()

        barrier = threading.Barrier(2)
        outcomes = []
        outcomes_lock = threading.Lock()

        def worker():
            barrier.wait()
            try:
                conn.get("/api/v1/status")
            except EngineRestarted:
                with outcomes_lock:
                    outcomes.append("spurious_restart")
            except DosboxError:
                # /status 401s unconditionally in this fixture, so a
                # clean (non-spurious) second failure after a correct
                # reattach is the expected outcome, not a test failure.
                with outcomes_lock:
                    outcomes.append("dosbox_error")

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert outcomes == ["dosbox_error", "dosbox_error"], outcomes

    def test_two_concurrent_401s_against_a_genuinely_restarted_engine_both_see_it(self):
        # The other half of the same fix: coalescing concurrent
        # reconnects onto one attempt must not also swallow a real
        # restart - both threads still need to learn about it.
        old_id, new_id = "aaaa" * 8, "bbbb" * 8
        state = {"restarted": False}
        info_calls = {"n": 0}
        calls_lock = threading.Lock()

        def handler(request):
            if request.url.path == "/api/v1/dosbox/info":
                with calls_lock:
                    info_calls["n"] += 1
                    n = info_calls["n"]
                if n == 1:
                    return httpx.Response(200, json={
                        "version": "0.84-test", "features": {},
                        "mcp_protocol": "1.0", "instance_id": old_id,
                    })
                if n == 2:
                    time.sleep(0.05)
                return httpx.Response(200, json={
                    "version": "0.84-test", "features": {},
                    "mcp_protocol": "1.0", "instance_id": new_id,
                })
            if request.url.path == "/api/v1/status":
                if not state["restarted"]:
                    state["restarted"] = True
                time.sleep(0.01)
                return httpx.Response(401, json={
                    "error": "unauthorized", "error_code": "unauthorized",
                })
            return httpx.Response(404, json={"error": "not found"})

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        conn.ensure_connected()

        barrier = threading.Barrier(2)
        outcomes = []
        outcomes_lock = threading.Lock()

        def worker():
            barrier.wait()
            try:
                conn.get("/api/v1/status")
            except EngineRestarted as e:
                with outcomes_lock:
                    outcomes.append((e.old_instance_id, e.new_instance_id))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert outcomes == [(old_id, new_id), (old_id, new_id)], outcomes


class TestTransportErrorHandling:
    def test_try_connect_treats_timeout_like_connect_error(self):
        def handler(request):
            raise httpx.ReadTimeout("timed out", request=request)

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        with pytest.raises(NotConnected, match="Cannot reach dosbox"):
            conn.ensure_connected()

    def _connected_then(self, handler):
        """A live connection whose client now answers with `handler`."""
        conn = _connectable({"features": {}, "mcp_protocol": "1.0"})
        conn.ensure_connected()
        assert conn.connected
        conn._client = DosboxClient(conn.base_url, TOKEN,
                                    transport=httpx.MockTransport(handler))
        return conn

    @pytest.mark.parametrize("exc", [httpx.ReadTimeout, httpx.WriteTimeout,
                                     httpx.PoolTimeout])
    def test_a_timeout_on_an_established_connection_does_not_detach(self, exc):
        # A slow engine (paused, a long wait_for) is not a gone one:
        # dropping the shared client would close it under every other
        # in-flight call. The call is reported, not retried.
        calls = []

        def handler(request):
            calls.append(request)
            raise exc("timed out", request=request)
        conn = self._connected_then(handler)
        client = conn._client

        with pytest.raises(CallTimedOut, match="unknown whether the engine applied it"):
            conn.post("/api/v1/memory/write", json={})
        assert conn.connected
        assert conn._client is client
        assert len(calls) == 1  # never auto-retried

    def test_guard_reports_a_timeout_with_its_own_code(self):
        def handler(request):
            raise httpx.ReadTimeout("timed out", request=request)
        conn = self._connected_then(handler)
        result = guard(conn, lambda args: conn.get("/api/v1/status"),
                       tool_name="dosbox_status")({})
        assert result.isError
        assert "timed out" in result.content[0].text
        assert conn.connected

    @pytest.mark.parametrize("exc", [httpx.ConnectError, httpx.ConnectTimeout,
                                     httpx.ReadError, httpx.RemoteProtocolError])
    def test_connect_and_network_errors_still_detach(self, exc):
        def handler(request):
            raise exc("gone", request=request)
        conn = self._connected_then(handler)
        with pytest.raises(NotConnected, match="stopped responding"):
            conn.get("/api/v1/status")
        assert not conn.connected

    def test_a_local_protocol_error_is_a_bad_request_and_does_not_detach(self):
        def handler(request):
            raise httpx.LocalProtocolError("Illegal header value")
        conn = self._connected_then(handler)
        with pytest.raises(BadRequest, match="Illegal header value"):
            conn.get("/api/v1/status")
        assert conn.connected
        result = guard(conn, lambda args: conn.get("/api/v1/status"))({})
        assert result.isError
        assert "could not be sent" in result.content[0].text


class TestSpawnAttach:
    """bridge_start's attach (server._make_attach) must prove the
    answering process is the child it spawned: authenticate with
    exactly the spawn token, never the token file / env fallback."""

    INFO = {"features": {}, "mcp_protocol": "1.0", "instance_id": "foreign"}

    def _foreign_conn(self, tmp_path, monkeypatch, token=None):
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        token_file = tmp_path / "token"
        token_file.write_text("foreign-token")
        config = Config(base_url="http://127.0.0.1:8386", token=token,
                        token_file=token_file)
        return Connection(config, transport=_routes(
            info=self.INFO, require_token="foreign-token"))

    def test_a_foreign_instance_on_the_port_fails_the_spawn_attach(
            self, tmp_path, monkeypatch):
        from dosbox_mcp.server import _make_attach
        conn = self._foreign_conn(tmp_path, monkeypatch)
        with pytest.raises(NotConnected, match="rejected the spawn token"):
            _make_attach(conn)(conn.base_url, "spawn-token")
        assert not conn.connected
        assert conn.engine_info == {}
        # A spawn token the child never accepted is not left behind to
        # shadow the real token file.
        assert conn.config.token is None

    def test_a_failed_spawn_attach_keeps_the_previous_token(
            self, tmp_path, monkeypatch):
        from dosbox_mcp.server import _make_attach
        conn = self._foreign_conn(tmp_path, monkeypatch, token="foreign-token")
        conn.ensure_connected()
        with pytest.raises(NotConnected):
            _make_attach(conn)(conn.base_url, "spawn-token")
        assert not conn.connected
        assert conn.config.token == "foreign-token"
        # The ordinary path still works afterwards.
        conn.ensure_connected()
        assert conn.connected

    def test_the_spawned_child_passes_and_its_token_is_remembered(
            self, tmp_path, monkeypatch):
        from dosbox_mcp.server import _make_attach
        monkeypatch.delenv("DOSBOX_API_TOKEN", raising=False)
        config = Config(base_url="http://127.0.0.1:8386",
                        token_file=tmp_path / "missing")
        conn = Connection(config, transport=_routes(
            info=self.INFO, require_token="spawn-token"))
        info = _make_attach(conn)(conn.base_url, "spawn-token")
        assert info["instance_id"] == "foreign"
        assert conn.connected
        assert conn.config.token == "spawn-token"

    def test_the_ordinary_attach_still_falls_back_to_the_token_file(
            self, tmp_path, monkeypatch):
        conn = self._foreign_conn(tmp_path, monkeypatch, token="stale")
        conn.ensure_connected()
        assert conn.connected


class TestConcurrentDetach:
    """A detach from another thread (bridge_connect/disconnect/stop, or
    another call's transport failure) must never surface as
    AttributeError/RuntimeError, and a thread failing on an old client
    must not tear down a newer connection."""

    def test_detach_between_snapshot_and_request_is_a_clean_not_connected(self):
        conn = _connectable({"features": {}, "mcp_protocol": "1.0"})
        conn.ensure_connected()
        real_snapshot = conn._snapshot

        def racing_snapshot():
            snap = real_snapshot()
            conn.detach()  # another thread wins the race right here
            return snap
        conn._snapshot = racing_snapshot

        # The old code re-read self._client (None) -> AttributeError;
        # the request on the now-closed httpx client -> RuntimeError.
        with pytest.raises(NotConnected, match="concurrent operation"):
            conn.get("/api/v1/dosbox/info")

        result = guard(conn, lambda args: conn.get("/api/v1/dosbox/info"))({})
        assert result.isError

    def test_detach_while_a_request_is_in_flight(self):
        conn = _connectable({"features": {}, "mcp_protocol": "1.0"})
        conn.ensure_connected()

        def handler(request):
            conn.detach()
            raise httpx.ReadError("connection closed", request=request)
        conn._client = DosboxClient(conn.base_url, TOKEN,
                                    transport=httpx.MockTransport(handler))
        with pytest.raises(NotConnected, match="concurrent operation"):
            conn.get("/api/v1/status")

    def test_a_failure_on_an_old_client_does_not_detach_the_new_one(self):
        conn = _connectable({"features": {}, "mcp_protocol": "1.0"})
        conn.ensure_connected()
        replacement = {}

        def handler(request):
            # Another thread reconnects while this request is in flight;
            # then this request's own socket fails.
            conn.detach()
            conn.ensure_connected()
            replacement["client"] = conn._client
            raise httpx.ReadError("reset", request=request)
        conn._client = DosboxClient(conn.base_url, TOKEN,
                                    transport=httpx.MockTransport(handler))
        with pytest.raises(NotConnected):
            conn.get("/api/v1/status")
        assert conn.connected
        assert conn._client is replacement["client"]

    def test_many_threads_calling_while_others_detach(self):
        conn = _connectable({"features": {}, "mcp_protocol": "1.0"})
        conn.ensure_connected()
        unexpected = []
        stop = threading.Event()

        def caller():
            while not stop.is_set():
                try:
                    conn.get("/api/v1/dosbox/info")
                except NotConnected:
                    pass
                except Exception as e:  # noqa: BLE001
                    unexpected.append(e)

        def detacher():
            while not stop.is_set():
                conn.detach()
                time.sleep(0)

        threads = [threading.Thread(target=caller) for _ in range(4)]
        threads.append(threading.Thread(target=detacher))
        for t in threads:
            t.start()
        time.sleep(0.5)
        stop.set()
        for t in threads:
            t.join()
        assert unexpected == []


class TestDosboxErrorThroughGuard:
    def test_guard_converts_dosbox_error_into_error_result(self):
        conn = _make_conn(token=TOKEN, features={})

        def handler(args):
            raise DosboxError(400, "invalid_argument",
                              "port must be 0x0000..0xFFFF",
                              route="GET /api/v1/io/port")

        guarded = guard(conn, handler, tool_name="port_read")
        result = guarded({})
        assert isinstance(result, types.CallToolResult)
        assert result.isError
        text = result.content[0].text
        assert "port_read" in text
        assert "GET /api/v1/io/port" in text
        assert "port must be 0x0000..0xFFFF" in text

    def test_guard_surfaces_retryable_hint_for_bridge_timeout(self):
        conn = _make_conn(token=TOKEN, features={})

        def handler(args):
            raise DosboxError(503, "bridge_timeout",
                              "Command execution timed out", retryable=True)

        guarded = guard(conn, handler)
        result = guarded({})
        assert result.isError
        assert "retry" in result.content[0].text.lower()

    @pytest.mark.parametrize("code, expected", [
        ("page_not_present", "has not mapped"),
        ("shutting_down", "bridge_start"),
        ("forbidden_origin", "Origin"),
        ("forbidden_fetch_site", "Sec-Fetch-Site"),
        ("forbidden_host", "127.0.0.1"),
        ("breakpoint_limit", "debug_breakpoint_delete"),
        ("breakpoint_conflict", "debug_breakpoint_list"),
        ("watch_limit", "debug_watch_delete"),
        ("watch_exists", "debug_watch_list"),
        ("mcb_chain_corrupt", "dos_memory_map"),
        ("umb_unavailable", "CONV"),
        ("owner_changed", "mem_allocations"),
        ("virtual_drive", "drive_list"),
        ("unmount_refused", "drive_list"),
        ("unsupported_image_type", "CD-ROM"),
        ("unknown_geometry", "boot signature"),
        ("selector_rejected", "cpu_read_registers"),
        ("cs_write_unsupported", "debug_run_to"),
        ("path_too_long", "511"),
        ("outside_whitelist", "mount_status"),
        ("invalid_drive_letter", "single letter"),
        ("insufficient_scope", "webserver_token_scopes"),
    ])
    def test_guard_adds_a_hint_for_a_known_error_code(self, code, expected):
        conn = _make_conn(token=TOKEN, features={})

        def handler(args):
            raise DosboxError(409, code, "engine message")

        result = guard(conn, handler)({})
        assert result.isError
        text = result.content[0].text
        assert text.startswith("engine message. ")
        assert expected in text

    def test_guard_adds_no_hint_for_a_code_it_does_not_know(self):
        conn = _make_conn(token=TOKEN, features={})

        def handler(args):
            raise DosboxError(400, "some_future_code", "engine message")

        result = guard(conn, handler)({})
        assert result.content[0].text == (
            "engine message\n"
            "[error_code=some_future_code http_status=400 retryable=false]")

    def test_a_retryable_code_with_its_own_hint_gets_that_hint(self):
        conn = _make_conn(token=TOKEN, features={})

        def handler(args):
            raise DosboxError(503, "event_queue_full",
                              "Replay not started, the PIC event queue is full",
                              retryable=True)

        text = guard(conn, handler)({}).content[0].text
        assert "Nothing was sent" in text
        assert "may be transient" not in text

    def test_retry_after_is_followed_by_the_hint_for_a_known_code(self):
        conn = _make_conn(token=TOKEN, features={})

        def handler(args):
            raise DosboxError(429, "too_many_waiters",
                              "Too many concurrent /api/v1/wait requests (max 4)",
                              retryable=True, retry_after="1")

        text = guard(conn, handler, tool_name="wait_for")({}).content[0].text
        assert "Retry after 1s." in text
        assert "Four waits are blocked already" in text
        assert "may be transient" not in text

    def test_guard_quotes_retry_after_for_a_429(self):
        conn = _make_conn(token=TOKEN, features={})

        def handler(args):
            raise DosboxError(429, "unknown", "too many requests",
                              retry_after="2")

        guarded = guard(conn, handler, tool_name="script_load")
        result = guarded({})
        assert result.isError
        text = result.content[0].text
        assert "Retry after 2s" in text

    def test_retry_after_takes_priority_over_the_generic_retryable_hint(self):
        conn = _make_conn(token=TOKEN, features={})

        def handler(args):
            raise DosboxError(429, "unknown", "too many requests",
                              retryable=True, retry_after="2")

        guarded = guard(conn, handler)
        result = guarded({})
        text = result.content[0].text
        assert "Retry after 2s" in text
        assert "may be transient" not in text

    def test_a_401_that_persists_through_reconnect_still_surfaces_as_an_error(self):
        # call() detaches and retries once on 401 (Connection.call);
        # that retry goes through ensure_connected() -> _try_connect(),
        # which drops the stale token and requires a fresh one to
        # proceed at all. With none available it raises NotConnected
        # rather than looping forever - either way (NotConnected here,
        # or a DosboxError had a fresh token also been rejected), guard()
        # must not let a persistent auth failure read as success.
        def handler(request):
            return httpx.Response(401, json={
                "error": "still unauthorized", "error_code": "unauthorized",
            })

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))

        def handler_fn(args):
            return conn.get("/api/v1/status")

        guarded = guard(conn, handler_fn, tool_name="dosbox_status")
        result = guarded({})
        assert isinstance(result, types.CallToolResult)
        assert result.isError
        assert "dosbox_status" in result.content[0].text


class TestNotAnEngine:
    """Something other than the engine answers 200 on the info route.
    Every shape must surface as NotConnected (an error result through
    guard), never as a raw AttributeError/ValueError, and leave the
    connection detached."""

    @staticmethod
    def _conn(response):
        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)

        def handler(request):
            if request.url.path == "/api/v1/dosbox/info":
                return response()
            return httpx.Response(404, json={"error": "not found"})
        return Connection(config, transport=httpx.MockTransport(handler))

    CASES = {
        "html": lambda: httpx.Response(
            200, content=b"<html>hello</html>",
            headers={"content-type": "text/html"}),
        "json_list": lambda: httpx.Response(200, json=[1, 2, 3]),
        "invalid_json": lambda: httpx.Response(
            200, content=b"{not json",
            headers={"content-type": "application/json"}),
        "json_string": lambda: httpx.Response(200, json="engine"),
    }

    @pytest.mark.parametrize("case", sorted(CASES))
    def test_ensure_connected_raises_not_connected(self, case):
        conn = self._conn(self.CASES[case])
        with pytest.raises(NotConnected,
                           match="does not look like a dosbox-automation engine"):
            conn.ensure_connected()
        assert not conn.connected
        assert conn.engine_info == {}

    @pytest.mark.parametrize("case", sorted(CASES))
    def test_guard_returns_an_error_result(self, case):
        conn = self._conn(self.CASES[case])
        result = guard(conn, lambda args: "unreachable", tool_name="t")({})
        assert isinstance(result, types.CallToolResult)
        assert result.isError
        assert "does not look like a dosbox-automation engine" in \
            result.content[0].text
        assert not conn.connected

    @pytest.mark.parametrize("case", sorted(CASES))
    def test_attach_exact_raises_not_connected(self, case):
        conn = self._conn(self.CASES[case])
        with pytest.raises(NotConnected,
                           match="does not look like a dosbox-automation engine"):
            conn.attach_exact(TOKEN)
        assert not conn.connected

    def test_invalid_json_message_names_the_problem(self):
        conn = self._conn(self.CASES["invalid_json"])
        with pytest.raises(NotConnected, match="not valid JSON"):
            conn.ensure_connected()

    def test_html_message_names_the_problem(self):
        conn = self._conn(self.CASES["html"])
        with pytest.raises(NotConnected, match="non-JSON content"):
            conn.ensure_connected()


class TestErrorResultShape:
    """Every failure carries the engine's error_code, HTTP status and
    retryable flag in one documented shape: a trailer line in the text
    and the same facts in structuredContent."""

    @staticmethod
    def _result(error):
        conn = _make_conn(token=TOKEN, features={})

        def handler(args):
            raise error

        return guard(conn, handler, tool_name="drive_mount")({})

    @pytest.mark.parametrize("status, code", [
        (400, "outside_whitelist"),
        (400, "not_a_directory"),
        (404, "not_found"),
        (400, "unsupported_image_type"),
    ])
    def test_same_message_different_codes_stay_apart(self, status, code):
        result = self._result(DosboxError(
            status, code, "Blocked by mount policy",
            route="POST /api/v1/drive/mount"))
        assert result.isError
        assert len(result.content) == 1
        text = result.content[0].text
        assert text.startswith(
            "[drive_mount POST /api/v1/drive/mount] Blocked by mount policy")
        assert text.splitlines()[-1] == (
            f"[error_code={code} http_status={status} retryable=false]")
        structured = result.structuredContent
        assert structured["error_code"] == code
        assert structured["http_status"] == status
        assert structured["retryable"] is False
        assert structured["message"] == "Blocked by mount policy"
        assert structured["tool"] == "drive_mount"
        assert structured["route"] == "POST /api/v1/drive/mount"

    def test_retryable_and_retry_after_are_carried(self):
        result = self._result(DosboxError(
            429, "too_many_waiters", "Too many waits", retryable=True,
            retry_after="2"))
        assert result.content[0].text.splitlines()[-1] == (
            "[error_code=too_many_waiters http_status=429 retryable=true "
            "retry_after_s=2]")
        assert result.structuredContent["retryable"] is True
        assert result.structuredContent["retry_after_s"] == 2
        assert "Four waits" in result.structuredContent["hint"]

    def test_a_bridge_side_refusal_has_no_http_status(self):
        result = to_error_result("offset must be an integer",
                                 tool="mem_read", code="invalid_argument")
        assert result.content[0].text == (
            "[mem_read] offset must be an integer\n"
            "[error_code=invalid_argument retryable=false]")
        assert result.structuredContent == {
            "error_code": "invalid_argument", "http_status": None,
            "retryable": False, "message": "offset must be an integer",
            "tool": "mem_read",
        }

    def test_an_engine_without_error_codes_reports_unknown(self):
        result = self._result(DosboxError(500, "unknown", "boom"))
        assert result.structuredContent["error_code"] == "unknown"
        assert result.structuredContent["http_status"] == 500

    @pytest.mark.parametrize("code", [
        "two words", "x]\n[error_code=ok", "a" * 65, "", None, 7,
        "tab\tcode", "ok\n",
    ])
    def test_a_code_that_is_not_an_identifier_cannot_forge_the_trailer(self, code):
        result = self._result(DosboxError(400, code, "engine message"))
        lines = result.content[0].text.splitlines()
        assert lines[-1] == "[error_code=unknown http_status=400 retryable=false]"
        assert sum(line.startswith("[error_code=") for line in lines) == 1
        assert result.structuredContent["error_code"] == "unknown"

    @pytest.mark.parametrize("header", ["soon", "-1", "nan", "inf", "", "1 2"])
    def test_a_retry_after_that_is_not_seconds_is_left_out_of_the_fields(self, header):
        result = self._result(DosboxError(429, "unknown", "busy",
                                          retry_after=header))
        assert "retry_after_s" not in result.structuredContent
        assert "retry_after_s" not in result.content[0].text

    def test_a_fractional_retry_after_is_kept(self):
        result = self._result(DosboxError(429, "unknown", "busy",
                                          retry_after="0.5"))
        assert result.structuredContent["retry_after_s"] == 0.5

    def test_retry_after_is_joined_with_a_full_stop(self):
        result = self._result(DosboxError(429, "unknown", "too many requests",
                                          retry_after="2"))
        assert result.content[0].text.splitlines()[0] == (
            "[drive_mount] too many requests. Retry after 2s.")

    def test_retry_after_does_not_double_an_existing_full_stop(self):
        result = self._result(DosboxError(429, "unknown", "Slow down.",
                                          retry_after="2"))
        assert "Slow down. Retry after 2s." in result.content[0].text
        assert ".." not in result.content[0].text

    def test_call_timed_out_and_bad_request_carry_their_codes(self):
        assert self._result(CallTimedOut("slow")) \
            .structuredContent["error_code"] == "timeout"
        assert self._result(BadRequest("bad header")) \
            .structuredContent["error_code"] == "bad_request"

    def test_the_result_survives_the_mcp_server_wrapper(self):
        # structuredContent must reach the client through the SDK's
        # call_tool passthrough, isError intact.
        import asyncio

        from dosbox_mcp.server import build_server

        def handler(request):
            if request.url.path == "/api/v1/dosbox/info":
                return httpx.Response(200, json={
                    "version": "x", "mcp_protocol": "1.16",
                    "features": {"drive": True}})
            return httpx.Response(400, json={
                "error": "Blocked by mount policy",
                "error_code": "outside_whitelist", "retryable": False})

        config = Config(base_url="http://127.0.0.1:8386", token=TOKEN)
        conn = Connection(config, transport=httpx.MockTransport(handler))
        server = build_server(conn, mode="full")
        call = server.request_handlers[types.CallToolRequest]
        request = types.CallToolRequest(
            method="tools/call",
            params=types.CallToolRequestParams(
                name="drive_mount",
                arguments={"drive": "D", "path": "/nowhere"}))
        result = asyncio.run(call(request)).root
        assert result.isError
        assert result.structuredContent["error_code"] == "outside_whitelist"
        assert result.structuredContent["http_status"] == 400
        assert "error_code=outside_whitelist http_status=400" in \
            result.content[0].text
        assert "mount_status" in result.content[0].text


class TestPageNotPresentHint:
    """page_not_present comes from routes that take an address and from
    routes that do not; the hint must not tell the caller to change an
    address the call never had."""

    @staticmethod
    def _text(route):
        return to_error_result("page not present", route=route,
                               code="page_not_present",
                               status=409).content[0].text

    @pytest.mark.parametrize("route", [
        "GET /api/v1/memory/4660/16",
        "GET /api/v1/memory/ds/4660/16",
        "PUT /api/v1/memory/4660",
        "POST /api/v1/memory/search",
        "POST /api/v1/memory/scan",
        "POST /api/v1/memory/snapshot",
        "POST /api/v1/memory/diff",
        "GET /api/v1/debug/disassemble/4660/0/8",
        "POST /api/v1/batch",
    ])
    def test_addressed_routes_suggest_another_address(self, route):
        assert "Use an address the guest has mapped" in self._text(route)

    @pytest.mark.parametrize("route", [
        "POST /api/v1/memory/allocate",
        "POST /api/v1/memory/free",
        "GET /api/v1/memory/allocations",
        "GET /api/v1/dos/internals",
        "POST /api/v1/drive/mount",
        "POST /api/v1/drive/swap",
        "PUT /api/v1/cpu/register",
    ])
    def test_routes_without_an_address_do_not(self, route):
        text = self._text(route)
        assert "Use an address" not in text
        assert "no address to correct" in text
        assert "nothing was changed" in text

    @pytest.mark.parametrize("route", [None, "GET /api/v1/some/new/route"])
    def test_an_unknown_route_gets_the_generic_wording(self, route):
        text = self._text(route)
        assert "has not mapped" in text
        assert "If the call names an address" in text


def _scoped_engine(granted, hello=True, info_code="insufficient_scope",
                   seen=None):
    """An engine whose token is restricted to `granted` scopes: the
    token is checked first (401), the route's scope second (403)."""
    scope_of = {"/api/v1/dosbox/info": "read", "/api/v1/status": "read",
                "/api/v1/input/type": "input"}

    def handler(request):
        path = request.url.path
        if seen is not None:
            seen.append(path)
        if path == "/api/v1/hello":
            if not hello:
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json={
                "name": "dosbox-automation", "version": "0.84-vc1",
                "mcp_protocol": "1.16"})
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={
                "error": "Unauthorized", "error_code": "unauthorized"})
        scope = scope_of.get(path)
        if scope not in granted:
            return httpx.Response(403, json={
                "error": f"Token is missing the '{scope}' scope",
                "error_code": info_code, "retryable": False})
        if path == "/api/v1/dosbox/info":
            return httpx.Response(200, json={
                "version": "0.84-vc1", "mcp_protocol": "1.16",
                "features": {"input": True}, "instance_id": "a" * 32})
        return httpx.Response(200, json={"status": "ok"})
    return httpx.MockTransport(handler)


class TestAttachRefusals:
    def _conn(self, transport, token=TOKEN):
        config = Config(base_url="http://127.0.0.1:8386", token=token)
        return Connection(config, transport=transport)

    def test_a_token_without_read_scope_attaches_through_hello(self):
        conn = self._conn(_scoped_engine({"input"}))
        conn.ensure_connected()
        assert conn.connected
        assert conn.effective_protocol == "1.16"
        assert conn.features_known is False
        assert conn.features == {}
        status = conn.status()
        assert status["features_known"] is False
        assert "read scope" in status["note"]
        assert status["engine_version"] == "0.84-vc1"

    def test_feature_gated_tools_are_left_to_the_engine_then(self):
        conn = self._conn(_scoped_engine({"input"}))
        typed = guard(conn, lambda args: conn.post(
            "/api/v1/input/type", json={"text": "dir"}),
            feature="input", tool_name="input_type")({})
        assert typed == {"status": "ok"}

        # A call the token is not scoped for gets the engine's own code.
        refused = guard(conn, lambda args: conn.get("/api/v1/status"),
                        feature="memory", tool_name="mem_read")({})
        assert refused.isError
        assert refused.structuredContent["error_code"] == "insufficient_scope"
        assert refused.structuredContent["http_status"] == 403
        assert "webserver_token_scopes" in refused.content[0].text

    def test_a_full_token_still_reads_info_and_gates_on_features(self):
        seen = []
        conn = self._conn(_scoped_engine({"read", "input"}, seen=seen))
        conn.ensure_connected()
        assert conn.features_known is True
        assert conn.features == {"input": True}
        assert "/api/v1/hello" not in seen
        assert "features_known" not in conn.status()
        result = guard(conn, lambda args: "unreachable", feature="memory",
                       tool_name="mem_read")({})
        assert result.isError
        assert result.structuredContent["error_code"] == "feature_disabled"

    def test_a_wrong_token_is_not_let_in_through_the_public_hello(self):
        conn = self._conn(_scoped_engine({"input"}), token="f" * 64)
        with pytest.raises(NotConnected):
            conn.ensure_connected()
        assert not conn.connected

    def test_attach_exact_also_rejects_a_wrong_token(self):
        conn = self._conn(_scoped_engine({"input"}))
        with pytest.raises(NotConnected, match="rejected the spawn token"):
            conn.attach_exact("f" * 64)
        assert not conn.connected
        assert conn.attach_exact(TOKEN)["mcp_protocol"] == "1.16"

    def test_no_hello_route_means_the_scope_refusal_is_reported(self):
        conn = self._conn(_scoped_engine({"input"}, hello=False))
        result = guard(conn, lambda args: "unreachable",
                       tool_name="dosbox_status")({})
        assert result.isError
        assert not conn.connected
        assert result.structuredContent["error_code"] == "insufficient_scope"
        assert result.structuredContent["http_status"] == 403
        text = result.content[0].text
        assert "missing the 'read' scope" in text
        assert "webserver_token_scopes" in text

    @pytest.mark.parametrize("bad_hello", [
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"name": "x", "version": "y"}),
        httpx.Response(200, content=b"<html>", headers={
            "content-type": "text/html"}),
        httpx.Response(200, content=b"{broken", headers={
            "content-type": "application/json"}),
        httpx.Response(200, json={"mcp_protocol": "2.0"}),
        httpx.Response(200, json={"mcp_protocol": {"deep": 1}}),
    ])
    def test_a_hello_that_is_no_handshake_does_not_attach(self, bad_hello):
        def handler(request):
            if request.url.path == "/api/v1/hello":
                return bad_hello
            return httpx.Response(403, json={
                "error": "Token is missing the 'read' scope",
                "error_code": "insufficient_scope"})

        conn = self._conn(httpx.MockTransport(handler))
        with pytest.raises(NotConnected):
            conn.ensure_connected()
        assert not conn.connected

    def test_hello_fields_beyond_the_three_are_not_taken_over(self):
        def handler(request):
            if request.url.path == "/api/v1/hello":
                return httpx.Response(200, json={
                    "name": "e", "version": "v", "mcp_protocol": "1.16",
                    "features": {"memory": True}, "instance_id": "x",
                    "capabilities": {"memory": {"state": "on"}}})
            return httpx.Response(403, json={
                "error": "no", "error_code": "insufficient_scope"})

        conn = self._conn(httpx.MockTransport(handler))
        conn.ensure_connected()
        assert conn.features_known is False
        assert conn.features == {}
        assert conn.capabilities == {}
        assert conn.status()["instance_id"] is None

    @pytest.mark.parametrize("code, expected", [
        ("forbidden_host", "127.0.0.1"),
        ("forbidden_origin", "Origin"),
        ("forbidden_fetch_site", "Sec-Fetch-Site"),
    ])
    def test_a_403_on_attach_keeps_its_code_and_hint(self, code, expected):
        seen = []

        def handler(request):
            seen.append(request.url.path)
            return httpx.Response(403, json={
                "error": "Forbidden", "error_code": code,
                "retryable": False})

        conn = self._conn(httpx.MockTransport(handler))
        result = guard(conn, lambda args: "unreachable",
                       tool_name="dosbox_status")({})
        assert result.isError
        assert result.structuredContent["error_code"] == code
        assert result.structuredContent["http_status"] == 403
        text = result.content[0].text
        assert "attach to http://127.0.0.1:8386 failed: Forbidden" in text
        assert expected in text
        assert "bridge_start" not in text
        # Only insufficient_scope falls back to hello.
        assert "/api/v1/hello" not in seen

    def test_an_attach_refusal_without_a_known_code_keeps_the_generic_hint(self):
        def handler(request):
            return httpx.Response(500, json={"error": "boom"})

        conn = self._conn(httpx.MockTransport(handler))
        result = guard(conn, lambda args: "unreachable", tool_name="t")({})
        assert result.structuredContent["error_code"] == "not_connected"
        assert result.structuredContent["http_status"] == 500
        assert "bridge_status" in result.content[0].text

    def test_detach_forgets_the_scope_limited_state(self):
        conn = self._conn(_scoped_engine({"input"}))
        conn.ensure_connected()
        conn.detach()
        assert conn.features_known is True
        assert "note" not in conn.status()

    def test_a_401_on_attach_keeps_its_code_but_not_the_reconnect_hint(self):
        # "bridge_connect will re-attach" is no advice for a failed
        # attach: that is what just failed.
        refused = _make_conn()._attach_refused(
            DosboxError(401, "unauthorized", "Unauthorized"))
        result = call_error_result(refused, tool="t")
        assert result.structuredContent["error_code"] == "unauthorized"
        assert result.structuredContent["http_status"] == 401
        assert "bridge_status" in result.content[0].text
        assert "re-attach" not in result.content[0].text
