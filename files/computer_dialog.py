"""The window of "Lumen may use this computer": the switch and what runs, and apart from it the switch for this
computer's AI model with its address. It only shows and asks; the service's own command keeps the switches and ends
commands (native/service/src/computer.rs, model.rs), over the child's own pipes."""
import json
import sys

from PySide6.QtCore import QDateTime, QLocale, QSettings, QSize, Qt, QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

import seat_notice
from appearance import DEFAULT_DESIGN, apply_design
from desktop_design import LIST_ROWS, PAGE_MARGIN, PAGE_SPACING, AppHeader
from lumen_connect_gui import t
from lumen_i18n import tr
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


def state_text(state):
    """What the service found at the model's address."""
    return dict(
        ok=t("Erreichbar: Dort ist ein KI-Modell.", "Reachable: there is an AI model."),
        empty=t("Erreichbar, aber dort ist noch kein Modell. Lade zuerst eines in deinem KI-Programm.",
                "Reachable, but there is no model yet. Load one in your AI program first."),
        unreachable=t("Unter dieser Adresse ist nichts erreichbar. Läuft dein KI-Programm, und verlangt es keinen Schlüssel?",
                      "Nothing can be reached at this address. Is your AI program running, without asking for a key?"),
        no_key=t("Dieser Rechner hat deinen Schlüssel noch nicht.", "This computer does not hold your key yet.")
        + " " + tr(seat_notice.WAY) + " " + t("Setz danach den Haken neu.", "Then tick the box again."),
        refused=t("Dein Lumen Server nimmt das noch nicht an. Aktualisiere ihn oder verbinde diesen Rechner neu.",
                  "Your Lumen Server does not accept this yet. Update it or connect this computer again."),
    ).get(state, "")


def problem_text(problem, turning_on):
    """Why a change of a switch or the address did not take."""
    if problem == "address":
        return t("Nur eine Adresse auf diesem Rechner, etwa http://127.0.0.1:11434.",
                 "Only an address on this computer, such as http://127.0.0.1:11434.")
    if not problem:
        return ""
    head = (t("Nicht eingeschaltet", "Not turned on") if turning_on else t("Nicht gespeichert", "Not saved"))
    if problem == "full":
        return head + t(": Die Festplatte ist voll, die Einstellung ließ sich nicht speichern. Gib etwas Platz frei "
                        "und versuche es noch einmal.",
                        ": the disk is full, so the setting could not be saved. Free some space, then try again.")
    return head + t(": Die Einstellung ließ sich nicht speichern.", ": the setting could not be saved.")


def quiet(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color:palette(placeholder-text)")  # explanations are quiet, as in the Panorama settings
    return label


class Commands(QListWidget):
    """A list that asks for three lines, so the explanation above it is not pushed out of a small window."""
    def sizeHint(self):
        return QSize(256, 120)


class Computer(QDialog):
    def __init__(self, state):
        super().__init__()
        self.setWindowTitle(t("Befehle auf diesem Rechner", "Commands on this computer"))
        fit(self, (640, 960))  # tall enough for both switches with what is said of them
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
        notice = quiet(t(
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
        body.addWidget(notice)
        body.addWidget(self.switch)
        # The model of this computer: a switch of its own, so sharing the graphics card allows no commands.
        self.model = QWidget()
        model = QVBoxLayout(self.model)
        model.setContentsMargins(0, 0, 0, 0)
        model.setSpacing(8)
        model.addWidget(quiet(t(
            "Lumen kann auch das KI-Modell benutzen, das hier läuft (Ollama, LM Studio, llama.cpp oder vLLM), solange "
            "dieser Rechner an ist. Du wählst es in Lumen unter „KI und Modelle“ → „Lokales Modell“; bis der Rechner "
            "dort zur Wahl steht, kann es eine Minute dauern. Während es rechnet, schläft der Rechner nicht von selbst "
            "ein. Ausschalten wirkt sofort.",
            "Lumen can also use the AI model that runs here (Ollama, LM Studio, llama.cpp or vLLM), while this "
            "computer is on. You choose it in Lumen under “AI and models” → “Local model”; it can take up to a minute "
            "until the computer is offered there. While it is computing, the computer does not go to sleep by itself. "
            "Turning it off takes effect at once.")))
        # A check box does not wrap its text, so it is broken here: in one line it would be wider than a narrow window.
        self.model_switch = QCheckBox(t("Lumen darf das KI-Modell\ndieses Rechners benutzen",
                                        "Lumen may use this\ncomputer’s AI model"))
        self.model_switch.clicked.connect(self.change_model)
        model.addWidget(self.model_switch)
        row = QHBoxLayout()
        address_label = QLabel(t("Adresse", "Address"))
        row.addWidget(address_label)
        self.address = QLineEdit()
        self.address.setAccessibleName(t("Adresse des KI-Programms auf diesem Rechner",
                                         "Address of the AI program on this computer"))
        address_label.setBuddy(self.address)
        self.address.editingFinished.connect(self.save_address)
        row.addWidget(self.address, 1)
        model.addLayout(row)
        self.model_state = QLabel()
        self.model_state.setWordWrap(True)
        model.addWidget(self.model_state)
        self.address.textEdited.connect(lambda _: self.model_state.hide())  # it was said of what stood there before
        model.addWidget(quiet(t(
            "Lumen schickt die Anfragen an das Programm, das unter dieser Adresse antwortet. Ist das KI-Programm "
            "beendet, kann auf einem PC mit weiteren Konten oder abgeschotteten Programmen ein anderes dort antworten.",
            "Lumen sends the requests to the program that answers at this address. While the AI program is not "
            "running, another one can answer there on a computer with further accounts or sandboxed programs.")))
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
        body.addWidget(self.model)  # below the list: the commands' switch and what runs belong together
        buttons = QHBoxLayout()
        self.stop_button = QPushButton(t("Befehl stoppen", "Stop command"))
        self.stop_button.clicked.connect(self.stop)
        buttons.addWidget(self.stop_button)
        buttons.addStretch()
        close = QPushButton(t("Schließen", "Close"))
        # A refused address is not thrown away unseen: the window stays, and Escape still leaves it.
        close.clicked.connect(lambda: self.save_address() and self.accept())
        buttons.addWidget(close)
        layout.addLayout(buttons)
        # Enter in the address field stores the address and presses no button.
        for button in (self.stop_button, close):
            button.setAutoDefault(False)
        self.list.currentRowChanged.connect(lambda row: self.stop_button.setEnabled(row >= 0))
        self.commands = None
        self.show_state(state)
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.show_state(exchange("list")))
        self.timer.start(2000)

    def show_state(self, state):
        self.switch.setChecked(state["enabled"])
        model = state.get("model")
        self.model.setVisible(model is not None)
        if model is not None:
            self.model_switch.setChecked(model["enabled"])
            if not self.address.isModified():  # a look takes nothing from a person typing, nor why it was refused
                self.address.setText(model["address"])
                self.model_state.setText(state_text(model.get("state")))
                self.model_state.setVisible(bool(model.get("state")))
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

    def told(self, state, turning_on=False):
        """Shows the answer to a change, and why it did not take."""
        problem = state.get("problem")
        self.problem.setText(problem_text(problem, turning_on))
        self.problem.setVisible(bool(problem))
        self.show_state(state)
        return not problem

    def change(self, checked):
        self.told(exchange("on" if checked else "off"), checked)

    def save_address(self):
        """Sends the address if the person changed it; `False` when it did not take: that is said under the field,
        where she is, and stays while the field holds what was not taken."""
        if not self.address.isModified():
            return True
        state = exchange("model_address", address=self.address.text())
        problem = state.pop("problem", None)
        if not problem:
            self.address.setModified(False)
        self.told(state)
        if problem:
            self.model_state.setText(problem_text(problem, False))
            self.model_state.show()
        return not problem

    def change_model(self, checked):
        if checked and not self.save_address():  # nothing is turned on at another address than the one shown
            self.model_switch.setChecked(False)
            return
        self.told(exchange("model_on" if checked else "model_off"), checked)

    def stop(self):
        item = self.list.currentItem()
        if item:
            self.show_state(exchange("stop", id=item.data(Qt.UserRole)))


if __name__ == "__main__":
    app = QApplication(sys.argv)
    apply_design(app, QSettings("Lumen", "Assistant").value("appearance", DEFAULT_DESIGN))
    dialog = Computer(json.loads(sys.stdin.readline()))
    dialog.exec()
