"""process-card — the approved chat card frame (ADR 0118 D5) for the process tools.

One plugin-owned component kind, ``process-card``, rendered by ``views/component.html``.
This module is host-free: builders turn engine output into bounded props, ``validate`` is the
strict props gate the host runs, ``register`` wires the kind (guarded for older hosts) and
``attach`` appends one encoded payload to a tool's unchanged text. Props never carry a
command line — the frame reads that once through the gated ``card/<pid>`` route.
"""

import importlib
import json
import logging
import math
from datetime import datetime, timezone

log = logging.getLogger("protoagent.plugins.process-manager")

KIND = "process-card"
FRAME = "component.html"
READS = ("card/*",)
VERSION = 1

MAX_BYTES = 4096  # serialized UTF-8 props
MAX_ROWS = 10
MAX_CHILDREN = 10
MAX_COMMAND = 2000  # gated card/<pid> read only — never in props

MODES = ("list", "find", "detail", "stop")
SORTS = ("cpu", "memory", "name", "pid", "age")
ACTIONS = ("quit", "force quit")

CAPTURED_MAX = 32
QUERY_MAX = 64
NAME_MAX = 64
USER_MAX = 32
ELAPSED_MAX = 16
STATUS_MAX = 24
PROTECTED_MAX = 64
OWNER_NOTE_MAX = 48
MESSAGE_MAX = 240

_COMMON = {"v", "mode", "captured_at"}
_LIST_KEYS = _COMMON | {"sort", "summary", "rows", "total"}
_FIND_KEYS = _LIST_KEYS | {"query"}
_SUMMARY_KEYS = {"count", "cpu_machine_pct", "cpu_cores", "mem_total_mb", "top_cpu", "top_mem"}
_TOP_CPU_KEYS = {"name", "pid", "cpu"}
_TOP_MEM_KEYS = {"name", "pid", "mem_mb"}
_ROW_KEYS = {"name", "pid", "user", "cpu", "mem_mb", "elapsed", "protected", "owner_note"}
_DETAIL_KEYS = _COMMON | {
    "pid",
    "name",
    "user",
    "status",
    "cpu",
    "mem_mb",
    "elapsed",
    "protected",
    "owner_note",
    "parent",
    "children",
    "children_total",
}
_REF_KEYS = {"pid", "name"}
_STOP_KEYS = _COMMON | {"pid", "name", "ok", "exited", "action", "message"}


# ── validator ──────────────────────────────────────────────────────────────────────────
class _Reject(Exception):
    pass


def _keys(obj, allowed, where):
    if not isinstance(obj, dict):
        raise _Reject(f"{where} must be an object")
    extra = set(obj) - allowed
    if extra:
        raise _Reject(f"unexpected {where} keys: {', '.join(sorted(map(str, extra)))}")
    missing = allowed - set(obj)
    if missing:
        raise _Reject(f"missing {where} keys: {', '.join(sorted(missing))}")


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _metric(v, where):
    if not _is_num(v) or v < 0:
        raise _Reject(f"{where} must be a finite nonnegative number")


def _count(v, where):
    if not _is_int(v) or v < 0:
        raise _Reject(f"{where} must be a nonnegative integer")


def _pid(v, where):
    if not _is_int(v) or v < 1:
        raise _Reject(f"{where} must be a positive integer")


def _text(v, limit, where, *, nullable=False):
    if v is None and nullable:
        return
    if not isinstance(v, str) or len(v) > limit:
        raise _Reject(f"{where} must be a string of at most {limit} characters")


def _check_captured(v):
    _text(v, CAPTURED_MAX, "captured_at")
    try:
        datetime.fromisoformat(v)
    except ValueError:
        raise _Reject("captured_at must be an ISO-8601 timestamp") from None


def _check_ref(v, where):
    _keys(v, _REF_KEYS, where)
    _pid(v["pid"], f"{where}.pid")
    _text(v["name"], NAME_MAX, f"{where}.name")


def _check_summary(s):
    _keys(s, _SUMMARY_KEYS, "summary")
    _count(s["count"], "summary.count")
    _metric(s["cpu_machine_pct"], "summary.cpu_machine_pct")
    if s["cpu_machine_pct"] > 100:
        raise _Reject("summary.cpu_machine_pct must be at most 100")
    if not _is_int(s["cpu_cores"]) or s["cpu_cores"] < 1:
        raise _Reject("summary.cpu_cores must be an integer >= 1")
    _metric(s["mem_total_mb"], "summary.mem_total_mb")
    if s["top_cpu"] is not None:
        _keys(s["top_cpu"], _TOP_CPU_KEYS, "summary.top_cpu")
        _text(s["top_cpu"]["name"], NAME_MAX, "summary.top_cpu.name")
        _pid(s["top_cpu"]["pid"], "summary.top_cpu.pid")
        _metric(s["top_cpu"]["cpu"], "summary.top_cpu.cpu")
    if s["top_mem"] is not None:
        _keys(s["top_mem"], _TOP_MEM_KEYS, "summary.top_mem")
        _text(s["top_mem"]["name"], NAME_MAX, "summary.top_mem.name")
        _pid(s["top_mem"]["pid"], "summary.top_mem.pid")
        _metric(s["top_mem"]["mem_mb"], "summary.top_mem.mem_mb")


def _check_row(r, i):
    where = f"rows[{i}]"
    _keys(r, _ROW_KEYS, where)
    _text(r["name"], NAME_MAX, f"{where}.name")
    _pid(r["pid"], f"{where}.pid")
    _text(r["user"], USER_MAX, f"{where}.user")
    _metric(r["cpu"], f"{where}.cpu")
    _metric(r["mem_mb"], f"{where}.mem_mb")
    _text(r["elapsed"], ELAPSED_MAX, f"{where}.elapsed")
    _text(r["protected"], PROTECTED_MAX, f"{where}.protected", nullable=True)
    _text(r["owner_note"], OWNER_NOTE_MAX, f"{where}.owner_note", nullable=True)


def _check_table(p):
    if p["sort"] not in SORTS:
        raise _Reject(f"sort must be one of {', '.join(SORTS)}")
    if p["mode"] == "find":
        _text(p["query"], QUERY_MAX, "query")
    _check_summary(p["summary"])
    rows = p["rows"]
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise _Reject(f"rows must be a list of at most {MAX_ROWS}")
    for i, r in enumerate(rows):
        _check_row(r, i)
    _count(p["total"], "total")
    if p["total"] < len(rows):
        raise _Reject("total must be at least the number of rows")


def _check_detail(p):
    _pid(p["pid"], "pid")
    _text(p["name"], NAME_MAX, "name")
    _text(p["user"], USER_MAX, "user")
    _text(p["status"], STATUS_MAX, "status")
    _metric(p["cpu"], "cpu")
    _metric(p["mem_mb"], "mem_mb")
    _text(p["elapsed"], ELAPSED_MAX, "elapsed")
    _text(p["protected"], PROTECTED_MAX, "protected", nullable=True)
    _text(p["owner_note"], OWNER_NOTE_MAX, "owner_note", nullable=True)
    if p["parent"] is not None:
        _check_ref(p["parent"], "parent")
    kids = p["children"]
    if not isinstance(kids, list) or len(kids) > MAX_CHILDREN:
        raise _Reject(f"children must be a list of at most {MAX_CHILDREN}")
    for i, c in enumerate(kids):
        _check_ref(c, f"children[{i}]")
    _count(p["children_total"], "children_total")
    if p["children_total"] < len(kids):
        raise _Reject("children_total must be at least the number of children")


def _check_stop(p):
    _pid(p["pid"], "pid")
    _text(p["name"], NAME_MAX, "name")
    if not isinstance(p["ok"], bool):
        raise _Reject("ok must be a boolean")
    if p["exited"] is not None and not isinstance(p["exited"], bool):
        raise _Reject("exited must be a boolean or null")
    if p["action"] is not None and p["action"] not in ACTIONS:
        raise _Reject("action must be quit, force quit or null")
    _text(p["message"], MESSAGE_MAX, "message")


def _size(props) -> int:
    return len(json.dumps(props, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def validate(props):
    """``None`` when ``props`` is a valid process-card payload, else the reason it is not."""
    try:
        if not isinstance(props, dict):
            raise _Reject("props must be an object")
        mode = props.get("mode")
        if mode not in MODES:
            raise _Reject(f"mode must be one of {', '.join(MODES)}")
        allowed = {"list": _LIST_KEYS, "find": _FIND_KEYS, "detail": _DETAIL_KEYS, "stop": _STOP_KEYS}[mode]
        _keys(props, allowed, "props")
        if not _is_int(props["v"]) or props["v"] != VERSION:
            raise _Reject(f"v must be {VERSION}")
        _check_captured(props["captured_at"])
        if mode in ("list", "find"):
            _check_table(props)
        elif mode == "detail":
            _check_detail(props)
        else:
            _check_stop(props)
        try:
            size = _size(props)
        except (TypeError, ValueError, UnicodeError):
            raise _Reject("props must serialize to UTF-8 JSON") from None
        if size > MAX_BYTES:
            raise _Reject(f"props serialize to {size} bytes (max {MAX_BYTES})")
    except _Reject as why:
        return str(why)
    return None


# ── builders ───────────────────────────────────────────────────────────────────────────
def _clip(value, limit) -> str:
    """A UTF-8-safe string of at most ``limit`` characters (ellipsized when cut)."""
    s = value if isinstance(value, str) else ("" if value is None else str(value))
    s = s.encode("utf-8", "replace").decode("utf-8")  # lone surrogates → "?"
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _opt(value, limit):
    return None if value in (None, "") else _clip(value, limit)


def _num(value) -> float:
    return float(value) if _is_num(value) and value > 0 else 0.0


def _ok_pid(value) -> bool:
    return _is_int(value) and value >= 1


def _ref(proc):
    if not isinstance(proc, dict) or not _ok_pid(proc.get("pid")):
        return None
    return {"pid": proc["pid"], "name": _clip(proc.get("name"), NAME_MAX)}


def captured_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _base(mode, captured_at):
    cap = captured_at if isinstance(captured_at, str) and len(captured_at) <= CAPTURED_MAX else None
    try:
        datetime.fromisoformat(cap or "")
    except ValueError:
        cap = captured_now()
    return {"v": VERSION, "mode": mode, "captured_at": cap}


def _row(p):
    return {
        "name": _clip(p.get("name"), NAME_MAX),
        "pid": p["pid"],
        "user": _clip(p.get("user"), USER_MAX),
        "cpu": _num(p.get("cpu")),
        "mem_mb": _num(p.get("mem_mb")),
        "elapsed": _clip(p.get("elapsed"), ELAPSED_MAX),
        "protected": _opt(p.get("protected"), PROTECTED_MAX),
        "owner_note": _opt(p.get("owner_note"), OWNER_NOTE_MAX),
    }


def _summary(summary, procs):
    s = summary if isinstance(summary, dict) else {}
    valid = [p for p in procs if isinstance(p, dict) and _ok_pid(p.get("pid"))]
    top_cpu = max(valid, key=lambda p: _num(p.get("cpu")), default=None)
    top_mem = max(valid, key=lambda p: _num(p.get("mem_mb")), default=None)
    cores = s.get("cpu_cores")
    count = s.get("count")
    return {
        "count": count if _is_int(count) and count >= 0 else len(procs),
        "cpu_machine_pct": min(100.0, _num(s.get("cpu_machine_pct"))),
        "cpu_cores": cores if _is_int(cores) and cores >= 1 else 1,
        "mem_total_mb": _num(s.get("mem_total_mb")),
        "top_cpu": (
            {"name": _clip(top_cpu.get("name"), NAME_MAX), "pid": top_cpu["pid"], "cpu": _num(top_cpu.get("cpu"))}
            if top_cpu
            else None
        ),
        "top_mem": (
            {
                "name": _clip(top_mem.get("name"), NAME_MAX),
                "pid": top_mem["pid"],
                "mem_mb": _num(top_mem.get("mem_mb")),
            }
            if top_mem
            else None
        ),
    }


def _fit(props, key):
    """Drop trailing ``props[key]`` items until the payload fits ``MAX_BYTES``."""
    while props[key] and _size(props) > MAX_BYTES:
        props[key].pop()
    return props


def _row_cap(limit) -> int:
    n = limit if _is_int(limit) else MAX_ROWS
    return max(0, min(n, MAX_ROWS))


def table_props(mode, snap, sort_by="cpu", limit=MAX_ROWS, query="", captured_at=None) -> dict:
    """list/find props from an ``engine.snapshot`` result (stats from the filtered set)."""
    procs = [p for p in (snap or {}).get("processes") or [] if isinstance(p, dict)]
    props = _base(mode, captured_at)
    props["sort"] = sort_by if sort_by in SORTS else "cpu"
    if mode == "find":
        props["query"] = _clip(query, QUERY_MAX)
    props["summary"] = _summary((snap or {}).get("summary"), procs)
    rows = [_row(p) for p in procs if _ok_pid(p.get("pid"))][: _row_cap(limit)]
    props["rows"] = rows
    props["total"] = max(len(procs), props["summary"]["count"], len(rows))
    return _fit(props, "rows")


def list_props(snap, sort_by="cpu", limit=MAX_ROWS, captured_at=None) -> dict:
    return table_props("list", snap, sort_by, limit, captured_at=captured_at)


def find_props(snap, query, limit=MAX_ROWS, captured_at=None) -> dict:
    return table_props("find", snap, "cpu", limit, query=query, captured_at=captured_at)


def detail_props(proc, captured_at=None):
    """detail props from an ``engine.get_process`` result (no command line); None if unusable."""
    if not isinstance(proc, dict) or not _ok_pid(proc.get("pid")):
        return None
    kids_all = [c for c in proc.get("children") or [] if isinstance(c, dict) and _ok_pid(c.get("pid"))]
    props = _base("detail", captured_at)
    props.update(
        {
            "pid": proc["pid"],
            "name": _clip(proc.get("name"), NAME_MAX),
            "user": _clip(proc.get("user"), USER_MAX),
            "status": _clip(proc.get("status"), STATUS_MAX),
            "cpu": _num(proc.get("cpu")),
            "mem_mb": _num(proc.get("mem_mb")),
            "elapsed": _clip(proc.get("elapsed"), ELAPSED_MAX),
            "protected": _opt(proc.get("protected"), PROTECTED_MAX),
            "owner_note": _opt(proc.get("owner_note"), OWNER_NOTE_MAX),
            "parent": _ref(proc.get("parent")),
            "children": [_ref(c) for c in kids_all[:MAX_CHILDREN]],
            "children_total": len(kids_all),
        }
    )
    return _fit(props, "children")


def stop_props(res, pid, captured_at=None):
    """stop props from an ``engine.stop_process`` result; None for a non-positive PID."""
    res = res if isinstance(res, dict) else {}
    if not _ok_pid(pid):
        return None
    exited = res.get("exited")
    action = res.get("action")
    props = _base("stop", captured_at)
    props.update(
        {
            "pid": pid,
            "name": _clip(res.get("name"), NAME_MAX),
            "ok": res.get("ok") is True,
            "exited": exited if isinstance(exited, bool) else None,
            "action": action if action in ACTIONS else None,
            "message": _clip(res.get("message"), MESSAGE_MAX),
        }
    )
    return props


def card_detail(proc) -> dict:
    """Body of the gated ``GET card/<pid>`` read: bounded detail incl. the command line."""
    command = proc.get("command")
    command = command if isinstance(command, str) else ""
    kids = [c for c in proc.get("children") or [] if isinstance(c, dict)]
    parent = proc.get("parent")
    return {
        "pid": proc.get("pid"),
        "name": _clip(proc.get("name"), 200),
        "status": _clip(proc.get("status"), STATUS_MAX),
        "alive": True,
        "user": _clip(proc.get("user"), 100),
        "parent": (
            {"pid": parent.get("pid"), "name": _clip(parent.get("name"), 200)} if isinstance(parent, dict) else None
        ),
        "children": [{"pid": c.get("pid"), "name": _clip(c.get("name"), 200)} for c in kids[:MAX_CHILDREN]],
        "children_total": len(kids),
        "protected": proc.get("protected"),
        "owned": proc.get("owned"),
        "owner_note": proc.get("owner_note"),
        "cpu": proc.get("cpu"),
        "mem_mb": proc.get("mem_mb"),
        "mem_pct": proc.get("mem_pct"),
        "elapsed": proc.get("elapsed"),
        "command": _clip(command, MAX_COMMAND),
        "command_truncated": len(command) > MAX_COMMAND,
    }


# ── registration + emission ────────────────────────────────────────────────────────────
def register(registry) -> bool:
    """Register the process-card kind; True only when the host accepted it.

    Hosts without ``register_component``, or predating ``frame=``/``reads=`` (TypeError), or
    refusing the frame leave the tools text-only."""
    reg = getattr(registry, "register_component", None)
    if not callable(reg):
        return False
    try:
        reg(KIND, validate, frame=FRAME, reads=list(READS))
    except (TypeError, ValueError) as exc:
        log.warning("[process-manager] process-card not registered (%s) — tools stay text-only", exc)
        return False
    components = getattr(registry, "components", None)
    if isinstance(components, dict):
        return components.get(KIND) is validate
    return True


def _encoder():
    try:
        gc = importlib.import_module("graph.components")  # host-only, lazy
    except ImportError:
        return None
    fn = getattr(gc, "encode_component", None)
    return fn if callable(fn) else None


def attach(enabled: bool, text: str, build, *args, **kwargs) -> str:
    """``text`` + one encoded process-card payload, or exactly ``text`` when the card is off,
    the encoder is missing, or the built props do not validate. Never raises."""
    if not enabled:
        return text
    try:
        encode = _encoder()
        if encode is None:
            return text
        props = build(*args, **kwargs)
        if props is None:
            return text
        why = validate(props)
        if why is not None:
            log.warning("[process-manager] process-card props rejected: %s", why)
            return text
        payload = encode(KIND, props)
    except Exception as exc:  # noqa: BLE001 — a card bug must never fail the tool
        log.warning("[process-manager] process-card skipped: %s", exc)
        return text
    return text + payload if isinstance(payload, str) else text
