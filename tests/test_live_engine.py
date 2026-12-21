# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

"""Live-engine smoke tests: spawn a real dosbox-automation binary and
talk to it over the real HTTP API, instead of a FakeClient.

Every other test in this suite exercises request-shape correctness
against a stand-in transport. These prove the seam between the bridge
and a real engine actually works: InstanceManager can spawn it,
Connection can authenticate against it, a real tool round-trips through
real dispatch, and stop() actually terminates the process.

Skipped unless DOSBOX_BIN points at a dosbox-automation binary (same
convention as the engine repo's own tests/run-e2e.py) - CI here has no
way to build or fetch one, see docs/mcp-plan.md item 4.3.
"""

import os
import socket
from pathlib import Path

import pytest

from dosbox_mcp.config import Config
from dosbox_mcp.connection import Connection
from dosbox_mcp.lifecycle import InstanceManager

pytestmark = pytest.mark.skipif(
    not os.environ.get("DOSBOX_BIN"),
    reason="live engine tests need DOSBOX_BIN set to a dosbox-automation binary",
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _make_attach(conn):
    """Same authenticated spawn-identity check server.py wires into
    bridge_start - a live fixture should prove the real path, not a
    simplified stand-in for it."""
    def attach(base_url, token):
        conn.detach()
        conn.config.token = token
        conn.ensure_connected()
        return conn.engine_info
    return attach


def _live_config(port: int) -> Config:
    return Config(
        base_url=f"http://127.0.0.1:{port}",
        binary=Path(os.environ["DOSBOX_BIN"]),
        port=port,
        headless=True,
    )


@pytest.fixture
def live():
    """Spawns an isolated dosbox-automation instance via the same
    InstanceManager bridge_start uses, and returns (conn, manager) both
    already attached.

    Headless via lifecycle.py's own SDL_VIDEODRIVER=dummy - the engine
    has no dedicated --headless flag (confirmed against both repos).
    Individual tests may call manager.stop() themselves (e.g. to assert
    on teardown); the fixture only stops what is still running after.
    """
    config = _live_config(_free_port())
    conn = Connection(config)
    manager = InstanceManager(config, attach=_make_attach(conn))
    manager.start(deadline_seconds=30.0)
    yield conn, manager
    if manager.running:
        manager.stop()
    conn.detach()


class TestLiveEngine:
    def test_connect_authenticates_against_the_real_engine(self, live):
        conn, _manager = live
        status = conn.status()
        assert status["connected"] is True
        assert status["token"] == "present"
        assert status["engine_name"]

    def test_a_real_read_tool_round_trips_through_real_dispatch(self, live):
        conn, _manager = live
        state = conn.get("/api/v1/cpu/state")
        assert "registers" in state
        assert "eax" in state["registers"]

    def test_stop_actually_terminates_the_spawned_process(self, live):
        _conn, manager = live
        assert manager.running is True
        pid = manager.pid
        manager.stop()
        assert manager.running is False
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def _call_tool(conn, name, arguments):
    """One tool call through the real server dispatch, as a client
    makes it. Returns the CallToolResult."""
    import asyncio

    import mcp.types as types

    from dosbox_mcp.server import build_server

    server = build_server(conn, mode="full")
    handler = server.request_handlers[types.CallToolRequest]
    request = types.CallToolRequest(
        method="tools/call",
        params=types.CallToolRequestParams(name=name, arguments=arguments))
    return asyncio.run(handler(request)).root


class TestLiveToolContracts:
    """What the tool descriptions promise, against whatever engine
    DOSBOX_BIN is: each test accepts the answers of engines on either
    side of a protocol change it covers."""

    def test_an_engine_refusal_carries_its_code_and_status(self, live, tmp_path):
        conn, _manager = live
        result = _call_tool(conn, "drive_mount",
                            {"drive": "D", "path": str(tmp_path)})
        assert result.isError
        structured = result.structuredContent
        assert structured["http_status"] in (400, 403)
        assert structured["error_code"] not in ("unknown", "not_connected")
        assert structured["route"] == "POST /api/v1/drive/mount"
        trailer = result.content[0].text.splitlines()[-1]
        assert trailer == (
            f"[error_code={structured['error_code']} "
            f"http_status={structured['http_status']} retryable=false]")

    def test_mcb_type_is_a_letter(self, live):
        import json

        conn, _manager = live
        result = _call_tool(conn, "dos_memory_map", {})
        assert not result.isError, result.content[0].text
        blocks = json.loads(result.content[0].text)["blocks"]
        assert blocks
        assert {block["type"] for block in blocks} <= {"M", "Z"}

    def test_screen_text_hash_is_accepted_by_wait_for(self, live):
        import json
        import time

        conn, _manager = live
        printed = None
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            header = _call_tool(conn, "screen_text", {}) \
                .content[0].text.splitlines()[0]
            if "hash " in header:
                printed = header.split("hash ", 1)[1].split()[0]
                break
            time.sleep(0.2)
        assert printed is not None, "the guest never reached a text mode"
        assert printed.startswith("0x")
        result = _call_tool(conn, "wait_for", {
            "for": "screen_change", "baseline_hash": printed,
            "timeout_ms": 200})
        assert not result.isError, result.content[0].text
        assert json.loads(result.content[0].text)["reason"] in (
            "matched", "timeout")

    def test_a_32_bit_offset_is_not_a_schema_error(self, live):
        conn, _manager = live
        result = _call_tool(conn, "debug_disassemble", {
            "segment": 0, "offset": 0x00010000, "count": 1})
        text = result.content[0].text
        assert "Input validation error" not in text
        if result.isError:
            # Out of emulated memory or unmapped is the engine's call.
            assert result.structuredContent["http_status"] in (400, 409)

    def test_the_no_key_placeholder_is_refused(self, live):
        conn, _manager = live
        result = _call_tool(conn, "input_key", {"key": "KBD_NONE"})
        assert result.isError
        assert result.structuredContent["error_code"] == "invalid_argument"

    def test_dos_io_trace_round_trip(self, live):
        import json

        conn, _manager = live
        info = conn.get("/api/v1/dosbox/info")
        if not info.get("features", {}).get("dos_io_trace"):
            pytest.skip("engine has no DOS I/O journal")

        def call(name, arguments):
            result = _call_tool(conn, name, arguments)
            assert not result.isError, result.content[0].text
            return json.loads(result.content[0].text)

        started = call("dos_io_trace_start", {"limit": 8})
        assert started["active"] is True
        assert started["limit"] == 8

        again = _call_tool(conn, "dos_io_trace_start", {})
        assert again.isError
        assert again.structuredContent["http_status"] == 409
        assert again.structuredContent["error_code"] == "io_trace_active"

        # The shell at its prompt makes no INT 21h reads, so the journal
        # stays empty; the shape is what is checked here.
        journal = call("dos_io_trace_read", {"since": 0, "count": 4})
        assert journal["active"] is True
        assert journal["session_id"] == started["session_id"]
        assert journal["dropped"] == 0
        assert journal["next_since"] == journal["since"] + len(journal["records"])

        stopped = call("dos_io_trace_stop", {})
        assert stopped["was_active"] is True
        assert call("dos_io_trace_stop", {})["was_active"] is False
        assert call("dos_io_trace_read", {})["active"] is False
