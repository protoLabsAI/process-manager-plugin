"""Config/version coherence — guards against CI drifting from the local gate."""

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
RUFF_PIN = "0.15.10"


def _pyproject():
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def _requirements():
    lines = (ROOT / "requirements-dev.txt").read_text().splitlines()
    return [ln.split("#", 1)[0].strip() for ln in lines if ln.split("#", 1)[0].strip()]


def test_ruff_excludes_vendored_testkit():
    ruff = _pyproject()["tool"]["ruff"]
    excluded = ruff.get("extend-exclude", []) + ruff.get("exclude", [])
    assert "tests/_plugin_testkit.py" in excluded


def test_manifest_and_pyproject_versions_match():
    manifest = yaml.safe_load((ROOT / "protoagent.plugin.yaml").read_text())
    assert str(manifest["version"]) == _pyproject()["project"]["version"]


def test_requirements_dev_pins_ruff():
    ruff = [r for r in _requirements() if re.match(r"ruff\b", r)]
    assert ruff == [f"ruff=={RUFF_PIN}"]


def test_ci_installs_ruff_only_from_requirements():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    runs = [s["run"] for s in ci["jobs"]["test"]["steps"] if "run" in s]
    installs = [r.split("#", 1)[0] for r in runs if "pip install" in r]
    assert installs, "CI must install dev deps"
    for cmd in installs:
        assert "-r requirements-dev.txt" in cmd
        assert not re.search(r"\bruff\b", cmd), f"unpinned ruff in CI install: {cmd!r}"


def _ci_checks():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    runs = [s["run"].split("#", 1)[0].strip() for s in ci["jobs"]["test"]["steps"] if "run" in s]
    return [r for r in runs if "pip install" not in r]


def _make_gate():
    lines = (ROOT / "Makefile").read_text().splitlines()
    start = lines.index("gate:") + 1
    recipe = []
    for ln in lines[start:]:
        if not ln.startswith("\t"):
            break
        recipe.append(ln.strip())
    return recipe


def test_make_gate_matches_ci_checks():
    assert _make_gate() == _ci_checks()


def test_version_is_0_3_0_in_both_files():
    # v0.1.0 and v0.2.0 are already public and must never move; the built-in cards ship as 0.3.0.
    manifest = yaml.safe_load((ROOT / "protoagent.plugin.yaml").read_text())
    assert str(manifest["version"]) == _pyproject()["project"]["version"] == "0.3.0"
