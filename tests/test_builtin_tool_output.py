"""Tool-level characterization of the built-in chat cards (core ``table`` / ``keyvalue``).

Drives the REAL registered tools through the host-free testkit with a local stub encoder
(sentinel + JSON) — never a copy of the host's core. Pins: the model-facing text prefix is
byte-for-byte the text-only output, exactly one final parseable built-in payload is appended,
built-in output does not depend on ``register_component``, and the legacy ``process-card``
registration, frame page and gated ``card/<pid>`` read still serve v0.2.0 chat history.
"""

import asyncio
import hashlib
import importlib
import json
import sys
import types

import pytest

SENT = "\x1e[stub-component]"
PUBLIC = ["/plugins/process-manager/component.html"]
TOOLS = ("process_list", "process_find", "process_info", "process_stop")


def _mods(plugin):
    return (
        importlib.import_module(plugin.__name__ + ".builtin_cards"),
        importlib.import_module(plugin.__name__ + ".cards"),
        importlib.import_module(plugin.__name__ + ".engine"),
    )


def _row(pid, user="alice", uid=501, cpu=0.0, name=None, ppid=1, mem=1.0):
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
        "command": f"/bin/p{pid} --secret-flag",
    }


@pytest.fixture
def encoder(monkeypatch):
    """Stub ``graph.components.encode_component``; returns the list of calls."""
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
    _, _, e = _mods(plugin)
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


@pytest.fixture
def no_kill(monkeypatch, plugin):
    """Record signals instead of sending them; every signalled process exits at once."""
    _, _, e = _mods(plugin)
    killed = []
    monkeypatch.setattr(e.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(e, "_alive", lambda pid: False)
    return killed


def _reg(plugin, access="stop", public_paths=PUBLIC, cls=None):
    from _plugin_testkit import FakeRegistry

    reg = (cls or FakeRegistry)({"agent_access": access}, plugin_id="process-manager", public_paths=public_paths)
    plugin.register(reg)
    return reg


def _run(reg, name, args=None):
    tool = next(t for t in reg.tools if t.name == name)
    return asyncio.run(tool.ainvoke(args or {}))


def _text_only(monkeypatch, plugin, name, args=None):
    """The tool's output with no host encoder — the exact model-facing text."""
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "graph.components", None)  # import → ImportError
        return _run(_reg(plugin), name, args)


def _split(out):
    """(text, kind, props) for an output carrying exactly one final payload."""
    assert out.count(SENT) == 1, out
    text, payload = out.split(SENT)
    data = json.loads(payload)  # the payload is the final thing in the result
    assert set(data) == {"component", "props"}
    assert data["component"] in ("table", "keyvalue")
    return text, data["component"], data["props"]


CASES = [
    ("process_list", {"limit": 25}, "table"),
    ("process_list", {"limit": 3, "sort_by": "memory"}, "table"),
    ("process_find", {"query": "kid"}, "table"),
    ("process_info", {"pid": 4242}, "keyvalue"),
    ("process_stop", {"pid": 4242}, "keyvalue"),
    ("process_stop", {"pid": 900}, "keyvalue"),
    ("process_stop", {"pid": 999999}, "keyvalue"),
]


# Pinned before the 360px built-in table card (bd-j1ov0): card payload shaping must never
# change what the model reads. sha256 of each tool's full text-only output, and its first line.
TEXT_GOLDEN = {
    ("process_list", '{"limit": 25}'): (
        "18 processes · CPU 58% of 16 cores · memory 9316 MB (sorted by cpu, showing 18)",
        "8ca55992f6590dce8d0132c47b8a39f030575d7c8c68aaf4cd9e0a5d4eb05a92",
    ),
    ("process_list", '{"limit": 3, "sort_by": "memory"}'): (
        "18 processes · CPU 58% of 16 cores · memory 9316 MB (sorted by memory, showing 3)",
        "1571ceda2caea8538927b493c710368754f3ddefcc1354defd95a41d299dfa9c",
    ),
    ("process_find", '{"query": "kid"}'): (
        "14 match 'kid':",
        "d5ffd2f574e1795542e5934b7b2c0588c6cbab890b462d6dd05dceba36dc060e",
    ),
    ("process_info", '{"pid": 4242}'): ("{", "b33452df13a01842f41c8443e7c0674f3b55a6fb1c52cff0c9722d400eb4ce1a"),
    ("process_stop", '{"pid": 4242}'): (
        "hog (4242) stopped.",
        "cd30c2fbbb8a7ddd941583928babeb4f5ffe7f66025ca70e7c86e478166175f7",
    ),
    ("process_stop", '{"pid": 900}'): (
        "Refused: rootd (900) is owned by root, not by this agent's account (alice).",
        "a1cf8b749b08c130260fc4628a95f32acd1763ade3752c77c8fe77d5285d7bc9",
    ),
    ("process_stop", '{"pid": 999999}'): (
        "No process with PID 999999.",
        "630d282ffac8fcedb4ec1223cb8d9f0657f6da42bbeb408609554fc4b5b04d2f",
    ),
}
# sha256 of every registered tool's model-facing description.
DESCRIPTION_GOLDEN = {
    "process_list": "5c4c1eaef91292461b0e2b47e513fc06a91687ec5af1ddf1aec3ba79d8a99295",
    "process_find": "3ab7ea20eecab8f476446ac039a50174c54997cbbe57449616939521e114a365",
    "process_info": "4ef95e515acd42bfb840c3861831509208001a3897b724feff05af24473c1e59",
    "process_stop": "13cb1139ab3590c97d325923a8601901981222ca14eee70d60d73459ffd1de27",
    "process_open_view": "59b48ed8196df34e5b8e8789e433cae8ca12cfd7cdd0cb39b1f187653ba0034c",
}


# ── text prefix + exactly one final payload ────────────────────────────────────────────
@pytest.mark.parametrize("name,args,kind", CASES)
def test_each_tool_keeps_exact_text_and_appends_one_builtin_payload(
    plugin, procs, encoder, no_kill, monkeypatch, name, args, kind
):
    bc, _, _ = _mods(plugin)
    baseline = _text_only(monkeypatch, plugin, name, args)
    assert "\x1e" not in baseline
    out = _run(_reg(plugin), name, args)
    text, got, props = _split(out)
    assert text.encode("utf-8") == baseline.encode("utf-8")  # byte-for-byte prefix
    assert got == kind and len(encoder) == 1 and encoder[0] == (kind, props)
    assert bc.validate(kind, props) is None
    assert "process-card" not in {c for c, _ in encoder}


@pytest.mark.parametrize("name,args,kind", CASES)
def test_tool_text_prefix_is_pinned(plugin, procs, encoder, no_kill, monkeypatch, name, args, kind):
    first, digest = TEXT_GOLDEN[(name, json.dumps(args, sort_keys=True))]
    text, _, _ = _split(_run(_reg(plugin), name, args))
    assert text.splitlines()[0] == first
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == digest
    assert text == _text_only(monkeypatch, plugin, name, args)


def test_tool_descriptions_are_pinned(plugin):
    got = {t.name: hashlib.sha256(t.description.encode("utf-8")).hexdigest() for t in _reg(plugin).tools}
    assert got == DESCRIPTION_GOLDEN
    assert set(TEXT_GOLDEN) == {(n, json.dumps(a, sort_keys=True)) for n, a, _ in CASES}


def test_every_registered_card_tool_is_covered(plugin):
    names = {t.name for t in _reg(plugin).tools}
    assert set(TOOLS) <= names and {c[0] for c in CASES} == set(TOOLS)


def test_list_text_matches_main_and_table_is_bounded(plugin, procs, encoder):
    text, kind, props = _split(_run(_reg(plugin), "process_list", {"limit": 25}))
    lines = text.splitlines()
    assert lines[0] == "18 processes · CPU 58% of 16 cores · memory 9316 MB (sorted by cpu, showing 18)"
    assert len(lines) == 20  # summary + header + 18 rows: the text keeps every row the card trims
    assert kind == "table" and len(props["rows"]) == 10
    assert props["rows"][0][0].startswith("hog · 4242 · alice")
    assert "18 sampled" in props["source"]


def test_info_text_keeps_command_the_card_only_bounds(plugin, procs, encoder):
    text, kind, props = _split(_run(_reg(plugin), "process_info", {"pid": 4242}))
    assert json.loads(text)["command"] == "/bin/p4242 --secret-flag"
    assert kind == "keyvalue" and [i["label"] for i in props["items"]][:2] == ["Command", "Owner"]


# ── no-card and failure paths ──────────────────────────────────────────────────────────
def test_no_match_find_and_missing_info_have_no_payload(plugin, procs, encoder):
    reg = _reg(plugin)
    assert _run(reg, "process_find", {"query": "nothing-here"}) == "No processes match 'nothing-here'."
    assert _run(reg, "process_info", {"pid": 999999}) == "No process with PID 999999."
    assert encoder == []


@pytest.mark.parametrize("name,args,_kind", CASES)
def test_encoder_failure_returns_original_text(plugin, procs, no_kill, monkeypatch, name, args, _kind):
    baseline = _text_only(monkeypatch, plugin, name, args)
    bad = (
        {},
        {"encode_component": "not callable"},
        {"encode_component": lambda c, p: 1 / 0},
        {"encode_component": lambda c, p: None},
        {"encode_component": lambda c, p: ""},
    )
    for attrs in bad:
        mod = types.ModuleType("graph.components")
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, "graph.components", mod)
        assert _run(_reg(plugin), name, args) == baseline


# ── built-in output is independent of the legacy registration ──────────────────────────
def _old_hosts():
    from _plugin_testkit import FakeRegistry

    class NoComponents(FakeRegistry):
        register_component = None

    class PredatesFrame(FakeRegistry):
        def register_component(self, name, validator):  # no frame/reads → TypeError
            self.components[name] = validator

    class WarnSkip(FakeRegistry):
        def register_component(self, name, validator, frame=None, reads=None):
            return None

    class Raises(FakeRegistry):
        def register_component(self, name, validator, frame=None, reads=None):
            raise ValueError("refused")

    return [NoComponents, PredatesFrame, WarnSkip, Raises]


@pytest.mark.parametrize("cls_index", range(4))
def test_builtin_output_works_without_register_component(plugin, procs, encoder, cls_index):
    reg = _reg(plugin, cls=_old_hosts()[cls_index])
    assert "process-card" not in reg.components
    _, kind, _ = _split(_run(reg, "process_list"))
    assert kind == "table"


def test_refused_frame_still_emits_builtin_card(plugin, procs, encoder):
    reg = _reg(plugin, public_paths=[])  # FakeRegistry raises like a host refusing the frame
    assert reg.components == {}
    _, kind, _ = _split(_run(reg, "process_info", {"pid": 4242}))
    assert kind == "keyvalue"


# ── legacy history still renders on supported hosts ────────────────────────────────────
def _client(reg):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    for prefix, router in reg.routers:
        app.include_router(router, prefix=prefix)
    return TestClient(app)


def test_supported_host_keeps_legacy_card_kind_frame_and_read(plugin, procs, encoder):
    from pathlib import Path

    _, cards, e = _mods(plugin)
    reg = _reg(plugin)
    assert reg.components == {"process-card": cards.validate}
    assert reg.component_frames == {"process-card": "component.html"}
    assert reg.component_reads == {"process-card": ["card/*"]}
    client = _client(reg)
    page = client.get("/plugins/process-manager/component.html")
    root = Path(__file__).resolve().parent.parent
    assert page.status_code == 200
    assert page.text == (root / "views" / "component.html").read_text(encoding="utf-8")
    read = client.get("/api/plugins/process-manager/card/4242")
    assert read.status_code == 200 and read.json() == cards.card_detail(e.get_process(4242))
    assert client.get("/api/plugins/process-manager/card/999999").status_code == 404
    # A v0.2.0 history payload still validates against the registered kind.
    assert reg.components["process-card"](cards.list_props(e.snapshot("cpu", "", False), "cpu", 5)) is None


# ── agent_access and stop semantics ────────────────────────────────────────────────────
def test_agent_access_gates_are_unchanged(plugin, encoder):
    assert {t.name for t in _reg(plugin, access="stop").tools} == set(TOOLS) | {"process_open_view"}
    read = _reg(plugin, access="read")
    assert {t.name for t in read.tools} == {"process_list", "process_find", "process_info", "process_open_view"}
    off = _reg(plugin, access="off")
    assert off.tools == [] and off.routers and "process-card" in off.components
    bogus = _reg(plugin, access="nonsense")
    assert bogus.tools == []


def test_stop_behavior_is_unchanged(plugin, procs, encoder, no_kill):
    reg = _reg(plugin)
    text, _, props = _split(_run(reg, "process_stop", {"pid": 4242}))
    assert text == "hog (4242) stopped." and len(no_kill) == 1
    assert reg.emitted == [("process-manager.stopped", {"pid": 4242, "name": "hog", "force": False})]
    assert props["title"].startswith("Stopped") and props["items"][0]["value"] == "Stopped — exited"

    text, _, props = _split(_run(reg, "process_stop", {"pid": 900}))
    assert text.startswith("Refused: rootd (900) is owned by root") and len(no_kill) == 1
    assert len(reg.emitted) == 1  # refusal sends no signal and emits nothing
    assert props["items"][0]["value"] == "Refused — not stopped"
    assert "How" not in [i["label"] for i in props["items"]]

    text, _, props = _split(_run(reg, "process_stop", {"pid": 999999}))
    assert text == "No process with PID 999999." and len(no_kill) == 1 and len(reg.emitted) == 1
    assert props["items"][0]["value"] == "Not stopped"


def test_force_stop_reports_force_quit(plugin, procs, encoder, no_kill):
    reg = _reg(plugin)
    text, _, props = _split(_run(reg, "process_stop", {"pid": 4243, "force": True}))
    assert text.startswith("bigmem (4243)") and len(no_kill) == 1
    assert reg.emitted[-1] == ("process-manager.stopped", {"pid": 4243, "name": "bigmem", "force": True})
    assert {"label": "How", "value": "Force quit"} in props["items"]


# ── negative / oversize limits ─────────────────────────────────────────────────────────
def test_negative_limit_list_yields_stats_card_and_unchanged_text(plugin, procs, encoder, monkeypatch):
    baseline = _text_only(monkeypatch, plugin, "process_list", {"limit": -5})
    text, kind, props = _split(_run(_reg(plugin), "process_list", {"limit": -5}))
    assert text == baseline
    assert text.splitlines()[0].endswith("(sorted by cpu, showing 0)") and len(text.splitlines()) == 2
    assert kind == "keyvalue" and [i["label"] for i in props["items"]] == ["CPU", "Memory", "Busiest", "Largest"]


def test_negative_limit_find_yields_valid_card_without_rows(plugin, procs, encoder, monkeypatch):
    bc, _, _ = _mods(plugin)
    baseline = _text_only(monkeypatch, plugin, "process_find", {"query": "kid", "limit": -5})
    text, kind, props = _split(_run(_reg(plugin), "process_find", {"query": "kid", "limit": -5}))
    assert text == baseline and text.splitlines()[0] == "14 match 'kid':" and len(text.splitlines()) == 2
    assert bc.validate(kind, props) is None and "rows" not in props


@pytest.mark.parametrize(
    "name,args", [("process_list", {"limit": 500}), ("process_find", {"query": "kid", "limit": 500})]
)
def test_rows_never_exceed_the_card_cap(plugin, procs, encoder, name, args):
    bc, _, _ = _mods(plugin)
    text, kind, props = _split(_run(_reg(plugin), name, args))
    assert kind == "table" and len(props["rows"]) == bc.MAX_ROWS
    assert len(text.splitlines()) > bc.MAX_ROWS + 1  # the text table is not capped by the card
