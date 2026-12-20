"""The window of "Lumen may use this computer": the switch and what runs. It only shows and asks; the service's own
command keeps the switch and ends commands (native/service/src/computer.rs), over the child's own pipes."""
import json
import sys

from PySide6.QtCore import QDateTime, QLocale, QSettings, QSize, Qt, QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from appearance import DEFAULT_DESIGN, apply_design
from desktop_design import LIST_ROWS, PAGE_MARGIN, PAGE_SPACING, AppHeader
from lumen_connect_gui import t
from window_geometry import fit

# The lines of a command, and the characters of each, that the list shows.
LINES, CHARACTERS = 3, 160


def exchange(operation, **fields):
    print(json.dumps(dict(op=operation, **fields)), flush=True)
    answer = sys.stdin.readline()
    if not answer:  # The service's command ended (the pairing changed): nothing here counts any more.
        raise SystemExit(0)
    return json.loads(answer)


def entry(command):
    lines = command["command"].strip().splitlines() or [""]
    shown = [line if len(line) <= CHARACTERS else line[:CHARACTERS] + "…" for line in lines[:LINES]]
    if len(lines) > LINES:
        shown.append("…")
    started = QDateTime.fromMSecsSinceEpoch(command["started"])
    shown.append(t("seit ", "since ") + QLocale().toString(started.time(), QLocale.ShortFormat))
    return "\n".join(shown)


class Commands(QListWidget):
    """A list that asks for three lines, so the explanation above it is not pushed out of a small window."""
    def sizeHint(self):
        return QSize(256, 120)


class Computer(QDialog):
    def __init__(self, state):
        super().__init__()
        self.setWindowTitle(t("Befehle auf diesem Rechner", "Commands on this computer"))
        fit(self, (640, 640))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(PAGE_SPACING)
        layout.addWidget(AppHeader(self.windowTitle()))
        # The long explanation scrolls with the list in a narrow window instead of being cut off; the buttons stay below.
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page = QWidget()
        body = QVBoxLayout(page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(PAGE_SPACING)
        area.setWidget(page)
        layout.addWidget(area, 1)
        self.switch = QCheckBox(t("Lumen darf diesen Rechner benutzen", "Lumen may use this computer"))
        self.switch.clicked.connect(self.change)
        self.problem = QLabel()
        self.problem.setWordWrap(True)
        self.problem.hide()
        body.addWidget(self.problem)
        notice = QLabel(t(
            "Eingeschaltet führt Lumen hier Befehle und Dateiübertragungen aus: mit deinen Rechten, ohne jedes Mal nachzufragen, auch zum Ändern und "
            "Löschen. Das tut es in deinem eigenen Gespräch, dem du zuschaust (auch vom Telefon mit dem Recht "
            "„Geräte steuern“), und in deinen eigenen Routinen und Wecken, auch wenn niemand zuschaut. Schaut niemand "
            "zu und hat der Lauf oder sein Gespräch Fremdes gelesen (Mail, Web, Antwort eines Dienstes, von anderen "
            "Geteiltes oder etwas, das nicht sicher deines ist), fragt Lumen dich vor dem ersten Befehl. Der Lauf "
            "wartet bis zu sieben Tage; „Für diesen Auftrag erlauben“ gilt für alle weiteren Befehle und Dateiübertragungen dieses einen "
            "Laufs, auch auf anderen deiner Rechner. Was Lumen hier liest, geht an deinen Modellanbieter. Für Verwaltung erscheint hier das "
            "Passwortfenster; Lumen gibt nie ein Passwort ein. Solange ein Befehl läuft, schläft der Rechner nicht von "
            "selbst ein. Ausschalten wirkt sofort und beendet laufende Befehle.",
            "When on, Lumen runs commands and transfers files here: with your rights, without asking each time, changing and deleting "
            "included. It does so in your own conversation while you watch (also from the phone with the right "
            "“Control devices”) and in your own routines and wake-ups, even when nobody is watching. If nobody is "
            "watching and the run or its conversation has read foreign content (mail, web, a service’s answer, content "
            "others shared or anything not certainly yours), Lumen asks you before the first command. The run waits up "
            "to seven days; “Allow for this task” covers every further command and file transfer of that one run, on your other "
            "computers too. What Lumen reads here "
            "goes to your model provider. For administration the password window appears here; Lumen never enters a "
            "password. While a command runs, the computer does not go to sleep by itself. Turning it off takes effect at "
            "once and ends running commands."))
        notice.setWordWrap(True)
        notice.setStyleSheet("color:palette(placeholder-text)")  # explanations are quiet, as in the Panorama settings
        body.addWidget(notice)
        body.addWidget(self.switch)
        self.heading = QLabel()
        self.heading.setStyleSheet("font-size:16px;font-weight:500")
        body.addWidget(self.heading)
        self.list = Commands()
        self.list.setStyleSheet(LIST_ROWS)
        self.list.setAccessibleName(t("Laufende Befehle", "Running commands"))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setWordWrap(True)
        self.list.setMinimumHeight(120)
        body.addWidget(self.list, 1)
        buttons = QHBoxLayout()
        self.stop_button = QPushButton(t("Befehl stoppen", "Stop command"))
        self.stop_button.clicked.connect(self.stop)
        buttons.addWidget(self.stop_button)
        buttons.addStretch()
        close = QPushButton(t("Schließen", "Close"))
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.list.currentRowChanged.connect(lambda row: self.stop_button.setEnabled(row >= 0))
        self.commands = None
        self.show_state(state)
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.show_state(exchange("list")))
        self.timer.start(2000)

    def show_state(self, state):
        self.switch.setChecked(state["enabled"])
        self.heading.setText(t("Laufende Befehle", "Running commands") if state["commands"]
                             else t("Gerade läuft kein Befehl.", "No command is running."))
        if state["commands"] == self.commands:
            return
        selected = self.list.currentItem()
        selected = selected.data(Qt.UserRole) if selected else None
        self.commands = state["commands"]
        self.list.clear()
        self.stop_button.setEnabled(False)
        for command in self.commands:
            item = QListWidgetItem(entry(command), self.list)
            item.setData(Qt.UserRole, command["id"])
            if command["id"] == selected:
                self.list.setCurrentItem(item)

    def change(self, checked):
        state = exchange("on" if checked else "off")
        problem = state.get("problem")
        self.problem.setText(t(
            "Nicht eingeschaltet: Die Festplatte ist voll, die Einstellung ließ sich nicht speichern. Gib etwas Platz "
            "frei und schalte dann noch einmal ein.",
            "Not turned on: the disk is full, so the setting could not be saved. Free some space, then turn it on "
            "again.") if problem == "full" else t(
            "Nicht eingeschaltet: Die Einstellung ließ sich nicht speichern.",
            "Not turned on: the setting could not be saved.") if problem else "")
        self.problem.setVisible(bool(problem))
        self.show_state(state)

    def stop(self):
        item = self.list.currentItem()
        if item:
            self.show_state(exchange("stop", id=item.data(Qt.UserRole)))


if __name__ == "__main__":
    app = QApplication(sys.argv)
    apply_design(app, QSettings("Lumen", "Assistant").value("appearance", DEFAULT_DESIGN))
    dialog = Computer(json.loads(sys.stdin.readline()))
    dialog.exec()
