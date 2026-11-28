"""Test bootstrap — load the plugin host-free (no protoAgent running).

Uses the vendored testkit (``_plugin_testkit.py`` — a verbatim copy of protoAgent's
``graph/plugins/testkit.py``, dropped here so the suite has zero protoAgent dependency).
It loads the plugin as a PACKAGE, so your tests can import and exercise the REAL sibling
modules — relative imports and all — not just ``register()``:

    def test_engine(plugin):
        import importlib
        engine = importlib.import_module(plugin.__name__ + ".engine")  # a deep module
        assert engine.classify([...]) == ...

``install_host_stubs()`` (run at import below) registers stand-ins for the host-only
modules (``graph.*`` / ``knowledge.*``) so a plugin module that imports them loads with no
host; monkeypatch a seam to assert its behaviour. To refresh the vendored copy after a
protoAgent upgrade, re-run ``scaffold_plugin`` or recopy ``graph/plugins/testkit.py``.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))  # so `import _plugin_testkit` resolves

from _plugin_testkit import FakeRegistry, install_host_stubs, load_plugin  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ID = "process-manager"

install_host_stubs()  # before any plugin module imports the host


@pytest.fixture
def plugin():
    """The plugin loaded as a package — ``register()`` runs and ``from <pkg> import x``
    works, so you can unit-test deep engine modules, not just registration."""
    return load_plugin(ROOT, PLUGIN_ID)


@pytest.fixture
def registry():
    """A fake registry that records what ``register()`` contributes (assert against it)."""
    return FakeRegistry()


# v0.2.0 tool-emission characterizations in ``tests/test_cards.py`` that the built-in card wiring
# (``tests/test_builtin_tool_output.py``) deliberately supersedes: tools now append one core
# ``table``/``keyvalue`` payload — never ``process-card`` — and no longer go text-only when
# ``register_component`` is missing or refused. ``test_cards.py`` is left untouched (its
# validator, builders, registration, frame route and gated ``card/<pid>`` read still pass);
# strict xfail proves these old expectations really are replaced, and an XPASS (a regression
# back to legacy emission) fails the run.
SUPERSEDED_LEGACY_EMISSION = {
    "test_refused_frame_keeps_text_only",
    "test_host_without_register_component_is_text_only",
    "test_host_predating_frame_reads_is_text_only",
    "test_host_silently_dropping_registration_is_text_only",
    "test_list_keeps_exact_prefix_and_appends_one_card",
    "test_list_rows_respect_small_and_negative_limit",
    "test_find_rows_respect_small_and_negative_limit",
    "test_find_stats_come_from_filtered_set",
    "test_find_no_matches_emits_empty_stats",
    "test_info_detail_has_no_command_and_bounded_children",
    "test_stop_outcome_card_and_unchanged_behavior",
    "test_hostile_unicode_through_the_tool_never_fails",
}


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.path.name == "test_cards.py" and item.originalname in SUPERSEDED_LEGACY_EMISSION:
            item.add_marker(
                pytest.mark.xfail(
                    strict=True,
                    reason="superseded: tools emit built-in table/keyvalue cards (test_builtin_tool_output.py)",
                )
            )
