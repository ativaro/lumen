"""Set desktop-wide notification sounds, with an explicit audition before applying."""
from collections import Counter

from lumen_file_picker import choose_local_path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout,
                               QInputDialog, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess


class SoundTheme(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-notice-settings')
        self.player = SettingsProcess(self, 'lumen-notice-settings')
        self.state = {}
        self.available = set()
        self.busy = self.writing = self.playing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.enabled = QCheckBox(tr('Systemklänge abspielen'))
        layout.addWidget(self.enabled)
        self.theme = QComboBox()
        self.theme.setAccessibleName(tr('Klangschema'))
        self.theme.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.addRow(tr('Klangschema'), self.theme)
        layout.addLayout(form)
        self.listen = QPushButton(tr('Probe anhören'))
        self.import_button = QPushButton(tr('Aus Datei installieren …'))
        samples = QHBoxLayout()
        samples.addWidget(self.listen)
        samples.addWidget(self.import_button)
        samples.addStretch()
        layout.addLayout(samples)
        self.apply = QPushButton(tr('Übernehmen'))
        self.apply.setObjectName('primary')
        self.reset = QPushButton(tr('Vorgabe wiederherstellen'))
        self.reload = QPushButton(tr('Neu laden'))
        actions = QHBoxLayout()
        for button in (self.apply, self.reset):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        layout.addWidget(self.reload, alignment=Qt.AlignLeft)
        layout.addStretch()
        for button in (self.apply, self.reset, self.listen, self.import_button, self.reload):
            button.setAutoDefault(False)
        self.enabled.clicked.connect(self.selection)
        self.theme.currentIndexChanged.connect(self.selection)
        self.import_button.clicked.connect(self.choose_package)
        self.listen.clicked.connect(self.preview)
        self.apply.clicked.connect(self.save)
        self.reset.clicked.connect(lambda: self.save(reset=True))
        self.reload.clicked.connect(self.load)
        self.controls()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and not self.dirty():
            self.load()

    def hideEvent(self, event):
        self.stop()
        super().hideEvent(event)

    def dirty(self):
        return self.state and (self.enabled.isChecked() != self.state['enabled']
                               or self.theme.currentData() != self.state['theme'])

    def stop(self):
        self.player.cancel()
        self.playing = False
        self.listen.setText(tr('Probe anhören'))

    def selection(self):
        self.stop()
        self.theme.setToolTip(self.theme.currentText())
        self.controls()

    def controls(self, message=''):
        ready = bool(self.state) and not self.busy
        self.enabled.setEnabled(ready and not self.state.get('enabledLocked'))
        self.theme.setEnabled(ready and bool(self.available) and not self.state.get('themeLocked'))
        self.listen.setEnabled(ready and self.theme.currentData() in self.available)
        self.import_button.setEnabled(ready and not self.state.get('themeLocked'))
        self.apply.setEnabled(bool(ready and self.dirty()))
        self.reset.setEnabled(ready and self.state.get('canReset', False))
        self.reload.setEnabled(not self.busy)
        if self.state.get('enabledLocked') or self.state.get('themeLocked'):
            message = '\n'.join(filter(None, [message, tr('Gesperrte Vorgaben werden vom System verwaltet.')]))
        self.status.setText(message)

    def render(self, reply, message='', *, installed=None):
        old_state = self.state
        draft_enabled = self.enabled.isChecked()
        self.stop()
        self.state = reply.get('state', {})
        rows = sorted(reply.get('themes', []), key=lambda row: (row['name'].casefold(), row['id']))
        self.available = {row['id'] for row in rows}
        counts = Counter(row['name'] for row in rows)
        self.theme.blockSignals(True)
        self.theme.clear()
        for row in rows:
            title = row['name'] if counts[row['name']] == 1 else f"{row['name']} ({row['id']})"
            self.theme.addItem(title, row['id'])
        if self.state:
            current = self.state['theme']
            index = self.theme.findData(current)
            if index < 0:
                index = self.theme.count()
                self.theme.addItem(tr('{0} (nicht verfügbar)', current), current)
                self.theme.model().item(index).setEnabled(False)
            if installed in self.available and not self.state['themeLocked']:
                index = self.theme.findData(installed)
            self.theme.setCurrentIndex(index)
        self.theme.blockSignals(False)
        self.theme.setToolTip(self.theme.currentText())
        keep_draft = installed and self.state.get('token') == old_state.get('token')
        self.enabled.setChecked(draft_enabled if keep_draft else self.state.get('enabled', False))
        self.busy = self.writing = False
        self.controls(message if self.state else tr('Systemklänge konnten nicht geladen werden.'))

    def load(self, checked=False, *, message=''):
        self.stop()
        self.busy = True
        self.controls()
        self.worker.run(['--sound-themes'], lambda result: self.render(result, message))

    def choose_package(self):
        self.stop()
        pattern = tr('Klangpakete') + ' (*.zip *.tar *.tar.gz *.tgz *.tar.bz2 *.tbz2 *.tar.xz *.txz *.tar.zst)'
        path = choose_local_path(self, tr('Klangschema installieren'), '', pattern)
        if path:
            self.import_package(path)

    def import_package(self, path, *choice):
        self.writing = self.busy = True
        self.controls(tr('Klangpaket wird geprüft …'))

        def finish(message=''):
            self.busy = self.writing = False
            self.controls(message)

        def received(reply):
            installed = reply.get('installed')
            if installed:
                self.worker.run(['--sound-themes'], lambda data: self.render(
                    data, tr('Installiert. Mit „Übernehmen“ aktivierst du das Schema.'), installed=installed))
            elif 'themes' in reply:
                rows = reply['themes']
                counts = Counter(row['name'] for row in rows)
                labels = [row['name'] if counts[row['name']] == 1 else
                          f"{row['name']} ({row['key']})" for row in rows]
                label, ok = QInputDialog.getItem(self, tr('Klangschema installieren'),
                                                 tr('Welches Schema möchtest du installieren?'), labels, 0, False)
                if ok:
                    self.import_package(path, reply['token'], rows[labels.index(label)]['key'])
                else:
                    finish()
            else:
                reasons = {'exists': 'Dieses Klangschema ist bereits installiert.',
                           'active': 'Diese Kennung ist bereits als aktives Klangschema festgelegt.',
                           'changed': 'Die Paketdatei wurde geändert. Wähle sie erneut aus.',
                           'invalid-package': 'Das Paket enthält kein unterstütztes Klangschema.'}
                finish(tr(reasons.get(reply.get('error'), 'Das Klangschema konnte nicht installiert werden.')))

        self.worker.run(['--import-sound-package', path, *choice], received, timeout_ms=60000)

    def preview(self):
        if self.playing:
            self.stop()
            return
        self.playing = True
        self.listen.setText(tr('Anhalten'))
        def finished(reply):
            self.stop()
            self.controls('' if reply.get('played') else tr('Der Ton konnte nicht abgespielt werden.'))
        self.player.run(['--preview-sound-theme', self.theme.currentData()], finished)

    def save(self, checked=False, *, reset=False):
        self.stop()
        self.writing = self.busy = True
        self.controls(tr('Wird gespeichert …'))
        args = ['--reset-sound-theme', self.state['token']] if reset else [
            '--set-sound-theme', self.state['token'], str(int(self.enabled.isChecked())), self.theme.currentData()]
        def saved(reply):
            if 'state' in reply:
                self.render(reply, tr('Gespeichert.'))
                return
            reasons = {'locked': 'Diese Einstellung wird zentral verwaltet.',
                       'missing': 'Das Klangschema ist nicht mehr verfügbar.',
                       'changed': 'Die Vorgabe wurde inzwischen geändert. Prüfe den aktuellen Stand.',
                       'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.'}
            self.writing = False
            self.load(message=tr(reasons.get(reply.get('error'), 'Die Vorgabe konnte nicht gespeichert werden.')))
        self.worker.run(args, saved)
