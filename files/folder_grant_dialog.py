"""The private conversation between the native grant store and its local Qt chooser."""
import json
import sys

from PySide6.QtCore import Qt, QSettings
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QListWidget, QMessageBox, QPushButton, QVBoxLayout

from appearance import DEFAULT_DESIGN, apply_design
from desktop_design import PAGE_MARGIN, PAGE_SPACING
from lumen_connect_gui import Worker, t
import lumen_connect as client
from lumen_file_picker import choose_local_path
from window_geometry import fit


def exchange(operation, **fields):
    print(json.dumps(dict(op=operation, **fields)), flush=True)
    return json.loads(sys.stdin.readline())


class SharedFolders(QDialog):
    def __init__(self, folders):
        super().__init__()
        self.sync = None
        self.sync_again = False
        self.setWindowTitle(t("Freigegebene Ordner", "Folders Lumen can access"))
        fit(self, (640, 420))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(PAGE_SPACING)
        self.description = QLabel()
        self.description.setWordWrap(True)
        layout.addWidget(self.description)
        self.list = QListWidget()
        self.list.setAccessibleName(self.windowTitle())
        layout.addWidget(self.list)
        buttons = QHBoxLayout()
        self.sync_status = QLabel()
        self.sync_status.setWordWrap(True)
        layout.addWidget(self.sync_status)
        self.add_button = QPushButton(t("Ordner freigeben…", "Give Lumen access to a folder…"))
        self.add_button.clicked.connect(self.choose)
        buttons.addWidget(self.add_button)
        self.remove_button = QPushButton(t("Freigabe entfernen", "Remove access"))
        self.remove_button.clicked.connect(self.revoke)
        buttons.addWidget(self.remove_button)
        buttons.addStretch()
        close = QPushButton(t("Schließen", "Close"))
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.list.currentRowChanged.connect(lambda row: self.remove_button.setEnabled(row >= 0))
        self.show_folders(folders)

    def show_folders(self, folders):
        self.folders = folders
        self.list.clear()
        self.list.addItems([row["path"] for row in folders])
        self.remove_button.setEnabled(False)
        if not folders:
            self.description.setText(t("Du hast noch keinen Ordner freigegeben.", "Lumen has no access to folders on this computer yet."))
        else:
            self.description.setText(t(
                "Im persönlichen Gespräch kann Lumen Namen und Inhalte in diesen Ordnern und ihren Unterordnern lesen.",
                "In your conversation, Lumen can read names and file contents in these folders and their subfolders."))

    def publish(self):
        # Local removal has already committed. A lost connection never restores a grant.
        if self.sync and self.sync.isRunning():
            self.sync_again = True
            return
        self.sync = Worker(lambda: client.report_inventory(client.read_config()), self)
        self.sync.finished.connect(self.published)
        self.sync.start()

    def published(self):
        if self.sync.error:
            self.sync_status.setText(t("Lokal gespeichert. Der Rechner meldet die Änderung bei der nächsten Verbindung.",
                                       "Saved on this computer. The change will be reported on the next connection."))
        else:
            self.sync_status.clear()
        if self.sync_again:
            self.sync_again = False
            self.publish()

    def done(self, result):
        if self.sync and self.sync.isRunning():
            self.sync.finished.connect(lambda: self.done(result))
            return
        super().done(result)

    def choose(self):
        path = choose_local_path(self, t("Ordner auswählen", "Choose folder"), mode="directory")
        if not path:
            return
        selected = exchange("select", path=path)
        if not selected.get("ok"):
            QMessageBox.warning(self, self.windowTitle(), t("Dieser Ordner lässt sich nicht dauerhaft identifizieren.", "This folder has no supported persistent identity."))
            return
        box = QMessageBox(self)
        box.setWindowTitle(t("Ordner freigeben", "Give Lumen access to a folder"))
        box.setTextFormat(Qt.PlainText)
        box.setText(path)
        box.setInformativeText(t(
            "Die Freigabe umfasst diesen Ordner und alle Unterordner, auch versteckte Einträge. "
            "Im persönlichen Gespräch liest Lumen auf Anfrage Namen und Inhalte und gibt sie an das gewählte Modell.\n\n"
            "Wer den Persönlichen Ordner freigibt, gibt auch versteckte Dateien und Schlüssel darin frei, etwa SSH-Schlüssel. "
            "Nur Lumens eigene Schlüssel- und Datenordner bleiben geschlossen.\n\n"
            "Links werden nicht verfolgt. Entfernen der Freigabe stoppt neue Abrufe. "
            "Schon Gelesenes bleibt im Gespräch und in der Modellsitzung und kann noch beim Modellanbieter ankommen.",
            "Lumen can access this folder and all its subfolders, including hidden entries. "
            "In your conversation, Lumen reads names and file contents on request and passes them to the selected model.\n\n"
            "Giving access to your home folder also gives access to the hidden files and keys in it, such as SSH keys. "
            "Only Lumen’s own key and data folders stay closed.\n\n"
            "Links are not followed. Removing access stops future reads. "
            "What has already been read remains in the conversation and in the model session and may still reach the model provider."))
        share = box.addButton(t("Ordner freigeben", "Give Lumen access"), QMessageBox.AcceptRole)
        cancel = box.addButton(t("Abbrechen", "Cancel"), QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() == share:
            self.show_folders(exchange("confirm"))
            self.publish()

    def revoke(self):
        index = self.list.currentRow()
        if index >= 0:
            self.show_folders(exchange("revoke", id=self.folders[index]["id"]))
            self.publish()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    apply_design(app, QSettings("Lumen", "Assistant").value("appearance", DEFAULT_DESIGN))
    dialog = SharedFolders(json.loads(sys.stdin.readline()))
    dialog.exec()
