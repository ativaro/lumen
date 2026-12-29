import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lumen_notifications import change, publish, snapshot


def nothing_there(*_, **__):
    """The Server's answer to the first run of a pairing that has no notices yet: what comes later pops up."""
    return {"items": [], "next": None}


class NotificationTest(unittest.TestCase):
    def test_mark_all_read_preserves_muted_archived_and_snoozed_notices(self):
        from lumen_notifications import database, mark_visible_read, set_preference
        with tempfile.TemporaryDirectory() as tmp, patch("lumen_notifications.toast"):
            path=Path(tmp)/"notices.db"
            active=publish("Inbox","a","Visible",path=path)
            hidden=publish("Silent","b","Muted",path=path)
            archived=publish("Calendar","c","Archived",path=path)
            later=publish("Projects","d","Snoozed",path=path)
            set_preference("Silent","muted",path)
            change(archived,"archive",path);change(later,"later",path)
            mark_visible_read(path)
            with database(path) as db:
                state=dict(db.execute("SELECT id,read FROM notifications"))
            self.assertEqual(state,{active:1,hidden:0,archived:0,later:0})

    def test_notes_name_preserves_existing_notification_identity_and_mute(self):
        from lumen_notifications import database, set_preference

        with tempfile.TemporaryDirectory() as directory, patch("lumen_notifications.toast"):
            path = Path(directory) / "notifications.sqlite3"
            first = publish("Lumen Wissen", "sync", "Synthetic notice", path=path)
            self.assertEqual(snapshot(path=path, wake=False)["items"][0]["source"], "Lumen Notes")
            second = publish("Lumen Wissen", "sync", "Synthetic notice", revision=2, path=path)
            self.assertEqual(first, second)
            set_preference("Lumen Wissen", "muted", path=path)
            self.assertEqual(snapshot(path=path, wake=False)["items"], [])
            with database(path) as db:
                self.assertEqual(db.execute("SELECT source FROM notifications").fetchone()["source"], "Lumen Wissen")

    def test_game_context_and_restoration_receipt_precedes_tray_change(self):
        import json
        import subprocess
        from types import SimpleNamespace

        from lumen_notifications import configure_popups, popup_context

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("PySide6.QtCore.QSettings") as settings,
        ):
            settings.return_value.value.side_effect = lambda key, default, **kwargs: (
                default
            )
            with patch("lumen_hardware.activity", return_value=["Steam-Spiel"]):
                self.assertTrue(popup_context()["gaming"])
            with patch("lumen_hardware.activity", return_value=["OBS geöffnet"]):
                self.assertFalse(popup_context()["gaming"])
            path = Path(directory) / "notifications.sqlite3"

            def execute(*args, **kwargs):
                if "filter(w=>items(w)" in args[0][-1]:
                    return SimpleNamespace(stdout="[12,34]")
                self.assertEqual(
                    json.loads(path.with_name("notification-trays.json").read_text()),
                    [12, 34],
                )
                raise subprocess.CalledProcessError(1, args[0])

            with (
                patch("lumen_notifications.location", return_value=path),
                patch("lumen_notifications.subprocess.run", side_effect=execute),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                configure_popups(True)
            settings.return_value.setValue.assert_not_called()

    def test_retention_starts_at_archive_and_preserves_pending_server_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notifications.sqlite3"
            with patch("lumen_notifications.time.time", return_value=1000):
                identity = publish("Lumen", "old", "Result", popup=False, path=path)
            with patch("lumen_notifications.time.time", return_value=4000000):
                change(identity, "archive", path)
                self.assertEqual(len(snapshot(path)["items"]), 1)
            with patch("lumen_notifications.time.time", return_value=7000000):
                self.assertEqual(snapshot(path)["items"], [])

    def test_reminder_survives_restart_and_only_wakes_once(self):
        from lumen_notifications import remind

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("lumen_notifications.time.time", return_value=1000),
        ):
            path = Path(directory) / "notifications.sqlite3"
            one = remind("Prüfen", "1970-01-01T00:30:00+00:00", "reminder", path)
            self.assertEqual(
                one, remind("Prüfen", "1970-01-01T00:30:00+00:00", "reminder", path)
            )
            with self.assertRaises(ValueError):
                remind("Prüfen", "1970-01-01T00:30:00", "bad", path)
            with self.assertRaises(ValueError):
                remind(
                    "Andere Erinnerung", "1970-01-01T00:30:00+00:00", "reminder", path
                )
            self.assertEqual(snapshot(path)["unread"], 0)
            with (
                patch("lumen_notifications.time.time", return_value=1900),
                patch("lumen_notifications.toast") as toast,
            ):
                self.assertEqual(snapshot(path)["unread"], 1)
                snapshot(path)
                self.assertEqual(toast.call_count, 1)

    def test_replay_revision_account_isolation_and_dismissal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notifications.sqlite3"

            def send(**kwargs):
                return publish(
                    "Lumen Projekte",
                    "run-1",
                    "Ergebnis",
                    popup=False,
                    path=path,
                    **kwargs,
                )

            identity = send()
            self.assertEqual(send(), identity)
            change(identity, "read", path)
            send()
            self.assertEqual(snapshot(path)["unread"], 0)
            send(revision=2)
            self.assertEqual(snapshot(path)["unread"], 1)
            send(revision=1)
            self.assertEqual(snapshot(path)["items"][0]["revision"], 2)
            change(identity, "later", path)
            self.assertEqual(snapshot(path)["unread"], 0)
            change(identity, "now", path)
            change(identity, "archive", path)
            self.assertTrue(snapshot(path)["items"][0]["archived"])
            second = send(scope="server:other-user")
            self.assertNotEqual(second, identity)
            self.assertEqual(
                len(snapshot(path)["items"]), 1
            )  # Unattached accounts are not visible.
            with self.assertRaises(ValueError):
                change(identity + ";id", "open", path)
            with self.assertRaises(ValueError):
                change(identity, "shell", path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with sqlite3.connect(path) as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM notifications").fetchone()[0], 2
                )

    def test_typed_incident_updates_remote_content_without_losing_local_click(self):
        from datetime import datetime,timezone,timedelta
        from notification_sync import synchronize
        config={"server":"https://server.test","device_id":"device"}
        profile={"notification_protocol":1,"user_id":"00000000-0000-0000-0000-000000000001","capabilities":["notifications"]}
        now=datetime.now(timezone.utc)
        row=dict(id=1,title="Rückfrage",body="Welche Fassung?",kind="question",resolved=False,task_id=None,created=now.isoformat(),updated=now.isoformat(),read=False,archived=False,snoozed_until=None,state_revision=1)
        def request(config,url,body=None):
            if body:
                row.update({k:v for k,v in body.items() if k!="revision"});row['state_revision']+=1
                return dict(row)
            return {"items":[dict(row)],"next":None}
        with tempfile.TemporaryDirectory() as directory,patch("lumen_connect.read_config",return_value=config),patch("notification_sync.toast") as popup:
            path=Path(directory)/'notifications.sqlite3'
            synchronize(config,profile,nothing_there,path)
            synchronize(config,profile,request,path);identity=snapshot(path,wake=False)['items'][0]['id']
            self.assertEqual(popup.call_count,1)
            change(identity,"read",path);synchronize(config,profile,request,path)
            self.assertFalse(snapshot(path,wake=False)['items'][0]['resolved'])
            row.update(title="Recherche fertig",body="Neue Antwort",kind="result",resolved=False,read=False,state_revision=3,updated=(now+timedelta(seconds=1)).isoformat())
            synchronize(config,profile,request,path)
            current=snapshot(path,wake=False)['items'][0]
            self.assertEqual((current['title'],current['body'],current['kind']),("Recherche fertig","Neue Antwort","result"))
            self.assertEqual(popup.call_count,2)
            change(identity,"resolve",path);self.assertEqual(snapshot(path,wake=False)['unread'],0)
            synchronize(config,profile,request,path);self.assertTrue(row['resolved'])
            synchronize(config,profile,request,path);self.assertEqual(popup.call_count,2)
            change(identity,"reopen",path);synchronize(config,profile,request,path);self.assertFalse(row['resolved'])

    def test_a_server_that_cannot_complete_is_named_in_the_persons_language(self):
        from datetime import datetime, timezone
        from urllib.error import HTTPError
        from notification_sync import synchronize

        config = {"server": "https://server.test", "device_id": "device"}
        profile = {"notification_protocol": 1, "user_id": "00000000-0000-0000-0000-000000000001",
                   "capabilities": ["notifications"]}
        now = datetime.now(timezone.utc).isoformat()
        row = dict(id=1, title="Result", body="", kind="result", resolved=False, task_id=None, created=now,
                   updated=now, read=False, archived=False, snoozed_until=None, state_revision=1)

        def request(config, url, body=None):
            if body and "resolved" in body:
                raise HTTPError(url, 422, "", None, None)
            return dict(row) if body else {"items": [dict(row)], "next": None}

        with (tempfile.TemporaryDirectory() as directory,
              patch("lumen_connect.read_config", return_value=config),
              patch("notification_sync.toast"),
              patch("lumen_i18n.language", return_value="en")):
            path = Path(directory) / "notifications.sqlite3"
            synchronize(config, profile, nothing_there, path)
            synchronize(config, profile, request, path)
            change(snapshot(path, wake=False)["items"][0]["id"], "resolve", path)
            synchronize(config, profile, request, path)
            said = {(item["title"], item["body"]) for item in snapshot(path, wake=False)["items"]}
        self.assertIn(("The server does not support marking as complete yet",
                       "Please update Lumen Server. The notification stays open."), said)

    def test_a_held_change_of_lumen_keeps_the_servers_words_and_leads_to_its_review(self):
        """"Änderung von Lumen" waits for her yes. The notice shows what the Server says (a general title, no name of a tool),
        asks for a review, and the review is the Server's own page: this desktop holds no right to decide it."""
        from datetime import datetime, timezone
        from notification_sync import synchronize

        config = {"server": "https://server.test", "device_id": "device"}
        profile = {"notification_protocol": 1, "user_id": "00000000-0000-0000-0000-000000000001",
                   "capabilities": ["notifications", "tasks"]}
        task, now = "00000000-0000-0000-0000-0000000000a1", datetime.now(timezone.utc).isoformat()
        held = dict(id=7, title="Änderung von Lumen", body="Lumen schlägt das vor und wartet auf deine Erlaubnis.",
                    kind="decision", attention=True, resolved=False, task_id=task, created=now, updated=now, read=False,
                    archived=False, snoozed_until=None, state_revision=1,
                    origin=dict(kind="act", id="3", area="notes", state="proposed", asked=True, why=["Level"]))
        with (tempfile.TemporaryDirectory() as directory,
              patch("lumen_connect.read_config", return_value=config),
              patch("notification_sync.toast") as popup,
              patch("lumen_notifications.subprocess.Popen") as started):
            path = Path(directory) / "notifications.sqlite3"
            synchronize(config, profile, nothing_there, path)
            synchronize(config, profile, lambda *_, **__: {"items": [dict(held)], "next": None}, path)
            item = snapshot(path, wake=False)["items"][0]
            self.assertEqual((item["title"], item["body"], item["kind"], item["target"], popup.call_count),
                             (held["title"], held["body"], "decision", "server-task:" + task, 1))
            self.assertNotIn("lumen_", item["title"] + item["body"])
            change(item["id"], "open", path)
            self.assertEqual(started.call_args.args[0],
                             ["xdg-open", "https://server.test/?app=notifications&notice=7&action=review"])

    def test_chat_notice_follows_its_newest_message_on_a_reported_change(self):
        import os
        from datetime import datetime, timedelta, timezone
        import notification_sync
        from interop_data import Registry
        from lumen_notifications import database

        config = {"server": "https://server.test", "device_id": "device"}
        user, chat = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-0000000000c1"
        profile = {"notification_protocol": 1, "user_id": user, "capabilities": ["notifications", "chat"]}
        now = datetime.now(timezone.utc)

        def notice(number, message, step, born=0, **extra):
            return dict(id=number, title="Neue Nachricht", body="", kind="message", task_id=None, resolved=False,
                        read=False, archived=False, snoozed_until=None, state_revision=step + 1,
                        created=(now + timedelta(seconds=born)).isoformat(),
                        updated=(now + timedelta(seconds=step)).isoformat(),
                        origin=dict(kind="chat", id=chat, item_ref=str(message)), **extra)

        rows, calls = [notice(1, 4, 0)], []

        def request(config, url, body=None):
            calls.append(url)
            if body:  # the click's own "read" on its way back to the Server
                rows[0].update({k: v for k, v in body.items() if k != "revision"}, state_revision=body["revision"] + 1)
                return dict(rows[0])
            after = int(url.split("after=")[1])
            # As the Server answers a desktop (notifications.rs): up to 100 that came after and, if those are fewer,
            # in front of them the ones renewed under an old number since the one asked after was made.
            new = [r for r in rows if r["id"] > after][:100]
            since = next((r["created"] for r in rows if r["id"] == after), None)
            renewed = [r for r in rows if since and r["id"] <= after and r["state_revision"] > 1
                       and not r["read"] and r["updated"] > since][-(100 - len(new)):] if len(new) < 100 else []
            return {"items": [dict(r) for r in renewed + new], "next": new[-1]["id"] if len(new) == 100 else None}

        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, {"LUMEN_TOOLS_DATA": directory + "/tools"}),
              patch("lumen_connect.read_config", return_value=config),
              patch.object(notification_sync, "_profile", None),
              patch("notification_sync.toast") as popup):
            path = Path(directory) / "notifications.sqlite3"
            target = lambda number: next(r["target"] for r in snapshot(path, wake=False)["items"]
                                         if r["external_id"] == str(number))
            notification_sync.changed(config, request, path)
            self.assertEqual((notification_sync.live(), calls), (False, []))
            notification_sync.synchronize(config, profile, nothing_there, path)
            notification_sync.synchronize(config, profile, request, path)
            self.assertEqual((target(1), popup.call_count, notification_sync.live()),
                             (f"chat:{user}/{chat}/4", 1, True))
            # A chat message is shown with its words for the reply field (chat_reply.py).
            self.assertEqual(popup.call_args.kwargs,
                             {"chat": {"target": f"chat:{user}/{chat}/4", "title": "Neue Nachricht", "body": ""}})

            # A change that leaves a row as it is writes nothing.
            calls.clear()
            with patch.object(notification_sync, "publish", side_effect=AssertionError("written again")):
                notification_sync.changed(config, request, path)
            self.assertEqual(calls, ["/bridge/notifications?after=1", "/bridge/notifications?after=0"])

            # The Server renews the chat's one notice under its number.
            rows[0] = notice(1, 5, 2)
            notification_sync.changed(config, request, path)
            self.assertEqual((target(1), popup.call_count), (f"chat:{user}/{chat}/5", 2))

            # Collected by the Server (a digest, or only the list): listed, no popup.
            rows.extend([notice(2, 9, 3, push_mode="digest"), notice(6, 11, 3, push_mode="inbox")])
            notification_sync.changed(config, request, path)
            self.assertEqual((target(2), target(6), popup.call_count),
                             (f"chat:{user}/{chat}/9", f"chat:{user}/{chat}/11", 2))

            # A notice that names neither a message nor a meeting stays with the browser.
            invitation = notice(7, 0, 4)
            del invitation["origin"]["item_ref"]
            rows.append(invitation)
            notification_sync.changed(config, request, path)
            self.assertEqual(target(7), "server")

            identity = next(r["id"] for r in snapshot(path, wake=False)["items"] if r["external_id"] == "1")
            with patch("subprocess.Popen") as started:
                change(identity, "open", path)
            started.assert_called_once()
            command = started.call_args.args[0]
            self.assertEqual(command[-3:-1], ["chat", "--ref"])
            self.assertEqual(Registry().resolve(command[-1]),
                             dict(version=2, app="chat", id=chat, title="Lumen Chat & Meet", item_id="5",
                                  locator=dict(server=config["server"], account=user)))

            # A desktop without Chat & Meet keeps the browser.
            rows[:] = [notice(8, 1, 5)]
            notification_sync.synchronize(config, {**profile, "capabilities": ["notifications"]}, request, path)
            self.assertEqual(target(8), "server")

            # A list longer than one run reads: a new notice and a renewed old one still show at the first change.
            rows[:] = [notice(number, number, 6, born=6) for number in range(9, 260)]
            for _ in range(2):
                notification_sync.synchronize(config, profile, request, path)
            rows.append(notice(260, 260, 7, born=7))
            rows[1] = notice(10, 999, 8, born=6)
            popup.reset_mock()
            notification_sync.changed(config, request, path)
            self.assertEqual((target(260), target(10), popup.call_count),
                             (f"chat:{user}/{chat}/260", f"chat:{user}/{chat}/999", 2))

    def test_a_meeting_call_rings_until_it_is_answered_or_over(self):
        import os
        import time
        from datetime import datetime, timedelta, timezone
        import notification_sync
        from interop_data import Registry
        from lumen_notifications import database, toast

        config = {"server": "https://server.test", "device_id": "device"}
        user, chat = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-0000000000c1"
        meeting = "00000000-0000-0000-0000-0000000000e1"
        profile = {"notification_protocol": 1, "user_id": user, "capabilities": ["notifications", "chat"]}
        now = datetime.now(timezone.utc)
        end = now.replace(microsecond=0) + timedelta(seconds=30)

        def call(number, ring, **extra):
            origin = dict(kind="chat", id=chat, meeting=meeting)
            if ring is not None:
                origin["ring"] = ring
            return dict(id=number, title="Mira hat eine Besprechung gestartet", body="", kind="message",
                        task_id=None, resolved=False, read=False, archived=False, snoozed_until=None,
                        state_revision=1, created=now.isoformat(), updated=now.isoformat(), origin=origin, **extra)

        rows, calls, answers = [], [], []

        def request(config, url, body=None, timeout=15):
            if body:
                answers.append((url, body))
                row = next(row for row in rows if url.endswith("/" + str(row["id"])))
                row.update(read=body["read"], state_revision=body["revision"] + 1)
                return dict(row)
            calls.append(url)
            return {"items": [dict(row) for row in rows if row["id"] > int(url.split("after=")[1])], "next": None}

        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, {"LUMEN_TOOLS_DATA": directory + "/tools"}),
              patch("lumen_connect.read_config", return_value=config),
              patch("lumen_connect.request", request),
              patch.object(notification_sync, "_profile", None),
              patch("notification_sync.toast") as popup):
            path = Path(directory) / "notifications.sqlite3"
            sync = lambda: notification_sync.synchronize(config, profile, request, path)
            item = lambda number: next(row for row in snapshot(path, wake=False)["items"]
                                       if row["external_id"] == str(number))

            # What the person collects is still a call while it rings; afterwards, or unreadable, it rings nobody.
            rows += [call(1, end.isoformat().replace("+00:00", "Z"), push_mode="inbox"),
                     call(2, (now - timedelta(seconds=1)).isoformat(), push_mode="inbox"),
                     call(3, "soon", push_mode="digest"), call(4, None, push_mode="digest")]
            sync()
            self.assertEqual(item(1)["target"], f"chat:{user}/{chat}/m:{meeting}")
            self.assertEqual([item(number)["ring"] for number in (1, 2, 3, 4)],
                             [end.timestamp(), (now - timedelta(seconds=1)).timestamp(), 0, 0])
            popup.assert_called_once_with("Lumen Server", item(1)["id"], end.timestamp())

            # "Später" is read, and goes to the Server at once.
            change(item(1)["id"], "read", path)
            self.assertEqual(answers, [("/bridge/notifications/1", {"revision": 1, "read": True})])
            with database(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)

            # "Annehmen" also opens the entrance of the meeting. Unreachable, the answer waits for the next run.
            rows.append(call(5, end.isoformat()))
            sync()
            with patch("subprocess.Popen") as started, patch("lumen_connect.request", side_effect=OSError):
                change(item(5)["id"], "open", path)
            self.assertEqual(Registry().resolve(started.call_args.args[0][-1]),
                             dict(version=2, app="chat", id=chat, title="Lumen Chat & Meet", meeting=meeting,
                                  locator=dict(server=config["server"], account=user)))
            with database(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()[0], 1)
            sync()
            self.assertEqual(answers[-1], ("/bridge/notifications/5", {"revision": 1, "read": True}))

            # Answered elsewhere: the ringing notice is asked for by its own number.
            rows.append(call(6, end.isoformat()))
            sync()
            rows[-1].update(read=True, state_revision=2)
            calls.clear()
            sync()
            self.assertIn("/bridge/notifications?after=5", calls)
            self.assertTrue(item(6)["read"])

        with patch("subprocess.run") as run:
            toast("Lumen Server", "a" * 64, time.time() + 60)
            toast("Lumen Server", "b" * 64, time.time() - 60)
        ringing, silent = (call.args[0] for call in run.call_args_list)
        self.assertIn("string:sound-name:phone-incoming-call", ringing)
        self.assertLessEqual(int(ringing[ringing.index("-t") + 1]), 60000)
        self.assertNotIn("-t", silent)

    def test_a_call_rings_as_long_as_the_server_counts_whatever_this_clock_says(self):
        import time
        import notification_sync
        from lumen_notifications import database

        account, chat = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-0000000000c1"

        def call(number, **origin):
            return dict(id=number, title="Anruf", read=False, archived=False, state_revision=1,
                        created="2026-12-17T10:00:00Z", origin=dict(kind="chat", id=chat, meeting=chat, **origin))

        with tempfile.TemporaryDirectory() as directory, patch("notification_sync.toast") as popup:
            path = Path(directory) / "notifications.sqlite3"

            def ring(row):
                notification_sync.ingest("scope", row, path, account)
                with database(path) as db:
                    return db.execute("SELECT ring FROM notifications WHERE external_id=?", (str(row["id"]),)).fetchone()[0]

            # Whether the Server's end lies before or after this clock: the seconds left decide.
            for number, end in ((1, "2000-01-01T00:00:00Z"), (2, "2100-01-01T00:00:00Z")):
                self.assertAlmostEqual(ring(call(number, ring=end, ring_left=30)), time.time() + 30, delta=5)
            self.assertEqual(ring(call(1, ring="2000-01-01T00:00:00Z", ring_left=0)), 0)
            # A Server without the count: its time, at most 45 s from the first reading; reading again moves nothing.
            first = ring(call(3, ring="2100-01-01T00:00:00Z"))
            self.assertAlmostEqual(first, time.time() + 45, delta=5)
            self.assertEqual(ring(call(3, ring="2100-01-01T00:00:00Z")), first)
            self.assertEqual(popup.call_count, 3)

    def test_a_notice_that_cannot_be_kept_stops_nothing(self):
        import os
        from datetime import datetime, timezone
        from email.message import Message
        from urllib.error import HTTPError
        import notification_sync

        config = {"server": "https://server.test", "device_id": "device"}
        user, chat = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-0000000000c1"
        profile = {"notification_protocol": 1, "user_id": user, "capabilities": ["notifications", "chat"]}
        now = datetime.now(timezone.utc).isoformat()

        def notice(number, **extra):
            return dict(dict(id=number, title="Neue Nachricht", body="", kind="message", task_id=None, resolved=False,
                             read=False, archived=False, snoozed_until=None, state_revision=1, created=now,
                             updated=now, origin=dict(kind="chat", id=chat, item_ref=str(number))), **extra)

        # What the Server sends of a task to a device that may not see tasks (notification_sources.rs).
        withheld = lambda number, **extra: notice(number, **{"title": "", "resolved": True, "origin": {}, **extra})
        rows, calls = [], []

        def request(config, url, body=None, timeout=15):
            if body:
                raise HTTPError(url, 400, "refused", Message(), None)
            calls.append(url)
            new = [row for row in rows if row["id"] > int(url.split("after=")[1])][:100]
            return {"items": new, "next": new[-1]["id"] if len(new) == 100 else None}

        with (tempfile.TemporaryDirectory() as directory,
              patch.dict(os.environ, {"LUMEN_TOOLS_DATA": directory + "/tools"}),
              patch("lumen_connect.read_config", return_value=config),
              patch.object(notification_sync, "_profile", None),
              patch("notification_sync.toast")):
            path = Path(directory) / "notifications.sqlite3"
            sync = lambda: notification_sync.synchronize(config, profile, request, path)
            items = lambda: {row["external_id"]: row for row in snapshot(path, wake=False)["items"]}
            sync()
            rows += [notice(1), withheld(2), notice(3, kind="unheard of"), notice(4, created="soon"),
                     notice(6, title=None), notice(7)]
            with self.assertLogs("notification_sync", "WARNING") as logged:
                self.assertTrue(sync())
            self.assertEqual((sorted(items()), len(logged.output) > 0, notification_sync.live()), (["1", "7"], True, True))

            # What was shown and is withheld now is done; an answer the Server refuses is dropped.
            change(items()["7"]["id"], "read", path)
            rows[0] = withheld(1, state_revision=2)
            rows += [withheld(number) for number in range(8, 260)]
            for _ in range(3):
                self.assertTrue(sync())
            self.assertTrue(items()["1"]["resolved"])
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)
            # A new notice behind hundreds of withheld ones is asked for after the newest number seen.
            rows.append(notice(260))
            calls.clear()
            sync()
            self.assertEqual(calls[0], "/bridge/notifications?after=259")
            self.assertIn("260", items())

    def test_a_binding_from_before_is_taken_over_once_without_popups(self):
        from lumen_notifications import database

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notifications.sqlite3"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE bindings (scope TEXT PRIMARY KEY, server TEXT NOT NULL, device TEXT NOT NULL,"
                           " allowed INTEGER NOT NULL, cursor INTEGER NOT NULL DEFAULT 0)")
                db.execute("INSERT INTO bindings VALUES ('s','https://server.test','device',1,0)")
            with database(path) as db:
                self.assertEqual(db.execute("SELECT cursor FROM bindings").fetchone()[0], -1)
                db.execute("UPDATE bindings SET cursor=0")
            with database(path) as db:
                self.assertEqual(db.execute("SELECT cursor FROM bindings").fetchone()[0], 0)

    def test_pairing_takes_over_what_is_there_without_popups(self):
        from datetime import datetime, timezone
        import notification_sync

        config = {"server": "https://server.test", "device_id": "device"}
        profile = {"notification_protocol": 1, "user_id": "00000000-0000-0000-0000-000000000001",
                   "capabilities": ["notifications"]}
        now = datetime.now(timezone.utc).isoformat()
        notice = lambda number: dict(id=number, title="Alt", body="", resolved=False, read=False, archived=False,
                                     state_revision=1, created=now, updated=now)
        rows, fail = [notice(number) for number in range(1, 431)], []

        def request(config, url, body=None):
            new = [row for row in rows if row["id"] > int(url.split("after=")[1])][:100]
            if fail and len(new) < 100:
                raise OSError(fail.pop())
            return {"items": new, "next": new[-1]["id"] if len(new) == 100 else None}

        with (tempfile.TemporaryDirectory() as directory,
              patch("lumen_connect.read_config", return_value=config),
              patch.object(notification_sync, "_profile", None),
              patch("notification_sync.toast") as popup):
            path = Path(directory) / "notifications.sqlite3"
            sync = lambda: notification_sync.synchronize(config, profile, request, path)
            # Cut off half way, the next run still belongs to the first: nothing pops up.
            fail.append("gone")
            with self.assertRaises(OSError):
                sync()
            sync()
            self.assertEqual((len(snapshot(path, wake=False)["items"]), popup.call_count), (430, 0))
            rows.append(notice(431))
            sync()
            self.assertEqual(popup.call_count, 1)
            # A new pairing of the same account takes over silently again.
            config["device_id"] = "other"
            rows.append(notice(432))
            sync()
            self.assertEqual((len(snapshot(path, wake=False)["items"]), popup.call_count), (432, 1))

    def test_event_channel_outlives_a_broken_answer_and_ends_with_the_pairing(self):
        import http.client
        import os
        from types import SimpleNamespace
        import lumen_connect

        broken = lumen_connect._failure(dict(failure="incomplete"), "https://server.test")
        self.assertIsInstance(broken, OSError)
        self.assertIsInstance(broken, http.client.IncompleteRead)

        config = dict(server="https://server.test", device_id="device", token="t")
        with tempfile.TemporaryDirectory() as directory:
            pairing = Path(directory) / "connection.json"
            pairing.write_text("{}")
            seen, asked, announcers = [], [], []

            def stream(request, idle, check):
                asked.append(request)
                yield dict(changed=True)
                yield dict(changed=True)
                os.utime(pairing, ns=(1, 1))  # disconnected, or another account
                check()
                yield dict(changed=True)

            def changed(config, request, announce):
                seen.append(config)
                announcers.append(announce)
                raise http.client.IncompleteRead(b"")

            with (patch.object(lumen_connect, "CONFIG", pairing),
                  patch("lumen_connect.read_config", return_value=config),
                  patch("lumen_connect.lumen_service.stream", stream)):
                lumen_connect.follow_events(SimpleNamespace(changed=changed))
        self.assertEqual(seen, [config, config])
        # Every run the channel starts tells the service the number of chats with something new.
        self.assertEqual(announcers, [lumen_connect.announce_chat] * 2)
        from lumen_i18n import language
        self.assertEqual(asked, [dict(op="bridge.events", server=config["server"], token="t", ca_file="",
                                      language=language())])

    def test_native_message_cannot_create_a_decision_and_retry_keeps_completion(self):
        from lumen_mcp_tools import invoke
        from uuid import uuid4
        with tempfile.TemporaryDirectory() as directory,patch('lumen_notifications.location',return_value=Path(directory)/'notifications.sqlite3'),patch('lumen_notifications.toast'):
            args=dict(kind='question',title='Welche Fassung?',body='Entwurf oder finale Fassung?',idempotency_key=str(uuid4()))
            identity=invoke('lumen_notification_send',args)['id']
            change(identity,'resolve');invoke('lumen_notification_send',args)
            self.assertTrue(snapshot(wake=False)['items'][0]['resolved'])
            invoke('lumen_notification_send',{**args,'kind':'result','revision':2})
            self.assertFalse(snapshot(wake=False)['items'][0]['resolved'])
            with self.assertRaises(ValueError):invoke('lumen_notification_send',{**args,'kind':'decision'})

    def test_popup_failure_keeps_durable_card(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "notifications.sqlite3"
            with patch("lumen_notifications.subprocess.run", side_effect=OSError):
                publish("Lumen", "one", "Private title", "Private body", path=path)
            self.assertEqual(snapshot(path)["unread"], 1)

    def test_server_roundtrip_offline_replay_and_revocation(self):
        from datetime import datetime, timezone

        from notification_sync import synchronize

        config = {"server": "https://server.test", "device_id": "device"}
        profile = {
            "notification_protocol": 1,
            "user_id": "00000000-0000-0000-0000-000000000001",
            "capabilities": ["notifications"],
        }
        remote = {
            "id": 1,
            "title": "Server result",
            "body": "",
            "task_id": None,
            "created": datetime.now(timezone.utc).isoformat(),
            "read": False,
            "archived": False,
            "snoozed_until": None,
            "state_revision": 1,
        }
        calls = []
        in_flight_click = []

        def request(config, url, body=None):
            calls.append(url)
            if body:
                if in_flight_click:
                    change(in_flight_click.pop(), "archive", path)
                self.assertEqual(body["revision"], remote["state_revision"])
                remote.update({k: v for k, v in body.items() if k != "revision"})
                remote["state_revision"] += 1
                return dict(remote)
            return {"items": [dict(remote)], "next": None}

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("lumen_connect.read_config", return_value=config),
            patch("lumen_notifications.subprocess.run") as popup,
        ):
            path = Path(directory) / "notifications.sqlite3"
            synchronize(config, profile, nothing_there, path)
            synchronize(config, profile, request, path)
            self.assertEqual(popup.call_count, 1)
            identity = snapshot(path)["items"][0]["id"]
            change(identity, "read", path)
            self.assertEqual(snapshot(path)["unread"], 0)
            synchronize(config, profile, request, path)
            self.assertTrue(remote["read"])
            synchronize(config, profile, request, path)
            self.assertEqual(popup.call_count, 1)
            self.assertEqual(sum(url == "/bridge/notifications/1" for url in calls), 1)
            change(identity, "unread", path)
            in_flight_click.append(identity)
            synchronize(config, profile, request, path)
            self.assertTrue(snapshot(path)["items"][0]["archived"])
            synchronize(config, profile, request, path)
            self.assertTrue(remote["archived"])
            synchronize(config, {**profile, "capabilities": []}, request, path)
            self.assertEqual(snapshot(path)["items"], [])
            with self.assertRaises(ValueError):
                change(identity, "open", path)


if __name__ == "__main__":
    unittest.main()
