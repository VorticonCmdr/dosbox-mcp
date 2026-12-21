# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json


def register(server, client, add_tool, feature=None):
    add_tool(
        name="port_read",
        description=(
            "Read an x86 I/O port. Width is 1 (byte) or 2 (word). "
            "Use for VGA registers, sound cards, HGC control ports. "
            "Not side-effect free: many ports change device state when "
            "read (e.g. 0x3DA resets the VGA attribute flip-flop, 0x60 "
            "consumes a keyboard byte, UART/sound status reads clear "
            "latches), so it is available only in 'full' mode."
        ),
        # Not "read", despite the name: on real (and emulated) hardware
        # an IN instruction is a bus cycle the device sees and may act
        # on - reading 0x3DA resets the attribute-controller flip-flop,
        # reading 0x60 consumes a byte from the keyboard controller,
        # UART/sound-card data and status reads clear latches. Any of
        # those can desynchronize the guest's own driver, which observe
        # mode's "never touch the engine" guarantee is supposed to rule
        # out (the same reasoning that took mem_snapshot out of "read").
        # Classed with port_write - the README already puts all "port
        # I/O" in full mode - and, like port_write, not idempotent:
        # reading the same port twice can return different values and
        # trigger the side effect twice.
        risk="mutate_guest",
        title="Read I/O Port",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "port": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "I/O port address (0x0000..0xFFFF).",
                },
                "width": {
                    "type": "integer",
                    "enum": [1, 2],
                    "description": "Width: 1 (byte) or 2 (word). Default 1.",
                    "default": 1,
                },
            },
            "required": ["port"],
        },
        handler=lambda args: _port_read(client, args),
        feature=feature,
    )

    add_tool(
        name="port_write",
        description=(
            "Write to an x86 I/O port. Width is 1 (byte) or 2 (word). "
            "For Mode X unchaining, Hercules graphics, hardware config. "
            "'value' must fit 'width' (0..255 for a byte, 0..65535 for a "
            "word); a larger one is refused (400), not truncated."
        ),
        risk="mutate_guest",
        title="Write I/O Port",
        # Deliberately not marked idempotent: unlike a plain memory or
        # register set, many I/O ports are index/data pairs or trigger
        # latches where writing the same value twice has a real,
        # port-specific side effect (that's the point of a port, not a
        # memory cell) - see this tool's own Mode X unchaining example.
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "port": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "I/O port address (0x0000..0xFFFF).",
                },
                "value": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 0xFFFF,
                    "description": "Value to write: 0..255 for width 1, 0..65535 for width 2.",
                },
                "width": {
                    "type": "integer",
                    "enum": [1, 2],
                    "description": "Width: 1 (byte) or 2 (word). Default 1.",
                    "default": 1,
                },
            },
            "required": ["port", "value"],
        },
        handler=lambda args: _port_write(client, args),
        feature=feature,
    )


def _port_read(client, args):
    import mcp.types as types
    params = {"port": args["port"], "width": args.get("width", 1)}
    result = client.get("/api/v1/io/port", params=params)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _port_write(client, args):
    import mcp.types as types
    body = {
        "port": args["port"],
        "value": args["value"],
        "width": args.get("width", 1),
    }
    result = client.put("/api/v1/io/port", json=body)
    return [types.TextContent(type="text", text=json.dumps(result))]
