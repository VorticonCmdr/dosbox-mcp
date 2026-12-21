# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json

import pytest

from dosbox_mcp.tools.input import (
    MAX_TYPED_TEXT_CHARS,
    _input_key,
    _input_sequence,
    _input_type,
    _mouse_position,
    _mouse_set_position,
    _record_pause,
    _record_start,
    _record_status,
    _record_stop,
    _recording_delete,
    _recordings_list,
    _replay_cancel,
    _replay_status,
)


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


def test_input_sequence_forwards_events():
    client = _FakeClient({"status": "ok", "events_scheduled": 1})

    _input_sequence(client, {"events": [{"type": "key", "key": "KBD_a"}]})

    assert client.last_kwargs["json"] == {
        "events": [{"type": "key", "key": "KBD_a"}]}


def test_input_sequence_forwards_recording_not_events():
    client = _FakeClient({"status": "ok", "events_scheduled": 3})

    _input_sequence(client, {"recording": "install-run-1"})

    assert client.last_kwargs["json"] == {"recording": "install-run-1"}


def test_input_sequence_refuses_both_events_and_recording():
    client = _FakeClient({"status": "ok"})

    result = _input_sequence(
        client, {"events": [{"key": "KBD_a"}], "recording": "x"})

    assert result.isError
    assert "exactly one" in result.content[0].text
    assert client.last_method is None


def test_input_sequence_refuses_neither_events_nor_recording():
    client = _FakeClient({"status": "ok"})

    result = _input_sequence(client, {})

    assert result.isError
    assert "exactly one" in result.content[0].text
    assert client.last_method is None


def test_input_type_posts_text_to_the_type_route():
    client = _FakeClient({"status": "ok"})

    _input_type(client, {"text": "hello"})

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/input/type"
    assert client.last_kwargs["json"] == {"text": "hello"}


def test_input_type_forwards_cps_when_given():
    client = _FakeClient({"status": "ok"})

    _input_type(client, {"text": "hi", "cps": 30})

    assert client.last_kwargs["json"] == {"text": "hi", "cps": 30}


def test_input_type_omits_cps_when_not_given():
    client = _FakeClient({"status": "ok"})

    _input_type(client, {"text": "hi"})

    assert "cps" not in client.last_kwargs["json"]


def test_input_key_default_press_sends_press_and_release_via_sequence_route():
    client = _FakeClient({"status": "ok", "events_scheduled": 2})

    _input_key(client, {"key": "KBD_a"})

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/input/sequence"
    assert client.last_kwargs["json"] == {"events": [
        {"type": "key", "key": "KBD_a", "pressed": True},
        {"type": "key", "key": "KBD_a", "pressed": False},
    ]}


def test_input_key_explicit_release_sends_only_the_release_event():
    client = _FakeClient({"status": "ok", "events_scheduled": 1})

    _input_key(client, {"key": "KBD_a", "pressed": False})

    assert client.last_kwargs["json"] == {"events": [
        {"type": "key", "key": "KBD_a", "pressed": False},
    ]}


def test_replay_status_gets_the_status_route():
    response = {"active": False, "engine": "none", "total": 0,
                "dispatched": 0, "remaining": 0, "elapsed_ms": 0,
                "drift_ms": 0, "current_frame": 1234}
    client = _FakeClient(response)

    result = _replay_status(client)

    assert client.last_method == "get"
    assert client.last_path == "/api/v1/input/replay/status"
    assert json.loads(result[0].text) == response


def test_replay_cancel_deletes_with_no_body():
    client = _FakeClient({"cancelled": True})

    result = _replay_cancel(client)

    assert client.last_method == "delete"
    assert client.last_path == "/api/v1/input/replay"
    assert "json" not in client.last_kwargs
    assert json.loads(result[0].text) == {"cancelled": True}


def test_mouse_position_gets_the_mouse_route():
    response = {"driver_started": True, "x": 320, "y": 96,
                "buttons": {"left": False, "right": False, "middle": False}}
    client = _FakeClient(response)

    result = _mouse_position(client)

    assert client.last_method == "get"
    assert client.last_path == "/api/v1/input/mouse"
    assert json.loads(result[0].text) == response


def test_mouse_set_position_forwards_x_and_y():
    client = _FakeClient({"status": "ok", "x": 160, "y": 100})

    _mouse_set_position(client, {"x": 160, "y": 100})

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/input/mouse"
    assert client.last_kwargs["json"] == {"x": 160, "y": 100}


def test_record_start_posts_with_no_body():
    client = _FakeClient({"status": "recording"})

    result = _record_start(client)

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/input/record/start"
    assert "json" not in client.last_kwargs
    assert json.loads(result[0].text) == {"status": "recording"}


def test_record_pause_posts_with_no_body():
    client = _FakeClient({"status": "paused"})

    _record_pause(client)

    assert client.last_path == "/api/v1/input/record/pause"


def test_record_status_gets_the_status_route():
    client = _FakeClient({"recording": False})

    _record_status(client)

    assert client.last_method == "get"
    assert client.last_path == "/api/v1/input/record/status"


def test_record_stop_with_no_args_has_no_query_string():
    client = _FakeClient({"event_count": 0})

    _record_stop(client, {})

    assert client.last_path == "/api/v1/input/record/stop"


def test_record_stop_encodes_name_in_the_query_string():
    client = _FakeClient({"event_count": 0, "name": "run-1"})

    _record_stop(client, {"name": "run-1"})

    assert client.last_path == "/api/v1/input/record/stop?name=run-1"


def test_record_stop_include_events_false_adds_query_param():
    client = _FakeClient({"event_count": 0})

    _record_stop(client, {"name": "run-1", "include_events": False})

    assert "name=run-1" in client.last_path
    assert "include_events=false" in client.last_path


def test_record_stop_include_events_true_omits_the_param():
    client = _FakeClient({"event_count": 0})

    _record_stop(client, {"include_events": True})

    assert client.last_path == "/api/v1/input/record/stop"


def test_recordings_list_gets_the_recordings_route():
    response = {"recordings": [{"name": "a", "event_count": 5}]}
    client = _FakeClient(response)

    result = _recordings_list(client)

    assert client.last_method == "get"
    assert client.last_path == "/api/v1/input/recordings"
    assert json.loads(result[0].text) == response


def test_recording_delete_url_encodes_the_name():
    client = _FakeClient({"status": "deleted", "name": "a b"})

    _recording_delete(client, {"name": "a b"})

    assert client.last_method == "delete"
    assert client.last_path == "/api/v1/input/recordings/a%20b"


def test_input_type_counts_bytes_not_characters():
    # 4096 two-byte characters pass the schema's maxLength (characters)
    # but are 8192 bytes, twice what the engine takes.
    client = _FakeClient({"status": "ok"})
    result = _input_type(client, {"text": "\u00e9" * MAX_TYPED_TEXT_CHARS})
    assert result.isError
    assert "8192 bytes" in result.content[0].text
    assert result.structuredContent["error_code"] == "invalid_argument"
    assert client.last_path is None


def test_input_type_accepts_text_at_the_byte_limit():
    client = _FakeClient({"status": "ok"})
    _input_type(client, {"text": "a" * MAX_TYPED_TEXT_CHARS})
    assert client.last_path == "/api/v1/input/type"
    half = MAX_TYPED_TEXT_CHARS // 2
    _input_type(client, {"text": "\u00e9" * half})
    assert len(client.last_kwargs["json"]["text"]) == half


def test_input_type_refuses_one_byte_over_the_limit():
    client = _FakeClient({"status": "ok"})
    text = "a" * (MAX_TYPED_TEXT_CHARS - 1) + "\u00e9"
    assert _input_type(client, {"text": text}).isError
    assert client.last_path is None


@pytest.mark.parametrize("key", ["KBD_NONE", "kbd_none", "KBD_None"])
def test_input_key_refuses_the_no_key_placeholder(key):
    client = _FakeClient({"status": "ok"})
    result = _input_key(client, {"key": key})
    assert result.isError
    assert "presses nothing" in result.content[0].text
    assert client.last_path is None


def test_input_sequence_refuses_an_event_with_the_no_key_placeholder():
    client = _FakeClient({"status": "ok"})
    result = _input_sequence(client, {"events": [
        {"key": "KBD_a"},
        {"type": "key", "key": "KBD_NONE", "pressed": False},
    ]})
    assert result.isError
    assert result.structuredContent["tool"] == "input_sequence"
    assert client.last_path is None


def test_input_sequence_still_sends_ordinary_keys_and_mouse_events():
    client = _FakeClient({"status": "ok"})
    events = [{"key": "KBD_a"}, {"type": "mouse_move", "x_rel": 1, "y_rel": 0}]
    _input_sequence(client, {"events": events})
    assert client.last_kwargs["json"] == {"events": events}


def test_no_tool_text_offers_the_no_key_placeholder():
    from dosbox_mcp.tools import input as input_tools

    seen = []

    def add_tool(name, description="", schema=None, **kwargs):
        seen.append(description + json.dumps(schema))

    input_tools.register(server=None, client=None, add_tool=add_tool)
    assert seen
    assert not any("KBD_NONE" in text for text in seen)
