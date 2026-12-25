---
description: Check the health of the system (units, logs, disk, GPU, RAM)
---

Write a compact health report for this system.

Prefer the MCP tool **`cachyos`** (tools: `systemctl`, `journal`, `pacman`, `disk`, `gpu`, `memory`, `sensors`, `kwin`, `cmd`). Fall back to Bash only where needed.

Check:
1. **Failed units** – `systemctl` (system and user scope).
2. **Suspicious logs** – `journal` with priority `err`/`warning` of the recent past.
3. **Disk space** – `disk` for `/` and `/mnt/data`.
4. **GPU** – `gpu` (load, VRAM, temperature, power).
5. **RAM/swap and load** – `memory`.
6. **Temperatures** – `sensors`, if available.

Give the result as a short Markdown table and brief findings, in the language of the person. Mark problems with ⚠ and name one concrete next step for each. If everything is fine, say so clearly.

$ARGUMENTS
