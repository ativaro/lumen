"""Check the real file manager launcher on the disposable two-monitor Wayland desktop."""
import json
import subprocess
import sys
import time

import dbus


def check_files_shortcut(device, root):
    bus = dbus.SessionBus()
    assert not bus.name_has_owner('org.lumen.Files')
    script = root/'files-focus.js'
    script.write_text('''
        function record() {
            const windows = workspace.windowList().filter(w => w.normalWindow && w.desktopFileName === "lumen-files");
            const result = {files: windows.map(w => ({id: String(w.internalId), active: workspace.activeWindow === w})),
                            foreground: workspace.activeWindow ? workspace.activeWindow.desktopFileName : ""};
            callDBus("org.lumen.MenuTestA", "/Control", "", "filesWindowState", JSON.stringify(result));
        }
        workspace.windowActivated.connect(record);
        record();
    ''')
    scripting = ['qdbus6','org.kde.KWin','/Scripting']
    number = subprocess.check_output([*scripting,'org.kde.kwin.Scripting.loadScript',str(script),script.stem],text=True).strip()
    assert number.isdigit()
    subprocess.run(['qdbus6','org.kde.KWin','/Scripting/Script'+number,'org.kde.kwin.Script.run'],check=True,capture_output=True)

    def keys(*commands):
        for command in commands:
            device.stdin.write(command + '\n')
            device.stdin.flush()
            assert device.stdout.readline().strip() == 'OK'

    def wait_for(predicate):
        deadline = time.monotonic() + 5
        observed = root/'files-focus.json'
        while time.monotonic() < deadline:
            if observed.exists():
                windows = json.loads(observed.read_bytes())
                if predicate(windows):
                    return windows
            time.sleep(.03)
        raise AssertionError('Unexpected Files windows: ' + (observed.read_text() if observed.exists() else 'no KWin report'))

    def one_active(state):
        return len(state['files']) == 1 and state['files'][0]['active']

    # Alt+Tab cycles windows on the current desktop. A fixture used earlier by
    # the shell tests may be on another desktop or not be in the switcher.
    peer_log = root/'files-peer.log'
    with peer_log.open('w') as log:
        peer = subprocess.Popen([sys.executable, '/qa/fixture.py', 'FilesPeer'], stdout=log, stderr=log)
    peer_app = 'lumen-menu-test-filespeer'
    try:
        wait_for(lambda s: not s['files'] and s['foreground'] == peer_app
                 and 'FIXTURE_STATE True True' in peer_log.read_text())
        keys('press 125','key 18','release 125')
        window = wait_for(one_active)['files'][0]['id']
        owner = bus.get_name_owner('org.lumen.Files')
        keys('press 56','key 15','release 56')
        wait_for(lambda s: len(s['files']) == 1 and not s['files'][0]['active'] and s['foreground'] == peer_app)
        keys('press 125','key 18','release 125')
        assert wait_for(one_active)['files'][0]['id'] == window
        assert bus.get_name_owner('org.lumen.Files') == owner
        assert not bus.name_has_owner('org.kde.dolphin')
        (root/'files-shortcut.json').write_text(json.dumps(dict(cold=True, warm=True, sameWindow=True,
                                                                altTabTarget=peer_app, dolphinStarted=False)))
    finally:
        peer.terminate()
        peer.wait(timeout=5)
        subprocess.run([*scripting,'org.kde.kwin.Scripting.unloadScript',script.stem],check=True,capture_output=True)
