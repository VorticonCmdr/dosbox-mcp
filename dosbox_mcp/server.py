# This file is part of the dosbox-mcp Project.
# License: GPL-2.0-or-later. Contact: dosbox-mcp@trinity2k.net
#

import asyncio
import atexit
import math
import os
import signal
import sys

import anyio.to_thread
import mcp.server.stdio
from mcp.server.lowlevel import Server
import mcp.types as types

from .config import MODES, Config
from .connection import Connection, guard, to_error_result
from .lifecycle import InstanceManager
from .tools import bridge, session, screen, input as input_tools, memory, freeze, io, cpu, debug, dos_io_trace, ghidra, media, script, symbols, wait, batch

# The risk taxonomy every tool declares itself under (add_tool's `risk`
# param), replacing a single read_only boolean:
#   read          - no side effects anywhere.
#   mutate_guest  - reaches the connected engine or guest in a normal,
#                   non-destructive way (memory/CPU/port writes, input
#                   injection, drive mounts, debugger control, Lua).
#   mutate_host   - confined to the bridge process's own local
#                   bookkeeping (e.g. debug_map_set_base's Ghidra
#                   address-mapping ranges) and never reaches the
#                   engine or guest at all - always allowed, in every
#                   mode, unconditionally (see _mode_allows below).
#   destructive   - an irreversible or high-blast-radius mutation
#                   (dosbox_shutdown, mount_lock).
#   lifecycle     - manages the bridge-to-engine connection or process
#                   itself (bridge_connect/start/stop/...), distinct
#                   from mutating guest state.
# Only "read" and "mutate_host" get an unconditional pass; every other
# tool declares its own interact_ok (default False - full-only) instead
# of being approximated by which named group it happened to be filed
# under. Interact-eligible today: input and input recording, video
# capture, drive_swap, script_stop, and the bridge lifecycle tools.
# script_load/script_start (Lua can write guest memory), drive_mount
# (exposes a host directory) and mount_lock (irreversible) are
# full-only, as is port_read (a port read has side effects).
RISK_LEVELS = ("read", "mutate_guest", "mutate_host", "destructive", "lifecycle")


def _mode_allows(mode: str, risk: str, interact_ok: bool) -> bool:
    if risk in ("read", "mutate_host"):
        return True
    if mode == "full":
        return True
    if mode == "interact":
        return interact_ok
    return False


def _integral_floats_to_ints(value):
    """Turn 5.0 into 5, anywhere in a tool's arguments.

    JSON Schema's "integer" also matches a float with a zero fractional
    part, so input validation lets 5.0 through, and json.dumps would
    send it on as 5.0. Engines from protocol 1.16 on take JSON integers
    only in request bodies and answer 400 to that; older ones cast it.
    Path and query parameters built with str() had the same problem
    ("16.0"). Fields that really take a fraction lose nothing: 30.0 and
    30 are the same number to the engine. inf and nan are left alone
    (is_integer() is false for both), bool is not a float."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _integral_floats_to_ints(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_integral_floats_to_ints(v) for v in value]
    return value


def _non_finite_path(value, path="arguments"):
    """Where in a tool's arguments a NaN or an infinity sits, or None.

    Neither is JSON, but the MCP SDK's parser takes the NaN and
    Infinity tokens some clients emit, and JSON Schema's "number"
    matches them. Sent on, httpx refuses to serialise the body and the
    call fails with an error that names neither the field nor the
    reason."""
    if isinstance(value, float) and not math.isfinite(value):
        return path
    if isinstance(value, dict):
        for key, item in value.items():
            found = _non_finite_path(item, f"{path}.{key}")
            if found:
                return found
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found = _non_finite_path(item, f"{path}[{index}]")
            if found:
                return found
    return None


def _make_attach(conn):
    """The spawn-identity check for bridge_start: authenticate against
    the child with the token from the config dir the manager created.
    A port squatter cannot pass this (self-audit 2026-07-17)."""
    def attach(base_url, token):
        # attach_exact, not ensure_connected: the latter falls back to
        # the token file / DOSBOX_API_TOKEN on a 401, which would let a
        # pre-existing instance already on the port pass as the child.
        # base_url is the same conn.config.base_url the manager read
        # (it shares conn's Config), so it needs no separate handling.
        return conn.attach_exact(token)
    return attach


def build_server(conn, mode: str = "full", manager=None):
    """Build the MCP server. `mode` is the operator's capability mode
    (observe / interact / full): tools outside the mode are not
    registered, so the client never sees them."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    if manager is None:
        manager = InstanceManager(conn.config, attach=_make_attach(conn),
                                  reload=Config.load)

    server = Server("dosbox-mcp")
    registry = {}
    # name -> the engine feature the tool is gated on (None: ungated).
    features = {}

    def add_tool(name, description, schema, handler, risk, title,
                 interact_ok=False, idempotent=False, feature=None,
                 needs_connection=True):
        assert risk in RISK_LEVELS, f"{name}: unknown risk {risk!r}"
        if not _mode_allows(mode, risk, interact_ok):
            return
        # Bridge-internal tools skip the connection guard: most of them
        # must work while disconnected - that is their point.
        wrapped = (guard(conn, handler, feature=feature, tool_name=name)
                   if needs_connection else handler)
        if risk == "read":
            # destructiveHint/idempotentHint are spec-defined to be
            # meaningful only when readOnlyHint is false - leave them
            # unset here rather than force a value that means nothing.
            annotations = types.ToolAnnotations(readOnlyHint=True)
        else:
            annotations = types.ToolAnnotations(
                readOnlyHint=False,
                # The spec defaults destructiveHint to true whenever
                # readOnlyHint is false, so every non-destructive
                # mutator needs this stated explicitly, not left to
                # default - a silent default would call mem_write and
                # input_type "destructive" right alongside
                # dosbox_shutdown.
                destructiveHint=(risk == "destructive"),
                idempotentHint=idempotent,
            )
        features[name] = feature if needs_connection else None
        registry[name] = (
            types.Tool(
                name=name,
                title=title,
                description=description,
                inputSchema=schema,
                annotations=annotations,
            ),
            wrapped,
        )

    for mod in (session, screen, media, script, wait):
        mod.register(server, conn, add_tool)
    media.register_drive(server, conn, add_tool, feature="drive")

    input_tools.register(server, conn, add_tool, feature="input")
    # debug_map_set_base/delete/to_live/to_ghidra/status (and
    # debug_symbols_load/clear/status) are pure client-side bookkeeping
    # - no engine call, so feature=None (the map tools used to be
    # gated behind feature="debugger", which made them permanently
    # refuse on a stock non-debugger build despite never touching the
    # engine at all) and risk="mutate_host"/"read" mean set_base's and
    # delete's own local-state mutation survives observe mode too
    # (see RISK_LEVELS above). debug_map_auto is registered separately
    # (register_auto) and classified risk="mutate_guest" instead, even
    # though its own write is purely local too: it reads live engine
    # memory (mem_scan, dos_memory_map) as part of deriving what to
    # persist, so it stays gated to full mode like any other
    # engine-reaching operation - see ghidra.register_auto's own
    # docstring.
    #
    # Registered before memory/debug so annotate_fn (2.17) can close
    # over both states in time to be handed to their register() calls.
    ghidra_state = ghidra.register(server, conn, add_tool)
    ghidra.register_auto(server, conn, add_tool, ghidra_state, feature="memory")
    symbol_state = symbols.register(server, conn, add_tool)
    annotate_fn = symbols.make_annotator(ghidra_state, symbol_state)

    memory.register(server, conn, add_tool, feature="memory")
    memory.register_allocation(server, conn, add_tool, feature="memory")
    memory.register_search(server, conn, add_tool, feature="memory",
                           annotate=annotate_fn)
    memory.register_snapshot(server, conn, add_tool, feature="memory")
    freeze.register(server, conn, add_tool, feature="freeze")
    dos_io_trace.register(server, conn, add_tool, feature="dos_io_trace")
    io.register(server, conn, add_tool, feature="port_io")
    cpu.register(server, conn, add_tool, feature="cpu_control")
    cpu.register_state(server, conn, add_tool, feature="cpu_registers")
    debug.register(server, conn, add_tool, feature="debugger",
                   annotate=annotate_fn)
    batch.register(server, conn, add_tool, feature="batch")
    bridge.register(server, conn, add_tool, manager=manager, mode=mode)

    @server.list_tools()
    async def list_tools():
        return [tool for tool, _ in registry.values()]

    @server.call_tool()
    async def call_tool(name, arguments):
        if name not in registry:
            raise ValueError(f"unknown tool: {name}")
        _, handler = registry[name]
        non_finite = _non_finite_path(arguments or {})
        if non_finite:
            return to_error_result(
                f"{non_finite} is not a finite number (NaN and Infinity "
                "are not valid JSON numbers and no tool takes them)",
                tool=name, code="invalid_argument")
        # Every handler is sync and makes a blocking httpx call (client.py's
        # 30s flat timeout). The SDK already dispatches each request as its
        # own anyio task (see Server.run's task group), but calling a sync
        # handler inline blocks the single event loop thread underneath all
        # of them - one slow call (video/frame's mode=rendered waits up to
        # 2s in the engine) stalls every other in-flight tool call. Running
        # it in a worker thread instead gives genuine concurrency.
        # abandon_on_cancel stays False (the default): Connection has no
        # locking around its own reconnect state, so abandoning a thread
        # mid-request while a cancelled caller moves on risks a detach()/
        # _try_connect() still running unobserved against shared state.
        return await anyio.to_thread.run_sync(
            handler, _integral_floats_to_ints(arguments or {}))

    def _registered_tool_names():
        return set(registry.keys())

    server.registered_tool_names = _registered_tool_names
    # For the docs tests: the tool tables name each tool's feature.
    server.registered_tool_features = lambda: dict(features)
    # Exposed so _run() can stop what this bridge spawned when the
    # server exits, whether or not the caller passed its own manager.
    server.instance_manager = manager
    return server


# Signals whose default action would kill the bridge without running
# finally blocks or atexit, orphaning a spawned engine (still holding
# its port) and leaking its state dir. SIGINT is not listed: Python
# turns it into KeyboardInterrupt / task cancellation, which the
# finally blocks in _run() already cover. getattr: SIGHUP does not
# exist on Windows.
_SHUTDOWN_SIGNALS = tuple(
    sig for sig in (getattr(signal, "SIGTERM", None),
                    getattr(signal, "SIGHUP", None))
    if sig is not None
)


def _install_signal_shutdown(manager):
    """Make SIGTERM (and SIGHUP where it exists) stop the managed child
    before the bridge dies. Returns a callable restoring the previous
    handlers.

    The handler shuts the child down synchronously, then re-delivers
    the signal with its default action - it deliberately does not raise
    SystemExit into the event loop: unwinding asyncio.run() waits for
    the stdio transport's stdin reader thread, which stays blocked in
    read() until the client writes or closes stdin, so a SIGTERM'd
    bridge could hang instead of exiting. Re-delivering keeps the exit
    as prompt as the default disposition and the exit status honest.

    On Windows, signal.signal(SIGTERM) is accepted but only fires for a
    signal raised inside this process; an external kill is
    TerminateProcess, which no handler can intercept (nor can SIGKILL
    anywhere) - atexit and the finally blocks are all there is then.
    """
    previous = {}

    def on_signal(signum, frame):
        manager.shutdown()
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    for sig in _SHUTDOWN_SIGNALS:
        try:
            previous[sig] = signal.signal(sig, on_signal)
        except (ValueError, OSError):
            # Not the main thread, or unsupported on this platform:
            # atexit and the finally blocks still cover normal exits.
            continue

    def restore():
        for sig, handler in previous.items():
            try:
                # None means a handler not installed from Python.
                signal.signal(sig, handler if handler is not None
                              else signal.SIG_DFL)
            except (ValueError, OSError, TypeError):
                pass

    return restore


async def _run(config: Config | None = None):
    if config is None:
        config = Config.load()
    conn = Connection(config)
    server = build_server(conn, mode=config.mode)
    manager = server.instance_manager
    # Every exit path must stop what this bridge spawned (and only
    # that - manager.shutdown() never touches an attached-to instance).
    # atexit is the backstop for anything the finally blocks miss.
    atexit.register(manager.shutdown)
    restore_signals = _install_signal_shutdown(manager)
    try:
        async with mcp.server.stdio.stdio_server() as (read, write):
            try:
                await server.run(read, write,
                                 server.create_initialization_options())
            finally:
                # Inside the stdio context on purpose: on Ctrl-C
                # (task cancellation) leaving that context waits for
                # the stdin reader thread, which may block until the
                # client writes again - stop the child before that.
                # On client disconnect (stdin EOF) server.run() simply
                # returns and this runs straight away.
                manager.shutdown()
    finally:
        # Idempotent; covers a failure entering the stdio context.
        manager.shutdown()
        restore_signals()
        atexit.unregister(manager.shutdown)


def main():
    # Loaded here, before asyncio and the stdio transport start: a
    # malformed or invalid config file is an operator error, reported as
    # its one-line message (exit 2, like `dosbox-mcp probe`) - not a
    # traceback the MCP client shows as an unexplained crash.
    try:
        config = Config.load()
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(2)
    asyncio.run(_run(config))
