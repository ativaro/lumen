"""Pack a local Files selection and publish the finished ZIP without replacing files."""
import errno
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QProgressDialog

from drive_local import directory, move
from files_archive import archive_command
from lumen_file_picker import choose_local_path
from lumen_i18n import tr
from lumen_jobs import Job
from online_accounts import mount_root


def remote_roots(window):
    return tuple(str(p).rstrip('/') for p in
                 (*window.network.mounts, window.cloud.legacy.paths.mount, mount_root()))


def local_path(path, roots):
    if not os.path.isabs(path):
        return False
    path = os.path.normpath(path)
    return not any(path == root or path.startswith(root + '/') for root in roots)


def create_zip(job, sources, target, roots):
    job.check()
    target = Path(target)
    if not target.is_absolute() or not target.name or not sources:
        raise ValueError(tr('Wähle lokale Dateien oder Ordner und einen ZIP-Dateinamen.'))
    parent = target.parent.resolve(strict=True)
    if not local_path(str(parent / target.name), roots):
        raise ValueError(tr('Wähle einen lokalen Speicherort für das ZIP-Archiv.'))
    for path in sources:
        job.check()
        path = Path(path)
        if not path.is_absolute() or not local_path(str(path.parent.resolve(strict=True) / path.name), roots):
            raise ValueError(tr('Nur lokale Dateien und Ordner können hier gepackt werden.'))
        if parent.is_relative_to(path.resolve(strict=True)):
            raise ValueError(tr('Wähle einen Zielordner außerhalb der ausgewählten Ordner.'))
    info = parent.stat()
    location = {'path': str(parent), 'identity': [info.st_dev, info.st_ino], 'native_names': True}
    with directory(location) as parent_fd, TemporaryDirectory(
            prefix='.lumen-zip-', dir=f'/proc/self/fd/{parent_fd}') as folder:
        # Cleanup stays anchored to our directory even if its parent is moved.
        staged = parent / Path(folder).name / 'archive.zip'
        try:
            archive_command(job, ['create', str(staged), *sources], 600)
        except ValueError as error:
            raise ValueError(zip_error(str(error))) from error
        max_name = os.fpathconf(parent_fd, 'PC_NAME_MAX')
        for number in range(1, 10001):
            job.check()
            name = target.name
            if number > 1:
                suffix = f' ({number}){target.suffix}'
                stem = target.stem
                while stem and max_name > 0 and len(os.fsencode(stem + suffix)) > max_name:
                    stem = stem[:-1]
                name = stem + suffix
            try:
                move(location, staged.relative_to(parent), name)
                return str(parent / name)
            except FileExistsError:
                continue
            except ValueError as error:
                raise ValueError(tr('Der Zielordner wurde beim Packen ersetzt. Wähle ihn erneut.')) from error
    raise ValueError(tr('Kein freier Zielname gefunden.'))


def zip_error(detail):
    if detail == tr('Die Verarbeitung hat zu lange gedauert.'):
        return detail
    messages = {
        '[zip-special]': 'Die Auswahl enthält eine symbolische Verknüpfung oder eine Spezialdatei.',
        '[zip-duplicate]': 'Die Auswahl enthält mehrere Einträge mit demselben Namen.',
        '[zip-overlap]': 'Ein ausgewählter Ordner enthält einen weiteren ausgewählten Eintrag.',
        '[zip-destination]': 'Wähle einen Zielordner außerhalb der ausgewählten Ordner.',
        '[zip-name]': 'Ein Dateiname oder Pfad lässt sich nicht in diesem ZIP-Archiv speichern.',
        '[zip-limit]': 'Die Auswahl überschreitet eine Größen-, Anzahl- oder Pfadgrenze des ZIP-Archivs.',
        '[zip-changed]': 'Die Auswahl hat sich beim Packen geändert. Starte das Packen erneut.',
        '[zip-io]': 'Eine Quelle konnte nicht gelesen oder das ZIP-Archiv nicht geschrieben werden.',
    }
    code = detail.removeprefix('prlimit: ').partition(' ')[0]
    if code in messages:
        return tr(messages[code])
    return tr('Das ZIP-Archiv konnte nicht erstellt werden.')


def start_zip(window, selection):
    if window.file_job:
        window.error(tr('Bitte den laufenden Dateivorgang abwarten.'))
        return
    sources = tuple(str(p) for p in selection)
    roots = remote_roots(window)
    if not sources or not all(local_path(p, roots) for p in sources):
        return
    first = Path(sources[0])
    name = first.name + '.zip' if len(sources) == 1 else tr('Archiv.zip')
    chosen = choose_local_path(window, tr('ZIP-Archiv erstellen'), str(first.parent / name),
                               tr('ZIP-Archive (*.zip)'), mode='save', default_suffix='zip',
                               confirm_overwrite=False)
    if not chosen:
        return
    if window.file_job:
        window.error(tr('Bitte den laufenden Dateivorgang abwarten.'))
        return
    requested = Path(chosen if chosen.lower().endswith('.zip') else chosen + '.zip')
    def pack(job):
        try:
            return create_zip(job, sources, requested, roots)
        except OSError as error:
            if error.errno == errno.ENOSPC:
                raise ValueError(tr('Am Ziel ist nicht genügend Speicherplatz für das ZIP-Archiv frei.')) from error
            if isinstance(error, PermissionError):
                raise ValueError(tr('Kein Zugriff auf die Auswahl oder den Zielordner.')) from error
            if isinstance(error, FileNotFoundError):
                raise ValueError(tr('Eine Quelle oder der Zielordner ist nicht mehr verfügbar.')) from error
            raise

    progress = QProgressDialog(tr('ZIP-Archiv wird erstellt …'), tr('Abbrechen'), 0, 0, window)
    progress.setObjectName('zipCreateProgress')
    progress.setWindowTitle(tr('ZIP-Archiv erstellen'))
    progress.setWindowModality(Qt.NonModal)
    progress.setAutoClose(False)
    job = Job(pack, window)
    window.file_job = job
    outcome = {}
    job.result.connect(lambda path: outcome.update(path=Path(path)))
    job.failed.connect(lambda detail: outcome.update(error=detail))
    progress.canceled.connect(job.cancelled.set)

    def finish():
        window.file_job = None
        progress.hide()
        progress.deleteLater()
        job.deleteLater()
        if 'path' in outcome:
            saved = outcome['path']
            if saved.name == requested.name:
                text = tr('ZIP-Archiv erstellt: {0}', str(saved))
            else:
                text = tr('Der Name war bereits vergeben. ZIP-Archiv erstellt: {0}', str(saved))
            window.activity.setText(text)
        elif job.cancelled.is_set():
            window.activity.setText(tr('Packen abgebrochen.'))
        else:
            window.error(outcome.get('error') or tr('Das ZIP-Archiv konnte nicht erstellt werden.'))

    job.finished.connect(finish)
    progress.show()
    job.start()
