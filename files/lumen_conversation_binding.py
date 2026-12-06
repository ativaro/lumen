"""Tie desktop conversation references to the current server pairing."""
import hashlib

PREFIX = 'lumen-server/'


def connection():
    from lumen_connect import read_config
    config = read_config()
    if not config.get('token'):
        raise ValueError('Not paired')
    binding = hashlib.sha256((config['server'] + '\0' + config['token']).encode()).hexdigest()[:24]
    return config, binding


def has_pairing():
    """Whether this desktop holds a pairing at all. Only the file is looked at; the service reads it."""
    from lumen_connect import CONFIG
    return CONFIG.is_file()
