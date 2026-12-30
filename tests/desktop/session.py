from pathlib import Path
import json
import os
import re
import subprocess
import time

root=Path('/profile');processes=[]
def start(command,name,env=None):
    process=subprocess.Popen(command,env=env,stdout=(root/(name+'.log')).open('w'),stderr=subprocess.STDOUT)
    processes.append(process);return process
try:
    kwin=start(['kwin_wayland','--virtual','--width',os.environ['LUMEN_QA_WIDTH'],'--height','800','--output-count','2',
                '--no-lockscreen',*(['--no-global-shortcuts'] if not os.environ.get('LUMEN_QA_SHORTCUTS') else []),'--no-kactivities','--socket','wayland-test'],
               'kwin',dict(os.environ,QT_QPA_PLATFORM='offscreen'))
    for _ in range(80):
        if (root/'runtime/wayland-test').exists():break
        assert kwin.poll() is None,(root/'kwin.log').read_text()[-1200:]
        time.sleep(.1)
    os.environ['WAYLAND_DISPLAY']='wayland-test'
    outputs=sorted(json.loads(subprocess.check_output(['kscreen-doctor','-j'],text=True))['outputs'],key=lambda output:output['name'])
    logical=round(int(os.environ['LUMEN_QA_WIDTH'])/float(os.environ['LUMEN_QA_SCALE']))
    subprocess.run(['kscreen-doctor','output.'+str(outputs[0]['id'])+'.scale.'+os.environ['LUMEN_QA_SCALE'],'output.'+str(outputs[1]['id'])+'.scale.'+os.environ['LUMEN_QA_SCALE'],'output.'+str(outputs[0]['id'])+'.position.0,0',
                    'output.'+str(outputs[1]['id'])+'.position.'+str(logical)+',0'],check=True,capture_output=True)
    input_device=subprocess.Popen(['/build/topbar-input'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                  stderr=(root/'input.log').open('w'),text=True)
    processes.append(input_device)
    if (root/'bin/lumen-shortcuts').is_file():
        from clipboard_shortcut import check_clipboard_ownership
        check_clipboard_ownership(root, root/'bin')
        from search_shortcut import check_search_shortcut
        check_search_shortcut(input_device, root, root/'bin')
    if os.environ.get('LUMEN_QA_SCREEN_PICKER'):
        from screen_picker import check_screen_picker
        check_screen_picker(root, input_device)
        raise SystemExit(0)
    start(['/usr/lib/kactivitymanagerd'],'activities')
    start(['kded6'],'kded');time.sleep(1)
    subprocess.run(['qdbus6','org.kde.kded6','/kded','unloadModule','bluedevil'],capture_output=True,timeout=5)
    check=subprocess.run(['qdbus6','org.kde.kded6','/kded','loadModule','appmenu'],capture_output=True,timeout=5,text=True)
    (root/'module.json').write_text(json.dumps(dict(code=check.returncode,out=check.stdout,error=check.stderr)))
    if os.environ.get('LUMEN_QA_SHORTCUTS'):
        subprocess.run(['kwriteconfig6','--file','Lumen/Assistant.conf','--group','General','--key','setupSeen','true'],check=True)
        result=subprocess.run(['python3','-B','-c','import json;from desktop_settings import configure_launch_shortcuts;print(json.dumps(configure_launch_shortcuts()))'],env=dict(os.environ,PYTHONPATH='/source/files'),capture_output=True,text=True)
        (root/'shortcuts-setup.log').write_text(result.stdout+result.stderr)
        assert result.returncode==0,(root/'shortcuts-setup.log').read_text()
        check=subprocess.run(['python3','-c','import dbus,json; b=dbus.SessionBus(); d=dbus.Interface(b.get_object("org.freedesktop.DBus","/org/freedesktop/DBus"),"org.freedesktop.DBus");print(json.dumps({n:int(d.GetConnectionUnixProcessID(n)) for n in ("org.kde.KWin","org.kde.kglobalaccel")}))'],capture_output=True,text=True)
        (root/'shortcuts-owner.log').write_text(check.stdout+check.stderr)
    start(['python3','/qa/view-marker.py'],'view-marker');time.sleep(.5)
    (root/'bus-names.txt').write_text(subprocess.check_output(['qdbus6'],text=True))
    start(['python3','/qa/tray-fixture.py'],'tray-fixture')
    fixture=start(['python3','/qa/fixture.py','A'],'fixture')
    time.sleep(1)
    script=root/'activate.js';script.write_text('const w=workspace.windowList().find(w=>w.caption.startsWith("Lumen Menütest A"));if(w)workspace.activeWindow=w;')
    for _ in range(50):
        probe=subprocess.run(['qdbus6','org.kde.KWin','/Scripting'],capture_output=True,text=True)
        if 'org.kde.kwin.Scripting.loadScript' in probe.stdout:break
        if kwin.poll() is not None:raise RuntimeError('Virtual KWin exited: '+str(kwin.returncode))
        time.sleep(.1)
    else:raise RuntimeError('Virtual KWin scripting unavailable: '+probe.stdout[:500]+probe.stderr[:500])
    identity=subprocess.check_output(['qdbus6','org.kde.KWin','/Scripting','org.kde.kwin.Scripting.loadScript',str(script)],text=True).strip()
    subprocess.run(['qdbus6','org.kde.KWin','/Scripting/Script'+identity,'org.kde.kwin.Script.run'],check=True,capture_output=True)
    power_fixture = start(['python3', '/qa/power_fixture.py'], 'power-fixture')
    subprocess.run(['gdbus', 'wait', '--session', '--timeout=5', 'org.lumen.PowerFixture'], check=True)
    ui_env = dict(os.environ, DBUS_SYSTEM_BUS_ADDRESS=os.environ['DBUS_SESSION_BUS_ADDRESS'],
                  LUMEN_QA_POWER_PID=str(power_fixture.pid))
    ui=start(['/build/topbar-ui-test','audioIndicator','realWindowMenusAndLauncher'],'ui-test',ui_env)
    result=ui.wait(timeout=55)
    assert result==0,(root/'ui-test.log').read_text()[-4000:]
    bar=start(['/build/lumen-topbar'],'topbar',dict(os.environ,WAYLAND_DEBUG='client'));time.sleep(2)
    (root/'smoke.json').write_text(json.dumps({'topbar_running':bar.poll() is None,'fixture_running':fixture.poll() is None}))
    assert bar.poll() is None,(root/'topbar.log').read_text()[-3000:]
    # A later frame can correct a wrong initial reservation, hiding the jump
    # from the maximized-window check below. Check the first request per surface.
    expected_zone={'classic':118 if logical<1320 else 80,'band':68,'deck':118,'context':60}[os.environ['LUMEN_QA_LAYOUT']]
    initial_zones={}
    for surface,zone in re.findall(r'zwlr_layer_surface_v1[#@](\d+)\.set_exclusive_zone\((-?\d+)\)',(root/'topbar.log').read_text(errors='replace')):
        initial_zones.setdefault(surface,int(zone))
    (root/'initial-zones.json').write_text(json.dumps(initial_zones))
    assert len(initial_zones)==len(outputs) and all(zone==expected_zone for zone in initial_zones.values()),initial_zones
    subprocess.run(['qdbus6','org.lumen.MenuTestA','/Control','command','maximize'],check=True,capture_output=True)
    time.sleep(.2)
    area_script=root/'area.js'
    area_script.write_text('const w=workspace.windowList().find(w=>w.caption.startsWith("Lumen Menütest A"));if(w){const r=w.frameGeometry;callDBus("org.lumen.MenuTestA","/Control","","record",JSON.stringify({x:r.x,y:r.y,width:r.width,height:r.height}));}')
    script_id=subprocess.check_output(['qdbus6','org.kde.KWin','/Scripting','org.kde.kwin.Scripting.loadScript',str(area_script)],text=True).strip()
    subprocess.run(['qdbus6','org.kde.KWin','/Scripting/Script'+script_id,'org.kde.kwin.Script.run'],check=True,capture_output=True)
    for attempt in range(30):
        if (root/'kwin-geometry.json').exists():break
        time.sleep(.1)
    area=json.loads((root/'kwin-geometry.json').read_text())
    (root/'work-area.json').write_text(json.dumps(area))
    # KWin keeps fractional logical widths; QScreen rounds to integer pixels.
    assert area['y']==expected_zone and abs(area['width']-logical)<=.5,area
    if not os.environ.get('LUMEN_QA_SURFACE_ONLY'):
        plasma=start(['plasmashell','--no-respawn'],'plasma');time.sleep(2)
        def evaluate(script):
            result=subprocess.run(['qdbus6','org.kde.plasmashell','/PlasmaShell','org.kde.PlasmaShell.evaluateScript',script],capture_output=True,text=True,timeout=10)
            assert result.returncode==0,(result.stdout,result.stderr)
            return result.stdout.strip()
        if Path('/wallpaper-helper').is_file():
            subprocess.run(['python3', '-B', '/source/tests/check-wallpaper.py', '/wallpaper-helper'], check=True, timeout=10)
        if os.environ.get('LUMEN_QA_HOT_HOST'):
            assert evaluate('print(knownWidgetTypes.indexOf("org.lumen.notificationhost"));')=='-1'
            result=subprocess.run(['kpackagetool6','--type','Plasma/Applet','--install','/profile/host-stage'],capture_output=True,text=True,timeout=15)
            (root/'hot-package.json').write_text(json.dumps(dict(code=result.returncode,out=result.stdout,error=result.stderr)))
            assert result.returncode==0,(result.stdout,result.stderr)
        setup=Path('/source/desktop/topbar.js').read_text()
        first=evaluate(setup+'\nprint(installLumenNotificationHost("qa-ready"));')
        second=evaluate(setup+'\nprint(installLumenNotificationHost());')
        assert first==second,(first,second)
        for attempt in range(50):
            if evaluate(setup+'\nprint(lumenNotificationHostReady("qa-ready"));')=='true':break
            time.sleep(.1)
        else:raise AssertionError('Notification host was not ready')
        subprocess.run(['notify-send','--app-name=LumenQA','--hint=string:desktop-entry:org.lumen.DisplayTest','Synthetic notification','Private test history'],check=True)
        read_unread='print(JSON.stringify(desktops().reduce((all,d)=>all.concat(d.widgets()),[]).filter(w=>w.type==="org.lumen.notificationhost").map(w=>{w.currentConfigGroup=["General"];return {id:w.id,unread:w.readConfig("unread",-1)};})));'
        for _ in range(40):
            snapshot=evaluate(read_unread)
            if any(row['unread'] >= 1 for row in json.loads(snapshot)): break
            time.sleep(.1)
        (root/'notification-host.json').write_text(snapshot)
        assert json.loads(snapshot)[0]['unread']>=1,snapshot
        panel_snapshot='print(JSON.stringify(panels().map(p=>({id:p.id,screen:p.screen,location:p.location,height:p.height,widgets:p.widgets().map(w=>w.type)}))));'
        original=json.loads(evaluate(panel_snapshot))
        layout=setup+'\nvar options={wallpaper:""};\n'+Path('/source/desktop/layout.js').read_text()
        evaluate(layout);evaluate(setup+"\nactivateLumenNotificationHost();");first_panels=json.loads(evaluate(panel_snapshot))
        evaluate(layout);second_panels=json.loads(evaluate(panel_snapshot))
        assert first_panels==second_panels,(first_panels,second_panels)
        assert not {row['id'] for row in original}&{row['id'] for row in second_panels},(original,second_panels)
        for screen in (0,1):
            assert any(row['screen']==screen and row['location']=='bottom' and 'org.kde.plasma.icontasks' in row['widgets'] for row in second_panels),second_panels
        (root/'layout.json').write_text(json.dumps(dict(idempotent=True,original_panels_replaced=True,panels=second_panels)))
        def popups_on_desktop():
            probe=root/'popups.js';answer=root/'kwin-geometry.json';answer.unlink(missing_ok=True)
            probe.write_text('callDBus("org.lumen.MenuTestA","/Control","","record",JSON.stringify(workspace.windowList().filter(w=>w.caption==="Lumen Notification").map(w=>({output:w.output.name,x:w.frameGeometry.x,y:w.frameGeometry.y,width:w.frameGeometry.width,height:w.frameGeometry.height}))));')
            identity=subprocess.check_output(['qdbus6','org.kde.KWin','/Scripting','org.kde.kwin.Scripting.loadScript',str(probe)],text=True).strip()
            subprocess.run(['qdbus6','org.kde.KWin','/Scripting/Script'+identity,'org.kde.kwin.Script.run'],check=True,capture_output=True)
            for attempt in range(30):
                if answer.exists():return json.loads(answer.read_text())
                time.sleep(.05)
            raise AssertionError('No popup count from private compositor')
        screen_checks=[]
        def check_toast(summary):
            layout=json.loads(subprocess.check_output(['kscreen-doctor','-j'],text=True))['outputs']
            primary=next(o for o in layout if o['priority']==1)
            other=next(o for o in layout if o['name']!=primary['name'])
            input_device.stdin.write(f"move {other['pos']['x']+50} {other['pos']['y']+50}\n")
            input_device.stdin.flush()
            assert input_device.stdout.readline().strip()=='OK'
            subprocess.run(['notify-send','--app-name=LumenQA','--hint=string:desktop-entry:org.lumen.DisplayTest',summary,'Exactly one Lumen popup'],check=True)
            time.sleep(.4)
            windows=popups_on_desktop()
            assert len(windows)==1,windows
            toast=windows[0]
            geometry=json.loads(evaluate('print(JSON.stringify(screenGeometry(0)));'))
            assert toast['output']==primary['name'],(toast,primary['name'],geometry)
            assert abs(toast['x']+toast['width']-(geometry['x']+geometry['width']-24))<=1,(toast,geometry)
            assert geometry['y']+75<=toast['y']<=geometry['y']+max(76,area['y'])+1,(toast,geometry)
            screen_checks.append(dict(primary=primary['name'],pointer=other['name'],toast=toast,geometry=geometry))
        time.sleep(1)
        check_toast('After cutover')
        def popups(enabled):
            subprocess.run(['python3','-c','import sys;sys.path.insert(0,"/source/files");from lumen_notifications import notification_options;notification_options({"native_popups":'+str(enabled)+'})'],check=True)
            time.sleep(5.2)
        popups(False)
        subprocess.run(['notify-send','--app-name=LumenQA','--hint=string:desktop-entry:org.lumen.DisplayTest','Popup disabled','Keep this in the center'],check=True)
        time.sleep(.3);assert not popups_on_desktop(),'Disabled popups must not switch to another presenter'
        popups(True)
        assert not popups_on_desktop(),"Re-enabling must not replay notifications received while disabled"
        original=screen_checks[0]['primary']
        alternate=screen_checks[0]['pointer']
        def choose_primary(connector):
            if not Path('/display-helper').exists():
                subprocess.run(['kscreen-doctor', 'output.'+connector+'.priority.1'], check=True, capture_output=True)
                return
            def helper(*args):
                return json.loads(subprocess.check_output(['/display-helper', *args], timeout=10))
            snapshot = helper('--list')
            target = next(item for item in snapshot['outputs'] if item['name'] == connector)
            assert target['enabled'] and not target['primary']
            assert helper('--primary', target['key'], 'stale') == {'error':'changed'}
            updated = helper('--primary', target['key'], snapshot['order'])
            assert [item['name'] for item in updated['outputs'] if item['primary']] == [connector]
            assert helper('--primary', target['key'], snapshot['order']) == updated
        choose_primary(alternate)
        try:
            for _ in range(30):
                if json.loads(evaluate('print(JSON.stringify(screenGeometry(0)));'))['x']!=screen_checks[0]['geometry']['x']:break
                time.sleep(.1)
            check_toast('Popup enabled again')
            assert screen_checks[-1]['primary']==alternate,screen_checks
        finally:
            choose_primary(original)
        (root/'notification-screens.json').write_text(json.dumps(screen_checks,indent=2))
        (root/'popup-toggle.json').write_text(json.dumps(dict(enabled=1,disabled=0,reenabled=1)))
        # Exercise the real Plasma presenter over the same bus as the native bar.
        bar.terminate();bar.wait(timeout=5)
        from sys import path
        path.insert(0,'/source/files')
        from lumen_notifications import publish, snapshot
        identity=publish('Lumen Inbox','compact-preview','Agenda für den Workshop','Mara fragt nach dem Ablauf.',popup=False)
        (root/'preview-id').write_text(identity)
        toast=publish('Kalender','compact-calendar','Workshop um 10:00','Besprechungsraum 2',popup=False)
        peek=start(['/build/topbar-ui-test','notificationPreview'],'notification-preview')
        assert peek.wait(timeout=45)==0,(root/'notification-preview.log').read_text()[-3500:]
        subprocess.run(['kpackagetool6','--type','Plasma/Applet','--install','/source/clipboard-plasmoid'],check=True,timeout=15)
        subprocess.run(['kpackagetool6','--type','Plasma/Applet','--install','/source/jobs-plasmoid'],check=True,timeout=15)
        transfers=start(['/build/topbar-ui-test','desktopTransfers'],'desktop-transfers')
        assert transfers.wait(timeout=35)==0,(root/'desktop-transfers.log').read_text()[-3000:]
        history=start(['/build/topbar-ui-test','clipboardHistory'],'clipboard-history')
        assert history.wait(timeout=30)==0,(root/'clipboard-history.log').read_text()[-3000:]
        entries={row['id']:row for row in snapshot(wake=False)['items']}
        assert entries[identity]['read'] and entries[toast]['read']
        subprocess.run(['python3','/source/files/lumen_notifications.py'],check=True,timeout=10)
        time.sleep(.5)
        assert plasma.poll() is None,(root/'plasma.log').read_text()[-2000:]
        (root/'notification-pass.json').write_text(json.dumps({'idempotent':True,'system_history_retained':True,'center_opened':True}))

    if os.environ.get('LUMEN_QA_SHORTCUTS'):
        from files_shortcut import check_files_shortcut
        check_files_shortcut(input_device, root)
        if (root/'bin/lumen-shortcuts').is_file():
            import sys
            sys.path.insert(0, '/source/files')
            from display_shortcut import check_display_shortcuts
            check_display_shortcuts(input_device, root, root/'bin')
            from settings_shortcut import check_settings_shortcuts
            check_settings_shortcuts(input_device, root, root/'bin')
            # clipboardHistory above explicitly enabled the manager in this disposable profile.
            from clipboard_shortcut import check_clipboard_key
            start(['/build/lumen-topbar'], 'clipboard-shortcut-bar')
            subprocess.run(['gdbus', 'wait', '--session', '--timeout=5', 'org.lumen.Topbar'], check=True)
            check_clipboard_key(input_device, root, root/'bin')

finally:
    for process in reversed(processes):
        if process.poll() is None:process.terminate()
    for process in reversed(processes):
        try:process.wait(timeout=4)
        except subprocess.TimeoutExpired:process.kill();process.wait()
