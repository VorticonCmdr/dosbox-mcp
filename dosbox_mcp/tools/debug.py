# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json


_DEBUG_CALL_DEFAULT_TIMEOUT_MS = 10000
_DEBUG_CALL_MAX_TIMEOUT_MS = 60000

_DEBUG_CALL_REGISTERS = {
    "type": "object",
    "additionalProperties": {"type": "integer", "minimum": 0,
                             "maximum": 0xFFFFFFFF},
    "description": (
        "Register overrides: eax ebx ecx edx esi edi ebp esp eflags "
        "ds es fs gs. Unset registers keep their paused value."
    ),
}

_DEBUG_CALL_MEMORY = {
    "type": "array",
    "maxItems": 256,
    "description": "Memory patches applied before the call.",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["address", "data"],
        "properties": {
            "address": {"type": "integer", "minimum": 0,
                        "description": "Physical address in guest RAM."},
            "data": {"type": "string", "description": "Bytes, base64."},
        },
    },
}

_DEBUG_CALL_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "segment", "offset"],
    "properties": {
        "kind": {"type": "string", "enum": ["near16", "far16", "near32"]},
        "return": {
            "type": "string",
            "enum": ["push", "replace"],
            "description": (
                "push (default) the sentinel return address, or replace "
                "the one already at SS:SP."
            ),
        },
        "segment": {
            "type": "integer", "minimum": 0, "maximum": 0xFFFF,
            "description": "Real mode: entry segment. near32: the current CS selector.",
        },
        "offset": {"type": "integer", "minimum": 0, "maximum": 0xFFFFFFFF},
        "stub_offset": {
            "type": "integer", "minimum": 0, "maximum": 0xFFFC,
            "description": "near16 only: CS offset of the 4-byte return stub (default 0xFFFC).",
        },
        "registers": _DEBUG_CALL_REGISTERS,
        "memory": _DEBUG_CALL_MEMORY,
        "cases": {
            "type": "array",
            "minItems": 1,
            "maxItems": 64,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "registers": _DEBUG_CALL_REGISTERS,
                    "memory": _DEBUG_CALL_MEMORY,
                },
            },
        },
        "ranges": {
            "type": "array",
            "maxItems": 16,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["start", "end"],
                "properties": {
                    "space": {"type": "string", "enum": ["ram", "vram"]},
                    "start": {"type": "integer", "minimum": 0},
                    "end": {"type": "integer", "minimum": 0,
                            "description": "Exclusive."},
                },
            },
        },
        "max_cycles": {
            "type": "integer", "minimum": 1, "maximum": 4_000_000_000,
            "description": "Per case (default 50000000).",
        },
        "max_diff_bytes": {
            "type": "integer", "minimum": 1,
            "description": "Per range and case (default 1 MiB); longer diffs set truncated.",
        },
        "timeout_ms": {
            "type": "integer", "minimum": 1, "maximum": _DEBUG_CALL_MAX_TIMEOUT_MS,
            "description": "Wall-clock bound for the whole request (default 10000).",
        },
        "timers": {
            "type": "boolean",
            "description": "Let hardware interrupts run (default false).",
        },
        "allow_unrestored": {
            "type": "boolean",
            "description": (
                "Return registers and diffs even for cases whose "
                "unrestored list is non-empty (default false)."
            ),
        },
    },
}


def register(server, client, add_tool, feature=None, annotate=None):
    """annotate, when given, is symbols.make_annotator's bound
    (live_segment, live_offset) -> symbol-or-None function (2.17) -
    every route that carries a CS:EIP-shaped position or a disassembled
    address gets a best-effort 'symbol'/'target_symbol' field alongside
    it. None (the default) skips annotation entirely, same as an
    annotate that never resolves anything - callers with no symbol
    table loaded pay only the one 'if annotate' check per response."""
    add_tool(
        name="debug_status",
        description="Debugger state: whether execution is currently paused.",
        risk="read",
        title="Debugger Status",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _status(client, annotate),
        feature=feature,
    )

    add_tool(
        name="debug_pause",
        description="Pause emulation at the current instruction.",
        risk="mutate_guest",
        title="Pause Emulation",
        idempotent=True,
        schema={"type": "object", "properties": {}},
        handler=lambda args: _pause(client, annotate),
        feature=feature,
    )

    add_tool(
        name="debug_continue",
        description=(
            "Resume emulation from the current pause point. If breakpoints "
            "were added while paused, they arm now and execution runs until "
            "one is hit or it is paused again."
        ),
        risk="mutate_guest",
        title="Resume Emulation",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _continue(client),
        feature=feature,
    )

    add_tool(
        name="debug_step",
        description=(
            "Execute one instruction (or count, up to 64) and pause again. "
            "Only breakpoints already armed by a prior debug_continue are "
            "honored mid-burst with count > 1 - one added since is invisible "
            "until the next continue - and IRQs are serviced only after the "
            "whole burst, not between each instruction, so a large count "
            "isn't equivalent to that many separate debug_step calls."
        ),
        risk="mutate_guest",
        title="Step Instruction",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 64,
                    "description": "Instructions to execute (1-64, default 1).",
                },
            },
        },
        handler=lambda args: _step(client, args, annotate),
        feature=feature,
    )

    add_tool(
        name="debug_step_over",
        description=(
            "Step over the current instruction: if it's a call/int/loop/rep, "
            "run past it in one call instead of single-stepping through "
            "everything it does, by planting a one-shot breakpoint right "
            "after it and resuming. Like debug_continue, the actual stop "
            "happens arbitrarily later (poll debug_wait with the returned "
            "resumed_from_stop_id) - stepped_over:true means that's what "
            "happened. If the current instruction isn't one of those kinds "
            "(or the emulator wasn't paused), it falls back to a plain step "
            "instead: stepped_over:false, stepped:true, and stop already "
            "has the new record synchronously (or stepped:false if nothing "
            "was paused to begin with)."
        ),
        risk="mutate_guest",
        title="Step Over",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _step_over(client, annotate),
        feature=feature,
    )

    add_tool(
        name="debug_run_to",
        description=(
            "Run until execution reaches segment:offset, by planting a "
            "one-shot breakpoint there and resuming - like debug_continue, "
            "the actual stop happens arbitrarily later (poll debug_wait "
            "with the returned resumed_from_stop_id)."
        ),
        risk="mutate_guest",
        title="Run To Address",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "segment": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "Target segment (0x0000..0xFFFF).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "Target offset.",
                },
            },
            "required": ["segment", "offset"],
        },
        handler=lambda args: _run_to(client, args),
        feature=feature,
    )

    add_tool(
        name="debug_step_out",
        description=(
            "Run until the current frame returns, by backtracing "
            "(debug_backtrace) to the caller's return address and planting "
            "a one-shot breakpoint there - like debug_continue, the actual "
            "stop happens arbitrarily later (poll debug_wait with the "
            "returned resumed_from_stop_id). Only proceeds when the "
            "backtrace resolves the caller's frame with high confidence: "
            "status is 'no_confident_caller_frame' (not an error) when it "
            "can't, since the same shaky-frame-pointer heuristics that make "
            "the walk uncertain would make the planted breakpoint just as "
            "likely to land somewhere nonsensical. Check debug_backtrace "
            "first if you want to know why before calling this."
        ),
        risk="mutate_guest",
        title="Step Out",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _step_out(client),
        feature=feature,
    )

    add_tool(
        name="debug_wait",
        description=(
            "Block until the debugger stops again (a breakpoint hit, "
            "another pause, or a step), or timeout_ms elapses - one call "
            "instead of polling debug_status. Pass since_stop_id from a "
            "prior debug_status/debug_pause/debug_step/debug_continue "
            "response (continue's is 'resumed_from_stop_id') so a stop "
            "that already happened isn't missed. Returns {satisfied, "
            "debugging, stop_id, reason, registers, linear_eip, "
            "protected_mode, core, breakpoint, code_bytes}: reason is "
            "'paused', 'breakpoint', 'step', or 'never_stopped' (the "
            "debugger hasn't paused even once since the engine started); "
            "code_bytes is 16 base64 bytes at CS:EIP. satisfied is false "
            "on a genuine timeout - stop_id and the rest still describe "
            "the latest known stop. Adds 'symbol' (nearest known name at "
            "or before CS:EIP, see debug_symbols_load) when one's in "
            "range - omitted otherwise, including whenever no symbols "
            "are loaded or reason is 'never_stopped'. For an "
            "execute/memory breakpoint hit, 'breakpoint' also gets its "
            "own 'symbol' for the watched/armed location, which is "
            "usually a different address than CS:EIP - the code that "
            "changed a watched byte can be anywhere, not just at the "
            "watchpoint itself."
        ),
        risk="read",
        title="Wait For Debugger Stop",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "since_stop_id": {
                    "type": "integer",
                    "description": "Wait for a stop newer than this. Omit to wait for any stop since server start.",
                },
                "timeout_ms": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 15000,
                    "description": "Max wait, milliseconds (1-15000, default 5000).",
                },
            },
        },
        handler=lambda args: _wait(client, args, annotate),
        feature=feature,
    )

    add_tool(
        name="debug_breakpoint_add",
        description=(
            "Add a breakpoint. It is armed only when execution resumes "
            "from a paused state, so pause first (debug_pause) or it sits "
            "inert: on an emulator that has never been paused there is "
            "nothing for debug_continue to resume, nothing gets armed, and "
            "the breakpoint never fires while still reporting 'ok' with an "
            "id and a debug_breakpoint_list entry. Any later pause/continue "
            "cycle arms it. This is not specific to one kind - execute and "
            "memory breakpoints were both observed sitting unarmed this "
            "way, and every kind shares the same activation path. Check "
            "'active' in debug_breakpoint_list to tell armed from inert. "
            "Three kinds:\n"
            "- execute: stop before the instruction at segment:offset runs.\n"
            "- interrupt: stop when the given INT is raised, optionally "
            "matching AH (and AL). E.g. int=0x21, ah=0x3d catches every "
            "DOS file-open call. Omit ah/al to match any value.\n"
            "- memory: a watchpoint - stop when the byte at segment:offset "
            "changes value (trigger='write', the default) or is read "
            "(trigger='read') - not when execution reaches it. Needs a "
            "heavy-debugger build; check "
            "dosbox_status(detail:true).info.capabilities.debugger first "
            "(or just try it - a build without one returns 501 "
            "immediately rather than accepting a breakpoint that would "
            "never fire). Three ceilings decide whether a quiet "
            "watchpoint means anything: it covers exactly one byte, so "
            "a word needs one on each half and a store that only "
            "changes the high byte never fires one armed at the low "
            "byte; the write trigger is a value poll rather than a "
            "store trap, so a store writing back the same value is "
            "invisible; and the stop is reported at the instruction "
            "after the store, not at the store.\n"
            "ignore_count and condition make a hot breakpoint usable: skip "
            "the first N hits (ignore_count), or only actually stop when a "
            "register or memory value compares a certain way (condition). "
            "A skipped hit still counts in hit_count (debug_breakpoint_list) "
            "- it just doesn't stop the emulator. This costs a full "
            "stop/resume cycle per skipped hit, so a condition on a very "
            "hot address is slow, not free. Neither can combine with "
            "once=true (a once-only breakpoint self-deletes on its first "
            "match, before any condition/ignore_count could apply). Adding "
            "a breakpoint at a location that already has one is refused "
            "(409) whenever either carries an ignore_count or condition - "
            "only the first match at a location is ever evaluated, so a "
            "second breakpoint there would silently never get its own "
            "checked; delete the existing one first if you meant to "
            "replace it."
        ),
        risk="mutate_guest",
        title="Add Breakpoint",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "type": {
                    "type": "string",
                    "enum": ["execute", "interrupt", "memory"],
                    "description": "Breakpoint kind.",
                },
                "segment": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "Segment for 'execute'/'memory' breakpoints (0x0000..0xFFFF).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "Offset for 'execute'/'memory' breakpoints.",
                },
                "int": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFF,
                    "description": "Interrupt number for 'interrupt' breakpoints (0x00..0xFF), e.g. 0x21 for DOS API calls.",
                },
                "ah": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFF,
                    "description": "AH value to match for 'interrupt' breakpoints (0x00..0xFF). Omit to match any AH.",
                },
                "al": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFF,
                    "description": "AL value to match for 'interrupt' breakpoints (0x00..0xFF). Omit to match any AL. Only meaningful with 'ah' also set.",
                },
                "trigger": {
                    "type": "string",
                    "enum": ["write", "read"],
                    "description": "For 'memory' breakpoints only: which access fires it (default 'write').",
                },
                "once": {
                    "type": "boolean",
                    "description": "Remove this breakpoint automatically the first time it fires (default false).",
                },
                "ignore_count": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Skip this many genuine hits before actually stopping (default 0). Cannot combine with once=true.",
                },
                "condition": {
                    "type": "object",
                    "additionalProperties": False,
                    "description": (
                        "Only actually stop when this holds (default: always stop on a "
                        "genuine hit). Exactly one of 'register' or "
                        "'segment'/'offset'/'width' - a register comparison or a "
                        "memory-operand comparison. Both forms compare 'value' with "
                        "'op', unsigned. Cannot combine with once=true."
                    ),
                    "properties": {
                        "register": {
                            "type": "string",
                            "description": (
                                "Register to compare: eax/ebx/ecx/edx/esi/edi/esp/ebp, "
                                "ax/bx/cx/dx/si/di/sp/bp, al/bl/cl/dl/ah/bh/ch/dh, or "
                                "cs/ds/es/ss/fs/gs. Mutually exclusive with "
                                "segment/offset/width."
                            ),
                        },
                        "segment": {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": 0xFFFF,
                            "description": "Segment for a memory-operand condition.",
                        },
                        "offset": {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": 0xFFFF,
                            "description": "Offset for a memory-operand condition.",
                        },
                        "width": {
                            "type": "integer",
                            "enum": [1, 2, 4],
                            "description": "Bytes to read for a memory-operand condition: 1, 2, or 4.",
                        },
                        "op": {
                            "type": "string",
                            "enum": ["eq", "ne", "lt", "le", "gt", "ge"],
                            "description": "Comparison operator.",
                        },
                        "value": {
                            "type": "integer",
                            "description": "Value to compare the register/memory operand against.",
                        },
                    },
                    "required": ["op", "value"],
                },
            },
            "required": ["type"],
        },
        handler=lambda args: _breakpoint_add(client, args),
        feature=feature,
    )

    add_tool(
        name="debug_breakpoint_list",
        description=(
            "List all breakpoints. Each entry's 'id' is a stable identifier "
            "(never reused or renumbered) - prefer it for debug_breakpoint_delete. "
            "'index' is only its current position in this list, which shifts "
            "whenever any breakpoint is added or removed. 'hit_count' counts "
            "every genuine match at this breakpoint's location, including "
            "ones skipped by 'ignore_count' or a false 'condition' - it does "
            "not mean the emulator actually stopped that many times. "
            "'active' is whether the breakpoint is armed, not whether it "
            "has hit: one added while the emulator was never paused stays "
            "false and cannot fire until a pause/continue cycle arms it."
        ),
        risk="read",
        title="List Breakpoints",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _breakpoint_list(client),
        feature=feature,
    )

    add_tool(
        name="debug_breakpoint_delete",
        description=(
            "Remove a breakpoint by id (stable, see debug_breakpoint_list) "
            "or by its current index. Specify exactly one of the two, or "
            "omit both to clear all breakpoints."
        ),
        risk="mutate_guest",
        title="Delete Breakpoint",
        idempotent=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "id": {
                    "type": "integer",
                    "description": "Stable id to remove (see debug_breakpoint_list). Mutually exclusive with 'index'.",
                },
                "index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Current list position to remove. Mutually exclusive with 'id'.",
                },
            },
        },
        handler=lambda args: _breakpoint_delete(client, args),
        feature=feature,
    )

    add_tool(
        name="debug_watch_add",
        description=(
            "Add a watched variable: name it and give its segment:offset, "
            "and its live 16-bit value is read fresh (from guest memory, "
            "not a cached copy) every time debug_watch_list is called - "
            "the same IV/watch-panel concept the interactive debugger UI "
            "has, exposed for automation. name is capped at 15 characters."
        ),
        risk="mutate_guest",
        title="Add Watch",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "name": {
                    "type": "string",
                    "maxLength": 15,
                    "description": "Label for this watch (max 15 characters).",
                },
                "segment": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "Segment (0x0000..0xFFFF).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "Offset.",
                },
            },
            "required": ["name", "segment", "offset"],
        },
        handler=lambda args: _watch_add(client, args),
        feature=feature,
    )

    add_tool(
        name="debug_watch_list",
        description=(
            "List all watched variables, with each one's live value read "
            "fresh from guest memory (not cached) at call time. 'address' "
            "is the resolved flat address and the only real identity a "
            "watch has - pass it to debug_watch_delete."
        ),
        risk="read",
        title="List Watches",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _watch_list(client),
        feature=feature,
    )

    add_tool(
        name="debug_watch_delete",
        description=(
            "Remove a watched variable by its 'address' (see "
            "debug_watch_list). Omit to clear every watch."
        ),
        risk="mutate_guest",
        title="Delete Watch",
        idempotent=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "address": {
                    "type": "integer",
                    "description": "Flat address of the watch to remove (see debug_watch_list). Omit to clear all.",
                },
            },
        },
        handler=lambda args: _watch_delete(client, args),
        feature=feature,
    )

    add_tool(
        name="debug_disassemble",
        description=(
            "Decode x86 instructions to assembly text, starting at "
            "segment:offset. Unlike every other debug_* tool, this doesn't "
            "need the engine's debugger capability - it works on any build, "
            "paused or running, since decoding bytes into text has nothing "
            "to do with breakpoints or single-stepping. Each instruction's "
            "'target' is the absolute address a relative branch (Jcc, JMP, "
            "CALL, LOOP*, JCXZ) jumps to, or null for anything else - "
            "including indirect/far branches, where 'text' still renders "
            "correctly but there's no separate address to read. 'bytes' is "
            "the raw instruction bytes, base64. Stops early (truncated:true) "
            "rather than decode an instruction that would run past the end "
            "of emulated memory. Each instruction gets a 'symbol' field "
            "(and 'target_symbol' when 'target' is set) when a loaded "
            "symbol covers that address (debug_symbols_load) - omitted "
            "otherwise."
        ),
        risk="read",
        title="Disassemble",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "segment": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "Segment (0x0000..0xFFFF).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "Offset.",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 256,
                    "description": "Instructions to decode (1-256).",
                },
            },
            "required": ["segment", "offset", "count"],
        },
        handler=lambda args: _disassemble(client, args, annotate),
        feature="disassemble",
    )

    add_tool(
        name="debug_backtrace",
        description=(
            "Walk the call stack via SS:BP, starting at the current CS:EIP. "
            "Unlike every other debug_* tool (except debug_disassemble), "
            "this doesn't need the engine's debugger capability - it works "
            "on any build, paused or running. This is a best-effort "
            "heuristic, not a guaranteed-accurate unwinder: DOS real-mode "
            "code is full of hand-written asm, interrupt handlers and leaf "
            "routines with no BP-based frame at all, so a 1-2 frame result "
            "is common. Each frame's 'confidence' is 'high' only for frame "
            "0 (the live position, not a guess) or a frame whose return "
            "address was independently confirmed by finding the matching "
            "call instruction right before it; 'low' means the BP chain "
            "looked structurally sound but nothing confirmed it's a real "
            "frame - including every frame reached through a far call, "
            "which this deliberately doesn't try to disambiguate from a "
            "near one (a wrong guess there would be worse than admitting "
            "uncertainty). Treat 'low' frames' segment/offset as a guess. "
            "'stopped_reason' says why the walk ended: 'max_frames' means "
            "it hit max_frames and might continue further; anything else "
            "means the chain itself ended or looked invalid there. Each "
            "frame gets a 'symbol' field when a loaded symbol covers its "
            "segment:offset (debug_symbols_load) - omitted otherwise."
        ),
        risk="read",
        title="Backtrace",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "max_frames": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 64,
                    "description": "Frames to walk at most (1-64, default 16).",
                },
            },
        },
        handler=lambda args: _backtrace(client, args, annotate),
        feature="backtrace",
    )

    add_tool(
        name="debug_call",
        description=(
            "Run one guest routine like its callers do, from the state the "
            "debugger is paused in, and put the machine back afterwards - "
            "for differential testing of a reimplementation against the "
            "original. Pause first (debug_pause or a breakpoint hit); "
            "status is 'not_paused' otherwise. kind: far16/near16 in real "
            "mode, near32 in protected mode with a 32-bit code segment; "
            "paging must be off. Each entry in cases (up to 64) runs from "
            "the same paused state with its own register overrides and "
            "memory patches (physical address + base64 bytes); a single "
            "case can be given with top-level registers/memory instead. "
            "return: 'push' (default) pushes the sentinel return address "
            "like a call; use 'replace' when paused at the routine's first "
            "instruction, where the caller's return address is already at "
            "SS:SP, or every stack argument shifts by one slot. ranges "
            "(up to 16, end exclusive, space 'ram' or 'vram') select which "
            "memory to diff. Restored after every case: guest RAM, VGA "
            "memory and latches, CPU/FPU state, cycle counters. Not "
            "restored: device state reached through port I/O, DOSBox-side "
            "DOS state (open files, current directory, EMS mappings, mouse "
            "driver) and machine time. Each result lists every port "
            "access, interrupt and DOSBox handler call, plus 'unrestored': "
            "what the routine may have changed outside the snapshot. A "
            "case with a non-empty unrestored list isn't trustworthy, so "
            "its registers and ranges are withheld (withheld:true) unless "
            "allow_unrestored is true. Hardware interrupts stay off unless "
            "timers is true, so the same inputs give the same result. The "
            "engine handles no other request while the routine runs; "
            "max_cycles and timeout_ms bound it. Needs a debugger build "
            "(feature debug_call); limits are in "
            "dosbox_status(detail:true).info.capabilities.debug_call."
        ),
        risk="mutate_guest",
        title="Call Guest Routine",
        schema=_DEBUG_CALL_SCHEMA,
        handler=lambda args: _call(client, args),
        feature="debug_call",
    )


def _annotate_stop_dict(stop, annotate):
    """Mutates stop (a DebugStopToJson-shaped dict, or the top-level
    dict from debug/wait where those same fields are merged in flat) in
    place, adding 'symbol' for the CS:EIP position and, for an
    execute/memory breakpoint hit, a 'symbol' on the breakpoint
    sub-object for the watched/armed location itself - a memory
    watchpoint's interesting address is where the watch is armed, not
    wherever CS:EIP happened to be when the watched byte changed. No-op
    on None/empty (a route that carries no stop this call, e.g.
    debug_step_over's plant-and-resume path), on the debugger's own
    "never_stopped" placeholder record (registers are present but are
    all-zero filler, not a real position - annotating those would claim
    a symbol for a stop that never actually happened), or when annotate
    itself has nothing loaded to resolve against."""
    if not stop or stop.get("reason") == "never_stopped":
        return
    regs = stop.get("registers")
    if regs:
        symbol = annotate(regs["cs"], regs["eip"])
        if symbol is not None:
            stop["symbol"] = symbol
    bp = stop.get("breakpoint")
    if bp and bp.get("type") in ("execute", "memory"):
        bp_symbol = annotate(bp["segment"], bp["offset"])
        if bp_symbol is not None:
            bp["symbol"] = bp_symbol


def _status(client, annotate=None):
    import mcp.types as types
    result = client.get("/api/v1/debug/status")
    if annotate:
        _annotate_stop_dict(result.get("stop"), annotate)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _pause(client, annotate=None):
    import mcp.types as types
    result = client.post("/api/v1/debug/pause")
    if annotate:
        _annotate_stop_dict(result.get("stop"), annotate)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _continue(client):
    import mcp.types as types
    result = client.post("/api/v1/debug/continue")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _step(client, args, annotate=None):
    import mcp.types as types
    result = client.post("/api/v1/debug/step", json=args)
    if annotate:
        _annotate_stop_dict(result.get("stop"), annotate)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _step_over(client, annotate=None):
    import mcp.types as types
    result = client.post("/api/v1/debug/step_over")
    if annotate:
        _annotate_stop_dict(result.get("stop"), annotate)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _run_to(client, args):
    import mcp.types as types
    result = client.post("/api/v1/debug/run_to", json=args)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _step_out(client):
    import mcp.types as types
    result = client.post("/api/v1/debug/step_out")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _wait(client, args, annotate=None):
    import mcp.types as types
    timeout_ms = args.get("timeout_ms", 5000)
    # httpx's timeout needs slack over the server-side deadline so the
    # engine's own timeout fires first, not the transport's.
    result = client.get("/api/v1/debug/wait", params=args,
                        timeout=(timeout_ms / 1000.0) + 5.0)
    # debug/wait's stop fields are merged flat into the top-level
    # object (unlike status/pause/step's nested "stop"), but
    # _annotate_stop_dict only needs a dict with a "registers" key -
    # result itself qualifies as-is.
    if annotate:
        _annotate_stop_dict(result, annotate)
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


def _breakpoint_add(client, args):
    import mcp.types as types
    result = client.post("/api/v1/debug/breakpoints", json=args)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _breakpoint_list(client):
    import mcp.types as types
    result = client.get("/api/v1/debug/breakpoints")
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


def _breakpoint_delete(client, args):
    import mcp.types as types
    # Pass through whichever of 'id'/'index' the caller sent, rather than
    # picking one - if a confused caller sends both, the engine's own
    # validation rejects it with a clear error instead of one being
    # silently ignored.
    body = {k: args[k] for k in ("id", "index") if k in args}
    if body:
        result = client.delete("/api/v1/debug/breakpoints", json=body)
    else:
        result = client.delete("/api/v1/debug/breakpoints")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _watch_add(client, args):
    import mcp.types as types
    result = client.post("/api/v1/debug/watches", json=args)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _watch_list(client):
    import mcp.types as types
    result = client.get("/api/v1/debug/watches")
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


def _watch_delete(client, args):
    import mcp.types as types
    body = {"address": args["address"]} if "address" in args else None
    if body:
        result = client.delete("/api/v1/debug/watches", json=body)
    else:
        result = client.delete("/api/v1/debug/watches")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _annotate_disassembly(result, annotate):
    # inst['offset']/inst['target'] are physical addresses (segment*16 +
    # a running byte offset across the whole batch), not segment:offset
    # pairs - result['segment'] (the request's own segment, echoed back)
    # is the one segment every instruction in this batch was decoded
    # against, so it's also the one to translate through. A batch that
    # runs past the 0xFFFF-byte mark past that segment (a large count
    # near a segment boundary) produces a live_offset annotate rejects
    # as out of range - the instruction still decodes and renders, it
    # just doesn't get a symbol, same as any other unresolved address.
    segment = result.get("segment")
    if segment is None:
        return
    base = segment * 16
    for inst in result.get("instructions", []):
        symbol = annotate(segment, inst["offset"] - base)
        if symbol is not None:
            inst["symbol"] = symbol
        target = inst.get("target")
        if target is not None:
            target_symbol = annotate(segment, target - base)
            if target_symbol is not None:
                inst["target_symbol"] = target_symbol


def _disassemble(client, args, annotate=None):
    import mcp.types as types
    path = (f"/api/v1/debug/disassemble/{args['segment']}/"
            f"{args['offset']}/{args['count']}")
    result = client.get(path)
    if annotate:
        _annotate_disassembly(result, annotate)
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


def _annotate_backtrace(result, annotate):
    for frame in result.get("frames", []):
        symbol = annotate(frame["segment"], frame["offset"])
        if symbol is not None:
            frame["symbol"] = symbol


def _backtrace(client, args, annotate=None):
    import mcp.types as types
    result = client.get("/api/v1/debug/backtrace", params=args)
    if annotate:
        _annotate_backtrace(result, annotate)
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


def _withhold_unrestored(result):
    """A case with a non-empty unrestored list touched state the
    engine's restore doesn't cover (port I/O, DOSBox-side handlers,
    machine time), so its registers and diffs may not reflect the
    routine alone. PROTOCOL.md 1.15.0 says a client treats those as
    untrustworthy unless it opted in; the opted-out answer keeps
    everything that explains why and drops what would be misleading."""
    for case in result.get("results", []):
        if case.get("unrestored"):
            case.pop("registers", None)
            case.pop("ranges", None)
            case["withheld"] = True


def _call(client, args):
    import mcp.types as types
    body = {k: v for k, v in args.items() if k != "allow_unrestored"}
    timeout_ms = args.get("timeout_ms", _DEBUG_CALL_DEFAULT_TIMEOUT_MS)
    # Same transport slack as _wait: the engine's own deadline must fire
    # before httpx gives up on the connection.
    result = client.post("/api/v1/debug/call", json=body,
                         timeout=(timeout_ms / 1000.0) + 5.0)
    if not args.get("allow_unrestored", False):
        _withhold_unrestored(result)
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]
