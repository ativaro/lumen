"""The start menu of the top bar, drawn from `native/topbar/StartMenu.qml` as it is, up to the session question.

The KDE modules it asks (programs, sessions, icons) are stand-ins: the compiled top bar's libraries are not part of the
test environment, and no session is ever asked for anything.
"""
import unittest
import test_search_qml as search_tests


MODULES = {
    'org/kde/kirigami': {
        'Icon': 'import QtQuick\nItem {property var source; property bool isMask; property color color}',
        'Units': 'pragma Singleton\nimport QtQuick\nQtObject {readonly property int shortDuration: 0; readonly property int longDuration: 0}'},
    'org/kde/plasma/private/kicker': {
        'SimpleFavoritesModel': 'import QtQuick\nListModel {property var favorites; function isFavorite(id) {return false}}',
        'RootModel': '''import QtQuick
ListModel {
    property bool flat; property bool sorted; property bool showAllApps; property bool showAllAppsCategorized
    property bool showRecentApps; property bool showRecentDocs; property bool showRecentFolders
    property bool showPowerSession; property bool showFavoritesPlaceholder; property var favoritesModel
    function modelForRow(row) {return null}
}'''},
    'org/kde/kitemmodels': {
        'KSortFilterProxyModel': '''import QtQuick
ListModel {property var sourceModel; property string filterString; property int filterCaseSensitivity}'''},
    'org/kde/plasma/private/sessions': {
        'Asked': 'pragma Singleton\nimport QtQuick\nQtObject {property var requests: []}',
        'SessionManagement': '''import QtQuick
QtObject {
    enum Mode {Default, ForcePrompt, Skip}
    property bool canLock: true; property bool canSuspend: true; property bool canHibernate: false
    property bool canReboot: true; property bool canLogout: true; property bool canShutdown: true
    function requestReboot(mode) {Asked.requests = Asked.requests.concat(["reboot"])}
    function requestShutdown(mode) {Asked.requests = Asked.requests.concat(["shutdown"])}
    function requestLogout(mode) {Asked.requests = Asked.requests.concat(["logout"])}
}''',
        'SessionsModel': 'import QtQuick\nListModel {property bool includeOwnSession; property bool includeUnusedSessions}'},
}

HOST = '''
import QtQuick
import QtQuick.Window
import org.kde.plasma.private.sessions 2.0 as Sessions
Window {
    width: 650; height: 620; visible: true
    color: "#fcfaf5"
    readonly property var requests: Sessions.Asked.requests
    StartMenu {
        id: menu; objectName: "menu"; width: parent.width; active: true
        translate: function(text) {return text}
        colors: ({base:"#fcfaf5", window:"#f2efe8", alternate:"#e5e1d6", border:"#c4bfb2", text:"#302e29", muted:"#645e54", accent:"#52634f", onAccent:"#ffffff", radius:8, innerRadius:5})
        controller: QtObject {
            property var snapshot: ({}); property var details: ({}); property var pinnedApps: []
            property string userName: "Person"; property string error: ""; property bool controlBusy: false
            property int asked: 0
            signal powerOptionsChecked(int request, bool special)
            signal controlFinished(string action, string value)
            function checkPowerOptions() {asked += 1; return asked}
        }
    }
}
'''


def module(root, folder, types):
    """A QML module of stand-ins under `root`."""
    (root / folder).mkdir(parents=True)
    lines = ['module ' + folder.replace('/', '.')]
    for name, body in types.items():
        (root / folder / (name + '.qml')).write_text(body)
        singleton = 'singleton ' if body.startswith('pragma') else ''
        for version in ('1.0', '2.0') if folder == 'org/kde/kirigami' else ('2.0',):
            lines.append(singleton + name + ' ' + version + ' ' + name + '.qml')
    (root / folder / 'qmldir').write_text(chr(10).join(lines) + chr(10))


class StartMenuTest(unittest.TestCase):
    # Reuse only the isolated process harness, not the search window's own test cases.
    run_qt6 = search_tests.Qt6SearchTest.run_qt6

    def test_every_field_of_the_bar_writes_in_the_themes_colours(self):
        self.run_qt6('''
import shutil, tempfile
from pathlib import Path
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtTest import QTest
from test_topbar_start import HOST, MODULES, module
app = QGuiApplication([])
# Like the desktop's own style, this stand-in writes a field in its own colours, whatever the palette says.
root = Path(tempfile.mkdtemp())
module(root, 'ownstyle', {'TextField': 'import QtQuick.Templates as T\\nT.TextField {implicitWidth: 120; implicitHeight: 30; color: "#010203"; placeholderTextColor: "#040506"}'})
QQuickStyle.setStyle('ownstyle'); QQuickStyle.setFallbackStyle('Basic')
for path in Path('../native/topbar').glob('*.qml'):
    shutil.copy(path, root / path.name)
for folder, types in MODULES.items():
    module(root, folder, types)
composer = """    AskComposer {
        y: 560; width: 500; colors: menu.colors; translate: menu.translate
        request: QtObject {property string draft: ""; property string error: ""; property bool pending: false; property var note: ({})}
        controller: QtObject {property QtObject conversation: QtObject {property var state: ({})}}
    }
}
"""
(root / 'Host.qml').write_text(HOST.rstrip()[:-1] + composer)
engine = QQmlEngine(); engine.addImportPath(str(root))
component = QQmlComponent(engine, QUrl.fromLocalFile(str(root / 'Host.qml')))
window = component.create()
assert window is not None, [error.toString() for error in component.errors()]
QTest.qWait(80)
for name in ('programSearch', 'lumenQuestion'):
    field = window.findChild(QQuickItem, name); assert field is not None, name
    field.setProperty('text', 'typed')
    written = (field.property('color').name(), field.property('placeholderTextColor').name())
    assert written == ('#302e29', '#645e54'), (name, written)
''')

    def test_the_menu_does_not_flash_back_after_a_session_question(self):
        self.run_qt6('''
import os, shutil, tempfile
from pathlib import Path
from PySide6.QtCore import Q_ARG, QMetaObject, QObject, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtTest import QTest
from test_topbar_start import HOST, MODULES, module
app = QGuiApplication([])
QQuickStyle.setStyle('Basic')
root = Path(tempfile.mkdtemp())
for name in ('StartMenu.qml', 'SessionConfirmation.qml', 'BarButton.qml', 'BarTextField.qml'):
    shutil.copy(Path('../native/topbar') / name, root / name)
for folder, types in MODULES.items():
    module(root, folder, types)
(root / 'Host.qml').write_text(HOST)
engine = QQmlEngine(); engine.addImportPath(str(root))
component = QQmlComponent(engine, QUrl.fromLocalFile(str(root / 'Host.qml')))
window = component.create()
assert window is not None, [error.toString() for error in component.errors()]
def item(name):
    found = window.findChild(QQuickItem, name); assert found is not None, name
    return found
def call(target, function, *args):
    assert QMetaObject.invokeMethod(target, function, *[Q_ARG('QVariant', value) for value in args]), function
    QTest.qWait(40)
def requests():
    value = window.property('requests'); return value.toVariant() if hasattr(value, 'toVariant') else list(value)
def shown():
    return (item('sessionConfirmation').isVisible(), item('startLibraryButton').isVisible())
menu, question = item('menu'), item('sessionConfirmation')
controller = menu.property('controller')
QTest.qWait(80)
assert shown() == (False, True), shown()
call(question, 'choose', 'logout')
assert shown() == (True, False), shown()
call(question, 'confirmAction')
assert requests() == ['logout']
# The menu closes now: the question stays until it is gone, whatever still arrives asks for nothing again.
assert shown() == (True, False), ('after the confirmation', shown())
menu.setProperty('active', False); QTest.qWait(40)
assert shown() == (True, False), ('while closing', shown())
call(question, 'confirmAction')
assert requests() == ['logout'], requests()
# The next opening starts with the menu again.
call(menu, 'reset', False); menu.setProperty('active', True); QTest.qWait(40)
assert shown() == (False, True), ('opened again', shown())
# Dismissed while the system options were still being asked: the late answer switches nothing off.
call(question, 'choose', 'shutdown')
controller.powerOptionsChecked.emit(controller.property('asked'), False); QTest.qWait(40)
call(question, 'confirmAction')
menu.setProperty('active', False)
controller.powerOptionsChecked.emit(controller.property('asked'), False); QTest.qWait(40)
assert requests() == ['logout'], requests()
''')


if __name__ == '__main__': unittest.main()
