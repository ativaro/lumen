"""The topbar adapter delegates to the existing engine, including its safeguards."""
import unittest
import test_search_qml as search_tests


class ConversationTest(unittest.TestCase):
    run_qt6=search_tests.Qt6SearchTest.run_qt6

    def test_subtasks_come_from_detail_even_without_tools_or_an_answer(self):
        self.run_qt6('''
import io, tempfile
from uuid import uuid4
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
from topbar_conversation import ConversationPipe
from desktop_backend import PREFIX
app = QGuiApplication([])
with tempfile.TemporaryDirectory() as tmp:
    c = SearchController(tmp, applications=[])
    pipe = ConversationPipe(c, io.StringIO())
    b = c.backend
    task = str(uuid4())
    b.execution = 'server'
    b.session = PREFIX + b.binding + '/' + task
    note = dict(kind='note', title='A', revision=2)
    file = dict(kind='file', title='B', revision=3)
    def part(state='running', **fields):
        return dict(id=str(uuid4()), title='Check', state=state, **fields)
    parts = [
        part(quellen=dict(auswahl=[note], verwendet=[], stand='offen', start=False)),
        part(quellen=dict(auswahl=[file], verwendet=[dict(file, nachweis='auszug')], stand='offen', start=True)),
        part(quellen=dict(auswahl=[], verwendet=[], stand='belegt', start=True)),
        part(quellen=dict(auswahl='geerbt', verwendet=[dict(kind='web', nachweis='aktion')], stand='unvollständig', start=False)),
        part(),
        part('queued', engine_trace=dict(provider=dict(state='waiting', quote='Overloaded'))),
    ]
    def poll(state, result=''):
        row = dict(id=task, state=state, waits_for_part=state=='waiting_approval', parts=parts)
        history = [dict(id=task, prompt='Compare', result=result)]
        b._apply_response((b.generation, 'poll', (row, history), False))
        return pipe.snapshot()
    try:
        with patch.object(b, '_run'):
            state = poll('waiting_approval')
            steps = state['steps']
            assert len(steps) == 6, steps
            assert [s['title'] for s in steps] == ['Check'] * 6
            assert steps[0]['details'] == ['Selected · Note “A” · Version 2', 'Delivery unconfirmed']
            assert steps[1]['details'] == ['Selected · File “B” · Version 3',
                                           'Confirmed so far · File “B” · Version 3 as an excerpt in the initial context']
            assert steps[2]['details'] == ['Selected · Task text only']
            assert steps[3]['details'] == ['Selected · Same as the main task', 'Used in this run · Web search performed', 'Delivery unconfirmed']
            assert steps[4]['details'] == []
            assert steps[5]['status'] == 'Waiting for the model', steps[5]
            assert len(steps[5]['details']) == 1 and 'Overloaded' in steps[5]['details'][0], steps[5]
            assert not state['permissions'] and len(state['messages']) == 1
            parts[0]['quellen'].update(verwendet=[dict(note, nachweis='start')], start=True, stand='belegt')
            parts[1]['quellen'].update(auswahl=None, verwendet=[dict(kind='file', changed=True, revision=3, nachweis='werkzeug')])
            state = poll('completed', 'Only answer')
            assert state['steps'][0]['details'][-1] == 'Used in this run · Note “A” · Version 2 in the initial context'
            assert state['steps'][1]['details'] == ['Selected · Source details unavailable',
                    'Confirmed so far · File · Version 3 · changed since then via a tool']
            assert [m['text'] for m in state['messages']] == ['Compare', 'Only answer']
            assert 'Selected' not in str(c.recovery_state())
            b._apply_response((b.generation, 'poll', None, True))
            assert not pipe.snapshot()['steps']
    finally:
        c.shutdown()
''')

    def test_no_step_says_done_while_it_still_works_and_a_waiting_subtask_asks_nothing(self):
        self.run_qt6('''
import io, tempfile
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
from topbar_conversation import ConversationPipe, part_steps
app = QGuiApplication([])
# A subtask changes nothing of hers, so there is nothing she could allow.
for lang, expected in [('de', 'Wartet'), ('en', 'Waiting')]:
    with patch('lumen_i18n.language', return_value=lang):
        steps = part_steps([dict(id='1', title='Check', state='waiting_approval')])
        assert steps[0]['status'] == expected, steps
def call(title, **given):
    return dict(type='tool', tool='shell', label=title, state=dict(status='completed', input=given))
with tempfile.TemporaryDirectory() as tmp:
    c = SearchController(tmp, applications=[])
    pipe = ConversationPipe(c, io.StringIO())
    try:
        parts = [call('Long', background=True), call('Short')]
        c.backend.messages = [dict(info=dict(id='a', role='assistant'), parts=parts)]
        c.backend.background = True
        assert [s['status'] for s in pipe.snapshot()['steps']] == ['running', 'completed']
        c.backend.background = False
        assert [s['status'] for s in pipe.snapshot()['steps']] == ['completed', 'completed']
    finally:
        c.shutdown()
''')

    def test_refresh_only_the_open_turn_and_discard_late_details(self):
        self.run_qt6('''
import io, tempfile, threading, time
from uuid import uuid4
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from desktop_backend import PREFIX, connection, _workers
from topbar_conversation import ConversationPipe
from search_controller import SearchController
app = QGuiApplication([])
def wait(done):
    end = time.monotonic() + 4
    while not done() and time.monotonic() < end:
        QTest.qWait(20)
    QTest.qWait(40)
    assert done()
old, current = str(uuid4()), str(uuid4())
history = [dict(id=key, prompt='Question', result='Answer') for key in (old, current)]
cfg = dict(server='https://synthetic.invalid', token='first')
calls = []
hold = threading.Event()
release = threading.Event()
def request(config, path, body=None):
    assert body is None
    calls.append(path)
    if path.endswith('/history'): return history
    if path.endswith('/approvals'): return []
    if path == '/bridge/conversations': return dict(items=[])
    if path.endswith(old):
        if hold.is_set(): release.wait(3)
        title = 'Earlier'
    else: title = 'Current'
    return dict(id=path.split('/')[-1], state='completed', parts=[
        dict(id=str(uuid4()), title=title, state='completed')])
with tempfile.TemporaryDirectory() as tmp, patch('lumen_connect.read_config', return_value=cfg), patch('lumen_connect.request', side_effect=request):
    c = SearchController(tmp, applications=[])
    pipe = ConversationPipe(c, io.StringIO())
    b = c.backend
    b.execution = 'server'
    b.binding = connection()[1]
    try:
        b.select_session(PREFIX + b.binding + '/' + current)
        wait(lambda: not b.busy and not _workers)
        assert [s['title'] for s in pipe.snapshot()['steps']] == ['Current']
        assert not any(old in path for path in calls)
        pipe.dispatch(dict(method='steps', args=[old]))
        wait(lambda: not _workers)
        assert pipe.snapshot()['previousSteps'][0]['title'] == 'Earlier'
        assert len(pipe.snapshot()['messages']) == 4
        pipe.dispatch(dict(method='steps', args=['']))
        assert not pipe.snapshot()['previousSteps']
        saved = c.recovery_state()
        pipe.dispatch(dict(method='hidden', args=[]))
        assert not pipe.snapshot()['steps']
        c.restore_recovery(saved)
        pipe.dispatch(dict(method='width', args=[600]))
        wait(lambda: not b.polling and not _workers)
        assert [s['title'] for s in pipe.snapshot()['steps']] == ['Current']
        assert len(pipe.snapshot()['messages']) == 4
        hold.set()
        pipe.dispatch(dict(method='steps', args=[old]))
        wait(lambda: calls.count('/bridge/tasks/' + old) == 2)
        cfg['token'] = 'second'
        release.set()
        wait(lambda: not _workers)
        assert not pipe.snapshot()['previousSteps'] and not pipe.snapshot()['steps']
        assert b.new_conversation()
        assert not pipe.snapshot()['steps']
    finally:
        release.set()
        c.shutdown()
''')

    def test_every_earlier_turn_keeps_its_steps_also_one_lumen_started_itself(self):
        self.run_qt6('''
import io, tempfile, time
from uuid import uuid4
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from desktop_backend import PREFIX, connection, _workers
from topbar_conversation import ConversationPipe
from search_controller import SearchController
app = QGuiApplication([])
first, woken, current = str(uuid4()), str(uuid4()), str(uuid4())
history = [dict(id=key, prompt='Question', result='Answer') for key in (first, woken, current)]
history[1]['engine_trace'] = dict(woken=True)
def request(config, path, body=None):
    if path.endswith('/history'): return history
    if path.endswith('/approvals'): return []
    if path == '/bridge/conversations': return dict(items=[])
    return dict(id=path.split('/')[-1], state='completed', parts=[])
cfg = dict(server='https://synthetic.invalid', token='first')
with tempfile.TemporaryDirectory() as tmp, patch('lumen_connect.read_config', return_value=cfg), patch('lumen_connect.request', side_effect=request):
    c = SearchController(tmp, applications=[])
    pipe = ConversationPipe(c, io.StringIO())
    b = c.backend
    b.execution = 'server'
    b.binding = connection()[1]
    try:
        b.select_session(PREFIX + b.binding + '/' + current)
        end = time.monotonic() + 4
        while (b.busy or _workers) and time.monotonic() < end: QTest.qWait(20)
        QTest.qWait(40)
        rows = pipe.snapshot()['messages']
        assert [row['role'] for row in rows] == ['user', 'assistant', 'assistant', 'assistant', 'user', 'assistant'], rows
        assert [row['key'] for row in rows if row.get('earlier')] == [first, woken], rows
    finally:
        c.shutdown()
''')

    def test_one_engine_stream_rich_results_and_validation(self):
        self.run_qt6('''
import io,json,tempfile
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
from topbar_conversation import ConversationPipe
app=QGuiApplication([])
with tempfile.TemporaryDirectory() as directory:
 c=SearchController(directory,applications=[]);out=io.StringIO();pipe=ConversationPipe(c,out)
 try:
  with patch.object(c.backend,'send',return_value=True) as send:
   pipe.dispatch(dict(method='submit',args=['Explain $HOME and $(echo test)',{}],id='one'))
   send.assert_called_once();assert send.call_args.args[0]=='Explain $HOME and $(echo test)'
   assert c.conversation and not c.query
  message=[dict(info=dict(id='answer',role='assistant'),parts=[dict(type='text',text='## Workshop\\nA **shared** answer')])]
  c.backend.messages=message;c.backend.messagesChanged.emit(message)
  state=pipe.snapshot();assert state['messages'][-1]['text']=='## Workshop\\nA **shared** answer'
  assert state['messages'][-1]['blocks'] and state['messages'][-1]['key']=='answer'
  with patch.object(c.backend,'permission_reply') as reply:
   pipe.dispatch(dict(method='permission',args=['permission-one',False]));reply.assert_called_once_with('permission-one',False)
  from test_rich_results import sample,message as rich_message
  from rich_result import present
  c.backend.messagesChanged.emit(rich_message(present(sample())))
  assert pipe.snapshot()['rich']['active']
  pipe.dispatch(dict(method='rich.set_value',args=['quality',70]))
  assert c.rich.values['quality']==70
  with patch.object(c.backend,'send') as send:
   for args in (['',{}],['a\\0b',{}],['x',{'invalid':True}]):
    pipe.dispatch(dict(method='submit',args=args,id='bad'))
   pipe.dispatch(dict(method='permission',args=['permission-one','yes'],id='bad'))
   pipe.dispatch(dict(method='__getattribute__',args=['settings'],id='bad'))
   pipe.dispatch(dict(method='submit',args=['x',{}],file='/a/file',id='bad'))
   send.assert_not_called()
  rows=[json.loads(line) for line in out.getvalue().splitlines()]
  assert next(r for r in rows if r.get('id')=='one')['error']==''
  assert all(r['error'] for r in rows if r.get('id')=='bad')
 finally:c.shutdown()
''')

    def test_busy_and_failed_submission_keep_draft(self):
        self.run_qt6('''
import io,tempfile
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
from topbar_conversation import ConversationPipe
app=QGuiApplication([])
with tempfile.TemporaryDirectory() as directory:
 c=SearchController(directory,applications=[]);pipe=ConversationPipe(c,io.StringIO())
 try:
  c.backend.set_busy(True)
  with patch.object(c.backend,'send') as send:
   pipe.dispatch(dict(method='submit',args=['Keep',{}]));send.assert_not_called()
  c.backend.set_busy(False)
  with patch.object(c.backend,'send',return_value=False):
   pipe.dispatch(dict(method='submit',args=[' Keep ',{}]));assert c.query=='Keep' and c.error
  assert not c.note_context
  with patch.object(c.backend,'new_conversation') as reset,patch.object(c.backend,'send') as send:
   pipe.dispatch(dict(method='reset',args=[]));reset.assert_called_once();send.assert_not_called()
   assert c.query=='Keep'
 finally:c.shutdown()
''')

    def test_notes_reference_reaches_existing_server_context_without_switching_the_conversation(self):
        self.run_qt6('''
import io,tempfile
from unittest.mock import patch
from PySide6.QtGui import QGuiApplication
from search_controller import SearchController
from topbar_conversation import ConversationPipe
app=QGuiApplication([])
note=dict(reference=dict(version=2,app='note',id='00000000-0000-0000-0000-000000000001',title='Workshop',locator=dict(server='https://synthetic.invalid',account='00000000-0000-0000-0000-000000000002')),revision=3)
with tempfile.TemporaryDirectory() as directory:
 c=SearchController(directory,applications=[]);pipe=ConversationPipe(c,io.StringIO())
 try:
  with patch.object(c.backend,'set_execution',return_value=True) as execution,patch.object(c.backend,'send',return_value=True) as send:
   pipe.dispatch(dict(method='submit',args=['Summarize the selected note',note]))
   execution.assert_not_called();send.assert_called_once()
   assert send.call_args.kwargs['context_data']=={'note_reference':note['reference']}
   assert not c.note_context
   execution.reset_mock();send.reset_mock()
   pipe.dispatch(dict(method='draft',args=['',note]))
   c.voice_submit('Dictated question about the selected note')
   execution.assert_not_called();send.assert_called_once()
   assert send.call_args.kwargs['context_data']=={'note_reference':note['reference']}
   assert not c.note_context
 finally:c.shutdown()
''')

    def test_real_helper_protocol_and_draft_recovery_without_model(self):
        self.run_qt6('''
import json,os,subprocess,sys,lumen_panel
from pathlib import Path
text='Keep my unsent draft '*10000  # longer than the old pipe line and the old field
commands=[dict(method='width',args=[640],id='width'),dict(method='draft',args=[text,{}],id='draft'),dict(method='close',args=[])]
p=subprocess.run([sys.executable,lumen_panel.__file__,'--conversation'],input=''.join(json.dumps(c)+'\\n' for c in commands),text=True,capture_output=True,timeout=10)
assert p.returncode==0,p.stderr
rows=[json.loads(line) for line in p.stdout.splitlines()]
assert any(row.get('id')=='draft' and not row['error'] for row in rows),rows
saved=json.loads((Path(os.environ['LUMEN_DATA'])/'topbar-conversation.json').read_text())
assert saved['chat']['draft']==text[:100000]  # the recovery file has its own size
assert not saved['chat']['session']
''')


if __name__=='__main__':unittest.main()
