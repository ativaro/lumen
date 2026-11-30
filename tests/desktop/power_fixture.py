"""Record session requests on the disposable desktop test bus."""
from pathlib import Path

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

ROOT = Path('/profile')
LOGIN = 'org.freedesktop.login1.Manager'
SHUTDOWN = 'org.kde.Shutdown'
PROMPT = 'org.kde.LogoutPrompt'


def record(action):
    with (ROOT / 'power-requests').open('a') as out:
        print(action, file=out)


class Login(dbus.service.Object):
    @dbus.service.method(LOGIN, out_signature='s')
    def CanPowerOff(self):
        return 'yes'

    @dbus.service.method(LOGIN, out_signature='s')
    def CanReboot(self):
        return 'yes'

    @dbus.service.method('org.freedesktop.DBus.Properties', in_signature='s', out_signature='a{sv}')
    def GetAll(self, interface):
        assert interface == LOGIN
        return {'RebootToFirmwareSetup': dbus.Boolean((ROOT / 'firmware-boot').exists()),
                'RebootToBootLoaderEntry': '', 'RebootToBootLoaderMenu': dbus.UInt64(2**64 - 1),
                'BlockInhibited': ''}


class Shutdown(dbus.service.Object):
    @dbus.service.method(SHUTDOWN)
    def logout(self):
        record('logout')

    @dbus.service.method(SHUTDOWN)
    def logoutAndShutdown(self):
        record('shutdown')

    @dbus.service.method(SHUTDOWN)
    def logoutAndReboot(self):
        record('reboot')


class Prompt(dbus.service.Object):
    @dbus.service.method(PROMPT)
    def promptReboot(self):
        record('prompt-reboot')

    @dbus.service.method(PROMPT)
    def promptShutDown(self):
        record('prompt-shutdown')

    @dbus.service.method(PROMPT)
    def promptLogout(self):
        record('prompt-logout')


if __name__ == '__main__':
    assert Path.home() == ROOT / 'home' and not Path('/run/dbus/system_bus_socket').exists()
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    names = [dbus.service.BusName(name, bus, do_not_queue=True)
             for name in (SHUTDOWN, PROMPT, 'org.freedesktop.login1')]
    objects = [Login(bus, '/org/freedesktop/login1'), Shutdown(bus, '/Shutdown'), Prompt(bus, '/LogoutPrompt')]
    ready = dbus.service.BusName('org.lumen.PowerFixture', bus, do_not_queue=True)
    GLib.MainLoop().run()
