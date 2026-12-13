"""Stable data-sync scopes; identity is verified online, AI grants stay separate."""
import hashlib
import json
from uuid import UUID
import lumen_connect as connector
from lumen_i18n import tr
from seat_notice import WAY

_VERIFIED = object()


class Outdated(ValueError):
    """A binding of another format: not read further, the desktop has to be connected again."""
    def __init__(self):
        super().__init__(tr('Diese Serververbindung ist veraltet: Bitte den Desktop neu verbinden; lokale Dateien und Notizen bleiben erhalten.') + ' ' + tr(WAY))


def outdated(config):
    bound = config.get('sync_binding')
    return bound is not None and (not isinstance(bound, dict) or bound.get('version') != 2)


def identity(config, user):
    return dict(server=config['server'], user_id=str(UUID(user['id'])),
                device_id=str(UUID(user['device_id'])))


def key(parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def scope(config, parts, legacy):
    bound = config.get('sync_binding')
    if bound is None:
        return legacy
    if outdated(config):
        raise Outdated()
    stamp = key([config['server'], config.get('device_id'), config.get('token'), bound])
    if config.get(_VERIFIED) != stamp:
        current = identity(config, connector.request(config, '/bridge/me'))
        if current != bound.get('identity') or current['device_id'] != config.get('device_id'):
            raise ValueError('Synchronization account changed; review the connection in settings.')
        config[_VERIFIED] = stamp
    return saved_scope(config, parts, legacy)


def saved_scope(config, parts, legacy):
    """Local comparison for status and saved checkpoints. scope() verifies online before sync."""
    bound = config.get('sync_binding')
    if bound is None:
        return legacy
    if outdated(config):
        raise Outdated()
    alias = bound.get('aliases', {}).get(key(parts))
    if alias is not None:
        if not isinstance(alias, str) or len(alias) != 64 or any(c not in '0123456789abcdef' for c in alias):
            raise ValueError('Invalid synchronization scope.')
        return alias
    return key([bound['identity'], parts])


def prepare(config, aliases):
    """Called only during pairing or explicit setup, before persisting connection."""
    current = identity(config, connector.request(config, '/bridge/me'))
    if current['device_id'] != config.get('device_id'):
        raise ValueError('Device identity mismatch.')
    if config.get('sync_binding'):
        scope(config, ['verify'], '0' * 64)
        return {k:v for k,v in config.items() if isinstance(k,str)}
    return dict(config, sync_binding=dict(version=2, identity=current,
                aliases={key(parts):value for parts,value in aliases}))
