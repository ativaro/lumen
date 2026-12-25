# Lumen Desktop: shared server apps, local abilities

Source contract of the published desktop line. Current split: Notes, Projects, Code, Audio Studio, Vault and Inbox
open the private `server_notes_app.py` host through `tools_app.py`/`code_app.py`.
`server_app_window.py` uses the existing session, which is bound to the device and the account.
The logic and the interfaces of these six apps are maintained on the server.

Reader, Household, System, Files, conversations and the built-in Compose stay local.
The same goes for the microphone, speech output, handovers of files and Drive, memory,
the confirmation of system actions and the native credential broker. The native
memory editor is not a second usable Notes app.

The former native app windows, the editors for Code collections and automations, the project replica,
the local Inbox network clients and the copied offline Notes web editor are removed.
`packaging/retired-desktop-files.txt` lists only retired code files.
The user installer removes these paths and old shipped tests and bytecode.
Arch packages and standalone installers ship only the remaining runtime code.
The repositories keep matching tests; obsolete interface tests were removed.

Notebook, reference and file functions that are used in several places stay
where memory, Reader or native handovers use them. Historical
schema fields and checks that refuse prevent old Code jobs from running;
they are not a second Code runner. This clean-up of the code does not change original files, databases, backups,
credentials or existing rights.

`test_desktop_retirement.py` checks that the old modules and their imports are gone, all
server starters, the native Household, the remaining data helper and the
clean-up at an update, including stopping at a symlink and keeping data. The existing
tests for server handovers, rights, memory and files remain decisive.

## Installation, offline use and compatibility

The [user installer](../INSTALL.md) ships the current starters.
`lumen-vault` only opens the server app; local backup schedules and the local
vault are removed. `lumen-wissen --area lumen` opens the local memory, while
the normal Notes command leads to the server. Compose stays local; the private
Compose text pilot is not a server replacement for everyone.

Existing local data of Notes, Projects, Inbox and Audio is not deleted.
Installing alone does not import it automatically either.
Old handwritten notes about rooms, local project timers and
Notes folder sync do not describe a further product mode.

Regular desktop conversations, deep analyses of selected files and allowed
system actions stay available without Lumen Server. The provider that is set up
and its rights decide how the AI runs. A connected server widens
this range, without being allowed to read the local disk as a whole.
