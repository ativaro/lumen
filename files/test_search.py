"""Production search entry point, external themes and checkpoint migration."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class SearchTest(unittest.TestCase):
    def run_search(self, script):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(['dbus-run-session', '--', sys.executable, '-c', script],
                cwd=Path(__file__).parent, timeout=15, capture_output=True, text=True,
                env=os.environ | {'HOME':tmp, 'XDG_CONFIG_HOME':tmp+'/config',
                    'LUMEN_DATA':tmp+'/state', 'LUMEN_TOOLS_DATA':tmp+'/tools',
                    'QT_QPA_PLATFORM':'offscreen', 'QT_QUICK_BACKEND':'software', 'LUMEN_CRASH_CHILD':'1'})
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)

    def test_sources_change_in_the_running_search_and_leave_the_draft_intact(self):
        self.run_search('''
import os, time
from pathlib import Path
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from search_controller import SearchController

app = QGuiApplication([])
root = Path.home()
(root/'Report.txt').write_text('fixture')
c = SearchController(root, applications=[('Report editor','org.example.Report.desktop')])
def kinds():
    deadline = time.monotonic()+5
    while (c.debounce.isActive() or c.scan_jobs) and time.monotonic()<deadline: QTest.qWait(20)
    assert not c.scan_jobs
    return [r['kind'] for r in c.results]
try:
    c.set_query('Report')
    assert kinds()==['app','file','question'],c.results
    c.search(); assert c.process is not None
    c.settings.setValue('search/files',False); c.reload_settings()
    assert c.process is None and kinds()==['app','question']
    c.settings.setValue('search/apps',False); c.reload_settings()
    assert kinds()==['question'] and c.query=='Report'
    c.hidden()
    c.set_query('Report.')
    assert not c.debounce.isActive()
    c.settings.setValue('search/files',True); c.reload_settings()
    assert c.process is None
    c.activate_search()
    assert kinds()==['file','question']
    c.show_conversation(); c.set_query('Unsent draft')
    c.settings.setValue('search/apps',True); c.reload_settings(); c.activate_search()
    assert c.conversation and c.query=='Unsent draft' and c.process is None
finally: c.shutdown()
''')

    def test_saved_places_merge_with_live_files_and_keep_the_keyboard_target(self):
        self.run_search('''
import time
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QSettings
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from search_controller import SearchController

app = QGuiApplication([])
root = Path.home()/'Documents'
folder = root/'Project Archive'
folder.mkdir(parents=True)
(root/'Archive.txt').touch()
files = QSettings('Lumen','Files')
def save(name, value):
    files.setValue(name, value)
    files.sync()
save('favorites', [str(folder)])
save('network_servers', ['smb://example.invalid/archive'])
c = SearchController(root, applications=[])
hidden = []
c.hideRequested.connect(lambda: hidden.append(True))
def wait_for(check):
    deadline = time.monotonic()+5
    while not check() and time.monotonic()<deadline:
        QTest.qWait(20)
    assert check(), c.results
def kinds():
    return [row['kind'] for row in c.results]
def local():
    return next(row for row in c.results if row['title']==folder.name)
def selected():
    return c.results[c.selectedIndex]
try:
    with patch('search_saved_places.open_folder') as opened:
        c.set_query('Archive')
        assert kinds()==['place','place','question']
        c.move_selection(2)
        wait_for(lambda: 'file' in kinds())
        assert kinds()==['place','place','file','question'] and selected()['kind']=='question'
        assert local()['kind']=='place' and sum(r['title']==folder.name for r in c.results)==1
        opened.assert_not_called()
        c.activate_result(0)
        opened.assert_called_once_with('smb://example.invalid/archive')
        opened.reset_mock()
        c.move_selection(c.results.index(local())-c.selectedIndex)
        save('favorites', [])
        wait_for(lambda: local()['kind']=='folder')
        assert selected()['kind']=='folder' and selected()['value']==str(folder)
        save('favorites', [str(folder)])
        wait_for(lambda: selected()['kind']=='place')
        original=local()
        # Another process opts out before the settings watcher runs.
        preferences=QSettings('Lumen','Assistant')
        preferences.setValue('search/places',False); preferences.sync()
        c.activate_result(c.results.index(original),'place',original['value'])
        opened.assert_not_called()
        assert hidden==[True] and 'place' not in kinds() and selected()['value']==str(folder)
        preferences.setValue('search/files',False)
        preferences.setValue('search/places',True); preferences.sync()
        wait_for(lambda: kinds()==['place','place','question'])
        c.show_conversation()
        new_folder=root/'Archive formats'; new_folder.mkdir()
        save('favorites',[str(new_folder)])
        QTest.qWait(130)
        c.browse()
        assert any(r['title']==new_folder.name for r in c.results) and not any(r['title']==folder.name for r in c.results)
        c.hidden(); save('favorites',[str(folder)]); c.activate_search()
        original=local()
        save('favorites',[])
        c.activate_result(c.results.index(original),'place',original['value'])
        opened.assert_not_called()
        assert c.error and hidden==[True] and not any(r['title']==folder.name for r in c.results)
        c.activate_result(0)
        assert not c.error and hidden==[True,True]
        opened.reset_mock()
        stale=c.results[0]
        save('network_servers',[])
        c.activate_result(0,'place',stale['value'])
        assert c.error
        c.set_query('Archive 2026')
        assert not c.error
        c.show_error('Other service is unavailable')
        save('network_servers',['smb://example.invalid/archive'])
        c.set_query('Archive')
        wait_for(lambda: 'place' in kinds())
        c.activate_result(c.results.index(next(r for r in c.results if r['kind']=='place')))
        assert c.error=='Other service is unavailable'
finally:
    c.shutdown()
''')

    def test_saved_places_option_is_on_the_native_search_page(self):
        self.run_search('''
from unittest.mock import patch
from PySide6.QtCore import Qt, QSettings
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QPushButton
from PySide6.QtTest import QTest
from app import create_app
from lumen_i18n import tr
from settings_dialog import SettingsDialog
from settings_krunner import KRunnerModules

app = create_app('graphite')
settings = SettingsDialog(load_system=False)
page = settings.app_pages['search']
settings.open_page(page)
settings.show()
QTest.qWait(20)
view = settings.stack.widget(page)
option = next(c for c in view.findChildren(QCheckBox) if c.text() == tr('Gemerkte Orte aus Lumen Files finden'))
assert option.isVisible() and option.isChecked()
with patch('settings_krunner.SettingsProcess', autospec=True) as helper:
    option.setFocus()
    QTest.keyClick(option, Qt.Key_Space)
    assert not QSettings('Lumen', 'Assistant').value('search/places', True, type=bool)
    helper.assert_not_called()

    assert any(label.isVisible() and label.text() == tr('Plasma-Suche') for label in view.findChildren(QLabel))
    entry, = [b for b in view.findChildren(QPushButton) if b.text() == tr('KRunner-Module verwalten …')]
    assert entry.isVisible()
    QTest.mouseClick(entry, Qt.LeftButton)
    dialog = QApplication.activeModalWidget()
    assert isinstance(dialog, KRunnerModules) and dialog.parentWidget() is settings
    helper.assert_called_once_with(dialog, 'lumen-runner-modules')
    helper.return_value.run.assert_called_once()
    assert helper.return_value.run.call_args.args[0] == ['--list']
    dialog.reject()
    assert settings.stack.currentIndex() == page and not option.isChecked()
    assert not QSettings('Lumen', 'Assistant').value('search/places', True, type=bool)
settings.close()
''')

    def test_opening_search_or_composer_does_not_load_saved_places(self):
        self.run_search('''
from pathlib import Path
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
a=QGuiApplication([])
with patch('search_saved_places.SavedPlaces.refresh',return_value=False) as read:
    c=SearchController(Path.home(),applications=[])
    try:
        c.activate_search()
        c.set_query('/profile/folder')
        c.set_query('=2+2')
        c.show_conversation();c.set_query('Unsent draft');c.reload_settings()
        read.assert_not_called()
        c.browse()
        assert read.call_count==1
        c.set_query('Archive');c.set_query('Archive 2026')
        assert read.call_count==1
    finally:
        c.shutdown()
''')

    def test_settings_results_and_enter_before_debounce(self):
        self.run_search('''
from pathlib import Path
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
from settings_destinations import matching_pages

app = QGuiApplication([])
c = SearchController(Path.home(), applications=[('Network tools','network.desktop')])
c.settings.setValue('search/files', False)
c.reload_settings()
hidden = []
c.hideRequested.connect(lambda: hidden.append(True))
try:
    for term, flag in [('Schriftgröße','--fonts'),('Wi-Fi settings','--network-profiles'),
                       ('Bildschirmauflösung','--displays'),('Spiegeln','--displays'),('projector','--displays'),
                       ('Monitor ausschalten','--displays'), ('active displays','--displays'),
                       ('font size','--fonts'), ('Netzwerk','--network-profiles'),
                       ('WLAN vergessen','--network-profiles'), ('forget wi-fi','--network-profiles'),
                       ('VPN-Profil entfernen','--network-profiles'), ('remove network profile','--network-profiles'),
                       ('KRunner Favoriten','--krunner-modules'), ('Plasma search plugins','--krunner-modules'),
                       ('Suche','--search-settings'), ('search','--search-settings'),
                       ('settings',''), ('Lumen Einstellungen','')]:
        assert matching_pages(term)[0][1] == flag, (term, matching_pages(term))
    assert not matching_pages('mein-reiseplan.pdf')
    assert not matching_pages('x')
    assert not matching_pages('/fonts')
    c.settings.setValue('search/files', True)
    c.reload_settings()
    c.set_query('wlan')
    assert c.results[0]['value'] == '--network-profiles' and c.process is None and c.debounce.isActive()
    with patch('search_controller.subprocess.Popen') as launch:
        c.submit()
        assert launch.call_args.args[0][-1] == '--network-profiles'
        assert hidden == [True]
    c.set_query('fonts')
    with patch('search_controller.subprocess.Popen') as launch:
        c.activate_result(0, 'setting', '--network-profiles')  # Click from the previous result list.
        launch.assert_not_called()
        assert c.results[0]['value'] == '--fonts' and hidden == [True]
    c.set_query('Wie ändere ich WLAN?')
    c.search()
    assert c.results[0]['kind'] == 'question'
    c.set_query('WLAN')
    c.search()
    with patch('search_controller.subprocess.Popen', side_effect=OSError('cannot start')):
        c.activate_result(0, 'setting', '--network-profiles')
        assert c.error == 'cannot start' and hidden == [True]
    c.settings.setValue('search/files', False)
    c.settings.setValue('search/settings', False)
    c.reload_settings()
    assert [r['kind'] for r in c.results] == ['question']
    c.set_query('Network')
    c.search()
    assert [r['kind'] for r in c.results] == ['app', 'question']
finally:
    c.shutdown()
''')

    def test_local_addresses_use_files_and_respect_file_search_preference(self):
        self.run_search('''
from pathlib import Path
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
from search_paths import local_path

app = QGuiApplication([])
root = Path.home()
assert local_path('~/A B', root) == str(root/'A B')
assert local_path('./todo', root) == str(root)+'/./todo'
assert local_path('file://localhost/tmp/A%20B', root) == '/tmp/A B'
for query in ('file://server/share/a', 'file:///tmp?x', 'file:///tmp/a#b', '//server/share'):
    assert local_path(query, root) == ''
assert local_path('Report', root) is None
c = SearchController(root, applications=[])
try:
    with patch.object(c.paths.worker, 'run') as run, patch('lumen_detail_routes.launch') as launch, patch.object(c.backend, 'send') as send:
        c.set_query('~/Report')
        c.submit()
        assert run.call_args.kwargs['payload'] == str(root/'Report')
        c.paths.loaded({'exact': {'path': str(root/'Report'), 'directory': True}, 'matches': []})
        launch.assert_called_once_with('lumen-files', ['--open-folders', str(root/'Report')])
        launch.reset_mock()
        c.set_query('~/Rep')
        c.submit()
        c.paths.loaded({'exact':None,'matches':[{'path':str(root/'Report.pdf'),'directory':False}]})
        launch.assert_not_called()
        c.submit()
        launch.assert_called_once_with('lumen-files', ['--reveal-items', str(root/'Report.pdf')])
        c.set_query('file://server/private')
        assert c.results[0]['kind']=='path-info'
        c.submit()
        run.reset_mock()
        c.settings.setValue('search/files',False)
        c.reload_settings()
        c.set_query('/private/letter')
        assert not c.paths.timer.isActive() and c.results[0]['kind']=='path-info'
        c.submit()
        run.assert_not_called()
        send.assert_not_called()
finally:
    c.shutdown()
''')

    def test_calculations_respect_search_intent_selection_and_changes(self):
        self.run_search('''
from pathlib import Path
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_calculator import calculation
from search_controller import SearchController

app = QGuiApplication([])
c = SearchController(Path.home(), applications=[])
c.settings.setValue('search/files', False)
c.reload_settings()
clipboard = app.clipboard()
try:
    for term in ['budget2.pdf', '2026-11-30', '30.11.2026', '12/01/26', '192.168.1.1',
                 '-25', '/etc/2+3', '2nd draft', 'how much is 2+2?', '2 m in report.pdf?']:
        assert calculation(term) is None, term
    for term in ['(2+3)*4', '15 % von 80', '2.5 km to m', '1/2', '9−3']:
        assert calculation(term) == term, term
    assert calculation('= sqrt(9)') == 'sqrt(9)'
    with patch.object(c.calculator.worker,'run') as run, patch.object(c.backend,'send') as send:
        c.set_query('= 2+2')
        assert [row['kind'] for row in c.results] == ['math-wait']
        c.submit()
        assert run.call_args.kwargs['payload'] == '2+2'
        c.calculator.loaded({'result': '4'})
        assert clipboard.text() == '4'
        c.set_query('2 * 3')
        c.submit()
        c.move_selection(1)
        c.calculator.loaded({'result':'6'})
        assert clipboard.text() == '4' and c.results[c._selection]['kind']=='question'
        c.activate_result(0, 'math','4')
        assert clipboard.text() == '4'
        c.activate_result(0, 'math','6')
        assert clipboard.text() == '6'
        c.set_query('= 1 / 0')
        c.submit()
        c.calculator.loaded({'result': None})
        c.submit()
        assert c.results[0]['kind']=='math-info' and clipboard.text() == '6'
        c.set_query('= 9+9')
        c.submit()
        c.set_query('Meeting notes')
        c.calculator.loaded({'result':'18'})
        assert c.results[0]['kind']=='question' and clipboard.text()=='6'
        c.set_query('= 12+4')
        c.hidden()
        c.calculator.loaded({'result':'16'})
        assert clipboard.text() == '6'
        c.settings.setValue('search/calculator', False)
        c.activate_search()
        assert all(not row['kind'].startswith('math') for row in c.results)
        send.assert_not_called()
finally:
    c.shutdown()
''')

    def test_unavailable_overview_history_does_not_interrupt_local_results(self):
        self.run_search('''
from pathlib import Path
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
app = QGuiApplication([])
c = SearchController(Path.home(), applications=[])
b = c.backend
try:
    c.set_query('= 2+2')
    c.update_sessions([{'id':'known', 'title':'Saved session'}])
    with patch.object(b, 'ask') as ask:
        b.refresh_sessions(overview=True)
        ask.call_args.args[2]('Offline')
        assert c.historyError == 'Offline' and c.error == '' and c.sessions[1]['id'] == 'known'
        ask.call_args.args[1]({'sessions':[{'id':'recent','title':'Recent session'}]})
        assert c.historyError == '' and c.sessions[1]['id'] == 'recent'
        c.load_sessions()
        assert ask.call_args.args[2] is None
    b.execution = 'server'
    with patch.object(b, '_run') as run:
        b.refresh_sessions(overview=True)
        op = run.call_args.args[0]
        b._received((b.generation, op, None, True))
        assert c.historyError and not c.error and c.sessions[1]['id'] == 'recent'
        b._received((b.generation, op, {'items':[]}, False))
        assert not c.historyError
        c.load_sessions()
        b._received((b.generation, run.call_args.args[0], None, True))
        assert c.error
finally:
    c.shutdown()
''')

    def test_resident_search_tracks_external_themes_and_refreshes_on_activation(self):
        self.run_search('''
import subprocess,sys,time
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from search_controller import SearchController
from search_qml import create_window, Activation
app=QGuiApplication([]);c=SearchController(applications=[])
engine,w=create_window(app,c);activation=Activation(w,c)
c.restore_recovery({'conversation':True,'chat':{'session':'preserved','draft':'keep draft'}})
def save(theme):
 subprocess.run([sys.executable,'-c',"from PySide6.QtCore import QSettings;s=QSettings('Lumen','Assistant');s.setValue('appearance',"+repr(theme)+");s.sync()"],check=True)
try:
 for name in ('glass','graphite','atelier','midnight'):
  save(name);deadline=time.monotonic()+2
  while c.theme['name']!=name and time.monotonic()<deadline:QTest.qWait(10)
  assert c.theme['name']==name,name
  assert c.query=='keep draft' and c.backend.session=='preserved'
 c.watcher.blockSignals(True);save('atelier');activation.Activate()
 assert c.theme['name']=='atelier' and c.query=='keep draft'
finally:c.shutdown();w.hide();engine.deleteLater();QTest.qWait(10)
''')


if __name__ == '__main__': unittest.main()
