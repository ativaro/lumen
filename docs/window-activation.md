# Bring existing Lumen windows to the front

Starting an app again normally brings its existing window to the front, restores it if it was
minimized, and keeps tabs, a maximized view and open input.
A modal dialog stays the active partner. On KDE the
window is activated through KWin; PID and Lumen app ID
limit the target. If the window is on another virtual desktop,
KWin switches there. Other desktops use the normal Qt activation.

`files/lumen_activation.py` bundles this way for the desktop, search, System/Sound,
local tool windows and the hosts of server apps, and for Files, the updater and Companion.
An activation confirms nothing.

Files, the updater and Companion reserve a D-Bus service before they build
their window. Further starts reach the existing window, also while
it is being built. Tool windows still use their private socket endpoints
and library locks; the lock is now taken before the window is built.
A second start waits a limited time for the first instead of creating second background jobs
and an unnecessary window in between.

A file or folder that is passed explicitly opens in Files in
an additional tab; `--select` also supports local file URIs.
Explicit links to tasks, areas and handovers keep their navigation.
Deliberately new conversations and single dialogs for sharing or recording keep
their own windows. The KDE notification centre stays a panel.
