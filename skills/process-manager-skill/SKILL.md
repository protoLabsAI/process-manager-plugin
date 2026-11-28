---
name: process-manager-skill
description: Use when the operator asks what is running on their machine, what is eating CPU or memory, to find a process, or to stop / kill / force-quit one. Covers the process_* tools and the Processes view.
---

# Managing processes

1. **Look first.** `process_list(sort_by="cpu"|"memory")` for "what's slow / hogging";
   `process_find("<name>")` to locate a specific app or PID.
2. **Inspect when unsure.** `process_info(pid)` shows the full command, owner, parent and
   children. Check children before stopping a parent: they usually go with it.
3. **Confirm before stopping.** Stopping is destructive. Unless the operator already named the
   exact process, tell them the name + PID and get a yes first.
4. **Stop gently, then force.** `process_stop(pid)` asks it to quit. Only if it is still running
   and the operator agrees, `process_stop(pid, force=True)` — unsaved work is lost.
5. **Protected processes are refused** (PID 1, core OS processes, this agent and the app
   hosting it). Don't try to work around it; say why it was refused.
6. Other users' processes (e.g. "owned by root") are refused, as is "Permission denied"; say so — don't escalate.
   If `process_stop` is missing, the operator set Agent access to `read`/`off`: point them to the view.
7. For browsing, `process_open_view()` opens the Processes view (search, sort, Stop / Force quit).
