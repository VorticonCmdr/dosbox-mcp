# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import asyncio
import json

import jsonschema
import mcp.types as types
import pytest

from dosbox_mcp.config import Config
from dosbox_mcp.connection import Connection
from dosbox_mcp.server import build_server
from dosbox_mcp.tools.dos_io_trace import _read, _start, _stop

ROUTE = "/api/v1/dos/io_trace"


class _FakeClient:
    def __init__(self, response=None):
        self._response = response
        self.last_method = None
        self.last_path = None
        self.last_kwargs = None

    def get(self, path, **kwargs):
        self.last_method = "get"
        self.last_path = path
        self.last_kwargs = kwargs
        return self._response

    def post(self, path, **kwargs):
        self.last_method = "post"
        self.last_path = path
        self.last_kwargs = kwargs
        return self._response

    def delete(self, path, **kwargs):
        self.last_method = "delete"
        self.last_path = path
        self.last_kwargs = kwargs
        return self._response


def _tools(mode="full"):
    config = Config(base_url="http://127.0.0.1:8386", token=None)
    server = build_server(Connection(config), mode=mode)
    handler = server.request_handlers[types.ListToolsRequest]
    result = asyncio.run(handler(types.ListToolsRequest(method="tools/list")))
    return {tool.name: tool for tool in result.root.tools}, server


def test_start_without_a_limit_sends_no_body():
    client = _FakeClient({"status": "ok", "limit": 4096})

    result = _start(client, {})

    assert client.last_method == "post"
    assert client.last_path == ROUTE
    assert "json" not in client.last_kwargs
    assert json.loads(result[0].text) == {"status": "ok", "limit": 4096}


def test_start_forwards_the_limit():
    client = _FakeClient({"status": "ok", "limit": 500})

    _start(client, {"limit": 500})

    assert client.last_kwargs["json"] == {"limit": 500}


def test_read_without_arguments_sends_no_query():
    response = {"active": False, "saved": 0, "records": []}
    client = _FakeClient(response)

    result = _read(client, {})

    assert client.last_method == "get"
    assert client.last_path == ROUTE
    assert client.last_kwargs["params"] is None
    assert json.loads(result[0].text) == response


def test_read_forwards_since_and_count():
    client = _FakeClient({"records": []})

    _read(client, {"since": 256, "count": 16})

    assert client.last_kwargs["params"] == {"since": 256, "count": 16}


def test_read_keeps_a_since_of_zero():
    client = _FakeClient({"records": []})

    _read(client, {"since": 0})

    assert client.last_kwargs["params"] == {"since": 0}


def test_stop_deletes_with_no_body():
    response = {"status": "ok", "was_active": True, "discarded": 3}
    client = _FakeClient(response)

    result = _stop(client)

    assert client.last_method == "delete"
    assert client.last_path == ROUTE
    assert client.last_kwargs == {}
    assert json.loads(result[0].text) == response


def test_tools_are_registered_behind_the_engine_feature():
    tools, server = _tools()
    features = server.registered_tool_features()

    for name in ("dos_io_trace_start", "dos_io_trace_read", "dos_io_trace_stop"):
        assert name in tools
        assert features[name] == "dos_io_trace"


def test_only_reading_is_read_only():
    tools, _ = _tools()

    assert tools["dos_io_trace_read"].annotations.readOnlyHint is True
    assert tools["dos_io_trace_start"].annotations.readOnlyHint is False
    assert tools["dos_io_trace_stop"].annotations.readOnlyHint is False
    assert tools["dos_io_trace_stop"].annotations.idempotentHint is True
    assert tools["dos_io_trace_start"].annotations.destructiveHint is False


@pytest.mark.parametrize("mode", ["observe", "interact"])
def test_restricted_modes_can_read_but_not_start_or_stop(mode):
    tools, _ = _tools(mode)

    assert "dos_io_trace_read" in tools
    assert "dos_io_trace_start" not in tools
    assert "dos_io_trace_stop" not in tools


@pytest.mark.parametrize("tool,arguments", [
    ("dos_io_trace_start", {}),
    ("dos_io_trace_start", {"limit": 1}),
    ("dos_io_trace_start", {"limit": 4096}),
    ("dos_io_trace_read", {}),
    ("dos_io_trace_read", {"since": 0, "count": 1}),
    ("dos_io_trace_read", {"since": 4096, "count": 256}),
    ("dos_io_trace_stop", {}),
])
def test_schemas_accept_what_the_engine_accepts(tool, arguments):
    tools, _ = _tools()
    jsonschema.validate(instance=arguments, schema=tools[tool].inputSchema)


@pytest.mark.parametrize("tool,arguments", [
    ("dos_io_trace_start", {"limit": 0}),
    ("dos_io_trace_start", {"limit": -1}),
    ("dos_io_trace_start", {"limit": 4097}),
    ("dos_io_trace_start", {"limit": "5"}),
    ("dos_io_trace_start", {"limit": 1.5}),
    ("dos_io_trace_start", {"path": "/tmp/journal.csv"}),
    ("dos_io_trace_read", {"since": -1}),
    ("dos_io_trace_read", {"since": 4097}),
    ("dos_io_trace_read", {"count": 0}),
    ("dos_io_trace_read", {"count": 257}),
    ("dos_io_trace_read", {"since": "0"}),
    ("dos_io_trace_read", {"offset": 3}),
])
def test_schemas_refuse_what_the_engine_refuses(tool, arguments):
    tools, _ = _tools()
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=arguments, schema=tools[tool].inputSchema)
