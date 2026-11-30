"""Run the installed window-placement logic in Qt's JavaScript engine."""
import json
from pathlib import Path
import unittest

from PySide6.QtCore import QCoreApplication
from PySide6.QtQml import QJSEngine


SCRIPT = Path(__file__).resolve().parents[1] / 'data/kwin/scripts/lumen-window-placement/contents/code/main.js'
APP = 'org.example.Editor'


def display(name, serial='', model='Studio'):
    return dict(name=name, manufacturer='Example', model=model, serial=serial)


class WindowPlacementScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.engine = QJSEngine()
        self.evaluate("""
            var added, config, moves = [];
            var workspace = {
                screens: [],
                windowAdded: {connect(callback) { added = callback; }},
                sendClientToScreen(window, output) { moves.push(output.name); }
            };
            function readConfig(key, fallback) {
                return key === 'Placements' ? config : fallback;
            }
        """)
        self.evaluate(SCRIPT.read_text())
        self.assertEqual(self.evaluate('moves.length'), 0)

    def evaluate(self, program):
        result = self.engine.evaluate(program)
        self.assertFalse(result.isError(), result.toString())
        return result.toVariant()

    def opened(self, target, screens, *, current=None, raw=None, **properties):
        rows = [{'app': APP, 'output': target}]
        window = dict(resourceClass=APP, normalWindow=True, moveableAcrossScreens=True)
        window.update(properties)
        screens = [dict(name=s['name'], manufacturer=s['manufacturer'], model=s['model'],
                        serialNumber=s['serial']) for s in screens]
        # Use the compositor's actual object as the current output, including for no-op checks.
        return self.evaluate(f"""
            config = {json.dumps(raw if raw is not None else json.dumps(rows))};
            workspace.screens = {json.dumps(screens)};
            moves = [];
            added(Object.assign({json.dumps(window)}, {{
                output: workspace.screens.find(screen => screen.name === {json.dumps(current)})
            }}));
            moves;
        """)

    def test_serial_follows_monitor_across_ports_but_requires_a_unique_device(self):
        target = display('DP-1', 'screen-a')
        moved = display('DP-2', 'screen-a')
        another = display('DP-1', 'screen-b')
        self.assertEqual(self.opened(target, [another, moved]), ['DP-2'])
        self.assertEqual(self.opened(target, [moved, another], current='DP-2'), [])
        self.assertEqual(self.opened(target, [another]), [])
        self.assertEqual(self.opened(target, [moved, target]), [])
        self.assertEqual(self.opened(target, [display('DP-2', 'screen-a', 'Different')]), [])

    def test_no_serial_means_an_exact_connector_match_after_hotplug(self):
        first, target = display('Virtual-0'), display('Virtual-1')
        self.assertEqual(self.opened(target, [first]), [])
        self.assertEqual(self.opened(target, [target, first]), ['Virtual-1'])
        self.assertEqual(self.opened(target, [display('Virtual-1', 'new-screen')]), [])
        self.assertEqual(self.opened(target, [display('Virtual-1', model='Different')]), [])

    def test_only_new_moveable_normal_windows_of_the_exact_app_are_placed(self):
        target = display('DP-2')
        for properties in (dict(resourceClass=APP.lower()), dict(resourceClass=APP + '.viewer'),
                           dict(dialog=True), dict(transient=True), dict(specialWindow=True),
                           dict(normalWindow=False), dict(moveableAcrossScreens=False)):
            with self.subTest(properties=properties):
                self.assertEqual(self.opened(target, [target], **properties), [])

    def test_missing_malformed_or_ambiguous_configuration_has_no_effect(self):
        target = display('DP-2')
        row = dict(app=APP, output=target)
        for raw in ('[]', '{', '{}', json.dumps([row, row]), json.dumps([dict(app=APP)])):
            with self.subTest(raw=raw):
                self.assertEqual(self.opened(target, [target], raw=raw), [])
        self.assertEqual(self.opened(target, [target]), ['DP-2'])
        self.assertEqual(self.opened(target, [target], raw='[]'), [])
