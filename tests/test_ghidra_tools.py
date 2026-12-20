# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json

import mcp.types as types
import pytest

from dosbox_mcp.tools import ghidra


@pytest.fixture(autouse=True)
def _isolated_map_file(monkeypatch, tmp_path):
    # _set_base/_auto persist on every call (register.py: state changes
    # always saved) - point that at a disposable file so tests never
    # touch the real user config dir or leak state between tests.
    monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(tmp_path / "ghidra_map.json"))


def _fresh_state():
    return {"ranges": []}


def _ok(result):
    """A success is a plain content list carrying JSON - never a
    CallToolResult, which this module only ever builds for refusals."""
    assert not isinstance(result, types.CallToolResult), result
    return json.loads(result[0].text)


def _err(result):
    """A refusal must be CallToolResult(isError=True) (to_error_result),
    so an agent can tell it from a success without parsing the text -
    returns that text for message assertions."""
    assert isinstance(result, types.CallToolResult), result
    assert result.isError is True
    return result.content[0].text


class _FakeClient:
    """Routes get/post by path prefix - debug_map_auto needs two
    different engine responses (scan, dos/internals) in one call."""

    def __init__(self, scan_response=None, internals_response=None):
        self.scan_response = scan_response
        self.internals_response = internals_response
        self.calls = []

    def post(self, path, json=None):
        self.calls.append(("post", path, json))
        if path == "/api/v1/memory/scan":
            return self.scan_response
        raise AssertionError(f"unexpected post path {path!r}")

    def get(self, path):
        self.calls.append(("get", path, None))
        if path == "/api/v1/dos/internals":
            return self.internals_response
        raise AssertionError(f"unexpected get path {path!r}")


class TestSetBaseAndTranslate:
    def test_translations_fail_before_any_range_is_set(self):
        state = _fresh_state()
        result = _err(ghidra._to_live(state, {"ghidra_address": 0x150}))
        assert "no range covers" in result

    def test_set_base_then_roundtrip(self):
        state = _fresh_state()
        # .COM-style anchor: entry point 0x100 in both spaces, live CS 0x2000
        entry = json.loads(ghidra._set_base(state, {
            "ghidra_address": 0x100, "live_segment": 0x2000, "live_offset": 0x100,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "main",
        })[0].text)
        assert entry == {
            "label": "main", "ghidra_start": 0, "ghidra_end": 0x1000,
            "delta": 0, "live_segment": 0x2000,
        }

        live = json.loads(ghidra._to_live(state, {"ghidra_address": 0x150})[0].text)
        assert live == {
            "segment": 0x2000, "offset": 0x150,
            "linear": 0x2000 * 16 + 0x150, "label": "main",
        }

        back = json.loads(ghidra._to_ghidra(state, {
            "live_segment": 0x2000, "live_offset": 0x150,
        })[0].text)
        assert back == {"ghidra_address": 0x150, "label": "main"}

    def test_to_ghidra_refuses_an_uncovered_segment(self):
        state = _fresh_state()
        ghidra._set_base(state, {
            "ghidra_address": 0x100, "live_segment": 0x2000, "live_offset": 0x100,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "main",
        })
        result = _err(ghidra._to_ghidra(state, {
            "live_segment": 0x3000, "live_offset": 0x150,
        }))
        assert "0x3000" in result

    def test_re_anchoring_the_same_label_replaces_the_range_not_duplicates_it(self):
        state = _fresh_state()
        ghidra._set_base(state, {
            "ghidra_address": 0x100, "live_segment": 0x2000, "live_offset": 0x100,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "main",
        })
        ghidra._set_base(state, {
            "ghidra_address": 0x100, "live_segment": 0x3000, "live_offset": 0x100,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "main",
        })
        assert len(state["ranges"]) == 1
        assert state["ranges"][0]["live_segment"] == 0x3000

    def test_status_reports_empty_and_set(self):
        state = _fresh_state()
        assert json.loads(ghidra._status(state)[0].text) == {"ranges": []}
        ghidra._set_base(state, {
            "ghidra_address": 0x100, "live_segment": 0x2000, "live_offset": 0x100,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "main",
        })
        status = json.loads(ghidra._status(state)[0].text)
        assert status == {"ranges": [{
            "label": "main", "ghidra_start": 0, "ghidra_end": 0x1000,
            "delta": 0, "live_segment": 0x2000,
        }]}


class TestMultipleRanges:
    def _two_range_state(self):
        state = _fresh_state()
        ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0x1000, "live_offset": 0,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "seg_a",
        })
        ghidra._set_base(state, {
            "ghidra_address": 0x1000, "live_segment": 0x4000, "live_offset": 0,
            "ghidra_start": 0x1000, "ghidra_end": 0x2000, "label": "seg_b",
        })
        return state

    def test_translation_routes_to_the_range_that_covers_the_address(self):
        state = self._two_range_state()
        a = json.loads(ghidra._to_live(state, {"ghidra_address": 0x50})[0].text)
        assert a == {"segment": 0x1000, "offset": 0x50,
                     "linear": 0x1000 * 16 + 0x50, "label": "seg_a"}

        b = json.loads(ghidra._to_live(state, {"ghidra_address": 0x1050})[0].text)
        assert b == {"segment": 0x4000, "offset": 0x50,
                     "linear": 0x4000 * 16 + 0x50, "label": "seg_b"}

    def test_address_outside_every_range_is_refused(self):
        state = self._two_range_state()
        result = _err(ghidra._to_live(state, {"ghidra_address": 0x5000}))
        assert "no range covers" in result

    def test_to_ghidra_only_matches_the_range_with_the_right_live_segment(self):
        state = self._two_range_state()
        result = json.loads(ghidra._to_ghidra(state, {
            "live_segment": 0x4000, "live_offset": 0x50,
        })[0].text)
        assert result == {"ghidra_address": 0x1050, "label": "seg_b"}


class TestOverlap:
    def test_set_base_rejects_a_span_overlapping_an_existing_different_labeled_range(self):
        state = _fresh_state()
        ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0x1000, "live_offset": 0,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "a",
        })
        result = _err(ghidra._set_base(state, {
            "ghidra_address": 0x800, "live_segment": 0x2000, "live_offset": 0,
            "ghidra_start": 0x800, "ghidra_end": 0x1800, "label": "b",
        }))
        assert "overlaps range 'a'" in result
        assert len(state["ranges"]) == 1

    def test_auto_rejects_an_overlapping_span_before_calling_the_client(self):
        state = _fresh_state()
        ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0x1000, "live_offset": 0,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "a",
        })
        client = _FakeClient()
        result = _err(ghidra._auto(client, state, {
            "pattern": "AA BB", "ghidra_address": 0x800,
            "ghidra_start": 0x800, "ghidra_end": 0x1800, "label": "b",
        }))
        assert "overlaps range 'a'" in result
        assert client.calls == []

    def test_re_anchoring_the_same_label_to_a_disjoint_span_is_not_an_overlap_with_itself(self):
        state = _fresh_state()
        ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0x1000, "live_offset": 0,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "a",
        })
        _ok(ghidra._set_base(state, {
            "ghidra_address": 0x2000, "live_segment": 0x3000, "live_offset": 0,
            "ghidra_start": 0x2000, "ghidra_end": 0x3000, "label": "a",
        }))
        assert len(state["ranges"]) == 1
        assert state["ranges"][0]["ghidra_start"] == 0x2000

    def test_adjacent_non_overlapping_spans_are_allowed(self):
        state = _fresh_state()
        ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0x1000, "live_offset": 0,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "a",
        })
        _ok(ghidra._set_base(state, {
            "ghidra_address": 0x1000, "live_segment": 0x2000, "live_offset": 0,
            "ghidra_start": 0x1000, "ghidra_end": 0x2000, "label": "b",
        }))
        assert len(state["ranges"]) == 2


class TestValidation:
    def test_set_base_rejects_an_out_of_range_live_segment(self):
        state = _fresh_state()
        _err(ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0x10000, "live_offset": 0,
            "ghidra_start": 0, "ghidra_end": 0x10, "label": "x",
        }))
        assert state["ranges"] == []

    def test_set_base_rejects_an_out_of_range_live_offset(self):
        state = _fresh_state()
        _err(ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0, "live_offset": -1,
            "ghidra_start": 0, "ghidra_end": 0x10, "label": "x",
        }))

    def test_set_base_rejects_an_empty_or_too_long_label(self):
        state = _fresh_state()
        for label in ("", "x" * (ghidra.MaxLabelLength + 1)):
            _err(ghidra._set_base(state, {
                "ghidra_address": 0, "live_segment": 0, "live_offset": 0,
                "ghidra_start": 0, "ghidra_end": 0x10, "label": label,
            }))

    def test_set_base_rejects_a_backwards_range(self):
        state = _fresh_state()
        _err(ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0, "live_offset": 0,
            "ghidra_start": 0x100, "ghidra_end": 0x100, "label": "x",
        }))

    def test_set_base_rejects_an_anchor_outside_its_own_range(self):
        state = _fresh_state()
        _err(ghidra._set_base(state, {
            "ghidra_address": 0x2000, "live_segment": 0, "live_offset": 0,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "x",
        }))
        assert state["ranges"] == []

    def test_to_ghidra_rejects_an_out_of_range_segment(self):
        state = _fresh_state()
        _err(ghidra._to_ghidra(state, {
            "live_segment": -1, "live_offset": 0,
        }))

    def test_to_live_rejects_a_translated_offset_outside_16_bits(self):
        state = _fresh_state()
        # Deliberately oversized span (larger than 64K) so a far address
        # inside it translates to an offset > 0xFFFF - the "validate the
        # sum, not just the parts" case: live_segment/live_offset were
        # fine at anchor time, but this ghidra_address wasn't.
        ghidra._set_base(state, {
            "ghidra_address": 0x100, "live_segment": 0, "live_offset": 0x100,
            "ghidra_start": 0, "ghidra_end": 0x20000, "label": "huge",
        })
        result = _err(ghidra._to_live(state, {"ghidra_address": 0x1FFFF}))
        assert "outside 0x0000..0xFFFF" in result

    def test_to_live_reports_an_unanchored_range_distinctly(self):
        # Simulates a range loaded from disk (live_segment None) that
        # hasn't been re-anchored this session yet.
        state = {"ranges": [{
            "label": "stale", "ghidra_start": 0, "ghidra_end": 0x1000,
            "delta": 0, "live_segment": None,
        }]}
        result = _err(ghidra._to_live(state, {"ghidra_address": 0x10}))
        assert "no live segment yet this session" in result


class TestPersistence:
    def test_set_base_persists_delta_and_label_but_not_live_segment(self, monkeypatch, tmp_path):
        map_file = tmp_path / "map.json"
        monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(map_file))
        state = _fresh_state()
        ghidra._set_base(state, {
            "ghidra_address": 0x100, "live_segment": 0x2000, "live_offset": 0x100,
            "ghidra_start": 0, "ghidra_end": 0x1000, "label": "main",
        })
        on_disk = json.loads(map_file.read_text())
        assert on_disk == [{
            "label": "main", "ghidra_start": 0, "ghidra_end": 0x1000, "delta": 0,
        }]

    def test_a_range_loaded_from_disk_has_no_live_segment(self, monkeypatch, tmp_path):
        map_file = tmp_path / "map.json"
        map_file.write_text(json.dumps([
            {"label": "main", "ghidra_start": 0, "ghidra_end": 0x1000, "delta": 5},
        ]))
        monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(map_file))

        ranges = ghidra._load_ranges()
        assert ranges == [{
            "label": "main", "ghidra_start": 0, "ghidra_end": 0x1000,
            "delta": 5, "live_segment": None,
        }]

    def test_missing_map_file_loads_as_empty(self, monkeypatch, tmp_path):
        monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(tmp_path / "does_not_exist.json"))
        assert ghidra._load_ranges() == []

    def test_malformed_map_file_loads_as_empty_not_a_crash(self, monkeypatch, tmp_path):
        map_file = tmp_path / "map.json"
        map_file.write_text("not json at all {{{")
        monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(map_file))
        assert ghidra._load_ranges() == []

    def test_re_anchoring_updates_the_persisted_file_too(self, monkeypatch, tmp_path):
        map_file = tmp_path / "map.json"
        monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(map_file))
        state = _fresh_state()
        ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0x1000, "live_offset": 0,
            "ghidra_start": 0, "ghidra_end": 0x10, "label": "x",
        })
        ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0x2000, "live_offset": 0,
            "ghidra_start": 0, "ghidra_end": 0x20, "label": "x",
        })
        on_disk = json.loads(map_file.read_text())
        assert on_disk == [{
            "label": "x", "ghidra_start": 0, "ghidra_end": 0x20, "delta": 0,
        }]


class TestAuto:
    def test_derives_segment_and_delta_from_a_unique_signature_match(self):
        # A self-owned .COM-style block: segment 7's own data segment
        # (7+1=8) equals the pspSegment it's tagged with - the actual
        # invariant debug_map_auto requires (see the ownership check's
        # own comment). Data spans physical [128, 1424); matched_addr
        # 400 sits inside that.
        state = _fresh_state()
        client = _FakeClient(
            scan_response={"matches": [400], "total": 1, "truncated": False},
            internals_response={"memoryMap": [
                {"segment": 7, "pspSegment": 8, "sizeBytes": 1296,
                 "filename": "TEST", "type": 77, "isLast": False, "sizeParas": 81},
            ]},
        )
        result = json.loads(ghidra._auto(client, state, {
            "pattern": "55 FE 38 29",
            "ghidra_address": 0, "ghidra_start": 0, "ghidra_end": 0x1000,
            "label": "test",
        })[0].text)

        assert result["live_segment"] == 8 + 0x10  # pspSegment + 0x10
        live_offset = 400 - (8 + 0x10) * 16
        assert live_offset == 16
        assert result["delta"] == 0 - live_offset
        assert result["matched_addr"] == 400
        assert result["psp_segment"] == 8
        assert state["ranges"][0]["label"] == "test"

        # scan is called with the tool's default conventional-memory
        # bounds when scan_start/scan_end are omitted.
        scan_call = next(c for c in client.calls if c[1] == "/api/v1/memory/scan")
        assert scan_call[2]["start"] == 0
        assert scan_call[2]["end"] == 0xA0000
        assert scan_call[2]["limit"] == 2

    def test_refuses_a_match_inside_a_block_that_isnt_self_owned(self):
        # segment 391's own data segment is 392, not the pspSegment (8)
        # it's tagged with - an environment block or similar, owned by
        # PSP 8 but not PSP 8's own code. This was the SD-driver
        # scenario debug_map_auto used to (wrongly) accept - see the
        # ownership check's own comment in _auto.
        state = _fresh_state()
        client = _FakeClient(
            scan_response={"matches": [6272], "total": 1, "truncated": False},
            internals_response={"memoryMap": [
                {"segment": 391, "pspSegment": 8, "sizeBytes": 1296,
                 "filename": "SD", "type": 77, "isLast": False, "sizeParas": 81},
            ]},
        )
        result = _err(ghidra._auto(client, state, {
            "pattern": "55 FE 38 29",
            "ghidra_address": 0, "ghidra_start": 0, "ghidra_end": 0x1000,
            "label": "sd",
        }))
        assert "not that PSP's own code block" in result
        assert state["ranges"] == []

    def test_refuses_a_match_inside_a_free_block(self):
        # pspSegment=0 (MCB_FREE) can never equal segment+1 for a real
        # segment value, so this is rejected by the same ownership check.
        state = _fresh_state()
        client = _FakeClient(
            scan_response={"matches": [100], "total": 1, "truncated": False},
            internals_response={"memoryMap": [
                {"segment": 5, "pspSegment": 0, "sizeBytes": 1000,
                 "filename": "", "type": 77, "isLast": False, "sizeParas": 62},
            ]},
        )
        _err(ghidra._auto(client, state, {
            "pattern": "AA BB", "ghidra_address": 0, "ghidra_start": 0,
            "ghidra_end": 0x10, "label": "x",
        }))
        assert state["ranges"] == []

    def test_refuses_when_the_signature_is_not_found(self):
        state = _fresh_state()
        client = _FakeClient(scan_response={"matches": [], "total": 0, "truncated": False})
        result = _err(ghidra._auto(client, state, {
            "pattern": "AA BB", "ghidra_address": 0, "ghidra_start": 0,
            "ghidra_end": 0x10, "label": "x",
        }))
        assert "not found" in result
        assert state["ranges"] == []

    def test_refuses_when_the_signature_is_ambiguous(self):
        state = _fresh_state()
        client = _FakeClient(scan_response={"matches": [10, 20], "total": 2, "truncated": False})
        result = _err(ghidra._auto(client, state, {
            "pattern": "AA BB", "ghidra_address": 0, "ghidra_start": 0,
            "ghidra_end": 0x10, "label": "x",
        }))
        assert "ambiguous" in result
        assert state["ranges"] == []

    def test_refuses_when_the_match_is_not_inside_any_mcb_block(self):
        state = _fresh_state()
        client = _FakeClient(
            scan_response={"matches": [999999], "total": 1, "truncated": False},
            internals_response={"memoryMap": [
                {"segment": 391, "pspSegment": 8, "sizeBytes": 1296,
                 "filename": "SD", "type": 77, "isLast": False, "sizeParas": 81},
            ]},
        )
        result = _err(ghidra._auto(client, state, {
            "pattern": "AA BB", "ghidra_address": 0, "ghidra_start": 0,
            "ghidra_end": 0x10, "label": "x",
        }))
        assert "MCB chain" in result
        assert state["ranges"] == []

    def test_respects_explicit_scan_bounds(self):
        state = _fresh_state()
        client = _FakeClient(
            scan_response={"matches": [100], "total": 1, "truncated": False},
            internals_response={"memoryMap": [
                {"segment": 5, "pspSegment": 6, "sizeBytes": 1000,
                 "filename": "", "type": 77, "isLast": False, "sizeParas": 62},
            ]},
        )
        ghidra._auto(client, state, {
            "pattern": "AA BB", "ghidra_address": 0, "ghidra_start": 0,
            "ghidra_end": 0x10, "label": "x", "scan_start": 50, "scan_end": 200,
        })
        scan_call = next(c for c in client.calls if c[1] == "/api/v1/memory/scan")
        assert scan_call[2]["start"] == 50
        assert scan_call[2]["end"] == 200

    def test_validates_range_bounds_before_ever_calling_the_client(self):
        state = _fresh_state()
        client = _FakeClient()
        _err(ghidra._auto(client, state, {
            "pattern": "AA BB", "ghidra_address": 0x2000, "ghidra_start": 0,
            "ghidra_end": 0x1000, "label": "x",
        }))
        assert client.calls == []


def ghidra_description(tool_name):
    tools = {}

    def add_tool(name, description, **_kwargs):
        tools[name] = description

    state = ghidra.register(None, None, add_tool)
    ghidra.register_auto(None, None, add_tool, state)
    return tools[tool_name]


def _anchor(state, label, start, end, segment=0x1000):
    return ghidra._set_base(state, {
        "ghidra_address": start, "live_segment": segment, "live_offset": 0,
        "ghidra_start": start, "ghidra_end": end, "label": label,
    })


class TestDelete:
    def test_delete_one_range_by_label(self):
        state = _fresh_state()
        _anchor(state, "a", 0, 0x1000)
        _anchor(state, "b", 0x1000, 0x2000)
        result = _ok(ghidra._delete(state, {"label": "a"}))
        assert [r["label"] for r in result["removed"]] == ["a"]
        assert result["remaining"] == 1
        assert [r["label"] for r in state["ranges"]] == ["b"]
        assert "persisted" not in result

    def test_delete_without_a_label_clears_every_range(self):
        state = _fresh_state()
        _anchor(state, "a", 0, 0x1000)
        _anchor(state, "b", 0x1000, 0x2000)
        result = _ok(ghidra._delete(state, {}))
        assert sorted(r["label"] for r in result["removed"]) == ["a", "b"]
        assert result["remaining"] == 0
        assert state["ranges"] == []

    def test_clearing_an_already_empty_map_is_not_an_error(self):
        result = _ok(ghidra._delete(_fresh_state(), {}))
        assert result == {"removed": [], "remaining": 0}

    def test_an_unknown_label_is_refused_and_changes_nothing(self):
        state = _fresh_state()
        _anchor(state, "a", 0, 0x1000)
        text = _err(ghidra._delete(state, {"label": "nope"}))
        assert "[debug_map_delete]" in text
        assert "'nope'" in text
        assert "'a'" in text  # lists the labels that do exist
        assert len(state["ranges"]) == 1

    def test_delete_is_persisted(self, tmp_path, monkeypatch):
        map_file = tmp_path / "map.json"
        monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(map_file))
        state = _fresh_state()
        _anchor(state, "a", 0, 0x1000)
        _anchor(state, "b", 0x1000, 0x2000)
        ghidra._delete(state, {"label": "a"})
        assert [r["label"] for r in json.loads(map_file.read_text())] == ["b"]
        assert [r["label"] for r in ghidra._load_ranges()] == ["b"]
        ghidra._delete(state, {})
        assert json.loads(map_file.read_text()) == []
        assert ghidra._load_ranges() == []

    def test_a_previously_blocked_overlapping_range_succeeds_after_delete(self):
        # The cross-program case: program A's range, left in the shared
        # map, blocks program B's range under a different label until
        # it is deleted.
        state = _fresh_state()
        _anchor(state, "prog_a", 0, 0x1000)
        text = _err(_anchor(state, "prog_b", 0x800, 0x1800, segment=0x2000))
        assert "overlaps range 'prog_a'" in text
        assert "debug_map_delete" in ghidra_description("debug_map_set_base")
        _ok(ghidra._delete(state, {"label": "prog_a"}))
        _ok(_anchor(state, "prog_b", 0x800, 0x1800, segment=0x2000))
        assert [r["label"] for r in state["ranges"]] == ["prog_b"]


def _raise_read_only(_ranges):
    raise OSError(30, "Read-only file system")


class TestSaveFailure:
    """A map file that can't be written (read-only config dir) must not
    surface as a raw exception. The in-memory change is kept - the
    mapping is what the caller needs now - and the success result says
    plainly it wasn't saved."""

    @pytest.fixture
    def unwritable(self, monkeypatch):
        def boom(_ranges):
            raise PermissionError(13, "Permission denied")
        monkeypatch.setattr(ghidra, "_save_ranges", boom)

    def test_set_base_keeps_the_range_and_reports_it_was_not_persisted(self, unwritable):
        state = _fresh_state()
        result = _ok(_anchor(state, "a", 0, 0x1000))
        assert result["persisted"] is False
        assert "Permission denied" in result["warning"]
        assert result["label"] == "a"
        assert len(state["ranges"]) == 1
        # The range answers translations this session regardless.
        assert _ok(ghidra._to_live(state, {"ghidra_address": 0x10}))["segment"] == 0x1000

    def test_delete_keeps_the_removal_and_reports_it_was_not_persisted(self):
        state = {"ranges": [{
            "label": "a", "ghidra_start": 0, "ghidra_end": 0x1000,
            "delta": 0, "live_segment": 0x1000,
        }]}
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(ghidra, "_save_ranges", _raise_read_only)
            result = _ok(ghidra._delete(state, {}))
        assert result["persisted"] is False
        assert "Read-only file system" in result["warning"]
        assert state["ranges"] == []

    def test_auto_keeps_the_range_and_reports_it_was_not_persisted(self, unwritable):
        state = _fresh_state()
        client = _FakeClient(
            scan_response={"matches": [400], "total": 1, "truncated": False},
            internals_response={"memoryMap": [
                {"segment": 7, "pspSegment": 8, "sizeBytes": 1296,
                 "filename": "TEST", "type": 77, "isLast": False, "sizeParas": 81},
            ]},
        )
        result = _ok(ghidra._auto(client, state, {
            "pattern": "55", "ghidra_address": 0, "ghidra_start": 0,
            "ghidra_end": 0x1000, "label": "test",
        }))
        assert result["persisted"] is False
        assert len(state["ranges"]) == 1

    def test_a_real_unwritable_dir_is_handled_and_leaves_no_temp_file(
            self, monkeypatch, tmp_path):
        # Exercises the real _save_ranges, not a stub: a directory
        # where the map's parent should be makes the write fail.
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory")
        monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(blocker / "map.json"))
        state = _fresh_state()
        result = _ok(_anchor(state, "a", 0, 0x1000))
        assert result["persisted"] is False
        assert len(state["ranges"]) == 1

    def test_a_failed_replace_cleans_up_its_temp_file(self, monkeypatch, tmp_path):
        map_file = tmp_path / "map.json"
        monkeypatch.setenv("DOSBOX_MCP_GHIDRA_MAP", str(map_file))

        def failing_replace(_src, _dst):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(ghidra.os, "replace", failing_replace)
        result = _ok(_anchor(_fresh_state(), "a", 0, 0x1000))
        assert result["persisted"] is False
        assert list(tmp_path.iterdir()) == []


class TestErrorsAreFlagged:
    """Every refusal in this module is CallToolResult(isError=True)
    tagged with its tool name - never a success-shaped {"error": ...}."""

    def test_each_tool_tags_its_refusals_with_its_own_name(self):
        state = _fresh_state()
        assert _err(ghidra._to_live(state, {"ghidra_address": 0})).startswith(
            "[debug_map_to_live] ")
        assert _err(ghidra._to_ghidra(state, {
            "live_segment": 0, "live_offset": 0,
        })).startswith("[debug_map_to_ghidra] ")
        assert _err(ghidra._set_base(state, {
            "ghidra_address": 0, "live_segment": 0, "live_offset": 0,
            "ghidra_start": 0x10, "ghidra_end": 0x10, "label": "x",
        })).startswith("[debug_map_set_base] ")
        assert _err(ghidra._auto(_FakeClient(), state, {
            "pattern": "AA", "ghidra_address": 0, "ghidra_start": 0x10,
            "ghidra_end": 0x10, "label": "x",
        })).startswith("[debug_map_auto] ")
        assert _err(ghidra._delete(state, {"label": "x"})).startswith(
            "[debug_map_delete] ")
