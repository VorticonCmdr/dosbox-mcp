# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json


def register(server, client, add_tool, feature=None):
    add_tool(
        name="freeze_set",
        description=(
            "Lock a memory address to a value. The value is rewritten every "
            "frame, trainer-style. Width is 1/2/4 bytes, little-endian. "
            "'value' is unsigned and must fit 'width' (0..255, 0..65535 or "
            "0..4294967295) - a larger one is refused (400), not cut down; "
            "for a negative number send its two's complement. Calling again "
            "with the same address updates the value."
        ),
        risk="mutate_guest",
        title="Freeze Memory Value",
        idempotent=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "address": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFFFFFF,
                    "description": "Physical memory address to freeze.",
                },
                "value": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFFFFFF,
                    "description": "Value to hold at the address. Unsigned; must fit 'width'.",
                },
                "width": {
                    "type": "integer",
                    "enum": [1, 2, 4],
                    "description": "Width in bytes: 1, 2, or 4 (default 1).",
                    "default": 1,
                },
            },
            "required": ["address", "value"],
        },
        handler=lambda args: _freeze_set(client, args),
        feature=feature,
    )

    add_tool(
        name="freeze_list",
        description="List all active memory freezes.",
        risk="read",
        title="List Freezes",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _freeze_list(client),
        feature=feature,
    )

    add_tool(
        name="freeze_clear",
        description=(
            "Remove a freeze. Pass an address to remove that one (404 if "
            "nothing is frozen there; status 'removed'), or omit it to "
            "clear all freezes (status 'cleared')."
        ),
        risk="mutate_guest",
        title="Clear Freeze",
        idempotent=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "address": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFFFFFF,
                    "description": "Address to unfreeze. Omit to clear all.",
                },
            },
        },
        handler=lambda args: _freeze_clear(client, args),
        feature=feature,
    )


def _freeze_set(client, args):
    import mcp.types as types
    body = {
        "address": args["address"],
        "value": args["value"],
        "width": args.get("width", 1),
    }
    result = client.post("/api/v1/memory/freeze", json=body)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _freeze_list(client):
    import mcp.types as types
    result = client.get("/api/v1/memory/freeze")
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


def _freeze_clear(client, args):
    import mcp.types as types
    if "address" in args:
        result = client.delete("/api/v1/memory/freeze",
                               json={"address": args["address"]})
    else:
        # No body at all: the engine clears everything only for an
        # empty body or {}, and answers 400 to any other one.
        result = client.delete("/api/v1/memory/freeze")
    return [types.TextContent(type="text", text=json.dumps(result))]
