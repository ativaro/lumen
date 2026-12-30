"""Selective Drive folders on the existing paired connector; no model is involved."""

from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4, uuid5, UUID
import fcntl
import hashlib
import json
import os
import time
import urllib.error
import lumen_connect
import sync_identity
import drive_local as local
import drive_transport as transport
from lumen_i18n import tr

HOME = (
    Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "lumen-drive"
)


def location(folder=None):
    return 'lumen-drive:///' + ('folder/' + str(UUID(folder)) if folder else '')


def parse_address(address):
    from urllib.parse import urlsplit
    url = urlsplit(address)
    if url.scheme != 'lumen-drive' or url.netloc or url.query or url.fragment:
        raise ValueError(tr('Ungültige Drive-Adresse.'))
    parts = url.path.strip('/').split('/') if url.path.strip('/') else []
    if not parts:
        return 'root', None
    if len(parts) == 2 and parts[0] == 'folder':
        return 'folder', str(UUID(parts[1]))
    if len(parts) == 3 and parts[0] == 'file' and parts[2]:
        return 'file', str(UUID(parts[1]))
    raise ValueError(tr('Ungültige Drive-Adresse.'))


def resolve(config, addresses):
    cache = inventory(config)
    result = []
    for address in addresses:
        kind, key = parse_address(address)
        if kind not in ('file', 'folder'):
            raise ValueError(tr('Bitte eine Datei oder einen Ordner wählen.'))
        row = cache['files' if kind == 'file' else 'folders'].get(key)
        if not row or row['trashed']:
            raise ValueError(tr('Drive-Eintrag nicht mehr verfügbar.'))
        result.append((kind, row))
    return result


def read():
    try:
        return json.loads((HOME / "sync.json").read_text())
    except FileNotFoundError:
        return dict(scope="", roots=[])


def save(state):
    lumen_connect.save_private(
        HOME / "sync.json", json.dumps(state, ensure_ascii=False)
    )


def scope(config):
    return hashlib.sha256(
        (config["server"] + "\0" + config["token"]).encode()
    ).hexdigest()


def folder_scope(config):
    """The saved Drive alias belongs to the verified server, account and device."""
    return sync_identity.saved_scope(config, ["drive"], scope(config))


def matches_connection(saved, config):
    if not saved or not config or sync_identity.outdated(config):
        return False
    if saved in (scope(config), folder_scope(config)):
        return True
    # Release 260 used the token hash. A disconnected pairing proves its owner,
    # including for someone who already restored the connection before upgrading.
    bound = config.get("sync_binding")
    if not bound:
        return False
    try:
        archive = lumen_connect.ROOT / ("disconnected-" + str(UUID(config["device_id"])) + ".json")
        previous = lumen_connect.read_config(archive)
        return (previous["server"] == config["server"] and previous["device_id"] == config["device_id"]
                and isinstance(previous.get("sync_binding"), dict) and not sync_identity.outdated(previous)
                and previous["sync_binding"].get("identity") == bound["identity"]
                and saved in (scope(previous), folder_scope(previous)))
    except (OSError, ValueError, TypeError, KeyError):
        return False


def disconnected_config(config):
    """Keep the checkpoint proof when the connector replaces its previous disconnect record."""
    state = read()
    saved = state.get("scope")
    if not state["roots"] or saved in (scope(config), folder_scope(config)):
        return config
    if not matches_connection(saved, config):
        return config
    bound = config["sync_binding"]
    aliases = {**bound.get("aliases", {}), sync_identity.key(["drive"]): saved}
    return dict(config, sync_binding=dict(bound, aliases=aliases))


def folder_statuses(state, config):
    """Project the current connection onto saved checkpoints without changing them."""
    connection = ""
    if any(not outdated(r) for r in state["roots"]):
        try:
            if not config:
                raise ValueError
            if not matches_connection(state.get("scope"), config):
                connection = tr("Für diese Verbindung müssen die Ordner neu verbunden werden. Entferne unter „Mehr“ die bisherigen Verbindungen und verbinde die Ordner erneut. Lokale Dateien bleiben erhalten.")
        except (OSError, ValueError, KeyError, TypeError):
            connection = tr("Die Serververbindung konnte nicht geprüft werden.")
    for root in state["roots"]:
        notice = str(reconnect_required()) if outdated(root) else connection
        status = root.get("status", "") if root["enabled"] else tr("Pausiert")
        yield dict(id=root["id"], name=Path(root["path"]).name, enabled=root["enabled"],
                   status=tr("Prüfung erforderlich") if notice else status,
                   conflicts=len(root.get("conflicts", {})), skipped=len(root.get("errors", [])),
                   last_sync=root.get("last_sync", 0), **({"notice": notice} if notice else {}))


@contextmanager
def locked():
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (HOME / "sync.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def request(config, path, body=None):
    return lumen_connect.request(config, "/bridge/drive" + path, body)


def inventory(config, *, job=None, preview=None):
    files, folders, seen = {}, {}, set()
    after = cursor = None
    while True:
        # While Files is waiting for the rest, use the largest page the bridge offers.
        params = {'limit': 500} if preview else {}
        if after:
            params['after'] = after
        route = '/inventory' + ('?' + urlencode(params) if params else '')
        if job:job.check()
        page = request(config, route)
        if job:job.check()
        if cursor is None:
            cursor = page['cursor']
        files.update((r['family'], r) for r in page['items'])
        folders.update((r['id'], r) for r in page['folders'])
        after = page['next']
        if len(files) + len(folders) > 100000:
            raise ValueError(tr('Drive-Bestand zu groß für diesen Abgleich.'))
        if preview and not seen:
            # All folders come on the first page. Do not expose a cursor until every
            # page and the changes since the first one have arrived.
            preview(dict(files=files.copy(), folders=folders.copy()))
        if not after:
            break
        if after in seen:
            raise ValueError(tr('Drive-Bestand unvollständig. Erneut laden.'))
        seen.add(after)
    result = dict(files=files, folders=folders, cursor=cursor)
    refresh(config, result, job=job)
    return result


def refresh(config, cache, *, job=None):
    while True:
        previous = cache['cursor']
        if job:job.check()
        page = request(config, '/changes?' + urlencode(dict(cursor=previous)))
        if job:job.check()
        cache['files'].update((r['family'], r) for r in page['items'])
        cache['folders'].update((r['id'], r) for r in page['folders'])
        cache['cursor'] = page['cursor']
        if not page['more']:
            break
        if page['cursor'] == previous:
            raise ValueError(tr('Drive-Abgleich macht keinen Fortschritt. Erneut laden.'))


def paths(cache, selected):
    result = {}
    visiting = set()

    def path(key):
        if key == selected:
            return ""
        if key is None:
            return "" if selected is None else None
        if key in visiting:
            raise ValueError(tr("Ungültige Serverordner."))
        if key in result:
            return result[key]
        row = cache["folders"].get(key)
        if not row or row["trashed"]:
            return None
        visiting.add(key)
        parent = path(row["parent_id"])
        visiting.remove(key)
        value = (
            str(local.relative((parent + "/" if parent else "") + row["name"]))
            if parent is not None
            else None
        )
        if value and value.split("/")[0] == ".lumen-drive":
            raise ValueError(tr("Reservierter Drive-Ordnername."))
        result[key] = value
        return value

    for key in cache["folders"]:
        path(key)
    return result


def configure(path, folder):
    """The UI confirms this preview before persisting an enabled scope."""
    with locked():
        config = lumen_connect.read_config()
        me = lumen_connect.request(config, "/bridge/me")
        if "drive" not in me["capabilities"]:
            raise ValueError(
                tr("Auf dem Server zuerst „Lumen Drive synchronisieren“ freigeben.")
            )
        if config.get("sync_binding"):
            if sync_identity.outdated(config):
                raise sync_identity.Outdated()
            if sync_identity.identity(config, me) != config["sync_binding"]["identity"] or me["device_id"] != config["device_id"]:
                raise ValueError(tr("Serverkonto geändert. Drive-Abgleich angehalten."))
        state = read()
        if state["roots"] and not matches_connection(state["scope"], config):
            raise ValueError(
                tr(
                    "Serverkonto geändert. Bestehende Drive-Zuordnungen zuerst entfernen."
                )
            )
        chosen = Path(path).expanduser().absolute()
        if chosen.is_symlink():
            raise ValueError(tr("Symbolische Ordner nicht synchronisieren."))
        chosen = chosen.resolve(strict=True)
        from lumen_store import Store
        from tools_data import Library

        store = Store()
        notebook = store.setting("knowledge/notebook", "")
        protected = [
            HOME,
            Library("workbench").root,
            store.directory,
            Path.home() / ".config/lumen-server",
        ]
        if notebook:
            protected.append(Path(notebook).expanduser().resolve())
        for other in [*protected, *(Path(r["path"]) for r in state["roots"])]:
            if chosen.is_relative_to(other) or other.is_relative_to(chosen):
                raise ValueError(
                    tr(
                        "Dieser Ordner überschneidet sich mit einem vorhandenen Abgleich oder Lumen-App-Daten."
                    )
                )
        cache = inventory(config)
        if not folder or (
            folder not in cache["folders"] or cache["folders"][folder]["trashed"]
        ):
            raise ValueError(tr("Drive-Ordner nicht verfügbar."))
        if not cache["folders"][folder].get("can_write", False):
            raise ValueError(tr("Dieser Ordner ist nur zum Lesen freigegeben."))
        # Two local writers for overlapping remote trees would turn removals into recreations.
        newpaths = paths(cache, folder)
        for root in state["roots"]:
            if (
                root["folder"] == folder
                or root.get("folder") is None
                or folder is None
                or newpaths.get(root["folder"]) is not None
                or paths(cache, root["folder"]).get(folder) is not None
            ):
                raise ValueError(
                    tr(
                        "Dieser Drive-Bereich ist bereits mit einem lokalen Ordner verbunden."
                    )
                )
        info = chosen.stat()
        root = dict(
            version=2,
            id=uuid4().hex,
            path=str(chosen),
            identity=[info.st_dev, info.st_ino],
            folder=folder,
            enabled=True,
            entries={},
            dirs={},
            cache=cache,
            conflicts={},
            status=tr("Bereit für den ersten Abgleich"),
            device=str(me["device_id"]),
        )
        local.scan(root)
        if not state["roots"]:
            state["scope"] = folder_scope(config)
        state["roots"].append(root)
        save(state)
        return root


def reconnect_required():
    return ValueError(tr("Diese Drive-Synchronisation stammt aus einer älteren Lumen-Version: Bitte ihre Verbindung entfernen und den Ordner neu verbinden; lokale Dateien bleiben erhalten."))


def outdated(root):
    """A binding of another format; refused, never run or rewritten."""
    return root.get("version") != 2


def toggle(identity, enabled=None, remove=False):
    with locked():
        state = read()
        root = next(r for r in state["roots"] if r["id"] == identity)
        if remove:
            state["roots"].remove(root)
        else:
            if outdated(root):
                raise reconnect_required()
            root["enabled"] = bool(enabled)
        save(state)


def choose(rootid, key, side, fingerprint=None):
    if side not in ("local", "server"):
        raise ValueError("Invalid resolution")
    with locked():
        state = read()
        root = next(r for r in state["roots"] if r["id"] == rootid)
        if outdated(root):
            raise reconnect_required()
        current = root["conflicts"].get(key, {})
        if current.get("removed") or fingerprint is not None:
            if not fingerprint or current.get("fingerprint") != fingerprint or current.get("removed") != "file":
                raise ValueError(tr("Konflikt geändert. Bitte erneut prüfen."))
        root["conflicts"][key]["choice"] = side
        save(state)


def actual(path, signature, scan):
    if signature:
        matches = [p for p, r in scan.items() if r["signature"][:2] == signature[:2]]
        if len(matches) == 1:
            return matches[0]
    return path if path in scan else None


def confirmed_removals(config, root, scan):
    """Hand only missing, bound IDs to the server. The local service checks all replies."""
    import lumen_service

    cache = root["cache"]
    folders = [key for key, entry in root["dirs"].items()
               if key not in cache["folders"] and not entry.get("pending")]
    files = {}
    for key, entry in root["entries"].items():
        if key in cache["files"] or not entry.get("base"):
            continue
        # A new download can have its first fingerprint only in the previous
        # completed scan. Keep that evidence through a rename and later retries.
        if not entry.get("signature"):
            entry["signature"] = root.get("scan", {}).get(entry["path"], {}).get("signature")
        path = actual(entry["path"], entry.get("signature"), scan)
        files[key] = dict(base=entry["base"], pending=bool(entry.get("pending")),
                          signature=entry.get("signature"),
                          local=dict(path=path, **scan[path]) if path else None)
    if not files and not folders:
        return {}, set()
    me = lumen_connect.request(config, "/bridge/me")
    if str(me["device_id"]) != root["device"] or "drive" not in me["capabilities"]:
        raise ValueError(tr("Serverkonto geändert. Drive-Abgleich angehalten."))
    actions = {}
    keys = list(files)
    for start in range(0, max(len(files), len(folders)), 128):
        part = keys[start:start+128]
        batch = dict(cursor=cache["cursor"], files=[files[k] for k in part], folders=folders[start:start+128])
        batch["proof"] = request(config, "/changes", dict(
            cursor=batch["cursor"], files=[files[k]["base"]["id"] for k in part], folders=batch["folders"]))
        result = lumen_service.ask(dict(op="drive.removals", batch=batch))
        if result.get("verified") is not True:
            raise ValueError(tr("Unvollständiger Drive-Bestand."))
        for k in part:
            actions[k] = (result["actions"][files[k]["base"]["id"]], files[k]["local"])
    return actions, set(folders)


def reconcile(config, root, persist, progress):
    if outdated(root):
        root["enabled"] = False
        persist()
        raise reconnect_required()
    with local.directory(root):
        pass
    try:
        with local.directory(root, ".lumen-drive") as parent:
            pending = {
                Path(e["pending"]["staged"]).name
                for e in root["entries"].values()
                if e.get("pending")
            }
            for name in os.listdir(parent):
                if (
                    name.startswith(("stage-", "outgoing-"))
                    and name not in pending
                    and os.stat(name, dir_fd=parent, follow_symlinks=False).st_mtime
                    < time.time() - 86400
                ):
                    os.unlink(name, dir_fd=parent)
    except FileNotFoundError:
        pass
    cache = root["cache"]
    try:
        refresh(config, cache)
    except urllib.error.HTTPError as error:
        if error.code != 409:
            raise
        restored = inventory(config)
        cache.clear()
        cache.update(restored)
    persist()
    if root["folder"] and (
        root["folder"] not in cache["folders"]
        or cache["folders"][root["folder"]]["trashed"]
    ):
        raise ValueError(
            tr(
                "Der verbundene Drive-Ordner wurde entfernt. Lokale Dateien bleiben erhalten."
            )
        )
    scan, dirs, errors = local.scan(root, root.get("scan"))
    removed, removed_dirs = confirmed_removals(config, root, scan)
    reserved = set()
    for key in removed_dirs:
        entry = root["dirs"][key]
        reserved.add(entry["path"])
        reserved.add(actual(entry["path"], entry.get("signature"), dirs))

    def retired_parent(path):
        return bool(reserved) and any(str(p) in reserved for p in Path(path).parents)

    root["scan"] = scan
    remote_paths = paths(cache, root["folder"])
    conflicts = {}

    def conflict(key, title, row):
        previous = root["conflicts"].get(key, {})
        fingerprint = hashlib.sha256(
            json.dumps(row, sort_keys=True).encode()
        ).hexdigest()
        if previous.get("fingerprint") == fingerprint and previous.get("choice"):
            return previous["choice"]
        conflicts[key] = dict(title=title, fingerprint=fingerprint)
        return None

    def rewrite(old, new):
        for entry in [*root["dirs"].values(), *root["entries"].values()]:
            if entry["path"] == old or entry["path"].startswith(old + "/"):
                entry["path"] = new + entry["path"][len(old) :]
            # A parent rename changes descendants' logical path without independently editing them.
            base = entry.get("base", {})
            if isinstance(base, dict) and (
                base.get("path") == old or base.get("path", "").startswith(old + "/")
            ):
                base["path"] = new + base["path"][len(old) :]

    for key, path in sorted(
        remote_paths.items(), key=lambda pair: (pair[1] or "").count("/")
    ):
        if not path or key in root["dirs"] or path in reserved or retired_parent(path):
            continue
        local.mkdir(root, path)
        root["dirs"][key] = dict(path=path, base=path)
        persist()
    scan, dirs, errors = local.scan(root, scan)
    # Existing folders retain their IDs across local and remote renames.
    for key, entry in sorted(
        list(root["dirs"].items()), key=lambda pair: pair[1]["path"].count("/")
    ):
        row = cache["folders"].get(key)
        if key in removed_dirs:
            continue
        if not row and entry.get("pending"):
            parent = str(Path(entry["path"]).parent)
            target = (
                root["folder"]
                if parent == "."
                else next(k for k, e in root["dirs"].items() if e["path"] == parent)
            )
            row = request(
                config,
                "/folders",
                dict(id=key, name=Path(entry["path"]).name, parent_id=target),
            )
            cache["folders"][key] = row
            entry.pop("pending", None)
            remote_paths = paths(cache, root["folder"])
            persist()
        if not row:
            raise ValueError(tr("Unvollständiger Drive-Bestand."))
        old = entry["path"]
        current = actual(old, entry.get("signature"), dirs)
        remote = remote_paths.get(key)
        base = entry.get("base", old)
        changed_local = current != base
        changed_remote = remote != base
        if changed_local and changed_remote and current != remote:
            choice = conflict("folder:" + key, old, row)
            if choice == "local":
                changed_remote = False
            elif choice == "server":
                changed_local = False
            else:
                continue
        if changed_local and not changed_remote:
            if current is None:
                continue  # Remove empty server folders after file tombstones.
            parent = str(Path(current).parent)
            target = (
                root["folder"]
                if parent == "."
                else next(
                    (k for k, e in root["dirs"].items() if e["path"] == parent), None
                )
            )
            if parent != "." and target is None:
                continue
            row = request(
                config,
                "/folders/" + key,
                dict(
                    name=Path(current).name, parent_id=target, revision=row["revision"]
                ),
            )
            cache["folders"][key] = row
            rewrite(old, current)
            entry["path"] = current
            entry["base"] = current
            remote_paths = paths(cache, root["folder"])
            persist()
        elif changed_remote and not changed_local and current is not None:
            if remote is None:
                continue  # Children first, then empty directory.
            try:
                local.move(root, current, remote)
            except FileNotFoundError:
                conflicts["folder:" + key] = dict(
                    title=old, fingerprint="parent-pending"
                )
                continue
            rewrite(old, remote)
            entry["path"] = remote
            entry["base"] = remote
            persist()
            scan, dirs, errors = local.scan(root, scan)
        elif (
            changed_remote
            and not changed_local
            and current is None
            and remote is not None
        ):
            local.mkdir(root, remote)
            entry["path"] = remote
            entry["base"] = remote
            persist()
            scan, dirs, errors = local.scan(root, scan)
        elif current == remote:
            entry["base"] = current
    if conflicts:
        root["conflicts"] = conflicts
        root["status"] = tr("Ordnerkonflikte zuerst lösen")
        persist()
        return
    # Bring down missing remote folders, then publish new local directories.
    for key, path in sorted(
        remote_paths.items(), key=lambda pair: (pair[1] or "").count("/")
    ):
        if path is None or key == root["folder"] or path in reserved or retired_parent(path):
            continue
        if key in root["dirs"]:
            continue
        local.mkdir(root, path)
        root["dirs"][key] = dict(path=path, base=path)
        persist()
    scan, dirs, errors = local.scan(root, scan)
    bound = {actual(e["path"], e.get("signature"), dirs) for e in root["dirs"].values()}
    for path in sorted(dirs, key=lambda p: p.count("/")):
        if path in bound or path in reserved or retired_parent(path):
            continue
        parent = str(Path(path).parent)
        target = (
            root["folder"]
            if parent == "."
            else next((k for k, e in root["dirs"].items() if e["path"] == parent), None)
        )
        if parent != "." and target is None:
            continue
        key = str(uuid4())
        root["dirs"][key] = dict(
            path=path, base=path, signature=dirs[path]["signature"], pending=True
        )
        persist()
        row = request(
            config,
            "/folders",
            dict(id=key, name=Path(path).name, parent_id=target),
        )
        root["dirs"][key].pop("pending", None)
        cache["folders"][key] = row
        persist()
    # Case-insensitive filesystems must not bind two remote folders to one inode.
    identities = {}
    for key, entry in root["dirs"].items():
        path = entry["path"]
        try:
            with local.directory(root, path) as fd:
                info = os.fstat(fd)
                marker = (info.st_dev, info.st_ino)
        except FileNotFoundError:
            continue
        if marker in identities and identities[marker] != path:
            raise ValueError(
                tr("Drive-Ordnernamen kollidieren auf diesem Dateisystem.")
            )
        identities[marker] = path
    remote_paths = paths(cache, root["folder"])

    def file_path(row):
        parent = (
            ""
            if row["folder_id"] == root["folder"]
            else remote_paths.get(row["folder_id"])
        )
        if parent is None:
            return None
        path = str(local.relative((parent + "/" if parent else "") + row["name"]))
        if path.split("/")[0] == ".lumen-drive" or Path(path).suffix.lower() == ".kdbx":
            return None
        return path

    def version(row):
        return dict(
            path=file_path(row),
            hash=row["sha256"],
            trashed=row["trashed"],
            revision=row["revision"],
            id=row["id"],
        )

    def write_file(key, entry, path, digest, row, *, replace=None):
        parent = str(Path(path).parent)
        folder = (
            root["folder"]
            if parent == "."
            else next(k for k, e in root["dirs"].items() if e["path"] == parent)
        )
        intent = entry.get("pending")
        if not intent:
            intent = dict(
                request_id=entry.get("request_id", str(uuid4())),
                hash=digest,
                path=path,
                folder=folder,
                previous=row,
            )
            local.capacity(root, scan[path]["signature"][2])
            local.mkdir(root, ".lumen-drive")
            intent["staged"] = ".lumen-drive/outgoing-" + intent["request_id"]
            with (
                local.directory(root, ".lumen-drive") as parent,
                local.source(root, path) as source,
            ):
                try:
                    os.unlink(Path(intent["staged"]).name, dir_fd=parent)
                except FileNotFoundError:
                    pass
                fd = os.open(
                    Path(intent["staged"]).name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=parent,
                )
                with os.fdopen(fd, "wb") as output:
                    copied = 0
                    while chunk := source.read(128 * 1024):
                        copied += len(chunk)
                        if copied > local.LIMIT:
                            raise ValueError(tr("Ungültige Dateigröße."))
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
            if local.checksum(root, intent["staged"]) != digest:
                raise ValueError(tr("Datei während des Lesens verändert."))
            # Publish the new identity together with the verified staged bytes.
            # Until then a failed read must leave the original conflict intact.
            if replace is not None:
                original, target = replace
                if target != folder:
                    raise ValueError(tr("Unvollständiger Drive-Bestand."))
                del root["entries"][original]
                root["entries"][key] = entry
            entry["pending"] = intent
            persist()
        # Hash-checked transport refuses any local edits during transfer.
        if local.checksum(root, intent["staged"]) != intent["hash"]:
            raise ValueError(
                tr(
                    "Ausstehende Übertragung lokal geändert. Erneut abgleichen oder Konflikt prüfen."
                )
            )
        def remember(transfer_id):
            intent['transfer_id'] = transfer_id
            if intent['previous'] is None and transfer_id != key:
                occupied = root['entries'].get(transfer_id)
                if occupied is not None and occupied is not entry:
                    raise ValueError(tr('Übertragungskennung bereits lokal belegt. Beide Fassungen bleiben erhalten.'))
                root['entries'][transfer_id] = entry
                root['entries'].pop(key, None)
            persist()
        result = transport.upload(
            config,
            root,
            intent["staged"],
            intent["folder"],
            intent["request_id"],
            intent["hash"],
            intent["previous"],
            progress,
            filename=Path(intent["path"]).name,
            remember=remember,
        )
        entry["base"] = dict(
            path=intent["path"],
            hash=intent["hash"],
            trashed=False,
            revision=result["revision"],
            id=result["id"],
        )
        entry.pop("pending", None)
        entry.pop("request_id", None)
        cache["files"][result["family"]] = result
        persist()
        with local.directory(root, ".lumen-drive") as parent:
            os.unlink(Path(intent["staged"]).name, dir_fd=parent)
        return result

    # Keep both names reserved for the whole pass, including a concurrent
    # replacement of the server object at the same path.
    held = {root["entries"][k]["path"] for k in removed}
    held.update(actual(root["entries"][k]["path"], root["entries"][k].get("signature"), scan) for k in removed)
    occupied = set()
    destinations = {path: key for key, path in remote_paths.items() if path} if removed else {}
    # New remote files join by stable family, with collisions kept as conflicts.
    for key, row in cache["files"].items():
        path = file_path(row)
        if path and retired_parent(path):
            continue
        if removed and path and not row["trashed"]:
            occupied.add(path)
        if (
            not row["trashed"]
            and Path(row["name"]).suffix.lower() == ".kdbx"
            and (
                row["folder_id"] == root["folder"]
                or remote_paths.get(row["folder_id"]) is not None
            )
        ):
            errors.append(
                row["name"]
                + tr(" · Nicht synchronisiert (Dateigrenze oder Tresordatei)")
            )
        if key not in root["entries"] and path is not None and path not in held and not row["trashed"]:
            root["entries"][key] = dict(path=path, base=None)
            persist()
    owned = set()
    for key, entry in list(root["entries"].items()):
        row = cache["files"].get(key)
        base = entry.get("base")
        path = actual(entry["path"], entry.get("signature"), scan)
        if path:
            owned.add(path)
        if key in removed:
            action, verified = removed[key]
            if path and verified != dict(path=path, **scan[path]):
                action = "review"
            if action == "review" and path:
                parent = str(Path(path).parent)
                target = root["folder"] if parent == "." else destinations.get(parent)
                folder = cache["folders"].get(target)
                if (retired_parent(path) or scan[path]["blocked"] or path in occupied
                        or (parent != "." and not target) or (target and not folder.get("can_write"))):
                    conflicts[key] = dict(title=path, removed="held")
                    continue
                choice = conflict(key, path, dict(
                    purged=base["id"], path=path, local=scan[path], target=target,
                    folder=folder, scope=cache["cursor"].split(":")[1],
                ))
                if choice == "local":
                    new = str(uuid4())
                    entry = dict(path=path, signature=scan[path]["signature"], base=None, request_id=new)
                    write_file(new, entry, path, scan[path]["hash"], None, replace=(key, target))
                    continue
                if choice != "server":
                    conflicts[key]["removed"] = "file"
                    continue
                action = "archive"
            if action == "archive" and path:
                local.install(root, path, None, scan[path]["hash"])
            elif action != "forget" or path is not None:
                raise ValueError(tr("Unvollständiger Drive-Bestand."))
            del root["entries"][key]
            persist()
            continue
        if path and scan[path]["blocked"]:
            continue
        if (
            entry.get("pending")
            and row
            and row["id"]
            == entry["pending"].get("transfer_id")
        ):
            intent = entry.pop("pending")
            entry["base"] = base = dict(
                path=intent["path"],
                hash=intent["hash"],
                trashed=False,
                revision=row["revision"],
                id=row["id"],
            )
            entry.pop("request_id", None)
            persist()
        if row is None:
            if base:
                raise ValueError(tr("Unvollständiger Drive-Bestand."))
            if path:
                write_file(key, entry, path, scan[path]["hash"], None)
            continue
        remote = version(row)
        rpath = remote["path"]
        if rpath is None and row["trashed"]:
            rpath = entry["path"]
            remote["path"] = rpath
        if rpath is None:
            unchanged = (
                path is None
                or base
                and path == base["path"]
                and scan[path]["hash"] == base["hash"]
            )
            choice = "server" if unchanged else conflict(key, entry["path"], row)
            if choice == "server":
                if path:
                    local.install(root, path, None, scan[path]["hash"])
                del root["entries"][key]
                persist()
                continue
            if choice == "local" and path:
                parent = str(Path(path).parent)
                folder = (
                    root["folder"]
                    if parent == "."
                    else next(k for k, e in root["dirs"].items() if e["path"] == parent)
                )
                row = request(
                    config,
                    "/files/" + row["id"],
                    dict(
                        name=Path(path).name,
                        folder_id=folder,
                        revision=row["revision"],
                        trashed=False,
                    ),
                )
                cache["files"][key] = row
                remote = version(row)
                rpath = remote["path"]
                base = remote
            else:
                continue
        remote_value = None if row["trashed"] else (rpath, row["sha256"])
        local_value = (path, scan[path]["hash"]) if path else None
        baseline = None if not base or base["trashed"] else (base["path"], base["hash"])
        lc = local_value != baseline
        rc = remote_value != baseline
        if lc and rc and local_value != remote_value:
            choice = conflict(key, path or rpath, row)
            if choice == "local":
                rc = False
            elif choice == "server":
                lc = False
            else:
                continue
        if local_value == remote_value:
            entry.update(
                path=path or entry["path"],
                base=remote,
                signature=scan[path]["signature"] if path else None,
            )
            entry.pop("pending", None)
            persist()
            continue
        if lc and not rc:
            if path is None:
                row = request(
                    config,
                    "/files/" + row["id"],
                    dict(
                        name=row["name"],
                        folder_id=row["folder_id"],
                        revision=row["revision"],
                        trashed=True,
                    ),
                )
            else:
                parent = str(Path(path).parent)
                folder = (
                    root["folder"]
                    if parent == "."
                    else next(k for k, e in root["dirs"].items() if e["path"] == parent)
                )
                if (row["name"], row["folder_id"], row["trashed"]) != (
                    Path(path).name,
                    folder,
                    False,
                ):
                    row = request(
                        config,
                        "/files/" + row["id"],
                        dict(
                            name=Path(path).name,
                            folder_id=folder,
                            revision=row["revision"],
                            trashed=False,
                        ),
                    )
                    cache["files"][key] = row
                    persist()
                if scan[path]["hash"] != row["sha256"]:
                    row = write_file(key, entry, path, scan[path]["hash"], row)
            cache["files"][key] = row
            entry.update(
                path=path or entry["path"],
                base=version(row),
                signature=scan[path]["signature"] if path else None,
            )
            persist()
        elif rc or base is None:
            if row["size"] > local.LIMIT:
                errors.append(rpath + tr(" · Ungültige Dateigröße."))
                continue
            if path and path != rpath and not row["trashed"]:
                local.move(root, path, rpath)
                path = rpath
                entry["path"] = rpath
                persist()
            expected = local_value[1] if local_value else None
            staged = (
                None
                if row["trashed"]
                else transport.download(config, root, row, progress)
            )
            local.install(root, path or rpath, staged, expected)
            entry.update(path=rpath, base=remote, signature=None)
            persist()
    # New local files are bound before upload; a lost response cannot duplicate them.
    bound_paths = {entry["path"] for entry in root["entries"].values()}
    for path, item in scan.items():
        if path in owned or item["blocked"] or path in held or retired_parent(path):
            continue
        if path in bound_paths:
            continue
        request_id = str(uuid4())
        key = request_id
        entry = dict(
            path=path, signature=item["signature"], base=None, request_id=request_id
        )
        root["entries"][key] = entry
        bound_paths.add(path)
        persist()
        write_file(key, entry, path, item["hash"], None)
    # Empty folders disappear only after all contained files have been reconciled.
    scan, dirs, scan_errors = local.scan(root, scan)
    errors = list(dict.fromkeys(errors + scan_errors))
    for key, entry in sorted(
        list(root["dirs"].items()), key=lambda pair: -pair[1]["path"].count("/")
    ):
        row = cache["folders"].get(key)
        if key in removed_dirs:
            current = actual(entry["path"], entry.get("signature"), dirs)
            if current:
                try:
                    local.remove_empty(root, current)
                except ValueError:
                    conflicts["folder:" + key] = dict(title=current, removed="folder")
                    continue
            del root["dirs"][key]
            continue
        if not row:
            continue
        current = actual(entry["path"], entry.get("signature"), dirs)
        remote = paths(cache, root["folder"]).get(key)
        if current is None and remote is not None:
            try:
                cache["folders"][key] = request(
                    config,
                    "/folders/" + key,
                    dict(
                        name=row["name"],
                        parent_id=row["parent_id"],
                        revision=row["revision"],
                        trashed=True,
                    ),
                )
            except Exception:
                conflicts["folder:" + key] = dict(
                    title=entry["path"], fingerprint="not-empty"
                )
                continue
        elif current is not None and remote is None:
            try:
                local.remove_empty(root, current)
            except ValueError:
                conflicts["folder:" + key] = dict(
                    title=current, fingerprint="not-empty"
                )
                continue
        if (current is None or remote is None) and not conflicts.get("folder:" + key):
            entry["base"] = None
        entry["signature"] = (
            dirs[current]["signature"] if current and current in dirs else None
        )
    root["conflicts"] = conflicts
    root["scan"] = scan
    root["errors"] = errors
    root["last_sync"] = time.time()
    root["status"] = (
        tr("Konflikte prüfen")
        if conflicts
        else tr("Einige Dateien wurden ausgelassen")
        if errors
        else tr("Synchronisiert")
    )
    persist()


def synchronize(identity=None, progress=lambda *_: None):
    with locked():
        state = read()
        config = lumen_connect.read_config()
        sync_identity.scope(config, ["drive"], scope(config))
        if not matches_connection(state["scope"], config):
            raise ValueError(tr("Serverkonto geändert. Drive-Abgleich angehalten."))
        for root in state["roots"]:
            if not root["enabled"] or identity and root["id"] != identity:
                continue
            if not identity and root.get("next_try", 0) > time.time():
                continue
            try:
                reconcile(config, root, lambda: save(state), progress)
                root["failures"] = 0
                root["next_try"] = 0
                save(state)
            except Exception as error:
                root["failures"] = min(5, root.get("failures", 0) + 1)
                root["next_try"] = time.time() + min(900, 30 * 2 ** root["failures"])
                root["status"] = tr("Abgleich angehalten: ") + str(error)
                save(state)
                from lumen_notifications import report
                report('Lumen Drive',root['id'],True,tr('Drive-Abgleich braucht deine Aufmerksamkeit'),
                       tr('Öffne die verbundenen Ordner in Lumen Files und prüfe den Abgleich.'),target='app:drive')
                if identity:
                    raise
            else:
                from lumen_notifications import report
                bad=bool(root.get('conflicts') or root.get('errors'))
                report('Lumen Drive',root['id'],bad,tr('Drive-Abgleich braucht deine Aufmerksamkeit') if bad else tr('Drive-Abgleich wieder in Ordnung'),
                       tr('Öffne die verbundenen Ordner in Lumen Files und prüfe den Abgleich.') if bad else '',target='app:drive')
        return state


if __name__ == "__main__":
    import signal

    signal.alarm(180)
    if any(r["enabled"] for r in read()["roots"]):
        synchronize()
