"""Toggleable native transfer view over the shared durable ticket store."""

import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QProcess
from PySide6.QtWidgets import (
    QDockWidget,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QTreeWidget,
    QTreeWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QMessageBox,
    QCheckBox,
    QLabel,
)

from core import size_text
from lumen_i18n import tr, worker_process
from lumen_store import Store
import lumen_transfers as transfers
import transfer_followup as followup

NAMES = {
    "copy": tr("Kopieren"),
    "move": tr("Verschieben"),
    "rename": tr("Umbenennen"),
    "mkdir": tr("Neuer Ordner"),
    "trash": tr("Papierkorb"),
    "download": tr("Download"),
    "drive-upload": tr("Drive · Hochladen"),
    "drive-download": tr("Drive · Herunterladen"),
    "drive-copy": tr("Drive · Kopieren"),
}
CONTROLLABLE = {"copy", "download", "drive-upload", "drive-download", "drive-copy"}


class Transfers(QDockWidget):
    def __init__(self, window):
        super().__init__(tr("Lumen Übertragungen"), window)
        self.setObjectName("lumenTransfers")
        self.setAllowedAreas(Qt.BottomDockWidgetArea | Qt.RightDockWidgetArea)
        self.window, self.store = window, Store()
        self.values, self.previous, self.samples = {}, {}, {}
        body = QWidget()
        layout = QVBoxLayout(body)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(
            [tr("Vorgang / Datei"), tr("Fortschritt"), tr("Status"), tr("Ziel")]
        )
        self.list.setRootIsDecorated(False)
        self.list.setAlternatingRowColors(True)
        self.list.setMinimumHeight(100)
        self.list.setColumnWidth(0, 270)
        self.list.setColumnWidth(1, 190)
        layout.addWidget(self.list)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(60)
        self.detail.setAccessibleName(tr("Übertragungsdetails"))
        layout.addWidget(self.detail)
        self.followup_row = QWidget()
        followup_layout = QHBoxLayout(self.followup_row)
        followup_layout.setContentsMargins(0, 0, 0, 0)
        self.followup = QCheckBox(tr('Melden, wenn es weitergeht'))
        self.followup.setToolTip(tr('Nur diese Kopie im Hintergrund prüfen. Keine automatische Übertragung.'))
        self.auto_resume = QCheckBox(tr('Einmal automatisch fortsetzen'))
        self.auto_resume.setToolTip(tr('Die vorhandenen Teile dieser Kopie prüfen und am ursprünglichen Ziel fortsetzen.'))
        self.pending_resume = False
        self.snooze = QPushButton(tr('In einer Stunde'))
        followup_layout.addWidget(self.followup)
        followup_layout.addWidget(self.auto_resume)
        followup_layout.addWidget(self.snooze)
        followup_layout.addStretch()
        layout.addWidget(self.followup_row)
        self.followup_status = QLabel()
        self.followup_status.setWordWrap(True)
        self.followup_status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.followup_status)
        self.watch_pending = ''
        self.watch_process = worker_process(self)
        self.watch_process.finished.connect(self.watch_done)
        self.watch_process.errorOccurred.connect(lambda _: self.watch_done(-1, QProcess.CrashExit))
        self.watch_limit = QTimer(self)
        self.watch_limit.setSingleShot(True)
        self.watch_limit.timeout.connect(self.watch_timed_out)
        self.followup.toggled.connect(self.watch)
        self.auto_resume.toggled.connect(lambda checked: self.watch(checked, resume=True))
        self.snooze.clicked.connect(lambda: self.control(followup.snooze))
        self.progress = QProgressBar()
        layout.addWidget(self.progress)
        actions = QHBoxLayout()
        self.pause = QPushButton(tr("Pausieren"))
        self.resume = QPushButton(tr("Fortsetzen"))
        self.cancel = QPushButton(tr("Abbrechen"))
        self.open = QPushButton(tr("Ziel öffnen"))
        self.clear = QPushButton(tr("Fertige ausblenden"))
        for button in (self.pause, self.resume, self.cancel, self.open, self.clear):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.setWidget(body)
        self.pause.clicked.connect(lambda: self.control(transfers.pause))
        self.resume.clicked.connect(lambda: self.control(transfers.retry))
        self.cancel.clicked.connect(self.abort)
        self.open.clicked.connect(self.open_target)
        self.clear.clicked.connect(self.dismiss)
        self.list.itemSelectionChanged.connect(self.details)
        window.addDockWidget(Qt.BottomDockWidgetArea, self)
        self.hide()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(750)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "initial_size_set", False):
            self.window.resizeDocks([self], [300], Qt.Vertical)
            self.initial_size_set = True

    def set_detail(self, text):
        # Polling must not reset the selection or scroll position in unchanged details.
        if self.detail.toPlainText() != text:
            self.detail.setPlainText(text)

    def selected(self):
        item = self.list.currentItem()
        return self.values.get(item.data(0, Qt.UserRole)) if item else None

    def refresh(self, preferred=None):
        chosen = self.selected()
        identity = preferred or (chosen["id"] if chosen else None)
        try:
            values = transfers.tickets(self.store)
        except Exception as error:
            self.set_detail(str(error))
            return
        self.values = {v["id"]: v for v in values}
        scroll = self.list.verticalScrollBar().value()
        self.list.blockSignals(True)
        self.list.clear()
        completed = False
        shown = values[:200]
        requested = next((v for v in values if v['id'] == identity), None)
        if requested is not None and requested not in shown:
            shown = [requested, *shown[:199]]
        for value in shown:
            key, state = value["id"], value["status"]
            if state == "completed" and self.previous.get(key) in transfers.ACTIVE:
                completed = True
            self.previous[key] = state
            name = value["current"] or value["sources"][0]
            total = value["total"]
            amount = size_text(value["bytes"]) + (
                " / " + size_text(total) if total else ""
            )
            status = (
                tr("Wird abgebrochen")
                if value.get("discard") and state in transfers.ACTIVE
                else tr("Wird angehalten")
                if value.get("cancel") and state in transfers.ACTIVE
                else transfers.LABELS.get(state, state)
            )
            item = QTreeWidgetItem(
                [
                    NAMES.get(value["action"], value["action"])
                    + " · "
                    + Path(name).name,
                    amount,
                    status,
                    value["target"] or "",
                ]
            )
            item.setData(0, Qt.UserRole, key)
            item.setToolTip(0, name)
            item.setToolTip(3, value["target"] or "")
            self.list.addTopLevelItem(item)
            if key == identity:
                self.list.setCurrentItem(item)
        if not self.list.currentItem() and self.list.topLevelItemCount():
            self.list.setCurrentItem(self.list.topLevelItem(0))
        self.list.verticalScrollBar().setValue(scroll)
        self.list.blockSignals(False)
        self.details()
        if completed:
            self.window.refresh()

    def details(self):
        value = self.selected()
        watch = value.get('followup', {}) if value else {}
        visible = bool(value and value['action'] == 'copy' and value['status'] in ('paused', 'failed'))
        self.followup_row.setVisible(visible)
        self.followup_status.setVisible(visible)
        self.followup.blockSignals(True)
        pending = bool(value and value['id'] == self.watch_pending)
        enabled = pending or watch.get('enabled', False)
        automatic = self.pending_resume if pending else watch.get('resume', False)
        self.followup.setChecked(enabled and not automatic)
        self.auto_resume.blockSignals(True)
        self.auto_resume.setChecked(enabled and automatic)
        self.auto_resume.blockSignals(False)
        self.followup.blockSignals(False)
        self.followup.setEnabled(bool(visible and followup.supported(value) and not self.watch_pending))
        self.auto_resume.setEnabled(self.followup.isEnabled())
        self.snooze.setEnabled(bool(visible and watch.get('enabled') and not automatic and not self.watch_pending))
        message = ''
        if visible and not followup.supported(value):
            message = tr('Dranbleiben benötigt eine unterbrochene Kopie mit gespeichertem Kopierstand.')
        elif self.watch_pending:
            message = tr('Hintergrundprüfung wird aktiviert …')
        elif watch.get('state') == 'review':
            message = tr('Ziel, Quelle oder Kopierzwischenablage geändert. Vorgang erneut prüfen.')
        elif watch.get('enabled') and automatic:
            message = tr('Diese Kopie wird einmal fortgesetzt, sobald Quelle und Ziel wieder erreichbar sind.')
        elif watch.get('enabled'):
            message = tr('Das ursprüngliche Ziel ist erreichbar. Fortsetzen prüft die vorhandenen Teile erneut.') if watch.get('state') == 'ready' else tr('Lumen prüft dieses Kopierziel im Hintergrund. Nächste Prüfung: {0}', time.strftime('%H:%M', time.localtime(watch['next_check'])))
        self.followup_status.setText(message)
        active = bool(value and value["status"] in transfers.ACTIVE)
        allowed = bool(value and value["action"] in CONTROLLABLE)
        self.pause.setEnabled(allowed and active and not value.get("cancel"))
        self.resume.setEnabled(allowed and value["status"] in ("paused", "failed"))
        self.cancel.setEnabled(
            allowed
            and value["status"] not in ("completed", "cancelled")
            and not value.get("discard")
        )
        self.open.setEnabled(bool(value and value["target"]))
        if not value:
            self.set_detail(
                tr(
                    "Keine Übertragungen. Kopiere Dateien wie gewohnt mit Strg+C und Strg+V."
                )
            )
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.progress.setFormat("%p%")
            return
        key, now = value["id"], time.monotonic()
        previous = self.samples.get(key)
        speed = ""
        if (
            previous
            and active
            and now - previous[0] >= 0.5
            and value["bytes"] > previous[1]
        ):
            rate = (value["bytes"] - previous[1]) / (now - previous[0])
            remaining = (
                max(0, value["total"] - value["bytes"]) / rate
                if value["total"]
                else None
            )
            speed = " · " + size_text(int(rate)) + "/s"
            if remaining is not None:
                speed += tr(" · noch etwa {0} s", round(remaining))
        if not previous or now - previous[0] >= 0.5:
            self.samples[key] = (now, value["bytes"])
        self.set_detail(
            ("\n".join(value["errors"]) + "\n\n" if value["errors"] else "")
            + tr("{0} Quellen", len(value["sources"]))
            + "\n→ "
            + str(value["target"] or "")
            + "\n\n" + "\n".join(value["sources"])
        )
        self.progress.setFormat("%p%" + speed)
        self.progress.setRange(0, 0 if active and not value["total"] else 100)
        self.progress.setValue(
            100
            if value["status"] == "completed"
            else min(100, round(100 * value["bytes"] / value["total"]))
            if value["total"]
            else 0
        )

    def show_transfer(self, identity):
        followup.identifier(identity)
        if not self.store.setting(transfers.PREFIX + identity):
            raise ValueError(tr('Transfer nicht gefunden.'))
        self.refresh(preferred=identity)
        if not self.selected() or self.selected()['id'] != identity:
            raise ValueError(tr('Transfer nicht gefunden.'))
        self.show()
        self.raise_()

    def watch(self, enabled, *, resume=False):
        value = self.selected()
        if not value or self.watch_pending:
            return
        if not enabled:
            self.control(lambda store, identity: followup.configure(store, identity, False))
            return
        self.pending_resume = resume
        self.watch_pending = value['id']
        self.details()
        self.watch_limit.start(5000)
        self.watch_process.start('systemctl', ['--user', 'enable', '--now', 'lumen-jobs.timer'])

    def watch_timed_out(self):
        self.watch_process.kill()
        self.watch_done(-1, QProcess.CrashExit)

    def watch_done(self, code, status):
        identity, self.watch_pending = self.watch_pending, ''
        self.watch_limit.stop()
        if not identity:
            return
        try:
            if code or status != QProcess.NormalExit:
                raise ValueError(tr('Hintergrundprüfung nicht verfügbar. Dranbleiben bleibt ausgeschaltet.'))
            followup.configure(self.store, identity, True, resume=self.pending_resume)
        except Exception as error:
            self.window.error(str(error))
        self.refresh()

    def control(self, action):
        value = self.selected()
        if not value:
            return
        try:
            action(self.store, value["id"])
        except Exception as error:
            self.window.error(str(error))
        self.refresh()

    def abort(self):
        if (
            QMessageBox.question(
                self,
                tr("Lumen Übertragung abbrechen"),
                tr(
                    "Unvollständige Kopien entfernen? Bereits fertig kopierte Dateien bleiben erhalten."
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.control(transfers.cancel)

    def open_target(self):
        value = self.selected()
        if not value or not value.get("target"):
            return
        target = value["target"]
        if value["action"] in ("download", "rename"):
            if value["status"] == "completed":
                from files_reveal import show_items
                show_items(self.window, [target])
                return
            target = str(Path(target).parent)
        self.window.navigate(target)

    def dismiss(self):
        with self.store.connect() as db:
            for value in self.values.values():
                if value["status"] in ("completed", "cancelled"):
                    db.execute(
                        "DELETE FROM settings WHERE key=?",
                        (transfers.PREFIX + value["id"],),
                    )
        self.refresh()

    def enqueue(self, action, paths, target=None, drive=None, portable=False):
        value = transfers.create(
            self.store,
            action,
            list(map(str, paths)),
            str(target) if target else None,
            portable,
            drive=drive,
        )
        transfers.start(self.store, value)
        self.show()
        self.raise_()
        self.refresh()
        return value


def panel(window):
    if not hasattr(window, "transfer_panel"):
        window.transfer_panel = Transfers(window)
    return window.transfer_panel


def toggle(window):
    view = panel(window)
    view.setVisible(not view.isVisible())
    if view.isVisible():
        view.raise_()
