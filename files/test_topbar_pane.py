"""The conversation pane of the top bar draws where the conversation runs and asks the pipe to change it.

The pane is the file `native/topbar/ConversationPane.qml`, loaded as it is, with its `BarButton`, the search window's
answer components and the Qt Quick Controls of this environment. Only `org.kde.kirigami` (icons, animation times) is a
stand-in, because the compiled top bar's KDE libraries are not part of the test environment: the pane is drawn here, the
compiled `lumen-topbar` is not built.
"""
import unittest
import test_search_qml as search_tests


HOST = '''
import QtQuick
import QtQuick.Window
Window {
    id: host
    width: 760; height: 560; visible: true
    property var snapshot: ({})
    property var log: []
    AskComposer {
        visible: false; request: pane.request; translate: pane.translate; colors: pane.colors
        controller: QtObject {property QtObject conversation: QtObject {property var state: ({})}}
    }
    ConversationPane {
        id: pane; objectName: "pane"; anchors.fill: parent
        host: QtObject {function ask(text, note) {return ""}}
        translate: function(text) {return text}
        colors: ({base:"#1a1c1f", window:"#222529", alternate:"#2b2e33", border:"#393e45", text:"#eff1f3", muted:"#aab1ba", accent:"#d7dce2", onAccent:"#1a1c1f", radius:10, innerRadius:7})
        request: QtObject {property string draft: ""; property string error: ""; property bool pending: false; property var note: ({}); property string submitted: ""; property string submittedNote: ""; property var pendingAction: null}
        controller: QtObject {
            property var data: host.snapshot
            property var messages: []
            property var permissions: []
            property var questions: []
            readonly property bool busy: !!data.busy
            readonly property string error: ""
            readonly property string status: data.status || ""
            property var theme: ({fontSize: 14})
            property var richView: QtObject {}
            property var model: QtObject {function call(method, args) {host.log = host.log.concat([[method, args || []]])}}
        }
    }
}
'''


class PaneTest(unittest.TestCase):
    # Reuse only the isolated process harness, not the search window's own test cases.
    run_qt6 = search_tests.Qt6SearchTest.run_qt6

    def test_the_choice_the_line_and_the_click(self):
        self.run_qt6('''
import shutil, tempfile
from pathlib import Path
from PySide6.QtCore import QObject, QPointF, QUrl, Qt, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
app = QGuiApplication([])
root = Path(tempfile.mkdtemp())
for name in ('ConversationPane.qml', 'BarButton.qml', 'AskComposer.qml', 'BarTextField.qml'):
    shutil.copy(Path('../native/topbar') / name, root / name)
(root / 'search').symlink_to(Path('qml/search').resolve())
kirigami = root / 'org/kde/kirigami'; kirigami.mkdir(parents=True)
(kirigami / 'qmldir').write_text('module org.kde.kirigami\\nIcon 1.0 Icon.qml\\nsingleton Units 1.0 Units.qml\\n')
(kirigami / 'Icon.qml').write_text('import QtQuick\\nItem {property var source; property bool isMask; property color color}\\n')
(kirigami / 'Units.qml').write_text('pragma Singleton\\nimport QtQuick\\nQtObject {readonly property int shortDuration: 0; readonly property int longDuration: 0}\\n')
(root / 'Host.qml').write_text(%r)
class Panel(QObject):
    @Slot(QObject, str)
    def tooltip(self, item, text): pass
engine = QQmlEngine(); engine.addImportPath(str(root))
panel = Panel(); engine.rootContext().setContextProperty('panelData', panel)
component = QQmlComponent(engine, QUrl.fromLocalFile(str(root / 'Host.qml')))
window = component.create()
assert window is not None, [error.toString() for error in component.errors()]
def settle():
    for _ in range(5): QTest.qWait(20)
def item(name):
    found = window.findChild(QQuickItem, name); assert found is not None, name
    return found
def show(**snapshot):
    window.setProperty('snapshot', snapshot); settle()
def click(name):
    target = item(name); centre = target.mapToScene(QPointF(target.width() / 2, target.height() / 2)).toPoint()
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, centre); settle()
def visible(name): return bool(item(name).property('visible'))
def asked():
    log = window.property('log'); log = log.toVariant() if hasattr(log, 'toVariant') else log
    return [entry for entry in log if entry[0] == 'execution']
settle()
# An unpaired desktop has nothing to choose, and no new text.
show(paired=False, execution='local', notice='')
assert not visible('conversationExecution') and not visible('conversationNotice')
# A paired desktop: the choice is there, in the words the other surfaces use, and the conversation's side is the current one.
show(paired=True, execution='server', notice='')
assert visible('conversationExecution') and not visible('conversationNotice')
local, server = item('conversationExecutionLocal'), item('conversationExecutionServer')
assert local.property('text') == 'Dieses Gerät' and server.property('text') == 'Lumen Server · Textgespräch'
assert server.property('current') and not local.property('current')
# Choosing asks the pipe, once, for that side.
window.setProperty('log', []); click('conversationExecutionLocal')
assert asked() == [['execution', ['local']]], asked()
window.setProperty('log', []); click('conversationExecutionServer')
assert asked() == [['execution', ['server']]], asked()
# This device answers: the one calm line says so, and the choice shows the side that answers.
show(paired=True, execution='local', notice='Der Lumen Server ist nicht erreichbar. Dieses Gerät antwortet.')
assert visible('conversationNotice') and item('conversationNotice').property('text').startswith('Der Lumen Server ist nicht erreichbar')
assert item('conversationExecutionLocal').property('current') and not item('conversationExecutionServer').property('current')
# While Lumen works the choice cannot be made; while the voice listens the choice gives way to what it says.
show(paired=True, execution='server', busy=True)
assert not item('conversationExecutionLocal').property('enabled') and not item('conversationExecutionServer').property('enabled')
window.setProperty('log', []); click('conversationExecutionLocal')
assert not asked()
show(paired=True, execution='server', voiceActive=True, voiceStatus='Ich höre zu')
assert not visible('conversationExecution')
# The pane was really drawn.
show(paired=True, execution='server', notice='')
image = window.grabWindow(); assert not image.isNull() and image.width() >= 700
# Wide, detached and narrow panes use the same plain, wrapped evidence. No answer is needed.
def labels(root):
    if root.isVisible():
        if root.property('text') == detail:
            yield root
        for child in root.childItems():
            yield from labels(child)
detail = 'Ausgewählt · Notiz „<b>' + 'Lang' * 24 + '</b>“'
snapshot = dict(paired=True, execution='server', steps=[dict(title='Frist', status='Erledigt', details=[detail])])
window.resize(1200, 800)
show(**snapshot)
assert visible('conversationStepsPanel') and len(list(labels(window.contentItem()))) == 1
item('pane').setProperty('detached', True); settle()
assert not visible('conversationStepsPanel') and visible('conversationSteps')
item('conversationSteps').forceActiveFocus()
QTest.keyClick(window, Qt.Key_Space); settle()
assert len(list(labels(window.contentItem()))) == 1
assert not visible('conversationLatest')  # All steps fit. There is no newer message to jump to.
item('pane').setProperty('detached', False)
window.resize(390, 780); settle()
label, = labels(window.contentItem())
assert label.property('paintedWidth') <= label.width() + 1
send = item('conversationSend')
assert send.mapToScene(QPointF(send.width(), 0)).x() <= window.width() - 24
show(paired=True, execution='server', steps=[])
assert not list(labels(window.contentItem()))
# A refusal arrives after the pipe took the question: her words come back into the field, once.
request = item('pane').property('request')
request.setProperty('submitted', 'Eine lange Frage')
show(paired=True, execution='server', query='Eine lange Frage', error='')
assert request.property('draft') == ''  # without a refusal, a state from before the send brings nothing back
show(paired=True, execution='server', query='Eine lange Frage', error='Bitte prüfe deine Eingaben.')
assert request.property('draft') == 'Eine lange Frage', request.property('draft')
assert item('conversationComposer').property('text') == 'Eine lange Frage'
request.setProperty('draft', '')  # she deletes it: it stays deleted
show(paired=True, execution='server', query='Eine lange Frage', error='Bitte prüfe deine Eingaben.', status='x')
assert request.property('draft') == ''
# The field in the bar shares that draft and cuts nothing from it.
request.setProperty('draft', 'x' * 40000); settle()
assert len(request.property('draft')) == 40000, len(request.property('draft'))
assert item('lumenQuestion').property('length') == 40000
''' % HOST, timeout=60)


if __name__ == '__main__':
    unittest.main()
