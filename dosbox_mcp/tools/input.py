# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json
from urllib.parse import quote, urlencode

from ..connection import to_error_result

# Mirrors the engine's own constants (src/webserver/input.h), surfaced
# at runtime via capabilities.input.limits - duplicated here because
# schemas are built once at server startup, before any connection (and
# possibly with none ever made - see bridge_start), so there is no live
# capabilities response to read from at registration time. Keep in sync
# by hand; drift would show up as the bridge accepting/rejecting a
# request the engine disagrees with.
# MaxTypedTextChars. Despite the name the engine compares it with the
# byte length of the UTF-8 text (std::string::size()), so a string of
# 4096 characters only fits when all of them are ASCII.
MAX_TYPED_TEXT_CHARS = 4096
MIN_TYPING_CPS = 0.1
MAX_TYPING_CPS = 1000
MAX_INPUT_EVENTS = 32000
MAX_RECORDING_NAME_LENGTH = 64
MAX_EVENT_TIME_MS = 24 * 60 * 60 * 1000  # 24 hours
MAX_EVENT_FRAME = 1_000_000_000
MAX_MOUSE_COORDINATE = 65535
# MaxMouseDelta: bound on x_rel/y_rel/delta of an input_sequence event.
MAX_MOUSE_DELTA = 32767
# RecordingStore::IsValidName's exact rule (also enforced server-side,
# this is belt-and-suspenders so a bad name never round-trips at all).
_RECORDING_NAME_PATTERN = "^[A-Za-z0-9_-]+$"

# One oneOf branch per event type, matching the engine's own per-type
# field allow-list exactly (src/webserver/input.cpp's allowed_fields) -
# an unknown field, or a field that belongs to a different event type
# (the classic x_rel/x typo), fails schema validation before the
# request goes out, instead of silently dispatching a zero-motion event
# the engine would otherwise accept-and-ignore.
_COMMON_EVENT_PROPS = {
    "t": {
        "type": "number",
        "minimum": 0,
        "maximum": MAX_EVENT_TIME_MS,
        "description": (
            "Absolute position on the sequence timeline in ms "
            "(recording format). Mutually exclusive with 'delay_ms'."
        ),
    },
    "delay_ms": {
        "type": "number",
        "minimum": 0,
        "maximum": MAX_EVENT_TIME_MS,
        "description": (
            "Wait this many ms after the previous event before firing "
            "(relative timing; the natural choice for hand-written "
            "sequences). Mutually exclusive with 't'."
        ),
    },
    "frame": {
        "type": "integer",
        "minimum": 0,
        "maximum": MAX_EVENT_FRAME,
        "description": (
            "Fire on this rendered frame number instead of by elapsed "
            "time. Give it on every event of the chain or on none: a "
            "chain with 'frame' dispatches through the frame-timed "
            "engine instead of the wall-clock-timed one, and one where "
            "only some events carry it is refused (400)."
        ),
    },
}

_TYPE_SPECIFIC_PROPS = {
    "key": {
        "key": {
            "type": "string",
            "description": "KBD_* key name, e.g. KBD_enter, KBD_up, KBD_kp8.",
        },
        "pressed": {
            "type": "boolean",
            "description": "Press (true) or release (false). Default true.",
        },
    },
    "mouse_move": {
        "x_rel": {
            "type": "number",
            "minimum": -MAX_MOUSE_DELTA,
            "maximum": MAX_MOUSE_DELTA,
            "description": "Horizontal mouse delta in pixels, positive is right.",
        },
        "y_rel": {
            "type": "number",
            "minimum": -MAX_MOUSE_DELTA,
            "maximum": MAX_MOUSE_DELTA,
            "description": "Vertical mouse delta in pixels, positive is down.",
        },
        # Warps the cursor directly instead of moving it relatively -
        # the same closed loop as mouse_set_position, folded into a
        # sequence event. A recorded event's own x_abs/y_abs (host
        # window pixels, not this coordinate space) are never round-
        # tripped back through this field - see record_stop's
        # 'host_x_abs'/'host_y_abs'. The one recorded event that does
        # carry x_abs/y_abs is the cursor anchor, in guest pixels.
        "x_abs": {
            "type": "integer",
            "minimum": 0,
            "maximum": MAX_MOUSE_COORDINATE,
            "description": (
                "Warp the cursor to this exact guest pixel X position "
                "instead of moving relatively. Must be given together "
                "with 'y_abs', or not at all; when given, 'x_rel'/"
                "'y_rel' on the same event are ignored. No effect if "
                "the guest never started the INT 33h driver (see "
                "mouse_position's driver_started)."
            ),
        },
        "y_abs": {
            "type": "integer",
            "minimum": 0,
            "maximum": MAX_MOUSE_COORDINATE,
            "description": "Guest pixel Y position. See 'x_abs'.",
        },
        "x_norm": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": (
                "Pointer X position as a fraction of the emulated "
                "screen, 0.0 (left) to 1.0 (right). Moves the mouse "
                "the way an uncaptured host pointer does: the DOS "
                "mouse driver places its cursor from it. Recordings "
                "made with the mouse not captured carry it. Must be "
                "given together with 'y_norm', or not at all, and not "
                "on an event that has 'x_abs'/'y_abs'."
            ),
        },
        "y_norm": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": "Pointer Y position, 0.0 (top) to 1.0 (bottom). See 'x_norm'.",
        },
        # Accepted so that a record_stop dump can be passed back as it
        # is; the engine ignores both.
        "host_x_abs": {
            "type": "number",
            "description": (
                "Ignored. Present in recorded events (host window "
                "pixels at record time) and allowed here so a "
                "recording can be replayed unchanged."
            ),
        },
        "host_y_abs": {
            "type": "number",
            "description": "Ignored. See 'host_x_abs'.",
        },
    },
    "mouse_button": {
        "button": {
            "type": "string",
            "enum": ["left", "right", "middle"],
            "description": "Mouse button.",
        },
        "pressed": {
            "type": "boolean",
            "description": "Press (true) or release (false). Default true.",
        },
    },
    "mouse_wheel": {
        "delta": {
            "type": "number",
            "minimum": -MAX_MOUSE_DELTA,
            "maximum": MAX_MOUSE_DELTA,
            "description": "Wheel movement.",
        },
    },
}


def _event_branch(type_name, *, type_required, required=(),
                  dependent_required=None):
    required = (["type"] if type_required else []) + list(required)
    branch = {
        "type": "object",
        "properties": {
            "type": {
                "type": "string",
                "enum": [type_name],
                "description": (
                    "Event kind. Defaults to 'key' if omitted."
                    if type_name == "key" else "Event kind."
                ),
            },
            **_COMMON_EVENT_PROPS,
            **_TYPE_SPECIFIC_PROPS[type_name],
        },
        "additionalProperties": False,
        **({"required": required} if required else {}),
    }
    if dependent_required:
        branch["dependentRequired"] = dependent_required
    return branch


# 'key' is the only type omission defaults to (matching the engine's
# jev.value("type", "key")), so it's the only branch where 'type' isn't
# required - the other three must name themselves explicitly, which is
# also what stops an event from accidentally satisfying more than one
# branch (oneOf requires exactly one match).
#
# 'key' itself is required on a key event. Engines from protocol 1.16
# on refuse one without a string 'key' (400); older ones fell back to
# the no-key placeholder (see _NO_KEY), so a keyless event - or
# a bare {} / {"pressed": true}, which would otherwise match this
# branch - was armed and "dispatched" as a silent no-op. Requiring it
# only narrows this one branch (the other three are still kept apart
# by their required 'type' enum), so no event that used to match
# exactly one branch can now match two.
_EVENT_ONE_OF = [
    _event_branch("key", type_required=False, required=["key"]),
    _event_branch(
        "mouse_move",
        type_required=True,
        dependent_required={"x_abs": ["y_abs"], "y_abs": ["x_abs"],
                            "x_norm": ["y_norm"], "y_norm": ["x_norm"]},
    ),
    _event_branch("mouse_button", type_required=True),
    _event_branch("mouse_wheel", type_required=True),
]


def register(server, client, add_tool, feature=None):
    add_tool(
        name="input_type",
        description=(
            "Type a string on the DOS keyboard (503 event_queue_full "
            "if the emulator had no room to schedule it: nothing was "
            "typed, retry shortly). Characters are injected "
            "with pacing so the 8-slot i8042 buffer never overflows. "
            "Supports printable ASCII and common symbols (US layout). "
            "Characters with no key on that layout are left out, not "
            "an error: the result's 'chars' is the bytes of text "
            "received, 'typed' how many became keystrokes and 'skipped' "
            "the rest - check 'skipped' is 0 before assuming the whole "
            "string arrived."
        ),
        risk="mutate_guest",
        title="Type Text",
        interact_ok=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "text": {
                    "type": "string",
                    "maxLength": MAX_TYPED_TEXT_CHARS,
                    "description": (
                        f"Text to type (max {MAX_TYPED_TEXT_CHARS} bytes "
                        "of UTF-8, which is that many characters for "
                        "plain ASCII)."
                    ),
                },
                "cps": {
                    "type": "number",
                    "minimum": MIN_TYPING_CPS,
                    "maximum": MAX_TYPING_CPS,
                    "description": "Characters per second (default 30).",
                },
            },
            "required": ["text"],
        },
        handler=lambda args: _input_type(client, args),
        feature=feature,
    )

    add_tool(
        name="input_key",
        description=(
            "Press or release a single key by its KBD_* name. "
            "Use for special keys (F1-F12, arrows, Escape, etc) that "
            "input_type cannot produce."
        ),
        risk="mutate_guest",
        title="Press Key",
        interact_ok=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "key": {
                    "type": "string",
                    "description": "Key name, e.g. KBD_enter, KBD_f1, KBD_esc.",
                },
                "pressed": {
                    "type": "boolean",
                    "description": "True for press, false for release.",
                    "default": True,
                },
            },
            "required": ["key"],
        },
        handler=lambda args: _input_key(client, args),
        feature=feature,
    )

    add_tool(
        name="input_sequence",
        description=(
            "Inject a timed sequence of key, mouse, and wheel events, "
            "either inline ('events') or by replaying a stored named "
            "recording ('recording' - see record_stop and "
            "recordings_list). Provide exactly one. Returns immediately "
            "once the chain is armed (events_scheduled), before any of "
            "it has actually dispatched - use replay_status to track "
            "progress and replay_cancel to stop it early. Refused with "
            "a 409 if a chain of the same kind (timed via "
            "'t'/'delay_ms', or frame-relative via a 'frame' field on "
            "every event - a stored recording always replays frame-"
            "relative) is already running, 404 if 'recording' names "
            "nothing stored, 400 if only some events have 'frame', or "
            "503 event_queue_full (nothing sent, retry shortly) if the "
            "emulator had no room to schedule the chain. "
            "Mouse movement is relative by default (x_rel/y_rel deltas "
            "from the current cursor position); give both 'x_abs' and "
            "'y_abs' on a mouse_move event to warp to an exact guest "
            "pixel position instead (see mouse_position/"
            "mouse_set_position for the same thing outside a sequence), "
            "or both 'x_norm' and 'y_norm' (0.0-1.0) to place the "
            "pointer as a fraction of the screen, like an uncaptured "
            "host mouse; x_abs/y_abs and x_norm/y_norm cannot be "
            "combined on one event. The 'events' of a record_stop "
            "result can be passed back here unchanged: host_x_abs/"
            "host_y_abs are accepted and ignored, and the recording's "
            "first mouse event is preceded by a cursor anchor (a "
            "mouse_move with x_abs/y_abs) so the replay starts from "
            "the same cursor position. "
            "A click is a mouse_button press event followed by a "
            "release event. Unknown fields are rejected with an error "
            "naming the allowed ones; so are a key event without a "
            "'key' and an x_rel/y_rel/delta outside -32767..32767. "
            "'frame' numbers count from the first frame rendered after "
            "the chain was armed. A sequence that ends with a key or "
            "button still pressed leaves it held - send the release "
            "yourself, or call replay_cancel, which releases everything "
            "held (replay_status lists it under 'held') - while one "
            "that is cancelled or aborts itself releases what it had "
            "pressed."
        ),
        risk="mutate_guest",
        title="Inject Input Sequence",
        interact_ok=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "recording": {
                    "type": "string",
                    "maxLength": MAX_RECORDING_NAME_LENGTH,
                    "pattern": _RECORDING_NAME_PATTERN,
                    "description": (
                        "Name of a stored recording to replay instead "
                        "of 'events' - see recordings_list."
                    ),
                },
                "events": {
                    "type": "array",
                    # The engine schedules an empty array as a
                    # successful no-op (events_scheduled: 0) - almost
                    # certainly a caller mistake, not a request.
                    "minItems": 1,
                    "maxItems": MAX_INPUT_EVENTS,
                    "description": (
                        "Input events, dispatched in order on one timeline."
                    ),
                    "items": {"oneOf": _EVENT_ONE_OF},
                },
            },
        },
        handler=lambda args: _input_sequence(client, args),
        feature=feature,
    )

    add_tool(
        name="mouse_position",
        description=(
            "The built-in INT 33h DOS mouse driver's own idea of where "
            "the cursor is and which buttons are down, in guest pixel "
            "coordinates. driver_started is false - x/y/buttons all "
            "defaulted, not meaningful - for a guest that never started "
            "the driver, one talking to the PS/2 or serial mouse "
            "directly instead (Windows 3.x, some protected-mode games), "
            "or one currently running Windows 3.x in 386 Enhanced mode: "
            "none of those have a readable position here."
        ),
        risk="read",
        title="Mouse Position",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _mouse_position(client),
        feature=feature,
    )

    add_tool(
        name="mouse_set_position",
        description=(
            "Warp the DOS mouse driver's cursor to an exact guest "
            "pixel position - not a relative move, a direct jump, "
            "clamped to the driver's currently configured min/max "
            "range. Fires a mouse-moved event so a registered guest "
            "callback runs and the cursor redraws. Returns the position "
            "actually applied, which can differ from the request even "
            "well inside the min/max range: the driver floors both "
            "axes to its own position granularity (a multiple of a few "
            "pixels in most video modes), independent of any clamping. "
            "Refused (409) if the guest never started the INT 33h "
            "driver, or is currently running Windows 3.x in 386 "
            "Enhanced mode - see mouse_position's driver_started."
        ),
        risk="mutate_guest",
        title="Set Mouse Position",
        interact_ok=True,
        idempotent=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "x": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": MAX_MOUSE_COORDINATE,
                },
                "y": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": MAX_MOUSE_COORDINATE,
                },
            },
            "required": ["x", "y"],
        },
        handler=lambda args: _mouse_set_position(client, args),
        feature=feature,
    )

    add_tool(
        name="replay_status",
        description=(
            "Progress of the current (or most recently finished) "
            "input_sequence chain: active, engine (pic/frame/mixed/"
            "none), total, dispatched, remaining, elapsed_ms, "
            "drift_ms, current_frame, and held {keys, buttons}: the "
            "KBD_* keys and mouse buttons that sequences have pressed "
            "and not released, including what finished sequences left "
            "down (replay_cancel releases them). Keeps reporting the finished "
            "run's numbers after it stops, is cancelled, or "
            "self-aborts (stuck too long waiting for keyboard buffer "
            "space - counted in emulated time, so a pause or debugger "
            "stop does not use it up) - checking status right after is "
            "the normal sequence, not an error."
        ),
        risk="read",
        title="Replay Status",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _replay_status(client),
        feature=feature,
    )

    add_tool(
        name="replay_cancel",
        description=(
            "Cancel the running input_sequence chain, if any - drains "
            "it immediately instead of letting it run to completion. "
            "Safe to call when nothing is running (returns "
            "cancelled:false rather than erroring). Keys and mouse "
            "buttons the cancelled chain had pressed and not yet "
            "released are released, and so is everything that already "
            "finished sequences left held, chain or no chain - this is "
            "the one call that gets back to nothing held down or "
            "auto-repeating in the guest. Returns {cancelled, released "
            "{keys, buttons}}: 'released' names what was let go, "
            "'cancelled' only says whether a chain was running. Use "
            "this instead of waiting out a sequence armed by mistake."
        ),
        risk="mutate_guest",
        title="Cancel Replay",
        interact_ok=True,
        idempotent=True,
        schema={"type": "object", "properties": {}},
        handler=lambda args: _replay_cancel(client),
        feature=feature,
    )

    add_tool(
        name="record_start",
        description=(
            "Start recording keyboard and mouse input as the agent (or "
            "a human) drives the guest. Consecutive mouse_move samples "
            "landing in the same rendered frame are coalesced into one "
            "event, so a long mouse-driven session doesn't balloon into "
            "tens of thousands of events. Input injected via "
            "input_sequence/input_key/input_type while recording is "
            "NOT captured (a replay never re-records itself)."
        ),
        risk="mutate_guest",
        title="Start Recording Input",
        interact_ok=True,
        schema={"type": "object", "properties": {}},
        handler=lambda args: _record_start(client),
        feature=feature,
    )

    add_tool(
        name="record_pause",
        description="Toggle pause on the running recording. Refused with 409 if nothing is recording.",
        risk="mutate_guest",
        title="Pause/Resume Recording",
        interact_ok=True,
        schema={"type": "object", "properties": {}},
        handler=lambda args: _record_pause(client),
        feature=feature,
    )

    add_tool(
        name="record_stop",
        description=(
            "Stop recording. Pass 'name' to also save it under that "
            "name (<=64 chars, letters/digits/-/_) in the process-"
            "lifetime named recording store - see recordings_list and "
            "input_sequence's 'recording' field to replay it later. An "
            "invalid name is refused (400) without stopping the "
            "recording; a full store (max 20 - see "
            "dosbox_status(detail:true).info.capabilities.input.limits."
            "max_stored_recordings) is refused (503, error_code "
            "registry_full) the same way - delete one first. Pass "
            "include_events:false to omit the captured events from the "
            "response body, useful "
            "once you're also saving by name and don't need the raw "
            "list. The events can be passed to input_sequence as they "
            "are. A mouse_move has x_rel/y_rel plus host_x_abs/"
            "host_y_abs (host window pixels, for inspection only) and, "
            "when the mouse was not captured, x_norm/y_norm; the first "
            "mouse event is preceded by a cursor anchor, a mouse_move "
            "with x_abs/y_abs in guest pixels. The response's 'truncated' is true if the recording "
            "hit the 32000-event cap and lost the tail."
        ),
        risk="mutate_guest",
        title="Stop Recording Input",
        interact_ok=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "name": {
                    "type": "string",
                    "maxLength": MAX_RECORDING_NAME_LENGTH,
                    "pattern": _RECORDING_NAME_PATTERN,
                    "description": "Save the recording under this name.",
                },
                "include_events": {
                    "type": "boolean",
                    "description": "Set false to omit 'events' from the response (default true).",
                },
            },
        },
        handler=lambda args: _record_stop(client, args),
        feature=feature,
    )

    add_tool(
        name="record_status",
        description=(
            "Whether a recording is active/paused, its event count and "
            "duration so far, and whether it has hit the event cap "
            "(truncated)."
        ),
        risk="read",
        title="Recording Status",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _record_status(client),
        feature=feature,
    )

    add_tool(
        name="recordings_list",
        description=(
            "Metadata for every recording currently in the named "
            "store: name, event_count, duration_ms, truncated. "
            "Process-lifetime and in-memory - nothing here survives a "
            "restart. Use input_sequence {\"recording\": \"<name>\"} to "
            "replay one."
        ),
        risk="read",
        title="List Recordings",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _recordings_list(client),
        feature=feature,
    )

    add_tool(
        name="recording_delete",
        description=(
            "Delete a stored recording by name. 404 if no recording "
            "has that name. Frees a slot in the store (max 20)."
        ),
        risk="mutate_guest",
        title="Delete Recording",
        interact_ok=True,
        idempotent=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "name": {
                    "type": "string",
                    "maxLength": MAX_RECORDING_NAME_LENGTH,
                    "pattern": _RECORDING_NAME_PATTERN,
                },
            },
            "required": ["name"],
        },
        handler=lambda args: _recording_delete(client, args),
        feature=feature,
    )


# The key table's placeholder for "no key". It presses nothing; engines
# from protocol 1.16 on answer 400 to it on the input routes, older ones
# armed it as a silent no-op. Refused here either way. A recording can
# still contain it, for a key the recorder had no name for.
_NO_KEY = "KBD_NONE"


def _no_key_error(tool):
    return to_error_result(
        f"{_NO_KEY} is not a key: it presses nothing and the engine "
        "refuses it. Name a real key (KBD_enter, KBD_a, ...); in a "
        "recording dump, drop the events that carry it.",
        tool=tool, code="invalid_argument")


def _is_no_key(key):
    return isinstance(key, str) and key.upper() == _NO_KEY


def _input_type(client, args):
    import mcp.types as types
    # The schema's maxLength counts characters; the engine's limit is
    # in bytes.
    text_bytes = len(args["text"].encode("utf-8"))
    if text_bytes > MAX_TYPED_TEXT_CHARS:
        return to_error_result(
            f"text is {text_bytes} bytes of UTF-8, the limit is "
            f"{MAX_TYPED_TEXT_CHARS} - send it in several calls",
            tool="input_type", code="invalid_argument")
    body = {"text": args["text"]}
    if "cps" in args:
        body["cps"] = args["cps"]
    result = client.post("/api/v1/input/type", json=body)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _input_key(client, args):
    import mcp.types as types
    if _is_no_key(args["key"]):
        return _no_key_error("input_key")
    pressed = args.get("pressed", True)
    events = [{"type": "key", "key": args["key"], "pressed": pressed}]
    if pressed:
        events.append({"type": "key", "key": args["key"], "pressed": False})
    result = client.post("/api/v1/input/sequence", json={"events": events})
    return [types.TextContent(type="text", text=json.dumps(result))]


def _input_sequence(client, args):
    import mcp.types as types
    # Exactly one of events/recording. Checked here rather than as a
    # top-level oneOf in the schema: some MCP clients mishandle
    # oneOf/anyOf at the top of a tool's inputSchema, which must stay a
    # plain type:object with properties. The engine would reject both
    # (400) and neither (400) too, but only after a round trip and
    # with a message that doesn't name this tool's fields as a pair.
    if ("events" in args) == ("recording" in args):
        return to_error_result(
            "provide exactly one of 'events' (inline events) or "
            "'recording' (a stored recording's name)",
            tool="input_sequence", code="invalid_argument")
    body = {}
    if "events" in args:
        if any(isinstance(event, dict) and _is_no_key(event.get("key"))
               for event in args["events"]):
            return _no_key_error("input_sequence")
        body["events"] = args["events"]
    if "recording" in args:
        body["recording"] = args["recording"]
    result = client.post("/api/v1/input/sequence", json=body)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _mouse_position(client):
    import mcp.types as types
    result = client.get("/api/v1/input/mouse")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _mouse_set_position(client, args):
    import mcp.types as types
    body = {"x": args["x"], "y": args["y"]}
    result = client.post("/api/v1/input/mouse", json=body)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _replay_status(client):
    import mcp.types as types
    result = client.get("/api/v1/input/replay/status")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _replay_cancel(client):
    import mcp.types as types
    result = client.delete("/api/v1/input/replay")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _record_start(client):
    import mcp.types as types
    result = client.post("/api/v1/input/record/start")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _record_pause(client):
    import mcp.types as types
    result = client.post("/api/v1/input/record/pause")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _record_stop(client, args):
    import mcp.types as types
    params = {}
    if "name" in args:
        params["name"] = args["name"]
    if args.get("include_events") is False:
        params["include_events"] = "false"
    path = "/api/v1/input/record/stop"
    if params:
        path += "?" + urlencode(params)
    result = client.post(path)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _record_status(client):
    import mcp.types as types
    result = client.get("/api/v1/input/record/status")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _recordings_list(client):
    import mcp.types as types
    result = client.get("/api/v1/input/recordings")
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


def _recording_delete(client, args):
    import mcp.types as types
    result = client.delete(f"/api/v1/input/recordings/{quote(args['name'], safe='')}")
    return [types.TextContent(type="text", text=json.dumps(result))]
