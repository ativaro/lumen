"""A ringing call and a reply field in the real NotificationHost.qml, with a private notification server and a
stand-in helper."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from gi.repository import Gio, GLib
from PySide6.QtCore import QMetaObject, QObject, Qt, QUrl
from PySide6.QtDBus import QDBusConnection
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow  # noqa: F401  (converters for what the popup hands out)

from lumen_notifications import toast

UI = Path(__file__).parents[1]/'plasmoid/contents/ui'
IDENTITY = 'a'*64
HELPER = '''#!%s
import json, sys
state = json.load(open(%r))
if '--notification-action' in sys.argv:
    state['read'] = True
    json.dump(dict(state, action=sys.argv[2]), open(%r, 'w'))
row = dict(id=%r, scope='s', source='Lumen Server', title='Mira ruft an', body='', updated=state['updated'], archived=False,
           snoozed=0, resolved=False, kind='message', target='chat:a/b/m:c', read=state['read'], ring=state['ring'])
print(json.dumps(dict(context=dict(native=True, gaming=False), items=[row] if state['ring'] else [])))
'''


def program():
    """A program that sends notifications with a reply field, in a thread of its own: it says what it is told."""
    heard, context = [], GLib.MainContext()
    ready, box = threading.Event(), {}

    def run():
        context.push_thread_default()
        box['bus'] = Gio.DBusConnection.new_for_address_sync(
            os.environ['DBUS_SESSION_BUS_ADDRESS'],
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        box['bus'].signal_subscribe(None, 'org.freedesktop.Notifications', None, '/org/freedesktop/Notifications',
                                    None, 0, lambda *call: heard.append((call[4], *call[5].unpack())))
        ready.set()
        GLib.MainLoop(context).run()

    threading.Thread(target=run, daemon=True).start()
    ready.wait(5)

    def notify(title, actions, hints):
        # Without waiting for the answer: the service lives in the thread of the test.
        box['bus'].call('org.freedesktop.Notifications', '/org/freedesktop/Notifications',
                        'org.freedesktop.Notifications', 'Notify',
                        GLib.Variant('(susssasa{sv}i)', ('Lumen Server', 0, 'lumen', title, '', actions, hints, -1)),
                        None, 0, 5000, None, None, None)

    return notify, heard


class NotificationPopupTest(unittest.TestCase):
    def test_a_call_rings_and_a_reply_is_written_in_the_popup(self):
        app = QGuiApplication.instance() or QGuiApplication([])
        bus = QDBusConnection.sessionBus()
        # Never beside a desktop's own notification service: the popups below would be the person's.
        if not bus.isConnected() or bus.interface().isServiceRegistered('org.freedesktop.Notifications').value():
            self.skipTest('Needs a private session bus')
        if not shutil.which('notify-send'):
            self.skipTest('notify-send is missing')
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            state, helper, wrapper = folder/'state.json', folder/'helper', folder/'wrapper.qml'

            def put(ring, read=False):
                state.write_text(json.dumps(dict(ring=ring, read=read, updated=time.time())))

            put(0)
            helper.write_text(HELPER % (sys.executable, str(state), str(state), IDENTITY))
            helper.chmod(0o700)
            wrapper.write_text('''import QtQuick
import "%s"
Item {
    QtObject { id: screen; property int screen: 0; property rect screenGeometry: Qt.rect(0,0,1920,1080) }
    NotificationHost { objectName: "host"; presenter: screen; primary: true; helper: "%s" }
}''' % (QUrl.fromLocalFile(str(UI)).toString(), helper))
            engine = QQmlEngine()
            component = QQmlComponent(engine, QUrl.fromLocalFile(str(wrapper)))
            root = component.create()
            if root is None:
                if 'is not installed' in component.errorString():
                    self.skipTest(component.errorString())
                self.fail(component.errorString())
            host = root.findChild(QObject, 'host')

            def wait(until, seconds=8):
                end = time.monotonic()+seconds
                while not until() and time.monotonic() < end:
                    app.processEvents()
                    time.sleep(0.02)
                    if host.property('locked'):
                        host.setProperty('locked', False)  # no screen saver on the private bus
                return until()

            def popup():
                return next((window for window in app.allWindows()
                             if window.metaObject().indexOfProperty('ringing') >= 0), None)

            def rings():
                return popup() is not None and popup().isVisible() and popup().property('ringing')

            def named(name):
                items, found = [popup().property('mainItem')], []
                while items:
                    item = items.pop()
                    items += item.childItems()
                    if item.objectName() == name:
                        found.append(item)
                return found

            def buttons():
                return {item.property('text'): item for item in named('notificationToastAction')}

            def call(seconds):
                ring = time.time()+seconds
                put(ring)
                # In a thread: the notification service that answers notify-send lives in this process.
                threading.Thread(target=toast, args=('Lumen Server', IDENTITY, ring)).start()
                self.assertTrue(wait(rings))
                wait(lambda: False, 0.3)

            self.assertTrue(wait(lambda: host.property('ownsPopups')))
            call(40)
            self.assertEqual(sorted(buttons()), ['Annehmen', 'Später'])
            other = subprocess.Popen(['notify-send', '-a', 'Mail', 'Neue Mail', 'x'])
            wait(lambda: False, 1.5)
            self.assertTrue(rings(), 'Another notice took the call away')
            self.assertEqual(other.wait(timeout=5), 0)
            # Answered on another device.
            put(time.time()+40, read=True)
            self.assertTrue(wait(lambda: not popup().isVisible(), 3))
            # The end of the ringing.
            call(4)
            self.assertTrue(wait(lambda: not popup().isVisible()))
            # "Später" is the notice's ordinary "read".
            call(30)
            QMetaObject.invokeMethod(buttons()['Später'], 'clicked')
            self.assertTrue(wait(lambda: json.loads(state.read_text()).get('action') == 'read'))
            self.assertTrue(wait(lambda: not popup().isVisible()))
            self.reply_in_the_popup(wait, popup, named, buttons, put)

    def reply_in_the_popup(self, wait, popup, named, buttons, put):
        notify, heard = program()
        put(1)  # the Lumen card of this notification, no longer ringing
        field = lambda: named('notificationToastReply')[0]
        answer = lambda: named('notificationToastAnswer')[0]
        takes_focus = lambda: not popup().flags() & Qt.WindowType.WindowDoesNotAcceptFocus
        notify('Neue Nachricht von Mira', ['default', 'Öffnen', 'inline-reply', 'Antworten'],
               {'x-lumen-id': GLib.Variant('s', IDENTITY),
                'x-kde-reply-placeholder-text': GLib.Variant('s', 'Antwort schreiben …')})
        self.assertTrue(wait(lambda: popup().isVisible() and answer().isVisible() and 'Öffnen' in buttons()))
        self.assertEqual(answer().property('text'), 'Antworten')
        self.assertFalse(field().isVisible())
        self.assertFalse(takes_focus(), 'a notification must not take the keyboard by itself')
        QMetaObject.invokeMethod(answer(), 'clicked')
        self.assertTrue(wait(lambda: field().isVisible()))
        self.assertTrue(takes_focus())
        self.assertEqual(field().property('placeholderText'), 'Antwort schreiben …')
        field().setProperty('text', 'Komme gleich')
        # Neither the next notification nor the popup's time takes the field and its words away.
        other = subprocess.Popen(['notify-send', '-a', 'Mail', 'Neue Mail', 'x'])
        wait(lambda: False, 9)
        self.assertEqual(other.wait(timeout=5), 0)
        self.assertTrue(popup().isVisible())
        self.assertEqual((field().property('text'), heard), ('Komme gleich', []))
        QMetaObject.invokeMethod(named('notificationToastSend')[0], 'clicked')
        self.assertTrue(wait(lambda: any(call[0] == 'NotificationReplied' for call in heard)))
        self.assertEqual([call[2] for call in heard if call[0] == 'NotificationReplied'], ['Komme gleich'])
        self.assertTrue(wait(lambda: not popup().isVisible()))
        # A notification without the action has no field.
        notify('Ohne Antwort', ['default', 'Öffnen'], {})
        self.assertTrue(wait(popup().isVisible))
        self.assertFalse(answer().isVisible())


if __name__ == '__main__':
    unittest.main()
