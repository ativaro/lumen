"""The top bar chooses where its conversation runs and shows the one calm line."""
import io
import json
import tempfile
import unittest
from uuid import uuid4

from lumen_i18n import tr
from test_server_first import Pairing, LINE, SERVER


class TopbarTest(Pairing, unittest.TestCase):
    def test_the_top_bar_chooses_where_the_conversation_runs_and_shows_the_line(self):
        from search_controller import SearchController
        from topbar_conversation import ConversationPipe
        self.pairing()
        with tempfile.TemporaryDirectory() as directory:
            controller = SearchController(directory, applications=[])
            out = io.StringIO()
            pipe = ConversationPipe(controller, out)
            try:
                state = pipe.snapshot()
                self.assertEqual((state['execution'], state['paired'], state['notice'], state['serverOrigin']), ('server', True, '', SERVER))
                pipe.dispatch(dict(method='execution', args=['local'], id='local'))
                self.assertEqual((controller.execution, pipe.snapshot()['execution']), ('local', 'local'))
                pipe.dispatch(dict(method='execution', args=['server'], id='server'))
                self.assertEqual(controller.execution, 'server')
                # Anything else is refused, and so is a choice while Lumen works.
                for index, args in enumerate((['elsewhere'], [], ['local', 'server'], [7])):
                    pipe.dispatch(dict(method='execution', args=args, id='bad%d' % index))
                controller.backend.set_busy(True)
                pipe.dispatch(dict(method='execution', args=['local'], id='busy'))
                controller.backend.set_busy(False)
                self.assertEqual(controller.execution, 'server')
                rows = {row['id']: row['error'] for row in map(json.loads, out.getvalue().splitlines()) if row.get('id')}
                self.assertEqual((rows['local'], rows['server']), ('', ''))
                self.assertTrue(all(rows[name] for name in ('bad0', 'bad1', 'bad2', 'bad3', 'busy')))
                # "New conversation" returns to the default; the fallback shows as the one calm line.
                pipe.dispatch(dict(method='execution', args=['local'], id='again'))
                pipe.dispatch(dict(method='reset', args=[], id='reset'))
                self.assertEqual(controller.execution, 'server')
                controller.backend.fell_back = True
                self.assertEqual(pipe.snapshot()['notice'], tr(LINE))
            finally:
                controller.shutdown()

    def test_the_top_bar_of_an_unpaired_desktop_has_nothing_to_choose(self):
        from search_controller import SearchController
        from topbar_conversation import ConversationPipe
        self.pairing(paired=False)
        with tempfile.TemporaryDirectory() as directory:
            controller = SearchController(directory, applications=[])
            try:
                state = ConversationPipe(controller, io.StringIO()).snapshot()
                self.assertEqual((state['execution'], state['paired'], state['notice']), ('local', False, ''))
            finally:
                controller.shutdown()

    def test_an_attached_note_no_longer_switches_the_conversation_by_itself(self):
        from search_controller import SearchController
        self.pairing()
        note = dict(version=2, app='note', id=str(uuid4()), title='Workshop', locator=dict(server=SERVER, account=str(uuid4())))
        with tempfile.TemporaryDirectory() as directory:
            controller = SearchController(directory, applications=[])
            try:
                controller.show_conversation()
                self.assertTrue(controller.backend.set_execution('local'))
                controller.note_context = dict(reference=note, revision=1)
                controller.set_query('Zusammenfassen')
                failures = []
                controller.backend.failed.connect(failures.append)
                controller.submit(True)
                # The conversation stays where she put it, and the refusal says how to go on.
                self.assertEqual(controller.execution, 'local')
                self.assertEqual(len(failures), 1)
                self.assertEqual(failures[0], tr(
                    'Servernotizen bitte in einem Servergespräch verwenden. '
                    'Dazu unter „Ausführung“ „Lumen Server · Textgespräch“ wählen.'))
                self.assertEqual(controller.query, 'Zusammenfassen')
            finally:
                controller.shutdown()


if __name__ == '__main__':
    unittest.main()
