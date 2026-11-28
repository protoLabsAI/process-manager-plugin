"""Tests for process-manager — host-free."""

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

PS_MAIN = """\
    1     0 root      0.0  0.1   1024 10-02:03:04 Ss   /sbin/launchd
  501     1 josh     12.5  2.0 204800    01:02:03 S    /Applications/Foo.app/Contents/MacOS/Foo --flag
  777   501 josh      0.0  0.0   2048       00:09 R    python worker.py
"""
PS_COMM = """\
    1 /sbin/launchd
  501 /Applications/Foo.app/Contents/MacOS/Foo
  777 python
"""


def _engine(plugin):
    return plugin.engine


def test_register_contributes_tools_and_routes(plugin, registry):
    plugin.register(registry)
    names = {t.name for t in registry.tools}
    assert {"process_list", "process_find", "process_info", "process_stop", "process_open_view"} <= names
    assert registry.routers


def test_manifest_is_valid():
    m = yaml.safe_load((ROOT / "protoagent.plugin.yaml").read_text())
    assert m["id"] == "process-manager" and m["version"]
    assert m["views"][0]["path"] == "/plugins/process-manager/view"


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
    assert foo["name"] == "Foo" and foo["user"] == "josh" and foo["cpu"] == 12.5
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


def test_live_list_includes_self(plugin):
    e = _engine(plugin)
    procs = e.annotate(e.list_processes())
    me = next(p for p in procs if p["pid"] == os.getpid())
    assert me["protected"]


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
