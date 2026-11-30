"""Exercise the card UI and its asynchronous native-helper protocol on a private fixture."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from sound_devices import SoundDevices


HELPER = """#!/usr/bin/python3
import json, sys, time
from pathlib import Path
root = Path(__file__).parent
args = sys.argv[1:]
with (root/'calls').open('a') as log:
    print(json.dumps(args), file=log)
if (root/'slow').exists():
    time.sleep(.2)
state = root/'cards.json'
cards = json.loads(state.read_text())
if (root/'offline').exists():
    print(json.dumps({'error':'unavailable'}))
elif args == ['--list']:
    print('{"devices":[]}')
elif args == ['--cards']:
    print(json.dumps({'cards':cards}))
else:
    op, key, stamp, choice = args
    assert op == '--set-card-profile'
    card = next((c for c in cards if c['key']==key and c['stamp']==stamp), None)
    if card is None:
        print('{"error":"changed"}')
    else:
        card['active'] = choice
        card['stamp'] += '1'
        state.write_text(json.dumps(cards))
        print(json.dumps({'cards':cards}))
"""


def fixture():
    return [dict(key='card-a', stamp='a1', name='USB Audio', active='off', profiles=[
        dict(id='out', name='Stereo', available=True),
        dict(id='in', name='Microphone', available=False),
        dict(id='off', name='Off', available=True)])]


class SoundProfilesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.helper = self.root/'helper'
        self.helper.write_text(HELPER)
        self.helper.chmod(0o700)
        self.state = self.root/'cards.json'
        self.set_cards(fixture())
        self.clip = patch('settings_process.executable', return_value=str(self.helper))
        self.clip.start()
        self.addCleanup(self.clip.stop)
        self.page = SoundDevices()
        self.section = self.page.profiles
        self.page.show()
        self.addCleanup(self.dispose)
        self.wait(lambda: self.section.edit.isEnabled() and self.page.worker.job is None)
        self.page.timer.stop()

    def set_cards(self, cards):
        self.state.write_text(json.dumps(cards))

    def wait(self, condition):
        deadline = time.monotonic() + 3
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            QTest.qWait(12)

    def dispose(self):
        self.page.close()
        self.page.deleteLater()
        QTest.qWait(50)

    def open_dialog(self):
        self.section.edit.setFocus()
        QTest.keyClick(self.section.edit, Qt.Key_Space)
        self.wait(lambda: self.section.dialog is not None and self.section.dialog.isVisible())
        return self.section.dialog

    def writes(self):
        return [args for args in map(json.loads, (self.root/'calls').read_text().splitlines())
                if args[0]=='--set-card-profile']

    def test_off_card_recovers_without_inputs_or_outputs_and_only_on_apply(self):
        self.assertFalse(self.page.controls.isVisible())
        self.assertEqual(self.section.card.currentText(), 'USB Audio')
        self.assertEqual(self.section.card.currentData(), 'card-a')
        dialog = self.open_dialog()
        self.assertEqual(dialog.profile.currentData(), 'off')
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertFalse(dialog.profile.model().item(dialog.profile.findData('in')).isEnabled())
        dialog.profile.setCurrentIndex(dialog.profile.findData('out'))
        self.assertEqual(self.writes(), [])
        QTest.keyClick(dialog, Qt.Key_Escape)
        self.wait(lambda: self.section.dialog is None and self.section.worker.job is None)
        self.assertEqual(self.writes(), [])
        dialog = self.open_dialog()
        dialog.profile.setCurrentIndex(dialog.profile.findData('out'))
        self.assertTrue(dialog.apply_button.isEnabled())
        (self.root/'slow').touch()
        ticks = []
        QTimer.singleShot(35, lambda: ticks.append(dialog.writing))
        QTest.keyClick(dialog.apply_button, Qt.Key_Space)
        QTest.keyClick(dialog, Qt.Key_Escape)
        self.assertTrue(dialog.isVisible())
        self.wait(lambda: self.section.dialog is None and self.page.worker.job is None)
        self.assertEqual(ticks, [True])
        self.assertEqual(self.writes(), [['--set-card-profile','card-a','a1','out']])
        self.assertEqual(self.section.state.text(),'Stereo')
        dialog = self.open_dialog()
        dialog.profile.setCurrentIndex(dialog.profile.findData('off'))
        self.assertTrue(dialog.status.isVisible())
        self.assertTrue(dialog.apply_button.isEnabled())
        QTest.keyClick(dialog.apply_button, Qt.Key_Space)
        self.wait(lambda: self.section.dialog is None and self.page.worker.job is None)
        self.assertEqual(json.loads(self.state.read_text())[0]['active'], 'off')

    def test_stale_selection_requires_reload_removed_card_does_not_retarget(self):
        dialog = self.open_dialog()
        dialog.profile.setCurrentIndex(dialog.profile.findData('out'))
        changed = fixture()
        changed[0]['stamp'] = 'different'
        self.set_cards(changed)
        self.page.poll()
        self.assertEqual(dialog.profile.currentData(), 'out')
        dialog.apply_button.click()
        self.wait(lambda: dialog.reload.isVisible())
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertEqual(json.loads(self.state.read_text())[0]['active'],'off')
        changed[0]['key'] = 'other-card'
        self.set_cards(changed)
        dialog.reload.click()
        self.wait(lambda: dialog.reload.isVisible() and dialog.worker.job is None)
        self.assertFalse(dialog.profile.isEnabled())
        self.assertFalse(dialog.apply_button.isEnabled())
        dialog.reject()
        self.wait(lambda: self.section.card.currentData() == 'other-card')
        self.assertEqual(len(self.writes()), 1)

    def test_hide_reopen_refreshes_and_server_can_recover(self):
        dialog = self.open_dialog()
        dialog.profile.setCurrentIndex(dialog.profile.findData('out'))
        self.page.hide()
        self.wait(lambda: self.section.dialog is None)
        QTest.qWait(100)
        count = len((self.root/'calls').read_text().splitlines())
        self.section.refresh()
        QTest.qWait(100)
        self.assertEqual(len((self.root/'calls').read_text().splitlines()),count)
        self.assertEqual(self.writes(), [])
        (self.root/'offline').touch()
        self.page.show()
        self.wait(lambda: not self.section.cards and self.section.worker.job is None)
        self.assertFalse(self.section.edit.isVisible())
        self.assertTrue(self.section.state.text())
        (self.root/'offline').unlink()
        self.page.refresh()
        self.wait(self.section.edit.isVisible)
        self.assertEqual(self.section.card.currentData(),'card-a')

    def test_wrapped_title_and_status_remain_visible_on_a_profile_change(self):
        cards = fixture()
        cards[0].update(name='Built-in Audio (alsa_card.pci-0000_00_1c.0)', active='out')
        self.set_cards(cards)
        self.page.refresh()
        self.wait(lambda: self.section.cards == cards)
        dialog = self.open_dialog()
        dialog.resize(320, dialog.height())
        dialog.profile.setCurrentIndex(dialog.profile.findData('off'))
        self.wait(lambda: dialog.status.isVisible() and
                  all(w.height() >= w.heightForWidth(w.width()) for w in (dialog.name, dialog.status)))
