# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json


def register(server, client, add_tool, feature=None):
    add_tool(
        name="dosbox_status",
        description=(
            "Machine state: what program is running, which drives are "
            "mounted, and the engine version - one call answers 'what is "
            "the machine doing right now'. 'is_shell' is true only while "
            "a DOS shell waits at its prompt, so it also answers 'can I "
            "type a command now': it is false during startup, while a "
            "batch file runs and while a program or command is running. "
            "This is a curated summary, not "
            "a passthrough of the underlying routes; set detail:true for "
            "the full raw payload (every unmounted drive letter, build "
            "capabilities and limits, internal timing fields, and "
            "'busy': true while the engine is inside one long API "
            "command, which is why 'emulation' can read 'stalled' "
            "without a hang)."
        ),
        risk="read",
        title="Machine Status",
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "detail": {
                    "type": "boolean",
                    "description": (
                        "Include the full raw status/drives/info payloads "
                        "alongside the summary (default false)."
                    ),
                },
            },
        },
        handler=lambda args: _status(client, args),
    )

    add_tool(
        name="dosbox_shutdown",
        description="Shut down the emulator. Irreversible.",
        risk="destructive",
        title="Shut Down Emulator",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _shutdown(client),
    )

    add_tool(
        name="session_info",
        description=(
            "Connection details for driving the REST API directly: base "
            "URL, where the token in use comes from, and a curl example "
            "that has the shell read it (from its file or "
            "DOSBOX_API_TOKEN). Use this when you need an endpoint the MCP "
            "tools don't wrap, such as saving a video frame to a file. "
            "The token value itself is never returned - it stays out of "
            "transcripts by design."
        ),
        risk="read",
        title="Session Info",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _session_info(client),
    )


def _status(client, args):
    import mcp.types as types

    # /api/v1/program/state is a strict subset of /api/v1/status
    # (segment_name/canonical_name/is_shell/is_booted, just under a
    # different key for the program name) - fetching it too would only
    # repeat data /status already has, so it's not called here at all.
    status = client.get("/api/v1/status")
    drives = client.get("/api/v1/drive").get("drives", [])
    info = client.get("/api/v1/dosbox/info")

    mounted_drives = {
        d["letter"]: {
            "type": d.get("type"),
            "info": d.get("info"),
            "read_only": d.get("read_only"),
            "removable": d.get("removable"),
        }
        for d in drives
        if d.get("mounted")
    }

    out = {
        "running": status.get("running"),
        "emulation": status.get("emulation"),
        "program": status.get("program"),
        "canonical_name": status.get("canonical_name"),
        "is_shell": status.get("is_shell"),
        "is_booted": status.get("is_booted"),
        "frame": status.get("frame"),
        "version": info.get("version"),
        "mounted_drives": mounted_drives,
    }
    if args.get("detail"):
        out["status"] = status
        out["drives"] = drives
        out["info"] = info

    return [types.TextContent(type="text", text=json.dumps(out))]


def _shutdown(client):
    import mcp.types as types
    result = client.post("/api/v1/dosbox/shutdown")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _token_source(config) -> tuple[str | None, str | None, object]:
    """Where the token the connection sends comes from, mirroring its
    own lookup (config.token, else read_token(config.token_file)).

    Returns (token, source, token_path) with source one of "env",
    "file", "memory" or None (no token). Never returns anything the
    caller is meant to print except source and token_path.

    config.token is set at startup from the env var or token file, but
    also by bridge_start to the spawn token it handed its child through
    the child's environment only. The two are told apart by comparing
    against what the env var and the file hold right now rather than by
    tracking where the value came from: that also covers a token file
    rewritten since startup (the remembered token then no longer exists
    anywhere a shell can read it, which is exactly what matters here).
    """
    from dosbox_mcp.config import (
        env_api_token,
        read_token_file,
        resolved_token_path,
    )

    token_path = resolved_token_path(config.token_file)
    env_token = env_api_token()
    try:
        file_token = read_token_file(token_path)
    except OSError:
        file_token = None

    if config.token:
        token = config.token
        if token == env_token:
            source = "env"
        elif token == file_token:
            source = "file"
        else:
            source = "memory"
    else:
        # Same precedence as read_token(): env var first, then file.
        token = env_token or file_token
        source = "env" if env_token else "file" if file_token else None
    return token, source, token_path


def _session_info(client):
    import shlex

    import mcp.types as types

    # `client` is the Connection; its config holds the token actually
    # in use, the configured token_file and webserver_require_auth.
    config = client.config
    base_url = client.base_url
    status_url = shlex.quote(f"{base_url}/api/v1/status")
    token, source, token_path = _token_source(config)

    # The token value never enters the transcript (design rule,
    # self-audit 2026-07-17): each curl example makes the shell fetch it
    # (from the file or the env var) at run time instead. `token` is
    # only ever compared, never formatted into the output.
    info = {"base_url": base_url}
    if source == "file":
        info["token"] = "present"  # nosec B105 - status word, not a secret
        info["token_source"] = "token_file"
        info["token_file"] = str(token_path)
        info["example"] = (
            "curl -H \"Authorization: Bearer "
            f"$(cat {shlex.quote(str(token_path))})\" {status_url}"
        )
    elif source == "env":
        info["token"] = "present"  # nosec B105 - status word, not a secret
        info["token_source"] = "DOSBOX_API_TOKEN"
        info["example"] = (
            f'curl -H "Authorization: Bearer $DOSBOX_API_TOKEN" {status_url}'
        )
    elif source == "memory":
        info["token"] = "present"  # nosec B105 - status word, not a secret
        info["token_source"] = "bridge_memory"
        note = (
            "The token in use is held only in the bridge's memory - "
            "typically the one bridge_start handed to the instance it "
            "spawned. It is not in any file or environment variable your "
            "shell can read (the token file and DOSBOX_API_TOKEN, if "
            "present, hold a different token), so direct REST access to "
            "this instance with a bearer token is not possible that way; "
            "use the MCP tools instead."
        )
        if not config.webserver_require_auth:
            note += (
                " webserver_require_auth=false is set, so a spawned "
                "instance accepts requests without an Authorization "
                "header."
            )
            info["example"] = f"curl {status_url}"
        info["note"] = note
    elif not config.webserver_require_auth:
        info["token"] = "absent"  # nosec B105 - status word, not a secret
        info["note"] = (
            "No token in use: webserver_require_auth=false is set, so no "
            "Authorization header is needed."
        )
        info["example"] = f"curl {status_url}"
    else:
        info["token"] = "absent"  # nosec B105 - status word, not a secret
        info["token_file"] = str(token_path)
        info["note"] = (
            "No token available yet: DOSBOX_API_TOKEN is unset and the "
            "token file does not exist. Start dosbox with "
            "webserver_token_file=true, or export the env var."
        )
    return [types.TextContent(type="text", text=json.dumps(info, indent=2))]
