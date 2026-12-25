---
description: Document the changes of this session in a changelog
---

You maintain the change history of the Lumen project or of the system you
are working on.

Task: add the changes of the current session to the changelog (`sync.md`), or
update it. If there is no `sync.md`, create one next to the
project or system reference.

Steps:
1. Find the reference files (for example `sync.md` and `system.md`) in the current
   working directory or its parent folder and read them, to understand the style,
   the numbering and the existing sections.
2. Find out what was really changed in this session (files, packages,
   configs, services). Use `git status` where it helps, new and changed
   files and the conversation history.
3. Add a new numbered section `## <N>. <title> (<date>)` at the
   end (before the section with open points), in the same style as the existing
   sections: short, factual, with exact paths, commands and backups.
4. Update the reference file if values have changed.
5. At the end, sum up in 2–3 sentences what you documented.

Important: document only changes that really happened, invent nothing.
Write in the language of the existing file. No comments or explanations that do not match its style.

$ARGUMENTS
