"""Tests for process-manager — host-free."""

import asyncio
import importlib
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent

PS_MAIN = """\
    1     0     0 root      0.0  0.1   1024 10-02:03:04 Ss   /sbin/launchd
  501     1   501 alice     12.5  2.0 204800    01:02:03 S    /Applications/Foo.app/Contents/MacOS/Foo --flag
  777   501   501 alice      0.0  0.0   2048       00:09 R    python worker.py
"""
PS_COMM = """\
    1 /sbin/launchd
  501 /Applications/Foo.app/Contents/MacOS/Foo
  777 python
"""


ALL_TOOLS = {"process_list", "process_find", "process_info", "process_stop", "process_open_view"}


def _engine(plugin):
    return importlib.import_module(plugin.__name__ + ".engine")


def _row(pid, user, uid, cpu=0.0, name=None, ppid=1):
    return {
        "pid": pid,
        "ppid": ppid,
        "name": name or f"p{pid}",
        "user": user,
        "uid": uid,
        "cpu": cpu,
        "mem_mb": 1.0,
        "elapsed": "1m",
        "elapsed_s": 60,
        "command": name or f"p{pid}",
    }


def test_register_contributes_tools_and_routes(plugin, registry):
    plugin.register(registry)
    assert {t.name for t in registry.tools} == ALL_TOOLS  # default agent_access = stop
    assert registry.routers


def test_root_module_has_no_top_level_engine_import():
    src = (ROOT / "__init__.py").read_text()
    assert "_load_engine" not in src and "importlib" not in src
    top = [ln for ln in src.splitlines() if ln.startswith(("from .", "import ."))]
    assert top == []  # `from . import engine` lives inside register()


def _register(plugin, access):
    from _plugin_testkit import FakeRegistry

    reg = FakeRegistry({"agent_access": access}, plugin_id="process-manager")
    plugin.register(reg)
    return reg


def test_agent_access_stop_registers_all(plugin):
    reg = _register(plugin, "stop")
    assert {t.name for t in reg.tools} == ALL_TOOLS


def test_agent_access_read_drops_only_stop(plugin):
    reg = _register(plugin, "read")
    assert {t.name for t in reg.tools} == ALL_TOOLS - {"process_stop"}


def test_agent_access_off_registers_zero_tools(plugin):
    for value in ("off", False, "OFF"):  # YAML's bare `off` loads as False
        reg = _register(plugin, value)
        assert reg.tools == [], value
        assert reg.routers  # the operator's view + data/stop routes stay mounted


def test_agent_access_invalid_fails_closed(plugin, caplog):
    with caplog.at_level(logging.WARNING):
        reg = _register(plugin, "admin")
    assert reg.tools == [] and reg.routers
    assert "failing closed" in caplog.text
    e = _engine(plugin)
    assert e.resolve_access(None) == "stop" and e.resolve_access(" Read ") == "read"
    assert e.resolve_access(3) == "off" and e.tools_for("nope") == ()


def test_manifest_is_valid():
    m = yaml.safe_load((ROOT / "protoagent.plugin.yaml").read_text())
    assert m["id"] == "process-manager" and m["version"]
    assert m["views"][0]["path"] == "/plugins/process-manager/view"
    assert m["enabled"] is False and m["min_protoagent_version"] == "0.262.0"
    assert m["repository"] == "https://github.com/protoLabsAI/process-manager-plugin"
    assert m["config"]["agent_access"] == "stop"
    (setting,) = [s for s in m["settings"] if s["key"] == "agent_access"]
    assert setting["type"] == "select" and setting["options"] == ["stop", "read", "off"]  # "off" quoted
    assert setting["label"] and setting["description"]


def test_release_workflow_is_thin_guarded_caller():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())
    job = wf["jobs"]["release"]
    assert job["uses"] == "protoLabsAI/release-tools/.github/workflows/plugin-release.yml@v2"
    assert "github.repository == 'protoLabsAI/process-manager-plugin'" in job["if"]


def test_view_uses_ds_kit():
    html = (ROOT / "views" / "index.html").read_text()
    assert "/_ds/plugin-kit.css" in html and "/_ds/plugin-kit.js" in html
    assert "apiFetch" in html and "initPluginView" in html


def test_parse_etime(plugin):
    e = _engine(plugin)
    assert e.parse_etime("00:09") == 9
    assert e.parse_etime("01:02:03") == 3723
    assert e.parse_etime("10-02:03:04") == 10 * 86400 + 7384


def test_parse_ps(plugin):
    e = _engine(plugin)
    procs = e.parse_ps(PS_MAIN, PS_COMM)
    assert [p["pid"] for p in procs] == [1, 501, 777]
    foo = procs[1]
    assert foo["name"] == "Foo" and foo["user"] == "alice" and foo["uid"] == 501 and foo["cpu"] == 12.5
    assert foo["mem_mb"] == 200.0 and foo["ppid"] == 1 and "--flag" in foo["command"]


def test_find_and_sort(plugin):
    e = _engine(plugin)
    procs = e.parse_ps(PS_MAIN, PS_COMM)
    assert [p["pid"] for p in e.find_processes(procs, "worker")] == [777]
    assert [p["pid"] for p in e.find_processes(procs, "501")] == [501]
    assert e.sort_processes(procs, "cpu")[0]["pid"] == 501
    assert e.sort_processes(procs, "name")[0]["name"] == "Foo"


def test_protection(plugin):
    e = _engine(plugin)
    procs = e.annotate(e.parse_ps(PS_MAIN, PS_COMM))
    assert procs[0]["protected"]  # pid 1 / launchd
    assert procs[2]["protected"] is None


def test_cpu_summary_is_whole_machine_share(plugin, monkeypatch):
    e = _engine(plugin)
    procs = [_row(10, "alice", 501, cpu=500.0), _row(11, "alice", 501, cpu=428.0)]  # 928% of one core
    monkeypatch.setattr(e.os, "cpu_count", lambda: 16)
    s = e.summarize(procs)
    assert s["cpu_total"] == 928.0 and s["cpu_cores"] == 16 and s["cpu_machine_pct"] == 58.0
    assert e.cpu_label(s) == "58% of 16 cores"
    assert e.summarize([_row(1, "a", 1, cpu=4000.0)])["cpu_machine_pct"] == 100.0  # clamped


def test_cpu_summary_cpu_count_none_falls_back_to_one_core(plugin, monkeypatch):
    e = _engine(plugin)
    monkeypatch.setattr(e.os, "cpu_count", lambda: None)
    s = e.summarize([_row(1, "a", 1, cpu=37.4)])
    assert s["cpu_cores"] == 1 and s["cpu_machine_pct"] == 37.4
    assert e.cpu_label(s) == "37% of 1 core"
    empty = e.summarize([])
    assert empty["count"] == 0 and empty["cpu_machine_pct"] == 0.0 and empty["top_cpu"] is None


def test_process_list_tool_shows_machine_share(plugin, registry, monkeypatch):
    e = _engine(plugin)
    monkeypatch.setattr(e, "list_processes", lambda: [_row(4242, "alice", 501, cpu=928.0, name="hog")])
    monkeypatch.setattr(e, "current_user", lambda: "alice")
    monkeypatch.setattr(e, "current_uid", lambda: 501)
    monkeypatch.setattr(e.os, "cpu_count", lambda: 16)
    plugin.register(registry)
    tool = next(t for t in registry.tools if t.name == "process_list")
    out = asyncio.run(tool.ainvoke({}))
    assert out.startswith("1 processes · CPU 58% of 16 cores · memory") and "hog" in out


def test_ownership_other_user_rows(plugin):
    e = _engine(plugin)
    procs = e.annotate([_row(900, "root", 0), _row(901, "alice", 501), _row(902, "", None)], user="alice", uid=501)
    root, mine, unknown = procs
    assert root["owned"] is False and root["owner_note"] == "owned by root"
    assert mine["owned"] is True and mine["owner_note"] is None
    assert unknown["owned"] is None and unknown["owner_note"] is None  # e.g. plain tasklist


def test_ownership_uid_beats_truncated_or_numeric_name(plugin):
    e = _engine(plugin)
    long_name, numeric = e.annotate(
        [_row(910, "verylongus", 501), _row(911, "501", None)], user="verylongusername", uid=501
    )
    assert long_name["owned"] is True  # ps truncated the name; uid still matches
    assert numeric["owned"] is True  # ps printed the uid in the user column


def test_ownership_agent_running_as_root_keeps_own_rows(plugin):
    e = _engine(plugin)
    root_row, user_row = e.annotate([_row(920, "root", 0), _row(921, "alice", 501)], user="root", uid=0)
    assert root_row["owned"] is True and root_row["owner_note"] is None
    assert user_row["owned"] is False and user_row["owner_note"] == "owned by alice"


def test_protection_precedes_ownership(plugin):
    e = _engine(plugin)
    pid1, ws = e.annotate(
        [_row(1, "root", 0, ppid=0), _row(930, "alice", 501, name="WindowServer")], user="alice", uid=501
    )
    assert pid1["protected"] and pid1["owned"] is False  # both set; the view/stop check protected first
    assert ws["protected"] == "critical system process" and ws["owned"] is True


def test_stop_refuses_other_users_process(plugin, monkeypatch):
    e = _engine(plugin)
    monkeypatch.setattr(e, "list_processes", lambda: [_row(940, "root", 0, name="rootd")])
    monkeypatch.setattr(e, "current_user", lambda: "alice")
    monkeypatch.setattr(e, "current_uid", lambda: 501)
    monkeypatch.setattr(e.os, "kill", lambda *a: pytest.fail("must not signal another user's process"))
    res = e.stop_process(940)
    assert not res["ok"] and "owned by root" in res["message"]


def test_snapshot_only_mine_uses_ownership(plugin, monkeypatch):
    e = _engine(plugin)
    monkeypatch.setattr(e, "list_processes", lambda: [_row(950, "root", 0), _row(951, "alice", 501)])
    monkeypatch.setattr(e, "current_user", lambda: "alice")
    monkeypatch.setattr(e, "current_uid", lambda: 501)
    snap = e.snapshot(only_mine=True)
    assert [p["pid"] for p in snap["processes"]] == [951] and snap["user"] == "alice"


def test_live_list_includes_self(plugin):
    e = _engine(plugin)
    procs = e.annotate(e.list_processes())
    me = next(p for p in procs if p["pid"] == os.getpid())
    assert me["protected"] and me["owned"] is True  # live uid/user match for our own process


def test_stop_refuses_self(plugin):
    e = _engine(plugin)
    res = e.stop_process(os.getpid())
    assert not res["ok"] and "Refused" in res["message"]


def test_stop_real_child(plugin):
    e = _engine(plugin)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        time.sleep(0.3)
        res = e.stop_process(child.pid, force=False, wait_s=0.1)
        assert res["ok"], res
        child.wait(timeout=5)
        assert child.returncode is not None
    finally:
        if child.poll() is None:
            child.kill()


def test_stop_tool_reports_missing_pid(plugin, registry):
    plugin.register(registry)
    stop = next(t for t in registry.tools if t.name == "process_stop")
    out = asyncio.run(stop.ainvoke({"pid": 999999}))
    assert "No process" in out
