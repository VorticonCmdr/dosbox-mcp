# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json

import pytest

from dosbox_mcp.tools.debug import (
    _backtrace,
    _breakpoint_add,
    _breakpoint_delete,
    _breakpoint_list,
    _call,
    _continue,
    _disassemble,
    _pause,
    _run_to,
    _status,
    _step,
    _step_out,
    _step_over,
    _wait,
    _watch_add,
    _watch_delete,
    _watch_list,
)


class _FakeClient:
    def __init__(self, response):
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


def test_posts_the_args_straight_through_as_query_params():
    client = _FakeClient({"satisfied": True, "reason": "breakpoint", "stop_id": 2})
    args = {"since_stop_id": 1, "timeout_ms": 3000}

    _wait(client, args)

    assert client.last_path == "/api/v1/debug/wait"
    assert client.last_kwargs["params"] == args


def test_default_timeout_gives_five_seconds_of_transport_slack():
    client = _FakeClient({"satisfied": False, "reason": "timeout"})

    _wait(client, {"since_stop_id": 0})

    assert client.last_kwargs["timeout"] == 10.0


def test_explicit_timeout_ms_is_converted_to_seconds_plus_slack():
    client = _FakeClient({"satisfied": False})

    _wait(client, {"since_stop_id": 0, "timeout_ms": 12000})

    assert client.last_kwargs["timeout"] == 17.0


def test_returns_the_response_as_readable_json():
    response = {"satisfied": True, "reason": "step", "stop_id": 5}
    client = _FakeClient(response)

    result = _wait(client, {"since_stop_id": 4})

    assert len(result) == 1
    parsed = json.loads(result[0].text)
    assert parsed == response


def test_step_posts_args_straight_through_as_the_json_body():
    client = _FakeClient({"status": "ok", "debugging": True})

    _step(client, {"count": 10})

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/debug/step"
    assert client.last_kwargs["json"] == {"count": 10}


def test_step_with_no_args_posts_an_empty_body():
    client = _FakeClient({"status": "ok", "debugging": True})

    _step(client, {})

    assert client.last_kwargs["json"] == {}


def test_step_passes_a_pending_answer_through_without_a_stop():
    # The engine waits up to 2 s for the step's stop; past that it
    # answers 'pending' and the caller polls debug_wait with
    # resumed_from_stop_id. Annotation must cope with the missing stop.
    response = {"status": "pending", "debugging": False,
                "resumed_from_stop_id": 7}
    client = _FakeClient(response)

    result = _step(client, {}, annotate=lambda seg, off: "sym")

    assert json.loads(result[0].text) == response


def test_step_over_passes_a_pending_fallback_step_through():
    response = {"status": "pending", "stepped_over": False,
                "debugging": False, "resumed_from_stop_id": 7}
    client = _FakeClient(response)

    result = _step_over(client, annotate=lambda seg, off: "sym")

    assert json.loads(result[0].text) == response


def test_wait_without_since_stop_id_sends_none():
    # Left to the engine on purpose: it returns the current stop when
    # paused and waits for the next one when running. A bridge-side
    # default of 0 would bring back the pre-1.16 "last stop, however
    # old" answer.
    client = _FakeClient({"satisfied": False})

    _wait(client, {"timeout_ms": 1000})

    assert client.last_kwargs["params"] == {"timeout_ms": 1000}


def test_step_over_posts_with_no_body():
    client = _FakeClient({"status": "ok", "stepped_over": True})

    _step_over(client)

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/debug/step_over"


def test_continue_posts_with_no_body():
    client = _FakeClient({"status": "ok", "debugging": False,
                          "resumed_from_stop_id": 3})

    _continue(client)

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/debug/continue"


def test_run_to_posts_segment_and_offset_straight_through():
    client = _FakeClient({"status": "ok", "resumed_from_stop_id": 3})
    args = {"segment": 0x1000, "offset": 0x50}

    _run_to(client, args)

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/debug/run_to"
    assert client.last_kwargs["json"] == args


def test_breakpoint_add_posts_args_straight_through_including_condition_and_ignore_count():
    client = _FakeClient({"status": "ok", "id": 1})
    args = {
        "type": "execute",
        "segment": 0x1000,
        "offset": 0x50,
        "ignore_count": 5,
        "condition": {"register": "eax", "op": "eq", "value": 0x4C00},
    }

    _breakpoint_add(client, args)

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/debug/breakpoints"
    assert client.last_kwargs["json"] == args


def test_breakpoint_add_posts_a_memory_trigger_straight_through():
    client = _FakeClient({"status": "ok", "id": 2, "trigger": "read"})
    args = {"type": "memory", "segment": 0, "offset": 0x100, "trigger": "read"}

    _breakpoint_add(client, args)

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/debug/breakpoints"
    assert client.last_kwargs["json"] == args


def test_breakpoint_list_gets_the_breakpoints_route_with_no_body():
    client = _FakeClient({"breakpoints": [], "count": 0})

    result = _breakpoint_list(client)

    assert client.last_method == "get"
    assert client.last_path == "/api/v1/debug/breakpoints"
    assert json.loads(result[0].text) == {"breakpoints": [], "count": 0}


def test_watch_add_posts_args_straight_through():
    client = _FakeClient(
        {"status": "ok", "name": "hp", "address": 0x1234, "hasValue": True, "value": 100}
    )
    args = {"name": "hp", "segment": 0x0, "offset": 0x1234}

    _watch_add(client, args)

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/debug/watches"
    assert client.last_kwargs["json"] == args


def test_watch_list_gets_the_watches_route_with_no_body():
    client = _FakeClient({"watches": [], "count": 0})

    result = _watch_list(client)

    assert client.last_method == "get"
    assert client.last_path == "/api/v1/debug/watches"
    assert json.loads(result[0].text) == {"watches": [], "count": 0}


def test_watch_delete_with_address_sends_only_address():
    client = _FakeClient({"status": "removed", "address": 0x1234})

    _watch_delete(client, {"address": 0x1234})

    assert client.last_kwargs["json"] == {"address": 0x1234}


def test_watch_delete_with_no_args_sends_no_body():
    client = _FakeClient({"status": "cleared"})

    _watch_delete(client, {})

    assert "json" not in client.last_kwargs


def test_disassemble_builds_the_path_from_segment_offset_and_count():
    client = _FakeClient({"instructions": [], "truncated": False})

    _disassemble(client, {"segment": 0xF000, "offset": 0x100, "count": 10})

    assert client.last_method == "get"
    assert client.last_path == "/api/v1/debug/disassemble/61440/256/10"


def test_step_out_posts_with_no_body():
    client = _FakeClient({"status": "ok", "resumed_from_stop_id": 3})

    _step_out(client)

    assert client.last_method == "post"
    assert client.last_path == "/api/v1/debug/step_out"


def test_backtrace_passes_max_frames_as_a_query_param():
    client = _FakeClient({"frames": [], "stopped_reason": "bp_zero"})
    args = {"max_frames": 8}

    _backtrace(client, args)

    assert client.last_method == "get"
    assert client.last_path == "/api/v1/debug/backtrace"
    assert client.last_kwargs["params"] == args


def test_backtrace_with_no_args_sends_no_query_params():
    client = _FakeClient({"frames": [], "stopped_reason": "max_frames"})

    _backtrace(client, {})

    assert client.last_kwargs["params"] == {}


def test_breakpoint_delete_with_id_sends_only_id():
    client = _FakeClient({"status": "removed", "id": 7})

    _breakpoint_delete(client, {"id": 7})

    assert client.last_kwargs["json"] == {"id": 7}


def test_breakpoint_delete_with_index_sends_only_index():
    client = _FakeClient({"status": "removed", "index": 0})

    _breakpoint_delete(client, {"index": 0})

    assert client.last_kwargs["json"] == {"index": 0}


def test_breakpoint_delete_with_neither_sends_no_body():
    client = _FakeClient({"status": "cleared"})

    _breakpoint_delete(client, {})

    assert "json" not in client.last_kwargs


def test_breakpoint_delete_with_both_passes_both_through_for_the_engine_to_reject():
    # A confused caller sending both isn't silently resolved here - the
    # engine's own validation gives a clearer error than picking one.
    client = _FakeClient({"error": "specify only one of 'id' or 'index'"})

    _breakpoint_delete(client, {"id": 7, "index": 0})

    assert client.last_kwargs["json"] == {"id": 7, "index": 0}


def _stub_annotate(mapping):
    """A minimal annotate(segment, offset) stand-in for symbols.
    make_annotator's real one: mapping is {(segment, offset): "symbol"},
    anything not in it resolves to None - same contract the real
    annotate has for an address no loaded symbol covers."""
    return lambda segment, offset: mapping.get((segment, offset))


class TestSymbolAnnotation:
    def test_status_adds_a_symbol_when_annotate_resolves_the_position(self):
        response = {"debugging": True, "stop": {
            "stop_id": 1, "reason": "paused",
            "registers": {"cs": 0x1000, "eip": 0x50},
        }}
        client = _FakeClient(response)
        annotate = _stub_annotate({(0x1000, 0x50): "main+0x10"})

        result = _status(client, annotate)

        assert json.loads(result[0].text)["stop"]["symbol"] == "main+0x10"

    def test_status_omits_symbol_when_annotate_resolves_nothing(self):
        response = {"debugging": True, "stop": {
            "stop_id": 1, "reason": "paused",
            "registers": {"cs": 0x1000, "eip": 0x50},
        }}
        client = _FakeClient(response)

        result = _status(client, _stub_annotate({}))

        assert "symbol" not in json.loads(result[0].text)["stop"]

    def test_status_with_no_annotate_leaves_the_response_untouched(self):
        response = {"debugging": True, "stop": {
            "stop_id": 1, "reason": "paused",
            "registers": {"cs": 0x1000, "eip": 0x50},
        }}
        client = _FakeClient(response)

        result = _status(client)

        assert "symbol" not in json.loads(result[0].text)["stop"]

    def test_pause_adds_a_symbol_to_its_stop_record(self):
        response = {"status": "ok", "debugging": True,
                    "stop": {"registers": {"cs": 0x2000, "eip": 0x10}}}
        client = _FakeClient(response)

        result = _pause(client, _stub_annotate({(0x2000, 0x10): "entry"}))

        assert json.loads(result[0].text)["stop"]["symbol"] == "entry"

    def test_step_adds_a_symbol_to_its_stop_record(self):
        response = {"status": "ok", "debugging": True,
                    "stop": {"registers": {"cs": 0x2000, "eip": 0x10}}}
        client = _FakeClient(response)

        result = _step(client, {}, _stub_annotate({(0x2000, 0x10): "entry"}))

        assert json.loads(result[0].text)["stop"]["symbol"] == "entry"

    def test_step_over_annotates_the_stop_record_when_present(self):
        response = {"status": "ok", "stepped_over": True, "debugging": True,
                    "resumed_from_stop_id": 1,
                    "stop": {"stop_id": 2,
                             "registers": {"cs": 0x2000, "eip": 0x10}}}
        client = _FakeClient(response)

        result = _step_over(client, _stub_annotate({(0x2000, 0x10): "entry"}))

        assert json.loads(result[0].text)["stop"]["symbol"] == "entry"

    def test_step_over_with_no_stop_record_does_not_crash(self):
        # The common plant-and-resume path: no "stop" key at all.
        response = {"status": "ok", "stepped_over": True, "debugging": True,
                    "resumed_from_stop_id": 1}
        client = _FakeClient(response)

        result = _step_over(client, _stub_annotate({(0x2000, 0x10): "entry"}))

        assert "stop" not in json.loads(result[0].text)

    def test_wait_annotates_its_flat_response_in_place(self):
        response = {"satisfied": True, "debugging": True, "stop_id": 3,
                    "reason": "breakpoint",
                    "registers": {"cs": 0x3000, "eip": 0x20}}
        client = _FakeClient(response)

        result = _wait(client, {"since_stop_id": 0},
                       _stub_annotate({(0x3000, 0x20): "handler"}))

        assert json.loads(result[0].text)["symbol"] == "handler"

    def test_disassemble_annotates_each_instruction_and_its_relative_target(self):
        response = {
            "segment": 0x1000, "offset": 0x10, "truncated": False,
            "instructions": [
                {"offset": 0x1000 * 16 + 0x10, "length": 2, "text": "jmp 0x20",
                 "target": 0x1000 * 16 + 0x20, "bytes": "AAA="},
            ],
        }
        client = _FakeClient(response)
        annotate = _stub_annotate({
            (0x1000, 0x10): "main",
            (0x1000, 0x20): "loop_start",
        })

        result = _disassemble(
            client, {"segment": 0x1000, "offset": 0x10, "count": 1}, annotate)

        inst = json.loads(result[0].text)["instructions"][0]
        assert inst["symbol"] == "main"
        assert inst["target_symbol"] == "loop_start"

    def test_disassemble_omits_target_symbol_when_target_is_null(self):
        response = {
            "segment": 0x1000, "offset": 0x10, "truncated": False,
            "instructions": [
                {"offset": 0x1000 * 16 + 0x10, "length": 1, "text": "nop",
                 "target": None, "bytes": "kA=="},
            ],
        }
        client = _FakeClient(response)

        result = _disassemble(
            client, {"segment": 0x1000, "offset": 0x10, "count": 1},
            _stub_annotate({(0x1000, 0x10): "main"}))

        inst = json.loads(result[0].text)["instructions"][0]
        assert inst["symbol"] == "main"
        assert "target_symbol" not in inst

    def test_backtrace_annotates_each_frame_independently(self):
        response = {"frames": [
            {"bp": 0x100, "segment": 0x1000, "offset": 0x10, "confidence": "high"},
            {"bp": 0x0FE, "segment": 0x1000, "offset": 0x200, "confidence": "low"},
        ], "stopped_reason": "chain_ended"}
        client = _FakeClient(response)

        result = _backtrace(client, {}, _stub_annotate({(0x1000, 0x10): "main"}))

        frames = json.loads(result[0].text)["frames"]
        assert frames[0]["symbol"] == "main"
        assert "symbol" not in frames[1]

    def test_status_does_not_annotate_the_never_stopped_placeholder_record(self):
        # DebugStopInfo's own default before the debugger has ever
        # stopped: reason stays "never_stopped" but registers is still
        # a real (all-zero) dict, not empty/None - annotating cs=0/
        # eip=0 as if it were a genuine position would be misleading.
        response = {"debugging": False, "stop": {
            "stop_id": 0, "reason": "never_stopped",
            "registers": {"cs": 0, "eip": 0},
        }}
        client = _FakeClient(response)

        result = _status(client, _stub_annotate({(0, 0): "would_be_wrong"}))

        assert "symbol" not in json.loads(result[0].text)["stop"]

    def test_wait_does_not_annotate_a_never_stopped_timeout_response(self):
        response = {"satisfied": False, "debugging": False, "stop_id": 0,
                    "reason": "never_stopped", "registers": {"cs": 0, "eip": 0}}
        client = _FakeClient(response)

        result = _wait(client, {"since_stop_id": 0},
                       _stub_annotate({(0, 0): "would_be_wrong"}))

        assert "symbol" not in json.loads(result[0].text)

    def test_status_annotates_an_execute_or_memory_breakpoint_hits_own_location(self):
        # The breakpoint's armed segment:offset is a distinct address
        # from CS:EIP (the write can happen anywhere for a memory
        # watchpoint) and gets its own 'symbol', nested on the
        # breakpoint sub-object rather than the top-level 'symbol'.
        response = {"debugging": True, "stop": {
            "stop_id": 5, "reason": "breakpoint",
            "registers": {"cs": 0x1000, "eip": 0x50},
            "breakpoint": {"type": "memory", "segment": 0x2000, "offset": 0x30,
                          "id": 1},
        }}
        client = _FakeClient(response)
        annotate = _stub_annotate({
            (0x1000, 0x50): "unrelated_code",
            (0x2000, 0x30): "g_health",
        })

        result = _status(client, annotate)

        stop = json.loads(result[0].text)["stop"]
        assert stop["symbol"] == "unrelated_code"
        assert stop["breakpoint"]["symbol"] == "g_health"

    def test_interrupt_breakpoint_hit_gets_no_breakpoint_symbol(self):
        # An interrupt breakpoint's segment/offset fields are meaningless
        # (always 0) - annotating them could spuriously match whatever
        # symbol happens to sit at ghidra address 0.
        response = {"debugging": True, "stop": {
            "stop_id": 5, "reason": "breakpoint",
            "registers": {"cs": 0x1000, "eip": 0x50},
            "breakpoint": {"type": "interrupt", "segment": 0, "offset": 0,
                          "int": 0x21, "id": 1},
        }}
        client = _FakeClient(response)
        annotate = _stub_annotate({(0, 0): "would_be_spurious"})

        result = _status(client, annotate)

        assert "symbol" not in json.loads(result[0].text)["stop"]["breakpoint"]


class TestDebugCall:
    _BASE = {"kind": "far16", "segment": 0x1000, "offset": 0x100}

    @staticmethod
    def _case(unrestored):
        return {
            "returned": True,
            "error": None,
            "cycles": 7,
            "registers": {"eax": 13, "cs": 0xF000, "eip": 0x1000},
            "ranges": [{"space": "ram", "start": 0, "end": 16,
                        "changed_bytes": 1, "truncated": False,
                        "diffs": [{"address": 4, "data": "AQ=="}]}],
            "ports": [],
            "interrupts": [],
            "handlers": [],
            "unrestored": unrestored,
        }

    def test_posts_to_debug_call_without_the_bridge_only_option(self):
        client = _FakeClient({"status": "ok", "results": []})
        args = dict(self._BASE, cases=[{"registers": {"eax": 1}}],
                    allow_unrestored=True)

        _call(client, args)

        assert client.last_method == "post"
        assert client.last_path == "/api/v1/debug/call"
        assert "allow_unrestored" not in client.last_kwargs["json"]
        assert client.last_kwargs["json"]["cases"] == [{"registers": {"eax": 1}}]

    def test_caller_args_are_not_mutated(self):
        client = _FakeClient({"status": "ok", "results": []})
        args = dict(self._BASE, allow_unrestored=False)

        _call(client, args)

        assert args["allow_unrestored"] is False

    def test_transport_timeout_outlasts_the_engine_default(self):
        client = _FakeClient({"status": "ok", "results": []})

        _call(client, dict(self._BASE))

        assert client.last_kwargs["timeout"] == 15.0

    def test_transport_timeout_follows_an_explicit_timeout_ms(self):
        client = _FakeClient({"status": "ok", "results": []})

        _call(client, dict(self._BASE, timeout_ms=60000))

        assert client.last_kwargs["timeout"] == 65.0

    def test_clean_case_is_returned_whole(self):
        client = _FakeClient({"status": "ok", "results": [self._case([])]})

        result = json.loads(_call(client, dict(self._BASE))[0].text)

        case = result["results"][0]
        assert case["registers"]["eax"] == 13
        assert case["ranges"][0]["diffs"] == [{"address": 4, "data": "AQ=="}]
        assert "withheld" not in case

    def test_unrestored_case_withholds_registers_and_diffs_by_default(self):
        client = _FakeClient({"status": "ok",
                              "results": [self._case([]),
                                          self._case(["port_io"])]})

        result = json.loads(_call(client, dict(self._BASE))[0].text)

        clean, dirty = result["results"]
        assert "withheld" not in clean
        assert dirty["withheld"] is True
        assert "registers" not in dirty
        assert "ranges" not in dirty
        # What explains the withholding stays visible.
        assert dirty["unrestored"] == ["port_io"]
        assert dirty["cycles"] == 7

    def test_allow_unrestored_returns_every_case_whole(self):
        client = _FakeClient({"status": "ok",
                              "results": [self._case(["elapsed_time"])]})

        result = json.loads(_call(client, dict(self._BASE,
                                               allow_unrestored=True))[0].text)

        case = result["results"][0]
        assert case["registers"]["eax"] == 13
        assert "withheld" not in case

    def test_not_paused_passes_through(self):
        client = _FakeClient({"status": "not_paused"})

        result = json.loads(_call(client, dict(self._BASE))[0].text)

        assert result == {"status": "not_paused"}


class TestEngineBounds:
    """The schemas follow the engine's own checks (src/webserver/
    debug.cpp, disassemble.cpp, debug_call.cpp): offsets are 32-bit, as
    protected-mode code needs."""

    @staticmethod
    def _schemas():
        from dosbox_mcp.tools import debug

        captured = {}

        def add_tool(name, schema=None, **kwargs):
            captured[name] = schema

        debug.register(server=None, client=None, add_tool=add_tool)
        return captured

    def _validates(self, name, instance):
        import jsonschema
        try:
            jsonschema.validate(instance=instance, schema=self._schemas()[name])
            return True
        except jsonschema.ValidationError:
            return False

    @pytest.mark.parametrize("name, args", [
        ("debug_run_to", {"segment": 0x1B}),
        ("debug_breakpoint_add", {"type": "execute", "segment": 0x1B}),
        ("debug_breakpoint_add", {"type": "memory", "segment": 0x23}),
        ("debug_watch_add", {"name": "hp", "segment": 0x23}),
        ("debug_disassemble", {"segment": 0x1B, "count": 4}),
    ])
    def test_offset_is_32_bit(self, name, args):
        assert self._validates(name, {**args, "offset": 0x10000})
        assert self._validates(name, {**args, "offset": 0xFFFFFFFF})
        assert not self._validates(name, {**args, "offset": 0x100000000})
        assert not self._validates(name, {**args, "offset": -1})

    def test_condition_offset_and_value_are_32_bit(self):
        def bp(condition):
            return {"type": "execute", "segment": 0x1B, "offset": 0,
                    "condition": condition}
        mem = {"segment": 0x23, "width": 4, "op": "eq"}
        assert self._validates("debug_breakpoint_add", bp(
            {**mem, "offset": 0xFFFFFFFF, "value": 0xFFFFFFFF}))
        assert not self._validates("debug_breakpoint_add", bp(
            {**mem, "offset": 0x100000000, "value": 0}))
        assert not self._validates("debug_breakpoint_add", bp(
            {**mem, "offset": 0, "value": 0x100000000}))
        assert not self._validates("debug_breakpoint_add", bp(
            {"register": "eax", "op": "eq", "value": -1}))

    def test_segment_stays_16_bit(self):
        assert not self._validates(
            "debug_run_to", {"segment": 0x10000, "offset": 0})

    def test_a_32_bit_offset_reaches_the_engine(self):
        client = _FakeClient({"status": "running"})
        _run_to(client, {"segment": 0x1B, "offset": 0x00401000})
        assert client.last_kwargs["json"]["offset"] == 0x00401000
        client = _FakeClient({"segment": 0x1B, "instructions": []})
        _disassemble(client, {"segment": 0x1B, "offset": 0x00401000,
                              "count": 2})
        assert client.last_path == "/api/v1/debug/disassemble/27/4198400/2"

    def test_debug_call_max_diff_bytes_takes_zero_and_stops_at_16_mib(self):
        base = {"kind": "far16", "segment": 0x1000, "offset": 0}
        assert self._validates("debug_call", {**base, "max_diff_bytes": 0})
        assert self._validates(
            "debug_call", {**base, "max_diff_bytes": 16 * 1024 * 1024})
        assert not self._validates(
            "debug_call", {**base, "max_diff_bytes": 16 * 1024 * 1024 + 1})
        assert not self._validates("debug_call", {**base, "max_diff_bytes": -1})

    def test_breakpoint_delete_id_and_index_are_not_negative(self):
        assert self._validates("debug_breakpoint_delete", {"id": 0})
        assert self._validates("debug_breakpoint_delete", {"id": 2**63 - 1})
        assert not self._validates("debug_breakpoint_delete", {"id": -1})
        assert not self._validates("debug_breakpoint_delete", {"id": 2**63})
        assert not self._validates("debug_breakpoint_delete", {"index": -1})
        assert not self._validates(
            "debug_breakpoint_delete", {"index": 0x100000000})

    def test_watch_name_must_not_be_empty(self):
        watch = {"segment": 0x40, "offset": 0x17}
        assert not self._validates("debug_watch_add", {**watch, "name": ""})
        assert self._validates("debug_watch_add", {**watch, "name": "x"})
        assert not self._validates(
            "debug_watch_add", {**watch, "name": "x" * 16})

    def test_watch_name_is_measured_in_bytes(self):
        # 15 characters, 30 bytes: inside the schema, outside the engine.
        client = _FakeClient({"status": "added"})
        result = _watch_add(client, {"name": "\u00e9" * 15, "segment": 0x40,
                                     "offset": 0x17})
        assert result.isError
        assert "30" in result.content[0].text
        assert client.last_path is None
        assert _watch_add(client, {"name": "", "segment": 0,
                                   "offset": 0}).isError
        _watch_add(client, {"name": "x" * 15, "segment": 0x40, "offset": 0x17})
        assert client.last_path == "/api/v1/debug/watches"

    def test_watch_delete_address_is_32_bit(self):
        assert self._validates("debug_watch_delete", {"address": 0xFFFFFFFF})
        assert not self._validates("debug_watch_delete", {"address": -1})
        assert not self._validates(
            "debug_watch_delete", {"address": 0x100000000})
