"""Built-in table/keyvalue chat cards (designSystem option 2B) — builders, sanitizing, the
strict local validator and emission. Host-free: the encoder is a local stub (sentinel + JSON)
installed per test, never the core implementation.
"""

import copy
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SENT = "\x1e[stub-component]"
ZWSP = "​"
WHEN = "2026-11-28T14:05:09+00:00"
HOSTILE = (
    "<script>alert('x')</script>‮⁦evil⁩\x00\x1b[31m\n\t\u0085​‍﻿"
    "\ud800" + "A" * 300 + "/usr/local/very/long/path/to/some/binary" + "𝕏" * 200 + "\udfff"
)
BAD_CHARS = set("\x00\x1b\n\t\x85‮⁦⁩‍﻿𐏿")


@pytest.fixture
def bc(plugin):
    return importlib.import_module(plugin.__name__ + ".builtin_cards")


@pytest.fixture
def encoder(monkeypatch):
    """Install a stub ``graph.components.encode_component``; returns the list of calls."""
    calls = []
    mod = types.ModuleType("graph.components")

    def encode_component(component, props):
        calls.append((component, props))
        return SENT + json.dumps({"component": component, "props": props}, ensure_ascii=False)

    mod.encode_component = encode_component
    monkeypatch.setitem(sys.modules, "graph.components", mod)
    return calls


def _proc(pid, name=None, user="alice", cpu=1.0, mem_mb=100.0, **kw):
    p = {
        "pid": pid,
        "ppid": 1,
        "name": name or f"p{pid}",
        "user": user,
        "cpu": cpu,
        "mem_mb": mem_mb,
        "elapsed": "1h 02m",
        "status": "S",
        "command": f"/bin/p{pid} --flag",
        "protected": None,
        "owned": True,
        "owner_note": None,
    }
    p.update(kw)
    return p


def _snap(procs, cores=16):
    cpu = sum(p["cpu"] for p in procs)
    top_cpu = max(procs, key=lambda p: p["cpu"], default=None)
    top_mem = max(procs, key=lambda p: p["mem_mb"], default=None)
    return {
        "processes": procs,
        "summary": {
            "count": len(procs),
            "cpu_total": cpu,
            "cpu_cores": cores,
            "cpu_machine_pct": min(100.0, cpu / cores),
            "mem_total_mb": sum(p["mem_mb"] for p in procs),
            "top_cpu": {"name": top_cpu["name"], "pid": top_cpu["pid"], "cpu": top_cpu["cpu"]} if top_cpu else None,
            "top_mem": {"name": top_mem["name"], "pid": top_mem["pid"], "mem_mb": top_mem["mem_mb"]}
            if top_mem
            else None,
        },
        "user": "alice",
        "backend": "ps",
    }


def _strings(obj):
    """Every leaf the renderer displays (all props leaves)."""
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)
    else:
        yield obj


def _assert_bounded(bc, kind, props):
    assert bc.validate(kind, props) is None
    assert bc.props_size(props) <= 2048
    for s in _strings(props):
        assert isinstance(s, str)
        assert not (set(s) & BAD_CHARS), repr(s)
        assert max(len(run) for run in s.replace(ZWSP, " ").split(" ")) <= 16, repr(s)
    if kind == "table":
        assert 1 <= len(props["rows"]) <= 10
        assert all(len(r) == 3 for r in props["rows"])
        assert len(props["title"].replace(ZWSP, "")) <= 120
        assert len(props["source"].replace(ZWSP, "")) <= 120
    else:
        assert 1 <= len(props["items"]) <= 8


def _plain(s):
    return s.replace(ZWSP, "")


def _items(props):
    return {_plain(it["label"]): _plain(it["value"]) for it in props["items"]}


# ── display helpers ────────────────────────────────────────────────────────────────────
def test_sanitize_strips_controls_bidi_zero_width_and_surrogates(bc):
    s = bc.sanitize("a\tb\nc\x00d\x85e‮f⁧g​h‍i﻿j\ud800k   l")
    assert s == "a b c d efghij�k l"
    assert bc.sanitize(None) == "" and bc.sanitize(42) == "42"
    s.encode("utf-8")  # no lone surrogate survives


def test_middle_ellipsis_keeps_both_ends(bc):
    assert bc.middle("abcdefghij", 5) == "ab…ij"
    assert bc.middle("short", 10) == "short"
    assert len(bc.middle("x" * 500, 160)) == 160


def test_wrap_prefers_punctuation_and_bounds_runs(bc):
    out = bc.wrap("/usr/local/bin/somethinglong")
    assert out.replace(ZWSP, "") == "/usr/local/bin/somethinglong"
    assert out.split(ZWSP)[0] == "/usr/local/bin/"
    assert bc.wrap("a" * 40).split(ZWSP) == ["a" * 16, "a" * 16, "a" * 8]
    assert bc.wrap("short words stay") == "short words stay"


def test_number_formats(bc):
    assert [bc.pct(v) for v in (0, 0.42, 3.5, 42.4, 928.0, -1, None, float("nan"))] == [
        "0%",
        "0.4%",
        "3.5%",
        "42%",
        "928%",
        "0%",
        "0%",
        "0%",
    ]
    assert bc.mem(312.4) == "312 MB" and bc.mem(999) == "999 MB"
    assert bc.mem(1000) == "1.0 GB" and bc.mem(9000) == "8.8 GB" and bc.mem(200_000) == "195 GB"
    assert bc.mem(None) == "0 MB" and bc.mem(float("inf")) == "0 MB"


def test_table_cells_stay_short_for_a_360px_phone(bc):
    assert [bc.cpu_cell(v) for v in (0, 3.5, 42.4, 1234.5, 9999.4, 9999.6, 123456.0, None)] == [
        "0%",
        "3.5%",
        "42%",
        "1234%",
        "9999%",
        ">9999%",
        ">9999%",
        "0%",
    ]
    tb = 1024 * 1024
    assert [bc.mem_cell(v) for v in (0, 999, 12.3 * 1024, 999 * 1024, 1000 * 1024, 12.3 * tb, 250 * tb)] == [
        "0 MB",
        "999 MB",
        "12.3 GB",
        "999 GB",
        "1.0 TB",
        "12.3 TB",
        "250 TB",
    ]
    assert bc.mem_cell(1000 * tb) == ">999 TB" and bc.mem_cell(float("inf")) == "0 MB"
    # Below 1000 GB the cell is exactly the shared ``mem`` format.
    assert all(bc.mem_cell(v) == bc.mem(v) for v in (1, 312.4, 9000, 200_000, 1023 * 999))


def test_wrap_run_parameter_and_default(bc):
    assert bc.wrap("a" * 40) == bc.wrap("a" * 40, bc.RUN_MAX)  # default cadence unchanged
    assert bc.wrap("a" * 14, 6).split(ZWSP) == ["a" * 6, "a" * 6, "aa"]
    assert bc.wrap("com.apple.WebKit", 6).split(ZWSP)[0] == "com."
    assert bc.wrap("a" * 40, 99) == bc.wrap("a" * 40)  # never looser than RUN_MAX


def test_table_label_shrinks_and_hostile_rows_all_fit(bc):
    procs = [
        _proc(
            4194304 - i,
            "W" * 60,
            user="W" * 40,
            elapsed="W" * 30,
            cpu=123456.0,
            mem_mb=9999999999.0,
            protected="core OS process" if i % 2 else None,
            owner_note="W" * 40 if i % 3 else None,
        )
        for i in range(10)
    ]
    kind, props = bc.list_props(_snap(procs), "cpu", 10, captured_at=WHEN)
    _assert_bounded(bc, kind, props)
    assert len(props["rows"]) == 10  # all ten rows survive the 2048-byte cap
    for label, cpu, memory in props["rows"]:
        assert max(len(run) for run in label.replace(ZWSP, " ").split(" ")) <= bc.LABEL_RUN
        assert cpu == ">9999%" and memory == ">999 TB"
    assert props["columns"] == list(bc.COLUMNS)


# ── list / find tables ─────────────────────────────────────────────────────────────────
def test_list_table_columns_rows_title_and_source(bc):
    procs = [
        _proc(4242, "hog", cpu=928.0, mem_mb=300.0),
        _proc(4243, "bigmem", cpu=1.0, mem_mb=9000.0),
        _proc(1, "launchd", user="root", protected="core OS process", owned=False, owner_note="owned by root"),
    ] + [_proc(5000 + i) for i in range(20)]
    kind, props = bc.list_props(_snap(procs), "cpu", 25, captured_at=WHEN)
    assert kind == "table"
    _assert_bounded(bc, kind, props)
    assert props["columns"] == ["Process · PID · user · running", "CPU", "Mem"]
    assert len(props["rows"]) == 10
    assert [_plain(c) for c in props["rows"][0]] == ["hog · 4242 · alice · 1h 02m", "928%", "300 MB"]
    assert [_plain(c) for c in props["rows"][1]][2] == "8.8 GB"
    assert _plain(props["rows"][2][0]) == "launchd · 1 · root · 1h 02m · 🔒 protected · owned by root"
    title = _plain(props["title"])
    assert title.startswith("23 processes · CPU 59% of 16 cores · ")
    assert "busiest hog 928%" in title and "largest bigmem 8.8 GB" in title
    assert _plain(props["source"]) == "Showing 10 of 23 sampled · sorted by cpu · 2026-11-28 14:05:09 UTC"


def test_list_respects_smaller_limit(bc):
    kind, props = bc.list_props(_snap([_proc(i + 2) for i in range(5)]), "memory", 2, captured_at=WHEN)
    assert kind == "table" and len(props["rows"]) == 2
    assert "sorted by memory" in _plain(props["source"])


def test_list_limit_zero_is_stats_keyvalue(bc):
    snap = _snap([_proc(10, "hog", cpu=50.0), _proc(11, "big", mem_mb=2048.0)])
    kind, props = bc.list_props(snap, "cpu", 0, captured_at=WHEN)
    assert kind == "keyvalue"
    _assert_bounded(bc, kind, props)
    items = _items(props)
    assert list(items) == ["CPU", "Memory", "Busiest", "Largest"]
    assert items["Busiest"] == "hog 50%" and items["Largest"] == "big 2.0 GB"
    assert _plain(props["title"]).startswith("2 processes")


def test_empty_list_falls_back_to_stats(bc):
    kind, props = bc.list_props(_snap([]), "cpu", 10, captured_at=WHEN)
    assert kind == "keyvalue" and _items(props)["Busiest"] == "none"


def test_find_table_and_zero_matches_emit_no_card(bc):
    kind, props = bc.find_props(_snap([_proc(7, "node")]), "node", 10, captured_at=WHEN)
    assert kind == "table" and len(props["rows"]) == 1
    assert "matching node" in _plain(props["source"])
    assert bc.find_props(_snap([]), "nothing", 10) is None


def test_table_trims_rows_to_fit_budget(bc):
    procs = [_proc(1000 + i, "𝕏" * 40, user="𝕐" * 40, owner_note="𝕫" * 40) for i in range(10)]
    kind, props = bc.list_props(_snap(procs), "cpu", 10, captured_at=WHEN)
    _assert_bounded(bc, kind, props)
    n = len(props["rows"])
    assert n < 10
    assert _plain(props["source"]).startswith(f"Showing {n} of 10 sampled")


# ── info detail ────────────────────────────────────────────────────────────────────────
def test_info_keyvalue_items(bc):
    proc = _proc(
        4242,
        "hog",
        cpu=12.3,
        mem_mb=1536.0,
        command="/usr/bin/" + "x" * 300 + " --tail-flag",
        parent={"pid": 1, "name": "launchd"},
        children=[{"pid": 5000 + i, "name": f"kid{i}"} for i in range(14)],
    )
    kind, props = bc.info_props(proc)
    assert kind == "keyvalue"
    _assert_bounded(bc, kind, props)
    items = _items(props)
    assert list(items) == [
        "Command",
        "Owner",
        "Status",
        "CPU · memory",
        "Running for",
        "Parent",
        "Children",
        "Protection",
    ]
    assert len(items["Command"]) == 160 and "…" in items["Command"]
    assert items["Command"].startswith("/usr/bin/") and items["Command"].endswith("--tail-flag")
    assert items["CPU · memory"] == "12% · 1.5 GB"
    assert items["Running for"] == "1h 02m"
    assert items["Parent"] == "launchd (1)"
    assert items["Children"] == "kid0 (5000), kid1 (5001), kid2 (5002) · 14 total"
    assert items["Protection"] == "not protected"
    assert items["Owner"] == "alice (this agent's account)"
    assert _plain(props["title"]) == "hog · PID 4242"


def test_info_protected_and_no_relatives(bc):
    kind, props = bc.info_props(_proc(1, "launchd", protected="core OS process", children=[], parent=None))
    items = _items(props)
    assert items["Protection"] == "🔒 protected · core OS process"
    assert items["Parent"] == "none" and items["Children"] == "none"
    assert bc.info_props(None) is None and bc.info_props({"pid": 0}) is None


# ── stop ───────────────────────────────────────────────────────────────────────────────
def test_stop_titles_distinguish_outcomes(bc):
    stopped = {"ok": True, "pid": 9, "name": "app", "action": "quit", "exited": True, "message": "app (9) stopped."}
    forced = dict(stopped, action="force quit")
    refused = {"ok": False, "pid": 1, "name": "launchd", "message": "Refused: launchd (1) is a core OS process."}
    t_stop = _plain(bc.stop_props(stopped, 9)[1]["title"])
    t_force = _plain(bc.stop_props(forced, 9, force=True)[1]["title"])
    t_refused = _plain(bc.stop_props(refused, 1)[1]["title"])
    assert t_stop == "Stopped · app · PID 9"
    assert t_force == "Force-quit · app · PID 9"
    assert t_refused == "Refused · launchd · PID 1"
    assert _items(bc.stop_props(stopped, 9)[1])["How"] == "Quit"
    assert _items(bc.stop_props(forced, 9)[1])["How"] == "Force quit"


def test_refused_stop_omits_how(bc):
    refused = {"ok": False, "pid": 1, "name": "launchd", "message": "Refused: launchd (1) is a core OS process."}
    kind, props = bc.stop_props(refused, 1, force=True)
    _assert_bounded(bc, kind, props)
    items = _items(props)
    assert "How" not in items
    assert list(items) == ["Result", "Why"]
    assert items["Why"] == "Refused: launchd (1) is a core OS process."


def test_stop_still_running_and_not_found(bc):
    running = {"ok": True, "pid": 9, "name": "app", "action": "quit", "exited": False, "message": "Asked app to quit."}
    kind, props = bc.stop_props(running, 9)
    assert _plain(props["title"]).startswith("Still running") and _items(props)["How"] == "Quit"
    kind, props = bc.stop_props({"ok": False, "pid": 77, "message": "No process with PID 77."}, 77, force=False)
    assert _plain(props["title"]) == "Not stopped · PID 77" and "How" not in _items(props)
    assert _items(props)["Detail"] == "No process with PID 77."
    assert bc.stop_props({}, 0) is None


# ── hostile input ──────────────────────────────────────────────────────────────────────
def test_hostile_strings_produce_bounded_valid_payloads(bc):
    hostile = _proc(
        4242,
        HOSTILE,
        user=HOSTILE,
        elapsed=HOSTILE,
        status=HOSTILE,
        command=HOSTILE * 3,
        protected=HOSTILE,
        owner_note=HOSTILE,
        parent={"pid": 1, "name": HOSTILE},
        children=[{"pid": 10 + i, "name": HOSTILE} for i in range(5)],
    )
    procs = [dict(hostile, pid=4242 + i) for i in range(12)]
    cards = [
        bc.list_props(_snap(procs), HOSTILE, 10, captured_at=HOSTILE),
        bc.list_props(_snap(procs), HOSTILE, 0, captured_at=HOSTILE),
        bc.find_props(_snap(procs), HOSTILE, 10),
        bc.info_props(hostile),
        bc.stop_props({"ok": False, "pid": 9, "name": HOSTILE, "message": "Refused: " + HOSTILE}, 9),
        bc.stop_props({"ok": True, "name": HOSTILE, "action": "quit", "exited": True, "message": HOSTILE}, 9),
    ]
    for card in cards:
        assert card is not None
        kind, props = card
        _assert_bounded(bc, kind, props)
        json.dumps(props, ensure_ascii=False).encode("utf-8")
    table = cards[0][1]
    assert "<script>" in _plain(table["rows"][0][0])  # HTML stays inert text, never markup


def test_display_caps_name_user_title_source_command(bc):
    proc = _proc(5, "n" * 50, user="u" * 50)
    _, props = bc.list_props(_snap([proc]), "cpu", 10, captured_at=WHEN)
    label = _plain(props["rows"][0][0])
    name, _, user, _ = label.split(" · ")
    assert len(name) == 20 and len(user) == 12 and "…" in name and "…" in user


# ── validator ──────────────────────────────────────────────────────────────────────────
@pytest.fixture
def table(bc):
    return bc.list_props(_snap([_proc(2), _proc(3)]), "cpu", 10, captured_at=WHEN)[1]


@pytest.fixture
def keyvalue(bc):
    return bc.info_props(_proc(2))[1]


def test_validator_accepts_built_payloads(bc, table, keyvalue):
    assert bc.validate("table", table) is None
    assert bc.validate("keyvalue", keyvalue) is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(extra="x"),
        lambda p: p.pop("title"),
        lambda p: p.update(title=5),
        lambda p: p.update(title="t" * 121),
        lambda p: p.update(source="s" * 121),
        lambda p: p.update(title="a" * 17),
        lambda p: p.update(title="bad\nline"),
        lambda p: p.update(title="bidi‮"),
        lambda p: p.update(title="zw‍"),
        lambda p: p.update(title="sur\ud800"),
        lambda p: p.update(columns=["a", "b"]),
        lambda p: p.update(columns="abc"),
        lambda p: p.update(rows=[]),
        lambda p: p.update(rows="x"),
        lambda p: p.update(rows=[["a", "b"]]),
        lambda p: p.update(rows=[["a", "b", "c", "d"]]),
        lambda p: p.update(rows=[["a", 1, "c"]]),
        lambda p: p.update(rows=[["a", None, "c"]]),
        lambda p: p.update(rows=[["a", "b", "c"]] * 11),
        lambda p: p.update(rows=[["c" * 121, "b", "c"]]),
        lambda p: p.update(rows=[[("𝕏" * 15 + " ") * 7, "b", "c"]] * 10),  # > 2048 bytes
    ],
)
def test_validator_rejects_malformed_table(bc, table, mutate):
    bad = copy.deepcopy(table)
    mutate(bad)
    assert bc.validate("table", bad) is not None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(source="s"),
        lambda p: p.update(items=[]),
        lambda p: p.update(items={"label": "a", "value": "b"}),
        lambda p: p.update(items=[{"label": "a"}]),
        lambda p: p.update(items=[{"label": "a", "value": 3}]),
        lambda p: p.update(items=[{"label": "a", "value": "b", "x": "c"}]),
        lambda p: p.update(items=[{"label": "a", "value": "b"}] * 9),
        lambda p: p.update(items=[{"label": "l" * 25, "value": "b"}]),
        lambda p: p.update(items=[{"label": "a", "value": "v" * 161}]),
        lambda p: p.update(items=[{"label": "a", "value": ("𝕏" * 15 + " ") * 10}] * 8),  # > 2048 bytes
    ],
)
def test_validator_rejects_malformed_keyvalue(bc, keyvalue, mutate):
    bad = copy.deepcopy(keyvalue)
    mutate(bad)
    assert bc.validate("keyvalue", bad) is not None


def test_validator_rejects_unsupported_kind_and_non_objects(bc, table):
    assert bc.validate("process-card", table) is not None
    assert bc.validate("chart", table) is not None
    assert bc.validate(None, table) is not None
    assert bc.validate("table", None) is not None
    assert bc.validate("keyvalue", ["x"]) is not None


# ── attach ─────────────────────────────────────────────────────────────────────────────
def _split(out, text):
    assert out.count(SENT) == 1
    assert out.startswith(text) and out[: len(text)].encode("utf-8") == text.encode("utf-8")
    payload = out[len(text) :]
    assert payload.startswith(SENT)
    data = json.loads(payload[len(SENT) :])  # nothing may follow the final JSON
    return data["component"], data["props"]


def test_attach_appends_exactly_one_final_payload(bc, encoder):
    text = "  PID  NAME\n 4242  hog  ✓ ünïcode\n"
    out = bc.attach(text, bc.list_props, _snap([_proc(4242, "hog")]), "cpu", 10, captured_at=WHEN)
    kind, props = _split(out, text)
    assert kind == "table" and len(encoder) == 1
    assert encoder[0] == ("table", props)


def test_attach_no_card_for_zero_match_find(bc, encoder):
    text = "No processes match 'zzz'."
    assert bc.attach(text, bc.find_props, _snap([]), "zzz", 10) is text
    assert encoder == []


def test_attach_without_encoder_returns_exact_text(bc, monkeypatch):
    monkeypatch.setitem(sys.modules, "graph.components", None)  # import → ImportError
    text = "x"
    assert bc.attach(text, bc.info_props, _proc(2)) is text
    monkeypatch.setitem(sys.modules, "graph.components", types.ModuleType("graph.components"))
    assert bc.attach(text, bc.info_props, _proc(2)) is text


def test_attach_failures_return_exact_text(bc, encoder, monkeypatch):
    text = "result text"

    def boom(*_a, **_k):
        raise RuntimeError("builder bug")

    assert bc.attach(text, boom) is text
    assert bc.attach(text, lambda: ("table", {"title": "t"})) is text  # validation failure
    assert bc.attach(text, lambda: ("process-card", {})) is text  # unsupported kind
    assert bc.attach(text, lambda: "not-a-pair") is text
    assert encoder == []

    mod = sys.modules["graph.components"]

    def raising(component, props):
        encoder.append((component, props))
        raise ValueError("encode failed")

    monkeypatch.setattr(mod, "encode_component", raising)
    assert bc.attach(text, bc.info_props, _proc(2)) is text
    assert len(encoder) == 1  # called exactly once, no retry

    monkeypatch.setattr(mod, "encode_component", lambda c, p: None)
    assert bc.attach(text, bc.info_props, _proc(2)) is text


def test_legacy_cards_module_untouched(plugin):
    cards = importlib.import_module(plugin.__name__ + ".cards")
    assert cards.KIND == "process-card" and callable(cards.attach)
    src = (ROOT / "__init__.py").read_text(encoding="utf-8")
    # Tools emit built-in cards; the legacy kind stays registered for v0.2.0 chat history.
    assert "cards.register(registry)" in src and "cards.attach(" not in src.replace("builtin_cards.attach(", "")
