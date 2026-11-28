# PROTO.md — process-manager plugin

Grounding for agents working in this repo. A standalone protoAgent plugin; the host
(protoAgent) is **not** in this repo and is never needed to develop or test it.

## Conventions

- **Never modify the installed copy** under `~/Library/...` (the operator's live plugin
  install). Work only in this checkout; ship through PR → green CI → release.
- **Host-free.** Host-provided packages (`fastapi`) are imported lazily inside
  `register()`; `langchain_core` and the stdlib are the only module-level imports. Tests
  load the plugin with the vendored testkit and never start protoAgent.
- **Vendored testkit is verbatim.** `tests/_plugin_testkit.py` is a byte-for-byte copy of
  protoAgent's `graph/plugins/testkit.py`. Never edit or reformat it; it is excluded from
  ruff via `extend-exclude` in `pyproject.toml`. Refresh it only by recopying.
- **Versions in lockstep.** `version` in `protoagent.plugin.yaml` and `pyproject.toml`
  must match.
- **Ruff is pinned** to `ruff==0.15.10` in `requirements-dev.txt`, and CI installs only from
  that file. An unpinned ruff drifts (0.17.x flags unchanged code), so local and CI results
  diverge. Bump the pin deliberately, in its own change, and update this line.
- Ruff settings live in this repo's `pyproject.toml` (`[tool.ruff]`), not ambient config.

## Dev commands (no host needed)

```sh
make dev     # pip install -r requirements-dev.txt (incl. pinned ruff)
make gate    # ruff check . && ruff format --check . && pytest -q && node --test tests/js/*.test.mjs
```

`make gate` is the declared board gate and mirrors `.github/workflows/ci.yml`
(Python 3.12, Node 22, ubuntu).

## Real host / DS seams

- `register(registry)` in `__init__.py` uses only: `registry.config`
  (`agent_access`), `registry.register_tool`, `registry.register_router` (page at
  `/plugins/process-manager`, bearer-gated data at `/api/plugins/process-manager`),
  `registry.emit("stopped", ...)` (topic `process-manager.stopped`),
  `registry.navigate("main")` and, guarded for older hosts, `registry.register_component`
  (kind `process-card`, `frame="component.html"`, `reads=["card/*"]`; see `cards.py`). Tools
  append a card via `graph.components.encode_component` (lazy, optional) only when the host
  accepted the kind; otherwise their text is unchanged. Tests use the testkit's `FakeRegistry`.
- The chat card frame (`views/component.html`, kind `process-card`, ADR 0118 D5) runs in a
  `sandbox="allow-scripts"` iframe: pair/ready/init handshake, `--pl-*` theme over
  postMessage, one gated `card/<pid>` read for the detail command line, and `openView main`.
  It never fetches, polls or offers a destructive action. The backend registers and serves it
  separately; `tests/js/component.test.mjs` runs its script host-free (plus a 360px check in
  headless Chrome when one is installed).
- The view (`views/index.html`) loads the host design system stylesheet at
  `<base>/_ds/plugin-kit.css` and styles with `--pl-*` tokens (no fallbacks). No copy of
  the DS or of host core modules lives here — do not add one.
- `engine.py` is stdlib-only (`ps` / `tasklist`), with optional `psutil`.
