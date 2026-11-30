#!/usr/bin/python3
"""Change isolated virtual devices, and independently measure both stereo channels."""
from array import array
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import time


def check():
    assert os.environ['XDG_RUNTIME_DIR'] == '/runtime' and Path('/helper').is_file()
    os.environ.update(PULSE_SERVER='unix:/runtime/pulse/native', DBUS_SYSTEM_BUS_ADDRESS=os.environ['DBUS_SESSION_BUS_ADDRESS'])
    children=[]
    def start(args, output=sp.DEVNULL):
        proc=sp.Popen(args,stdout=output,stderr=sp.DEVNULL)
        children.append(proc)
        return proc
    def wait(f):
        end=time.monotonic()+5
        while time.monotonic()<end:
            if f(): return
            time.sleep(.04)
        raise AssertionError('Fixture did not reach the expected state')
    def pulse(*args):
        return sp.check_output(['pactl',*args],timeout=4)
    def invoke(*args):
        return json.loads(sp.check_output(['/helper',*args],timeout=10))
    def devices():
        return {d['address']:d for d in invoke('--list')['devices']}
    def action(d,op,param='',value=0):
        return invoke(d['key'],d['stamp'],op,param,str(value))
    def from_server(name='desk_speaker',kind='sinks'):
        return next(r for r in json.loads(pulse('-f','json','list',kind)) if r['name']==name)
    def levels(name='desk_speaker'):
        return [v['value'] for v in from_server(name)['volume'].values()]
    def near(a,b):
        return len(a)==len(b) and all(abs(x-y)<96 for x,y in zip(a,b))
    try:
        start(['pipewire']);wait(lambda:Path('/runtime/pipewire-0').is_socket())
        start(['pipewire-pulse']);start(['wireplumber','--profile','policy'])
        wait(lambda:Path('/runtime/pulse/native').is_socket())
        for name in ('desk_speaker','desk_headset'):
            pulse('load-module','module-null-sink','sink_name='+name)
        pulse('load-module','module-remap-source','master=desk_speaker.monitor','source_name=desk_mic')
        wait(lambda:'desk_mic' in devices())
        # Wait for initial WirePlumber policy before making independent measurements.
        time.sleep(.4)
        pulse('set-default-sink','desk_speaker')
        pulse('set-sink-volume','desk_speaker','60%','80%')
        wait(lambda:near(levels(),[39322,52429]))
        initial=devices()
        assert set(initial)=={'desk_speaker','desk_headset','desk_mic'}
        assert initial['desk_speaker']['balance']==25 and initial['desk_speaker']['default']
        assert action(initial['desk_mic'],'test','front-left')=={'error':'invalid'}
        assert action(initial['desk_speaker'],'port','not-a-port')=={'error':'invalid'}
        assert 'devices' in action(initial['desk_speaker'],'channel','front-left',40)
        assert near(levels(),[26214,52429])
        assert action(initial['desk_speaker'],'channel','front-left',80)=={'error':'changed'}
        assert 'devices' in action(devices()['desk_speaker'],'balance','',-50)
        assert near(levels(),[52429,26214])
        index=str(from_server()['index'])
        assert 'devices' in invoke('--output-level',index,'desk_speaker','50')
        assert near(levels(),[32768,16384])
        assert 'devices' in action(devices()['desk_headset'],'default')
        wait(lambda:json.loads(pulse('-f','json','info'))['default_sink_name']=='desk_headset')
        print('PASS enumeration, monitor filtering, default output, channel gain, balance, overall level and stale selection',flush=True)
        for target in (0,1):
            with tempfile.TemporaryFile() as selected,tempfile.TemporaryFile() as other:
                streams=[start(['parec','--raw','--rate=48000','--channels=2','--format=s16le','--latency-msec=15',
                                '--device='+name+'.monitor'],f) for name,f in [('desk_speaker',selected),('desk_headset',other)]]
                wait(lambda:all(os.fstat(f.fileno()).st_size>3000 for f in (selected,other)))
                result=action(devices()['desk_speaker'],'test',['front-left','front-right'][target])
                assert 'devices' in result,result
                time.sleep(.15)
                for stream in streams:stream.terminate();stream.wait(timeout=4)
                def peaks(f):
                    f.seek(0); data=f.read(); pcm=array('h',data[:len(data)//4*4])
                    return [max(map(abs,pcm[i::2]),default=0) for i in range(2)]
                actual=peaks(selected); elsewhere=peaks(other)
                assert actual[target]>10 and actual[1-target]<=1 and max(elsewhere)<=1,(target,actual,elsewhere)
                print('PASS test tone',target,'peak per channel',actual,'other device',elsewhere,flush=True)
        pulse('set-sink-mute','desk_speaker','1')
        wait(lambda:devices()['desk_speaker']['muted'])
        assert action(devices()['desk_speaker'],'test','front-left')=={'error':'silent'}
        print('PASS muted speaker stays muted; no microphone recording')
    finally:
        for p in reversed(children):
            if p.poll() is None:
                p.terminate()
                try:p.wait(3)
                except sp.TimeoutExpired:p.kill();p.wait()


if __name__=='__main__':
    if sys.argv[1:]==['--inside']: check()
    else:
        helper=Path(sys.argv[1]).resolve(strict=True)
        sp.run(['bwrap','--unshare-all','--die-with-parent','--new-session','--clearenv','--ro-bind','/usr','/usr',
                '--symlink','usr/bin','/bin','--symlink','usr/lib','/lib','--symlink','usr/lib','/lib64',
                '--ro-bind','/etc','/etc','--proc','/proc','--dev','/dev','--tmpfs','/tmp','--perms','0700',
                '--dir','/runtime','--dir','/profile','--ro-bind',str(helper),'/helper',
                '--ro-bind',str(Path(__file__).resolve()),'/test.py','--setenv','PATH','/usr/bin',
                '--setenv','HOME','/profile','--setenv','XDG_RUNTIME_DIR','/runtime',
                'dbus-run-session','--','/usr/bin/python3','/test.py','--inside'],check=True,timeout=55)
