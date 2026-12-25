# Lumen Notes on the desktop

Lumen Notes uses the same running server interface and the same
data as Lumen Server. `tools_app.py` → `server_notes_app.py` →
`server_app_window.py` opens it with the existing device connection.
Permissions and revocation still apply; without a connection there is no
second local note editor and no separate Notes sync.

The server components that were copied earlier, the offline WebChannel editor and its
build script are removed. The interface is developed and provided on the server
only. The local memory editor stays, independent
of it. Details: [what the desktop is responsible for](desktop-retirement.md).

The shared host renews its app session, which is limited to 15 minutes, one
minute before it ends over the existing native device connection. A session that has only
run out of time can also be checked again in the same window;
editor, cookie and CSRF token stay. The renewal contains no
change of content and repeats no write request. Server, account, device,
app and current releases are checked again. It cannot undo signing out, a rotated session
or a revocation. A write request sent by the program itself whose
outcome is unknown stays locked.
What the page itself writes locks nothing: the window never sends anything again,
and the page behaves as in the browser.

The clock of the window counts standby too, so after waking up the session is renewed before the
first request. A single failure locks nothing: only the third
failed session request in a row locks the window. It then tries again by itself
every five seconds as long as the session can be renewed, and comes back without a
click; meanwhile the page is only frozen. Audio Studio, Vault and a
running meeting are discarded when the window locks and loaded again afterwards.
A refused access, another account, a disconnected device and errors of cookies,
certificates or the renderer lock as before, without attempts of its own. After
a change of version the window does not reload the page by itself, like an
open browser tab; “Reload” on the page itself brings the new version.

The same applies to Projects, Code, Audio Studio, Vault, Inbox and Photos. The general
Compose starter stays local; the isolated Compose text pilot is not a normal
way into a server app.
