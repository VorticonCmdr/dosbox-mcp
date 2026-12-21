# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json
import re

from ..connection import to_error_result

# ParseHexHash (src/webserver/wait.cpp) takes exactly 16 hex digits.
# screen_text prints the hash as "hash 0x<16 digits>", so the prefix is
# accepted here and taken off before the request goes out.
_BASELINE_HASH_PATTERN = "^(0[xX])?[0-9A-Fa-f]{16}$"
# fullmatch on the handler side: "$" alone also matches before a
# trailing newline.
_BASELINE_HASH_RE = re.compile("(0[xX])?[0-9A-Fa-f]{16}")
# "count must be between 1 and 100000" (wait.cpp).
MAX_WAIT_FRAMES = 100000

def register(server, client, add_tool, feature=None):
    add_tool(
        name="wait_for",
        description=(
            "Block until a condition is true, or timeout_ms elapses - one "
            "call instead of a poll loop. Returns {satisfied, reason, for, "
            "...}; reason is 'matched', 'timeout', 'emulator_stopped' "
            "(the condition can't progress while paused or stopped in the "
            "debugger), 'shutting_down', or 'error'. Conditions: text "
            "(pattern match against the screen; ignore_case optional), "
            "screen_change (current hash differs from baseline_hash - "
            "source 'text' (default) takes the hash from screen_text's "
            "header, source 'frame' the frame_hash from screen_info, or "
            "either takes the hash a previous wait_for returned; 16 hex "
            "digits, with or without the 0x screen_text prints in "
            "front; an HTTP ETag from those routes is a different value "
            "and does not work), frames (count frames from now, "
            f"1-{MAX_WAIT_FRAMES}), replay_done, memory "
            "(addr/width/value/op, width is 1/2/4, op is "
            "eq/ne/lt/gt/le/ge, default eq, value is unsigned; an "
            "address the guest has paged out just counts as not met), "
            "stopped (debugger builds only), script_done, program "
            "(pattern match, or waits for the program name to change if "
            "pattern is omitted). When the engine restricts its token "
            "(webserver_token_scopes) a wait needs the scope of what it "
            "watches on top of read - media for text and screen_change, "
            "input for replay_done, debug for stopped, script for "
            "script_done - and is refused with 403 insufficient_scope "
            "without it. At most four waits can block at once; a fifth "
            "gets 429 too_many_waiters."
        ),
        risk="read",
        title="Wait For Condition",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "for": {
                    "type": "string",
                    "enum": [
                        "text", "screen_change", "frames", "replay_done",
                        "memory", "stopped", "script_done", "program",
                    ],
                    "description": "The condition to wait for.",
                },
                "timeout_ms": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 15000,
                    "description": "Max wait, milliseconds (1-15000, default 5000).",
                },
                "pattern": {
                    "type": "string",
                    "description": (
                        "Substring to match. Required for 'text'; optional "
                        "for 'program' (omit to wait for the program name "
                        "to change instead)."
                    ),
                },
                "ignore_case": {
                    "type": "boolean",
                    "description": "Case-insensitive match for 'text' (default false).",
                },
                "baseline_hash": {
                    "type": "string",
                    "pattern": _BASELINE_HASH_PATTERN,
                    "description": (
                        "16-hex-digit hash to wait for a change from, "
                        "optionally prefixed 0x as in screen_text's "
                        "header. Required for 'screen_change'."
                    ),
                },
                "source": {
                    "type": "string",
                    "enum": ["text", "frame"],
                    "description": "Which hash 'screen_change' compares (default 'text').",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_WAIT_FRAMES,
                    "description": (
                        "Frames to wait for, relative to now "
                        f"(1-{MAX_WAIT_FRAMES}). Required for 'frames'."
                    ),
                },
                "addr": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFFFFFF,
                    "description": "Linear address to poll. Required for 'memory'.",
                },
                "width": {
                    "type": "integer",
                    "enum": [1, 2, 4],
                    "description": "Byte width to read for 'memory' (default 1).",
                },
                "value": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFFFFFF,
                    "description": (
                        "Unsigned value to compare against "
                        "(0..0xFFFFFFFF, the widest read). Required "
                        "for 'memory'."
                    ),
                },
                "op": {
                    "type": "string",
                    "enum": ["eq", "ne", "lt", "gt", "le", "ge"],
                    "description": "Comparison for 'memory' (default 'eq').",
                },
            },
            "required": ["for"],
        },
        handler=lambda args: _wait_for(client, args),
    )


def _wait_for(client, args):
    import mcp.types as types

    body = dict(args)
    baseline_hash = body.get("baseline_hash")
    if baseline_hash is not None:
        if (not isinstance(baseline_hash, str)
                or not _BASELINE_HASH_RE.fullmatch(baseline_hash)):
            return to_error_result(
                "baseline_hash must be 16 hex digits, optionally "
                f"prefixed 0x, got {baseline_hash!r}",
                tool="wait_for", code="invalid_argument")
        body["baseline_hash"] = baseline_hash[-16:]

    timeout_ms = args.get("timeout_ms", 5000)
    # httpx's timeout needs slack over the server-side deadline so the
    # engine's own timeout fires first, not the transport's.
    result = client.post("/api/v1/wait", json=body,
                         timeout=(timeout_ms / 1000.0) + 5.0)
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]
