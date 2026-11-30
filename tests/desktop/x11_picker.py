"""Run the X11 picker against a synthetic Xvfb desktop. Requires bwrap, python-xlib and Pillow."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from contextlib import ExitStack


def isolated(args):
    from PIL import Image, ImageChops
    from Xlib import X, XK, display
    from Xlib.ext import xtest

    root = Path('/profile')
    assert Path.home() == root and not os.getenv('DISPLAY') and not os.getenv('WAYLAND_DISPLAY')
    Path('/tmp/.X11-unix').mkdir(mode=0o1777, exist_ok=True)
    for name in ('runtime', '.config', 'Pictures'):
        (root / name).mkdir(mode=0o700)
    shutil.copyfile('/usr/share/color-schemes/BreezeDark.colors', root / '.config/kdeglobals')
    env = dict(os.environ, QT_QPA_PLATFORM='xcb', XDG_SESSION_TYPE='x11', LIBGL_ALWAYS_SOFTWARE='1',
               QT_QPA_PLATFORMTHEME='kde', KDE_SESSION_VERSION='6',
               QT_NO_XDG_DESKTOP_PORTAL='1', XDG_CURRENT_DESKTOP='KDE',
               QT_SCALE_FACTOR=str(args.scale), LUMEN_LANGUAGE=args.language,
               XDG_RUNTIME_DIR='/profile/runtime')
    dual = Path('/xorg').is_dir()
    if args.mixed_scale:
        env['QT_SCREEN_SCALE_FACTORS'] = 'DUMMY0=1;DUMMY1=2'
    marker = root / 'spectacle-called'
    trap = root / 'spectacle'
    trap.write_text('#!/bin/sh\ntouch /profile/spectacle-called\nexit 1\n')
    trap.chmod(0o700)
    env['PATH'] = '/profile:/usr/bin'
    with ExitStack() as stack:
        def launch(argv, **kwargs):
            proc = subprocess.Popen(argv, env=env, **kwargs)
            def stop():
                if proc.poll() is None:
                    proc.kill()
                proc.wait(5)
            stack.callback(stop)
            return proc

        read_fd, write_fd = os.pipe()
        try:
            server = (['/xorg/lib/Xorg', '-modulepath', '/xorg/lib/xorg/modules',
                       '-logfile', '/profile/xorg.log', '-seat', 'seat-lumen-test', '-novtswitch']
                      if dual else ['/Xvfb', '-screen', '0', '1024x680x24'])
            launch(server + ['-displayfd', str(write_fd), '-extension', 'GLX', '-nolisten', 'tcp', '-noreset'],
                   pass_fds=(write_fd,))
        finally:
            os.close(write_fd)
        with os.fdopen(read_fd) as fd:
            import select
            assert select.select([fd], [], [], 8)[0], 'Xvfb startup'
            number = fd.readline().strip()
        assert number.isdecimal()
        env['DISPLAY'] = ':' + number
        if dual:
            subprocess.run(['xrandr', '--addmode', 'DUMMY1', '1024x768'], env=env, check=True)
            subprocess.run(['xrandr', '--output', 'DUMMY0', '--mode', '1024x768', '--primary', '--pos', '0x0',
                            '--output', 'DUMMY1', '--mode', '1024x768', '--pos', '1024x0'], env=env, check=True)
        conn = display.Display(env['DISPLAY'])
        stack.callback(conn.close)
        win = conn.screen().root
        if Path('/compositor').exists():
            launch(['/compositor', '-n'])
            atom = conn.intern_atom('_NET_WM_CM_S0')
            for _ in range(100):
                if conn.get_selection_owner(atom):
                    break
                time.sleep(.03)
            else:
                raise AssertionError('Test compositor did not start')
        geometry = win.get_geometry()
        size = (geometry.width, geometry.height)
        assert size == ((2048, 768) if dual else (1024, 680))
        # The fixture is an actual mapped X client with server-side backing pixels.
        # It receives mouse events in uncovered areas if the picker misses its grab.
        fixture = win.create_window(0, 0, *size, 0, X.CopyFromParent, X.InputOutput,
                                    X.CopyFromParent, event_mask=X.ButtonPressMask)
        pixmap = fixture.create_pixmap(*size, 24)
        gc = pixmap.create_gc(foreground=0x39735c)
        pixmap.fill_rectangle(gc, 0, 0, *size)
        if dual:
            gc.change(foreground=0x543778)
            pixmap.fill_rectangle(gc, 1024, 0, 1024, 768)
        gc.change(foreground=0xda9864)
        pixmap.fill_rectangle(gc, 88, 99, 175, 112)
        gc.change(foreground=0x3274a1)
        pixmap.fill_rectangle(gc, 96, 108, 12, 15)
        fixture.change_attributes(background_pixmap=pixmap)
        fixture.map()
        fixture.clear_area()
        conn.sync()

        def observe():
            raw = win.get_image(0, 0, *size, X.ZPixmap, 0xffffff)
            return Image.frombytes('RGB', size, raw.data, 'raw', 'BGRX')

        def key(symbol):
            code = conn.keysym_to_keycode(XK.string_to_keysym(symbol))
            for kind in (X.KeyPress, X.KeyRelease):
                xtest.fake_input(conn, kind, code)
            conn.sync()

        def mouse(kind, detail=0, x=0, y=0):
            xtest.fake_input(conn, kind, detail, root=win, x=x, y=y)
            conn.sync()

        for _ in range(100):
            ref = observe()
            if ref.getpixel((100, 110)) == (50, 116, 161):
                break
            time.sleep(.03)
        assert ref.getpixel((100, 110)) == (50, 116, 161)
        ref.save(root / 'reference.png')

        def wait_picker(proc):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                assert proc.poll() is None, ('picker exited', proc.returncode)
                frame = observe()
                if ImageChops.difference(frame, ref).crop((100, 12, 924, 70)).getbbox():
                    time.sleep(.12)
                    return observe()
                time.sleep(.04)
            raise AssertionError('Picker did not appear')

        def start(name, *options):
            target = root / (name + '.png')
            proc = launch(['/helper/lumen-region', *options, str(target)])
            view = wait_picker(proc)
            assert not target.exists()
            return proc, target, view

        mouse(X.MotionNotify, x=400, y=520)
        proc, target, view = start('full', '--screen')
        view.save(root / 'picker.png')
        if args.before:
            mapped = [w for w in win.query_tree().children if w.get_attributes().map_state == X.IsViewable
                      and 'lumen-region' in (w.get_wm_class() or ())]
            assert mapped
            mapped[0].set_input_focus(X.RevertToParent, X.CurrentTime)
            conn.sync()
            key('Escape')
            proc.wait(3)
            return
        # The area underneath the controls stays visible without compositing.
        assert view.getpixel((600, 490)) == ref.getpixel((600, 490))
        key('Return')
        assert proc.wait(5) == 0
        with Image.open(target) as full:
            assert full.size == ref.size and full.convert('RGB').tobytes() == ref.tobytes()
        assert target.stat().st_mode & 0o777 == 0o600

        proc, target, view = start('drag')
        view.save(root / 'region-picker.png')
        # Start inside the document, away from controls, and drag in reverse.
        mouse(X.MotionNotify, x=468, y=396)
        mouse(X.ButtonPress, 1)
        mouse(X.MotionNotify, x=96, y=156)
        time.sleep(.1)
        observe().save(root / 'selection.png')
        mouse(X.ButtonRelease, 1)
        assert proc.wait(5) == 0
        with Image.open(target) as drag:
            assert drag.size == (372, 240), drag.size
            assert drag.convert('RGB').tobytes() == ref.crop((96, 156, 468, 396)).tobytes()

        proc, target, _ = start('keyboard')
        key('Right')
        key('Return')
        assert proc.wait(5) == 0
        with Image.open(target) as keyboard:
            assert keyboard.size == (round(160*args.scale), round(100*args.scale))

        proc, target, _ = start('cancel')
        key('Escape')
        assert proc.wait(5) == 2 and not target.exists()
        # The real image-question launcher hands an accepted PNG to the chat.
        # The receiving app runs as a local fixture so no model sees the image.
        receiver = root / 'receiver'
        receiver.write_text('#!/bin/sh\nset -eu\ntest "$1" = --file\ncp "$2" /profile/conversation.png\n')
        receiver.chmod(0o700)
        proc = launch(['/helper/lumen-vision', 'screen'])
        wait_picker(proc)
        key('Return')
        assert proc.wait(5) == 0
        with Image.open(root/'conversation.png') as sent:
            assert sent.size == ref.size and sent.convert('RGB').tobytes() == ref.tobytes()
        env['LUMEN_MCP_ACTIONS'] = '1'
        mcp = launch(['/usr/bin/python3', '-B', '/helper/lumen_mcp.py'],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        request = {'jsonrpc':'2.0', 'id':1, 'method':'tools/call',
                   'params':{'name':'screenshot', 'arguments':{'path':'/profile/runtime/tool.png'}}}
        mcp.stdin.write(json.dumps(request)+'\n')
        mcp.stdin.close()
        wait_picker(mcp)
        key('Escape')
        assert mcp.wait(5) == 0 and json.loads(mcp.stdout.read())['result']['isError']
        assert not (root/'runtime/tool.png').exists()
        proc, target, _ = start('collision', '--screen')
        target.write_bytes(b'existing file')
        key('Return')
        assert proc.wait(5) == 1 and target.read_bytes() == b'existing file'
        if dual:
            proc, target, view = start('second')
            delta = ImageChops.difference(view, ref)
            # Only the two button backgrounds differ on the bottom row of the
            # controls. Click the left action on the monitor without the grab.
            box = delta.crop((1024, 0, 2048, 300)).getbbox()
            assert box
            y = box[3] - round(8 * (2 if args.mixed_scale else args.scale))
            first = delta.crop((1024, y, 2048, y+1)).getbbox()
            assert first
            mouse(X.MotionNotify, x=1024 + first[0] + 20, y=y)
            mouse(X.ButtonPress, 1)
            mouse(X.ButtonRelease, 1)
            assert proc.wait(5) == 0
            with Image.open(target) as second:
                assert second.size == (1024, 768)
                assert second.convert('RGB').tobytes() == ref.crop((1024, 0, 2048, 768)).tobytes()
            proc, target, _ = start('cross')
            mouse(X.MotionNotify, x=900, y=300)
            mouse(X.ButtonPress, 1)
            mouse(X.MotionNotify, x=1150, y=450)
            mouse(X.ButtonRelease, 1)
            assert proc.wait(5) == 0
            with Image.open(target) as cross:
                assert cross.size == (250, 150)
                assert cross.convert('RGB').tobytes() == ref.crop((900, 300, 1150, 450)).tobytes()
            print('PASS second monitor by click and cross-monitor drag')
        assert not list(root.glob('.lumen-region-*'))
        busy = root / 'grab-busy.png'
        assert fixture.grab_pointer(False, X.ButtonPressMask, X.GrabModeAsync, X.GrabModeAsync,
                                    X.NONE, X.NONE, X.CurrentTime) == X.GrabSuccess
        try:
            assert launch(['/helper/lumen-region', '--screen', str(busy)]).wait(5) == 1
            assert not busy.exists()
        finally:
            conn.ungrab_pointer(X.CurrentTime)
        if dual:
            proc, target, _ = start('layout-change', '--screen')
            subprocess.run(['xrandr', '--output', 'DUMMY1', '--off'], env=env, check=True)
            assert proc.wait(5) == 2 and not target.exists()
        assert not marker.exists()
        conn.sync()
        while conn.pending_events():
            assert conn.next_event().type != X.ButtonPress, 'Selection clicked through into another application'
        print('PASS full desktop and reverse drag pixel-exact, keyboard, cancellation, collision, mode 0600, no click-through or Spectacle')


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--inside', action='store_true', help=argparse.SUPPRESS)
    cli.add_argument('--helper', type=Path)
    cli.add_argument('--compositor', type=Path, help='Optional path to xcompmgr for an X11 compositing test')
    cli.add_argument('--runtime-bin', type=Path)
    cli.add_argument('--xvfb', type=Path, default=shutil.which('Xvfb'))
    cli.add_argument('--xorg-prefix', type=Path, help='Instead of Xvfb use an Xorg prefix with lib/Xorg and the dummy driver')
    cli.add_argument('--mixed-scale', action='store_true', help='Test 100 and 200 percent on two Xorg outputs')
    cli.add_argument('--artifacts', type=Path)
    cli.add_argument('--scale', type=float, default=1)
    cli.add_argument('--language', choices=['de', 'en'], default='de')
    cli.add_argument('--before', action='store_true')
    args = cli.parse_args()
    if args.inside:
        isolated(args)
        return
    if args.mixed_scale and (not args.xorg_prefix or args.scale != 1):
        cli.error('--mixed-scale requires --xorg-prefix and the default global scale.')
    if not args.helper or not (args.xvfb or args.xorg_prefix) or not args.artifacts:
        cli.error('Supply --helper and --artifacts, and --xvfb if Xvfb is outside PATH.')
    args.artifacts.mkdir(mode=0o700, parents=True, exist_ok=False)
    script = Path(__file__).resolve()
    command = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--clearenv',
               '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib', '/lib64',
               '--ro-bind', '/etc', '/etc', '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
               '--bind', str(args.artifacts.resolve()), '/profile', '--setenv', 'HOME', '/profile',
               '--setenv', 'PATH', '/usr/bin', '--setenv', 'LANG', 'C.UTF-8',
               '--ro-bind', str(args.helper.resolve(strict=True)), '/helper/lumen-region',
               '--symlink', '/profile/receiver', '/helper/lumen-agent-app',
               '--ro-bind', str(script), '/test.py']
    runtime = args.runtime_bin or script.parents[2]/'bin'
    if args.compositor:
        command += ['--ro-bind', str(args.compositor.resolve(strict=True)), '/compositor']
    for launcher in ('lumen-vision', 'lumen_mcp.py'):
        command += ['--ro-bind', str((runtime/launcher).resolve(strict=True)), '/helper/'+launcher]
    if args.xorg_prefix:
        command += ['--ro-bind', str(args.xorg_prefix.resolve(strict=True)), '/xorg',
                    '--tmpfs', '/etc/X11', '--ro-bind', str(script.with_name('dummy-xorg.conf')), '/etc/X11/xorg.conf']
    else:
        command += ['--ro-bind', str(Path(args.xvfb).resolve(strict=True)), '/Xvfb']
    command += ['/usr/bin/dbus-run-session', '--',
               '/usr/bin/python3', '-B', '/test.py', '--inside', '--scale', str(args.scale),
               '--language', args.language]
    if args.mixed_scale:
        command.append('--mixed-scale')
    subprocess.run(command + (['--before'] if args.before else []), check=True, timeout=40)


if __name__ == '__main__':
    main()
