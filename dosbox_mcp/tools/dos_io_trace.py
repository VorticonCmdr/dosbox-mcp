# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json

ROUTE = "/api/v1/dos/io_trace"

# The engine's own caps (capabilities.dos_io_trace.limits). Stated in the
# schemas so that a bad value is refused here, with the tool's name on
# it, and not as a 400 from the engine.
MAX_RECORDS = 4096
MAX_PAGE_RECORDS = 256


def register(server, client, add_tool, feature=None):
    add_tool(
        name="dos_io_trace_start",
        description=(
            "Start recording the file reads (INT 21h AH=3Fh) and seeks "
            "(AH=42h) a guest program makes, each with the CPU cycle "
            "budget before and after the call. For studying how DOS "
            "file I/O eats a program's cycles. Recording does not change "
            "the guest. The journal lives in the engine's memory, keeps "
            "the first 'limit' calls and counts later ones as 'dropped', "
            "so start it close to the stretch you want. Only calls "
            "through INT 21h are seen, not the shell's own commands. "
            "One recording at a time: 409 io_trace_active if one runs "
            "(dos_io_trace_stop first), 409 guest_os_booted once the "
            "guest has booted its own operating system. Read with "
            "dos_io_trace_read."
        ),
        # Not "read": this allocates a journal in the engine and makes
        # every guest read and seek write to it, which observe mode's
        # "never touch the engine" guarantee rules out. Same reasoning
        # as mem_snapshot.
        risk="mutate_guest",
        title="Start DOS I/O Journal",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_RECORDS,
                    "description": (
                        f"Most records to keep (default {MAX_RECORDS})."
                    ),
                },
            },
        },
        handler=lambda args: _start(client, args),
        feature=feature,
    )

    add_tool(
        name="dos_io_trace_read",
        description=(
            "Status of the DOS read/seek journal and one page of its "
            "records, oldest first. Status: active, limit, saved, "
            "dropped (calls made after the journal was full) and "
            "session_id (changes with every start). A page holds at "
            f"most {MAX_PAGE_RECORDS} records: pass the answer's "
            "next_since as 'since' until it equals saved. Each record: "
            "sequence, kind (read/seek), seek_origin, caller {cs, ip} "
            "(return address of the INT 21h, null if it could not be "
            "read), handle, raw_request and request (bytes asked for, "
            "or the seek offset), success, result (bytes read or new "
            "position) or dos_error, drive, disk_type, disk_speed, "
            "cycles_before_io, cycles_before_modify, cycles_after, "
            "cycle_left, pic_before_ms, pic_after_ms. The cycle values "
            "are what is left of the CPU's current run slice. A read "
            "costs 4 cycles per byte: cycles_after is "
            "cycles_before_modify - 4 * result, or 5 when the slice "
            "does not hold that much. Works with no recording too: the "
            "counters are 0 then."
        ),
        risk="read",
        title="Read DOS I/O Journal",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "since": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": MAX_RECORDS,
                    "description": (
                        "Sequence number of the first record to return "
                        "(default 0)."
                    ),
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_PAGE_RECORDS,
                    "description": (
                        "Most records to return (default "
                        f"{MAX_PAGE_RECORDS})."
                    ),
                },
            },
        },
        handler=lambda args: _read(client, args),
        feature=feature,
    )

    add_tool(
        name="dos_io_trace_stop",
        description=(
            "Stop the DOS read/seek recording and discard its journal. "
            "Read the records first, they cannot be recovered. Answers "
            "was_active and the number of records discarded. Safe to "
            "call when nothing is being recorded."
        ),
        risk="mutate_guest",
        title="Stop DOS I/O Journal",
        idempotent=True,
        schema={"type": "object", "properties": {}},
        handler=lambda args: _stop(client),
        feature=feature,
    )


def _start(client, args):
    import mcp.types as types
    if "limit" in args:
        result = client.post(ROUTE, json={"limit": args["limit"]})
    else:
        # No body: the engine takes that as the default limit
        result = client.post(ROUTE)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _read(client, args):
    import mcp.types as types
    params = {key: args[key] for key in ("since", "count") if key in args}
    result = client.get(ROUTE, params=params or None)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _stop(client):
    import mcp.types as types
    result = client.delete(ROUTE)
    return [types.TextContent(type="text", text=json.dumps(result))]
