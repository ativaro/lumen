"""The memory search crate's own tests in the desktop gate: its golden outputs and the word search's floors
over the invented retrieval set (native/memory/tests). The server measures the same set with the model."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

CRATE = Path(__file__).resolve().parents[1] / 'native/memory'


class NativeMemoryTest(unittest.TestCase):
    def test_crate_tests_pass(self):
        if not shutil.which('cargo'):
            raise unittest.SkipTest('cargo is needed for the memory crate')
        with tempfile.TemporaryDirectory() as target:
            result = subprocess.run(['cargo', 'test', '--locked', '--offline', '--release'], cwd=CRATE,
                                    env=dict(os.environ, CARGO_TARGET_DIR=target), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout[-4000:] + result.stderr[-4000:])
        self.assertIn('word_search_meets_its_floors ... ok', result.stdout)


if __name__ == '__main__':
    unittest.main()
