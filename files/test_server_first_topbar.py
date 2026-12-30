"""The top bar chooses where its conversation runs and shows the one calm line."""
import io
import json
import tempfile
import unittest
from uuid import uuid4

from lumen_i18n import tr
from test_server_first import Pairing, LINE, SERVER, refused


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

    def test_a_refusal_puts_the_words_back_into_the_top_bar_with_the_servers_reason(self):
        from desktop_backend import _workers
        from search_controller import SearchController
        from topbar_conversation import ConversationPipe
        words = ('Ein langer Text. ' * 20_000).strip()

        def route(path, body):
            if path == '/bridge/tasks':
                raise refused(422, 'Bitte prüfe deine Eingaben.')
        folder = self.pairing(route=route)
        controller = SearchController(folder.as_posix(), applications=[])
        self.addCleanup(controller.shutdown)
        controller.show_conversation()
        out = io.StringIO()
        pipe = ConversationPipe(controller, out)
        self.wait(lambda: not _workers)
        published = []
        # The pipe tells the bar at once: its own draft (empty since the send) must not arrive first.
        controller.backend.failed.connect(lambda _: published.append(json.loads(out.getvalue().splitlines()[-1]).get('state', {})))
        pipe.dispatch(dict(method='submit', args=[words, {}], id='ask'))
        rows = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([row['error'] for row in rows if row.get('id') == 'ask'], [''])
        self.wait(lambda: published and not _workers)
        self.assertEqual((published[0].get('query'), published[0].get('error')), (words, 'Bitte prüfe deine Eingaben.'))
        pipe.dispatch(dict(method='draft', args=[words, {}], id='draft'))
        self.assertEqual(json.loads(out.getvalue().splitlines()[-2]), dict(id='draft', error=''))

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

    def test_the_first_question_after_pairing_goes_to_the_server_from_a_bar_that_was_waiting(self):
        import lumen_connect
        from desktop_backend import _workers
        from search_controller import SearchController
        from topbar_conversation import ConversationPipe
        folder = self.pairing(paired=False)
        controller = SearchController(folder.as_posix(), applications=[])
        self.addCleanup(lambda: (controller.backend.set_busy(False), controller.shutdown(), self.wait(lambda: not _workers)))
        controller.show_conversation()
        out = io.StringIO()
        pipe = ConversationPipe(controller, out)
        lumen_connect.CONFIG.write_text('{}')
        pipe.dispatch(dict(method='submit', args=['Hallo Lumen', {}], id='ask'))
        self.wait(lambda: '/bridge/tasks' in self.paths())
        rows = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([row['error'] for row in rows if row.get('id') == 'ask'], [''])
        self.assertEqual((controller.execution, controller.error), ('server', ''))
        self.local.assert_not_called()

    def test_opening_the_search_or_the_bars_conversation_after_pairing_shows_the_server(self):
        import lumen_connect
        from search_controller import SearchController
        from topbar_conversation import ConversationPipe
        self.pairing(paired=False)
        with tempfile.TemporaryDirectory() as directory:
            for opening in (lambda controller, pipe: controller.activate_search(),
                            lambda controller, pipe: pipe.dispatch(dict(method='width', args=[600], id='open'))):
                lumen_connect.CONFIG.unlink(missing_ok=True)
                controller = SearchController(directory, applications=[])
                try:
                    pipe = ConversationPipe(controller, io.StringIO())
                    self.assertEqual(controller.execution, 'local')
                    lumen_connect.CONFIG.write_text('{}')
                    opening(controller, pipe)
                    self.assertEqual((controller.execution, pipe.snapshot()['paired']), ('server', True))
                finally:
                    controller.shutdown()

    def test_the_bars_saved_empty_conversation_from_before_the_pairing_does_not_hold_this_device(self):
        import lumen_connect
        from search_controller import SearchController
        self.pairing(paired=False)
        with tempfile.TemporaryDirectory() as directory:
            def start(saved=None):
                controller = SearchController(directory, applications=[])
                self.addCleanup(controller.shutdown)
                if saved: controller.restore_recovery(saved)
                else: controller.show_conversation()
                return controller
            saved = start().recovery_state()
            saved['chat'].pop('placed', None)  # as every version before wrote it
            lumen_connect.CONFIG.write_text('{}')
            bar = start(saved)
            self.assertEqual(bar.execution, 'server')
            # What she chose herself comes back with it.
            self.assertTrue(bar.backend.set_execution('local'))
            again = start(bar.recovery_state())
            again.backend.follow_pairing()
            self.assertEqual(again.execution, 'local')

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
