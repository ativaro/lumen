"""Exercise both display launch keys in the disposable KWin session."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace


def check_display_shortcuts(device, root, bindir):
    from lumen_activation import window_script
    from shortcut_session import ShortcutSession
    session = ShortcutSession(device, root, bindir)
    wait, keys, foreground, local = session.wait, session.keys, session.foreground, session.local
    bus = session.bus
    service = 'org.lumen.DisplaySwitch'
    assert not bus.name_has_owner(service)
    def active_editor():
        window = foreground()
        if window and window[0] == 'lumen-display-switch' and window[1].startswith(('Aktive Bildschirme', 'Active displays')):
            return window

    def outputs():
        return {r['name'] for r in json.loads(subprocess.check_output(['kscreen-doctor', '-j']))['outputs'] if r['enabled']}

    assert outputs() == {'Virtual-0', 'Virtual-1'}
    old = json.loads(local('lumen-shortcuts', '--plan-display-switch'))
    assert set(old['keys']) == {0x10000050, 0x010000D1}
    receipt = Path(local('lumen-desktop-setup', '--display-shortcuts'))
    assert json.loads(receipt.read_text()) == old
    assert not local('lumen-desktop-setup', '--display-shortcuts')
    start = time.monotonic()
    keys('press 125', 'key 25', 'release 125')
    initial = wait(active_editor)
    cold_ms = round(1000 * (time.monotonic() - start))
    first_owner = bus.get_name_owner(service)
    # Move to the next display, toggle its checkbox and activate Try with Space.
    keys('key 108', 'key 57', 'key 15', 'key 15', 'key 15', 'key 57')
    wait(lambda: len(outputs()) == 1)
    peer = subprocess.Popen([sys.executable, '-c',
        "from PySide6.QtWidgets import QApplication,QWidget; a=QApplication([]); "
        "a.setDesktopFileName('lumen-display-test-peer'); w=QWidget(); w.show(); a.exec()"])
    try:
        def focus_peer():
            return window_script(SimpleNamespace(directory=root),
                'const w=workspace.windowList().find(w=>w.desktopFileName==="lumen-display-test-peer");'
                'if(!w)return false; workspace.activeWindow=w; return workspace.activeWindow===w;')
        wait(focus_peer)
        assert foreground()[0] == 'lumen-display-test-peer'
        keys('key 227')  # KEY_SWITCHVIDEOMODE
        assert wait(active_editor) == initial and bus.get_name_owner(service) == first_owner
        assert len(outputs()) == 1
    finally:
        peer.terminate()
        peer.wait(timeout=5)
    keys('key 1')
    wait(lambda: outputs() == {'Virtual-0', 'Virtual-1'})
    wait(lambda: foreground() != initial)
    keys('key 1')
    wait(lambda: not bus.name_has_owner(service))
    # A hardware-key cold start independently proves this key reaches the launcher.
    keys('key 227')
    second = wait(active_editor)
    assert second[2] != initial[2] and bus.get_name_owner(service) != first_owner
    time.sleep(.3)  # Let KWin finish its window-opening animation for the visual record.
    subprocess.run(['spectacle','-a','-b','-n','-o',str(root/'display-switch.png')], check=True, timeout=8)
    keys('key 1')
    wait(lambda: foreground() != second)
    keys('key 1')
    wait(lambda: not bus.name_has_owner(service))
    local('lumen-desktop-setup','--restore-display-shortcuts')
    restored = json.loads(local('lumen-shortcuts','--plan-display-switch'))
    assert restored['owner'] == old['owner'] and set(restored['keys']) == set(old['keys'])
    assert receipt.with_suffix('.restored.json').is_file()
    (root/'display-switch.json').write_text(json.dumps(dict(
        metaP=True, hardwareKey=True, previewReverted=True, coldLaunches=2,
        originalBindingsRestored=True, coldToForegroundMs=cold_ms, language=os.environ.get('LUMEN_LANGUAGE'))))
