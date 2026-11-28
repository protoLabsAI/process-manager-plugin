"""Built-in chat cards for the process tools — the host's core ``table`` / ``keyvalue`` kinds
(designSystem option 2B, v0.3.0). Host-free and standard library only.

Builders turn engine output into small, bounded display props; ``validate`` is a strict local
gate; ``attach`` appends exactly one ``graph.components.encode_component`` payload to a tool's
unchanged text. Built-in kinds need no ``register_component``. The tool text stays the full,
model-facing result: these props only bound what the card shows (and the payload's token
cost). Nothing here claims the host strips the payload from model history.

Every displayed leaf is a string that has been sanitized (controls/newlines/tabs → spaces,
bidi overrides/isolates and zero-width characters removed, whitespace collapsed, lone
surrogates replaced), capped with a middle ellipsis and given U+200B wrap opportunities so no
unbroken run exceeds ``RUN_MAX`` displayed characters. Table rows are shaped to fit a 360px
phone (short ``Mem`` header, a ``LABEL_RUN`` wrap cadence in the Process column, short CPU /
Memory cells); ``tests/js/builtin_table_360.test.mjs`` proves that in headless Chrome against
the host's real pinned CSS. The plugin cannot style the host, so fit comes from shaping only.

The legacy ``process-card`` frame in ``cards.py`` is separate and untouched.
"""

import importlib
import json
import logging
import math
from datetime import datetime, timezone

log = logging.getLogger("protoagent.plugins.process-manager")

TABLE = "table"
KEYVALUE = "keyvalue"
KINDS = (TABLE, KEYVALUE)

COLUMNS = ("Process · PID · user · running", "CPU", "Mem")
MAX_ROWS = 10
MAX_ITEMS = 8
MAX_BYTES = 2048  # serialized UTF-8 props

TITLE_MAX = 120
SOURCE_MAX = 120
CELL_MAX = 120
COLUMN_MAX = 40
LABEL_MAX = 24
VALUE_MAX = 160
COMMAND_MAX = 160
NAME_MAX = 20
USER_MAX = 12
ELAPSED_MAX = 12
STATUS_MAX = 24
NOTE_MAX = 24
QUERY_MAX = 20
RUN_MAX = 16  # longest unbroken run of displayed characters
# Table first-column wrap run: a tighter U+200B cadence so the Process column can shrink and
# leave room for CPU / Memory at a 360px phone width (tests/js/builtin_table_360.test.mjs).
LABEL_RUN = 6
CPU_CELL_CAP = 9999  # table CPU cells above this read ">9999%"
MEM_CELL_TB_CAP = 999  # table Memory cells above this read ">999 TB"
CHILDREN_SHOWN = 3

ZWSP = "​"
ELLIPSIS = "…"
NONE = "none"
PROTECTED = "🔒 protected"

_TABLE_REQUIRED = {"title", "columns", "rows"}
_TABLE_KEYS = _TABLE_REQUIRED | {"source"}
_KEYVALUE_KEYS = {"title", "items"}
_ITEM_KEYS = {"label", "value"}
_SCALES = (1.0, 0.7, 0.5, 0.35, 0.25, 0.15)

# Removed outright: bidi embeddings/overrides/isolates and marks, zero-width characters.
_DROP = frozenset(
    [chr(c) for c in range(0x202A, 0x202F)]  # LRE RLE PDF LRO RLO
    + [chr(c) for c in range(0x2066, 0x206A)]  # LRI RLI FSI PDI
    + ["‎", "‏", "؜"]  # LRM RLM ALM
    + ["​", "‌", "‍", "⁠", "﻿", "᠎"]  # zero-width
)


# ── display text ───────────────────────────────────────────────────────────────────────
def _is_control(ch: str) -> bool:
    o = ord(ch)
    return o < 0x20 or 0x7F <= o <= 0x9F or ch in "  "


def sanitize(value) -> str:
    """A safe single-line display string (never None). Raw tool text is never passed here."""
    if value is None:
        return ""
    s = value if isinstance(value, str) else str(value)
    out = []
    for ch in s:
        if ch in _DROP:
            continue
        if 0xD800 <= ord(ch) <= 0xDFFF:
            out.append("�")  # lone surrogate
        elif _is_control(ch) or ch.isspace():
            out.append(" ")
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def middle(s: str, limit: int) -> str:
    """``s`` bounded to ``limit`` characters, keeping both ends around one ellipsis."""
    if limit <= 0:
        return ""
    if len(s) <= limit:
        return s
    if limit == 1:
        return ELLIPSIS
    keep = limit - 1
    head = (keep + 1) // 2
    tail = keep - head
    return s[:head] + ELLIPSIS + (s[-tail:] if tail else "")


def _break_at(run: str, limit: int = RUN_MAX) -> int:
    """Where to break an over-long run: after the last punctuation in the first ``limit``
    characters (not too near the start), else a hard break at ``limit``."""
    for i in range(limit - 1, 2, -1):
        if not run[i].isalnum():
            return i + 1
    return limit


def wrap(s: str, run: int = RUN_MAX) -> str:
    """Insert U+200B so every space/ZWSP-free run is at most ``run`` (<= ``RUN_MAX``)
    characters."""
    run = max(1, min(run, RUN_MAX))
    words = []
    for word in s.split(" "):
        pieces = []
        while len(word) > run:
            cut = _break_at(word, run)
            pieces.append(word[:cut])
            word = word[cut:]
        pieces.append(word)
        words.append(ZWSP.join(pieces))
    return " ".join(words)


def display(value, limit: int) -> str:
    """sanitize → middle-ellipsis cap (displayed characters) → wrap opportunities."""
    return wrap(middle(sanitize(value), limit))


def _part(value, limit: int) -> str:
    """A sanitized, capped fragment for composing a larger display string (not yet wrapped)."""
    return middle(sanitize(value), limit)


def _cap(limit: int, scale: float) -> int:
    return max(4, int(limit * scale))


# ── numbers ────────────────────────────────────────────────────────────────────────────
def _num(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return 0.0
    value = float(value)
    return value if math.isfinite(value) and value > 0 else 0.0


def _pid(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 1:
        return value
    return None


def pct(value) -> str:
    """Short CPU percentage: ``0%``, ``3.5%``, ``42%``, ``928%``."""
    v = _num(value)
    if v == 0:
        return "0%"
    if v > 99999:
        return ">99999%"
    if v < 10:
        return f"{v:.1f}%"
    return f"{v:.0f}%"


def mem(value) -> str:
    """Compact memory from MB: ``312 MB`` below 1000 MB, then ``1.4 GB`` / ``128 GB``."""
    mb = _num(value)
    if mb < 10:
        return f"{mb:.1f} MB" if mb else "0 MB"
    if mb < 1000:
        return f"{mb:.0f} MB"
    gb = mb / 1024
    if gb > 999999:
        return ">999999 GB"
    return f"{gb:.1f} GB" if gb < 100 else f"{gb:.0f} GB"


def cpu_cell(value) -> str:
    """A table CPU cell: ``pct`` capped at ``>9999%`` so the column stays narrow."""
    v = _num(value)
    if round(v) > CPU_CELL_CAP:
        return f">{CPU_CELL_CAP}%"
    return pct(v)


def mem_cell(value) -> str:
    """A table Memory cell: ``mem`` below 1000 GB, then ``1.2 TB`` / ``128 TB``, capped at
    ``>999 TB`` so the column stays narrow."""
    mb = _num(value)
    if mb / 1024 < 1000:
        return mem(mb)
    tb = mb / 1024 / 1024
    if round(tb) > MEM_CELL_TB_CAP:
        return f">{MEM_CELL_TB_CAP} TB"
    return f"{tb:.1f} TB" if tb < 99.95 else f"{tb:.0f} TB"


def _when(captured_at) -> str:
    if isinstance(captured_at, datetime):
        dt = captured_at
    else:
        try:
            dt = datetime.fromisoformat(captured_at) if isinstance(captured_at, str) else None
        except ValueError:
            dt = None
    dt = dt or datetime.now(timezone.utc)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


# ── validator ──────────────────────────────────────────────────────────────────────────
class _Reject(Exception):
    pass


def _bad_char(ch: str) -> bool:
    if ch == ZWSP or ch == " ":
        return False
    return ch in _DROP or 0xD800 <= ord(ch) <= 0xDFFF or _is_control(ch) or ch.isspace()


def _check_text(value, limit: int, where: str):
    if not isinstance(value, str):
        raise _Reject(f"{where} must be a string")
    if any(_bad_char(ch) for ch in value):
        raise _Reject(f"{where} contains a control, bidi or zero-width character")
    shown = value.replace(ZWSP, "")
    if len(shown) > limit:
        raise _Reject(f"{where} is longer than {limit} characters")
    longest = max((len(run) for run in value.replace(ZWSP, " ").split(" ")), default=0)
    if longest > RUN_MAX:
        raise _Reject(f"{where} has an unbroken run longer than {RUN_MAX} characters")


def props_size(props) -> int:
    """Serialized UTF-8 size of ``props`` (``ensure_ascii=False``, as the host encodes)."""
    return len(json.dumps(props, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _check_keys(obj, required: set, allowed: set, where: str):
    if not isinstance(obj, dict):
        raise _Reject(f"{where} must be an object")
    extra = set(obj) - allowed
    if extra:
        raise _Reject(f"unexpected {where} keys: {', '.join(sorted(map(str, extra)))}")
    missing = required - set(obj)
    if missing:
        raise _Reject(f"missing {where} keys: {', '.join(sorted(missing))}")


def _check_table(props):
    _check_keys(props, _TABLE_REQUIRED, _TABLE_KEYS, "props")
    _check_text(props["title"], TITLE_MAX, "title")
    if "source" in props:
        _check_text(props["source"], SOURCE_MAX, "source")
    cols = props["columns"]
    if not isinstance(cols, list) or len(cols) != len(COLUMNS):
        raise _Reject(f"columns must be a list of exactly {len(COLUMNS)} strings")
    for i, c in enumerate(cols):
        _check_text(c, COLUMN_MAX, f"columns[{i}]")
    rows = props["rows"]
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise _Reject(f"rows must be a list of 1-{MAX_ROWS} rows")
    for i, row in enumerate(rows):
        if not isinstance(row, list) or len(row) != len(COLUMNS):
            raise _Reject(f"rows[{i}] must be a list of exactly {len(COLUMNS)} cells")
        for j, cell in enumerate(row):
            _check_text(cell, CELL_MAX, f"rows[{i}][{j}]")


def _check_keyvalue(props):
    _check_keys(props, _KEYVALUE_KEYS, _KEYVALUE_KEYS, "props")
    _check_text(props["title"], TITLE_MAX, "title")
    items = props["items"]
    if not isinstance(items, list) or not items or len(items) > MAX_ITEMS:
        raise _Reject(f"items must be a list of 1-{MAX_ITEMS} items")
    for i, it in enumerate(items):
        _check_keys(it, _ITEM_KEYS, _ITEM_KEYS, f"items[{i}]")
        _check_text(it["label"], LABEL_MAX, f"items[{i}].label")
        _check_text(it["value"], VALUE_MAX, f"items[{i}].value")


def validate(kind, props):
    """``None`` when ``props`` is a valid bounded payload for ``kind``, else the reason."""
    try:
        if kind == TABLE:
            _check_table(props)
        elif kind == KEYVALUE:
            _check_keyvalue(props)
        else:
            raise _Reject(f"unsupported component kind {kind!r}")
        try:
            size = props_size(props)
        except (TypeError, ValueError, UnicodeError):
            raise _Reject("props must serialize to UTF-8 JSON") from None
        if size > MAX_BYTES:
            raise _Reject(f"props serialize to {size} bytes (max {MAX_BYTES})")
    except _Reject as why:
        return str(why)
    return None


def _fits(kind, props) -> bool:
    return validate(kind, props) is None


# ── shared builders ────────────────────────────────────────────────────────────────────
def _item(label: str, value, scale: float = 1.0, limit: int = VALUE_MAX) -> dict:
    return {"label": display(label, LABEL_MAX), "value": display(value, _cap(limit, scale)) or NONE}


def _named(entry, scale: float, name_max: int = NAME_MAX) -> str:
    """``name (pid)`` fragment for a ``{name, pid}`` reference, or ``none``."""
    if not isinstance(entry, dict):
        return NONE
    name = _part(entry.get("name"), _cap(name_max, scale)) or "?"
    pid = _pid(entry.get("pid"))
    return f"{name} ({pid})" if pid else name


def _top(entry, metric: str, name_max: int) -> str:
    if not isinstance(entry, dict):
        return NONE
    name = _part(entry.get("name"), name_max) or "?"
    value = pct(entry.get("cpu")) if metric == "cpu" else mem(entry.get("mem_mb"))
    return f"{name} {value}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 'es'}"


def _summary(snap):
    procs = [p for p in (snap or {}).get("processes") or [] if isinstance(p, dict)] if isinstance(snap, dict) else []
    s = (snap or {}).get("summary") if isinstance(snap, dict) else None
    s = s if isinstance(s, dict) else {}
    count = s.get("count")
    count = count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else len(procs)
    cores = s.get("cpu_cores")
    cores = cores if isinstance(cores, int) and not isinstance(cores, bool) and cores >= 1 else None
    return procs, s, count, cores


def _cpu_share(s, cores) -> str:
    share = pct(min(100.0, _num(s.get("cpu_machine_pct"))))
    return f"{share} of {cores} core{'s' if cores != 1 else ''}" if cores else share


def _title_with_tops(head: str, s) -> str:
    """``head`` + busiest/largest, shrinking their names until the title fits its cap."""
    for name_max in (NAME_MAX, 14, 10, 6):
        title = (
            f"{head} · busiest {_top(s.get('top_cpu'), 'cpu', name_max)}"
            f" · largest {_top(s.get('top_mem'), 'mem', name_max)}"
        )
        if len(title) <= TITLE_MAX:
            return title
    return middle(title, TITLE_MAX)


def _label(p, scale: float) -> str:
    """``name · PID · user · running`` (+ protection, owner note) for one process row."""
    bits = [_part(p.get("name"), _cap(NAME_MAX, scale)) or "?", str(p["pid"])]
    user = _part(p.get("user"), _cap(USER_MAX, scale))
    bits.append(user or "?")
    bits.append(_part(p.get("elapsed"), ELAPSED_MAX) or "?")
    if p.get("protected"):
        bits.append(PROTECTED)
    note = _part(p.get("owner_note"), _cap(NOTE_MAX, scale))
    if note:
        bits.append(note)
    return " · ".join(bits)


def _row(p, scale: float) -> list:
    """Process label (wrap opportunities every ``LABEL_RUN`` characters, so it shrinks), plus
    short CPU / Memory cells — together they fit a 360px phone without clipping."""
    return [
        wrap(middle(sanitize(_label(p, scale)), CELL_MAX), LABEL_RUN),
        display(cpu_cell(p.get("cpu")), CELL_MAX),
        display(mem_cell(p.get("mem_mb")), CELL_MAX),
    ]


def _limit(limit) -> int:
    if isinstance(limit, bool):
        return MAX_ROWS
    try:
        n = int(limit)
    except (TypeError, ValueError):
        return MAX_ROWS
    return max(0, min(n, MAX_ROWS))


def _fit_keyvalue(build):
    """Build at shrinking string budgets, then without optional detail, until valid."""
    for drop_optional in (False, True):
        for scale in _SCALES:
            props = build(scale, drop_optional)
            if props is not None and _fits(KEYVALUE, props):
                return KEYVALUE, props
    return None


# ── list / find ────────────────────────────────────────────────────────────────────────
def stats_props(snap, sort_by="cpu", captured_at=None):
    """keyvalue stats (CPU, Memory, Busiest, Largest) — used for ``process_list(limit=0)``."""
    _, s, count, cores = _summary(snap)

    def build(scale, _drop):
        return {
            "title": display(
                f"{_plural(count, 'process')} · sorted by {_part(sort_by, 12)} · {_when(captured_at)}", TITLE_MAX
            ),
            "items": [
                _item("CPU", _cpu_share(s, cores), scale),
                _item("Memory", mem(s.get("mem_total_mb")), scale),
                _item("Busiest", _top(s.get("top_cpu"), "cpu", _cap(NAME_MAX, scale)), scale),
                _item("Largest", _top(s.get("top_mem"), "mem", _cap(NAME_MAX, scale)), scale),
            ],
        }

    return _fit_keyvalue(build)


def table_props(snap, sort_by="cpu", limit=MAX_ROWS, query=None, captured_at=None):
    """One core ``table`` for a list/find snapshot, trimmed from the end to fit; ``None`` when
    there is nothing to show."""
    procs, s, count, cores = _summary(snap)
    shown = [p for p in procs if _pid(p.get("pid"))][: _limit(limit)]
    if not shown:
        return None
    when = _when(captured_at)
    sort = _part(sort_by, 12) or "cpu"
    match = f" · matching {_part(query, QUERY_MAX)}" if sanitize(query) else ""
    head = f"{_plural(count, 'process')} · CPU {_cpu_share(s, cores)} · {mem(s.get('mem_total_mb'))}"
    title = display(_title_with_tops(head, s), TITLE_MAX)
    sampled = max(count, len(procs))
    for scale in _SCALES:
        rows = [_row(p, scale) for p in shown]
        while rows:
            source = f"Showing {len(rows)} of {sampled} sampled · sorted by {sort}{match} · {when}"
            props = {
                "title": title,
                "columns": list(COLUMNS),
                "rows": rows,
                "source": display(source, SOURCE_MAX),
            }
            if _fits(TABLE, props):
                return TABLE, props
            rows = rows[:-1]
    return None


def list_props(snap, sort_by="cpu", limit=MAX_ROWS, captured_at=None):
    """``process_list``: a table, or stats keyvalue when ``limit`` is 0 / nothing to list."""
    if _limit(limit) == 0:
        return stats_props(snap, sort_by, captured_at)
    return table_props(snap, sort_by, limit, captured_at=captured_at) or stats_props(snap, sort_by, captured_at)


def find_props(snap, query, limit=MAX_ROWS, captured_at=None):
    """``process_find``: a table of matches; no card (``None``) for zero matches."""
    procs, _, _, _ = _summary(snap)
    if not procs:
        return None
    if _limit(limit) == 0:
        return stats_props(snap, "cpu", captured_at)
    return table_props(snap, "cpu", limit, query=query, captured_at=captured_at)


# ── info ───────────────────────────────────────────────────────────────────────────────
def _children(children, scale: float) -> str:
    kids = [c for c in children if isinstance(c, dict)] if isinstance(children, list) else []
    if not kids:
        return NONE
    shown = ", ".join(_named(c, scale) for c in kids[:CHILDREN_SHOWN])
    return f"{shown} · {len(kids)} total"


def _owner(p, scale: float) -> str:
    user = _part(p.get("user"), _cap(USER_MAX, scale)) or "unknown"
    if p.get("owned") is True:
        return f"{user} (this agent's account)"
    if p.get("owned") is False:
        return f"{user} (another account)"
    return user


def info_props(proc):
    """keyvalue detail for ``process_info``: exactly the 8 approved items."""
    if not isinstance(proc, dict) or not _pid(proc.get("pid")):
        return None
    p = proc

    def build(scale, _drop):
        name = _part(p.get("name"), _cap(NAME_MAX, scale)) or "?"
        protected = p.get("protected")
        return {
            "title": display(f"{name} · PID {p['pid']}", TITLE_MAX),
            "items": [
                _item("Command", _part(p.get("command"), _cap(COMMAND_MAX, scale)), scale, COMMAND_MAX),
                _item("Owner", _owner(p, scale), scale),
                _item("Status", _part(p.get("status"), STATUS_MAX), scale),
                _item("CPU · memory", f"{pct(p.get('cpu'))} · {mem(p.get('mem_mb'))}", scale),
                _item("Running for", _part(p.get("elapsed"), ELAPSED_MAX), scale),
                _item("Parent", _named(p.get("parent"), scale), scale),
                _item("Children", _children(p.get("children"), scale), scale),
                _item(
                    "Protection",
                    f"{PROTECTED} · {_part(protected, _cap(VALUE_MAX, scale))}" if protected else "not protected",
                    scale,
                ),
            ],
        }

    return _fit_keyvalue(build)


# ── stop ───────────────────────────────────────────────────────────────────────────────
def _stop_outcome(res, force):
    """(title word, Result, How or None, detail label) for an ``engine.stop_process`` result."""
    message = res.get("message") if isinstance(res.get("message"), str) else ""
    action = res.get("action")
    if res.get("ok") is not True:
        if message.startswith("Refused"):
            return "Refused", "Refused — not stopped", None, "Why"
        attempted = "name" in res and not message.startswith("No process")
        how = ("Force quit" if force else "Quit") if attempted and force is not None else None
        return "Not stopped", "Not stopped", how, "Detail"
    how = {"quit": "Quit", "force quit": "Force quit"}.get(action)
    if res.get("exited") is True:
        if action == "force quit":
            return "Force-quit", "Force-quit — exited", how, "Detail"
        if action == "quit":
            return "Stopped", "Stopped — exited", how, "Detail"
        return "Already exited", "Already exited", how, "Detail"
    return "Still running", "Signal sent — still running", how, "Detail"


def stop_props(res, pid, force=None):
    """keyvalue for ``process_stop``: Result, How (omitted when refused), Why/Detail."""
    res = res if isinstance(res, dict) else {}
    pid = _pid(pid) or _pid(res.get("pid"))
    if not pid:
        return None
    word, result, how, detail_label = _stop_outcome(res, force)

    def build(scale, drop_optional):
        name = _part(res.get("name"), _cap(NAME_MAX, scale))
        who = f"{name} · PID {pid}" if name else f"PID {pid}"
        items = [_item("Result", result, scale)]
        if how:
            items.append(_item("How", how, scale))
        if not drop_optional and sanitize(res.get("message")):
            items.append(_item(detail_label, res.get("message"), scale))
        return {"title": display(f"{word} · {who}", _cap(TITLE_MAX, max(scale, 0.5))), "items": items}

    return _fit_keyvalue(build)


# ── emission ───────────────────────────────────────────────────────────────────────────
def _encoder():
    try:
        mod = importlib.import_module("graph.components")  # host-only, lazy
    except Exception:  # noqa: BLE001 — missing or broken host module → text only
        return None
    fn = getattr(mod, "encode_component", None)
    return fn if callable(fn) else None


def attach(text, build, *args, **kwargs):
    """``text`` + exactly one encoded built-in card from ``build(*args, **kwargs)`` (which
    returns ``(kind, props)`` or ``None``), or exactly ``text`` when the encoder is missing,
    there is no card, or building/validation/encoding fails. Never raises."""
    try:
        encode = _encoder()
        if encode is None:
            return text
        card = build(*args, **kwargs)
        if card is None:
            return text
        kind, props = card
        why = validate(kind, props)
        if why is not None:
            log.warning("[process-manager] built-in card rejected: %s", why)
            return text
        payload = encode(kind, props)
    except Exception as exc:  # noqa: BLE001 — a card bug must never fail the tool
        log.warning("[process-manager] built-in card skipped: %s", exc)
        return text
    if not isinstance(text, str) or not isinstance(payload, str) or not payload:
        return text
    return text + payload
