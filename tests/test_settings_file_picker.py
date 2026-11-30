import pytest
from PySide6.QtCore import QItemSelectionModel, Qt, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QTreeView, QWidget

from lumen_file_picker import choose_local_files, choose_local_path


@pytest.mark.parametrize("mode", ["file", "directory", "save"])
@pytest.mark.parametrize("accept", [False, True])
def test_local_selection(mode, accept, tmp_path):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    target = tmp_path / "Unterlagen für März"
    if mode == "directory":
        target.mkdir()
    elif mode == "file":
        target.write_text("Test", encoding="utf-8")
    expected_mode = {"file": QFileDialog.ExistingFile, "directory": QFileDialog.Directory,
                     "save": QFileDialog.AnyFile}[mode]
    observed = {}

    def inspect_dialog():
        dialog = app.activeModalWidget()
        if isinstance(dialog, QFileDialog):
            observed.update(parent=dialog.parentWidget(), modality=dialog.windowModality(),
                            widget=dialog.testOption(QFileDialog.DontUseNativeDialog),
                            file_mode=dialog.fileMode(), schemes=dialog.supportedSchemes(),
                            path=dialog.selectedFiles(), filters=dialog.nameFilters())
        if dialog is not None:
            if accept:
                dialog.accept()
            else:
                dialog.reject()

    QTimer.singleShot(50, inspect_dialog)
    result = choose_local_path(parent, "Auswählen", target, "Alle Dateien (*)", mode=mode)
    assert observed == dict(parent=parent, modality=Qt.WindowModal, widget=True,
                            file_mode=expected_mode, schemes=["file"], path=[str(target)],
                            filters=["Alle Dateien (*)"])
    assert result == (str(target) if accept else "")
    if mode == "save":
        assert not target.exists()


@pytest.mark.parametrize("accept", [False, True])
def test_multi_selection_preserves_the_exact_local_paths(tmp_path, accept):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    first = tmp_path / "Übersicht März.txt"
    first.write_text("Test", encoding="utf-8")
    link = tmp_path / "Link zur Übersicht.txt"
    link.symlink_to(first)
    selected = []

    def select_rows():
        dialog = app.activeModalWidget()
        if not isinstance(dialog, QFileDialog):
            if dialog:
                dialog.reject()
            return
        tree = dialog.findChild(QTreeView, "treeView")
        if tree is not None and dialog.fileMode() == QFileDialog.ExistingFiles:
            for path in (first, link):
                index = tree.model().index(str(path))
                if index.isValid():
                    tree.selectionModel().select(index, QItemSelectionModel.Select | QItemSelectionModel.Rows)
                    selected.append(path)
        if accept and selected:
            dialog.accept()
        else:
            dialog.reject()

    QTimer.singleShot(100, select_rows)
    paths = choose_local_files(parent, "Dateien auswählen", tmp_path, "Text (*.txt)")
    assert selected == [first, link]
    assert sorted(paths) == (sorted(map(str, selected)) if accept else [])


@pytest.mark.parametrize("already_disabled", [False, True])
def test_reopening_after_escape_restores_application_preference(tmp_path, already_disabled):
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    attribute = Qt.AA_DontUseNativeDialogs
    previous = app.testAttribute(attribute)
    observed = []
    app.setAttribute(attribute, already_disabled)
    try:
        def cancel():
            observed.append(app.testAttribute(attribute))
            app.activeModalWidget().reject()

        for _ in range(6):
            QTimer.singleShot(10, cancel)
            assert choose_local_path(parent, "Öffnen", tmp_path) == ""
            assert not parent.findChildren(QFileDialog)
        assert observed == [already_disabled] * 6
    finally:
        app.setAttribute(attribute, previous)
