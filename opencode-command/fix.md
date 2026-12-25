---
description: Diagnose and fix a system problem (services, logs, disk, GPU)
---

Help to diagnose and fix a system problem.

Steps:
1. **Understand**: first say in one sentence which symptom is to be fixed (from `$ARGUMENTS` and the context).
2. **Diagnose**: collect evidence with a purpose — use the MCP tool **`cachyos`** (`systemctl`, `journal`, `pacman`, `disk`, `gpu`, `memory`, `kwin`, `cmd`) and system tools where needed (`journalctl`, the system's own D-Bus CLI, the package manager).
3. **Hypothesis**: name the most likely cause and what speaks against it.
4. **Fix**: propose the smallest reversible change. Name exact commands and paths. For system changes: make a backup.
5. **Verify**: how do we check that it is fixed?

Read existing reference files (for example `system.md`/`sync.md` in the current
or a parent directory) before you assume anything.

Safety: no destructive commands without asking. Before touching packages and
system files always make a backup and get a short confirmation. Never restart the D-Bus.
Answer in the language of the person.

$ARGUMENTS
