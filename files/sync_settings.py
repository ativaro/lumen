"""Settings over the existing synchronizers; no model or new data transport."""
import fcntl
import json
import time
from pathlib import Path

import lumen_connect as connector
import sync_identity
from lumen_i18n import tr
from lumen_store import Store


def prepare_connection():
    import memory_sync, drive_sync
    store = Store()
    connector.ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (connector.ROOT/'pairing.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = connector.read_config()
        if config.get('sync_binding'):
            return sync_identity.prepare(config, [])
        aliases = [(['memory'], memory_sync.connection_scope(config)),
                   (['drive'], drive_sync.scope(config))]
        prepared = sync_identity.prepare(config, aliases)
        if connector.read_config() != config: raise ValueError("Connection changed during setup")
        connector.save_private(connector.CONFIG, json.dumps(prepared))
        return prepared


def snapshot():
    import drive_sync
    store = Store()
    memory = store.setting('memory/sync-choice', {})
    memory_state = store.setting('memory/server-sync/'+memory.get('scope', ''), {})
    connection_error = False
    notice = ''
    try:
        config = connector.read_config()
        server = config['server']
        if sync_identity.outdated(config):
            notice = str(sync_identity.Outdated())
    except FileNotFoundError:
        server = ''
    except (OSError, ValueError):
        server = ''
        connection_error = True
    rows = dict(
        memory=dict(enabled=bool(memory.get('enabled')), last_sync=memory_state.get('last_sync', 0),
                    conflicts=len(memory_state.get('conflicts', {}))),
        preferences={k:v for k,v in store.setting('sync/preferences', {}).items() if k in ('enabled','last_sync','conflicts','reason')},
    )
    for domain, row in rows.items():
        report = store.setting('sync/report/'+domain, {})
        if report.get('time', 0) > row.get('last_sync', 0) and report.get('ok') is False:
            row['error'] = report.get('error', tr('Abgleich nicht abgeschlossen'))
        row['status'] = state_label(row)
    rows['drive'] = [dict(id=r['id'], name=Path(r['path']).name, enabled=r['enabled'],
                          status=r.get('status', ''), conflicts=len(r.get('conflicts', {})),
                          skipped=len(r.get('errors', [])), last_sync=r.get('last_sync', 0),
                          **({'notice': str(drive_sync.reconnect_required())} if drive_sync.outdated(r) else {}))
                     for r in drive_sync.read()['roots']]
    rows['server'] = server
    if notice:
        rows['notice'] = notice
    if connection_error:
        rows['connection_error'] = True
    return rows


def state_label(row):
    reason = row.get('reason', '')
    if row.get('conflicts') or reason in ('conflict', 'incoming'): return tr('Konflikt / neue Fassung prüfen')
    if reason in ('connection_changed', 'uncertain', 'remote_changed', 'error'): return tr('Prüfung erforderlich')
    if not row.get('enabled'): return tr('Pausiert')
    if reason == 'server_paused': return tr('Am Server pausiert')
    if row.get('error'): return tr('Prüfung erforderlich')
    if not row.get('last_sync') or time.time()-row['last_sync'] > 180: return tr('Wartet auf Abgleich')
    return tr('Aktuell')


def configure(domain, enabled):
    store = Store()
    if domain in ('notes', 'attachments', 'projects'):
        if enabled: raise ValueError(tr('Lumen Notes und Projekte werden direkt auf dem Lumen Server bearbeitet.'))
        return dict(enabled=False, reason='server_owned')
    if domain == 'memory':
        import memory_sync
        config = prepare_connection() if enabled else None
        return memory_sync.configure(store, enabled, memory_sync.connection_scope(config) if enabled else '')
    if domain == 'drive':
        import drive_sync
        config = prepare_connection() if enabled else None
        with drive_sync.locked():
            state = drive_sync.read()
            if enabled and state['scope'] != drive_sync.scope(config):
                raise ValueError('Drive account changed; select folders again.')
            for root in state['roots']: root['enabled'] = bool(enabled)
            drive_sync.save(state)
        return
    if domain == 'preferences':
        import preferences_sync
        return preferences_sync.configure(store, enabled)
    raise ValueError('Unknown synchronization area')


def sync_now(progress=lambda text: None, manual=False):
    import memory_sync, drive_sync
    store = Store()
    try:
        prepare_connection()
    except Exception as error:
        for name in ('memory','preferences'):
            store.set_setting('sync/report/'+name, dict(time=time.time(),ok=False,error=type(error).__name__))
        if isinstance(error, sync_identity.Outdated):
            # The background pass stops here; without a notice nobody would learn why.
            from lumen_notifications import report as notify
            notify('Lumen Synchronisation','memory',True,tr('Abgleich braucht Aufmerksamkeit'),str(error),target='app:settings')
        raise
    from preferences_sync import synchronize as preferences
    def drive():
        roots = [r for r in drive_sync.read()['roots'] if r['enabled']]
        if not roots: return {}
        if manual:
            for root in roots: drive_sync.synchronize(root['id'])
            return drive_sync.read()
        return drive_sync.synchronize()
    operations = dict(memory=lambda: memory_sync.synchronize(store),
                      drive=drive,
                      preferences=lambda: preferences(store))
    results = {}
    for name, operation in operations.items():
        progress(name)
        try:
            result = operation() or {}
            report = dict(time=time.time(), ok=True)
            results[name] = result
            if name == 'memory':
                conflicts=result.get('conflicts',0)
                if isinstance(conflicts,list): conflicts=len(conflicts)
                report.update(enabled=result.get('enabled',False),conflicts=conflicts)
        except Exception as error:
            # Remote error bodies may contain private data; expose only an error class.
            report = dict(time=time.time(), ok=False, error=type(error).__name__)
            results[name] = report
        store.set_setting('sync/report/'+name, report)
        if name == 'memory':
            store.set_setting('memory/sync-status', report)
        if name == 'memory':
            from lumen_notifications import report as notify
            outcome=results[name]
            bad=not report['ok'] or bool(outcome.get('conflicts')) or outcome.get('reason') in ('conflict','incoming','uncertain','connection_changed')
            notify('Lumen Synchronisation',name,bad,
                   tr('Abgleich braucht Aufmerksamkeit') if bad else tr('Abgleich wieder in Ordnung'),
                   tr('Öffne Server & Verbindung und prüfe den betroffenen Bereich.') if bad else '',
                   target='app:settings')

    return results


if __name__ == '__main__':
    import signal
    import sys
    signal.alarm(180)
    try:
        request = json.load(sys.stdin)
        results = {}
        if request['action'] == 'configure': configure(request['domain'], request['enabled'])
        elif request['action'] == 'sync': results = sync_now(manual=request.get('manual',False))
        elif request['action'] == 'prepare': prepare_connection()
        elif request['action'] != 'status': raise ValueError('Unknown action')
        if request['action'] in ('configure', 'sync') and request.get('reply') == 'outcome':
            failed = any(item.get('error') for item in results.values() if isinstance(item, dict))
            print(json.dumps({'ok': not failed}))
        else:
            print(json.dumps(snapshot()))
    except Exception as error:
        print(json.dumps(dict(error=type(error).__name__)))
        sys.exit(1)
