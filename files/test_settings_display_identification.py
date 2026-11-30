import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from lumen_i18n import tr
from settings_displays import Displays


def output(name, enabled=True, primary=False):
    return {'name': name, 'key': name, 'enabled': enabled, 'primary': primary,
            'canPromote': enabled, 'width': 1280, 'height': 800, 'scale': 1}


class DisplayIdentificationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.addCleanup(self.parent.close)
        self.page = Displays(self.parent)
        self.page.worker.run = Mock()
        self.overlay = Mock()
        self.page.identification = self.overlay
        self.parent.show()
        self.parent.activateWindow()
        self.app.processEvents()
        self.page.worker.run.reset_mock()
        self.data = {'outputs': [output('HDMI-2', primary=True), output('DP-1', False), output('HDMI-1')]}
        self.page.render(self.data)

    def test_keyboard_shows_only_numbered_active_outputs_and_keeps_selection(self):
        labels = [self.page.list.topLevelItem(i).text(0) for i in range(3)]
        self.assertEqual(labels, ['DP-1', '1 · HDMI-1', '2 · HDMI-2'])
        self.page.list.setCurrentItem(self.page.list.topLevelItem(0))
        self.page.identify.setFocus()
        for _ in range(2):
            QTest.keyClick(self.page.identify, Qt.Key_Space)
        self.assertEqual(self.overlay.show_outputs.call_count, 2)
        self.overlay.show_outputs.assert_called_with([(1, 'HDMI-1'), (2, 'HDMI-2')])
        self.assertIs(self.parent.focusWidget(), self.page.identify)
        self.assertEqual(self.page.selected()['name'], 'DP-1')
        self.page.worker.run.assert_not_called()

    def test_hotplug_clears_old_numbers_and_refresh_renumbers_active_outputs(self):
        self.page.identify.click()
        self.overlay.clear.reset_mock()
        self.page.screen_changed()
        self.overlay.clear.assert_called_once()
        self.assertFalse(self.page.identify.isEnabled())
        self.page.refresh_timer.stop()
        self.page.render({'outputs': [output('HDMI-2', primary=True), output('HDMI-1', False)]})
        self.page.identify.click()
        self.overlay.show_outputs.assert_called_with([(1, 'HDMI-2')])
        self.page.hide()
        self.assertEqual(self.overlay.clear.call_count, 2)

    def test_load_failure_and_missing_surface_are_reported_and_recoverable(self):
        self.overlay.show_outputs.return_value = False
        self.page.identify.click()
        self.assertEqual(self.page.status.text(), tr('Bildschirmkennungen konnten nicht angezeigt werden. Aktualisiere die Bildschirmübersicht und versuche es erneut.'))
        self.overlay.show_outputs.return_value = True
        self.page.identify.click()
        self.assertFalse(self.page.status.text())
        self.page.render({})
        self.assertFalse(self.page.identify.isEnabled())
        self.page.render({'outputs': [output('HDMI-1', False)]})
        self.assertFalse(self.page.identify.isEnabled())

    def test_mirrored_outputs_explain_shared_content_without_showing_wrong_numbers(self):
        self.page.render({'outputs': [output('HDMI-1', primary=True),
                                      dict(output('HDMI-2'), replicated=True, mirrorOf='HDMI-1')]})
        self.page.identify.click()
        self.overlay.show_outputs.assert_not_called()
        self.assertEqual(self.page.status.text(), tr('Gespiegelte Bildschirme zeigen denselben Inhalt. Für getrennte Kennungen musst du die Spiegelung aufheben.'))
        self.page.worker.run.assert_not_called()

    def x11_screens(self, names, outputs):
        self.enterContext(patch('settings_displays.QGuiApplication.platformName', return_value='xcb'))
        screens = []
        for index, name in enumerate(names):
            screen = Mock()
            screen.name.return_value = name
            screen.model.return_value = ''
            screen.geometry.return_value = QRect(index * 800, 0, 800, 600)
            screens.append(screen)
        self.enterContext(patch('settings_displays.QGuiApplication.screens', return_value=screens))
        return self.enterContext(patch('display_identification.x11_outputs', return_value=outputs))

    def test_x11_reads_real_outputs_without_exposing_change_controls(self):
        randr = [{'name': name, 'width': 1920, 'height': 1080, 'primary': index == 0, 'replicated': False}
                 for index, name in enumerate(('HDMI-2', 'DP-1'))]
        read = self.x11_screens(['HDMI-2', 'DP-1', 'Virtual monitor'], randr)
        self.page.render({'outputs': [output('HDMI-1', False)]})
        self.assertEqual([row['name'] for row in self.page.active_outputs], ['DP-1', 'HDMI-2'])
        items = [self.page.list.topLevelItem(i) for i in range(self.page.list.topLevelItemCount())]
        self.assertEqual([item.text(0) for item in items], ['1 · DP-1', 'HDMI-1', '2 · HDMI-2'])
        self.assertEqual([item.text(1) for item in items], ['1920 × 1080', '—', '1920 × 1080'])
        self.assertEqual(self.page.selected()['name'], 'HDMI-2')
        for item in items:
            self.page.list.setCurrentItem(item)
            self.assertFalse(any(btn.isEnabled() for btn in (self.page.adjust, self.page.primary, self.page.arrange,
                                                            self.page.activation, self.page.mirror)))
        self.page.identify.click()
        self.overlay.show_outputs.assert_called_once_with([(1, 'DP-1'), (2, 'HDMI-2')])
        self.page.worker.run.assert_not_called()
        read.reset_mock()
        self.page.render(self.data)
        read.assert_not_called()
        self.assertFalse(self.page.status.text())

    def test_x11_ignores_synthetic_and_disconnected_outputs(self):
        self.x11_screens([':99.0', 'Floating test monitor'], [
            {'name': 'DP-1', 'width': 1024, 'height': 768, 'primary': True, 'replicated': False}])
        self.page.render({'outputs': []})
        self.assertFalse(self.page.identify.isEnabled())
        self.assertEqual(self.page.list.topLevelItemCount(), 0)

    def test_x11_can_report_mirrors_even_when_qt_exposes_only_one_output(self):
        self.x11_screens(['HDMI-1'], [
            {'name': name, 'width': 1024, 'height': 768, 'primary': name == 'HDMI-1', 'replicated': True}
            for name in ('HDMI-1', 'HDMI-2')])
        self.page.render({})
        self.assertEqual(self.page.list.topLevelItem(0).text(2), tr('Gespiegelt'))
        self.assertEqual(self.page.list.topLevelItem(0).text(1), '1024 × 768')
        self.page.identify.click()
        self.overlay.show_outputs.assert_not_called()
        self.page.worker.run.assert_not_called()
