"""process-manager — see and manage the processes running on this machine."""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

from langchain_core.tools import tool

HERE = Path(__file__).resolve().parent
VIEW = HERE / "views" / "index.html"


def _load_engine():
    """Import engine.py as a sibling, whether or not this file was loaded as a package."""
    if __package__:
        try:
            return importlib.import_module(__package__ + ".engine")
        except ImportError:
            pass
    name = "process_manager_engine"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HERE / "engine.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


engine = _load_engine()


def summarize(procs) -> dict:
    top_cpu = max(procs, key=lambda p: p["cpu"], default=None)
    top_mem = max(procs, key=lambda p: p["mem_mb"], default=None)
    return {
        "count": len(procs),
        "cpu_total": round(sum(p["cpu"] for p in procs), 1),
        "mem_total_mb": round(sum(p["mem_mb"] for p in procs), 1),
        "top_cpu": {"name": top_cpu["name"], "pid": top_cpu["pid"], "cpu": top_cpu["cpu"]} if top_cpu else None,
        "top_mem": {"name": top_mem["name"], "pid": top_mem["pid"], "mem_mb": top_mem["mem_mb"]} if top_mem else None,
    }


def snapshot(sort_by="cpu", query="", only_mine=False) -> dict:
    procs = engine.annotate(engine.list_processes())
    user = engine.current_user()
    if only_mine:
        procs = [p for p in procs if p["user"] == user]
    procs = engine.sort_processes(engine.find_processes(procs, query), sort_by)
    return {"processes": procs, "summary": summarize(procs), "user": user, "backend": engine.backend()}


def _line(p) -> str:
    lock = f"  [protected: {p['protected']}]" if p.get("protected") else ""
    return (f"{p['pid']:>7}  {p['name'][:28]:<28} {p['user'][:12]:<12} "
            f"{p['cpu']:>5.1f}%  {p['mem_mb']:>8.0f} MB  {p['elapsed']:>7}{lock}")


def _table(procs, limit) -> str:
    head = f"{'PID':>7}  {'NAME':<28} {'USER':<12} {'CPU':>6}  {'MEMORY':>11}  {'AGE':>7}"
    return "\n".join([head] + [_line(p) for p in procs[:limit]])


def register(registry):
    """Wire this plugin's tools, view and data routes into the agent."""

    @tool
    async def process_list(sort_by: str = "cpu", limit: int = 25, only_mine: bool = False) -> str:
        """List running processes on this machine, busiest first.

        sort_by: cpu | memory | name | pid | age. limit: max rows (default 25).
        only_mine: only processes owned by the current user.
        Returns a text table plus a one-line summary (count, total CPU, total memory).
        """
        snap = await asyncio.to_thread(snapshot, sort_by, "", only_mine)
        s = snap["summary"]
        return (f"{s['count']} processes · CPU {s['cpu_total']}% · memory {s['mem_total_mb']:.0f} MB "
                f"(sorted by {sort_by}, showing {min(limit, s['count'])})\n" + _table(snap["processes"], limit))

    @tool
    async def process_find(query: str, limit: int = 25) -> str:
        """Find processes whose name or command line contains `query` (case-insensitive),
        or whose PID or user equals it. Use to locate a process before inspecting or stopping it."""
        snap = await asyncio.to_thread(snapshot, "cpu", query, False)
        if not snap["processes"]:
            return f"No processes match {query!r}."
        return f"{len(snap['processes'])} match {query!r}:\n" + _table(snap["processes"], limit)

    @tool
    async def process_info(pid: int) -> str:
        """Show full details for one process: command line, owner, CPU, memory, status,
        how long it has run, its parent and children, and whether it is protected."""
        proc = await asyncio.to_thread(engine.get_process, pid)
        if proc is None:
            return f"No process with PID {pid}."
        return json.dumps(proc, indent=2)

    @tool
    async def process_stop(pid: int, force: bool = False) -> str:
        """Stop a process by PID. force=False asks it to quit cleanly (SIGTERM / taskkill);
        force=True kills it immediately (SIGKILL / taskkill /F) and loses unsaved work.

        Stopping is destructive: confirm the exact process (name + PID) with the operator
        before calling this unless they already named it. Try force=False first.
        Core OS processes and this agent's own process tree are refused.
        """
        res = await asyncio.to_thread(engine.stop_process, pid, force)
        if res.get("ok"):
            registry.emit("stopped", {"pid": pid, "name": res.get("name"), "force": force})
        return res["message"]

    @tool
    async def process_open_view() -> str:
        """Open the Processes view in the console so the operator can browse and stop processes."""
        registry.navigate("main")
        return "Opened the Processes view."

    for t in (process_list, process_find, process_info, process_stop, process_open_view):
        registry.register_tool(t)

    from fastapi import APIRouter, Body
    from fastapi.responses import HTMLResponse, JSONResponse

    page = APIRouter()

    @page.get("/view")
    async def _view():
        return HTMLResponse(VIEW.read_text(encoding="utf-8"))

    # Page is public chrome (an iframe load can't carry a bearer); data is gated.
    registry.register_router(page, prefix="/plugins/process-manager")

    data = APIRouter()

    @data.get("/processes")
    async def _processes(sort: str = "cpu", q: str = "", mine: bool = False):
        return JSONResponse(await asyncio.to_thread(snapshot, sort, q, mine))

    @data.get("/processes/{pid}")
    async def _process(pid: int):
        proc = await asyncio.to_thread(engine.get_process, pid)
        if proc is None:
            return JSONResponse({"error": f"No process with PID {pid}."}, status_code=404)
        return JSONResponse(proc)

    @data.post("/processes/{pid}/stop")
    async def _stop(pid: int, body: dict = Body(default={})):
        force = bool((body or {}).get("force"))
        res = await asyncio.to_thread(engine.stop_process, pid, force)
        if res.get("ok"):
            registry.emit("stopped", {"pid": pid, "name": res.get("name"), "force": force})
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    registry.register_router(data, prefix="/api/plugins/process-manager")
