"""The private conversation between the service's list of programs for Lumen and its local Qt chooser."""
import json
import shlex
import sys

from PySide6.QtCore import Qt, QSettings
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout

from appearance import DEFAULT_DESIGN, apply_design
from desktop_design import LIST_ROWS, AppHeader, PAGE_MARGIN, PAGE_SPACING
from lumen_connect_gui import t
from window_geometry import fit

EXAMPLE = '{"name": {"command": "npx", "args": ["-y", "…"], "env": {}}}'


def exchange(operation, **fields):
    print(json.dumps(dict(op=operation, **fields)), flush=True)
    return json.loads(sys.stdin.readline())


def command_text(program):
    text = shlex.join([program["command"], *program["args"]])
    if program["env"]:
        text += "\n" + t("Umgebung: ", "Environment: ") + ", ".join(program["env"])
    return text


def problem(answer):
    detail = answer.get("detail", "")
    return {
        "name": t("Der Name muss 1 bis 64 sichtbare Zeichen haben.", "The name needs 1 to 64 visible characters."),
        "command": t(f"Der Befehl „{detail}“ wurde nicht gefunden oder ist nicht ausführbar. Gib den vollen Pfad an.",
                     f"The command “{detail}” was not found or cannot be run. Enter its full path."),
        "limit": t("Mehr als 16 Programme gehen nicht. Entferne zuerst eines.",
                   "No more than 16 programs. Remove one first."),
    }.get(answer["error"], t(f"Erwartet wird genau ein Eintrag der Form\n{EXAMPLE}",
                             f"Expected exactly one entry of this form\n{EXAMPLE}"))


class Programs(QDialog):
    def __init__(self, programs):
        super().__init__()
        self.setWindowTitle(t("Programme für Lumen", "Programs for Lumen"))
        fit(self, (640, 600))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(PAGE_SPACING)
        layout.addWidget(AppHeader(self.windowTitle()))
        self.description = QLabel()
        self.description.setWordWrap(True)
        layout.addWidget(self.description)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setStyleSheet(LIST_ROWS)
        self.list.setMinimumHeight(120)
        self.list.setAccessibleName(self.windowTitle())
        layout.addWidget(self.list, 1)
        paste = QLabel(t("Eintrag aus der Anleitung eines MCP-Programms einfügen:",
                         "Paste the entry from the guide of an MCP program:"))
        paste.setWordWrap(True)
        layout.addWidget(paste)
        self.entry = QPlainTextEdit()
        self.entry.setPlaceholderText(EXAMPLE)
        self.entry.setAccessibleName(paste.text())
        self.entry.setTabChangesFocus(True)
        self.entry.setMaximumHeight(120)
        layout.addWidget(self.entry)
        after = QLabel(t("Danach verbindest du das Programm im Web unter Einstellungen → Verbindungen und Geräte → Dienstzugänge.",
                         "Afterwards connect the program on the web under Settings → Connections and devices → Service access."))
        after.setWordWrap(True)
        layout.addWidget(after)
        buttons = QHBoxLayout()
        self.add_button = QPushButton(t("Eintragen…", "Add…"))
        self.add_button.setObjectName("primary")
        self.add_button.clicked.connect(self.add)
        buttons.addWidget(self.add_button)
        self.remove_button = QPushButton(t("Entfernen", "Remove"))
        self.remove_button.clicked.connect(self.remove)
        buttons.addWidget(self.remove_button)
        buttons.addStretch()
        close = QPushButton(t("Schließen", "Close"))
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.entry.textChanged.connect(lambda: self.add_button.setEnabled(bool(self.entry.toPlainText().strip())))
        self.add_button.setEnabled(False)
        self.list.currentRowChanged.connect(lambda row: self.remove_button.setEnabled(row >= 0))
        self.show_programs(programs)

    def show_programs(self, answer):
        self.programs = answer["programs"]
        self.list.clear()
        self.list.addItems([program["name"] + "\n" + command_text(program) for program in self.programs])
        self.remove_button.setEnabled(False)
        self.description.setText(
            t("Auf diesem Rechner eingetragene Programme", "Programs registered on this computer")
            if self.programs else
            t("Du hast noch kein Programm eingetragen.", "You have not added a program yet."))

    def add(self):
        answer = exchange("preview", text=self.entry.toPlainText())
        if "error" in answer:
            box = QMessageBox(QMessageBox.Warning, self.windowTitle(), problem(answer), QMessageBox.Ok, self)
            box.setTextFormat(Qt.PlainText)
            box.exec()
            return
        program = answer["program"]
        box = QMessageBox(self)
        box.setWindowTitle(t("Programm eintragen", "Add program"))
        box.setTextFormat(Qt.PlainText)
        box.setText(program["name"] + "\n\n" + command_text(program))
        notice = t(
            "Das Programm läuft auf diesem Rechner mit deinen Rechten. Verbindest du es im Web, benutzt Lumen es "
            "im Gespräch, dem du zuschaust, ohne „Einmal erlauben“. Schaut niemand zu, ruft Lumen höchstens Werkzeuge "
            "auf, die das Programm als lesend ausweist. Entfernen beendet neue Aufrufe.",
            "The program runs on this computer with your rights. Once you connect it on the web, Lumen uses it in "
            "a conversation you watch without “Allow once”. When nobody is watching, Lumen calls at most tools the "
            "program declares read-only. Removing it ends new calls.")
        if answer["replaces"]:
            notice += "\n\n" + t("Der vorhandene Eintrag dieses Namens wird ersetzt; im Web verbindest du ihn neu.",
                                 "This replaces the entry of the same name; connect it again on the web.")
        box.setInformativeText(notice)
        confirm = box.addButton(t("Eintragen", "Add"), QMessageBox.AcceptRole)
        cancel = box.addButton(t("Abbrechen", "Cancel"), QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() == confirm:
            self.show_programs(exchange("confirm"))
            self.entry.clear()

    def remove(self):
        index = self.list.currentRow()
        if index >= 0:
            self.show_programs(exchange("remove", id=self.programs[index]["id"]))


if __name__ == "__main__":
    app = QApplication(sys.argv)
    apply_design(app, QSettings("Lumen", "Assistant").value("appearance", DEFAULT_DESIGN))
    dialog = Programs(json.loads(sys.stdin.readline()))
    dialog.exec()
