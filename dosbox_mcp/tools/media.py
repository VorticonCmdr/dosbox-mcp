# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import json


def register(server, client, add_tool, feature=None):
    add_tool(
        name="video_capture_start",
        description=(
            "Start ZMBV video recording of the emulator screen. "
            "'mode' selects what feeds the encoder: 'raw' (default) is "
            "the emulator framebuffer at native resolution; 'rendered' "
            "is the post-shader output at window resolution as shown "
            "on screen. 'compression' (0-9, store-only to maximum) is "
            "set for that mode and the recording started atomically in "
            "this one call. Refused with a 409 whenever a capture is "
            "already running, whatever the arguments: neither a new "
            "mode nor a new compression level would apply to the "
            "running recording. Stop it first (video_capture_stop)."
        ),
        risk="mutate_guest",
        title="Start Video Capture",
        interact_ok=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["raw", "rendered"],
                    "description": "What feeds the encoder (default 'raw').",
                },
                "compression": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 9,
                    "description": "Zlib level for `mode`, applied before starting.",
                },
            },
        },
        handler=lambda args: _capture_start(client, args),
    )

    add_tool(
        name="video_capture_stop",
        description=(
            "Stop ZMBV video recording. Safe to repeat: status is "
            "'stopped' when a running capture was ended and "
            "'not_capturing' when there was none."
        ),
        risk="mutate_guest",
        title="Stop Video Capture",
        interact_ok=True,
        idempotent=True,
        schema={"type": "object", "properties": {}},
        handler=lambda args: _capture_stop(client),
    )

    add_tool(
        name="video_capture_status",
        description=(
            "Video capture state: whether it's recording, the mode, "
            "the host filesystem path, frames written, elapsed_ms "
            "(measured from when the file was actually created, not "
            "from the start call), bytes_written, the configured "
            "compression_level, and why the last recording ended "
            "(last_stop_reason: none, clean, write_error, "
            "disk_space_low, or size_limit - the file reached the 4 GB "
            "limit of the AVI format and was closed cleanly; start a "
            "new capture to keep recording). bytes_written is a 64-bit "
            "count. "
            "path/frames/elapsed_ms/bytes_written keep reporting the "
            "last recording's final values after it stops - checking "
            "right after stopping is the normal sequence - until the "
            "next capture is started, which resets them and "
            "last_stop_reason. frames "
            "staying at 0 while capturing is true is the tell that "
            "nothing was actually written (e.g. the emulator was "
            "paused the whole time)."
        ),
        risk="read",
        title="Video Capture Status",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _capture_status(client),
    )


def _capture_start(client, args):
    import mcp.types as types
    body = {}
    if "mode" in args:
        body["mode"] = args["mode"]
    if "compression" in args:
        body["compression"] = args["compression"]
    result = client.post("/api/v1/capture/video/start", json=body) if body \
        else client.post("/api/v1/capture/video/start")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _capture_stop(client):
    import mcp.types as types
    result = client.post("/api/v1/capture/video/stop")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _capture_status(client):
    import mcp.types as types
    result = client.get("/api/v1/capture/video/status")
    return [types.TextContent(type="text", text=json.dumps(result))]


def register_drive(server, client, add_tool, feature=None):
    add_tool(
        name="drive_list",
        description=(
            "List drive letters A-Z and what's mounted on each: type "
            "(local/cdrom/fat/iso/virtual), the mounted host path, "
            "read-only, and removable. Unmounted letters get just "
            "{letter, mounted:false} - use this to find a free letter "
            "before drive_swap, or to confirm what a multi-disk "
            "installer is currently reading from."
        ),
        risk="read",
        title="List Drives",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _drive_list(client),
        feature=feature,
    )

    add_tool(
        name="mount_status",
        description=(
            "Whether mounting is locked (mount_lock) and the "
            "directory/image roots an API-origin mount must be under: "
            "allowed_bases for drive_mount, allowed_image_roots for "
            "drive_swap. An empty list means every call of that kind is "
            "refused by policy regardless of path - the out-of-the-box "
            "state until an operator configures mount_allowed_bases or "
            "mount_allowed_image_roots in the primary config. Check "
            "this first if drive_mount or drive_swap keeps returning "
            "outside_whitelist."
        ),
        risk="read",
        title="Mount Policy Status",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _mount_status(client),
        feature=feature,
    )

    add_tool(
        name="mount_images",
        description=(
            "List image files under the configured image roots "
            "(mount_status's allowed_image_roots), grouped by root - "
            "so an agent can discover what's mountable without shell "
            "access. Each entry's path is independently re-validated "
            "against the same policy drive_swap enforces, so a path "
            "returned here will not then be refused by mount policy "
            "(it can still fail structural validation as a disk "
            "image - drive_swap's own not_a_disk_image error). "
            "Non-recursive per root; 'truncated' on a root means it "
            "held more files than the engine's per-root cap."
        ),
        risk="read",
        title="List Mountable Images",
        schema={"type": "object", "properties": {}},
        handler=lambda args: _mount_images(client),
        feature=feature,
    )

    add_tool(
        name="drive_swap",
        description=(
            "Mount or swap a floppy or hard disk image on a drive "
            "letter. For multi-disk installs, call this when the "
            "installer prompts for the next disk. The image path must "
            "resolve under one of mount_status's allowed_image_roots - "
            "an operator-configured whitelist, not something this "
            "call can bypass - and mounting must not be locked "
            "(mount_lock). A path outside the roots always gets "
            "outside_whitelist, whether the file exists or not, and so "
            "does a path that reaches a root only through a symlinked "
            "alias - pass the paths mount_images returns. A drive already on the letter is unmounted "
            "first, then replaced; the internal Z: drive cannot be "
            "replaced. Hard disk images (anything over 2880 KB) get the "
            "geometry IMGMOUNT would detect; CD-ROM images (ISO, CUE) "
            "cannot be swapped in. On refusal nothing was changed and "
            "error_code is one of missing_field, invalid_drive_letter, "
            "mount_locked, file_not_found, mount_failed, virtual_drive "
            "(the letter is the internal drive), unmount_refused (the "
            "drive on the letter would not unmount), "
            "unsupported_image_type (a CD-ROM image), unknown_geometry "
            "(a hard disk image whose CHS geometry cannot be detected), "
            "or a mount-policy reason (does_not_resolve, "
            "not_regular_file, symlink_component, system_path, "
            "outside_whitelist, not_a_disk_image; the others are only "
            "given for paths inside the roots), or page_not_present "
            "(409: the guest has paging on and part of its first "
            "megabyte is unmapped, so the DOS drive tables cannot be "
            "updated right now). This constructs real "
            "disk I/O with the emulator blocked under a 5-second "
            "deadline."
        ),
        risk="mutate_guest",
        title="Swap Disk Image",
        interact_ok=True,
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "drive": {
                    "type": "string",
                    "description": "Drive letter: one letter A-Z, optionally followed by a colon, e.g. 'A' or 'a:'.",
                },
                "image": {
                    "type": "string",
                    "description": "Path to the disk image - see mount_images for what's available.",
                },
            },
            "required": ["drive", "image"],
        },
        handler=lambda args: _drive_swap(client, args),
        feature=feature,
    )

    add_tool(
        name="drive_mount",
        description=(
            "Mount a host directory as a drive letter - the REST "
            "equivalent of the guest's own MOUNT command, directory "
            "form only (image files stay on drive_swap). The path must "
            "resolve under one of mount_status's allowed_bases - an "
            "operator-configured whitelist, not something this call "
            "can bypass - and mounting must not be locked "
            "(mount_lock). On refusal nothing was changed and "
            "error_code is one of missing_field, invalid_drive_letter, "
            "mount_locked, not_a_directory, path_too_long (the resolved "
            "directory is longer than 431 bytes), virtual_drive (the "
            "internal Z: drive cannot be replaced), unmount_refused (the "
            "drive on the letter would not unmount), page_not_present "
            "(409: the guest has paging on and part of its first "
            "megabyte is unmapped), or a mount-policy reason "
            "(does_not_resolve, symlink_component, system_path, "
            "outside_whitelist). A path outside the allowed bases "
            "always gets outside_whitelist, whether it exists or not "
            "and whatever it is; the other reasons are only given for "
            "paths inside them. Unlike MOUNT, an already-mounted letter "
            "is not refused: the drive on it is unmounted first, then "
            "replaced. The path must already be free of symlinks in every "
            "component - resolve it client-side before calling, since "
            "the policy check deliberately looks at the raw path, not "
            "where it resolves to, so a symlink anywhere along the way "
            "is refused even if the real target would be allowed. A "
            "path that reaches a base only through a symlinked alias of "
            "it counts as outside (outside_whitelist)."
        ),
        risk="mutate_guest",
        title="Mount Directory",
        # Full mode only, not interact: exposes a host directory to the
        # guest read-write.
        schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "drive": {
                    "type": "string",
                    "description": "Drive letter: one letter A-Z, optionally followed by a colon, e.g. 'C' or 'c:'.",
                },
                "path": {
                    "type": "string",
                    "description": "Host directory to mount - see mount_status for allowed_bases.",
                },
                "readonly": {
                    "type": "boolean",
                    "description": "Mount read-only (default false).",
                },
                "label": {
                    "type": "string",
                    "description": "Volume label (default '<LETTER>_DRIVE').",
                },
            },
            "required": ["drive", "path"],
        },
        handler=lambda args: _drive_mount(client, args),
        feature=feature,
    )

    add_tool(
        name="mount_lock",
        description=(
            "Freeze the mount configuration: after this, every "
            "further mount attempt is refused - drive_swap, the "
            "guest's own MOUNT/IMGMOUNT/BOOT commands, all of it. "
            "Cannot be undone for the life of the process. Call this "
            "once an install's disk images are all mounted and you "
            "want to guarantee nothing changes the drive layout again."
        ),
        risk="destructive",
        title="Lock Mount Configuration",
        # Full mode only, not interact: irreversible for the life of the
        # engine process.
        schema={"type": "object", "properties": {}},
        handler=lambda args: _mount_lock(client),
        feature=feature,
    )


def _drive_list(client):
    import mcp.types as types
    result = client.get("/api/v1/drive")
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


def _mount_status(client):
    import mcp.types as types
    result = client.get("/api/v1/mount/policy")
    return [types.TextContent(type="text", text=json.dumps(result))]


def _mount_images(client):
    import mcp.types as types
    result = client.get("/api/v1/mount/images")
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


def _drive_swap(client, args):
    import mcp.types as types
    body = {"drive": args["drive"], "image": args["image"]}
    result = client.post("/api/v1/drive/swap", json=body)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _drive_mount(client, args):
    import mcp.types as types
    body = {"drive": args["drive"], "path": args["path"]}
    if "readonly" in args:
        body["readonly"] = args["readonly"]
    if "label" in args:
        body["label"] = args["label"]
    result = client.post("/api/v1/drive/mount", json=body)
    return [types.TextContent(type="text", text=json.dumps(result))]


def _mount_lock(client):
    import mcp.types as types
    result = client.post("/api/v1/mount/lock")
    return [types.TextContent(type="text", text=json.dumps(result))]
