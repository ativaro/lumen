#!/usr/bin/env python3
# Lumen native desktop KRunner entry point.

import os
import subprocess

import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

DBusGMainLoop(set_as_default=True)

OBJPATH = "/runner"
IFACE = "org.kde.krunner1"
BUSNAME = "org.lumen.runner"

TRIGGERS = ("lumen ", "ai ", "oc ", "opencode ", "? ")


def result_subtext():
    # This result is presented by KRunner. Use its UI language without loading Qt.
    language = os.environ.get("LUMEN_LANGUAGE")
    if language not in ("de", "en"):
        language = GLib.get_language_names()[0].lower().split("_", 1)[0].split(".", 1)[0]
    return "Mit Lumen besprechen" if language == "de" else "Discuss with Lumen"


def build_command(prompt):
    app = os.path.join(os.path.dirname(os.path.realpath(__file__)), "lumen-agent-app")
    return [app, "--prompt=" + prompt]


class Runner(dbus.service.Object):
    def __init__(self):
        dbus.service.Object.__init__(
            self, dbus.service.BusName(BUSNAME, dbus.SessionBus()), OBJPATH
        )

    @dbus.service.method(IFACE, in_signature="s", out_signature="a(sssida{sv})")
    def Match(self, query):
        q = query.strip()
        low = q.lower()
        prefix = next((p for p in TRIGGERS if low.startswith(p)), None)
        if prefix is None:
            return []
        prompt = q[len(prefix):].strip()
        if not prompt:
            return []
        return [
            (
                prompt,
                f"Lumen: {prompt}",
                "lumen",
                100,  # QueryType (custom/free)
                1.0,  # relevance
                {"subtext": result_subtext(), "category": "Lumen"},
            )
        ]

    @dbus.service.method(IFACE, out_signature="a(sss)")
    def Actions(self):
        return []

    @dbus.service.method(IFACE, in_signature="ss")
    def Run(self, matchId, actionId):
        subprocess.Popen(build_command(matchId))


if __name__ == '__main__':
    runner = Runner()
    GLib.MainLoop().run()
