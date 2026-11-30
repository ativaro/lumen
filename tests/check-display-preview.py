#!/usr/bin/python3
"""Exercise the preview guard against a private KWin with two virtual outputs."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid


def run_checks():
    assert Path('/display-helper').is_file() and os.environ['XDG_RUNTIME_DIR'] == '/runtime'
    os.environ['DBUS_SYSTEM_BUS_ADDRESS'] = os.environ['DBUS_SESSION_BUS_ADDRESS']
    kwin = subprocess.Popen(['kwin_wayland', '--virtual', '--width', '1120', '--height', '760',
        '--output-count', '2', '--socket', 'lumen-test', '--no-lockscreen', '--no-global-shortcuts',
        '--no-kactivities'], env={**os.environ, 'QT_QPA_PLATFORM':'offscreen'})
    try:
        for _ in range(100):
            if Path('/runtime/lumen-test').is_socket(): break
            assert kwin.poll() is None
            time.sleep(.05)
        os.environ.update(WAYLAND_DISPLAY='lumen-test', QT_QPA_PLATFORM='wayland')

        def doctor(*args):
            return subprocess.check_output(['kscreen-doctor', *args], timeout=5)
        def outputs():
            return sorted(json.loads(doctor('-j'))['outputs'], key=lambda r:r['name'])
        assert [r['name'] for r in outputs()] == ['Virtual-0', 'Virtual-1']
        doctor('output.Virtual-0.addCustomMode.960.600.60000.reduced')
        doctor('output.Virtual-0.addCustomMode.1920.1080.60000.reduced')
        before = outputs()
        row = next(r for r in json.loads(subprocess.check_output(['/display-helper','--list']))['outputs']
                   if r['name']=='Virtual-0')
        mode = next(m for m in row['modes'] if m['width']==960)

        large = next(m for m in row['modes'] if m['width']==1920)

        def start(stamp, selected=mode, scale='1.25', layout=None, rotation=None, mirror=None, selected_keys=None):
            with socket.socket(socket.AF_UNIX) as server:
                path='/runtime/lumen-display-'+str(uuid.uuid4())
                server.bind(path)
                server.listen()
                server.settimeout(6)
                args = (['--arrange',path,row['key'],stamp,json.dumps(layout)] if layout is not None
                        else ['--preview',path,row['key'],stamp,selected['id'],scale])
                if mirror is not None:
                    target, source = mirror
                    args = ['--mirror',path,target,stamp,source]
                if selected_keys is not None:
                    args = ['--active',path,stamp,json.dumps(selected_keys)]
                if rotation is not None:
                    args.append(str(rotation))
                proc=subprocess.Popen(['/display-helper',*args],
                                      stdout=subprocess.DEVNULL)
                conn,_=server.accept()
                os.unlink(path)
            conn.settimeout(22)
            conn.sendall(b'P')
            return proc,conn

        def reply(conn):
            data=bytearray()
            while not data.endswith(b'\n'):
                chunk=conn.recv(4096)
                assert chunk
                data.extend(chunk)
            return json.loads(data)

        state = json.loads(subprocess.check_output(['/display-helper','--list']))
        a,b = sorted(state['outputs'], key=lambda r:r['name'])
        stamp = state['layoutStamp']
        keys = a['key'], b['key']
        def logical_screens():
            info = subprocess.check_output(['wayland-info'], text=True, timeout=5)
            return info.count("interface: 'wl_output'")

        switch_stamp = state['switchStamp']
        for action in ('empty','stale','duplicate','unknown','timeout','client-exit','cancel'):
            desired = {'empty':[], 'duplicate':[b['key']]*2,'unknown':['missing']}.get(action,[b['key']])
            proc,conn = start('stale' if action=='stale' else switch_stamp, selected_keys=desired)
            with conn:
                error = {'empty':'last_output','stale':'changed','duplicate':'invalid','unknown':'invalid'}.get(action)
                if error:
                    assert reply(conn)=={'error':error}
                else:
                    assert reply(conn)=={'preview':15} and logical_screens()==1
                    applied = outputs()
                    assert not applied[0]['enabled'] and applied[1]['enabled']
                    if action=='client-exit':
                        conn.close()
                    else:
                        began=time.monotonic()
                        if action=='cancel':conn.sendall(b'R')
                        assert reply(conn)=={'result':'restored'}
                        if action=='timeout':assert time.monotonic()-began>=14
            assert proc.wait(6)==0 and outputs()==before and logical_screens()==2
            print('PASS active displays',action,flush=True)
        assert logical_screens() == 2
        for action in ('stale','self','client-exit','timeout','keep'):
            source = b['key'] if action == 'self' else a['key']
            proc, conn = start('stale' if action == 'stale' else stamp, mirror=(b['key'],source))
            with conn:
                if action in ('stale','self'):
                    assert reply(conn) == {'error':'changed' if action == 'stale' else 'layout'}
                else:
                    assert reply(conn) == {'preview':15}
                    assert outputs()[1]['replicationSource'] == outputs()[0]['id'] and logical_screens() == 1
                    if action == 'client-exit':
                        conn.close()
                    elif action == 'timeout':
                        began = time.monotonic()
                        assert reply(conn) == {'result':'restored'} and time.monotonic() - began >= 14
                    else:
                        conn.sendall(b'K')
                        assert reply(conn) == {'result':'kept'}
            assert proc.wait(6) == 0
            if action != 'keep':
                assert logical_screens() == 2 and outputs() == before
            print('PASS mirror',action,flush=True)
        # A configuration written by another editor may have both outputs at 0,0.
        doctor('output.Virtual-1.position.0,0')
        cloned = outputs()
        for keep in (False,True):
            state = json.loads(subprocess.check_output(['/display-helper','--list']))
            proc,conn = start(state['layoutStamp'], mirror=(b['key'],'none'))
            with conn:
                assert reply(conn) == {'preview':15}
                assert outputs() == before and logical_screens() == 2
                conn.sendall(b'K' if keep else b'R')
                assert reply(conn) == {'result':'kept' if keep else 'restored'}
            assert proc.wait(6) == 0 and outputs() == (before if keep else cloned)
        print('PASS extend from overlapping positions and restore',flush=True)
        stack = dict(zip(keys, [(0,760),(0,0)]))
        horizontal = dict(zip(keys, [(1120,0),(0,0)]))
        def check(layout):
            return json.loads(subprocess.check_output(['/display-helper','--check-arrangement',stamp,json.dumps(layout)]))
        assert check(stack)=={'valid':True} and outputs()==before
        for pos,error in [((0,0),'overlap'),((1120,760),'disconnected')]:
            invalid=dict(zip(keys,[(0,0),pos]))
            assert check(invalid)=={'error':error}
            proc,conn=start(stamp,layout=invalid)
            with conn: assert reply(conn)=={'error':error}
            assert proc.wait(5)==0 and outputs()==before
        doctor('output.Virtual-1.position.1150,0')
        proc,conn=start(stamp,layout=stack)
        with conn: assert reply(conn)=={'error':'changed'}
        assert proc.wait(5)==0 and outputs()[1]['pos']=={'x':1150,'y':0}
        doctor('output.Virtual-1.position.1120,0')
        for action in ('cancel','client-exit','timeout','concurrent','keep'):
            desired = horizontal if action=='keep' else stack
            proc,conn=start(stamp,layout=desired)
            with conn:
                assert reply(conn)=={'preview':15}
                applied = outputs()
                expected = [dict(orig,pos={'x':x,'y':y}) for orig,(x,y) in zip(before,desired.values())]
                assert applied==expected
                if action=='client-exit':
                    conn.close()
                else:
                    if action=='concurrent': doctor('output.Virtual-1.position.1250,0')
                    if action!='timeout': conn.sendall(b'K' if action=='keep' else b'R')
                    expected_reply = {'result':'kept' if action=='keep' else 'restored'}
                    if action=='concurrent': expected_reply = {'error':'changed'}
                    assert reply(conn)==expected_reply
            assert proc.wait(6)==0
            now=outputs()
            if action=='concurrent':
                assert now==[before[0],dict(before[1],pos={'x':1250,'y':0})]
            elif action=='keep': assert now==applied
            else: assert now==before
            doctor('output.Virtual-0.position.0,0','output.Virtual-1.position.1120,0')
            assert outputs()==before
            print('PASS monitor arrangement',action,flush=True)

        proc,conn=start('obsolete')
        with conn: assert reply(conn)=={'error':'changed'}
        assert proc.wait(5)==0 and outputs()==before

        proc,conn=start(row['settings'],large,'1')
        with conn:
            assert reply(conn)=={'preview':15}
            assert outputs()[1]==dict(before[1],pos={'x':1920,'y':0})
            conn.sendall(b'R')
            assert reply(conn)=={'result':'restored'}
        assert proc.wait(5)==0 and outputs()==before
        print('PASS larger mode keeps both screens edge to edge',flush=True)

        for action, rotation in [('cancel',4),('timeout',2),('client-exit',8),
                                 ('concurrent-turn',2),('keep',8),('invalid',3)]:
            # A newer right turn keeps its geometry, even after our scale is undone.
            scale='1.25' if action=='concurrent-turn' else '1'
            proc,conn=start(row['settings'], row['mode'], scale, rotation=rotation)
            with conn:
                if action=='invalid':
                    assert reply(conn)=={'error':'invalid'} and proc.wait(5)==0 and outputs()==before
                    continue
                assert reply(conn)=={'preview':15}
                during=outputs()
                edge=round((760 if rotation in (2,8) else 1120)/float(scale))
                assert during[0]['rotation']==rotation and during[0]['scale']==float(scale)
                assert during[0]['currentModeId']==before[0]['currentModeId']
                assert during[1]==dict(before[1],pos={'x':edge,'y':0})
                if action=='client-exit':
                    conn.close()
                else:
                    if action=='concurrent-turn':
                        doctor('output.Virtual-0.rotation.right')
                    if action!='timeout':
                        conn.sendall(b'K' if action=='keep' else b'R')
                    expected={'result':'kept' if action=='keep' else 'restored'}
                    if action=='concurrent-turn': expected={'error':'changed'}
                    assert reply(conn)==expected
            assert proc.wait(6)==0
            if action in ('keep','concurrent-turn'):
                now=outputs()
                assert now[0]['rotation']==8 and now[0]['scale']==1 and now[1]['pos']=={'x':760,'y':0}
                doctor('output.Virtual-0.rotation.normal','output.Virtual-1.position.1120,0')
            assert outputs()==before
            print('PASS display rotation',action,flush=True)

        for action in ('cancel','timeout','client-exit','concurrent-edit','moved-neighbor','keep'):
            proc,conn=start(row['settings'])
            with conn:
                assert reply(conn)=={'preview':15}
                applied=outputs()
                assert applied[0]['currentModeId']==mode['id'] and applied[0]['scale']==1.25
                assert applied[1]==dict(before[1],pos={'x':768,'y':0})
                started=time.monotonic()
                if action=='client-exit':
                    conn.close()
                else:
                    if action=='concurrent-edit': doctor('output.Virtual-0.scale.1.5')
                    if action=='moved-neighbor': doctor('output.Virtual-1.position.1350,0')
                    if action=='keep': conn.sendall(b'K')
                    elif action!='timeout': conn.sendall(b'R')
                    expected={'result':'kept' if action=='keep' else 'restored'}
                    if action in ('concurrent-edit','moved-neighbor'): expected={'error':'changed'}
                    assert reply(conn)==expected
                    if action=='timeout': assert time.monotonic()-started>=14
            assert proc.wait(7)==0
            after=outputs()
            if action=='keep': assert after==applied
            elif action=='concurrent-edit':
                expected=[dict(before[0],scale=1.5),before[1]]
                assert after==expected
                doctor('output.Virtual-0.scale.1')
            elif action=='moved-neighbor':
                assert after==[before[0],dict(before[1],pos={'x':1350,'y':0})]
                doctor('output.Virtual-1.position.1120,0')
            else: assert after==before
            print('PASS',action,flush=True)
    finally:
        kwin.terminate()
        kwin.wait(6)


if __name__=='__main__':
    if sys.argv[1:]==['--inside']:
        run_checks()
    else:
        helper=Path(sys.argv[1]).resolve(strict=True)
        subprocess.run(['bwrap','--unshare-all','--die-with-parent','--new-session','--clearenv',
            '--ro-bind','/usr','/usr','--symlink','usr/bin','/bin','--symlink','usr/lib','/lib',
            '--symlink','usr/lib','/lib64','--ro-bind','/etc','/etc','--proc','/proc','--dev','/dev',
            '--tmpfs','/tmp','--perms','0700','--dir','/runtime','--dir','/profile',
            '--ro-bind',str(helper),'/display-helper','--ro-bind',str(Path(__file__).resolve()),'/test.py',
            '--setenv','PATH','/usr/bin','--setenv','HOME','/profile','--setenv','XDG_RUNTIME_DIR','/runtime',
            '--setenv','XDG_SESSION_TYPE','wayland','--setenv','LIBGL_ALWAYS_SOFTWARE','1',
            '--setenv','__EGL_VENDOR_LIBRARY_FILENAMES','/usr/share/glvnd/egl_vendor.d/50_mesa.json',
            'dbus-run-session','--','/usr/bin/python3','/test.py','--inside'],check=True,timeout=150)
