import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from settings_pointer import PointerSettings


class PointerPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.view = PointerSettings(None)
        self.addCleanup(self.view.close)
        self.jobs = []
        def capture(args, done, *, payload=None):
            self.jobs.append((args, done, payload))
        mock = patch.object(self.view.worker, 'run', side_effect=capture)
        mock.start()
        self.addCleanup(mock.stop)
        self.view.show()
        self.rows = [
            dict(id='event2', identity='mouse', name='Example', touchpad=False,
                 values=dict(pointerAcceleration=0, naturalScroll=False)),
            dict(id='event5', identity='pad', name='Example', touchpad=True,
                 values=dict(pointerAcceleration=.25, tapToClick=False)),
        ]

    def reply(self, data):
        self.jobs.pop(0)[1](data)

    def devices(self):
        self.reply({'owner': ':1.32', 'devices': self.rows})

    def test_change_is_bound_to_displayed_device_and_prior_value(self):
        self.devices()
        self.assertNotEqual(self.view.picker.itemText(0), self.view.picker.itemText(1))
        self.view.picker.setCurrentIndex(1)
        self.assertFalse(self.view.switches['naturalScroll'].isVisible())
        self.view.speed.setValue(50)
        QTest.keyClick(self.view.switches['tapToClick'], Qt.Key_Space)
        self.assertEqual(self.jobs[0][2], dict(owner=':1.32', id='event5', identity='pad',
                         property='tapToClick', before=False, value=True))
        self.assertTrue(self.view.writing)
        self.reply({'ok': True})
        self.rows[1]['values']['tapToClick'] = True
        self.devices()
        self.assertEqual(self.view.speed.value(), 50)
        self.assertTrue(self.view.apply_speed.isEnabled())
        self.view.apply_speed.click()
        self.assertEqual(self.jobs[0][2]['before'], .25)
        self.assertEqual(self.jobs[0][2]['value'], .5)
        self.reply({'error': 'changed'})
        self.rows.pop()
        self.devices()
        self.assertFalse(self.view.apply_speed.isEnabled())
        self.assertFalse(self.view.switches['tapToClick'].isVisible())
        self.assertEqual(self.view.device()['identity'], 'mouse')

    def test_unavailable_empty_and_recovered_session(self):
        self.reply({'error': 'unavailable'})
        self.assertFalse(self.view.picker.isVisible())
        self.assertIn('nicht erreichbar', self.view.status.text())
        self.view.reload.click()
        self.reply({'devices': [], 'owner': ':1.32'})
        self.assertIn('Keine Maus', self.view.status.text())
        self.view.reload.click()
        self.devices()
        self.assertTrue(self.view.picker.isVisible())
        self.assertFalse(self.view.switches['leftHanded'].isVisible())

    def test_methods_track_device_capabilities_and_tap_dependencies(self):
        values = self.rows[1]['values']
        values.update(tapAndDrag=True, tapDragLock=False, lmrTapButtonMap=False,
                      scrollMethod=None, accelerationProfile='pointerAccelerationProfileFlat')
        self.devices()
        self.assertFalse(self.view.methods['scrollMethod'].isVisible())
        self.view.picker.setCurrentIndex(1)
        scroll = self.view.methods['scrollMethod']
        self.assertTrue(scroll.isVisible())
        self.assertEqual(scroll.currentIndex(), -1)
        self.assertFalse(self.view.switches['tapDragLock'].isEnabled())
        self.assertFalse(self.view.methods['lmrTapButtonMap'].isEnabled())
        tap_map = self.view.methods['lmrTapButtonMap']
        self.assertEqual(tap_map.currentText(), 'Mit zwei Fingern')
        self.assertIs(tap_map.itemData(tap_map.findText('Mit drei Fingern')), True)
        scroll.activated.emit(1)
        self.assertEqual(self.jobs[0][2], dict(owner=':1.32', id='event5', identity='pad',
                         property='scrollMethod', before=None, value='scrollEdge'))
        self.assertFalse(scroll.isEnabled())
        values.update(scrollMethod='scrollEdge', tapToClick=True)
        self.reply({'ok': True})
        self.devices()
        self.assertTrue(self.view.switches['tapDragLock'].isEnabled())
        self.assertTrue(self.view.methods['lmrTapButtonMap'].isEnabled())
        self.assertEqual(scroll.currentData(), 'scrollEdge')
        self.view.picker.setCurrentIndex(0)
        self.assertFalse(scroll.isVisible())
