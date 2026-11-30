"""Serve fresh, read-only menu data over the parent topbar's private pipes."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import sys
import threading

from lumen_i18n import language, tr
from topbar_activity import recent, snapshot
# Warm the parsers once. Task rows, document history and pairing are read only on request.
import recent_documents
import lumen_conversation_binding
import lumen_store
import updater_data


def serve():
    lock = threading.Lock()
    pending = set()

    def read(topic):
        try:
            data = snapshot() if topic == 'activity' else dict(items=recent())
            reply = dict(topic=topic, details=data, error='')
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, RuntimeError):
            reply = dict(topic=topic, error=tr('Systemaktion fehlgeschlagen. Bitte den aktuellen Status prüfen.'))
        with lock:
            pending.remove(topic)
            print(json.dumps(reply, ensure_ascii=False), flush=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        print(json.dumps(dict(ready=1, language=language())), flush=True)
        while line := sys.stdin.buffer.readline(16):
            if line not in (b'activity\n', b'recent\n'):
                return
            topic = line[:-1].decode('ascii')
            with lock:
                if topic in pending:
                    return
                pending.add(topic)
            pool.submit(read, topic)
