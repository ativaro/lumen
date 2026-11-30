#!/usr/bin/python3
"""Run the real Bluetooth helper against two simulated adapters on a private D-Bus."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

ADAPTER = 'org.bluez.Adapter1'
DEVICE = 'org.bluez.Device1'
AGENT = 'org.bluez.Agent1'
MANAGER = 'org.bluez.AgentManager1'
ROOT = '/org/bluez/hci0'
HEADSET = ROOT + '/dev_02_01_02_03_04_05'
OTHER = ROOT + '/dev_02_01_02_03_04_06'


def private_bus():
    address = os.environ['DBUS_SESSION_BUS_ADDRESS']
    if not address.startswith('unix:') or '/run/user/' in address or address == os.environ.get('PRODUCTION_BUS'):
        raise RuntimeError('A private test bus is required')
    os.environ['DBUS_SYSTEM_BUS_ADDRESS'] = address


def serve():
    import dbus
    import dbus.service as service
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    private_bus()
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    name = service.BusName('org.bluez', bus, do_not_queue=True)
    interfaces = {}
    agents = {}
    scans = set()
    nodes = []
    mode = ['compare']
    def record(value):
        print(value, flush=True)

    class Root(service.Object):
        @service.method('org.freedesktop.DBus.ObjectManager', out_signature='a{oa{sa{sv}}}')
        def GetManagedObjects(self):
            return interfaces

        @service.method('org.lumen.Fixture', in_signature='s')
        def SetMode(self, value):
            mode[0] = str(value)

        @service.method('org.lumen.Fixture', in_signature='o')
        def ResetPair(self, path):
            interfaces[path][DEVICE]['Paired'] = dbus.Boolean(False)

        @service.method('org.lumen.Fixture', out_signature='u')
        def Scans(self):
            return len(scans)

    class Manager(service.Object):
        @service.method(MANAGER, in_signature='os', sender_keyword='sender')
        def RegisterAgent(self, path, capability, sender=None):
            assert capability == 'KeyboardDisplay'
            agents[sender] = path

        @service.method(MANAGER, in_signature='o', sender_keyword='sender')
        def UnregisterAgent(self, path, sender=None):
            assert agents.pop(sender) == path

    class Node(service.Object):
        def __init__(self, path, interface, props):
            self.path = path
            interfaces[path] = {interface: props}
            super().__init__(name, path)

        @service.method('org.freedesktop.DBus.Properties', in_signature='ssv')
        def Set(self, interface, key, value):
            assert interface == ADAPTER and key == 'Powered'
            interfaces[self.path][interface][key] = dbus.Boolean(value)

        @service.method('org.freedesktop.DBus.Properties', in_signature='s',out_signature='a{sv}')
        def GetAll(self, interface):
            return interfaces[self.path][interface]

    class Adapter(Node):
        @service.method(ADAPTER, sender_keyword='sender')
        def StartDiscovery(self, sender=None):
            scans.add((sender, self.path))

        @service.method(ADAPTER, sender_keyword='sender')
        def StopDiscovery(self, sender=None):
            scans.remove((sender, self.path))

        @service.method(ADAPTER, in_signature='o')
        def RemoveDevice(self, path):
            assert interfaces[path][DEVICE]['Adapter'] == self.path
            interfaces.pop(str(path))

    class Device(Node):
        @service.method(DEVICE, async_callbacks=('ok','fail'), sender_keyword='sender')
        def Pair(self, ok, fail, sender=None):
            assert sender in agents
            agent = dbus.Interface(bus.get_object(sender, agents[sender], introspect=False), AGENT)
            def success(*args):
                if mode[0] == 'pin': assert args == ('1234',)
                if mode[0] == 'passkey': assert args == (532,)
                interfaces[self.path][DEVICE]['Paired'] = dbus.Boolean(True)
                ok()
            p = dbus.ObjectPath(self.path)
            kw = dict(reply_handler=success, error_handler=lambda e: fail(dbus.DBusException(str(e),name='org.bluez.Error.AuthenticationRejected')))
            if mode[0] == 'compare':
                agent.RequestConfirmation(p, dbus.UInt32(731), **kw)
            elif mode[0] == 'pin':
                agent.RequestPinCode(p, **kw)
            elif mode[0] == 'passkey':
                agent.RequestPasskey(p, **kw)
            elif mode[0] == 'display':
                agent.DisplayPasskey(p,dbus.UInt32(532),dbus.UInt16(0),**kw)
            else:
                agent.RequestAuthorization(p, **kw)

        @service.method(DEVICE)
        def CancelPairing(self):
            record('cancelled own pairing')

        @service.method(DEVICE)
        def Connect(self):
            interfaces[self.path][DEVICE]['Connected'] = dbus.Boolean(True)

        @service.method(DEVICE)
        def Disconnect(self):
            interfaces[self.path][DEVICE]['Connected'] = dbus.Boolean(False)

    nodes += [Root(name,'/'), Manager(name,'/org/bluez')]
    for i in range(2):
        root = '/org/bluez/hci' + str(i)
        nodes.append(Adapter(root, ADAPTER, {'Address':'02:00:00:00:00:0'+str(i),'Alias':'USB Bluetooth '+str(i+1), 'Powered':dbus.Boolean(True)}))
        for path, addr, label, paired in [(HEADSET,'02:01:02:03:04:05','Studio Headphones',False),(OTHER,'02:01:02:03:04:06','Meeting speaker',True)]:
            device_path = path.replace(ROOT,root)
            nodes.append(Device(device_path, DEVICE, {'Address':addr, 'Alias':label,'Icon':'audio-headset','Adapter':dbus.ObjectPath(root),
                                'Connected':dbus.Boolean(False),'Paired':dbus.Boolean(paired),'Blocked':dbus.Boolean(False)}))
            interfaces[device_path]['org.bluez.Battery1']={'Percentage':dbus.Byte(82)}
    record('READY')
    GLib.MainLoop().run()


def check(helper):
    private_bus()
    def invoke(*args):
        return json.loads(subprocess.check_output([helper,*args],timeout=9))
    def stream(*args):
        return subprocess.Popen([helper,*args],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,bufsize=1)
    def event(process):
        assert select.select([process.stdout],[],[],8)[0], 'No Bluetooth event'
        return json.loads(process.stdout.readline())
    def reply(process,data):
        process.stdin.write(json.dumps(data)+'\n')
        process.stdin.flush()
    def close(process):
        assert process.wait(timeout=8)==0
        process.stdin.close()
        process.stdout.close()
    def control(cmd, *args):
        return subprocess.check_output(['busctl','--user','call','org.bluez','/','org.lumen.Fixture',cmd,*args],text=True,timeout=5).strip()
    snapshot=invoke('--list')
    assert len(snapshot['adapters'])==2 and len(snapshot['devices'])==4
    a=snapshot['adapters'][0]
    assert a['powered']
    adapter=[snapshot['owner'],a['path'],a['address']]
    device=[*adapter,HEADSET,'02:01:02:03:04:05']
    def state():
        return {d['path']:d for d in invoke('--list')['devices']}
    search1,search2=stream('scan',*adapter),stream('scan',*adapter)
    for search in [search1,search2]: assert event(search)['event']=='searching'
    assert control('Scans')=='u 2'
    for count,search in [(1,search1),(0,search2)]:
        reply(search,{'cancel':True})
        assert 'adapters' in event(search)
        close(search)
        assert control('Scans')==f'u {count}'
    print('PASS discovery ends only its own session')
    assert invoke('forget',*device)=={'error':'changed'}
    assert invoke('forget',*adapter,HEADSET.replace(ROOT,'/org/bluez/hci1'),device[-1])=={'error':'changed'}
    assert invoke('on',':8.9999',*adapter[1:])=={'error':'changed'}
    for mode,choice,value in [('compare','cancel',''),('compare','reject',''),('compare','accept',''),('pin','accept','1234'),('passkey','accept','000532'),('display','show',''),('allow','accept','')]:
        control('SetMode','s',mode)
        process=stream('pair',*device)
        msg=event(process)
        assert msg['event']=='prompt' and msg['kind']==mode
        if mode=='compare': assert msg['value']==731
        if choice=='cancel': reply(process,{'cancel':True})
        elif choice!='show': reply(process,{'request':msg['request'],'accept':choice=='accept','value':value})
        result=event(process)
        close(process)
        if choice in ('cancel','reject'):
            assert result.get('error') in ('cancelled','declined') and not state()[HEADSET]['paired']
        else:
            assert 'adapters' in result and state()[HEADSET]['paired']
            assert 'adapters' in invoke('connect',*device) and state()[HEADSET]['connected']
            assert 'adapters' in invoke('disconnect',*device) and not state()[HEADSET]['connected']
            if mode!='allow':
                # Reset just the fixture's selected device to repeat other pairing protocols.
                control('ResetPair','o',HEADSET)
    assert 'adapters' in invoke('off',*adapter)
    assert 'adapters' in invoke('forget',*device)
    assert HEADSET not in state() and HEADSET.replace(ROOT,'/org/bluez/hci1') in state()
    assert invoke('scan',*adapter)=={'error':'off'}
    assert 'adapters' in invoke('on',*adapter)
    print('PASS application agent: comparison, cancel, rejection, PIN, passkey, display, authorization; connect, disconnect, forget, adapter and stale target')


def run_fixture(command):
    private_bus()
    fixture=subprocess.Popen([sys.executable,__file__,'serve'],stdout=subprocess.PIPE,text=True)
    try:
        assert select.select([fixture.stdout],[],[],6)[0] and fixture.stdout.readline().strip()=='READY'
        subprocess.run(command,check=True,timeout=105)
    finally:
        fixture.terminate()
        fixture.wait(timeout=4)


if __name__=='__main__':
    if sys.argv[1]=='serve':serve()
    elif sys.argv[1]=='check':check(sys.argv[2])
    elif sys.argv[1]=='with-fixture':run_fixture(sys.argv[2:])
    else:
        subprocess.run(['dbus-run-session','--',sys.executable,__file__,'with-fixture',sys.executable,__file__,'check',str(Path(sys.argv[1]).resolve())],
                       check=True,timeout=120,env={**os.environ,'PRODUCTION_BUS':os.environ.get('DBUS_SESSION_BUS_ADDRESS','')})
