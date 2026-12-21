# dosbox-mcp

This is [VorticonCmdr](https://github.com/VorticonCmdr)'s fork of upstream
[dosbox-automation/dosbox-mcp](https://github.com/dosbox-automation/dosbox-mcp),
extended with the debugger, Ghidra address-mapping, symbols, batch, and
wait_for tool groups; it drops upstream's mixer tools. It's published
to PyPI under a different name (`vorticoncmdr-dosbox-mcp`) so it can't
collide with upstream's own published `dosbox-mcp` package.

MCP server for [dosbox-automation](https://dosbox-automation.org):
drive a DOS machine from an AI agent. This particular bridge is built
against [VorticonCmdr's dosbox-automation fork](https://github.com/VorticonCmdr/dosbox-automation) —
most of what's below (the debugger, batch, wait_for, and Ghidra tools)
needs that fork's expanded REST API and isn't present on upstream's own
dosbox-automation builds.

dosbox-automation is a DOSBox fork with a built-in automation API.
This bridge connects any MCP-capable agent runtime (Claude Code and
friends) to a running emulator. The agent can type into DOS programs,
read the screen, capture frames and video, run sandboxed Lua scripts,
inspect memory, and drive a full headless debugger: everything the
automation API offers, as MCP tools.

## Quick start

1. Build [VorticonCmdr's dosbox-automation
   fork](https://github.com/VorticonCmdr/dosbox-automation) and start
   it with the API enabled: `webserver_enabled = true` in its config,
   or `--set webserver_enabled=true` on the command line. (Upstream's
   own dosbox-automation builds don't expose the debugger/batch/wait_for
   routes most of this bridge's tools rely on.)

2. Add the bridge to your MCP client. For Claude Code:

   ```
   claude mcp add dosbox -- uvx --from vorticoncmdr-dosbox-mcp dosbox-mcp
   ```

   Or in a JSON MCP configuration:

   ```json
   {
     "mcpServers": {
       "dosbox": { "command": "uvx", "args": ["--from", "vorticoncmdr-dosbox-mcp", "dosbox-mcp"] }
     }
   }
   ```

   `pipx install vorticoncmdr-dosbox-mcp` or `pip install
   vorticoncmdr-dosbox-mcp` work just as well; the installed command is
   still `dosbox-mcp` either way.

That's it. The bridge finds the running emulator, checks what it can
do, and registers the matching tools. Ask your agent for `bridge_status`
to confirm the connection, or `bridge_start` to have it spawn a
configured emulator itself.

## Configuration

Optional. Write a commented config file to tune the port, spawn an
emulator on demand, or limit what an agent may do:

```
dosbox-mcp setup --init
```

The comments in the generated file explain each setting; `dosbox-mcp
setup` (no flags) prints the current effective config as JSON, and
`dosbox-mcp probe` validates it end-to-end (spawns or attaches, then
reports the negotiated protocol and features).

| Setting | Default | Purpose |
|---|---|---|
| `binary` | *(unset)* | Path to the dosbox binary `bridge_start` spawns. Human-edited only — no tool can change it. |
| `port` | `8386` | Webserver port on `127.0.0.1`, used both to connect and to configure a spawned instance. |
| `headless` | `false` | Spawn without a window (SDL dummy video driver). |
| `mute` | `false` | Spawn without sound output (SDL dummy audio driver). The engine still emulates audio; this just stops it reaching a real device. |
| `protocol` | *(negotiates highest)* | Pin the bridge to a lower protocol version, e.g. `"1.0"`. |
| `mode` | `full` | Capability mode: `observe` (read-only), `interact` (+ input, input recording, video capture, disk-image swapping, lifecycle), `full` (+ memory writes, port I/O incl. `port_read`, register writes, debugger, Lua scripts, `drive_mount`, `mount_lock`). Human-edited only. |
| `token_file` | *(engine default)* | Token file of an already-running instance to attach to. |
| `mount_allowed_bases` | *(empty)* | Up to 5 absolute host directories a spawned instance may let `drive_mount` mount. Human-edited only; unset means every `drive_mount` call is refused by policy. |
| `mount_allowed_image_roots` | *(empty)* | Same mechanism for `drive_swap`'s disk-image source roots. Human-edited only. |
| `webserver_require_auth` | `true` | Disable the engine's bearer-token check on a spawned instance, so `debugger.html`/`control.html` connect with the token field left blank. Only takes effect because a spawned instance always stays bound to `127.0.0.1` - the engine itself refuses this otherwise. Every request on that port is unauthenticated while set, from any local process. Human-edited only. |

Every path in `mount_allowed_bases`/`mount_allowed_image_roots` must be absolute, exist, and be
free of symlink components — same rule the engine itself enforces.

Environment variables override the config file:

| Variable | Purpose |
|---|---|
| `DOSBOX_API_URL` | Target base URL (loopback only: `127.0.0.1`, `::1`, or `localhost`). |
| `DOSBOX_API_TOKEN` | Bearer token by value (a token file is preferred). |
| `DOSBOX_TOKEN_FILE` | Override where the bridge reads the token from. |
| `DOSBOX_MCP_CONFIG` | Override the config file path. |
| `DOSBOX_MCP_GHIDRA_MAP` | Override where Ghidra address-mapping state persists. |

The bridge talks to loopback addresses only; it will not reach out to a remote machine.

## What the agent gets

91 tools across these areas - how many an agent actually sees depends on `mode` and
what the attached engine build supports:

- **Bridge** — `bridge_status`, `bridge_connect`, `bridge_disconnect`, `bridge_start`,
  `bridge_stop`, `bridge_logs`, `bridge_setup`, `bridge_swagger`: connect to, spawn, or inspect the
  emulator and the bridge itself.
- **Session & screen** — `dosbox_status`, `dosbox_shutdown`, `session_info`, `screen_text`,
  `screen_capture`, `screen_info`: what's running, read the screen as text or an image.
- **Input** — `input_key`, `input_sequence`, `input_type`, `replay_status`, `replay_cancel`,
  `record_start`/`pause`/`stop`, `record_status`, `recordings_list`, `recording_delete`,
  `mouse_position`, `mouse_set_position`: drive the keyboard and mouse, with deterministic
  recording and replay. A recording's events can be passed back to `input_sequence` as they are,
  `replay_status` lists keys and buttons still held, and `replay_cancel` releases them.
- **Memory** — `mem_read`, `mem_write`, `mem_search`, `mem_scan`, `dos_memory_map`,
  `dos_ems_status`, `dos_xms_status`, `mem_snapshot`, `mem_diff`, `mem_alloc`, `mem_free`,
  `mem_allocations`: read/write guest memory, walk DOS/EMS/XMS internals, and hunt down a moving
  value with snapshot-and-diff.
- **Freeze** — `freeze_set`, `freeze_list`, `freeze_clear`: lock an address to a fixed value
  every frame (trainer-style).
- **DOS I/O journal** - `dos_io_trace_start`, `dos_io_trace_read`, `dos_io_trace_stop`: record a
  program's INT 21h file reads and seeks with the CPU cycle budget around each call, to see what
  DOS file I/O costs it (`dos_io_trace` feature).
- **CPU & ports** — `cpu_read_registers`, `cpu_write_register`, `port_read`, `port_write`.
- **Debugger** — `debug_status`, `debug_pause`, `debug_continue`, `debug_step`,
  `debug_step_over`, `debug_run_to`, `debug_step_out`, `debug_wait`, `debug_breakpoint_add`,
  `debug_breakpoint_list`, `debug_breakpoint_delete`, `debug_watch_add`, `debug_watch_list`,
  `debug_watch_delete`, `debug_disassemble`, `debug_backtrace`, `debug_call`: full
  pause/step/breakpoint/watch control, with conditions and ignore counts on breakpoints, and
  `debug_call` to run a guest routine from the paused state and restore the machine afterwards
  (protocol 1.15, `debug_call` feature). Execution control needs an
  interpreted CPU core (`normal`/`full`); disassembly and backtrace work on any build.
- **Ghidra address mapping** — `debug_map_set_base`, `debug_map_to_live`, `debug_map_to_ghidra`,
  `debug_map_status`, `debug_map_auto`, `debug_map_delete`: pure client-side arithmetic
  translating between a Ghidra project's addresses and live segment:offset, once anchored at one
  known point.
- **Symbols** — `debug_symbols_load`, `debug_symbols_status`, `debug_symbols_clear`: paste in
  names from a Ghidra MCP server so disassembly, breakpoint hits, backtraces, and the memory map
  show symbol names.
- **Scripts** — `script_load`, `script_start`, `script_status`, `script_log`, `script_stop`:
  run sandboxed Lua inside the emulator for logic that shouldn't need a round-trip per step.
- **Media & drives** — `video_capture_start`/`stop`, `video_capture_status`, `drive_list`,
  `mount_status`, `mount_images`, `drive_swap`, `drive_mount`, `mount_lock`: video recording,
  multi-disk swaps, and mounting a host directory as a drive letter. Paths outside the configured
  roots are refused with `outside_whitelist` whether they exist or not; pass canonical paths, a
  symlinked alias of a root counts as outside.
- **Batch & wait** — `batch_execute` (up to 64 memory/register/port/freeze ops in one atomic
  pass), `wait_for` (block on text appearing, a screen change, elapsed frames, a finished replay,
  a memory condition, a debugger stop, a finished script, or a program change — one call instead
  of a poll loop).

You choose how much reach an agent has, from read-only observation (`mode = observe`) to full
control (`mode = full`, the default) — see the Configuration table above.

### Errors

A failed call comes back with `isError` set and the same shape whatever went wrong, so an agent
can branch on the engine's `error_code` instead of on the wording:

```
[drive_mount POST /api/v1/drive/mount] Blocked by mount policy. mount_status lists the allowed roots. ...
[error_code=outside_whitelist http_status=400 retryable=false]
```

- The text is one block. The readable part comes first: tool and route in brackets, the engine's
  message, and a hint where the bridge has one. The last line is always the trailer:
  `error_code`, `http_status` (the engine's HTTP status, left out when the bridge refused the call
  itself, e.g. `invalid_argument`), `retryable`, and `retry_after_s` when the engine sent
  `Retry-After`.
- `structuredContent` carries the same facts for clients that read it: `error_code`,
  `http_status` (`null` for a bridge-side refusal), `retryable`, `message`, and `tool`, `route`,
  `hint`, `retry_after_s` when there is one.

`error_code` is the engine's own code (PROTOCOL.md lists them), `unknown` when the engine sent
none, or one of the bridge's: `not_connected`, `timeout`, `bad_request`, `engine_restarted`,
`feature_disabled`, `invalid_argument`, `unexpected_response`, `lifecycle_error`.

### Engine token scopes

An engine can restrict its token with `webserver_token_scopes` (unset by default: the token does
everything). The bridge needs these scopes for these tools; a call the token is not scoped for
fails with 403 `insufficient_scope`:

| Scope | Tools |
|---|---|
| *(none)* | `bridge_*`, `session_info`, the Ghidra mapping tools except `debug_map_auto`, the symbol tools |
| `read` | `dosbox_status`, `mem_read`, `mem_search`, `mem_scan`, `mem_snapshot`, `mem_diff`, `mem_allocations`, `dos_memory_map`, `dos_ems_status`, `dos_xms_status`, `dos_io_trace_*`, `freeze_list`, `cpu_read_registers`, `port_read`, `drive_list`, `mount_status`, `mount_images`, `debug_map_auto`, `wait_for` |
| `write` | `mem_write`, `mem_alloc`, `mem_free`, `freeze_set`, `freeze_clear`, `cpu_write_register`, `port_write`, `batch_execute` |
| `input` | `input_*`, `replay_*`, `record_*`, `recordings_list`, `recording_delete`, `mouse_*` |
| `media` | `screen_text`, `screen_capture`, `screen_info`, `video_capture_*` |
| `debug` | every `debug_*` tool that reaches the engine, `debug_disassemble`, `debug_backtrace` and `debug_call` included |
| `script` | `script_*` |
| `control` | `dosbox_shutdown`, `drive_swap`, `drive_mount`, `mount_lock` |

Three tools need a second scope depending on their arguments: `wait_for` needs the scope of what
it waits on (`media` for `text` and `screen_change`, `input` for `replay_done`, `debug` for
`stopped`, `script` for `script_done`), `batch_execute` needs `read` for any op that returns data
(`mem_read`, `cpu_read`, `port_read`, `mem_cas`), and `mem_write` with `expected` needs `read`.

Attaching itself needs no scope. The bridge reads `dosbox/info` when the token has `read`; when
it does not, the engine's 403 still proves the token is valid, and the bridge takes the protocol
version from the public `hello` route instead. `bridge_status` then reports
`features_known: false`: features, capabilities and `instance_id` are unknown, tools are not
checked against features (the engine answers for itself), and an engine restart cannot be told
apart from a stale token.

## Pairs with Ghidra for reverse engineering

The `debugger` feature (execution control: pause/step/continue and
breakpoints) plus the address-mapping and symbol tools (which need no
engine feature at all) let an agent
combine this bridge with a separate Ghidra MCP server: analyze a
program statically in Ghidra, then set breakpoints and interpret a
paused CPU state against the exact same addresses live in DOSBox. The
mapping tools (`debug_map_set_base` and friends) are pure client-side
arithmetic - they don't talk to Ghidra or the engine, just translate
addresses once anchored at one known correspondence point (usually the
entry point). See the "Debugger" and "Ghidra address mapping" sections
of `feelies/REFCARD.md` for the tool list.

## An open protocol

The contract between this bridge and the emulator is written down in
[PROTOCOL.md](PROTOCOL.md) and versioned independently. Everything
through protocol 1.0.0 traces back to upstream dosbox-automation; every
version past that was added for this bridge, and its reference engine
is [VorticonCmdr's dosbox-automation fork](https://github.com/VorticonCmdr/dosbox-automation).
Any DOSBox variant that implements a given protocol version is a valid
peer at that version.

## In the box

Like the games it drives, this one ships with its paper. The `feelies/`
folder holds the manual, a reference card for every tool, an install
sheet, and a tech-support page.

## Requirements

- Python 3.11 or newer
- A running [VorticonCmdr's dosbox-automation
  fork](https://github.com/VorticonCmdr/dosbox-automation) (0.84-vc1 or
  newer) on the same machine — upstream dosbox-automation builds don't
  implement this bridge's debugger/batch/wait_for protocol additions

## License

GPL-2.0-or-later. See LICENSE. The protocol specification
(PROTOCOL.md) is licensed CC-BY-SA-4.0.

---
This project is developed with tooled assistance, but tested, reviewed and
signed off by a human developer.
