"""Process engine — list, search, inspect and stop OS processes.

Standard library only. Uses psutil when it is installed (richer, cross-platform), else
falls back to ``ps`` (macOS/Linux) or ``tasklist``/``taskkill`` (Windows).
"""

import csv
import getpass
import io
import os
import signal
import subprocess
import time

# Names that are never stopped: killing them logs the user out or crashes the OS.
PROTECTED_NAMES = {
    "launchd",
    "kernel_task",
    "WindowServer",
    "loginwindow",
    "init",
    "systemd",
    "kthreadd",
    "System",
    "System Idle Process",
    "Registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "services.exe",
    "lsass.exe",
    "svchost.exe",
    "dwm.exe",
}

SORT_KEYS = {
    "cpu": (lambda p: p["cpu"], True),
    "memory": (lambda p: p["mem_mb"], True),
    "name": (lambda p: p["name"].lower(), False),
    "pid": (lambda p: p["pid"], False),
    "age": (lambda p: p["elapsed_s"] or 0, True),
}


def _psutil():
    try:
        import psutil  # noqa: PLC0415

        return psutil
    except ImportError:
        return None


def backend() -> str:
    if _psutil():
        return "psutil"
    return "tasklist" if os.name == "nt" else "ps"


def current_user() -> str:
    """The account this agent runs as (by effective uid on POSIX, so ``sudo`` / root is right)."""
    if hasattr(os, "geteuid"):
        try:
            import pwd  # noqa: PLC0415

            return pwd.getpwuid(os.geteuid()).pw_name
        except (ImportError, KeyError):
            pass
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return ""


def current_uid():
    return os.geteuid() if hasattr(os, "geteuid") else None


def cpu_cores() -> int:
    return os.cpu_count() or 1


# agent_access: what the AGENT may do (the operator's view controls are unaffected).
ACCESS_LEVELS = ("off", "read", "stop")
READ_TOOLS = ("process_list", "process_find", "process_info", "process_open_view")
STOP_TOOLS = ("process_stop",)


def resolve_access(value) -> str:
    """Normalize the agent_access setting. Missing → the default ``stop``; anything
    unrecognized fails CLOSED to ``off`` (YAML's bare ``off`` arrives as ``False``)."""
    if value is None or value == "":
        return "stop"
    if value is False:
        return "off"
    level = str(value).strip().lower()
    return level if level in ACCESS_LEVELS else "off"


def tools_for(level: str) -> tuple:
    """The tool names registered at an access level."""
    level = resolve_access(level)
    if level == "stop":
        return READ_TOOLS + STOP_TOOLS
    if level == "read":
        return READ_TOOLS
    return ()


def fmt_duration(secs) -> str:
    if secs is None:
        return ""
    secs = int(secs)
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m"
    return f"{s}s"


def parse_etime(text: str):
    """Parse ps ``etime`` ([[dd-]hh:]mm:ss) to seconds."""
    text = (text or "").strip()
    if not text:
        return None
    days = 0
    if "-" in text:
        d, text = text.split("-", 1)
        days = int(d)
    parts = [int(x) for x in text.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts[-3:]
    return days * 86400 + h * 3600 + m * 60 + s


def _record(pid, ppid, name, user, cpu, mem_pct, mem_mb, elapsed_s, status, command, uid=None):
    return {
        "pid": int(pid),
        "ppid": int(ppid) if ppid is not None else None,
        "name": name or "?",
        "user": user or "",
        "uid": int(uid) if uid is not None else None,
        "cpu": round(float(cpu or 0), 1),
        "mem_pct": round(float(mem_pct or 0), 1),
        "mem_mb": round(float(mem_mb or 0), 1),
        "elapsed_s": elapsed_s,
        "elapsed": fmt_duration(elapsed_s),
        "status": status or "",
        "command": command or "",
    }


def parse_ps(main_out: str, comm_out: str) -> list:
    """Merge ``ps -o pid,ppid,uid,user,pcpu,pmem,rss,etime,stat,args`` with ``ps -o pid,comm``."""
    names = {}
    for line in comm_out.splitlines():
        bits = line.strip().split(None, 1)
        if len(bits) == 2 and bits[0].isdigit():
            names[int(bits[0])] = os.path.basename(bits[1].rstrip("/")) or bits[1]
    procs = []
    for line in main_out.splitlines():
        bits = line.strip().split(None, 9)
        if len(bits) < 9 or not bits[0].isdigit():
            continue
        pid, ppid, uid, user, pcpu, pmem, rss, etime, stat = bits[:9]
        args = bits[9] if len(bits) > 9 else ""
        name = names.get(int(pid)) or os.path.basename(args.split(" ")[0]) or "?"
        try:
            el = parse_etime(etime)
        except ValueError:
            el = None
        procs.append(
            _record(
                pid,
                ppid,
                name,
                user,
                pcpu,
                pmem,
                int(rss) / 1024.0,
                el,
                stat,
                args,
                uid=int(uid) if uid.isdigit() else None,
            )
        )
    return procs


def parse_tasklist(out: str) -> list:
    procs = []
    for row in csv.reader(io.StringIO(out)):
        if len(row) < 5 or not row[1].strip().isdigit():
            continue
        kb = "".join(ch for ch in row[4] if ch.isdigit()) or "0"
        procs.append(_record(row[1], None, row[0], "", 0, 0, int(kb) / 1024.0, None, row[2], row[0]))
    return procs


def _run(args) -> str:
    return subprocess.run(args, capture_output=True, text=True, timeout=15).stdout


def _from_psutil(ps) -> list:
    now = time.time()
    procs = []
    attrs = [
        "pid",
        "ppid",
        "name",
        "username",
        "cpu_percent",
        "memory_percent",
        "memory_info",
        "create_time",
        "status",
        "cmdline",
    ]
    if os.name != "nt":
        attrs.append("uids")
    for p in ps.process_iter(attrs):
        i = p.info
        mi = i.get("memory_info")
        ct = i.get("create_time")
        cmd = " ".join(i.get("cmdline") or []) or (i.get("name") or "")
        user = (i.get("username") or "").split("\\")[-1]
        uids = i.get("uids")
        procs.append(
            _record(
                i["pid"],
                i.get("ppid"),
                i.get("name"),
                user,
                i.get("cpu_percent"),
                i.get("memory_percent"),
                (mi.rss / 1048576.0) if mi else 0,
                (now - ct) if ct else None,
                i.get("status"),
                cmd,
                uid=uids.effective if uids else None,
            )
        )
    return procs


def list_processes() -> list:
    ps = _psutil()
    if ps:
        return _from_psutil(ps)
    if os.name == "nt":
        return parse_tasklist(_run(["tasklist", "/fo", "csv", "/nh"]))
    main = _run(["ps", "-A", "-ww", "-o", "pid=,ppid=,uid=,user=,pcpu=,pmem=,rss=,etime=,stat=,args="])
    comm = _run(["ps", "-A", "-o", "pid=,comm="])
    return parse_ps(main, comm)


def sort_processes(procs, sort_by="cpu"):
    key, rev = SORT_KEYS.get(sort_by, SORT_KEYS["cpu"])
    return sorted(procs, key=key, reverse=rev)


def find_processes(procs, query: str):
    q = (query or "").strip().lower()
    if not q:
        return list(procs)
    return [
        p
        for p in procs
        if q in p["name"].lower() or q in p["command"].lower() or q == str(p["pid"]) or q == p["user"].lower()
    ]


def self_tree(procs, me=None) -> set:
    """PIDs of this agent's process and its ancestors — stopping them would kill the agent."""
    me = me or os.getpid()
    by_pid = {p["pid"]: p for p in procs}
    out, cur = set(), me
    while cur and cur not in out:
        out.add(cur)
        parent = by_pid.get(cur, {}).get("ppid")
        cur = parent if parent and parent > 1 else None
    out.add(os.getppid())
    return out


def protection_reason(proc, guarded: set):
    if proc["pid"] <= 1:
        return "core OS process"
    if proc["pid"] in guarded:
        return "this agent (or the app running it)"
    if proc["name"] in PROTECTED_NAMES:
        return "critical system process"
    return None


def is_owned(proc, user=None, uid=None):
    """True when the agent's own account owns ``proc``; False for another user's; None when
    the platform reports no owner (e.g. plain ``tasklist``). uid wins over the name, which
    ``ps`` may truncate or show numerically."""
    if uid is not None and proc.get("uid") is not None:
        return proc["uid"] == uid
    owner = (proc.get("user") or "").strip().lower()
    if not owner:
        return None
    if user is None:
        return None
    return owner == str(user).strip().lower() or (uid is not None and owner == str(uid))


def annotate(procs, user=None, uid=None) -> list:
    """Mark each row ``protected`` (reason or None), ``owned`` (bool / None) and ``owner_note``
    (e.g. "owned by root" for another user's process). Protection takes precedence."""
    guarded = self_tree(procs)
    user = current_user() if user is None else user
    uid = current_uid() if uid is None else uid
    for p in procs:
        p["protected"] = protection_reason(p, guarded)
        p["owned"] = is_owned(p, user, uid)
        p["owner_note"] = f"owned by {p['user'] or 'another user'}" if p["owned"] is False else None
    return procs


def summarize(procs, cores=None) -> dict:
    """Totals for a set of rows. Per-process CPU is % of ONE core (ps/psutil convention), so
    the machine share is the sum divided by the core count."""
    cores = cores or cpu_cores()
    top_cpu = max(procs, key=lambda p: p["cpu"], default=None)
    top_mem = max(procs, key=lambda p: p["mem_mb"], default=None)
    cpu_sum = sum(p["cpu"] for p in procs)
    return {
        "count": len(procs),
        "cpu_total": round(cpu_sum, 1),
        "cpu_cores": cores,
        "cpu_machine_pct": round(min(100.0, cpu_sum / cores), 1),
        "mem_total_mb": round(sum(p["mem_mb"] for p in procs), 1),
        "top_cpu": {"name": top_cpu["name"], "pid": top_cpu["pid"], "cpu": top_cpu["cpu"]} if top_cpu else None,
        "top_mem": {"name": top_mem["name"], "pid": top_mem["pid"], "mem_mb": top_mem["mem_mb"]} if top_mem else None,
    }


def cpu_label(summary) -> str:
    cores = summary["cpu_cores"]
    return f"{summary['cpu_machine_pct']:.0f}% of {cores} core{'s' if cores != 1 else ''}"


def snapshot(sort_by="cpu", query="", only_mine=False) -> dict:
    procs = annotate(list_processes())
    user = current_user()
    if only_mine:
        procs = [p for p in procs if p["owned"] is not False]
    procs = sort_processes(find_processes(procs, query), sort_by)
    return {"processes": procs, "summary": summarize(procs), "user": user, "backend": backend()}


def get_process(pid: int, procs=None):
    procs = procs if procs is not None else annotate(list_processes())
    proc = next((p for p in procs if p["pid"] == pid), None)
    if proc is None:
        return None
    out = dict(proc)
    out["children"] = [{"pid": c["pid"], "name": c["name"]} for c in procs if c["ppid"] == pid]
    parent = next((p for p in procs if p["pid"] == proc["ppid"]), None)
    out["parent"] = {"pid": parent["pid"], "name": parent["name"]} if parent else None
    return out


def _alive(pid: int) -> bool:
    ps = _psutil()
    if ps:
        return ps.pid_exists(pid)
    if os.name == "nt":
        return str(pid) in _run(["tasklist", "/fi", f"PID eq {pid}", "/fo", "csv", "/nh"])
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_process(pid: int, force: bool = False, wait_s: float = 3.0) -> dict:
    """Ask a process to quit (SIGTERM) or force it (SIGKILL). Refuses protected processes."""
    procs = annotate(list_processes())
    proc = next((p for p in procs if p["pid"] == pid), None)
    if proc is None:
        return {"ok": False, "pid": pid, "message": f"No process with PID {pid}."}
    if proc["protected"]:
        return {
            "ok": False,
            "pid": pid,
            "name": proc["name"],
            "message": f"Refused: {proc['name']} ({pid}) is a {proc['protected']}.",
        }
    if proc["owned"] is False:
        return {
            "ok": False,
            "pid": pid,
            "name": proc["name"],
            "message": f"Refused: {proc['name']} ({pid}) is {proc['owner_note']}, not by this agent's "
            f"account ({current_user() or 'unknown'}).",
        }
    how = "force quit" if force else "quit"
    try:
        if os.name == "nt":
            args = ["taskkill", "/PID", str(pid)] + (["/F"] if force else [])
            r = subprocess.run(args, capture_output=True, text=True, timeout=15)
            if r.returncode != 0:
                raise OSError((r.stderr or r.stdout).strip())
        else:
            os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
    except ProcessLookupError:
        return {
            "ok": True,
            "pid": pid,
            "name": proc["name"],
            "exited": True,
            "message": f"{proc['name']} ({pid}) had already exited.",
        }
    except PermissionError:
        return {
            "ok": False,
            "pid": pid,
            "name": proc["name"],
            "message": f"Permission denied: {proc['name']} ({pid}) belongs to {proc['user'] or 'another user'}.",
        }
    except OSError as exc:
        return {"ok": False, "pid": pid, "name": proc["name"], "message": f"Failed: {exc}"}
    deadline = time.time() + wait_s
    while time.time() < deadline and _alive(pid):
        time.sleep(0.2)
    exited = not _alive(pid)
    if exited:
        msg = f"{proc['name']} ({pid}) stopped."
    elif force:
        msg = f"Sent force quit to {proc['name']} ({pid}); it is still listed."
    else:
        msg = (
            f"Asked {proc['name']} ({pid}) to quit; it is still running. "
            "It may be saving work or ignoring the request; force quit if needed."
        )
    return {"ok": True, "pid": pid, "name": proc["name"], "action": how, "exited": exited, "message": msg}
