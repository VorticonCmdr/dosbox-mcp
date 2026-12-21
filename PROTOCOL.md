# The dosbox-mcp Protocol

Version 1.0.0 (2026-07-17)

This document specifies the contract between an MCP bridge and a
DOSBox-family emulator that exposes the automation REST API. The bridge
declares what the protocol can do; the engine delivers it. Everything
through version 1.0.0 traces back to upstream dosbox-automation
(https://dosbox-automation.org); every version past that was added for
this bridge (VorticonCmdr's fork of dosbox-mcp), and its reference
engine is [VorticonCmdr's dosbox-automation
fork](https://github.com/VorticonCmdr/dosbox-automation) - upstream
dosbox-automation does not implement the debugger, batch, wait, or
scoping additions described below. Any DOSBox variant that implements
a given protocol version is a valid peer at that version.

License: this specification is licensed under Creative Commons
Attribution-ShareAlike 4.0 International (CC-BY-SA-4.0). You may
implement it under any license you like - the license covers this
document, not your code. If you publish a modified version of the
specification itself, the modification must carry the same license and
credit the dosbox-mcp project. Full text: licenses/CC-BY-SA-4.0.txt in
this repository, or https://creativecommons.org/licenses/by-sa/4.0/


## Versioning

The specification is versioned MAJOR.MINOR.PATCH:

- MAJOR changes break existing shapes. Peers with different majors are
  incompatible.
- MINOR changes are additive: a new route group, route, or field.
  Nothing existing changes meaning.
- PATCH changes fix or clarify the text without changing behavior.
  They never appear on the wire.

On the wire, only "major.minor" travels. An engine advertises its
version in the info payload (below) as the string field `mcp_protocol`,
for example `"1.0"`. Two peers are compatible when their majors match;
the effective contract between them is the smaller of the two minors.

Backward compatibility rule: an engine whose info payload has no
`mcp_protocol` field but does have a `features` object is treated as
implicit version 1.0, because 1.0 is defined as exactly the surface
those engines ship. An info payload with neither field is not a
protocol peer.


## Transport and security

- HTTP (optionally HTTPS) on a loopback address only. Engines must bind
  to 127.0.0.1 (or ::1); bridges must refuse any non-loopback URL.
  Operation across a network is out of scope for protocol 1.x.
- Every request except the hello route (below) carries a bearer token:
  `Authorization: Bearer <token>`. The engine generates the token at
  startup; with the engine setting `webserver_token_file = true` it is
  written to a token file that local clients read. The token must never
  be passed on a command line or echoed in error responses.
- Clients should identify themselves with an `X-Client` header (the
  bridge sends `X-Client: mcp`). Engines may use it to drive on-screen
  activity indicators; they must not grant anything based on it.

### Host and origin checks (since 1.16.0)

Independent of the token, and also with the token check switched off,
an engine refuses a request before routing when its headers say it
did not come from a local client:

- `Host` must be present exactly once, be a plain `host[:port]`, and
  name the bind address or, on a loopback bind, `localhost` (a
  `localhost` bind also takes `127.0.0.1` and `[::1]`). Case and port
  are not compared. Anything else is 403 `forbidden_host`.
- `Origin`, when present, must be exactly `http://` plus the `Host`
  the same request was accepted with (a `Host` without a port matches
  the listening port or no port). Anything else, `null` included, is
  403 `forbidden_origin`.
- `Sec-Fetch-Site`, when present on an API route, must be
  `same-origin` or `none`; otherwise 403 `forbidden_fetch_site`.

A client that sends neither `Origin` nor `Sec-Fetch-Site` and a `Host`
taken from its loopback target URL is unaffected - that is every
non-browser client, the bridge included. A client must not add an
`Origin` header of its own.

Once shutdown has begun, any route can answer 503 with `error_code`
`shutting_down`, ahead of the Host, origin and token checks. It is not
retryable against the same process: the instance is going away.

An engine may bound how long one connection can keep a request or a
response going (dosbox-automation, since 1.16.0: 30 seconds of socket
wait in total to deliver one request and 60 seconds to take one
response, on top of the timeout on each single read and write; the
connection is closed when the budget is used up). At shutdown it
reads no further request, lets responses already on their way out
finish for 500 ms, and cuts whatever is still connected after that.
A client that sends its request whole and reads the answer promptly
never meets either limit.

### Instance identity (since 1.13.0)

A 401 mid-session is ambiguous: it could be a stale token on the
process the client already attached to (safe to reattach and replay
the request), or it could mean a different process is now answering at
the same URL - a restart. Replaying a mutating request (an input
sequence, a memory write) into a fresh guest session is worse than
surfacing an error, since every piece of session state the old process
held (breakpoints, freezes, loaded script, recording) is gone.

Clients should store `dosbox/info`'s `instance_id` at attach and
compare it after reattaching on a 401. Only "identical on both sides"
counts as safe to replay - that covers both "unchanged" and "neither
side ever sent instance_id" (an engine older than 1.13.0, where the
field is genuinely unavailable and the client cannot tell). Any other
outcome is a restart: a changed value, or one side having the field
and the other not - the latter can only happen if the responding
binary itself changed (a build that gained or lost 1.13.0 support
across the restart), so its absence-to-presence transition is still
proof, not an unknown. On a restart, do not replay the failed request;
treat all previously-known session state as invalid.


### Token scopes (optional, engine-side configuration)

A conforming engine issues one bearer token per instance with no
scoping by default - that token can do everything the API surface
allows. An engine may additionally support restricting what that token
can do via engine-local configuration (dosbox-automation:
`webserver_token_scopes`, unset by default): read, write, input,
script, media, debug, control. This is not a wire negotiation - a
client cannot ask for a scope and does not need to know the vocabulary
to interoperate. It only needs to handle one addition to the existing
error shape: a request the token is not scoped for gets HTTP 403 with
`error_code: "insufficient_scope"`, the same shape every other error
already uses. A client that already treats `error_code` as an opaque
string (the general recommendation throughout this document) handles
this correctly with no changes. Not assigned its own protocol minor:
it adds no route, no field to any success response, and no negotiable
behavior - a client that has never heard of scopes still gets a
well-formed, already-documented error shape on the rare request that
hits one.

Three routes need a second scope that depends on the request, and
answer the same 403 `insufficient_scope` from the handler once the
request has parsed (dosbox-automation, since 1.16.0). `POST /wait` (read)
also needs the scope of what it waits on, since the answer tells as
much as reading that thing would: media for `text` and
`screen_change`, input for `replay_done`, debug for `stopped`, script
for `script_done`; `frames`, `memory` and `program` need read alone.
`POST /batch` (write) also needs read when it contains an op that
hands data back: `mem_read`, `cpu_read`, `port_read`, `mem_cas`,
whose conflict answer carries the bytes found, and a `mem_write`
whose `segment` is a register name, whose result carries the resolved
address and with it the register's base. `PUT /memory/{...}` (write)
also needs read in two cases: with an `If-Match` header, since hit or
miss tells what is in memory and the 412 answer carries the bytes
found, and when `{segment}` is a register name, since the address
echoed back and the range errors follow from the register's value. A
write to a plain offset or a numeric segment without `If-Match` needs
write alone. An engine that does not make these checks yet lets such
a write through on write alone; a client should not count on either.

The scope check runs after the token check: a request with a bad
token is always 401, and 403 `insufficient_scope` is only ever sent
to a valid token. A client whose token lacks read can therefore still
attach: `dosbox/info` answering 403 `insufficient_scope` proves the
token is good, and the protocol version is on the unauthenticated
`hello` route. Such a client knows neither `features` nor
`instance_id`; it should send its requests and let the engine's 403,
501 or success answer speak, rather than refuse them on an empty
feature set. The bridge needs these scopes: none to attach; read for
status, memory reads, searches, snapshots and diffs, allocation and
DOS memory listings, the freeze list, register and port reads, drive
and mount listings, and `wait`; write for memory writes, allocation,
freezes, register and port writes, and `batch`; input, media, debug,
script and control for the route groups of the same purpose
(`drive/swap`, `drive/mount`, `mount/lock` and shutdown are control).

A script running under `script/load`/`script/start` executes on the
engine's own emulation thread and reaches memory, input, and capture
directly, never through an HTTP request - so a conforming engine holds
a running script to the same grant its guest-reaching functions'
REST equivalents would require (dosbox-automation: each `dosbox.*`
call that touches memory, input, screen/capture, or drive locking
checks the scope its matching route would, before doing anything).
`script` alone only permits loading and starting a script, not what it
does once running; a client presenting a scope list to an operator
should not imply otherwise. Host-only script functions with no guest
effect (dosbox-automation: `osd`, `log`, `debugmsg`, `abort`) are never
gated by any scope.

## Discovery

### GET /api/v1/hello (unauthenticated)

Added in 1.0 as an optional route; engines that predate it simply
answer 404 and are treated as implicit 1.0. When implemented, it
returns exactly three fields and nothing else:

```json
{"name": "dosbox-automation", "version": "0.84-vc1 (abc12)", "mcp_protocol": "1.16"}
```

Its purpose is diagnostics before authentication: a client can
distinguish "no instance on this port" from "instance present, token
missing" and report precisely. Because it is unauthenticated, it must
never expose configuration, state, or anything beyond these three
fields. It is also where a client whose token may not read
`dosbox/info` gets the protocol version (see "Token scopes"); it
proves nothing about the token, which only an authenticated route
can.

### GET /api/v1/dosbox/info (authenticated)

The identification payload. Required fields for a protocol peer:

- `version` (string): the engine's own version.
- `features` (object): capability flags, see below.
- `mcp_protocol` (string, "major.minor"): the protocol version.
  Absent on pre-1.0-advertisement engines (implicit 1.0 rule).

Optional, since 1.13.0:

- `instance_id` (string, 32 hex chars): identifies the engine process,
  fresh on every start. A client that stores it at attach and finds a
  different value after reconnecting knows it is talking to a
  different process, not a token refresh on the same one - see
  "Instance identity" below.
- `pid` (integer), `started_at_unix` (integer, Unix seconds),
  `uptime_ms` (integer): diagnostics for the same purpose. Absent
  against an engine older than 1.13.0.

### Feature flags

`features` reports which optional capability groups the running build
supports. Version 1.0 defines these flags, all boolean:

| Flag | Grants |
|---|---|
| memory | memory read/write/search, freeze, DOS memory map |
| input | keyboard and input injection |
| cpu_registers | CPU register reads |
| cpu_control | CPU register writes |
| port_io | x86 I/O port read/write |
| freeze | per-frame value locks |
| debugger | execution control: pause/continue/step and breakpoints (1.1) |
| debug_call | `debug/call`: run a guest routine from the paused state and restore the machine (1.15) |
| dos_io_trace | `dos/io_trace`: journal of INT 21h file reads and seeks with the CPU cycle budget around each call (1.16) |

A flag that is absent counts as false. Flags gate at call time: a
client may know a route exists in the contract while the running build
has it disabled.


## The 1.0 contract surface

The route groups below, under the `/api/v1/` prefix, are the 1.0
contract. The machine-readable OpenAPI document served at
`/openapi.json` is part of the contract surface: it is normative for
the exact request and response schemas of these routes, and clients
verify the advertised contract against it.

| Group | Routes | Notes |
|---|---|---|
| session | `status`, `program/state`, `dosbox/info`, `dosbox/shutdown` | machine and program state; shutdown is irreversible |
| screen | `video/frame`, `video/frame/info`, `video/text` | frame capture (clean emulator output) and text-mode screen reading |
| capture | `capture/video/start`, `capture/video/stop`, `capture/video/status` | video recording control; status reports path, frames, elapsed time and bytes written |
| input | `input/sequence`, `input/type`, `input/replay/status` GET, `input/replay` DELETE, `input/record/start` POST, `input/record/pause` POST, `input/record/stop` POST, `input/record/status` GET, `input/recordings` GET, `input/recordings/{name}` DELETE, `input/mouse` GET/POST | named-key sequences; paced string typing; replay progress and cancellation; recording and a named recording store; DOS mouse driver cursor read/warp (feature: input) |
| memory | `memory/{offset}/{length}` GET, `memory/{segment}/{offset}/{length}` GET, `memory/{offset}` PUT, `memory/{segment}/{offset}` PUT, `memory/search`, `memory/scan`, `memory/snapshot`, `memory/diff`, `memory/allocate` POST, `memory/free` POST, `memory/allocations` GET | guest physical memory (feature: memory) |
| freeze | `memory/freeze` POST/GET/DELETE | per-frame value locks (feature: freeze) |
| dos | `dos/internals` | DOS internals incl. the MCB memory map (feature: memory) |
| dos | `dos/io_trace` POST/GET/DELETE | journal of file reads and seeks with the CPU cycle budget around each call (feature: dos_io_trace; since 1.16.0) |
| cpu | `cpu/register` PUT, `cpu/state` GET | writes (feature: cpu_control), reads (feature: cpu_registers) |
| io | `io/port` GET/PUT | port I/O (feature: port_io) |
| script | `script/load`, `script/start`, `script/status`, `script/stop`, `script/log` GET | sandboxed Lua; `script/load` takes the raw source as a text/plain body; `script/log` tails the debug log from a `debug:true` load |
| media | `drive` GET, `drive/swap` POST, `drive/mount` POST, `mount/lock` GET/POST, `mount/policy` GET, `mount/images` GET, `mount/directories` GET | disk drive listing, image swapping and host directory mounts; mount policy applies underneath (feature: drive) |
| batch | `batch` POST | apply up to 64 memory/CPU/port/freeze operations as one uninterleaved pass (feature: batch) |

Semantics that are part of the contract, not just the schemas:

- Memory routes address guest physical memory with plain integer
  offsets; JSON output (base64 payload) is selected with an
  `Accept: application/json` header, binary is the default.
- The memory, freeze, port, CPU register, batch, wait and debugger
  routes take the numbers in a JSON request body as JSON integers, in
  range for their field (since 1.16.0). A float (`2.0` and `1e3`
  included), a boolean, a numeric string, a negative number where the
  field is unsigned, or a value past the field's range is a 400 naming the
  field; nothing is cast, wrapped or cut down. An integer of 2^63 or
  more is out of range for every field and is a 400 too, on the
  debugger routes included; it never wraps. A `value` that travels
  with a `width` (`memory/search`, `memory/freeze`, `io/port`, the
  `port_write` and `freeze_set` batch ops, a `memory` wait) must fit
  that width: 0..255, 0..65535 or 0..4294967295. For `POST /wait` the
  rule covers `timeout_ms`, `count`, `addr`, `width` and `value`. A
  client should send integers everywhere an integer is meant; the
  mouse deltas and event times (`t`, `delay_ms`) of `input/sequence`
  and `cps` of `input/type` are the fields that take a fractional
  number, and they must still be JSON numbers. `frame` on an input
  event is an integer under this rule, 0..1000000000.
- A memory route whose address range touches a page the guest's own
  page tables do not map (paging on, page not present) answers 409
  with `error_code` `page_not_present` (since 1.16.0). Nothing was
  read or written and the guest took no page fault. This goes for
  `memory/{...}` GET and PUT, `memory/search`, `memory/scan`,
  `memory/snapshot`, `memory/diff` and `debug/disassemble`; a
  `mem_read`, `mem_write` or `mem_cas` batch op reports it as its own
  `status` `page_not_present` and counts as a failed op for
  `on_error`. A freeze on such a page is skipped for that frame and
  stays registered. With paging off the code never occurs.
  The routes that work on DOS structures in the guest's first megabyte
  answer the same 409 `page_not_present` while paging is on and any
  part of that megabyte is not mapped (since 1.16.0): `dos/internals`,
  `memory/allocations`, `memory/allocate` for area CONV or UMA,
  `memory/free` for a CONV or UMA block (which stays allocated and
  registered, so the same call works later), `drive/mount` and
  `drive/swap`. Nothing is read or changed.
- Reads of guest memory return the program's own bytes (since 1.16.0).
  On an engine that implements execute breakpoints by patching a trap
  byte into guest memory (dosbox-automation: 0xCC, on debugger builds
  without the heavy debugger), every route that reads memory returns
  the byte the breakpoint replaced: `memory/{...}` GET, `memory/search`,
  `memory/scan`, `memory/snapshot`, `memory/diff`, the `mem_read` and
  `mem_cas` batch ops, a `memory` wait and `debug/disassemble`. This
  also holds for a patch the engine has not been able to put back yet
  because its page was unmapped when the breakpoint was disarmed.
  Before 1.16.0 the plain memory read, `memory/search` and the batch
  ops returned the trap byte.
  A write through the API over an armed breakpoint's trap byte
  (`memory/{...}` PUT, a batch write, a freeze, a script) leaves the
  breakpoint armed: the written byte is what reads return from then
  on and what is in memory once the breakpoint is disarmed.
- `PUT /cpu/register {register, value}`: in real and virtual 8086 mode
  a segment register takes any 16-bit value, CS included. In protected
  mode (since 1.16.0) a segment register is loaded the way a guest MOV
  to it would be, with the same selector checks, and CS is not
  writable at all, since loading it takes a far transfer. A refused
  write is a 409 that leaves the register unchanged and raises nothing
  in the guest: `error_code` `selector_rejected` (the selector is
  outside its descriptor table, has the wrong type or privilege, or
  its segment is not present), `cs_write_unsupported` (any write to
  CS), or `page_not_present` (the selector's descriptor is on an
  unmapped page). All three are `retryable: false`. A `cpu_write`
  batch op reports the first two as its own `status`
  `register_rejected` and the third as `page_not_present`, each with a
  `message`, and counts as a failed op for `on_error`.
  The route writes `eax`, `ebx`, `ecx`, `edx`, `esi`, `edi`, `esp`,
  `ebp` and the six segment registers. Any other name, `eip` and
  `flags` included, is a 400 with `error_code` `unknown_register`.
- `{segment}` in the memory routes is either a register name
  (`cs`/`ds`/`es`/`fs`/`gs`/`ss`, case-insensitive) or a numeric
  paragraph value 0x0000-0xFFFF; `{offset}` is then relative to it. The
  two resolve at different times: a register name is read live when the
  request executes, a numeric value is fixed the moment the request is
  built. `GET /memory/cs/0/16` and `GET /memory/0x1234/0/16` behave
  differently in exactly that respect even when CS happens to equal
  0x1234 at request time.
- `PUT /memory/{...}` accepts an `If-Match` header (base64, unquoted or
  quoted) as a compare-and-swap precondition: the write only happens if
  the bytes currently at the address exactly equal it. A match writes
  and returns 200 as normal; a mismatch returns 412 with
  `{"memory": {"addr", "data"}}` - `data` is the real current bytes,
  not an error body, so a client can re-read and retry instead of
  guessing. Omitting `If-Match` writes unconditionally, as before.
  Base64 that does not decode, in `data` or in `If-Match`, is a 400.
  The 200 answer is `{"memory": {"addr"}}`, the address written.
  With token scopes configured, the `If-Match` form and a write
  through a segment register name need read on top of write (403
  `insufficient_scope` otherwise), since the answer discloses guest
  state.
- `POST /memory/search` caps how many matches it returns: `matches` has
  at most `limit` entries (request field, default 256, max 4096, not
  the scan span - the span cap is separately 16 MB). `total` reports
  the real match count even when it exceeds `limit`, and `truncated` is
  `total > matches.length`. A caller that only reads `matches` still
  gets a valid, if possibly incomplete, result - check `truncated`
  rather than assume completeness.
- `POST /memory/scan` finds a masked byte signature (e.g. Ghidra's
  copyable byte string `8B 46 ?? 50 E8`): space-separated hex-pair
  bytes and `??` wildcards in the `pattern` field, 1-256 tokens, at
  least one fixed byte. Same span cap (16 MB) and `matches`/`total`/
  `truncated`/`limit` contract as `memory/search`. The engine rejects
  (400) a pattern that isn't selective enough for the requested span -
  too many wildcards relative to the span would make it match almost
  everywhere - and separately rejects one whose fixed-byte count is too
  high for the span, since verifying that many candidate matches could
  risk the request's time budget. If an execute breakpoint is armed
  inside the scanned range, the scan reads through its patched trap
  byte to the real instruction underneath, like every other read
  (before 1.16.0 a plain memory read over the same address saw the
  trap). Breakpoints are only armed while the guest runs (see the
  debugger group): while the debugger is paused guest memory holds no
  trap bytes at all.
- `POST /memory/snapshot {start, end}` captures a range (max 16 MB) and
  returns a `handle`. `POST /memory/diff {handle, op}` compares current
  memory against it: `op` is `changed`, `unchanged` (or its synonym
  `equals`), `increased`, or `decreased`. The first diff call on a
  handle compares the whole captured range; every call after that
  re-checks only the addresses that survived the previous call and
  *re-baselines* - `increased` means increased since the previous diff
  call on that handle, not since the original snapshot. This is what
  makes repeated diff calls on the same handle a refine loop, not a
  fixed comparison against one fixed baseline. `width` (1, 2, or 4
  bytes, default 1) is settable only on a handle's first diff call and
  locked in from then on; a later call naming a different width is
  rejected. The response is `{matches, total, truncated, candidates}`:
  `matches`/`total`/`truncated` follow the same contract as
  `memory/search`'s, and `candidates` is how many addresses are being
  tracked for the *next* diff call - it can be less than `total` if
  more than 65536 addresses genuinely survived this round, since only
  that many are kept as trackable candidates (an arbitrary subset with
  no relation to which address a caller is actually looking for - a
  round this unselective should prompt a narrower op/range and a fresh
  snapshot, not further refinement of what was kept). A handle that
  narrows to zero candidates is removed; a diff on a handle that
  doesn't currently exist (never created, evicted, or removed this way)
  returns 404, not 400 - the one memory route that does, matching how
  this codebase treats other client-supplied ids/handles that no longer
  reference a live resource.
  Snapshots are capped by total bytes across every live snapshot (32
  MB, LRU-evicted, not capped by count) plus a backstop cap on the
  number of live snapshots - a client should not assume a snapshot
  survives indefinitely if it stops calling diff on it.
- The frame returned by `video/frame` is the clean emulator output:
  on-screen overlays the engine draws for the human watching are never
  in it. `format` is `jpeg`, `png` or `raw` and nothing else: any other
  value, `jpg` included, is a 400 (since 1.16.0; it used to fall back
  to jpeg). Without `format` the `Accept` header picks png or raw and
  everything else gets jpeg. `scale` (1, 2, 4 or 8; jpeg and png only)
  is a divisor: the image is shrunk to 1/scale of its width and height
  with a box filter. It never enlarges.
- `video/frame`, `video/frame/info` and `video/text` each send an
  `ETag` with a 200 or 304 and honor `If-None-Match` with a 304. An
  error response carries no `ETag`. Since 1.16.0 an ETag
  stands for the exact response it came with - for `video/frame` the
  frame together with format, quality or png_level, scale and crop;
  for `video/text` every field of the body, so a cursor move alone
  changes it. It is an opaque validator for that one route and
  representation. It is not `frame_hash` or `text_hash`, and a client
  must not compare one with the other or pass an ETag where a hash is
  expected (the `baseline_hash` of a `screen_change` wait takes
  `text_hash` or `frame_hash` only).
- `frame_hash` (`video/frame/info`) covers pixels, palette, dimensions
  and pixel format, so a palette fade over unchanged pixel bytes
  changes it. `text_hash` (`video/text`) covers the screen text alone.
  `video/text` reports the live row and column count, so 43- and
  50-line screens come back as 43 and 50 rows.
- `POST /capture/video/start` folds `mode` and `compression` into one
  call: the level is set for `mode` and the recording started
  atomically, so a client never races a separate PUT against this POST.
  Refused with 409 whenever a capture is already running, whatever the
  body says (since 1.16.0; before that only when `compression` was
  given) - neither a new mode nor a new zlib level would apply to the
  running recording. Stop it first.
  `POST /capture/video/stop` always answers 200 and is safe to repeat;
  its `status` is `stopped` when it ended a running capture and
  `not_capturing` when there was none.
- `GET /capture/video/status`'s `path`/`frames`/`elapsed_ms`/
  `bytes_written` describe the current (or, after a stop, the most
  recently finished) recording, and keep reporting its final values
  after it stops - checking status right after stopping is the normal
  sequence. `capture/video/start` resets them, and `last_stop_reason`
  with them: from the start call until the new recording writes its
  first frame the status shows no path and zero counters, not the
  recording before. All are absent/zero if no video capture has run
  yet this session. `elapsed_ms` is measured from when the file was
  actually created, not from the `start` call (the state is `Pending`
  and no file exists until the first frame arrives), and is frozen at the
  recording's real duration once it stops rather than climbing with
  wall-clock time. `frames` staying at 0 while `capturing` is `true` is
  the clearest sign a capture never actually wrote anything - e.g. the
  emulator sat paused or minimized the whole time. `bytes_written`
  is a 64-bit count and passes 2^31 on long recordings.
  `last_stop_reason` says why the most recent capture ended: `none`
  (none has ended yet, one is pending or running, or the last one was
  stopped before its first frame and left no file), `clean`,
  `write_error`, `disk_space_low`, or
  since 1.16.0 `size_limit`: the file reached the 4 GB limit of the
  AVI 1.0 format and the engine stopped the recording cleanly. The
  file is finished and playable; only the frame that did not fit is
  missing. A client that wants to keep recording starts a new capture.
- `POST /memory/allocate {size, area, strategy}` allocates through the
  DOS/XMS allocator and returns `{addr}`. `size` is 1-65535 bytes;
  `area` is `CONV` (conventional, default), `UMA` (upper memory), or
  `XMS` (page allocator, `strategy` must be `BEST_FIT`); `strategy` is
  `BEST_FIT` (default), `FIRST_FIT`, or `LAST_FIT`. A CONV or UMA
  block comes from the DOS allocator and is then handed to the system
  (MCB owner 0x0008), so DOS does not take it back when the program
  running at the time exits (since 1.16.0; before that the block
  belonged to that program's PSP and went with it). A block lives
  until `POST /memory/free {addr}` releases it or the guest frees it
  itself; nothing reclaims it automatically, so every address this
  route returns should be freed through `memory/free`. Failure to
  allocate is a 503 with `error_code` `registry_full` (the engine's
  own allocation-tracking registry is already at its cap - free
  something first) or `insufficient_memory` (no block large enough),
  or a 409 with `mcb_chain_corrupt` (the guest's MCB chain is not well
  formed, so the DOS allocator was not run at all) or
  `umb_unavailable` (`area` UMA on a machine without upper memory
  blocks) - not the client's request being malformed, so distinct
  from 400.
  `POST /memory/free {addr}` answers `{"status": "ok", "addr"}` (a
  JSON body since 1.16.0; older engines send an empty 200). It is a
  400 with `error_code` `not_allocated` for an address this route
  never returned or one already freed, or `owner_changed` for a
  CONV/UMA address whose MCB no longer shows what the engine recorded
  (in-use type byte, the recorded size, owner 0x0008): the guest has
  freed, resized or overwritten the block, and freeing it now could
  release memory a running program holds. The entry is dropped from
  the registry, not freed. All six `error_code` values are
  `retryable: false` - none of these clear on their own, the caller
  has to act (free something, pick another area, or accept the block
  is gone) before a retry can succeed.
- `GET /memory/allocations` lists every block `memory/allocate` has
  handed out that is still live (`{addr, size, area}`, `size` being the
  actually-reserved paragraph/page-rounded byte count, not necessarily
  the exact size requested) - not freed through `memory/free` and, for
  CONV and UMA, not freed or changed by the guest: an entry that fails
  the MCB check `memory/free` makes is dropped from the list instead
  of being reported (since 1.16.0) - plus free-memory totals:
  `conventionalFreeBytes`, `conventionalLargestBlockBytes` (the figure
  that actually bounds the next allocation - a request can fail even
  when `conventionalFreeBytes` looks big enough, if free space is
  fragmented across several smaller blocks), `umbFreeBytes`, and
  `xmsFreeBytes`. `conventionalTruncated`/`umbTruncated` are true if the
  underlying MCB chain walk was cut short (a corrupt chain, or a
  1000-block hard cap) - the free-byte totals may then be an undercount,
  not the true picture. Not part of `dos/internals`, which exists only
  to hand out pointers.
- `dos/internals`' `memoryMap` walks the same MCB chain and is subject
  to the identical truncation risk, surfaced as `memoryMapTruncated`
  (added alongside the allocation routes above, since both read the
  same underlying chain-walk primitive). Each entry's `type` is the
  MCB signature as a one-letter string, `"M"` or `"Z"` for the last
  block of a chain (since 1.16.0). Earlier engines sent the byte as
  an integer (77, 90); a client should take both.
- `GET/POST/DELETE /memory/freeze`: `address`, `value` and `width` of
  the POST are integers under the rule above. `DELETE` clears every
  freeze only for an empty body or `{}` and removes one for
  `{"address": n}` (404 if there is none). Anything else is a 400
  (since 1.16.0): a body that is not a JSON object, a key other than
  `address`, an `address` that is not an integer 0..4294967295. A
  misspelt key therefore never clears everything.
- `POST/GET/DELETE /dos/io_trace` (since 1.16.0, feature
  `dos_io_trace`, scope read for all three): a journal of the INT 21h
  file reads (AH=3Fh) and seeks (AH=42h) the guest makes. Recording
  does not change the guest. `POST` starts one; its optional body is
  `{"limit": n}` with n an integer 1..4096 (default 4096), any other
  key is a 400. It answers the status below plus `status: "ok"`, or
  409 with `error_code` `io_trace_active` while a recording runs and
  `guest_os_booted` once the guest has booted its own operating
  system. `GET` answers `active`, `limit`, `saved`, `dropped`,
  `session_id`, `since`, `next_since` and `records`, at most 256
  records a call: `since` (0..4096, default 0) is the first sequence
  number wanted, `count` (1..256) the page size, and a client follows
  `next_since` until it equals `saved`. The journal keeps the first
  `limit` calls and counts every later one in `dropped`. `session_id`
  goes up by one with every start and is 0 before the first.
  `DELETE` ends the recording and discards the journal; it answers
  `was_active` and `discarded` and is safe to repeat. A record has
  `sequence` (from 0, no gaps), `kind` (`read` or `seek`),
  `seek_origin` (AL of a seek, else null), `caller` (`{cs, ip}`, the
  return address of the INT 21h, or null when it could not be read
  without touching guest state), `handle`, `raw_request` (CX of a
  read, CX:DX of a seek), `request` (the amount the handler worked
  with), `success`, `result` (bytes read or the new position, null
  on failure), `dos_error` (null on success), `drive`, `disk_type`
  (`floppy`, `hard_disk`, `cdrom`) and `disk_speed`, all three null
  for a device or a handle that is not open, the cycle counters
  `cycles_before_io`, `cycles_before_modify`, `cycles_after` and
  `cycle_left`, and the emulated times `pic_before_ms` and
  `pic_after_ms`. Only calls made through INT 21h are recorded. The
  journal does not outlive the engine process, and a guest that
  boots its own operating system ends the recording while leaving
  its records readable.
- `GET /status` answers without crossing to the emulation thread, so
  it still responds when emulation is stalled. Besides the program
  state it reports `emulation` (`running`, `paused`, `stalled`),
  `last_tick_ms_ago`, `frame`, and since 1.16.0 `busy`: true while the
  emulation thread is inside one API command (`debug/call`, a large
  memory search). Such a command stops request servicing as well, so
  `emulation` can read `stalled` for its duration; `busy` tells that
  apart from a hang.
- `is_shell` in `GET /status` and `GET /program/state` is true only
  while a DOS shell waits at its prompt for a command (since 1.16.0).
  It is false during startup, while AUTOEXEC.BAT or another batch file
  runs, and while a program or command started from the prompt is
  running. Before 1.16.0 it was true whenever the shell was the
  current program, busy or not. A client can therefore use it as
  "ready for typed input".
- `POST /drive/swap` and `POST /drive/mount` replace whatever is on
  the letter: the drive there is unmounted first, and nothing is
  changed when the call is refused. Since 1.16.0 both answer 409 with
  `error_code` `virtual_drive` for the internal Z: drive, which cannot
  be replaced, or `unmount_refused` when the drive on the letter would
  not unmount. `drive/swap` additionally answers 400
  `unsupported_image_type` for a CD-ROM image (ISO, CUE and the like
  pass mount policy but cannot be swapped in) and 400
  `unknown_geometry` for a hard disk image (anything over 2880 KB)
  whose CHS geometry cannot be detected.
  `drive` in both bodies is one letter A-Z in either case, optionally
  followed by a colon (since 1.16.0); anything else is a 400
  `invalid_drive_letter`. Before that only the first character was
  looked at, so "CDROM" was taken for C. The response gives the letter
  back in upper case without the colon.
  A path outside the allowed roots (`mount_allowed_bases` for
  `drive/mount`; `mount_allowed_image_roots` and the directory of the
  engine's -conf file for `drive/swap`) always gets 400
  `outside_whitelist`, decided before anything else about the path
  (since 1.16.0): the answer is the same whether the path exists or
  not and whether it is a file or a directory. The other policy codes
  (`does_not_resolve`, `not_a_directory`, `not_regular_file`,
  `symlink_component`, `system_path`, `not_a_disk_image`) are only
  given for paths inside the roots. A path is inside only if it is
  under a root as written (made absolute, `.` and `..` folded) and
  again once its symlinks are resolved, so a path that reaches a root
  through a symlinked alias of it is outside. Clients should pass the
  canonical paths `mount/policy`, `mount/images` and
  `mount/directories` return.
  `drive/mount` answers 400 `path_too_long` when the resolved
  directory, with its trailing separator, is longer than 431 bytes
  (since 1.16.0; such a path used to be cut off and some other
  directory mounted). The limit leaves room for a full DOS path of 80
  bytes below the directory. Both routes answer 409
  `page_not_present` under the first-megabyte rule above.
  A directory mounted through `drive/mount` reports the same disk to
  the guest as a bare `MOUNT` of it: about 500 MB with 250 MB free,
  and the floppy media byte on A: and B: (since 1.16.0; it used to
  report a disk with no room on it). Replacing a directory mount does
  not look at open files: a file the guest still has open on the old
  drive keeps working on its host file.
- `GET /mount/directories` lists the configured mount bases when
  called without `path`, and the immediate subdirectories of `path`
  otherwise. Only a missing parameter lists the bases: `path=` with
  an empty value is a path outside them and gets the 403 (since
  1.16.0). A `parent` of `""` in a listing means the level above is
  the bases view, which a client asks for by leaving `path` out. It
  applies the same rule in the same order (since
  1.16.0): 403 `outside_whitelist` comes first and covers everything
  outside the bases, nonexistent paths, files and symlinked aliases
  included; only for a path inside the bases does it answer 400
  `does_not_resolve` or `not_a_directory`.
- `GET /drive` always returns exactly 26 entries (A through Z, in
  order); an unmounted letter is just `{letter, mounted:false}`, the
  type/info/read_only/removable fields exist only when mounted.
  `info` on a local/FAT/ISO/CD-ROM drive is the mounted host
  filesystem path - a deliberate disclosure (this whole API sits
  behind the bearer token on loopback), not an oversight.
- `GET /mount/policy`'s `allowed_bases`/`allowed_image_roots` are
  already-canonicalized host paths, read once at engine startup from
  the primary config's `[webserver]` section and never mutated after
  - a client does not need to poll this for changes mid-session. An
  empty `allowed_image_roots` means every API-origin `drive/swap`
  fails by policy regardless of path; this is the out-of-the-box
  state until an operator configures `mount_allowed_image_roots`.
- `GET /mount/images` walks each configured image root
  non-recursively (subdirectories and their contents are never
  listed) and independently re-validates every entry against the same
  primitives `drive/swap` uses at mount time - a path this route
  returns will not then be refused by mount policy, though it can
  still fail `drive/swap`'s structural disk-image check
  (`not_a_disk_image`). Each root has its own file-count cap
  (`dosbox/info`'s `capabilities.drive.limits.max_images_per_root`);
  `truncated` on a root is true only when that root genuinely held
  more matching files than the cap, never as a false positive when a
  root holds exactly the cap's worth.
- `POST /mount/lock` is a one-way latch for the life of the process:
  once locked, every further mount attempt is refused, `drive/swap`
  and the guest's own MOUNT/IMGMOUNT/BOOT alike. There is no unlock.
- `POST /input/type` answers `{chars, typed, skipped}` (the last two
  since 1.16.0): `chars` is the bytes of `text` received, `typed` how
  many became keystrokes, `skipped` the rest - characters with no key
  on the US layout, which are left out rather than failing the call.
- `POST /input/sequence` validates every event before arming anything
  (since 1.16.0): a key event needs a string `key` (one without used
  to be armed and press nothing), and `x_rel`, `y_rel` and `delta`
  must be finite numbers within -32767..32767. Each is a 400.
  `KBD_NONE`, the key table's no-key placeholder, is refused (400).
  `t` and `delay_ms` must be JSON numbers and `frame` a JSON integer
  in 0..1000000000; a boolean, a string or a fractional `frame` is a
  400.
  An empty `events` array is accepted and schedules nothing
  (`events_scheduled: 0`); so does `input/type` for text in which no
  character has a key (`typed: 0`). Neither touches what
  `input/replay/status` reports about the chain that ran last.
  `frame` numbers count from the first frame rendered after the chain
  was armed: `frame: 0` fires on that frame, never on the one in
  progress when the request arrived. `frame` belongs on every event
  of a sequence or on none: a sequence where only some events carry
  it is a 400 (since 1.16.0; it used to run frame-timed with the
  other events at frame 0).
  A `mouse_move` event takes relative movement (`x_rel`/`y_rel`), an
  exact guest pixel position (`x_abs`/`y_abs`), or since 1.16.0 a
  pointer position as a fraction of the emulated screen
  (`x_norm`/`y_norm`, 0.0 to 1.0 each). The last moves the mouse the
  way an uncaptured host pointer does: the DOS mouse driver places its
  cursor from the position, and `x_rel`/`y_rel` on the same event
  still feed the mickey counters. `x_norm` and `y_norm` are given
  together or not at all, and not on an event that has `x_abs`/`y_abs`;
  each violation is a 400. `host_x_abs`/`host_y_abs` are accepted on a
  `mouse_move` and ignored (since 1.16.0; they must be numbers), so a
  recording dump can be posted back unchanged.
  When the engine has no room to schedule a PIC-timed chain,
  `input/sequence` and `input/type` answer 503 with `error_code`
  `event_queue_full`, `retryable: true` (since 1.16.0). Nothing was
  dispatched and nothing is held; the same request can be sent again
  shortly.
- `POST /input/sequence` returns as soon as the chain is armed
  (`events_scheduled`), before any of it has dispatched. There are two
  independent dispatch engines - PIC-timed (`t`/`delay_ms`) and
  frame-timed (any event carrying a `frame` field) - each with its own
  409 "already in progress": one engine being busy never blocks
  starting a chain on the other, so two independent POSTs (one of each
  kind) can in principle run concurrently.
  `GET /input/replay/status` returns
  `{active, engine, total, dispatched, remaining, elapsed_ms, drift_ms,
  current_frame, held}`. `engine` is `"pic"`, `"frame"`, `"mixed"` (both
  chains happened to be active at once - the rare case above), or
  `"none"`. A finished, cancelled, or self-aborted chain keeps
  reporting its final total/dispatched/elapsed_ms/drift_ms rather than
  zeroing them out - checking status right after a replay ends is the
  normal sequence, not a race to catch it. `elapsed_ms` is wall-clock
  time since the chain was armed by the POST call - it is not zero at
  first dispatch, and includes any lead-in wait before the first
  event's own `t`/`delay_ms`/`frame` position is reached (a first event
  at `"t": 5000` shows `elapsed_ms` already near 5000 the moment it
  actually fires) - and is frozen at its final value once the chain
  stops rather than climbing with wall-clock time afterward. A chain that gets stuck
  waiting for keyboard buffer space (the guest never reads its input)
  self-aborts after `capabilities.input.limits.replay_stall_threshold_ms`
  of no progress, rather than wedging forever and leaving every later
  `input/sequence` call refused with 409 - `dispatched` staying below
  `total` after a run is the tell. Since 1.16.0 that threshold is
  counted in emulated time, so a pause or a debugger stop does not use
  it up, and a chain whose timer event was lost aborts the same way.
  `DELETE /input/replay` cancels whichever chain(s) are active; safe to
  call when nothing is running (`{cancelled: false}`, not an error).
  A chain that is cancelled or aborts itself releases the keys and
  mouse buttons it had pressed and not yet released (since 1.16.0), so
  nothing stays held down or auto-repeating in the guest. A chain that
  runs to its end releases nothing: a lone press is how a client holds
  a key, and the release is then the client's to send.
  Since 1.16.0 the engine keeps track of what is held.
  `input/replay/status` has `held: {keys: [string], buttons:
  [string]}`: key names (`KBD_...`) and mouse button names that a
  running chain has pressed and not released, plus what chains that
  ran to their end left down. An entry goes away when a release for it
  arrives from any source, the API or the user's own keyboard and
  mouse. `DELETE /input/replay` releases all of it, also what finished
  chains left down and also when no chain is active, and answers
  `{cancelled, released: {keys, buttons}}` naming what it let go.
  `cancelled` only says whether a chain was running. It is the one
  call that gets a client back to nothing held.
- `InputRecording` coalesces consecutive `mouse_move` samples landing
  in the same rendered frame into one event (summed `x_rel`/`y_rel`,
  latest `host_x_abs`/`host_y_abs` and `x_norm`/`y_norm`) - host mice sample far faster than the
  render clock, and the frame-timed replay engine only ever dispatches
  on frame boundaries anyway, so nothing is lost. A recording is
  capped at `capabilities.input.limits.max_events` (32000) events;
  past that, further events are dropped and `truncated` (in both `GET
  /input/record/status` and the `POST /input/record/stop` response)
  goes true. Input injected via `POST /input/sequence` while recording
  is never captured - the `in_replay_dispatch` guard exists
  specifically so a replay can't re-record itself.
- A recording dump (`events` of `POST /input/record/stop`) is a valid
  `events` array for `POST /input/sequence` as it is (since 1.16.0).
  The recorder leaves out a key it has no name for, so a dump holds
  no event the input routes would turn down. Should a key event
  without a name occur all the same, its `key` is `null`, never a
  placeholder name; a client drops such an event before reposting.
  After a recording pause ends, the next mouse event is preceded by a
  new cursor anchor.
  A recorded `mouse_move` has `x_rel`/`y_rel` and
  `host_x_abs`/`host_y_abs` (host window pixels at record time, for
  inspection; `input/sequence` ignores them). One recorded while the
  mouse was not captured also has `x_norm`/`y_norm`, which replay
  uses. Ahead of its first mouse event (move or button) a recording
  holds a cursor anchor: a `mouse_move` at the same `t` and `frame`
  with `x_abs`/`y_abs` in guest pixels and no `host_*` fields, which
  on replay warps the DOS mouse cursor to where it was at that point
  in the recording, so the relative movement after it lands on the
  same pixels. There is no anchor when the guest has no INT 33h driver
  to ask. `event_count` includes the anchor.
- `POST /input/record/stop?name=<name>` saves the recording into a
  process-lifetime, in-memory named store under `<name>` (`<=`
  `capabilities.input.limits.max_recording_name_length` chars,
  `[A-Za-z0-9_-]`) in the same call - not a separate request, so there
  is no window where the recording is stopped but not yet saved. An
  invalid name, or a new name when the store is already at
  `capabilities.input.limits.max_stored_recordings` capacity, is
  refused (400 / 503 `registry_full`) *before* the recording is
  actually stopped, so a refusal never loses data - the recording is
  left running and the caller can retry (e.g. after `DELETE
  /input/recordings/{name}` frees a slot) without having to redo it.
  Saving under a name that already exists overwrites it and never
  counts against the capacity limit. `?include_events=false` omits the
  `events` array from the stop response - the recording is still saved
  by name either way; this only controls whether the caller also
  receives the raw list. `GET /input/recordings` lists every stored
  recording's metadata (name, event count, duration, truncated) with
  no way to fetch the raw events except by replaying them (`POST
  /input/sequence {"recording": "<name>"}`). A stored recording always
  replays through the frame-timed dispatch engine (every recorded
  event carries a `frame`), and is copied, not consumed, on replay -
  the same name can be replayed any number of times.
- `POST /script/load` takes the Lua source as its body, at most 256
  KiB. Well-formed UTF-8 is accepted (since 1.16.0); control
  characters and bytes outside it are tolerated up to 1% of the body.
  A load replaces the loaded script only once the new one compiles:
  after a failed load (400) the previous script stays loaded with its
  name, parameters and debug log (since 1.16.0; a failed load used to
  leave nothing loaded and drop `script/log` access).
  `GET /script/status`'s `state` is `idle` before any load, `loaded`
  between a successful load and `script/start` (since 1.16.0), then
  `running` or `yielded`, ending in `completed` or `error`.
  `POST /script/start` on a script that has finished, failed or been
  stopped runs it again without a reload, in a fresh Lua state: no
  globals or modified library tables carry over from the earlier run.
  Such a start compiles the script again. A start that kept the
  emulation thread busy for 5 ms or more is followed by a pause nine
  times as long, 2 seconds at most, during which `script/start`
  answers 429 with a `Retry-After` header (since 1.16.0).
- What a script can do inside the sandbox (since 1.16.0):
  only allowlisted functions of the base, string, table, math,
  coroutine and utf8 libraries exist. There is no `load`, `loadfile`,
  `dofile`, `require`, `getmetatable`, `setmetatable`, `rawget`,
  `rawset`, `rawequal`, `rawlen`, `collectgarbage` or `string.dump`,
  and no `os`, `io`, `debug` or `package`. `print` writes to the
  script log, like `dosbox.log`. Library calls are charged against the
  instruction limit by the work they do, and these raise a Lua error
  above a per-call cap: 8 MiB of string arguments in one call
  (`arguments too long`), a `string.rep` result or count of 2 MiB
  (`string.rep: result too long`), 1024 `string.format` arguments,
  2^24 matching steps for one `find`, `match`, `gsub` or `gmatch`
  step (`pattern too complex for this subject`), 65536 elements for
  `table.sort` and 4 MiB of strings when it sorts without a comparison
  function, 262144 elements for `table.move`. One string or table part
  over about 2 MiB is `not enough memory`. A tripped instruction or
  wall-clock limit cannot be caught with `pcall`. When the script
  ends, keys it still holds down with `dosbox.key` are released and an
  overlay it showed with `dosbox.osd` without a duration is cleared.
  The order `pairs()` walks string keys in differs from load to load
  unless the load passed a `seed`, which fixes it along with
  `math.random`.
- `POST /script/load` is rate-limited to one accepted load per 2
  seconds: an attempt inside that window is rejected with 429 and a
  `Retry-After` header (whole seconds, rounded up) rather than queued
  or throttled silently. As of 1.13.0 this check runs after
  Content-Type/body/param validation, so a request that was always
  going to 415/413/400 for another reason never burns the slot. Since
  1.16.0 a load the engine itself refuses with 400 (a compile error
  mostly) does not cost the full window either: the next load is
  accepted 100 ms after the refused one was sent, or later when the
  compile was slow: the pause is nine times the compile time, 2
  seconds at most. A script that has not compiled after 250 ms is
  refused with 400. A load that never reached the emulation thread
  (bridge timeout, queue full) gives its slot back entirely.
  A debug log is named `lua-debug-<timestamp>-<name>.log`; when a file
  of that name exists already the engine puts an ordinal after the
  timestamp (`lua-debug-<timestamp>.2-<name>.log`). Clients should
  take the path from `script/log`, not build it.
- Validation lives engine-side. The engine is the trust boundary;
  a client talking HTTP directly must be subject to exactly the same
  limits as one going through a bridge.


## The 1.1 additions

Additive to 1.0 under the existing `debugger` feature flag (see above).
An engine that does not have the debugger built in still serves these
routes, so a client can distinguish "route exists but this build lacks
the capability" from "route doesn't exist at all": every debug route
but `debug/disassemble` and `debug/backtrace`, which work on every
build, returns HTTP 501 with `{"error": "<name>: debugger capability
not built in this binary"}` when the flag is false.

| Group | Routes | Notes |
|---|---|---|
| debugger | `debug/status` GET, `debug/pause` POST, `debug/continue` POST, `debug/step` POST | pause/resume/single-step (feature: debugger) |
| debugger | `debug/breakpoints` GET/POST/DELETE | execute, interrupt, and memory breakpoints (feature: debugger) |
| debugger | `debug/step_over` POST, `debug/run_to` POST, `debug/step_out` POST, `debug/wait` GET | run control built on one-shot breakpoints, and the long poll for the next stop (feature: debugger; listed here since 1.16.0) |
| debugger | `debug/watches` GET/POST/DELETE | named watched addresses, the console's IV list (feature: debugger; listed here since 1.16.0) |
| debugger | `debug/disassemble/{segment}/{offset}/{count}` GET, `debug/backtrace` GET | decode and stack walk; served on every build (features: disassemble, backtrace; listed here since 1.16.0) |

Semantics specific to this group:

- `debug/pause` and `debug/continue` return immediately; they never
  block on the emulator reaching a particular state. A client polls
  `debug/status`, or long-polls `debug/wait`, to observe whether
  execution is paused. This is a hard requirement, not a style
  preference: an engine that blocks `debug/continue` until the next
  breakpoint hits (which may be never) makes the whole automation API
  unusable for the duration.
- Every stop the debugger publishes has a `stop_id` that only grows.
  `debug/status`, `debug/pause` and `debug/step` return the stop as
  `stop`; `debug/continue`, `debug/step`, `debug/step_over`,
  `debug/run_to` and `debug/step_out` return `resumed_from_stop_id`,
  the stop they left, which is what a client hands to `debug/wait` to
  get the stop that follows.
- `debug/pause` while already paused does nothing (since 1.16.0): it
  answers `status: "ok"` with the stop the guest is already in, same
  `stop_id`, and publishes no new stop.
- `debug/pause` and a breakpoint stop leave the guest's keyboard
  buffer as it is (since 1.16.0; entering the debugger used to empty
  it). Keys typed or injected before the stop are delivered after the
  resume.
- Resumes and steps are carried out by the debugger loop after the
  command that asked for them has returned (since 1.16.0). For
  `debug/continue`, `debug/run_to`, `debug/step_out` and the
  plant-and-resume case of `debug/step_over` nothing changes for a
  client: the next stop comes later and is fetched with `debug/wait`.
  `debug/step`, and `debug/step_over` when it falls back to a plain
  step, wait up to 2 seconds for the step's own stop and return it as
  `stop` with `status: "ok"`. If it has not been published by then
  the answer is `status: "pending"` with no `stop`; the step still
  happens, and the client polls
  `debug/wait?since_stop_id=<resumed_from_stop_id>` for it.
  `status: "not_paused"` means there was nothing to step.
  `debug/continue` and `debug/run_to` answer `status: "not_paused"`
  the same way when the guest is not stopped.
  A step is one instruction on every core (since 1.16.0): with a
  dynamic core configured the instruction runs on the normal core, so
  a step never takes the rest of a translated block with it. `count`
  is 1..64, and a body that is not a JSON object is a 400.
- A step burst (`count` > 1) always executes its first instruction.
  From the second on breakpoints are armed: reaching one ends the
  burst early, and that stop has reason `breakpoint` with the
  instruction under it not yet executed (since 1.16.0). Any other
  burst ends with reason `step`.
- `debug/wait` blocks the calling connection, never the emulation
  thread, until a stop newer than `since_stop_id` is published or
  `timeout_ms` elapses; `satisfied` says which. Without
  `since_stop_id` it returns the current stop at once when the
  debugger is paused and otherwise waits for the next one (since
  1.16.0); it never returns a stop that is already over. A
  `since_stop_id` or `timeout_ms` that is not an integer in range is
  a 400, and a fifth concurrent wait gets 429 `too_many_waiters`.
  Before
  1.16.0 an omitted `since_stop_id` meant 0, so a running guest that
  had stopped at any earlier point got that old stop back
  immediately. A client that wants the stop after a resume passes
  `resumed_from_stop_id` explicitly and gets the same answer from
  every engine version.
- Breakpoints are armed only while the guest runs. A breakpoint added
  while it runs is armed at once and comes back with `active: true`
  (since 1.16.0; it used to wait for the next pause and resume). While
  the debugger is paused every breakpoint is disarmed, so the list
  shows `active: false` for all of them until the next resume, and
  guest memory holds the original instruction bytes.
- A breakpoint object has `unarmed_reason` (since 1.16.0): `null`
  when it is armed, else one of four strings. `paused` is every
  breakpoint at a stop. The other three belong to execute breakpoints
  on an engine that arms them by patching a trap byte into guest
  memory (dosbox-automation without the heavy debugger), where
  `active` means the trap byte is in guest memory at that moment:
  `page_not_present` (the page is unmapped or takes no write at the
  guest's privilege level; arming is retried while the guest runs),
  `read_only_memory` (the address is in ROM, the breakpoint cannot
  fire on this build; reported while paused too) and `overwritten`
  (the guest wrote over the trap byte). An overwritten trap is not
  put back continuously, since the memory may hold data by then; it
  is armed again when DOS loads a program and at the next resume from
  a stop.
- A stop's `reason` is `paused`, `breakpoint`, `step`, or since 1.16.0
  `irq_handler`. A hardware interrupt that is pending when the guest
  stops is still serviced, on the side and without a new stop, so the
  guest's clock and keyboard keep working. A handler that does not
  return within its budget (dosbox-automation: 2,000,000 cycles or
  50 ms) leaves the guest stopped inside it, published as a new stop
  with reason `irq_handler`; no further interrupt is serviced at that
  stop. On a trap-byte engine a pending interrupt at a stop in ROM is
  not serviced until the resume.
- `debug/run_to`, `debug/step_over` and `debug/step_out` each plant a
  one-shot breakpoint. It is not listed by `debug/breakpoints` GET and
  is removed at the next stop of any kind (another breakpoint, a
  pause, a step), not only when its target is reached (since 1.16.0).
  `debug/step_out` answers `status: "no_confident_caller_frame"` and
  plants nothing when the backtrace does not resolve the caller with
  high confidence.
  A trap-byte engine cannot plant a breakpoint in ROM (since 1.16.0):
  `debug/run_to` with a ROM target is a 400 while the guest is
  stopped, `debug/step_over` falls back to a single step when the
  instruction behind the call is in ROM, and `debug/step_out` answers
  `no_confident_caller_frame` when the return address is.
- At most 256 breakpoints and 256 watches exist (since 1.16.0).
  `debug/breakpoints` POST answers 409 with `error_code`
  `breakpoint_limit` at the cap, and `breakpoint_conflict` when a
  breakpoint already exists at the same location and either one
  carries an `ignore_count` or `condition`. `debug/watches` POST
  answers 409 `watch_limit` at the cap and `watch_exists` for an
  address that is watched already. Same location means the same
  resolved address, however segment:offset is spelled. `debug/watches`
  DELETE with an `address` removes every watch at that address.
- `debug/disassemble` shows the original instruction where an execute
  breakpoint is armed, never the trap byte, and reading never faults
  the guest (since 1.16.0). It answers 409 `page_not_present` when the
  first instruction needs a byte in an unmapped page; an unmapped page
  further on ends the listing early with `truncated: true` instead.
  The target of a relative branch decoded with a 16-bit operand size
  wraps inside the 64K of the segment, and `text` prints the same
  wrapped address that `target` carries (since 1.16.0; `text` used to
  show the unwrapped sum).
- `debug/call` (feature: debug_call) answers 400 for `memory[].data`
  that is not valid base64 (since 1.16.0). A routine that ends up
  waiting inside an engine-side DOS or BIOS handler (a line of
  keyboard input, anything that idles until a key or a tick arrives)
  does not hang the request: the call ends within `max_cycles` and
  `timeout_ms`, the case reports `returned: false` with an `error`,
  and its `unrestored` list names the handler that was abandoned
  halfway (since 1.16.0).
- Breakpoint `index` (returned by GET and by a successful POST) is the
  breakpoint's position in the engine's list, not a stable identifier.
  It shifts whenever any breakpoint is added or removed. Clients must
  re-list before deleting by index if other mutations may have
  happened in between.
- POST body shape for `debug/breakpoints`: `{"type": "execute" |
  "interrupt" | "memory", ...}`. `execute` and `memory` take `segment`
  and `offset`; `interrupt` takes `int` and optionally `ah`/`al` (omit
  either to match any value at that position -- e.g. `{"type":
  "interrupt", "int": 33, "ah": 61}` breaks on every DOS AH=0x3D file
  open, regardless of AL).
- Whether an execute breakpoint fires on any instruction it is set on
  depends on the build and the core, and the engine says so:
  `capabilities.debugger.limits.exact_execute_breakpoints` in
  `dosbox/info` (since 1.16.0; present when the debugger is built).
  For dosbox-automation it is true on every build without the heavy
  debugger, whose trap byte every core runs into, and on a heavy
  build with an interpreting core. It is false on a heavy build
  running the dynamic core, which checks breakpoints only between
  translated blocks: the capability's state is then `degraded`, an
  execute breakpoint on an instruction inside a block does not fire,
  and a memory breakpoint is reported when the block ends. Interrupt
  breakpoints and single steps are exact everywhere. This is an
  engine-side limitation, not a protocol one, but clients should
  surface it -- e.g. warn when `debug/breakpoints` is used while the
  flag is false, and suggest `core = normal`. An engine older than
  1.16.0 does not send the flag; there a breakpoint under the dynamic
  core may never fire.
- `debug/breakpoints` POST rejects (400) an execute or memory
  breakpoint's `segment`/`offset` -- and a memory-kind `condition`'s own
  `segment`/`offset` -- when the address it resolves to runs past 4 GiB
  or, with paging off, lies outside the engine's emulated memory. The
  location is resolved the way the debugger itself resolves it (live
  CS base, the descriptor base for a valid selector in protected mode,
  `segment*16` otherwise), and since 1.16.0 the check applies in every
  CPU mode; before that a protected-mode request went through
  unchecked. `debug/watches` POST and `debug/run_to` validate their
  `segment`/`offset` the same way.
  A client computing `segment`/`offset` itself (not just relaying an
  agent's numbers) is not exempt from this -- see "Validation lives
  engine-side" above.


## Conformance

An engine conforms to protocol 1.0 when it:

1. serves the session, screen, capture, and script groups,
2. serves `dosbox/info` with a `features` object and (from now on)
   the `mcp_protocol` field,
3. gates optional groups behind their feature flags,
4. authenticates every route except `hello` with the bearer token,
5. binds to loopback only,
6. serves its OpenAPI document at `/openapi.json`.

A client (bridge) conforms when it negotiates the version as specified,
refuses non-loopback targets, treats feature flags as call-time gates,
and keeps the token out of command lines, logs, and outputs.


## Changelog

Every revision of this specification gets an entry here stating what
changed and the version it produces.

- **1.0.0 (2026-07-17)** - initial specification: versioning and
  negotiation rules, transport and token requirements, hello route,
  feature flags, and the 1.0 route groups as shipped by
  dosbox-automation 0.84.
- **1.0.1 (draft)** - clarification, no behavior change: documents
  `cpu/state` GET (feature: cpu_registers) in the cpu route group. This
  route shipped alongside `cpu/register` PUT in 0.84 but was missing
  from the 1.0 route table.
- **1.0.2 (draft)** - clarification, no behavior change: documents the
  `memory/{segment}/{offset}/{length}` GET and `memory/{segment}/{offset}`
  PUT route forms, and the `If-Match`/412 compare-and-swap precondition
  on memory writes. Both shipped in 0.84 alongside the plain-offset
  routes but were missing from the 1.0 route table and semantics list.
- **1.1.0 (draft)** - fills in the `debugger` feature flag: adds the
  `debug/status`, `debug/pause`, `debug/continue`, `debug/step`, and
  `debug/breakpoints` routes (execute/interrupt/memory breakpoints).
  Non-blocking pause/continue/step and the engine-side `core =
  normal`/`full` requirement for breakpoints to fire are part of the
  contract, not just implementation notes.
- **1.2.0 (draft)** - `POST /memory/search` gains `limit` (request,
  default 256, max 4096) and `total`/`truncated` (response, additive).
  A genuine behavior change, not just documentation: previously
  `matches` held every match in the scanned span with no cap, which
  could be megabytes of response for a common byte value over a large
  range; a caller that only reads `matches` and doesn't pass `limit`
  now gets at most 256 by default. `total`/`truncated` exist precisely
  so that change is detectable rather than a silent truncation.
- **1.3.0 (draft)** - adds `POST /memory/scan` under the existing
  `memory` feature flag: masked byte-signature search (hex-pair bytes
  and `??` wildcards), the mechanism a client uses to locate a Ghidra
  function's live address from its byte pattern. Same `matches`/
  `total`/`truncated`/`limit` contract as `memory/search`.
- **1.4.0 (draft)** - adds `POST /memory/snapshot` and
  `POST /memory/diff` under the existing `memory` feature flag: a
  stateful snapshot-and-refine workflow (capture a range, then narrow
  it across repeated diff calls) for locating an address whose byte
  pattern isn't known ahead of time - a game's health or gold counter,
  not a Ghidra-analyzed function. Snapshots are process-lifetime state
  with their own byte and entry caps (client-visible via
  `dosbox/info`'s `capabilities.memory.limits`), not part of the
  request/response contract of any other route.
- **1.5.0 (draft)** - `debug/breakpoints` POST now rejects (400) an
  execute/memory breakpoint, or a memory-kind condition, whose
  `segment`/`offset` resolves outside emulated memory (real-mode
  addressing only - see the group's own semantics above for the
  protected-mode carve-out). A genuine behavior change, not just
  documentation: previously any `segment` (0..0xFFFF) and `offset`
  (0..0xFFFFFFFF) combination was accepted and handed straight to the
  engine, where the address computation can silently wrap into a small,
  in-range-looking location instead of the one actually requested.
- **1.6.0 (draft)** - documents `POST /memory/allocate` and
  `POST /memory/free` for the first time (shipped in an earlier engine
  version but never added to this spec) and adds
  `GET /memory/allocations` under the existing `memory` feature flag: a
  listing of live allocations plus free-memory totals (conventional,
  UMB, XMS). Not purely a documentation catch-up: `memory/allocate`'s
  503 and `memory/free`'s 400 previously carried no response body at
  all; both now send the full `{"error", "error_code", "retryable"}`
  shape every other error response in this spec already carries, with
  four distinct `error_code` values across the two routes
  (`registry_full`/`insufficient_memory`, `not_allocated`/
  `owner_changed`). `owner_changed` is itself a new refusal, not just a
  new code for an old one: `memory/free` now detects when a CONV/UMA
  address's DOS-side owner has changed since it was allocated (the
  program that owned it exited, and DOS handed the same memory to a
  different, currently-running program) and refuses rather than
  silently corrupting that program's memory. `dos/internals` gains an
  additive `memoryMapTruncated` field, for the same MCB-chain-walk
  truncation risk `memory/allocations` is also subject to.
- **1.7.0 (draft)** - adds `GET /drive` (full drive listing: mounted
  state, type, host info, read-only, removable), `GET /mount/policy`
  (locked state plus the configured `allowed_bases`/
  `allowed_image_roots`), and `GET /mount/images` (a per-root, non-
  recursive listing of files under the image roots, each independently
  re-validated against mount policy) under a new `drive` feature flag,
  which also now gates the previously-ungated `drive/swap` and
  `mount/lock`. Also a genuine behavior change to `drive/swap`, not
  just new routes: its error responses previously collapsed every
  failure into a bare 400 `{"error"}` with no `error_code`; they now
  carry the same `{"error", "error_code", "retryable"}` shape every
  other structured error response in this spec uses (see `memory/free`
  above), with distinct codes -
  `missing_field`, `invalid_drive_letter`, `mount_locked`,
  `file_not_found`, `mount_failed`, or a mount-policy reason
  (`does_not_resolve`, `not_regular_file`, `symlink_component`,
  `system_path`, `outside_whitelist`, `not_a_disk_image`) - and split
  across the status codes that actually distinguish them: `mount_locked`
  moved from a 400-shaped collapse into a clean 403 (previously 403 was
  documented as covering both "locked" and "policy violation"; policy
  violations are 400 now), and `file_not_found`/`mount_failed` are new
  404/500 cases that previously also fell into the generic 400. A
  client that only checked `response.ok` is unaffected; one that
  branched on the exact status code for `drive/swap` needs to widen
  its 400 handling to include 403/404/500.
- **1.8.0 (draft)** - `POST /capture/video/start` gains an optional
  `compression` field (request), set for `mode` and the recording
  started atomically in the same call; refused with a new 409 if
  `compression` is given while a capture is already running. `GET
  /capture/video/status` gains `path`, `frames`, `elapsed_ms`,
  `bytes_written`, and `compression_level` (response) - `path`/`frames`
  in particular close a real gap: an agent could tell a recording was
  active but not where it landed on disk or whether it actually wrote
  any frames. All under the existing `capture` feature flag.
- **1.9.0 (draft)** - adds `GET /input/replay/status` and
  `DELETE /input/replay` under the existing `input` feature flag.
  `POST /input/sequence`'s 400 `error_code`-less error responses are
  unchanged, but its own description now documents the 409 it could
  already return (a chain of the same kind already running) and the
  new status/cancel routes. A genuine engine-side behavior change, not
  just new routes: a replay chain that gets stuck waiting for keyboard
  buffer space (the guest never reads its input) previously wedged
  forever, refusing every later `input/sequence` call with 409
  indefinitely; it now self-aborts after
  `capabilities.input.limits.replay_stall_threshold_ms` (5000 by
  default) of no dispatch progress, logging a warning and leaving the
  engine free to accept a new chain.
- **1.10.0 (draft)** - documents `POST /input/record/start`,
  `POST /input/record/pause`, `POST /input/record/stop`, and
  `GET /input/record/status` for the first time (shipped earlier, but
  never added to this spec) under the existing `input` feature flag,
  and adds `GET /input/recordings` and
  `DELETE /input/recordings/{name}`, a process-lifetime in-memory named
  recording store. Two genuine behavior changes bundled with the
  documentation catch-up: `POST /input/record/stop` gains optional
  `name`/`include_events` query parameters (`name` saves the recording
  into the new store in the same call; `include_events=false` omits
  the `events` array from the response), and consecutive `mouse_move`
  samples landing in the same rendered frame are now coalesced into
  one event at record time rather than one event per host sample - a
  long mouse-driven install session no longer balloons into tens of
  thousands of near-duplicate events. Also adds `truncated` to both
  `POST /input/record/stop`'s response and
  `GET /input/record/status` (true once the new
  `capabilities.input.limits.max_events` recording cap is hit), and a
  `recording` field to `POST /input/sequence`'s request body as an
  alternative to `events`, to replay a stored recording by name (404 if
  the name doesn't exist).
- **1.11.0 (draft)** - adds `POST /batch`, a new `batch` feature flag,
  and `capabilities.batch` (`max_ops` 64, `max_read_bytes` 1 MiB,
  `max_write_bytes` 256 KiB, `base_timeout_ms`/`per_op_timeout_ms`/
  `max_timeout_ms` describing the `250 + 4*ops`, capped at 2000ms,
  timeout formula). Applies 1-64 memory (`mem_read`/`mem_write`/
  `mem_cas`), CPU register (`cpu_read`/`cpu_write`), I/O port
  (`port_read`/`port_write`), and freeze (`freeze_set`/`freeze_clear`)
  operations in order, in one pass on the emulation thread - no other
  request can interleave mid-batch, closing the tearing/race gap every
  other route has when a caller needs more than one operation applied
  as a unit (e.g. a `mem_cas` lock byte followed by several dependent
  writes). Not a transaction: there is no rollback, only in-order
  application and, with the default `on_error: "abort"`, an early stop
  once one operation fails (`mem_cas` conflict, `freeze_set` registry
  full, `freeze_clear` not found, or an out-of-range address for
  `mem_read`/`mem_write`/`mem_cas`/`freeze_set` - re-checked at
  execution time rather than trusted from validation, since a
  register-relative address isn't known until then and even a
  numeric one could in principle go stale between validation and
  execution - the only failure modes reachable once every operation is
  otherwise fully validated up front); `on_error: "continue"` applies
  every operation regardless. Every result is index-correlated with the
  request's `ops`, including `status: "skipped"` for an operation an
  abort never reached. `mem_write`/`mem_cas` are kept as separate
  operations rather than mem_write with an optional CAS field (unlike
  the single-op `PUT /memory/{offset}` route's `If-Match` header) -
  there is no per-operation header inside a JSON body, so `mem_cas`
  spells the same concept out as an explicit `expected` field instead.
- **1.12.0 (draft)** - adds `GET /input/mouse` and `POST /input/mouse`
  under the existing `input` feature flag, and
  `capabilities.input.limits.max_mouse_coordinate` (65535). `GET`
  returns `{driver_started, x, y, buttons: {left, right, middle}}` -
  the built-in INT 33h DOS mouse driver's own cursor position and
  button state, in guest pixels; `driver_started:false` (x/y/buttons
  all defaulted) if the guest never started the driver, or one talking
  to the PS/2 or serial mouse directly instead (Windows 3.x, some
  protected-mode games), or - new in this release - while the guest is
  running Windows 3.x in 386 Enhanced mode, where touching the driver's
  memory from this route is unsafe regardless of whether it was
  started. `POST {x, y}` (both required, integers `0..max_mouse_coordinate`)
  warps the cursor directly to that position - not a relative move -
  clamped to the driver's currently configured min/max range and
  further floored to the driver's position granularity (a multiple of
  a few pixels in most video modes; the response's `x`/`y` reflect the
  actual landed position, which can differ from the request even well
  inside the min/max range). 409 if the driver isn't started or the
  guest is in Windows 386 Enhanced mode.
  Also a genuine behavior change to `POST /input/sequence`'s existing
  `mouse_move` event: `x_abs`/`y_abs` (previously accepted and
  round-tripped but never used for dispatch) are now the same closed
  loop as `POST /input/mouse`, folded into a sequence event - must be
  given together or not at all (400 otherwise), and when given,
  `x_rel`/`y_rel` on the same event are ignored. This does not affect
  replaying a stored recording (`{"recording": "<name>"}`): a
  recording's own events never set the absolute-position path, only
  their `x_rel`/`y_rel` drive replay, unchanged.
  Because `x_abs`/`y_abs` now has real effect, `POST /input/record/stop`
  and `GET /input/record/status`'s dumped `mouse_move` events (see
  1.10.0) rename their absolute-position fields from `x_abs`/`y_abs` to
  `host_x_abs`/`host_y_abs` - host window pixels at record time, a
  different coordinate space from the request-side `x_abs`/`y_abs`
  (guest DOS screen pixels). This is deliberate: reposting a dump
  verbatim as a `/input/sequence` body now fails loudly (400, unknown
  field) instead of silently warping the cursor using host coordinates
  misread as guest ones.
- **1.13.0 (draft)** - adds `GET /script/log` under the existing
  `script` group: tails the debug log a `script/load ...&debug=true`
  request opened, up to the last 64 KB (`{path, truncated, content}` -
  `truncated` reports whether the head was cut for length, independent
  of whether `content`'s own last line is complete). Refused (400) when
  the currently loaded script wasn't loaded with `debug=true`, or when a
  reload that would have replaced it failed to compile; this gate
  tracks the currently loaded script, not just whether a log file
  happens to exist on disk from an earlier run - loading a fresh
  non-debug script, or a reload that itself fails, drops access to the
  previous run's log even though the file itself is untouched. Two
  distinct 404s past that gate: the debug log never opened on the
  engine side (unwritable/full/read-only logs directory - the load
  itself still succeeds without one, since debug logging is a
  diagnostic, not a load precondition), or the file it remembers is no
  longer readable (removed or permissions changed on disk after the
  fact). The read is never routed through the request-serialization the
  rest of this API relies on: the emulation thread holds its own write
  handle open on the same file for the entire run, so a read landing
  mid-write can see a torn last line - accepted rather than serializing
  log reads behind emulation-thread scheduling for what is fundamentally
  a disk read, not emulator state.
  `GET /script/status`'s response also gains an optional `log_path`
  field, present under the same condition as `/script/log`'s
  availability, naming the same file `/script/log` tails.
  Also a standalone bug fix, no wire-shape change: `POST /script/load`'s
  pre-existing 2-second rate limit (see the semantics list above) now
  runs after Content-Type/body/param validation instead of before it,
  so a request that was always going to 415/413/400 no longer burns the
  slot too.
  Separately, `dosbox/info` gains `instance_id`, `pid`,
  `started_at_unix` and `uptime_ms` (see "Instance identity" above) so
  a client can distinguish a stale token on the same engine process
  from a different process (a restart) answering at the same URL, and
  avoid replaying a mutating request into a fresh guest session.
- **1.14.0 (draft)** - closes the negotiation gap between this
  specification and the reference engine: `dosbox/info` now actually
  sends `name` and `mcp_protocol` (previously absent, so every engine
  negotiated as implicit 1.0 regardless of how much of the surface
  above it had shipped), and `GET /api/v1/hello` - documented since
  1.0.0 but never implemented - is now a real route on the reference
  engine, sourced from the same `name`/`mcp_protocol` values as
  `dosbox/info` so the two can never disagree. No new fields or
  behavior beyond what "Discovery" above already specifies; this is the
  reference implementation catching up to its own specification, not a
  new capability. A separate, engine-internal `IsPublicApiPath` check
  is what actually exempts `hello` from the bearer-token requirement -
  kept deliberately apart from the unrelated allowlist that exempts the
  documentation assets (landing page, `openapi.json`, the vendored
  Swagger UI), so widening one can never accidentally widen the other.
- **1.14.1 (draft)** - documents optional engine-side token scoping
  (dosbox-automation: `webserver_token_scopes`) and the
  `insufficient_scope` error code it can produce, including that a
  conforming engine holds a running script to the same grant as its
  REST equivalents rather than treating `script` as a blanket grant.
  Not a minor: no route, field, or negotiable behavior is added - a
  client that already treats `error_code` as opaque needs no changes to
  interoperate with an engine that has this configured.
- **1.15.0 (draft)** - adds `POST /debug/call` and its feature flag
  `debug_call` (needs a debugger build). It runs one guest routine like
  its callers do, from the state the debugger is paused in, once per case
  (up to 64 per request), and restores guest RAM, VGA memory and CPU/FPU
  state after each. `return: push | replace` picks whether the sentinel
  return address is pushed or replaces the one already at SS:SP (paused
  at the routine's entry). The response gives registers, memory diffs per
  requested range, every port access, interrupt and DOSBox-side handler
  call, and an `unrestored` list naming state outside the snapshot the
  routine may have changed; a client must treat a non-empty list as
  untrustworthy unless it has opted in. Hardware interrupts are off unless
  `timers` is set. Limits are reported in `capabilities.debug_call`.
  The schema in openapi.json is normative.
- **1.16.0 (draft)** - follows the reference engine's hardening pass
  (dosbox-automation 0.84-vc1). Nothing is removed and no success
  shape loses a field, but several defaults and refusals change, so
  this is a minor like 1.2.0 and 1.7.0 before it, not a patch; each
  item below is marked in the text above with "since 1.16.0".
  Additive: the `dos/io_trace` routes and the `dos_io_trace` feature
  flag, a journal of INT 21h file reads and seeks with the CPU cycle
  budget around each call; a batch `cpu_read` result carries `emulated_time_ms` (the
  engine's scheduler clock, which stands still while the guest is
  paused); Lua gains `dosbox.emulated_time_ms()`; `input/type` answers `typed` and `skipped`; `status` gains
  `busy`; `memory/free` answers `{status, addr}` where it sent an
  empty 200; `script/status` has the state `loaded`; `capture/video/
  stop` reports `stopped` or `not_capturing`; batch ops can end in
  status `page_not_present`, and `cpu_write` ops in
  `register_rejected`; `input/replay/status` gains `held` and
  `DELETE /input/replay` gains `released`; `mouse_move` events take
  `x_norm`/`y_norm` and recordings emit them, plus a cursor anchor
  event; `capture/video/status` can report `last_stop_reason`
  `size_limit`; `dos/internals` reports `memoryMap[].type` as the
  string `"M"` or `"Z"` where it sent the integer 77 or 90, so a
  client reads both. Listed here for the first time, though
  the reference engine has served them for a while: `debug/step_over`,
  `debug/run_to`, `debug/step_out`, `debug/wait`, `debug/watches`,
  `debug/disassemble`, `debug/backtrace`, `drive/mount` and
  `mount/directories`; the schemas in openapi.json are normative for
  them.
  New error codes, all in the usual `{error, error_code, retryable}`
  shape: 409 `page_not_present` on the memory routes and
  `debug/disassemble`; 409 `virtual_drive` and `unmount_refused` on
  `drive/swap` and `drive/mount`, 400 `unsupported_image_type` and
  `unknown_geometry` on `drive/swap`; 403 `forbidden_origin` and
  `forbidden_fetch_site` next to the existing `forbidden_host`; 503
  `shutting_down` on any route; 409 `breakpoint_limit`,
  `breakpoint_conflict`, `watch_limit` and `watch_exists`; 409
  `mcb_chain_corrupt` and `umb_unavailable` on `memory/allocate`;
  409 `selector_rejected` and `cs_write_unsupported` on
  `cpu/register`; 400 `path_too_long` on `drive/mount`; 503
  `event_queue_full` (retryable) on `input/sequence` and `input/type`.
  409 `page_not_present` also comes from `cpu/register`,
  `drive/mount`, `drive/swap`, `memory/allocate`, `memory/free`,
  `memory/allocations` and `dos/internals`. 403 `insufficient_scope`
  can now come from `wait` and `batch` after the body has parsed, and
  429 `too_many_waiters`, known from `wait`, also from a
  `mode=rendered` `video/frame` when four callers are already waiting
  for a frame.
  Genuine behavior changes a client written against 1.15 can notice:
  - `debug/wait` without `since_stop_id` no longer returns an old stop
    while the guest runs; it returns the current stop when paused and
    waits for the next one otherwise.
  - `debug/step` (and the plain-step fallback of `debug/step_over`)
    can answer `status: "pending"` without a `stop`, and a step burst
    that reaches a breakpoint ends there with reason `breakpoint`.
  - `debug/pause` while paused is a no-op that returns the same stop.
  - Breakpoints are armed at once when added to a running guest and
    read `active: false` while paused; one-shot breakpoints from
    `run_to`/`step_over`/`step_out` are gone after the next stop of
    any kind; 256 breakpoints and 256 watches at most; the
    out-of-memory check on a breakpoint location applies in protected
    mode too.
  - `memory/allocate` blocks are owned by the system (MCB owner
    0x0008) and survive the exit of the program that was running;
    `memory/allocations` drops entries the guest has freed or changed.
    `owner_changed` now means the MCB no longer matches, not that a
    different PSP owns the block.
  - Numbers in request bodies must be JSON integers in range, and a
    `value` must fit its `width`; floats, booleans, negative and
    oversized values that used to be cast are a 400.
  - `DELETE /memory/freeze` clears everything only for an empty body
    or `{}`; a body with any other key is a 400 where it used to clear
    all freezes.
  - `input/sequence` rejects a key event without a string `key`, the
    key name `KBD_NONE` (400, where it was accepted and pressed
    nothing) and mouse deltas outside -32767..32767; frame numbers count from the
    first frame after arming; a cancelled or aborted chain releases
    what it still held down; the stall threshold runs in emulated
    time. `frame` on only some events is a 400. `host_x_abs`/
    `host_y_abs` are accepted and ignored where they were an
    unknown-field 400, so recording dumps repost unchanged, and a
    recording now starts its mouse input with a cursor anchor event.
    `DELETE /input/replay` also releases what finished chains left
    held.
  - `cpu/register` and batch `cpu_write` in protected mode check a
    segment selector like a guest MOV and refuse CS; they used to set
    the register without checks.
  - Memory reads on every route return the original byte under an
    armed execute breakpoint.
  - `is_shell` is true only while a shell waits at its prompt.
  - `debug/pause` and breakpoint stops no longer empty the guest
    keyboard buffer. `debug/disassemble` prints the wrapped target of
    a 16-bit branch in `text`. Integers of 2^63 and above are a 400 on
    the debugger routes.
  - `wait` needs the scope of its condition on top of read, a batch
    with a `mem_cas` needs read, and `PUT /memory` with `If-Match`
    needs read on top of write, when token scopes are set. A token
    without read still gets 403 `insufficient_scope` from
    `dosbox/info`, never 401, so a client can attach on `hello`.
  - `video/frame` rejects an unknown `format` (`jpg` included) with
    400; ETags are per representation and never equal `frame_hash` or
    `text_hash`; `frame_hash` covers the palette; `video/text` rows
    follow 43- and 50-line modes.
  - `capture/video/start` is 409 whenever a capture runs, not only
    when `compression` is given.
  - `script/load` accepts UTF-8 and, when it fails, leaves the
    previous script loaded with its log; `script/start` after a
    finished run starts from a fresh Lua state. A load refused by the
    engine with 400 can be retried after 100 ms.
  - `drive/swap` and `drive/mount` unmount the drive already on the
    letter before replacing it. `drive` must be one letter with an
    optional colon. Paths outside the allowed roots get
    `outside_whitelist` whatever else is wrong with them, on these two
    routes (400) and on `mount/directories` (403).
  - Requests carrying an `Origin` that is not their own `Host`, or a
    cross-site `Sec-Fetch-Site`, are refused with 403 whether or not
    a token is required. A client that sends neither header (the
    bridge does not) sees no difference.
  - `PUT /memory` and a batch `mem_write` through a segment register
    name need read as well. `cpu/register` answers 400
    `unknown_register` for a name it does not write, `eip` and
    `flags` included.
  - `input/sequence` takes `frame` only as a JSON integer and
    `t`/`delay_ms` only as JSON numbers. An empty sequence and
    untypeable `input/type` text leave `input/replay/status` alone.
    A dump never names the no-key placeholder; a key without a name
    would be `null`.
  - `wait` reads its numbers under the integer rule, and `value` must
    fit `width`.
  - `mount/directories?path=` with an empty value is a 403, not the
    bases view. `drive/mount` limits the resolved directory to 431
    bytes, reports MOUNT's default disk size and free space, and
    gives A: and B: the floppy media byte.
  - Error responses of `video/frame` carry no `ETag`. Starting a
    capture resets `capture/video/status`.
  - `script/start` can answer 429 with `Retry-After`. A compile that
    takes over 250 ms is a 400, and the pause after a failed load
    grows with the compile time, up to 2 seconds. Scripts see only
    allowlisted library functions, library calls have per-call caps,
    `print` goes to the script log, held keys and untimed overlays
    end with the script, and `pairs()` order varies unless the load
    has a seed.
  - Breakpoint objects gain `unarmed_reason`, stops the reason
    `irq_handler`, and `capabilities.debugger.limits` the flag
    `exact_execute_breakpoints`; a heavy-debugger build on a dynamic
    core reports the debugger as `degraded`. A step is one
    instruction on every core. `debug/run_to` is a 400 for a ROM
    target on a build that arms by patching, and `debug/step_over`
    falls back to a single step there. A memory write over an armed
    execute breakpoint keeps it armed. `debug/call` answers 400 for
    bad base64 in `memory[].data`, and a call left waiting in a DOS
    or BIOS handler ends within its budget with an `unrestored`
    entry naming the handler.
  - A connection gets 30 seconds of socket wait in total to deliver
    one request and 60 seconds to take one response, then it is
    closed. At shutdown connections still open after 500 ms are cut.
  `dosbox/info` and `hello` report the engine version as `0.84-vc1`
  followed by the build hash.
