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
  (kind `process-card`, `frame="component.html"`, `reads=["card/*"]`; see `cards.py`). Tests
  use the testkit's `FakeRegistry`.
- **Chat cards (built-in, v0.3.0 option 2B).** `process_list` / `process_find` /
  `process_info` / `process_stop` return their unchanged model-facing text plus exactly one
  final `graph.components.encode_component` payload of a host **core** kind (`table` or
  `keyvalue`, built and strictly validated in `builtin_cards.py`). The only seam is the
  encoder (imported lazily, optional): no encoder, no card for the result (zero-match find,
  unknown PID), or any build/validate/encode failure → exactly the original text. Built-in
  output never depends on `register_component` or the legacy kind being accepted. Card rows
  are capped at 10 by `builtin_cards`' own limit clamp (negative → 0 → stats keyvalue); the
  text table's `limit` handling is separate. Characterized by
  `tests/test_builtin_tool_output.py` (stub encoder, no core copies), which also pins each
  tool's text-only output and description by sha256 so card shaping can't change what the
  model reads.
- **Built-in table fit at 360px.** The host renders `table` as `div.chat-comp.chat-comp-table`
  > `div.chat-comp-title` > DS `table.pl-table` (bottom `caption` source), and `.chat-comp` has
  `overflow-x: auto`, so an over-wide table shows as a cut-off column. The plugin cannot inject
  CSS, so fit comes from payload shaping in `builtin_cards.py` only: the `Mem` header, U+200B
  wrap points every `LABEL_RUN` (6) characters in the Process column (the browser only breaks
  where it must), and short CPU (`>9999%` cap) / Memory (`TB`, `>999 TB` cap) cells. All
  bd-op6ir validator rules still hold. `tests/js/builtin_table_360.test.mjs` proves it in
  headless Chrome: hostile 10-row `process_list` / `process_find` tables and a long-command
  `process_info` keyvalue, built by running python against the real `builtin_cards.py`, are
  rendered with markup mirrored from the pinned sources below inside a 360px phone column with an
  assumed **16px transcript gutter on each side** (a 328px card). It asserts every th/td (and
  its text) lies inside the `.chat-comp` content box, `scrollWidth <= clientWidth`, CPU/Memory
  text is fully visible, and the keyvalue card stays within 360px. **Network inputs, fetched at
  test time (nothing is copied into the repo):** `npm pack` + `tar -xzf` of
  `@protolabsai/ui-css@0.76.0` (`.pl-table` rules), `@protolabsai/design@0.14.1` (the `--pl-*`
  tokens ui-css 0.76.0 pins; without them the card padding resolves to 0) and
  `@protolabsai/ui@0.76.0` (`src/data.tsx`, the DS `Table` markup); and raw GitHub fetches of
  protoAgent v0.263.0 (`824d1ea0ad69d587c5d4ccc7ec33b2d6fe9200dd`)
  `apps/web/src/chat/chat-component.css` and `ChatComponent.tsx`. The test checks that the
  mirrored markup still matches those sources. It needs Chrome (`CHROME_PATH` or the standard
  paths; ubuntu-latest has `/usr/bin/google-chrome`), python (`PYTHON`, `python3` or
  `python`), npm and network. **With `CI` set, any missing input fails the test; it skips only
  locally.**
- **Legacy `process-card` (v0.2.0) is retained for chat history only.** `cards.register`,
  the public `component.html` page and the gated `card/<pid>` read stay so cards already in
  old transcripts keep rendering; new tool results never emit `process-card` (the host
  accepts only one final payload). `cards.attach` is unused by the tools but kept.
- The legacy chat card frame (`views/component.html`, kind `process-card`, ADR 0118 D5) runs in a
  `sandbox="allow-scripts"` iframe: pair/ready/init handshake, `--pl-*` theme over
  postMessage, one gated `card/<pid>` read for the detail command line, and `openView main`.
  It never fetches, polls or offers a destructive action. The backend registers and serves it
  separately; `tests/js/component.test.mjs` runs its script host-free (plus a 360px check in
  headless Chrome when one is installed).
- The view (`views/index.html`) loads the host design system stylesheet at
  `<base>/_ds/plugin-kit.css` and styles with `--pl-*` tokens (no fallbacks). No copy of
  the DS or of host core modules lives here — do not add one.
- `engine.py` is stdlib-only (`ps` / `tasklist`), with optional `psutil`.
