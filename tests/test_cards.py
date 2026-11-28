"""process-card frame — builders, strict validator, registration, emission and the gated read.

Host-free: the host encoder is a local stub (sentinel + JSON) installed per test, never the
core implementation.
"""

import asyncio
import copy
import importlib
import json
import sys
import types
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SENT = "\x1e[stub-component]"
PUBLIC = ["/plugins/process-manager/component.html"]


def _mods(plugin):
    return (
        importlib.import_module(plugin.__name__ + ".cards"),
        importlib.import_module(plugin.__name__ + ".engine"),
    )


def _row(pid, user="alice", uid=501, cpu=0.0, name=None, ppid=1, mem=1.0, command=None):
    return {
        "pid": pid,
        "ppid": ppid,
        "name": name or f"p{pid}",
        "user": user,
        "uid": uid,
        "cpu": cpu,
        "mem_pct": 0.1,
        "mem_mb": mem,
        "elapsed": "1m",
        "elapsed_s": 60,
        "status": "S",
        "command": command if command is not None else f"/bin/p{pid} --secret-flag",
    }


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


@pytest.fixture
def procs(monkeypatch, plugin):
    _, e = _mods(plugin)
    rows = [
        _row(4242, cpu=928.0, name="hog", mem=300.0),
        _row(4243, cpu=1.0, name="bigmem", mem=9000.0),
        _row(900, user="root", uid=0, name="rootd"),
        _row(1, user="root", uid=0, name="launchd", ppid=0),
    ] + [_row(5000 + i, name=f"kid{i}", ppid=4242) for i in range(14)]
    monkeypatch.setattr(e, "list_processes", lambda: [dict(r) for r in rows])
    monkeypatch.setattr(e, "current_user", lambda: "alice")
    monkeypatch.setattr(e, "current_uid", lambda: 501)
    monkeypatch.setattr(e.os, "cpu_count", lambda: 16)
    return rows


def _reg(plugin, public_paths=PUBLIC, access="stop"):
    from _plugin_testkit import FakeRegistry

    reg = FakeRegistry({"agent_access": access}, plugin_id="process-manager", public_paths=public_paths)
    plugin.register(reg)
    return reg


def _tool(reg, name):
    return next(t for t in reg.tools if t.name == name)


def _run(reg, name, args=None):
    return asyncio.run(_tool(reg, name).ainvoke(args or {}))


def _split(out):
    assert out.count(SENT) == 1, out
    text, payload = out.split(SENT)
    data = json.loads(payload)
    assert data["component"] == "process-card"
    return text, data["props"]


def _text_only(monkeypatch, plugin, name, args=None):
    """The tool's text with the card disabled (no encoder) — the exact original output."""
    monkeypatch.delitem(sys.modules, "graph.components", raising=False)
    return _run(_reg(plugin), name, args)


# ── registration ───────────────────────────────────────────────────────────────────────
def test_registers_one_frame_kind_with_card_reads(plugin):
    cards, _ = _mods(plugin)
    reg = _reg(plugin)
    assert set(reg.components) == {"process-card"}
    assert reg.components["process-card"] is cards.validate
    assert reg.component_frames == {"process-card": "component.html"}
    assert reg.component_reads == {"process-card": ["card/*"]}


def test_manifest_declares_public_frame_path_and_versions():
    m = yaml.safe_load((ROOT / "protoagent.plugin.yaml").read_text())
    assert m["public_paths"] == PUBLIC
    assert m["version"] == "0.3.0" and m["min_protoagent_version"] == "0.262.0"


def test_frame_page_route_serves_component(plugin):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    reg = _reg(plugin)
    app = FastAPI()
    for prefix, router in reg.routers:
        app.include_router(router, prefix=prefix)
    res = TestClient(app).get("/plugins/process-manager/component.html")
    assert res.status_code == 200
    assert res.text == (ROOT / "views" / "component.html").read_text(encoding="utf-8")


def test_refused_frame_keeps_text_only(plugin, procs, encoder, monkeypatch):
    reg = _reg(plugin, public_paths=[])  # host would refuse the frame
    assert reg.components == {}
    out = _run(reg, "process_list")
    assert SENT not in out and encoder == []


def test_host_without_register_component_is_text_only(plugin, procs, encoder):
    from _plugin_testkit import FakeRegistry

    class OldRegistry(FakeRegistry):
        register_component = None

    reg = OldRegistry(plugin_id="process-manager", public_paths=PUBLIC)
    plugin.register(reg)
    assert SENT not in _run(reg, "process_list") and encoder == []


def test_host_predating_frame_reads_is_text_only(plugin, procs, encoder):
    from _plugin_testkit import FakeRegistry

    class OldRegistry(FakeRegistry):
        def register_component(self, name, validator):  # no frame/reads → TypeError
            self.components[name] = validator

    reg = OldRegistry(plugin_id="process-manager", public_paths=PUBLIC)
    plugin.register(reg)
    assert reg.components == {}
    assert SENT not in _run(reg, "process_list") and encoder == []


def test_host_silently_dropping_registration_is_text_only(plugin, procs, encoder):
    from _plugin_testkit import FakeRegistry

    class WarnSkipRegistry(FakeRegistry):
        def register_component(self, name, validator, frame=None, reads=None):
            return None  # the real host logs + skips a refused frame

    reg = WarnSkipRegistry(plugin_id="process-manager", public_paths=PUBLIC)
    plugin.register(reg)
    assert SENT not in _run(reg, "process_list") and encoder == []


def test_missing_or_bad_encoder_is_text_only(plugin, procs, monkeypatch):
    monkeypatch.delitem(sys.modules, "graph.components", raising=False)
    baseline = _run(_reg(plugin), "process_list")
    assert "\x1e" not in baseline
    for attrs in ({}, {"encode_component": "not callable"}, {"encode_component": lambda c, p: 1 / 0}):
        mod = types.ModuleType("graph.components")
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, "graph.components", mod)
        assert _run(_reg(plugin), "process_list") == baseline


def test_agent_access_gates_unchanged(plugin, encoder):
    assert {t.name for t in _reg(plugin, access="read").tools} == {
        "process_list",
        "process_find",
        "process_info",
        "process_open_view",
    }
    off = _reg(plugin, access="off")
    assert off.tools == [] and off.routers and "process-card" in off.components


# ── tool emission ──────────────────────────────────────────────────────────────────────
def test_list_keeps_exact_prefix_and_appends_one_card(plugin, procs, encoder, monkeypatch):
    out = _run(_reg(plugin), "process_list", {"limit": 25})
    text, props = _split(out)
    assert len(encoder) == 1
    assert text == _text_only(monkeypatch, plugin, "process_list", {"limit": 25})
    assert text.startswith("18 processes · CPU 58% of 16 cores")
    assert props["mode"] == "list" and props["v"] == 1 and props["sort"] == "cpu"
    assert len(props["rows"]) == 10 and props["total"] == 18
    s = props["summary"]
    assert s["count"] == 18 and s["cpu_cores"] == 16 and s["cpu_machine_pct"] == 58.1
    assert s["top_cpu"] == {"name": "hog", "pid": 4242, "cpu": 928.0}
    assert s["top_mem"] == {"name": "bigmem", "pid": 4243, "mem_mb": 9000.0}
    by_pid = {r["pid"]: r for r in props["rows"]}
    assert by_pid[4242]["user"] == "alice" and by_pid[4242]["elapsed"] == "1m"
    assert by_pid[4242]["protected"] is None and by_pid[4242]["owner_note"] is None
    assert by_pid[1]["protected"] == "core OS process"
    assert by_pid[900]["owner_note"] == "owned by root"


def test_list_rows_respect_small_and_negative_limit(plugin, procs, encoder):
    _, props = _split(_run(_reg(plugin), "process_list", {"limit": 3, "sort_by": "memory"}))
    assert [r["pid"] for r in props["rows"]][:2] == [4243, 4242] and len(props["rows"]) == 3
    assert props["sort"] == "memory"
    text, props = _split(_run(_reg(plugin), "process_list", {"limit": -5}))
    assert props["rows"] == [] and props["total"] == 18
    assert text.splitlines()[0].endswith("(sorted by cpu, showing 0)")
    assert len(text.splitlines()) == 2


def test_find_rows_respect_small_and_negative_limit(plugin, procs, encoder):
    _, props = _split(_run(_reg(plugin), "process_find", {"query": "kid", "limit": 3}))
    assert len(props["rows"]) == 3
    text, props = _split(_run(_reg(plugin), "process_find", {"query": "kid", "limit": -5}))
    assert props["rows"] == [] and props["total"] == 14
    assert len(text.splitlines()) == 2


def test_find_stats_come_from_filtered_set(plugin, procs, encoder, monkeypatch):
    out = _run(_reg(plugin), "process_find", {"query": "kid"})
    text, props = _split(out)
    assert text == _text_only(monkeypatch, plugin, "process_find", {"query": "kid"})
    assert props["mode"] == "find" and props["query"] == "kid"
    assert props["summary"]["count"] == 14 and props["total"] == 14 and len(props["rows"]) == 10
    assert props["summary"]["top_cpu"]["name"].startswith("kid")


def test_find_no_matches_emits_empty_stats(plugin, procs, encoder, monkeypatch):
    text, props = _split(_run(_reg(plugin), "process_find", {"query": "nothing-here"}))
    assert text == "No processes match 'nothing-here'."
    assert props["rows"] == [] and props["total"] == 0
    assert props["summary"]["count"] == 0 and props["summary"]["top_cpu"] is None
    assert props["summary"]["top_mem"] is None


def test_info_detail_has_no_command_and_bounded_children(plugin, procs, encoder, monkeypatch):
    out = _run(_reg(plugin), "process_info", {"pid": 4242})
    text, props = _split(out)
    assert text == _text_only(monkeypatch, plugin, "process_info", {"pid": 4242})
    assert "--secret-flag" in text  # the model-facing JSON keeps the command
    assert "command" not in props and "--secret-flag" not in json.dumps(props)
    assert props["mode"] == "detail" and props["pid"] == 4242 and props["status"] == "S"
    assert len(props["children"]) == 10 and props["children_total"] == 14
    assert props["parent"] == {"pid": 1, "name": "launchd"}


def test_info_missing_pid_stays_text_only(plugin, procs, encoder):
    out = _run(_reg(plugin), "process_info", {"pid": 999999})
    assert out == "No process with PID 999999." and encoder == []


def test_stop_outcome_card_and_unchanged_behavior(plugin, procs, encoder, monkeypatch):
    _, e = _mods(plugin)
    killed = []
    monkeypatch.setattr(e.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(e, "_alive", lambda pid: False)
    reg = _reg(plugin)
    text, props = _split(_run(reg, "process_stop", {"pid": 4242}))
    assert text == "hog (4242) stopped." and killed and reg.emitted
    assert props == {
        "v": 1,
        "mode": "stop",
        "captured_at": props["captured_at"],
        "pid": 4242,
        "name": "hog",
        "ok": True,
        "exited": True,
        "action": "quit",
        "message": "hog (4242) stopped.",
    }
    assert props["action"] == "quit"
    text, props = _split(_run(reg, "process_stop", {"pid": 900}))
    assert text.startswith("Refused: rootd (900) is owned by root") and len(killed) == 1
    assert props["ok"] is False and props["exited"] is None and props["action"] is None
    text, props = _split(_run(reg, "process_stop", {"pid": 999999}))
    assert text == "No process with PID 999999." and props["name"] == "" and props["ok"] is False


# ── gated card read ────────────────────────────────────────────────────────────────────
def _client(plugin):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    for prefix, router in _reg(plugin).routers:
        app.include_router(router, prefix=prefix)
    return TestClient(app)


def test_card_route_bounds_command_and_children(plugin, procs, monkeypatch):
    _, e = _mods(plugin)
    long_cmd = "x" * 5000
    rows = [dict(r) for r in procs]
    rows[0]["command"] = long_cmd
    monkeypatch.setattr(e, "list_processes", lambda: [dict(r) for r in rows])
    body = _client(plugin).get("/api/plugins/process-manager/card/4242").json()
    assert body["command"] == long_cmd[:1999] + "…" and body["command_truncated"] is True
    assert len(body["children"]) == 10 and body["children_total"] == 14
    assert body["pid"] == 4242 and body["name"] == "hog" and body["alive"] is True
    assert body["parent"] == {"pid": 1, "name": "launchd"} and body["protected"] is None
    assert body["owned"] is True and body["status"] == "S" and body["mem_mb"] == 300.0
    short = _client(plugin).get("/api/plugins/process-manager/card/900").json()
    assert short["command_truncated"] is False and short["owner_note"] == "owned by root"


def test_card_route_replaces_lone_surrogates(plugin, procs, monkeypatch):
    _, e = _mods(plugin)
    rows = [dict(r) for r in procs]
    rows[0]["command"] = "bad\ud800cmd"
    monkeypatch.setattr(e, "list_processes", lambda: [dict(r) for r in rows])
    res = _client(plugin).get("/api/plugins/process-manager/card/4242")
    assert res.status_code == 200
    assert res.json()["command"] == "bad?cmd"


def test_card_route_missing_pid_404(plugin, procs):
    res = _client(plugin).get("/api/plugins/process-manager/card/999999")
    assert res.status_code == 404


def test_existing_view_routes_keep_contract(plugin, procs):
    c = _client(plugin)
    snap = c.get("/api/plugins/process-manager/processes").json()
    assert set(snap) == {"processes", "summary", "user", "backend"} and len(snap["processes"]) == 18
    assert "command" in snap["processes"][0]
    one = c.get("/api/plugins/process-manager/processes/4242").json()
    assert len(one["children"]) == 14 and one["command"] == "/bin/p4242 --secret-flag"
    assert c.get("/api/plugins/process-manager/processes/999999").status_code == 404
    assert c.get("/plugins/process-manager/view").status_code == 200


# ── validator ──────────────────────────────────────────────────────────────────────────
def _valid(cards, e, procs):
    rows = e.annotate([dict(r) for r in procs], user="alice", uid=501)
    snap = {"processes": rows, "summary": e.summarize(rows, cores=16)}
    return {
        "list": cards.list_props(snap, "cpu", 25),
        "find": cards.find_props(snap, "p", 25),
        "detail": cards.detail_props(e.get_process(4242, rows)),
        "stop": cards.stop_props(
            {"ok": True, "name": "hog", "exited": False, "action": "force quit", "message": "m"}, 1
        ),
    }


def test_all_four_modes_validate(plugin, procs):
    cards, e = _mods(plugin)
    for mode, props in _valid(cards, e, procs).items():
        assert props["mode"] == mode and cards.validate(props) is None, mode


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(extra=1),
        lambda p: p["summary"].update(extra=1),
        lambda p: p["summary"]["top_cpu"].update(extra=1),
        lambda p: p["rows"][0].update(command="/bin/x"),
        lambda p: p["rows"][0].pop("user"),
        lambda p: p.update(v=True),
        lambda p: p.update(v=2),
        lambda p: p.update(mode="table"),
        lambda p: p.update(sort="evil"),
        lambda p: p.update(query="q"),  # list mode has no query
        lambda p: p.update(captured_at="not a date"),
        lambda p: p.update(captured_at="2026-11-28T00:00:00.000000+00:00:00"),
        lambda p: p["rows"][0].update(cpu=float("nan")),
        lambda p: p["rows"][0].update(cpu=float("inf")),
        lambda p: p["rows"][0].update(cpu=True),
        lambda p: p["rows"][0].update(mem_mb=-1),
        lambda p: p["rows"][0].update(pid=0),
        lambda p: p["rows"][0].update(pid=1.5),
        lambda p: p["rows"][0].update(name="n" * 65),
        lambda p: p["rows"][0].update(protected=5),
        lambda p: p["summary"].update(cpu_machine_pct=100.1),
        lambda p: p["summary"].update(cpu_cores=0),
        lambda p: p["summary"].update(count=False),
        lambda p: p.update(rows=p["rows"] * 2),
        lambda p: p.update(total=0),
        lambda p: p.update(rows="nope"),
    ],
)
def test_list_validator_rejects(plugin, procs, mutate):
    cards, e = _mods(plugin)
    props = copy.deepcopy(_valid(cards, e, procs)["list"])
    mutate(props)
    why = cards.validate(props)
    assert isinstance(why, str) and why


@pytest.mark.parametrize(
    "mode,mutate",
    [
        ("detail", lambda p: p.update(command="/bin/x")),
        ("detail", lambda p: p["parent"].update(extra=1)),
        ("detail", lambda p: p["children"][0].update(command="x")),
        ("detail", lambda p: p.update(children=p["children"] * 2)),
        ("detail", lambda p: p.update(children_total=1)),
        ("detail", lambda p: p.update(status="s" * 25)),
        ("detail", lambda p: p.update(parent={"pid": 0, "name": "k"})),
        ("find", lambda p: p.update(query="q" * 65)),
        ("find", lambda p: p.pop("query")),
        ("stop", lambda p: p.update(ok=1)),
        ("stop", lambda p: p.update(exited="yes")),
        ("stop", lambda p: p.update(action="kill")),
        ("stop", lambda p: p.update(message="m" * 241)),
        ("stop", lambda p: p.update(pid=-3)),
    ],
)
def test_other_mode_validator_rejects(plugin, procs, mode, mutate):
    cards, e = _mods(plugin)
    props = copy.deepcopy(_valid(cards, e, procs)[mode])
    mutate(props)
    assert isinstance(cards.validate(props), str)


def test_validator_rejects_non_object_and_oversize(plugin, procs):
    cards, e = _mods(plugin)
    assert cards.validate([]) and cards.validate(None)
    props = _valid(cards, e, procs)["list"]
    big = {"name": "名" * 64, "pid": 7, "user": "u" * 32, "cpu": 1.0, "mem_mb": 1.0, "elapsed": "e" * 16}
    props["rows"] = [{**big, "protected": "p" * 64, "owner_note": "o" * 48} for _ in range(10)]
    props["total"] = 10
    assert len(json.dumps(props, ensure_ascii=False).encode()) > 4096
    assert "bytes" in cards.validate(props)


def test_hostile_unicode_input_still_yields_valid_capped_payload(plugin):
    cards, e = _mods(plugin)
    nasty = '"\\\x00‮💥' * 4000 + "\ud800"  # escapes, control, bidi, astral, lone surrogate
    rows = [
        {
            "pid": 10 + i,
            "ppid": 10,
            "name": nasty,
            "user": nasty,
            "cpu": 1.0,
            "mem_mb": 1.0,
            "elapsed": nasty,
            "status": nasty,
            "command": nasty,
            "protected": nasty,
            "owner_note": nasty,
        }
        for i in range(40)
    ] + [{"pid": 0, "name": "kernel_task", "user": "root", "cpu": 99.0, "mem_mb": 1e9, "ppid": None}]
    snap = {"processes": rows, "summary": e.summarize(rows, cores=8)}
    for props in (
        cards.list_props(snap, "cpu", 10),
        cards.find_props(snap, nasty, 10),
        cards.detail_props(e.get_process(10, rows)),
        cards.stop_props({"ok": False, "name": nasty, "message": nasty}, 10),
    ):
        assert cards.validate(props) is None, cards.validate(props)
        assert len(json.dumps(props, ensure_ascii=False).encode("utf-8")) <= 4096
    listed = cards.list_props(snap, "cpu", 10)
    assert 0 < len(listed["rows"]) < 10 and listed["total"] == 41  # trimmed to fit, total kept
    assert all(r["pid"] >= 1 for r in listed["rows"])
    assert listed["summary"]["top_cpu"]["pid"] >= 1  # PID 0 never reaches the props
    detail = cards.detail_props(e.get_process(10, rows))
    assert detail["children_total"] == 40 and len(detail["children"]) <= 10


def test_hostile_unicode_through_the_tool_never_fails(plugin, encoder, monkeypatch):
    _, e = _mods(plugin)
    nasty = "\ud800💥\x00" * 3000
    monkeypatch.setattr(e, "list_processes", lambda: [_row(77 + i, name=nasty, command=nasty) for i in range(12)])
    monkeypatch.setattr(e, "current_user", lambda: "alice")
    monkeypatch.setattr(e, "current_uid", lambda: 501)
    reg = _reg(plugin)
    cards, _ = _mods(plugin)
    for name, args in (("process_list", {}), ("process_find", {"query": "💥"}), ("process_info", {"pid": 77})):
        _, props = _split(_run(reg, name, args))
        assert cards.validate(props) is None


def test_attach_drops_invalid_props_and_builder_errors(plugin, encoder):
    cards, _ = _mods(plugin)
    assert cards.attach(True, "t", lambda: {"mode": "list"}) == "t"
    assert cards.attach(True, "t", lambda: 1 / 0) == "t"
    assert cards.attach(True, "t", lambda: None) == "t"
    assert cards.attach(False, "t", lambda: pytest.fail("not built when disabled")) == "t"
    assert encoder == []
