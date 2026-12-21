# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json

import jsonschema
import pytest

from dosbox_mcp.tools.wait import _wait_for


class _FakeClient:
    def __init__(self, response):
        self._response = response
        self.last_path = None
        self.last_kwargs = None

    def post(self, path, **kwargs):
        self.last_path = path
        self.last_kwargs = kwargs
        return self._response


def test_posts_the_args_straight_through_as_the_json_body():
    client = _FakeClient({"satisfied": True, "reason": "matched", "for": "text"})
    args = {"for": "text", "pattern": "C:\\>"}

    _wait_for(client, args)

    assert client.last_path == "/api/v1/wait"
    assert client.last_kwargs["json"] == args


def test_default_timeout_gives_five_seconds_of_transport_slack():
    client = _FakeClient({"satisfied": False, "reason": "timeout", "for": "frames"})

    _wait_for(client, {"for": "frames", "count": 1})

    assert client.last_kwargs["timeout"] == 10.0


def test_explicit_timeout_ms_is_converted_to_seconds_plus_slack():
    client = _FakeClient({"satisfied": False, "reason": "timeout", "for": "text"})

    _wait_for(client, {"for": "text", "pattern": "x", "timeout_ms": 12000})

    assert client.last_kwargs["timeout"] == 17.0


def test_returns_the_response_as_readable_json():
    response = {"satisfied": True, "reason": "matched", "for": "replay_done"}
    client = _FakeClient(response)

    result = _wait_for(client, {"for": "replay_done"})

    assert len(result) == 1
    parsed = json.loads(result[0].text)
    assert parsed == response


HASH = "9a3f0000abcd1234"


def _wait_schema():
    from dosbox_mcp.tools import wait

    captured = {}

    def add_tool(name, schema=None, **kwargs):
        captured[name] = schema

    wait.register(server=None, client=None, add_tool=add_tool)
    return captured["wait_for"]


def _validates(instance):
    try:
        jsonschema.validate(instance=instance, schema=_wait_schema())
        return True
    except jsonschema.ValidationError:
        return False


@pytest.mark.parametrize("given", [HASH, "0x" + HASH, "0X" + HASH.upper()])
def test_baseline_hash_goes_out_as_sixteen_bare_hex_digits(given):
    client = _FakeClient({"satisfied": True})
    args = {"for": "screen_change", "baseline_hash": given}
    assert _validates(args)

    _wait_for(client, args)

    sent = client.last_kwargs["json"]["baseline_hash"]
    assert len(sent) == 16
    assert sent.lower() == HASH
    # The caller's arguments are not modified.
    assert args["baseline_hash"] == given


def test_the_hash_screen_text_prints_round_trips_into_wait_for():
    from dosbox_mcp.tools.screen import _screen_text

    class Screen:
        def get(self, path, **kwargs):
            return {"text": "C:\\>\n", "columns": 80, "rows": 25,
                    "bios_mode": 3, "cursor_row": 0, "cursor_col": 3,
                    "is_text_mode": True, "text_hash": HASH}

    header = _screen_text(Screen())[0].text.splitlines()[0]
    printed = header.split("hash ", 1)[1].split()[0]
    assert printed == "0x" + HASH

    client = _FakeClient({"satisfied": True})
    _wait_for(client, {"for": "screen_change", "baseline_hash": printed})
    assert client.last_kwargs["json"]["baseline_hash"] == HASH


@pytest.mark.parametrize("bad", [
    "", "0x", HASH[:-1], HASH + "0", "0x" + HASH + "0", "g" * 16,
    "0x0x" + HASH[4:], " " + HASH, HASH + "\n", "W/\"" + HASH + "\"",
])
def test_a_malformed_baseline_hash_is_refused_before_any_request(bad):
    client = _FakeClient({"satisfied": True})
    result = _wait_for(client, {"for": "screen_change", "baseline_hash": bad})
    assert result.isError
    assert "baseline_hash" in result.content[0].text
    assert client.last_path is None


def test_schema_refuses_a_malformed_baseline_hash():
    assert not _validates({"for": "screen_change", "baseline_hash": "0x12"})
    assert not _validates({"for": "screen_change", "baseline_hash": 5})


def test_frame_count_is_bounded_like_the_engine():
    assert _validates({"for": "frames", "count": 1})
    assert _validates({"for": "frames", "count": 100000})
    assert not _validates({"for": "frames", "count": 0})
    assert not _validates({"for": "frames", "count": -5})
    assert not _validates({"for": "frames", "count": 100001})


def test_memory_value_is_unsigned_32_bit():
    base = {"for": "memory", "addr": 0x400}
    assert _validates({**base, "value": 0})
    assert _validates({**base, "value": 0xFFFFFFFF, "width": 4})
    assert not _validates({**base, "value": -1})
    assert not _validates({**base, "value": 0x100000000})
