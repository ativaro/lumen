"""Exercise the screen picker only in the disposable two-output KWin test."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from PIL import Image


def pattern():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtWidgets import QApplication, QWidget

    class Page(QWidget):
        def __init__(self, screen, color):
            super().__init__(None, Qt.FramelessWindowHint)
            self.color = QColor(color)
            self.setScreen(screen)
            self.setGeometry(screen.geometry())
            self.showFullScreen()

        def paintEvent(self, _):
            painter = QPainter(self)
            painter.fillRect(self.rect(), self.color)
            painter.fillRect(80, 100, 70, 60, QColor('#daa453'))
            painter.end()

    app = QApplication([])
    screens = sorted(app.screens(), key=lambda s: s.geometry().x())
    windows = [Page(screen, color) for screen, color in zip(screens, ['#39735c', '#543778'], strict=True)]
    assert len(windows) == 2
    app.exec()


def check_screen_picker(root, input_device):
    assert root == Path('/profile') and os.environ['WAYLAND_DISPLAY'] == 'wayland-test'
    assert Path(os.environ['XDG_RUNTIME_DIR']) == root/'runtime'
    helper = root/'screen-bin/lumen-region'
    captures = root/'captures'
    observer = captures/'picker-observation.png'

    def observe():
        observer.unlink(missing_ok=True)
        subprocess.run(['spectacle','-i','-f','-b','-n','-o',str(observer)],check=True,timeout=7)
        with Image.open(observer) as image:
            return image.convert('RGB')

    def wait_view(check):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            current = observe()
            if check(current):
                return current
            time.sleep(.05)
        raise AssertionError('The expected virtual desktop view did not appear.')

    def send(command):
        input_device.stdin.write(command+'\n')
        input_device.stdin.flush()
        assert input_device.stdout.readline().strip()=='OK'

    def visible(image):
        return image.getpixel((10,image.height-10)) != (57,115,92)

    fixture = subprocess.Popen([sys.executable,__file__,'--pattern'])
    try:
        ref = wait_view(lambda im: im.getpixel((10,im.height-10)) == (57,115,92)
                        and im.getpixel((im.width-10,im.height-10)) == (84,55,120))
        complete = captures/'all-displays.png'
        # A launcher using Qt/XCB on Wayland must still ask the compositor.
        with subprocess.Popen([helper,'--screen',complete], env=dict(os.environ, QT_QPA_PLATFORM='xcb')) as picker:
            try:
                wait_view(visible).save(captures/'full-screen-picker.png')
                assert not complete.exists()
                send('key 28')
                assert picker.wait(10)==0
            finally:
                if picker.poll() is None: picker.kill()
        with Image.open(complete) as image:
            assert image.size==ref.size and image.convert('RGB').tobytes()==ref.tobytes()
        assert complete.stat().st_mode & 0o777==0o600
        single = captures/'one-display.png'
        with subprocess.Popen([helper,single]) as picker:
            try:
                wait_view(visible)
                send('key 15')  # First tab stop selects this monitor.
                send('key 57')  # Space activates its native button.
                assert picker.wait(8)==0
            finally:
                if picker.poll() is None: picker.kill()
        with Image.open(single) as image:
            width = ref.width//2
            assert image.size==(width,ref.height)
            assert any(image.convert('RGB').tobytes()==ref.crop((left,0,left+width,ref.height)).tobytes()
                       for left in (0,width))
        env = dict(os.environ,LUMEN_MCP_ACTIONS='1')
        request = {'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'screenshot','arguments':{}}}
        with subprocess.Popen([sys.executable,helper.with_name('lumen_mcp.py')],env=env,
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as mcp:
            try:
                mcp.stdin.write(json.dumps(request)+'\n')
                mcp.stdin.close()
                wait_view(visible)
                send('key 1')
                assert mcp.wait(8)==0
                response=json.loads(mcp.stdout.read())['result']
                assert response['isError'] and 'abgebrochen' in response['content'][0]['text']
                assert not list((root/'runtime/lumen-screenshots').glob('*.png'))
            finally:
                if mcp.poll() is None: mcp.kill()
    finally:
        fixture.terminate()
        fixture.wait(5)


if __name__ == '__main__' and sys.argv[1:] == ['--pattern']:
    pattern()
