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

The page of Chat & Meet copes without a connection, as in a browser. When only the
connection is missing, its window keeps the page on screen: the chat stays readable,
what is written is held and, while the window stays open, goes out by itself once the
session is proven again. If the window is closed before that, the words are kept
(`window.lumenKept`) and are sent by hand after reopening, as in every new window.
Until the session is proven nothing the page asks for leaves the window. Files can be
picked as before and wait in the page. A voice message cannot be started: the window
grants the microphone only with a proven session and the recorder is loaded from the
server; the page says that the connection is missing.
Closing the window asks first whenever the page holds something only it has, such as a
file or a recording. Only silence or a gateway's "no server" keeps the page on screen:
after any other answer (an error, a certificate or other TLS failure) it is covered
while the window tries again. A window opened while the server does not answer, and
the question of the launcher before it, try again by themselves until there is any
answer. Opening the chat without the server is not possible, because the window keeps
no copy of pages or chats.
A refused access, another account, a disconnected device and errors of cookies,
certificates or the renderer lock as before, without attempts of its own. After
a change of version the window does not reload the page by itself, like an
open browser tab; “Reload” on the page itself brings the new version.

The same applies to Projects, Code, Audio Studio, Vault, Inbox and Photos. The general
Compose starter stays local; the isolated Compose text pilot is not a normal
way into a server app.
