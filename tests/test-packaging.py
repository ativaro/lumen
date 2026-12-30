#!/usr/bin/python3
"""Synthetic source and packaging checks; never installs into the host profile."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('source_identity', REPO/'packaging/source-identity.py')
identity = importlib.util.module_from_spec(spec); spec.loader.exec_module(identity)


class PackagingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='lumen-package-')
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)/'source'; self.repo.mkdir()
        self.env = patch.dict(os.environ, {}, clear=True); self.env.start(); self.addCleanup(self.env.stop)
        os.environ['PATH'] = '/usr/bin:/bin'
        os.environ['HOME'] = self.temp.name

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True, stderr=subprocess.DEVNULL).strip()

    def initialize(self):
        for name in ('packaging/source-identity.py', 'packaging/arch/PKGBUILD', 'packaging/arch/build-package.sh', '.gitignore'):
            target = self.repo/name; target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO/name, target)
        self.git('init', '-b', 'main')
        self.git('remote', 'add', 'origin', 'https://forgejo.example.invalid/tester/lumen.git')
        self.git('add', '.')
        self.git('-c', 'user.name=Synthetic', '-c', 'user.email=synthetic@example.invalid', 'commit', '-m', 'fixture')

    def test_source_identity_survives_archive_and_omits_credentials(self):
        self.initialize()
        self.git('remote', 'set-url', 'origin', 'https://synthetic:credential@forgejo.example.invalid/tester/lumen.git?token=private#private')
        result = identity.identity(self.repo)
        self.assertEqual(result['source_url'], 'https://forgejo.example.invalid/tester/lumen.git')
        self.assertEqual(result['revision'], self.git('rev-parse', 'HEAD'))
        extracted = Path(self.temp.name)/'extracted'; extracted.mkdir()
        (extracted/'source.json').write_text(json.dumps(result))
        self.assertEqual(identity.identity(extracted), result)
        os.environ['LUMEN_SOURCE_URL'] = 'https://forgejo.example/owner/lumen.git'
        self.assertEqual(identity.identity(extracted)['source_url'], os.environ['LUMEN_SOURCE_URL'])

    def test_missing_or_unsafe_source_fails_before_install(self):
        with self.assertRaises(ValueError): identity.identity(self.repo)
        for remote in ('http://example.invalid/repo.git', 'https://example.invalid/repo', 'https://example.invalid:bad/repo.git'):
            (self.repo/'source.json').write_text(json.dumps(dict(revision='a'*40, source_url=remote, source_date_epoch=1)))
            with self.assertRaises(ValueError): identity.identity(self.repo)

    def test_wrong_revision_cannot_label_another_commit(self):
        self.initialize()
        os.environ['LUMEN_SOURCE_REVISION'] = 'a'*40
        with self.assertRaisesRegex(ValueError, 'Quellrevision stimmt nicht'): identity.identity(self.repo)

    def test_archive_is_repeatable_checksums_and_refuses_dirty_source(self):
        self.initialize()
        command = ['bash', str(self.repo/'packaging/arch/build-package.sh'), '--source-only']
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        archive = self.repo/'packaging/arch/lumen-1.2.0.tar.gz'; first = archive.read_bytes()
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        self.assertEqual(first, archive.read_bytes())
        subprocess.run(['sha256sum', '-c', archive.name+'.sha256'], cwd=archive.parent, check=True, stdout=subprocess.DEVNULL)
        with tarfile.open(archive) as bundle:
            data = json.load(bundle.extractfile('lumen-1.2.0/source.json'))
        self.assertEqual(data['revision'], self.git('rev-parse', 'HEAD'))
        self.assertEqual(data['source_url'], 'https://forgejo.example.invalid/tester/lumen.git')
        (self.repo/'uncommitted.py').write_text('new source')
        failed = subprocess.run(command, capture_output=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(first, archive.read_bytes())

    def test_the_font_for_pdfs_without_their_own_is_installed_with_lumen(self):
        for name in ('packaging/arch/PKGBUILD', 'packaging/arch/native-build-deps.sh'):
            recipe = (REPO/name).read_text()
            required = re.search(r'^(?:depends|native_packages)=\((.*?)\)$', recipe, re.M | re.S)[1]
            self.assertRegex(required, r"(^|[\s'])ttf-liberation([\s']|$)", name)
            self.assertNotIn('ttf-liberation:', recipe, name + ' lists it as optional')

    def test_the_engine_of_the_server_apps_is_installed_with_lumen(self):
        """Notes, Inbox, Code and the other server apps are pages: without Qt WebEngine their windows stay empty."""
        shared = 'packaging/arch/native-build-deps.sh'  # where one list serves both user installers
        installers = (shared,) if (REPO/shared).exists() else ('install.sh', 'bootstrap.sh')
        for name in ('packaging/arch/PKGBUILD', *installers):
            recipe = (REPO/name).read_text()
            required = re.search(r'^\s*(?:local )?(?:depends|native_packages|packages)=\((.*?)\)$', recipe, re.M | re.S)[1]
            self.assertRegex(required, r"(^|[\s'])qt6-webengine([\s']|$)", name)
            self.assertNotIn('qt6-webengine:', recipe, name + ' lists it as optional')

    def test_the_documented_package_command_installs_what_the_package_needs(self):
        """build-package.sh stops at the first missing dependency; the command before it has to bring them all."""
        recipe = (REPO/'packaging/arch/PKGBUILD').read_text()
        def array(name):
            return {entry.split('>=')[0] for entry in re.findall(r"'([^']+)'", re.search(rf'^{name}=\((.*?)\)$', recipe, re.M)[1])}
        guide = (REPO/'INSTALL.md').read_text().split('## Install the package', 1)[-1]
        command = re.search(r'sudo pacman -S --needed((?:.*\\\n)*.*)', guide)[1]
        named = {word.strip("'").split('>=')[0] for word in command.split() if word != '\\'}
        if 'pyside6' not in named: return  # the public guide leaves the dependencies to build-package.sh
        # bash comes with every system, python3 is the package python.
        self.assertEqual(sorted((array('depends') | array('makedepends')) - named - {'bash', 'python3'}), [])

    def test_every_file_the_program_names_is_installed(self):
        """A folder or data file the program refers to is in the package and in both per-user installers."""
        files = REPO/'files'
        sources = [p.read_text() for p in files.rglob('*') if p.suffix in ('.py', '.qml', '.qss')
                   and not p.name.startswith('test_') and 'fixtures' not in p.parts]
        def named(name):
            return any(re.search(rf'''["'/]{re.escape(name)}["'/]''', text) for text in sources)
        folders = [p.name for p in files.iterdir() if p.is_dir() and p.name not in ('fixtures', '__pycache__') and named(p.name)]
        self.assertIn('window-controls', folders)
        for name, list_of_folders in (('packaging/arch/PKGBUILD', r'for asset in ([\w -]+); do'),
                                      ('install.sh', r'for asset in ([\w -]+); do'),
                                      ('install-tools.py', r'for directory in \(([^)]*)\):')):
            installed = re.findall(r'[\w-]+', re.search(list_of_folders, (REPO/name).read_text())[1])
            self.assertEqual(sorted(set(folders) - set(installed)), [], name)
        for path in files.iterdir():  # Single files are installed by their kind.
            if path.is_file() and path.suffix not in ('.py', '.qss', '.svg', '.md', '.sh') and path.name != 'google-drive-client.json':
                self.assertFalse(named(path.name), path.name + ' is named but not installed')

    def test_every_vendored_file_is_committed(self):
        """A clean checkout builds offline: cargo checks every file a vendored crate's checksum lists."""
        tracked = set(subprocess.check_output(['git', '-C', str(REPO), 'ls-files', 'native'], text=True).splitlines())
        listed = [str(checksum.parent.relative_to(REPO)/name) for checksum in REPO.glob('native/*/vendor/*/.cargo-checksum.json')
                  for name in json.loads(checksum.read_text())['files']]
        self.assertGreater(len(listed), 1000)
        self.assertEqual([name for name in listed if name not in tracked], [])


if __name__ == '__main__': unittest.main()
