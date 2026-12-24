# Process Manager — see and manage this machine's processes

A **protoAgent plugin** that shows what is running on the machine and lets you (and, if you
allow it, the agent) stop a runaway process — like Activity Monitor / Task Manager, inside
the console.

## Install

Needs protoAgent **0.262.0 or newer**. Run from your protoAgent checkout, or use
**Settings → Plugins** in the console:

```sh
python -m server plugin install https://github.com/protoLabsAI/process-manager-plugin
```

It installs **disabled**. Enable it in **Settings → Plugins**.

## What it does

- A **Processes** console view: a sortable, searchable process table (name, PID, user, CPU,
  memory, running time), summary cards, auto-refresh, and **Stop** / **Force quit** buttons
  behind a confirmation dialog.
- Agent tools: `process_list`, `process_find`, `process_info`, `process_stop`,
  `process_open_view`, plus a skill telling the agent to look first and confirm before stopping.
- **CPU is shown as a share of the whole machine.** Per-process CPU is % of one core (the
  `ps`/`psutil` convention, so a busy process can read 300%); the summary divides the total
  by the core count — e.g. **58% of 16 cores**.

## Safety

- **Protected processes are always refused** (tools, API and view): PID ≤ 1, critical OS
  processes (`launchd`, `WindowServer`, `systemd`, `csrss.exe`, …) and this agent's own process
  and the app running it.
- **Only this agent's own account's processes are stoppable** (except on Windows without
  `psutil`: the owner is unknown there, so Stop is allowed on any unprotected process).
   Another user's rows (e.g.
  root's, when the agent runs as you) show a muted *owned by root* note instead of buttons,
  and the API/tool refuse them. Ownership is matched by effective uid, so an agent running as
  root keeps Stop on root's processes. Protection wins over ownership.
- Stop sends SIGTERM (`taskkill`); Force quit sends SIGKILL (`taskkill /F`) and loses unsaved work.
- The view page is public chrome (an iframe can't carry a bearer); every data and stop
  route is under the bearer-gated `/api/plugins/process-manager`.
- **The agent's confirmation is an instruction, not a lock.** The skill and tool description tell
  it to confirm before stopping. No code enforces that. Set `agent_access: read` if the agent
  must not stop anything.
- Off by default (`enabled: false`): enable it deliberately.

## Agent access

`agent_access` (Settings ▸ Plugins ▸ Process Manager) decides which tools the agent gets:

| Value | Agent tools |
|---|---|
| `stop` (default) | all five, including `process_stop` |
| `read` | list / find / info / open view — no `process_stop` |
| `off` | none |

Any unrecognized value fails closed to `off`. It gates the **agent** only — your Stop /
Force quit buttons in the view keep working at every level.

## Optional: psutil

The engine is standard library only: it reads `ps` (macOS/Linux) or `tasklist` (Windows).
If [`psutil`](https://pypi.org/project/psutil/) is installed (declared as an optional
`requires_pip`), it is used instead for richer, cross-platform data (e.g. owners and CPU on
Windows, where plain `tasklist` reports neither).

## Develop

```sh
pip install -r requirements-dev.txt   # pins ruff==0.15.10
make gate                             # = the CI checks below
# ruff check . && ruff format --check .
# pytest -q
# node --test tests/js/*.test.mjs
```
