"""The search window and the assistant begin on the Lumen Server of a paired desktop and keep what a conversation was saved with."""
import tempfile
import unittest
from types import SimpleNamespace

from PySide6.QtCore import QSettings

from lumen_i18n import tr
from test_server_first import Pairing, LINE


class SurfacesTest(Pairing, unittest.TestCase):
    def test_a_restored_conversation_keeps_the_execution_it_was_saved_with(self):
        from search_controller import SearchController
        self.pairing()
        with tempfile.TemporaryDirectory() as directory:
            controller = SearchController(directory, applications=[])
            try:
                self.assertEqual(controller.execution, 'server')
                for saved in ('local', 'server', 'local'):
                    controller.restore_recovery({'conversation': True, 'chat': {'session': '', 'draft': 'Entwurf', 'messages': [], 'execution': saved}})
                    self.assertEqual(controller.execution, saved)
                    self.assertEqual(controller.recovery_state()['chat']['execution'], saved)
            finally:
                controller.shutdown()

    def test_the_assistant_begins_on_the_server_and_a_restored_conversation_keeps_its_own(self):
        from assistant import ChatPanel
        folder = self.pairing()
        panel = ChatPanel(folder.as_posix(), settings=QSettings(folder.as_posix() + '/assistant.ini', QSettings.IniFormat))
        try:
            self.assertEqual((panel.backend.execution, panel.execution.currentData()), ('server', 'server'))
            panel.restore_recovery(dict(directory=folder.as_posix(), session='', messages=[], execution='local', paths=[], mode='build'))
            self.assertEqual((panel.backend.execution, panel.execution.currentData()), ('local', 'local'))
            panel.new_conversation()
            self.assertEqual((panel.backend.execution, panel.execution.currentData()), ('server', 'server'))
            panel.backend.fell_back = True; panel.backend.execution = 'local'; panel.backend.executionChanged.emit()
            self.assertEqual((panel.seat_hint.text(), panel.seat_hint.isHidden()), (tr(LINE), False))
        finally:
            panel.context_tools.close(); panel.backend.shutdown(); panel.close(); panel.deleteLater(); self.app.processEvents()

    def test_the_assistant_window_shown_after_pairing_says_the_server(self):
        import lumen_connect
        from assistant import ChatPanel
        folder = self.pairing(paired=False)
        panel = ChatPanel(folder.as_posix(), settings=QSettings(folder.as_posix() + '/assistant.ini', QSettings.IniFormat))
        try:
            self.assertEqual(panel.execution.currentData(), 'local')
            lumen_connect.CONFIG.write_text('{}')
            panel.show()
            self.assertEqual((panel.backend.execution, panel.execution.currentData()), ('server', 'server'))
        finally:
            panel.context_tools.close(); panel.backend.shutdown(); panel.close(); panel.deleteLater(); self.app.processEvents()

    def test_a_task_of_the_local_list_continues_on_this_device(self):
        from lumen_store import Store
        from lumen_tracking import TaskTracker
        backend = self.desk()
        self.assertEqual(backend.execution, 'server')
        with tempfile.TemporaryDirectory() as directory:
            store = Store()
            task = store.create_task('Aufräumen', prompt='Ordner aufräumen', directory=directory, roots=[directory])
            store.update_task(task, status='interrupted', session='ses_local')
            TaskTracker(backend, store=store).resume(task, SimpleNamespace(set_action=lambda action: None))
            # Its conversation is the engine's of this device: it is not sent to the server as a continuation.
            self.assertEqual((backend.execution, backend.session), ('local', 'ses_local'))
            self.local.assert_called_once()
            self.assertNotIn('/bridge/tasks', self.paths())


if __name__ == '__main__':
    unittest.main()
