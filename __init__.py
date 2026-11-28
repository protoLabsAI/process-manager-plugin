"""process-manager — see and manage the processes running on this machine."""

import asyncio
import json
import logging
from pathlib import Path

from langchain_core.tools import tool

HERE = Path(__file__).resolve().parent
VIEW = HERE / "views" / "index.html"
COMPONENT = HERE / "views" / "component.html"
log = logging.getLogger("protoagent.plugins.process-manager")


def _line(p) -> str:
    lock = f"  [protected: {p['protected']}]" if p.get("protected") else ""
    return (
        f"{p['pid']:>7}  {p['name'][:28]:<28} {p['user'][:12]:<12} "
        f"{p['cpu']:>5.1f}%  {p['mem_mb']:>8.0f} MB  {p['elapsed']:>7}{lock}"
    )


def _table(procs, limit) -> str:
    head = f"{'PID':>7}  {'NAME':<28} {'USER':<12} {'CPU':>6}  {'MEMORY':>11}  {'AGE':>7}"
    return "\n".join([head] + [_line(p) for p in procs[:limit]])


def register(registry):
    """Wire this plugin's tools, view and data routes into the agent.

    The engine is imported HERE, not at module top: test runners may import this file
    standalone (no parent package), where a top-level relative import would fail.
    """
    from . import builtin_cards, cards, engine

    raw_access = (registry.config or {}).get("agent_access")
    access = engine.resolve_access(raw_access)
    if raw_access not in (None, "", False) and str(raw_access).strip().lower() != access:
        log.warning("[process-manager] unknown agent_access %r — failing closed to 'off'", raw_access)
    allowed = set(engine.tools_for(access))
    # The legacy process-card frame (ADR 0118 D5, v0.2.0) stays registered — with its
    # component.html page and gated card/<pid> read below — so cards already in chat history
    # keep rendering. New tool results never emit it: they append exactly one built-in core
    # ``table``/``keyvalue`` payload (builtin_cards), gated only on the host encoder, never on
    # this registration succeeding.
    cards.register(registry)

    @tool
    async def process_list(sort_by: str = "cpu", limit: int = 25, only_mine: bool = False) -> str:
        """List running processes on this machine, busiest first.

        sort_by: cpu | memory | name | pid | age. limit: max rows (default 25).
        only_mine: only processes owned by the current user.
        Returns a text table plus a one-line summary (count, total CPU, total memory).
        """
        snap = await asyncio.to_thread(engine.snapshot, sort_by, "", only_mine)
        limit = max(0, limit)
        s = snap["summary"]
        text = (
            f"{s['count']} processes · CPU {engine.cpu_label(s)} · memory {s['mem_total_mb']:.0f} MB "
            f"(sorted by {sort_by}, showing {min(limit, s['count'])})\n" + _table(snap["processes"], limit)
        )
        return builtin_cards.attach(text, builtin_cards.list_props, snap, sort_by, limit)

    @tool
    async def process_find(query: str, limit: int = 25) -> str:
        """Find processes whose name or command line contains `query` (case-insensitive),
        or whose PID or user equals it. Use to locate a process before inspecting or stopping it."""
        snap = await asyncio.to_thread(engine.snapshot, "cpu", query, False)
        limit = max(0, limit)
        if not snap["processes"]:
            text = f"No processes match {query!r}."
        else:
            text = f"{len(snap['processes'])} match {query!r}:\n" + _table(snap["processes"], limit)
        return builtin_cards.attach(text, builtin_cards.find_props, snap, query, limit)

    @tool
    async def process_info(pid: int) -> str:
        """Show full details for one process: command line, owner, CPU, memory, status,
        how long it has run, its parent and children, and whether it is protected."""
        proc = await asyncio.to_thread(engine.get_process, pid)
        if proc is None:
            return f"No process with PID {pid}."
        return builtin_cards.attach(json.dumps(proc, indent=2), builtin_cards.info_props, proc)

    @tool
    async def process_stop(pid: int, force: bool = False) -> str:
        """Stop a process by PID. force=False asks it to quit cleanly (SIGTERM / taskkill);
        force=True kills it immediately (SIGKILL / taskkill /F) and loses unsaved work.

        Stopping is destructive: confirm the exact process (name + PID) with the operator
        before calling this unless they already named it. Try force=False first.
        Core OS processes, this agent's own process tree and other users' processes are refused.
        """
        res = await asyncio.to_thread(engine.stop_process, pid, force)
        if res.get("ok"):
            registry.emit("stopped", {"pid": pid, "name": res.get("name"), "force": force})
        return builtin_cards.attach(res["message"], builtin_cards.stop_props, res, pid, force)

    @tool
    async def process_open_view() -> str:
        """Open the Processes view in the console so the operator can browse and stop processes."""
        registry.navigate("main")
        return "Opened the Processes view."

    # agent_access gates the AGENT's tools only; the operator's view below is unaffected.
    for t in (process_list, process_find, process_info, process_stop, process_open_view):
        if t.name in allowed:
            registry.register_tool(t)

    from fastapi import APIRouter, Body
    from fastapi.responses import HTMLResponse, JSONResponse

    page = APIRouter()

    @page.get("/view")
    async def _view():
        return HTMLResponse(VIEW.read_text(encoding="utf-8"))

    @page.get("/component.html")
    async def _component():
        return HTMLResponse(COMPONENT.read_text(encoding="utf-8"))

    # Page is public chrome (an iframe load can't carry a bearer); data is gated.
    registry.register_router(page, prefix="/plugins/process-manager")

    data = APIRouter()

    @data.get("/processes")
    async def _processes(sort: str = "cpu", q: str = "", mine: bool = False):
        return JSONResponse(await asyncio.to_thread(engine.snapshot, sort, q, mine))

    @data.get("/processes/{pid}")
    async def _process(pid: int):
        proc = await asyncio.to_thread(engine.get_process, pid)
        if proc is None:
            return JSONResponse({"error": f"No process with PID {pid}."}, status_code=404)
        return JSONResponse(proc)

    # The process-card frame's one gated read (reads=['card/*']): bounded detail + command.
    @data.get("/card/{pid}")
    async def _card(pid: int):
        proc = await asyncio.to_thread(engine.get_process, pid)
        if proc is None:
            return JSONResponse({"error": f"No process with PID {pid}."}, status_code=404)
        return JSONResponse(cards.card_detail(proc))

    @data.post("/processes/{pid}/stop")
    async def _stop(pid: int, body: dict = Body(default={})):
        force = bool((body or {}).get("force"))
        res = await asyncio.to_thread(engine.stop_process, pid, force)
        if res.get("ok"):
            registry.emit("stopped", {"pid": pid, "name": res.get("name"), "force": force})
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    registry.register_router(data, prefix="/api/plugins/process-manager")
