"""Compact entry reaches the same desktop process and expands without submitting."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class ActivationTest(unittest.TestCase):
    def test_a_restored_session_opens_where_one_was(self):
        with tempfile.TemporaryDirectory() as tmp:
            program=Path(__file__).resolve().parents[1]/'agent-app/main.py'
            env=dict(os.environ,QT_QPA_PLATFORM='offscreen',QT_QUICK_BACKEND='software',XDG_CONFIG_HOME=tmp,
                     LUMEN_DATA=tmp+'/state',LUMEN_TOOLS_DATA=tmp+'/tools',LUMEN_OPENCODE_BIN='/nonexistent/lumen-test-engine',LUMEN_CRASH_CHILD='1')
            script=r'''
import importlib.util,sys
from unittest.mock import patch
from PySide6.QtQuickControls2 import QQuickStyle
spec=importlib.util.spec_from_file_location('desktop',sys.argv[1]);d=importlib.util.module_from_spec(spec);spec.loader.exec_module(d)
QQuickStyle.setStyle('Basic')
app=d.create_app('graphite');app.setQuitOnLastWindowClosed(False)
with patch('desktop_backend.DesktopBackend.refresh_sessions'):
 def started():
  w=d.LumenWindow(sys.argv[2],defer_studio=True);w.open_search();return w
 before=started()
 before.chat.backend.session='kept'
 before.chat.backend.messages=[dict(info=dict(role='user',id='u'),parts=[dict(type='text',text='Where I was')])]
 before.search_controller.sync_panel()
 def restored():
  state=before.recovery_state();after=started()
  assert not after.search_controller.conversation
  after.chat.backend.sessionsChanged.emit([dict(id='kept',title='Where I was',time=dict(updated=1))])
  after.restore_recovery(state);return after
 # In a conversation of the search window: back in it, not on the overview.
 after=restored()
 assert after.search_window.isVisible() and after.search_controller.conversation and after.search_controller.messages
 # On the tasks view, with the conversation behind it.
 before.search_controller.browse();before.search_window.setProperty('section',1)
 after=restored()
 assert not after.search_controller.conversation and after.search_window.property('section')==1
 # In the detail window.
 before.expand_search()
 after=restored()
 assert after.isVisible() and not after.search_window.isVisible()
 assert after.chat.heading.text()=='Where I was', after.chat.heading.text()
'''
            result=subprocess.run(['dbus-run-session','--','python','-c',script,str(program),tmp],env=env,capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_compact_then_full_relaunch_keeps_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            program=Path(__file__).resolve().parents[1]/'agent-app/main.py'
            env=dict(os.environ,QT_QPA_PLATFORM='offscreen',QT_QUICK_BACKEND='software',XDG_CONFIG_HOME=tmp,
                     LUMEN_DATA=tmp+'/state',LUMEN_TOOLS_DATA=tmp+'/tools',LUMEN_OPENCODE_BIN='/nonexistent/lumen-test-engine',LUMEN_CRASH_CHILD='1')
            script=r'''
import importlib.util,sys
from unittest.mock import patch
from PySide6.QtCore import QTimer,QProcess
from PySide6.QtWidgets import QApplication
from PySide6.QtQuickControls2 import QQuickStyle
spec=importlib.util.spec_from_file_location('desktop',sys.argv[1]);d=importlib.util.module_from_spec(spec);spec.loader.exec_module(d)
QQuickStyle.setStyle('Basic')
app=d.create_app('graphite');app.setQuitOnLastWindowClosed(False)
from PySide6.QtDBus import QDBusConnection
with patch('desktop_backend.DesktopBackend.refresh_sessions'):
 unused=d.LumenWindow(sys.argv[2],defer_studio=True)
 assert unused.recovery_state()['page']==0 and unused.close()
 assert unused._task_controller is None and unused.studio is None
 w=d.LumenWindow(sys.argv[2],defer_studio=True);activation=d.DesktopActivation();activation.window=w
 assert w.studio is None and w._task_controller is None
 assert w.centralWidget() is None and 'app' not in sys.modules
 bus=QDBusConnection.sessionBus();assert bus.registerService('org.lumen.Desktop');assert bus.registerObject('/Lumen',activation,QDBusConnection.ExportAllSlots)
 w.chat.composer.setPlainText('Persistent draft');w.chat.backend.session='single';w.chat.backend.busy=True
 with patch('lumen_detail_routes.launch') as launch:
  w.show_page(11);assert launch.call_args.args==('lumen-companion',[])
  assert activation.ActivateHousehold('{}')
  assert launch.call_args.args==('lumen-workbench',['--section','household'])
  from interop_data import Registry
  from tools_data import Library
  import json
  library=Library('household');key=library.create('Preserved contract',kind='Vertrag',attachments=[],notes='')
  ref=Registry(library.root.parent).register(dict(app='household',kind='record',id=key,title='Preserved contract'))
  assert activation.ActivateHousehold(json.dumps({'ref':ref}))
  assert launch.call_args.args==('lumen-workbench',['--section','household','--ref',ref])
  assert not activation.ActivateHousehold('{"path":"invalid"}')
 assert w.chat.backend.busy and w.chat.composer.toPlainText()=='Persistent draft'
 w.open_search();assert w.search_controller.backend is w.chat.backend
 engine=w.chat.backend;voice=w.search_controller.voice
 assert voice is w.chat.context_tools.conversation
 assert w.search_controller.tracker is w.chat.tracker and w.search_controller.rich is w.chat.rich
 assert w.recovery_state()['chat']['draft']=='Persistent draft'
 assert w.studio is None and w._task_controller is None
 assert w.centralWidget() is None and 'studio_preview' not in sys.modules
 engine.sessionsChanged.emit([dict(id='single',title='An existing conversation',time=dict(updated=7))])
 engine.permissions=[dict(id='pending',permission='read',patterns=['report.txt'])]
 with patch.object(engine,'permission_reply') as respond:
  engine.requestsChanged.emit(engine.permissions,[])
  assert [item['id'] for item in w.search_controller.permissions]==['pending']
  assert w.chat.request_ids==('pending',)
  respond.assert_not_called()
 with patch.object(voice,'toggle') as toggle:
  activation.ActivateSearch(True);toggle.assert_called_once()
 w.search_controller.expand();assert w.isVisible() and not w.search_window.isVisible()
 assert w.studio is not None and w._task_controller is not None and w.chat.backend is engine
 assert w.navigation.recent.item(0).text()=='An existing conversation'
 assert w.chat.composer.toPlainText()=='Persistent draft' and w.search_controller.voice is voice
 assert w.chat.requests.isVisible() and w.chat.request_ids==('pending',)
 child=QProcess();failures=[]
 def done(code,*args):
  try:
   assert code==0,bytes(child.readAllStandardError()).decode()
   assert w.search_window.isVisible() and w.chat.backend.busy
   assert w.search_controller.query=='Persistent draft' and w.chat.backend.session=='single'
   w.search_controller.expand();assert not w.search_window.isVisible()
  except Exception as e:failures.append(repr(e))
  w.chat.backend.busy=False;w.close();app.exit(1 if failures else 0)
 child.finished.connect(done);child.start(sys.executable,[sys.argv[1],'--search'])
 QTimer.singleShot(8000,lambda:app.exit(2));result=app.exec();print(failures);sys.exit(result)
'''
            result=subprocess.run(['dbus-run-session','--','python','-c',script,str(program),tmp],env=env,capture_output=True,text=True,timeout=12)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
