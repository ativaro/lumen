"""Seal: no test run reaches the Lumen installed on this computer. scripts/test-desktop.sh gives every test file a
profile of its own; a bare pytest run in a desktop session is sealed here, before a test module imports."""
import os
import tempfile

if os.environ.get('XDG_RUNTIME_DIR', '/run/user/').startswith('/run/user/'):
    _profile = tempfile.TemporaryDirectory(prefix='lumen-tests-')  # gone at exit, and a service started in it with it
    for _name in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
        os.environ[_name] = os.path.join(_profile.name, _name)
        os.mkdir(os.environ[_name], 0o700)
    if '/run/user/' in os.environ.get('DBUS_SESSION_BUS_ADDRESS', ''):
        del os.environ['DBUS_SESSION_BUS_ADDRESS']  # the bus of the session, where the running apps are
