"""The number on the icon of Lumen Chat & Meet: the chats with something new, counted from the notices this desktop holds
(a chat can have several) and handed to the service after each synchronization of the connector. The task manager
that draws the number is Plasma's own and not under test; the signal the service sends is (test_lumen_service.py)."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import lumen_connect
import notification_sync
from lumen_notifications import change, snapshot

CONFIG = {"server": "https://server.test", "device_id": "device"}
USER = "00000000-0000-0000-0000-000000000001"
PROFILE = {"notification_protocol": 1, "user_id": USER, "capabilities": ["notifications", "chat"]}
NOW = datetime.now(timezone.utc)


def chat_id(number):
    return f"00000000-0000-0000-0000-{number:012d}"


def chat(number, in_chat=None, **extra):
    """The Server's notice of one chat: by default the chat is `number`, its newest message the same."""
    origin = dict(kind="chat", id=chat_id(in_chat or number), item_ref=str(number))
    return notice(number, origin, title="Neue Nachricht", **extra)


def notice(number, origin, **extra):
    row = dict(id=number, title="Etwas", body="", kind="message", task_id=None, read=False, archived=False,
               snoozed_until=None, state_revision=1, created=NOW.isoformat(), updated=NOW.isoformat(), origin=origin)
    return {**row, **extra}


class ChatCountTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "notifications.sqlite3"
        self.enterContext(patch.dict(os.environ, {"LUMEN_TOOLS_DATA": directory.name + "/tools"}))
        self.enterContext(patch("lumen_connect.read_config", return_value=CONFIG))
        self.enterContext(patch.object(notification_sync, "_profile", None))
        self.enterContext(patch("notification_sync.toast"))
        self.rows, self.announced = [], []

    def server(self, config, url, body=None):
        if body:  # the person's own click on its way back
            row = next(r for r in self.rows if url.endswith(f"/{r['id']}"))
            row.update({k: v for k, v in body.items() if k != "revision"}, state_revision=body["revision"] + 1)
            return dict(row)
        after = int(url.split("after=")[1])
        return {"items": [dict(r) for r in self.rows if r["id"] > after][:100], "next": None}

    def run_sync(self, profile=PROFILE, changed=False):
        run = notification_sync.changed if changed else notification_sync.synchronize
        args = (CONFIG, self.server, self.path) if changed else (CONFIG, profile, self.server, self.path)
        run(*args, announce=self.announced.append)

    def read_elsewhere(self, number):
        row = next(r for r in self.rows if r["id"] == number)
        row.update(read=True, state_revision=row["state_revision"] + 1, updated=(NOW + timedelta(seconds=5)).isoformat())

    def test_only_chats_with_something_new_count(self):
        self.rows[:] = [
            chat(1), chat(2),                                  # two chats with something new
            chat(3, read=True), chat(4, archived=True),        # read, put away
            chat(5, snoozed_until=(NOW + timedelta(hours=1)).isoformat()),  # not before it wakes
            chat(6, resolved=True),                            # done
            notice(7, {}),                                     # a notice of the Server's, no chat
        ]
        notification_sync.synchronize(CONFIG, PROFILE, lambda *_, **__: {"items": [], "next": None}, self.path)
        notification_sync.synchronize(CONFIG, PROFILE, self.server, self.path)
        counted = snapshot(self.path, wake=False)
        self.assertEqual((counted["unread"], counted["chat_unread"]), (3, 2))

    def test_a_chat_message_read_elsewhere_takes_its_popup_back(self):
        self.rows[:] = [chat(1), chat(2), notice(3, {})]
        self.run_sync()
        shown = {row["target"].rsplit("/", 1)[-1]: row["id"] for row in snapshot(self.path, wake=False)["items"]}
        with patch("chat_reply.close") as close:
            self.run_sync(changed=True)
            close.assert_not_called()
            for number in (1, 3):
                self.read_elsewhere(number)
            self.run_sync(changed=True)
        close.assert_called_once_with(shown["1"])

    def test_a_chat_counts_once_whatever_waits_in_it(self):
        # The Server keeps a notice for what is new in a chat, one for being named in it, and one for each call of it.
        call = dict(kind="chat", id=chat_id(1), meeting="00000000-0000-0000-0000-0000000000a1")
        self.rows[:] = [chat(1), chat(2, in_chat=1), notice(3, call, title="Besprechung"), chat(4)]
        self.run_sync()
        counted = snapshot(self.path, wake=False)
        self.assertEqual((counted["unread"], counted["chat_unread"], self.announced[-1]), (4, 2, 2))
        # The person reads chat 1: the Server settles all three of its notices (as `settle` and `meetings` do).
        for row in self.rows[:3]:
            row.update(read=True, resolved=True, state_revision=2, updated=(NOW + timedelta(seconds=5)).isoformat())
        self.run_sync(changed=True)
        self.assertEqual((snapshot(self.path, wake=False)["chat_unread"], self.announced[-1]), (1, 1))

    def test_the_number_is_the_messages_where_the_server_counts_them(self):
        self.rows[:] = [chat(1), chat(2)]
        for number in (7, 0):
            with patch("notification_sync.snapshot", side_effect=AssertionError("the Server's number holds")):
                notification_sync.synchronize(CONFIG, PROFILE, lambda *args: {**self.server(*args), "chat_unread": number},
                                              self.path, announce=self.announced.append)
        self.assertEqual(self.announced, [7, 0])

    def test_the_number_is_announced_after_every_synchronization(self):
        self.rows[:] = [chat(1), chat(2), notice(3, {})]
        notification_sync.synchronize(CONFIG, PROFILE, lambda *_, **__: {"items": [], "next": None}, self.path,
                                      announce=self.announced.append)
        self.run_sync()
        self.assertEqual(self.announced, [0, 2])
        # The same again: said again, so that a task manager that came later still gets it.
        self.run_sync()
        self.assertEqual(self.announced, [0, 2, 2])
        # Read in the chat, on the Server: the next run lowers it, the report of a change as well.
        self.read_elsewhere(1)
        self.run_sync(changed=True)
        self.assertEqual(self.announced[-1], 1)
        # A new chat with something new.
        self.rows.append(chat(4))
        self.run_sync(changed=True)
        self.assertEqual(self.announced[-1], 2)
        # Read here, in the center: the number drops with the next run, which also sends the click to the Server.
        identity = next(r["id"] for r in snapshot(self.path, wake=False)["items"] if r["external_id"] == "2")
        change(identity, "read", self.path)
        self.run_sync()
        self.assertEqual(self.announced[-1], 1)

    def test_a_desktop_that_no_longer_has_chat_or_notices_announces_nothing_waiting(self):
        self.rows[:] = [chat(1), chat(2)]
        notification_sync.synchronize(CONFIG, PROFILE, lambda *_, **__: {"items": [], "next": None}, self.path)
        self.run_sync()
        self.assertEqual(self.announced, [2])
        self.run_sync({**PROFILE, "capabilities": ["notifications"]})   # without Chat & Meet the notices go to the browser
        self.assertEqual(self.announced[-1], 0)
        self.run_sync()
        self.assertEqual(self.announced[-1], 2)
        self.run_sync({**PROFILE, "capabilities": ["chat"]})            # without notices there is no list to count
        self.assertEqual(self.announced[-1], 0)

    def test_without_an_announcer_the_synchronization_says_nothing(self):
        self.rows[:] = [chat(1)]
        notification_sync.synchronize(CONFIG, PROFILE, self.server, self.path)
        self.assertEqual(self.announced, [])


class AnnounceTest(unittest.TestCase):
    def test_the_connector_hands_the_number_to_the_service_and_a_missing_service_stops_nothing(self):
        with patch("lumen_service.ask", return_value={"sent": True}) as ask:
            lumen_connect.announce_chat(3)
        ask.assert_called_once_with({"op": "launcher.count", "app": "lumen-chat", "count": 3}, timeout=2)
        for error in (OSError("no service"), TimeoutError(), ValueError("refused")):
            with patch("lumen_service.ask", side_effect=error):
                lumen_connect.announce_chat(3)

    def test_the_number_goes_with_the_pairing(self):
        asked = []
        with patch("lumen_service.ask", side_effect=lambda request, **_: asked.append(request["op"]) or {"ok": True}):
            lumen_connect.forget_kept()
        self.assertEqual(sorted(asked), ["kept.forget", "launcher.count"])


if __name__ == "__main__":
    unittest.main()
