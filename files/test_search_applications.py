"""The real app catalogue stays responsive and cannot redirect early keyboard input."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class AppSearchTest(unittest.TestCase):
    def run_search(self, body):
        setup = '''
import time
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QSettings
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
app = QGuiApplication([])
prefs = QSettings('Lumen', 'Assistant')
prefs.setValue('search/files', False)
prefs.sync()
apps = Path.home() / '.local/share/applications'
apps.mkdir(parents=True)
def install(name, icon=''):
    path = apps / 'org.example.Delayed.desktop'
    path.write_text('[Desktop Entry]\\nType=Application\\nName=' + name + '\\nExec=/usr/bin/true\\n'
                    + ('Icon=' + icon + '\\n' if icon else ''))
    return path
def until(check):
    deadline = time.monotonic() + 5
    while not check() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert check()
'''
        with tempfile.TemporaryDirectory() as profile:
            env = dict(os.environ, HOME=profile, XDG_CONFIG_HOME=profile+'/config', XDG_DATA_HOME=profile+'/.local/share',
                       LUMEN_DATA=profile+'/state', LUMEN_TOOLS_DATA=profile+'/tools', QT_QPA_PLATFORM='offscreen')
            child = subprocess.run(['dbus-run-session', '--', sys.executable, '-c', setup+body], env=env,
                                   cwd=Path(__file__).parent, text=True, capture_output=True, timeout=20)
            self.assertEqual(child.returncode, 0, child.stdout + child.stderr)

    def test_early_enter_opens_exact_app_once_and_cancelled_input_never_launches(self):
        self.run_search('''
from threading import Event
from search_applications import ApplicationCatalogue
release = Event()
def read(catalogue):
    release.wait(5)
    catalogue._loaded.emit([('Unique Start', 'org.example.Delayed.desktop', 'example-start')])
install('Unique Start')
with patch.object(ApplicationCatalogue, '_read', read):
    c = SearchController('/tmp')
    try:
        with patch('search_controller.subprocess.Popen') as launch, patch.object(c.backend, 'send') as send:
            c.set_query('Other')
            c.submit()
            c.set_query('Unique Start')
            c.submit()
            c.submit()
            assert c.selectedIndex == -1
            launch.assert_not_called()
            send.assert_not_called()
            release.set()
            until(lambda: c.applications.ready)
            launch.assert_called_once()
            assert launch.call_args.args[0][-1].endswith('/org.example.Delayed.desktop')
            send.assert_not_called()
    finally:
        release.set()
        c.shutdown()
''')

    def test_installed_changed_and_removed_launchers_update_in_the_open_search(self):
        self.run_search('''
c = SearchController('/tmp')
def titles():
    return [row['title'] for row in c.results if row['kind'] == 'app']
try:
    c.set_query('SampleFixture')
    until(lambda: c.applications.ready)
    assert titles() == []
    path = install('SampleFixture A', 'folder-pictures')
    until(lambda: titles() == ['SampleFixture A'])
    assert c.results[c.selectedIndex]['icon'] == 'folder-pictures'
    local_icon = Path.home() / 'sample # logo.png'
    install('SampleFixture B', str(local_icon))
    until(lambda: titles() == ['SampleFixture B'])
    assert c.selectedIndex == 0 and c.results[0]['value'] == 'org.example.Delayed.desktop'
    assert c.results[0]['icon'] == local_icon.as_uri()
    path.unlink()
    until(lambda: titles() == [])
    assert c.selectedIndex == -1
    with patch.object(c.backend,'send') as send:
        c.submit()
        send.assert_not_called()
finally:
    c.shutdown()
''')

    def test_catalogue_outage_on_repeated_enter_never_sends_app_names_to_the_model(self):
        self.run_search('''
from search_applications import ApplicationCatalogue
answers = [None, None, None, []]
def read(catalogue):
    catalogue._loaded.emit(answers.pop(0))
with patch.object(ApplicationCatalogue, '_read', read):
    c = SearchController('/tmp')
    try:
        until(lambda: c.applications.failed)
        with patch.object(c.backend, 'send') as send:
            for name in ('Calculator', 'Editor'):
                c.set_query(name)
                assert c.selectedIndex == -1
                c.submit()
                until(lambda: not c.applications.pending)
                assert c.applications.failed and c.selectedIndex == -1 and c.error
                send.assert_not_called()
            c.applications.start()
            until(lambda: not c.applications.failed)
            send.assert_not_called()
            assert c.selectedIndex >= 0 and not c.error
            c.show_error('Another source failed.')
            c.search()
            assert c.error == 'Another source failed.'
    finally:
        c.shutdown()
''')

    def test_apps_off_and_hidden_do_not_reread_the_catalogue_until_needed(self):
        self.run_search('''
from search_applications import ApplicationCatalogue
reads = []
def read(catalogue):
    reads.append(True)
    catalogue._loaded.emit([('SampleFixture', 'example.desktop', 'example')])
prefs.setValue('search/apps', False)
prefs.sync()
with patch.object(ApplicationCatalogue, '_read', read):
    c = SearchController('/tmp')
    try:
        c.set_query('SampleFixture')
        c.applications._stale()
        assert not c.applications.pending and not reads
        prefs.setValue('search/apps', True)
        prefs.sync()
        c.reload_settings()
        until(lambda: c.applications.ready)
        assert len(reads) == 1
        c.hidden()
        c.applications._stale()
        assert not c.applications.pending and len(reads) == 1
        c.activate_search()
        until(lambda: not c.applications.pending)
        assert len(reads) == 2
        assert c.results[c.selectedIndex]['value'] == 'example.desktop'
    finally:
        c.shutdown()
''')
