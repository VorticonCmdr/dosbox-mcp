# REFERENCE CARD - dosbox-mcp tools

Keep this by the keyboard. Every tool, one block, with an example call
in the arguments an MCP client passes. Tools marked (read-only) are
safe to auto-approve. A tool's feature flag (if any) must be enabled in
the engine build, and the tool must be within your capability mode.

## Bridge tools (about the bridge itself)

These work whether or not an engine is connected.

- **bridge_status** (read-only) - bridge version, highest protocol it
  implements, connection state, engine version, effective (negotiated)
  protocol, the attached engine's instance_id (changes across a
  restart), features, mode, managed instance, token presence. `{}`
- **bridge_connect** - attach to the running engine explicitly; reports
  a precise reason on failure. `{}`
- **bridge_disconnect** - detach; the engine keeps running. `{}`
- **bridge_start** - spawn the engine binary from the config file (with
  an isolated config dir) and attach. `{}`
- **bridge_stop** - stop the instance this bridge spawned (never one it
  only attached to). `{}`
- **bridge_logs** (read-only) - tail the spawned instance's output.
  `{"n": 50}`
- **bridge_setup** - change safe settings (port, headless, protocol).
  Binary path and mode are human-edited only.
  `{"port": 8386, "headless": true}`
- **bridge_swagger** (read-only) - digest of the engine's OpenAPI
  surface: route counts and anything unknown to the protocol. `{}`

## Session and screen

- **dosbox_status** (read-only) - machine and program state in one call.
  `is_shell` is true only while a shell waits at its prompt, not during
  startup, a batch file or a running program. `{}`
- **dosbox_shutdown** - shut the emulator down. Irreversible. `{}`
- **session_info** (read-only) - base URL and token location for
  driving the REST API directly (never the token value). `{}`
- **screen_text** (read-only) - read the text-mode screen. `{}`
- **screen_capture** (read-only) - capture a frame as an image. `{}`
- **screen_info** (read-only) - current video mode and geometry. `{}`

## Input (feature: input)

- **input_key** - press one named key.
  `{"key": "KBD_enter"}`
- **input_sequence** - a timed sequence of key and mouse events on one
  timeline (each event has a `type`, its data, and an optional
  `delay_ms`), or replay a stored recording by name instead. A
  `mouse_move` takes `x_rel`/`y_rel`, `x_abs`/`y_abs` (guest pixels) or
  `x_norm`/`y_norm` (0.0-1.0 of the screen); each pair goes together
  and the last two cannot be combined. `frame` goes on every event or
  on none (400 otherwise). The events of a record_stop result can be
  passed back unchanged, apart from any whose key is the placeholder
  `KBD_NONE`: it is not a key and is refused, so drop those events.
  503 `event_queue_full` means nothing was sent; retry shortly.
  `{"events": [{"key": "KBD_up"}, {"key": "KBD_enter", "delay_ms": 100}]}`
  or `{"recording": "install-run-1"}`
- **input_type** - type a string, paced so the keyboard buffer keeps
  up. The result says how many characters were `typed` and how many
  `skipped` (no key on the US layout). `{"text": "dir *.exe"}`
- **replay_status** (read-only) - progress of the current or most
  recently finished input_sequence chain: active, engine, total,
  dispatched, remaining, elapsed_ms, drift_ms, current_frame, and
  `held: {keys, buttons}` - what sequences have pressed and not
  released, finished ones included. `{}`
- **replay_cancel** - stop the running input_sequence chain early and
  release every key and button that sequences left held, also when no
  chain is running. Returns `{cancelled, released: {keys, buttons}}`.
  `{}`
- **record_start** - start recording keyboard/mouse input. `{}`
- **record_pause** - toggle pause on the running recording. `{}`
- **record_stop** - stop recording. Pass `name` to also save it in the
  named store (see recordings_list); `include_events:false` omits the
  raw event list from the response.
  `{"name": "install-run-1", "include_events": false}`
- **record_status** (read-only) - recording/paused, event count,
  duration, truncated. `{}`
- **recordings_list** (read-only) - metadata for every stored
  recording: name, event_count, duration_ms, truncated. `{}`
- **recording_delete** - remove a stored recording by name.
  `{"name": "install-run-1"}`
- **mouse_position** (read-only) - the DOS mouse driver's cursor
  position and button state, in guest pixels. `driver_started:false`
  if the guest never started the INT 33h driver. `{}`
- **mouse_set_position** - warp the cursor to an exact guest pixel
  position (clamped to the driver's screen range), instead of moving
  it relatively. `{"x": 160, "y": 100}`

## Memory (feature: memory)

- **mem_read** (read-only) - read guest memory at a linear offset or
  at segment:offset. Returns `addr` and the bytes as base64, or as a
  `view` (`hex`, `bytes`, `words`, `dwords`, `text`). The register
  snapshot comes only with `include_registers: true`.
  `{"offset": 4660, "length": 64}`
- **mem_write** - write bytes to guest memory. Optional `expected`
  performs a compare-and-swap, refusing the write if the current bytes
  don't match; with a scoped engine token that form needs the read
  scope too. `{"offset": 4660, "data": "AAECAw=="}`
- **mem_search** (read-only) - scan a range for a value (width 1/2/4).
  `{"start": 0, "end": 655360, "value": 100, "width": 2}`
- **mem_scan** (read-only) - scan a range for a masked byte signature,
  Ghidra's copyable-byte-string format: space-separated hex-pair bytes
  and `??` wildcards, 1-256 tokens, at least one fixed byte.
  `{"pattern": "8B 46 ?? 50 E8", "start": 0, "end": 1048576}`
- **dos_memory_map** (read-only) - walk the DOS MCB chain: which PSP
  owns which block; free/largest-free byte summary. A block's `type`
  is the letter `M`, or `Z` for the last one. `detail:true` for raw
  internals. `{}`
- **dos_ems_status** (read-only) - guest-visible EMS state: driver
  enabled, total/free 16KB pages, and every active handle's name, page
  count, and current page-frame mapping. `{}`
- **dos_xms_status** (read-only) - guest-visible XMS state:
  total/largest-free KB, A20 line state, HMA/UMB ownership, and every
  allocated handle's size and lock count. `{}`
- **mem_snapshot** - capture a memory range (up to 16 MB) for later
  comparison; returns a `handle` to pass to mem_diff.
  `{"start": 0, "end": 65536}`
- **mem_diff** - compare current memory against a snapshot handle,
  narrowing surviving candidates on each call - the classic "find the
  address of my HP counter" workflow. `op` is `changed`, `unchanged`
  (or `equals`), `increased`, or `decreased`, each re-baselined against
  the *previous* mem_diff call, not the original snapshot.
  `{"handle": 1, "op": "decreased", "width": 2}`
- **mem_alloc** - allocate guest memory through the DOS/XMS allocator.
  `area` is `CONV` (default), `UMA`, or `XMS` (best-fit only). The
  block belongs to the system, not to the running program, and stays
  until mem_free. `{"size": 1024, "area": "CONV"}`
- **mem_free** - free a block previously returned by mem_alloc;
  answers `{status, addr}`. Refuses (`owner_changed`) if the guest has
  since freed or changed the block. `{"addr": 4660}`
- **mem_allocations** (read-only) - this API's own live allocations,
  plus free-memory totals per area. Blocks the guest freed or changed
  drop off the list. `{}`

## Freeze (feature: freeze)

- **freeze_set** - lock an address to a value each frame (the trainer
  primitive). The value is unsigned and has to fit the width.
  `{"address": 4660, "value": 999, "width": 2}`
- **freeze_list** (read-only) - list active freezes. `{}`
- **freeze_clear** - clear one freeze or all.
  `{"address": 4660}`

## DOS I/O journal (feature: dos_io_trace)

For finding out what DOS file I/O does to a program's CPU cycles.

- **dos_io_trace_start** - start recording a program's INT 21h file
  reads (AH=3Fh) and seeks (AH=42h), each with the CPU cycle budget
  before and after. Keeps the first `limit` calls (1-4096, default
  4096) and counts later ones as dropped. Does not change the guest.
  One recording at a time. `{"limit": 500}`
- **dos_io_trace_read** (read-only) - status (`active`, `saved`,
  `dropped`, `session_id`) and one page of records, at most 256. Pass
  `next_since` as `since` until it equals `saved`. A read is charged 4
  cycles per byte, or cut to 5 cycles when the slice holds less.
  `{"since": 0, "count": 64}`
- **dos_io_trace_stop** - stop and discard the journal. Read it first.
  `{}`

## CPU and ports

- **cpu_read_registers** (read-only) - read all CPU registers: general,
  segment, eip, flags (feature: cpu_registers). `{}`
- **cpu_write_register** - write a CPU register (feature: cpu_control).
  In protected mode a segment register is checked like a guest MOV:
  409 `selector_rejected` for a selector it would not load, 409
  `cs_write_unsupported` for any write to CS, 409 `page_not_present`
  when the descriptor is unmapped. The register is unchanged then.
  `{"register": "eax", "value": 0}`
- **port_read** - read an x86 I/O port (feature: port_io). Not
  read-only: many ports change device state when read (0x3DA, 0x60,
  UART/sound status), so it needs full mode.
  `{"port": 968, "width": 1}`
- **port_write** - write an x86 I/O port (feature: port_io).
  `{"port": 968, "value": 1, "width": 1}`

## Debugger (feature: debugger)

Execution control. Breakpoints and stepping only fire with an
interpreted CPU core (`core = normal` or `full`); disassembly and
backtrace work on any build regardless of the debugger capability. See
PROTOCOL.md.

- **debug_status** (read-only) - whether execution is paused. `{}`
- **debug_pause** - pause at the current instruction. A no-op that
  returns the same stop when already paused. `{}`
- **debug_continue** - resume; breakpoints are disarmed while paused
  and arm again here. Returns immediately, does not wait for a
  breakpoint. `{}`
- **debug_step** - execute 1-64 instructions, pause again. A burst that
  reaches a breakpoint ends there (reason `breakpoint`). Status
  `pending` means the stop is still on its way: fetch it with
  debug_wait and the returned `resumed_from_stop_id`. `{"count": 1}`
- **debug_step_over** - step over the current instruction if it's a
  call/int/loop/rep (plants a one-shot breakpoint past it and resumes);
  falls back to a plain step otherwise. The actual stop happens later -
  poll debug_wait with the returned `resumed_from_stop_id`. `{}`
- **debug_run_to** - run until execution reaches segment:offset (a
  one-shot breakpoint). Same "stop happens later" shape as step_over.
  The one-shot breakpoint goes away at the next stop of any kind.
  `offset` is 32-bit here and on breakpoints, watches and
  debug_disassemble, for protected-mode code.
  `{"segment": 4660, "offset": 256}`
- **debug_step_out** - run until the current frame returns, via a
  backtrace-derived return address. `no_confident_caller_frame` (not an
  error) if the backtrace can't resolve the caller with high
  confidence. `{}`
- **debug_wait** (read-only) - block until the debugger stops again (breakpoint,
  pause, or step), or timeout_ms elapses - one call instead of polling
  debug_status. Pass `since_stop_id` from a prior stop so one that
  already happened isn't missed. Without it: the current stop when
  paused, the next stop when running.
  `{"since_stop_id": 3, "timeout_ms": 5000}`
- **debug_breakpoint_add** - add an execute/interrupt/memory
  breakpoint. Optional `once`, `ignore_count`, register/memory
  `condition`; memory breakpoints take `trigger: "write"` (default) or
  `"read"`. Armed at once when added while the guest runs. At most 256.
  `{"type": "interrupt", "int": 33, "ah": 61}`
- **debug_breakpoint_list** (read-only) - list breakpoints; `id` is
  stable, `index` is positional and shifts as breakpoints are added or
  removed. `active` is false for all of them while paused. `{}`
- **debug_breakpoint_delete** - remove one by id or index, or all if
  both are omitted. `{"id": 1}`
- **debug_watch_add** - add a named 16-bit watched variable at
  segment:offset - the IV/watch-panel concept, exposed for automation.
  `{"name": "hp", "segment": 4660, "offset": 256}`
- **debug_watch_list** (read-only) - list watches, each with a live
  value read fresh from guest memory (not cached) at call time. `{}`
- **debug_watch_delete** - remove a watch by its resolved flat
  `address` (see debug_watch_list), or all if omitted.
  `{"address": 987654}`
- **debug_disassemble** (read-only) - decode x86 instructions to
  assembly text from segment:offset. Doesn't need the debugger
  capability - works on any build, paused or running.
  `{"segment": 4660, "offset": 256, "count": 10}`
- **debug_backtrace** (read-only) - best-effort SS:BP call-stack walk
  from the current CS:EIP, with per-frame confidence. Also works on any
  build. `{"max_frames": 8}`
- **debug_call** - run a guest routine from the paused state, once
  per case, and restore the machine afterwards; returns registers,
  memory diffs for the given `ranges` and anything the restore can't
  cover (`unrestored`). `kind` is `far16`/`near16` in real mode,
  `near32` in protected mode. Has its own feature flag, `debug_call`.
  `{"kind": "far16", "segment": 4096, "offset": 256, "cases": [{"registers": {"eax": 10}}], "ranges": [{"start": 131072, "end": 143360}]}`

## Ghidra address mapping (no feature flag)

Bridge-side arithmetic only - no engine call, no dependency on Ghidra
itself, so these work on any engine build and in every capability
mode (debug_map_auto is the exception: it scans live memory, so it
needs the memory feature and full mode). Anchors a Ghidra static address against a live segment:offset
(get the latter from `cpu_read_registers`) so the two tools' addresses
translate directly. Exact for .COM programs and single-segment .EXE
programs. Don't expect the raw numbers to already match before
anchoring: Ghidra's real-mode loader can't rebase a .COM import to a
segment:0x0100 layout (it requires a zero segment offset), so it
typically lands at 0000:0000, a constant 0x100 below every live
address - anchoring absorbs that automatically.

- **debug_map_set_base** - anchor the mapping at one known
  correspondence point, e.g. the entry point, for the Ghidra span
  `ghidra_start` (inclusive) to `ghidra_end` (exclusive) under a
  `label`. All six fields are required.
  `{"ghidra_address": 256, "live_segment": 4660, "live_offset": 256, "ghidra_start": 0, "ghidra_end": 65536, "label": "main"}`
- **debug_map_to_live** (read-only) - Ghidra address -> segment:offset.
  `{"ghidra_address": 336}`
- **debug_map_to_ghidra** (read-only) - segment:offset -> Ghidra
  address; refuses rather than guessing if the segment doesn't match
  the anchor. `{"live_segment": 4660, "live_offset": 336}`
- **debug_map_status** (read-only) - the current mapping, if any; flags
  a stale (unanchored) range reloaded from disk. `{}`
- **debug_map_delete** - remove one range by `label`, or every range if
  `label` is omitted. Ranges persist in one map shared by every
  program, and a span overlapping a differently-labeled range is
  refused - clear the previous program's ranges before mapping a new
  one. `{"label": "main"}`
- **debug_map_auto** - anchor automatically: give the same Ghidra-style
  byte pattern mem_scan takes plus the Ghidra address it corresponds
  to, and this locates it live (optionally narrowing the scan range)
  and derives the anchor from the DOS MCB chain. Only correct for
  `.COM`-style single-segment programs; needs full capability mode
  since it reads live engine memory.
  `{"pattern": "8B 46 ?? 50 E8", "ghidra_address": 4211, "ghidra_start": 256, "ghidra_end": 8192, "label": "main"}`

## Symbols (no feature flag)

Kept in the bridge like the address map: no engine call, any build,
any mode.

- **debug_symbols_load** - load function/global names by pasting raw
  output from a Ghidra MCP server's `list_functions`/`list_globals`/
  `list_functions_enhanced`. Adds a `symbol` field to disassembly,
  debugger stop records, backtrace frames, and the DOS memory map.
  Requires an anchored mapping range first (see debug_map_set_base).
  Merges into the existing table; debug_symbols_clear starts fresh.
  `{"text": "<pasted Ghidra tool output>"}`
- **debug_symbols_status** (read-only) - how many symbols are
  currently loaded. `{}`
- **debug_symbols_clear** - drop every loaded symbol, e.g. before
  loading a different program's. `{}`

## Scripts (the escape hatch)

- **script_load** - load sandboxed Lua and start it immediately unless
  `start:false`. Anything without a dedicated tool can usually be done
  here. `name`/`seed`/`debug` tag the run, fix `math.random()`, and
  turn on a trace log (see script_log). Rejected while a script is
  already running; rate-limited to one accepted load per 2 seconds
  (after a compile error the next try is accepted after 100 ms).
  `{"script": "dosbox.type('hello')"}`
- **script_start** - start a script loaded with `start:false`, or run
  a finished one again (fresh Lua state, no reload needed). `{}`
- **script_status** (read-only) - script state, its output table, and
  `log_path` if a debug log is active. `{}`
- **script_log** (read-only) - tail (last 64 KB) of the current debug
  log; refused unless the loaded script was loaded with `debug:true`.
  A reload that fails to compile leaves the previous script and its
  log in place. `{}`
- **script_stop** - stop the running script. `{}`

For watching a memory address frame-by-frame and logging every change
via `dosbox.mem_read_byte`/`dosbox.wait_frames`/`dosbox.output`, see
"Logging a memory-triggered event, with a screenshot" in MANUAL.md.

## Media and drives

- **video_capture_start** - start recording. `{mode?: raw|rendered,
  compression?: 0-9}` - both optional; compression is set for `mode`
  and recording started atomically, refused with 409 if a capture is
  already running.
- **video_capture_stop** - stop recording; status `stopped`, or
  `not_capturing` when nothing was running. `{}`
- **video_capture_status** (read-only) - capturing, mode, path, frames,
  elapsed_ms, bytes_written, compression_level, last_stop_reason
  (`none`, `clean`, `write_error`, `disk_space_low`, or `size_limit`
  when the file reached the 4 GB limit of AVI and was closed cleanly).
  `{}`
- **drive_list** (read-only) - every drive letter A-Z and what's
  mounted on each. `{}`
- **mount_status** (read-only) - whether mounting is locked, and the
  configured directory/image roots. `{}`
- **mount_images** (read-only) - image files under the configured
  image roots, grouped by root. `{}`
- **drive_swap** - mount or swap a floppy or hard disk image onto a
  drive letter, for multi-disk installs. A drive already on the letter
  is unmounted first; Z: cannot be replaced. `drive` is one letter,
  optionally with a colon. A path outside the image roots always gets
  `outside_whitelist`, whether the file exists or not.
  `{"drive": "A", "image": "/path/to/disk2.img"}`
- **drive_mount** - mount a host directory as a drive letter (the
  directory-mount form of guest `MOUNT`). The path must resolve under
  a base directory the operator whitelisted (`mount_allowed_bases` in
  the bridge config) and be free of symlink components. A path
  outside the bases always gets `outside_whitelist`, also when it
  reaches a base through a symlinked alias; a resolved path over 431
  bytes gets `path_too_long`.
  `{"drive": "D", "path": "/home/user/dosgames/doom", "readonly": false}`
- **mount_lock** - freeze the mount configuration; one-way for the
  life of the process. `{}`

## Batch and wait (cross-cutting)

- **batch_execute** - apply 1-64 memory/register/port/freeze operations
  atomically in one emulation-thread pass (no interleaving with other
  requests). Ops: `mem_read`, `mem_write`, `mem_cas`, `cpu_read`,
  `cpu_write`, `port_read`, `port_write`, `freeze_set`, `freeze_clear`.
  Not transactional - there's no rollback; `on_error` (`abort` or
  `continue`) controls whether a failing op stops the rest. A
  `cpu_write` of a segment register that protected mode refuses ends
  in status `register_rejected`.
  `{"ops": [{"op": "mem_read", "offset": 4660, "len": 2}, {"op": "cpu_read"}]}`
- **wait_for** (read-only) - block until a condition is true or
  timeout_ms elapses - one call instead of a poll loop. Conditions:
  `text` (screen substring match), `screen_change` (hash differs from
  a prior screen_text or screen_info hash, 16 hex digits with or
  without screen_text's `0x`; an HTTP ETag is not one), `frames`
  (count from now, 1-100000), `replay_done`, `memory`
  (addr/width/value/op),
  `stopped` (debugger builds only), `script_done`, `program` (name
  match, or waits for it to change if pattern is omitted). With a
  scoped engine token a wait also needs the scope of what it watches
  (media for text/screen_change, input for replay_done, debug for
  stopped, script for script_done), else 403 `insufficient_scope`.
  `{"for": "text", "pattern": "Installation complete", "timeout_ms": 10000}`
