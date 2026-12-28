"""Checked-revision updates using Lumen's existing installers; no work on import."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from lumen_i18n import language, tr, worker_environment

REMOTE = 'https://github.com/ativaro/lumen.git'
SYSTEM_ROOT = Path('/usr/share/lumen')


def data_root():
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')/'lumen'


def state_root():
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home()/'.local/state')/'lumen/updater'


def source_root():
    channel = hashlib.sha256(source_url().encode()).hexdigest()
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home()/'.cache')/'lumen/updater/sources'/channel


def read_json(path):
    try:
        value = json.loads(Path(path).read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError): return {}


def save_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        stage = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False); stream.flush(); os.fsync(stream.fileno())
            os.replace(stage, path)
        finally: stage.unlink(missing_ok=True)


def report(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def missing_build_packages(output):
    # The package builder reports pacman -T's structured list on its own line.
    # Keep paths and arbitrary compiler output out of the copyable command.
    output.seek(max(0, output.seek(0, os.SEEK_END) - 32768))
    for line in output.read().splitlines():
        if line.startswith(b'Missing dependencies: '):
            packages = line.removeprefix(b'Missing dependencies: ').split()
            if all(re.fullmatch(rb'[a-z0-9@_+][a-z0-9@._+-]*(?:[<>=]+[A-Za-z0-9:._+~-]+)?', p) for p in packages):
                return list(dict.fromkeys(p.decode('ascii') for p in packages))
    return []


def failure_hint(output):
    # Only return authored messages. Compiler and package output can contain
    # account names, URLs with credentials or a user's filesystem paths.
    output.seek(max(0, output.seek(0, os.SEEK_END) - 32768))
    tail = output.read().lower()
    for patterns, hint in (
        ((b'could not resolve host', b'failed to connect to', b'network is unreachable'),
         'Die Update-Quelle ist nicht erreichbar. Prüfe die Netzwerkverbindung.'),
        ((b'repository not found', b'does not appear to be a git repository', b'authentication failed',
          b'terminal prompts disabled', b'could not read from remote repository'),
         'Die Update-Quelle wurde nicht gefunden oder der Git-Zugriff fehlt. Prüfe die gespeicherte Quelle.'),
        ((b'an installation is already running', 'eine installation läuft bereits'.encode()),
         'Eine andere Installation läuft. Warte, bis sie fertig ist.'),
        ((b'no space left on device', b'kein speicherplatz mehr'), 'Der Speicherplatz reicht nicht aus.'),
        ((b'unable to lock database', b'could not lock database', b'datenbank konnte nicht gesperrt werden'),
         'Die Paketverwaltung ist belegt. Warte auf das Ende des anderen Paketvorgangs.'),
        ((b'missing build tool:', b'bauwerkzeug fehlt:', b'missing dependencies:', b'fehlende abh'),
         'Es fehlen Abhängigkeiten für die Installation.'),
        ((b'lumen requires pyside6', b'pyside6 mit qtquick', b'required: pyside6',
          b"no module named 'pyside6'"), 'Die Python- oder Qt-Laufzeit von Lumen ist unvollständig.'),
        ((b'cmake error',), 'CMake konnte die nativen Komponenten nicht bauen.'),
        ((b'error: could not compile', b'failed to get `', b'failed to verify the checksum'),
         'Cargo konnte die Rust-Komponenten nicht bauen.'),
    ):
        if any(pattern in tail for pattern in patterns):
            return tr(hint)
    return ''


def run(args, *, cwd=None, timeout=None, env=None, step=None):
    environment = worker_environment(GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='/bin/false', SSH_ASKPASS='/bin/false')
    if env: environment.update(env)
    title = step or 'Git'
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        try:
            result = subprocess.run(args, cwd=cwd, env=environment, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=errors, timeout=timeout)
        except FileNotFoundError as error:
            raise RuntimeError(tr('{0} konnte nicht gestartet werden. Programm oder Verzeichnis fehlt.', title)) from error
        except PermissionError as error:
            raise RuntimeError(tr('Für den Schritt „{0}“ fehlt die Berechtigung.', title)) from error
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(tr('Zeitüberschreitung beim Schritt „{0}“.', title)) from error
        if result.returncode:
            packages = missing_build_packages(errors) if result.returncode == 8 else []
            if packages:
                names = dict.fromkeys(re.split(r'[<>=]', package, maxsplit=1)[0] for package in packages)
                raise RuntimeError(tr('Für den Schritt „{0}“ fehlen Pakete (Code {1}): {2}. Installiere sie und prüfe erneut.\n{3}',
                                      title, result.returncode, ', '.join(packages),
                                      'sudo pacman -S --needed -- ' + ' '.join(names)))
            message = tr('Schritt „{0}“ fehlgeschlagen (Code {1}).', title, result.returncode)
            hint = failure_hint(errors) or failure_hint(output)
            raise RuntimeError(' '.join(filter(None, (message, hint))))
        output.seek(0); return output.read(262144).decode(errors='replace').strip()


def installed_version():
    """The package version of what is installed here, from the record the installers write; '' for a bare checkout."""
    versions = (read_json(root/'install.json').get('version') for root in installations())
    return ', '.join(dict.fromkeys(v for v in versions if isinstance(v, str)))


def installations():
    roots = [data_root(), SYSTEM_ROOT]
    own = Path(__file__).resolve().parent.parent
    if (own/'install.json').is_file() and own not in roots: roots.append(own)
    return [p for p in roots if (p/'files/app.py').is_file()]


def source_url():
    sources = set()
    for root in installations():
        value = read_json(root/'install.json').get('source_url')
        if value is None:
            sources.add(REMOTE)
            continue
        if not isinstance(value, str): raise ValueError(tr('Ungültige Lumen-Update-Quelle.'))
        try:
            url = urlsplit(value)
            valid = (url.scheme == 'https' and url.hostname and not url.username and
                     not url.password and not url.query and not url.fragment and
                     url.path.endswith('.git') and not any(c.isspace() for c in value))
            url.port
        except ValueError:
            valid = False
        if not valid: raise ValueError(tr('Ungültige Lumen-Update-Quelle.'))
        sources.add(value)
    if len(sources) > 1:
        raise ValueError(tr('Die installierten Lumen-Versionen stammen aus verschiedenen Quellen. Bitte getrennt aktualisieren.'))
    return next(iter(sources), REMOTE)


def clone_source(source, remote):
    with tempfile.TemporaryDirectory(dir=source.parent) as tmp:
        staged = Path(tmp)/'source'
        run(['git', 'clone', '--depth=50', '--single-branch', '--branch', 'main', remote, str(staged)],
            timeout=180, env={'LC_ALL': 'C'}, step=tr('Update-Quelle laden'))
        revision = run(['git', 'rev-parse', 'HEAD'], cwd=staged)
        if not re.fullmatch(r'[a-f0-9]{40}', revision):
            raise ValueError(tr('Ungültige Update-Version.'))
        run(['git', 'checkout', '--detach', revision], cwd=staged)
        if os.path.lexists(source):
            # A damaged index no longer tells us which files someone edited.
            # Keep the old copy alongside the cache, even after a successful retry.
            backup = Path(tempfile.mkdtemp(prefix=source.name + '-', dir=source.parent))/'source'
            source.rename(backup)
            try:
                staged.rename(source)
            except OSError:
                backup.rename(source)
                raise
            report(message=tr('Die Update-Kopie wurde neu geladen. Die vorherige Kopie liegt in {0}.', backup))
        else:
            staged.rename(source)
        return revision


def refresh_source(source, remote):
    if run(['git', 'rev-parse', '--show-toplevel'], cwd=source) != str(source.resolve()):
        raise RuntimeError(tr('Der lokale Update-Ordner konnte nicht vorbereitet werden.'))
    if run(['git','remote','get-url','origin'], cwd=source) != remote:
        raise ValueError(tr('Der Update-Ordner {0} gehört zu einer anderen Quelle. Bitte den vorhandenen Update-Ordner sichern und entfernen.', source))
    run(['git', 'rev-parse', '--verify', 'HEAD^{commit}'], cwd=source)
    if run(['git','status','--porcelain','--untracked-files=no'], cwd=source):
        raise ValueError(tr('Der Update-Ordner {0} enthält eigene Änderungen. Verschiebe den Ordner an einen sicheren Ort und prüfe erneut.', source))
    try:
        run(['git','fetch','--no-tags','origin','main'], cwd=source, timeout=180, env={'LC_ALL': 'C'}, step=tr('Update-Quelle laden'))
    except RuntimeError as error:
        # A network failure alone does not warrant replacing a healthy cache.
        run(['git', 'fsck', '--connectivity-only', '--no-dangling'], cwd=source)
        raise ValueError(tr('Update-Quelle prüfen. {0}', str(error))) from error
    revision = run(['git','rev-parse','FETCH_HEAD'], cwd=source)
    if not re.fullmatch(r'[a-f0-9]{40}', revision): raise ValueError(tr('Ungültige Update-Version.'))
    clean = ['git','clean','-ffd']
    run(clean, cwd=source)
    run(['git','checkout','--detach', revision], cwd=source)
    run(clean, cwd=source)
    return revision


def prepare_source():
    remote = source_url()
    source = source_root()
    try:
        source.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        gitdir = source/'.git'
        if not source.is_symlink() and not gitdir.is_symlink() and (gitdir/'index').is_file():
            try:
                return refresh_source(source, remote)
            except RuntimeError:
                pass  # Unreadable Git metadata. Stage a fresh clone before moving the old one.
        return clone_source(source, remote)
    except RuntimeError as error:
        raise RuntimeError(tr('Update-Quelle prüfen. {0}', str(error))) from error
    except OSError as error:
        raise RuntimeError(tr('Der lokale Update-Ordner konnte nicht vorbereitet werden.')) from error


def component_definitions():
    root = data_root(); speech = root/'speech'
    return [
        ('qt', tr('Lumen-Oberfläche'), tr('Gemeinsame Qt-Laufzeit'), (root/'qt6-env/bin/python').is_file(), ['bin/lumen-python']),
        ('engine', tr('KI-Engine'), tr('Die für Lumen geprüfte OpenCode-Version'),
         bool(shutil.which('opencode') or (Path.home()/'.opencode/bin/opencode').is_file() or list((root/'engine').glob('*/opencode'))), ['files/lumen_setup.py','files/assistant_backend.py',
         'native/service/src/engine.rs']),  # the service pins the engine; a new pin has to mark this row
        ('dictation', tr('Diktieren'), tr('Spracherkennung und Sprechpausen'), bool(list(speech.glob('whisper-*'))), ['files/lumen_setup.py']),
        ('dictation-quality', tr('Genauere Spracherkennung'), tr('Bereits installiertes großes Sprachmodell'), bool(list(speech.glob('ggml-large*'))), ['files/lumen_setup.py']),
        ('voice', tr('Sprachausgabe'), tr('Lokale Piper-Stimme'), (speech/'piper-env/bin/python').is_file(), ['files/lumen_setup.py']),
        ('voice-multilingual', tr('Mehrsprachige Stimme'), tr('Lokale Qwen-Laufzeit und Modell'), (speech/'qwen-env/bin/python').is_file(), ['files/lumen_setup.py','files/speech_model.py']),
        ('image-search', tr('Bildsuche'), tr('Lokale Motivsuche und Modelle'), (root/'vision/env-v1/bin/python').is_file(), ['files/lumen_setup.py','files/photo_tools.py']),
    ]


def fingerprint(source, paths):
    # installer-file granularity can recheck an unchanged dependency;
    # split the installer modules if this becomes a measurable update cost.
    digest = hashlib.sha256()
    for rel in paths:
        path = source/rel
        files = [path] if path.is_file() else [source/p for p in run(['git','ls-files',rel], cwd=source).splitlines()]
        for file in files:
            digest.update(str(file.relative_to(source)).encode()); digest.update(file.read_bytes())
    return digest.hexdigest()


def check():
    report(message=tr('Nach Lumen-Updates suchen …'))
    revision = prepare_source(); source = source_root()
    saved = read_json(state_root()/'components.json')
    roots = installations()
    bundle_current = bool(roots) and all(read_json(p/'install.json').get('revision') == revision for p in roots)
    rows = [dict(id='lumen', title=tr('Lumen und alle Apps'), detail=tr('Files, Suche, Panels, Themes und Integrationen'),
                 pending=not bundle_current, fingerprint=revision, optional=False)]
    for key, title, detail, installed, paths in component_definitions():
        repair = False
        if key == 'engine':
            from lumen_service import engine_package
            repair = engine_package()['repair']
        if not installed and not repair: continue
        stamp = fingerprint(source, paths)
        rows.append(dict(id=key, title=title, detail=detail, pending=repair or saved.get(key)!=stamp,
                         fingerprint=stamp, optional=False))
    if shutil.which('pacman'):
        rows.append(dict(id='system', title=tr('Linux-System'), detail=tr('Alle Systempakete über die Paketverwaltung'), pending=True, optional=True))
    if shutil.which('flatpak'):
        rows.append(dict(id='flatpak', title=tr('Flatpak-Apps'), detail=tr('Installierte Apps und Laufzeiten'), pending=True, optional=True))
    release = read_json(source/'packaging/desktop-release.json')  # of the checked revision, as checked out
    # The release text comes as pairs: German, then English.
    notes = '\n\n'.join((release.get('changes') or [])[1 if language() == 'en' else 0::2])
    plan = dict(revision=revision, source_url=source_url(), rows=rows, notes=notes, version=release.get('version'))
    save_json(state_root()/'plan.json', plan); report(plan=plan)
    return plan


def install_bundle(source, revision):
    roots = installations()
    if not roots: roots = [data_root()]
    if any((root/'files/server_notes_app.py').is_file() for root in roots):
        required = ('files/server_notes_app.py','files/server_app_session.py','files/server_app_window.py','files/tools_app.py')
        if any(not (source/name).is_file() for name in required) or (source/'files/tools_inbox.py').exists():
            raise ValueError(tr('Dieses Update würde die Server-Apps Inbox oder Notes durch ältere Desktop-Apps ersetzen.'))
    if any((root/'files/topbar_data.py').is_file() for root in roots):
        required = ('files/topbar_data.py','files/topbar_activity.py','files/topbar_system.py',
                    'files/topbar_context.py','files/topbar_conversation.py','native/topbar/CMakeLists.txt','bin/lumen-panel')
        if any(not (source/name).is_file() for name in required):
            raise ValueError(tr('Dieses Update enthält keine passende Lumen-Topbar. Die Installation bleibt unverändert.'))
        help_text = run([str(source/'bin/lumen-panel'),'--help'], cwd=source, timeout=15,
                        step=tr('Topbar prüfen'))
        if any(flag not in help_text for flag in ('--bar-snapshot','--system-topic','--conversation','--topbar-note')):
            raise ValueError(tr('Der Topbar-Helfer dieses Updates ist unvollständig. Die Installation bleibt unverändert.'))
    # Update every installed runtime; a newer user launcher must not mask an old
    # system copy. Existing installers preserve data and desktop preferences.
    if SYSTEM_ROOT in roots:
        run(['bash',str(source/'packaging/arch/build-package.sh')], cwd=source, step=tr('Systempaket bauen'))
        packages = [Path(p) for p in run(['makepkg','--packagelist'], cwd=source/'packaging/arch',
                                         env={'LOCALSRC':'1'}, step=tr('Systempaket ermitteln')).splitlines()]
        if len(packages)!=1: raise ValueError(tr('Das Update-Paket konnte nicht eindeutig bestimmt werden.'))
        run(['pkexec','pacman','-U','--noconfirm',str(packages[0])], step=tr('Systempaket installieren'))
        # Execute the new helper, even while this updater still runs the old code.
        run([str(source/'bin/lumen-desktop-setup'),'--refresh-decoration'], cwd=source, step=tr('Fensterdekoration aktualisieren'))
    for root in roots:
        if root == SYSTEM_ROOT: continue
        run(['bash',str(source/'install.sh'),'--no-mcp'], cwd=source, step=tr('Benutzerinstallation'),
            env={'PREFIX':str(root), 'LUMEN_SOURCE_REVISION':revision, 'LUMEN_SOURCE_URL':source_url()})


def apply(revision, selected):
    plan = read_json(state_root()/'plan.json'); source = source_root()
    if (not re.fullmatch(r'[a-f0-9]{40}', revision) or plan.get('revision')!=revision or
            plan.get('source_url') != source_url() or
            run(['git','remote','get-url','origin'], cwd=source) != plan.get('source_url') or
            run(['git','rev-parse','HEAD'], cwd=source)!=revision or
            run(['git','status','--porcelain'], cwd=source)):
        raise ValueError(tr('Die Update-Auswahl ist veraltet. Bitte erneut prüfen.'))
    rows = {row['id']:row for row in plan['rows']}
    if not selected:  # ordered from the server: Lumen, and the engine it cannot answer without when it pins a new one
        selected = ['lumen', 'engine'] if rows.get('engine', {}).get('pending') else ['lumen']
    if not set(selected)<=rows.keys(): raise ValueError(tr('Keine gültigen Updates ausgewählt.'))
    if rows['lumen']['pending'] and 'lumen' not in selected and any(not rows[key]['optional'] for key in selected):
        raise ValueError(tr('Bitte Lumen zusammen mit seinen Komponenten aktualisieren.'))
    saved = read_json(state_root()/'components.json'); failures = []
    from PySide6.QtCore import QSettings
    model = QSettings('Lumen','Assistant').value('speechModel','')
    python = str(source/'bin/lumen-python')
    ordered = [key for key in ['system', *rows, 'flatpak'] if key in selected]
    ordered = list(dict.fromkeys(ordered))
    for index, key in enumerate(ordered):
        report(component=key, state='running', message=tr('{0} wird aktualisiert …', rows[key]['title']), progress=int(index*100/len(ordered)))
        try:
            if key == 'lumen': install_bundle(source, revision)
            elif key == 'system': run(['pkexec','pacman','-Syu','--ignore','lumen','--noconfirm'], step='pacman')
            elif key == 'flatpak': run(['flatpak','update','--noninteractive','--assumeyes'], step='Flatpak')
            elif key == 'qt': run([python,'--install-runtime'], step=tr('Qt-Laufzeit installieren'))
            else:
                arguments = [python,str(source/'files/lumen_setup.py'),key]
                if key in ('dictation','voice') and model and Path(model).is_file(): arguments += ['--existing-model',model]
                run(arguments, step=rows[key]['title'])
            if 'fingerprint' in rows[key]:
                saved[key] = rows[key]['fingerprint']; save_json(state_root()/'components.json',saved)
            report(component=key, state='done', message=tr('{0} ist aktualisiert.',rows[key]['title']))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            message = tr('Update für „{0}“ fehlgeschlagen.', rows[key]['title']) + ' ' + str(error)
            failures.append(message)
            report(component=key, state='failed', message=message)
            if key == 'lumen': break  # Dependency revisions must not outrun the apps.
    report(finished=True, success=not failures, progress=100,
           message=tr('Aktualisiert. Geöffnete Apps übernehmen Änderungen beim nächsten Start; Panels bei der nächsten Anmeldung.') if not failures else
                   failures[0])
    from lumen_notifications import announce
    announce('Lumen Updater',revision,tr('Aktualisierung abgeschlossen') if not failures else tr('Aktualisierung braucht deine Aufmerksamkeit'),
             body=failures[0] if failures else '', target='app:updater',attention=bool(failures),revision=time.time_ns())
    return not failures


def main():
    import argparse
    from PySide6.QtCore import QCoreApplication, QLockFile
    app = QCoreApplication(sys.argv)
    parser=argparse.ArgumentParser(); parser.add_argument('action',choices=['check','apply'])
    parser.add_argument('--revision',default=''); parser.add_argument('--components',nargs='*',default=[])
    args=parser.parse_args()
    state_root().mkdir(parents=True,exist_ok=True,mode=0o700)
    lock=QLockFile(str(state_root()/'worker.lock')); lock.setStaleLockTime(0)
    if not lock.tryLock(0): report(error=tr('Eine Update-Prüfung oder Installation läuft bereits.')); return 1
    try:
        if args.action=='check': check(); return 0
        return 0 if apply(args.revision,args.components) else 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        report(error=str(error)); return 1
    finally: lock.unlock()


if __name__=='__main__': raise SystemExit(main())
