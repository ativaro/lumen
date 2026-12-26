"""Bounded notification sync on the existing connector; no foreign-app upload."""

import hashlib
import json
import logging
import threading
import time
from datetime import datetime
from urllib.error import HTTPError
from uuid import UUID

from lumen_notifications import database, publish, snapshot, toast


def timestamp(value):
    return (
        datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() if value else 0
    )


# The full synchronization and a change the service reports must not show one notice twice.
_lock = threading.Lock()
_profile = None  # (server, device) and who it is, as the last full synchronization saw them


def _scope(config, profile):
    return hashlib.sha256(
        json.dumps([config["server"], str(UUID(profile["user_id"]))]).encode()
    ).hexdigest()


def _chat_account(profile):
    """The account whose chat notices open Chat & Meet; None keeps them in the browser."""
    return str(UUID(profile["user_id"])) if "chat" in profile.get("capabilities", []) else None


def synchronize(config, profile, request, path=None, announce=None):
    """`announce` is told, after each run, the number on the icon of Chat & Meet: the unread messages as the Server counts
    them, or the chats with something new where it does not say."""
    global _profile
    if profile.get("notification_protocol") != 1:
        return False
    _profile = ((config["server"], config["device_id"]),
                {key: profile[key] for key in ("user_id", "capabilities", "notification_protocol") if key in profile})
    with _lock:
        unread = _synchronize(config, profile, request, path)
    if announce:
        announce(snapshot(path, wake=False)["chat_unread"] if unread is None else unread)
    return True


def live():
    """Whether the account of the last full synchronization sees notices: then the Server's event channel is worth
    holding (lumen_connect.watch_notices)."""
    return bool(_profile and "notifications" in _profile[1].get("capabilities", []))


def changed(config, request, path=None, announce=None):
    """The event channel reported a change: the synchronization runs at once, for the account last seen."""
    known = _profile
    if known and known[0] == (config["server"], config["device_id"]):
        synchronize(config, known[1], request, path, announce)


def _synchronize(config, profile, request, path=None):
    """The number of unread chat messages the Server named, or None."""
    unread = None
    scope = _scope(config, profile)
    account = _chat_account(profile)
    allowed = "notifications" in profile.get("capabilities", [])
    with database(path) as db:
        db.execute(
            # A `cursor` below zero: nothing was taken over for this pairing yet.
            """INSERT INTO bindings(scope,server,device,allowed,cursor) VALUES (?,?,?,?,-1)
            ON CONFLICT(scope) DO UPDATE SET server=excluded.server,allowed=excluded.allowed,device=excluded.device,
            cursor=CASE WHEN bindings.device=excluded.device THEN bindings.cursor ELSE -1 END""",
            (scope, config["server"], config["device_id"], allowed),
        )
        pending = (
            [
                dict(row)
                for row in db.execute(
                    """SELECT o.*,n.external_id FROM outbox o
            JOIN notifications n ON n.id=o.id WHERE n.scope=? LIMIT 100""",
                    (scope,),
                )
            ]
            if allowed
            else []
        )
        cursor, seen = db.execute("SELECT cursor,seen FROM bindings WHERE scope=?", (scope,)).fetchone()
        newest = max(seen, db.execute(
            "SELECT max(CAST(external_id AS INTEGER)) FROM notifications WHERE scope=? AND source='Lumen Server'",
            (scope,),
        ).fetchone()[0] or 0)
        ringing = db.execute(
            "SELECT min(CAST(external_id AS INTEGER)) FROM notifications WHERE scope=? AND source='Lumen Server'"
            " AND ring>? AND NOT read AND NOT resolved",
            (scope, time.time()),
        ).fetchone()[0]
    if not allowed:
        return None

    def take(row):
        # One notice that cannot be read must not end the synchronization, and with it the event channel.
        try:
            ingest(scope, row, path, account, quiet=cursor < 0)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
            logging.getLogger(__name__).warning("Lumen notification skipped: %s", error)

    for op in pending:
        try:
            remote = request(
                config,
                "/bridge/notifications/" + str(int(op["external_id"])),
                {"revision": op["revision"], **json.loads(op["changes"])},
            )
        except HTTPError as error:
            if error.code==422 and 'resolved' in json.loads(op['changes']):
                with database(path) as db:
                    removed=db.execute('DELETE FROM outbox WHERE id=? AND version=?',(op['id'],op['version'])).rowcount
                    if removed:db.execute('UPDATE notifications SET resolved=0,completion_supported=0 WHERE id=?',(op['id'],))
                publish('Lumen Notification','completion-protocol:'+scope,'Server unterstützt Erledigen noch nicht','Bitte den Lumen Server aktualisieren. Die Meldung bleibt offen.',kind='problem',popup=False,path=path)
                continue
            if error.code in (401, 403):
                raise
            if error.code in (408, 429) or error.code >= 500:
                continue  # this answer waits for the next run; the other notices do not
            # Any other refusal stays one: the answer is dropped and the Server's state holds.
            with database(path) as db:
                removed = db.execute(
                    "DELETE FROM outbox WHERE id=? AND version=?",
                    (op["id"], op["version"]),
                ).rowcount
            # Gone already: `push` got this answer through while we asked, which is no other device's change.
            if error.code == 409 and removed:
                from lumen_i18n import tr

                publish(
                    "Lumen Notification",
                    "conflict:" + op["id"],
                    tr("Meldungszustand geändert"),
                    tr(
                        "Ein anderes Gerät hat diese Meldung inzwischen geändert. Der Serverstand wird übernommen; du kannst die Aktion erneut wählen."
                    ),
                    attention=True,
                    path=path,
                    popup=False,
                )
            continue
        with database(path) as db:
            db.execute(
                "DELETE FROM outbox WHERE id=? AND version=?", (op["id"], op["version"])
            )
            # A second click while this request was in flight builds on our own
            # acknowledged change, not on the previous server revision.
            db.execute(
                "UPDATE outbox SET revision=? WHERE id=? AND revision=?",
                (remote["state_revision"], op["id"], op["revision"]),
            )
        take(remote)
    def page(after):
        nonlocal unread
        result = request(config, "/bridge/notifications?after=" + str(after))
        rows, unread = result["items"], result.get("chat_unread")
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("Invalid notification page")
        for row in rows:
            take(row)
        numbers = [row["id"] for row in rows if isinstance(row, dict) and type(row.get("id")) is int]
        if numbers:
            with database(path) as db:
                db.execute("UPDATE bindings SET seen=max(seen,?) WHERE scope=?", (max(numbers), scope))
        return int(result["next"] or 0)

    # The first run after pairing takes over everything that is there, at once and without popups; only a call
    # that still rings is shown.
    if cursor < 0:
        after = 0
        while (following := page(after)) > after:
            after = following
        with database(path) as db:
            db.execute("UPDATE bindings SET cursor=0 WHERE scope=?", (scope,))
        return unread
    # First what came after the newest notice known here (the Server adds those it renewed under their old number),
    # so that a change shows at once, however long the list.
    if newest:
        page(newest)
    # A call answered elsewhere is read on the Server and so not among the renewed: asked for by its own number.
    if ringing:
        page(ringing - 1)
    # Two pages per heartbeat bound work on small machines; subsequent polls continue.
    for _ in range(2):
        cursor = page(cursor)
        with database(path) as db:
            db.execute("UPDATE bindings SET cursor=? WHERE scope=?", (cursor, scope))
        if not cursor:
            break
    return unread


def push(identity, path=None):
    """The answer to a ringing call goes to the Server at once, not with the next synchronization: it ends the
    ringing on the person's other devices. What does not get there stays in the outbox."""
    import lumen_connect  # late: the connector loads this module

    with database(path) as db:
        op = db.execute(
            "SELECT o.*,n.external_id FROM outbox o JOIN notifications n ON n.id=o.id WHERE o.id=?", (identity,)
        ).fetchone()
    if not op:
        return
    try:
        lumen_connect.request(
            lumen_connect.read_config(),
            "/bridge/notifications/" + str(int(op["external_id"])),
            {"revision": op["revision"], **json.loads(op["changes"])},
            timeout=5,
        )
    except (OSError, ValueError, KeyError):
        return  # the next synchronization sends it, and settles a conflict
    with database(path) as db:
        db.execute("DELETE FROM outbox WHERE id=? AND version=?", (op["id"], op["version"]))


def _chat_target(account, row):
    """`chat:<account>/<chat>/<message>` for a notice about a chat message, `chat:<account>/<chat>/m:<meeting>` for
    one about a meeting (it opens the entrance), else None."""
    origin = row.get("origin")
    if not account or not isinstance(origin, dict) or origin.get("kind") != "chat":
        return None
    try:
        chat = str(UUID(origin["id"]))
    except (KeyError, ValueError, TypeError, AttributeError):
        return None
    if origin.get("meeting"):
        try:
            return f"chat:{account}/{chat}/m:{UUID(origin['meeting'])}"
        except (ValueError, TypeError, AttributeError):
            return None
    from server_app_links import CHAT_MESSAGE  # late: the connector loads this module without the app hosts

    # The message by its id (`item_id`) or its running number in the chat (`item_ref`).
    message = str(origin.get("item_id") or origin.get("item_ref") or "")
    return f"chat:{account}/{chat}/{message}" if CHAT_MESSAGE.fullmatch(message) else None


def ingest(scope, row, path=None, account=None, quiet=False):
    nid = int(row["id"])
    version = int(row["state_revision"])
    if nid < 1 or version < 1:
        raise ValueError("Invalid notification state")
    with database(path) as db:
        previous=db.execute("SELECT * FROM notifications WHERE scope=? AND source='Lumen Server' AND external_id=?",(scope,str(nid))).fetchone()
        # The Server sends a task's notice to a device without the right to its tasks empty and resolved: nothing
        # to show, and what was shown before is done.
        if row.get("title") == "":
            if previous:
                db.execute("UPDATE notifications SET resolved=1,state_revision=? WHERE id=? AND state_revision<=?",
                           (version, previous["id"], version))
            return
    chat = _chat_target(account, row)
    ring = 0
    if chat and "/m:" in chat:
        # The end of a call's ringing, by this device's clock: from the seconds the Server still counts
        # (`ring_left`), else from its time `ring`, then at most 45 s from the first reading. One that cannot be
        # read rings nobody and ends no synchronization.
        try:
            left = row["origin"].get("ring_left")
            if left is not None:
                ring = time.time() + left if left > 0 else 0
            else:
                stored = previous["ring"] if previous else 0
                ring = min(timestamp(row["origin"].get("ring")), stored or time.time() + 45)
        except (ValueError, TypeError, AttributeError):
            pass
    target = chat or ("server-task:" + str(UUID(row["task_id"])) if row.get("task_id") else "server")
    # What the Server says of this notice, as it is kept here: a row that says it already is not written again.
    state = dict(
        read=bool(row["read"]),
        archived=bool(row["archived"]),
        snoozed=timestamp(row.get("snoozed_until")),
        state_revision=version,
        created=timestamp(row["created"]),
        updated=timestamp(row.get("updated", row["created"])),
        title=row["title"][:300],
        body=row.get("body", "")[:2000],
        kind=row.get("kind", "message"),
        resolved=bool(row.get("resolved")),
        completion_supported="resolved" in row,
        target=target,
        ring=ring,
    )
    if previous and all(previous[name] == value for name, value in state.items()):
        return
    # A chat message that is read (here, on the web or on the phone: the Server settles its notice) leaves the screen.
    if previous and chat and "/m:" not in chat and (state["read"] or state["archived"] or state["resolved"]):
        from chat_reply import close

        close(previous["id"])
    identity = publish(
        "Lumen Server",
        str(nid),
        row["title"],
        row.get("body", ""),
        target=target,
        scope=scope,
        attention=bool(row.get("attention")),
        kind=row.get("kind","message"),
        popup=False,
        path=path,
    )
    with database(path) as db:
        # An in-flight response must not erase a newer local click or server version.
        written=db.execute(
            "UPDATE notifications SET " + ",".join(name + "=?" for name in state)
            + " WHERE id=? AND state_revision<=? AND NOT EXISTS(SELECT 1 FROM outbox WHERE id=?)",
            (*state.values(), identity, version, identity),
        )
    # What the Server does not send to the phone at once is collected in the center here too; a call that still
    # rings is shown whatever that choice is, as in the browser.
    ringing = ring > time.time()
    if (quiet or chat and row.get("push_mode", "immediate") != "immediate") and not ringing:
        return
    if written.rowcount and (previous is None or state["updated"]>previous["updated"]) and not (row["read"] or row["archived"] or row.get("resolved") or state["snoozed"]>time.time()):
        with database(path) as db:
            preference=db.execute("SELECT mode FROM preferences WHERE source='Lumen Server'").fetchone()
        if not preference or preference["mode"]=="popup":
            message = chat and "/m:" not in chat
            toast("Lumen Server",identity,ring,**(
                dict(chat=dict(target=chat,title=state["title"],body=state["body"])) if message else {}))
