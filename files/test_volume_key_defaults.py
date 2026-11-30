import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class NativeVolumeDefaultsTest(unittest.TestCase):
    def setUp(self):
        self.helper = Path(os.environ.get('LUMEN_BIN_DIR', '')) / 'lumen-notice-settings'
        if not self.helper.is_file():
            self.skipTest('lumen-notice-settings is not built')
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {**os.environ, 'HOME': str(root), 'QT_QPA_PLATFORM': 'offscreen',
                    'DBUS_SESSION_BUS_ADDRESS': 'unix:path=' + str(root / 'no-session')}
        for key in ('XDG_CONFIG_HOME', 'XDG_CONFIG_DIRS', 'XDG_DATA_HOME', 'XDG_DATA_DIRS', 'XDG_RUNTIME_DIR'):
            directory = root / key
            directory.mkdir(mode=0o700)
            self.env[key] = str(directory)

    def query(self, *args):
        output = subprocess.check_output([self.helper, *args], env=self.env, text=True, timeout=10)
        return json.loads(output)

    def test_without_plasma_schema_control_changes_reach_the_handler(self):
        controls = self.query('--volume-controls')['values']
        self.assertEqual(controls, dict(VolumeStep=5, RaiseMaximumVolume=False, AudioFeedback=True,
                                        VolumeOsd=True, MicrophoneSensitivityOsd=True, MuteOsd=True))
        self.assertEqual(self.query('--volume-controls', '{"PushToTalkOsd":[true,false]}'), {'error': 'invalid'})
        delta = {'VolumeStep': [5, 12], 'MicrophoneSensitivityOsd': [True, False]}
        updated = self.query('--volume-controls', json.dumps(delta))
        self.assertEqual(updated['values']['VolumeStep'], 12)
        handler = self.query('--volume-key-settings')
        self.assertEqual(handler, dict(step=12, maximum=100, feedback=True, osd=True, microphone_osd=False, mute_osd=True))

    def test_optional_schema_supplies_distro_defaults_to_editor_and_handler(self):
        schema = Path(self.env['XDG_DATA_DIRS']) / 'config.kcfg' / 'plasmapa.kcfg'
        schema.parent.mkdir()
        schema.write_text('<kcfg><group name="General"><entry name="VolumeStep"><default>11</default></entry>'
                          '<entry name="MuteOsd"><default>false</default></entry></group></kcfg>')
        values = self.query('--volume-controls')['values']
        self.assertEqual(values['VolumeStep'], 11)
        self.assertIs(values['MuteOsd'], False)
        self.assertEqual(self.query('--volume-key-settings')['step'], 11)

    def test_global_display_preference_overrides_only_the_indicators(self):
        config = Path(self.env['XDG_CONFIG_HOME']) / 'plasmarc'
        config.write_text('[OSD]\nEnabled=false\n')
        prefs = self.query('--volume-key-settings')
        self.assertTrue(prefs['feedback'])
        for key in ('osd', 'microphone_osd', 'mute_osd'):
            self.assertFalse(prefs[key], key)
        config.write_text('[OSD]\nEnabled=true\n')
        self.assertTrue(self.query('--volume-key-settings')['mute_osd'])
