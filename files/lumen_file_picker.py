"""Select a local path in a parented Lumen Files widget."""
import ctypes
import os
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QDialog, QFileDialog
from shiboken6 import delete, getCppPointer, isValid


@lru_cache(maxsize=1)
def _native_setup():
    library = Path(__file__).with_name('liblumenfilepicker.so')
    if not library.exists():
        # An unbuilt source checkout still has Qt's local widget dialog.
        return None
    configure = ctypes.CDLL(str(library)).lumen_prepare_file_dialog
    configure.argtypes = [ctypes.c_void_p]
    configure.restype = None
    return configure


def choose_local_path(parent, title, initial='', name_filter='', *, mode='file', confirm_overwrite=True, default_suffix=''):
    """Return the selected path or an empty string when the user cancels."""
    paths = _choose_local_paths(parent, title, initial, name_filter, mode, confirm_overwrite, default_suffix)
    return paths[0] if len(paths) == 1 else ''


def choose_local_files(parent, title, initial='', name_filter=''):
    """Return the selected local files together, or an empty list on cancellation."""
    return _choose_local_paths(parent, title, initial, name_filter, 'files', True)


def _create_widget_dialog(parent):
    # The Plasma platform theme can start KIO inside QFileDialog's constructor.
    # Suppress that helper during construction; retain the option on this dialog.
    attribute = Qt.AA_DontUseNativeDialogs
    previous = QCoreApplication.testAttribute(attribute)
    QCoreApplication.setAttribute(attribute, True)
    try:
        dialog = QFileDialog(parent)
        dialog.setOption(QFileDialog.DontUseNativeDialog)
        return dialog
    finally:
        QCoreApplication.setAttribute(attribute, previous)


def _choose_local_paths(parent, title, initial, name_filter, mode, confirm_overwrite, default_suffix=''):
    file_mode = {'file': QFileDialog.ExistingFile, 'directory': QFileDialog.Directory,
                 'files': QFileDialog.ExistingFiles, 'save': QFileDialog.AnyFile}[mode]
    dialog = _create_widget_dialog(parent)
    try:
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setWindowTitle(title)
        dialog.setAcceptMode(QFileDialog.AcceptSave if mode == 'save' else QFileDialog.AcceptOpen)
        dialog.setFileMode(file_mode)
        dialog.setOption(QFileDialog.ShowDirsOnly, mode == 'directory')
        dialog.setOption(QFileDialog.DontConfirmOverwrite, not confirm_overwrite)
        if default_suffix and mode == 'save':
            dialog.setDefaultSuffix(default_suffix)
        if name_filter:
            dialog.setNameFilter(name_filter)
        if initial:
            path = Path(os.path.expanduser(initial))
            if path.is_dir():
                dialog.setDirectory(str(path))
            else:
                if path.parent.is_dir():
                    dialog.setDirectory(str(path.parent))
                if mode != 'directory':
                    dialog.selectFile(path.name)
        configure = _native_setup()
        if configure:
            configure(getCppPointer(dialog)[0])
        else:
            dialog.setSupportedSchemes(['file'])
            dialog.setViewMode(QFileDialog.Detail)
        if dialog.exec() == QDialog.Accepted and isValid(dialog):
            urls = dialog.selectedUrls()
            if all(url.isLocalFile() for url in urls):
                return [url.toLocalFile() for url in urls]
        return []
    finally:
        if isValid(dialog):
            # exec() has returned. A deferred delete can re-enter PySide while
            # a second picker for the same parent is already being constructed.
            delete(dialog)
