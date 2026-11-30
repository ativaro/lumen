"""Pointer appearance in Desktop settings. Preview selections before applying them."""
import base64
from lumen_file_picker import choose_local_path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QComboBox, QInputDialog, QMessageBox, QFormLayout, QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)
from lumen_i18n import tr
from settings_process import SettingsProcess


class CursorSettings(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.backend = SettingsProcess(self, 'lumen-cursors')
        self.preview = SettingsProcess(self, 'lumen-cursors')
        self.state = {}
        self.undo_state = None
        self.installed_ids = set()
        self.removable = {}
        self.can_install = False
        self.busy = False
        self.stale = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.theme = QComboBox()
        self.size = QComboBox()
        self.theme.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for widget, title in [(self.theme, tr('Zeigerdesign')), (self.size, tr('Zeigergröße'))]:
            widget.setAccessibleName(title)
            form.addRow(title, widget)
        layout.addLayout(form)

        row = QHBoxLayout()
        self.samples = []
        for title in (tr('Pfeil'), tr('Textauswahl'), tr('Link')):
            column = QVBoxLayout()
            sample = QLabel()
            sample.setAlignment(Qt.AlignCenter)
            sample.setAccessibleName(tr('Vorschau: {0}', title))
            sample.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self.samples.append(sample)
            column.addWidget(sample, 1)
            caption = QLabel(title, alignment=Qt.AlignCenter)
            column.addWidget(caption)
            row.addLayout(column, 1)
        layout.addLayout(row)
        actions = QHBoxLayout()
        self.apply = QPushButton(tr('Übernehmen'))
        self.undo = QPushButton(tr('Rückgängig'))
        self.reload = QPushButton(tr('Neu laden'))
        for button in (self.apply, self.undo, self.reload):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        library = QHBoxLayout()
        self.install = QPushButton(tr('Design installieren …'))
        self.remove = QPushButton(tr('Design entfernen …'))
        for button, action in ((self.install, self.choose_package), (self.remove, self.confirm_removal)):
            button.setAutoDefault(False)
            button.clicked.connect(action)
            library.addWidget(button)
        library.addStretch()
        layout.addLayout(library)
        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.timer = QTimer(self, singleShot=True, interval=65)
        self.timer.timeout.connect(self.show_preview)
        self.theme.currentIndexChanged.connect(self.changed)
        self.size.currentIndexChanged.connect(self.changed)
        self.apply.clicked.connect(lambda: self.save(self.selection()))
        self.undo.clicked.connect(self.restore)
        self.reload.clicked.connect(self.load)
        self.controls()

    def selection(self):
        return self.theme.currentData(), self.size.currentData()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy and (not self.state or not self.dirty()):
            self.load()

    def dirty(self):
        return self.selection() != (self.state.get('theme'), self.state.get('size'))

    def controls(self):
        ready = bool(self.state) and not self.busy and not self.stale
        self.theme.setEnabled(ready and not self.state.get('themeLocked'))
        self.size.setEnabled(ready and not self.state.get('sizeLocked'))
        self.apply.setEnabled(ready and self.dirty() and self.theme.currentData() is not None)
        self.undo.setVisible(self.undo_state is not None)
        self.undo.setEnabled(ready and not self.dirty())
        writable = ready and not self.state.get('themeLocked')
        self.install.setEnabled(writable and self.can_install)
        self.remove.setEnabled(writable and self.theme.currentData() in self.removable)
        self.remove.setToolTip(tr('In Lumen installierte Designs können entfernt werden, sobald sie nicht mehr verwendet werden.'))
        self.reload.setEnabled(not self.busy)

    def load(self, _checked=False, message='', selected=None):
        self.busy = True
        self.controls()
        self.backend.run(['--list'], lambda data: self.loaded(data, message, selected))

    def loaded(self, data, message, selected=None):
        state = data.get('state', {})
        same_state = self.state == state
        if not same_state:
            self.undo_state = None
        self.state = state
        self.theme.clear()
        self.size.clear()
        themes = data.get('themes', [])
        self.installed_ids = {theme['id'] for theme in themes}
        self.can_install = data.get('canInstall', False)
        self.removable = {theme['id']: theme['removal'] for theme in themes if theme.get('removal')}
        if self.undo_state and self.undo_state['ownTheme'] and self.undo_state['theme'] not in self.installed_ids:
            self.undo_state = None
        if state:
            current = state['theme']
            for theme in sorted(data['themes'], key=lambda v: v['name'].casefold()):
                title = tr('Systemvorgabe') if theme['id'] == 'default' else theme['name']
                self.theme.addItem(title, theme['id'])
            index = self.theme.findData(current)
            if index < 0:
                self.theme.addItem(tr('{0} (nicht installiert)', current), current)
                index = self.theme.count() - 1
            pending_theme, pending_size = selected if selected and same_state else (None, None)
            self.theme.setCurrentIndex(self.theme.findData(pending_theme) if pending_theme in self.installed_ids else index)
            for size in sorted({0, 16, 24, 32, 36, 48, 64, 72, 96, 128, state['size']}):
                self.size.addItem(f'{size} px' if size > 0 else tr('Automatisch'), size)
            size_index = self.size.findData(pending_size)
            self.size.setCurrentIndex(size_index if size_index >= 0 else self.size.findData(state['size']))
        self.busy = self.stale = False
        self.status.setText(message if state else tr('Mauszeiger-Einstellungen sind nicht verfügbar.'))
        if state and (state['sizeLocked'] or state['themeLocked']):
            self.status.setText(tr('Zentral verwaltete Werte sind gesperrt.'))
        self.changed()

    def changed(self, *_):
        if self.busy:
            return
        self.preview.cancel()
        self.timer.stop()
        if self.state:
            self.timer.start()
        else:
            for sample in self.samples:
                sample.clear()
        self.controls()

    def show_preview(self):
        theme, size = self.selection()
        self.preview.run(['--preview'], self.draw, payload=dict(theme=theme, size=size))

    def draw(self, reply):
        for index, sample in enumerate(self.samples):
            pixmap = QPixmap()
            images = reply.get('images', [])
            if index < len(images) and pixmap.loadFromData(base64.b64decode(images[index]), 'PNG'):
                sample.setPixmap(pixmap)
                sample.setToolTip('')
            else:
                sample.setText('—')
                sample.setToolTip(tr('Keine Vorschau für diesen Zeiger vorhanden.'))

    def choose_package(self):
        formats = tr('Xcursor-Pakete mit Rasterzeigern') + ' (*.zip *.tar *.tar.gz *.tgz *.tar.xz *.txz *.tar.bz2 *.tbz2 *.tar.zst)'
        path = choose_local_path(self, tr('Zeigerdesign installieren'), '', formats)
        if path:
            self.install_package(path)

    def install_package(self, path, **choice):
        self.busy = True
        self.controls()
        self.status.setText(tr('Zeigerpaket wird geprüft …'))

        def finished(reply):
            if reply.get('installed'):
                self.load(message=tr('Design installiert. Mit „Übernehmen“ aktivierst du es.'),
                          selected=(reply['installed'], self.size.currentData()))
                return
            if reply.get('themes'):
                rows = reply['themes']
                labels = [f"{row['name']} · {row['key'] or row['id']}" for row in rows]
                label, ok = QInputDialog.getItem(self, tr('Zeigerdesign installieren'),
                                                 tr('Welches Design möchtest du installieren?'), labels, 0, False)
                if ok:
                    self.install_package(path, token=reply['token'], key=rows[labels.index(label)]['key'])
                    return
                self.busy = False
                self.controls()
                self.status.clear()
                return
            self.library_error(reply)
        self.backend.run(['--install'], finished, timeout_ms=60000, payload=dict(path=path, **choice))

    def confirm_removal(self):
        theme = self.theme.currentData()
        token = self.removable.get(theme)
        if not token:
            return
        question = tr('„{0}“ in den Papierkorb verschieben?', self.theme.currentText())
        if QMessageBox.question(self, tr('Zeigerdesign entfernen'), question,
                                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return
        self.busy = True
        self.controls()

        def finished(reply):
            if reply.get('removed'):
                self.load(message=tr('Zeigerdesign in den Papierkorb verschoben.'))
            else:
                self.library_error(reply)
        self.backend.run(['--remove'], finished, payload=dict(theme=theme, token=token))

    def library_error(self, reply):
        reasons = {'exists': 'Ein Design mit dieser Kennung ist bereits vorhanden.',
                   'protected': 'Dieses Design wird verwendet oder ist systemweit installiert.',
                   'invalid-package': 'Keine nutzbaren Rasterzeiger gefunden. Für reine SVG-Designs öffne „Weitere Zeigerdesigns beziehen“.',
                   'locked': 'Diese Einstellung wird zentral verwaltet.',
                   'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
                   'changed': 'Die Auswahl hat sich geändert. Wähle das Design erneut aus.'}
        self.load(message=tr(reasons.get(reply.get('error'), 'Die Zeigerdesigns konnten nicht geändert werden.')),
                  selected=self.selection())

    def restore(self):
        if self.undo_state:
            self.save((self.undo_state['theme'], self.undo_state['size']), restore=self.undo_state)

    def save(self, values, restore=None):
        if self.busy or self.stale or not self.state or not values:
            return
        previous = self.state.copy()
        self.busy = True
        self.controls()
        def finished(reply):
            self.busy = False
            if 'state' in reply:
                self.state = reply['state']
                can_restore_theme = (not previous['ownTheme'] or previous['theme'] in self.installed_ids
                                     or previous['theme'] == self.state['theme'])
                can_restore_size = (not previous['ownSize'] or 0 <= previous['size'] <= 512
                                    or previous['size'] == self.state['size'])
                self.undo_state = previous if not restore and can_restore_theme and can_restore_size else None
                message = tr('Mauszeiger übernommen.') if reply.get('notified') else tr('Gespeichert. Einige Anwendungen übernehmen den Zeiger erst beim nächsten Start.')
                self.load(message=message)
                return
            error = reply.get('error')
            self.stale = error in ('changed', 'locked', 'missing')
            self.status.setText(tr({
                'changed': 'Die Zeigereinstellungen wurden inzwischen geändert. Lade sie neu.',
                'locked': 'Diese Einstellung wird zentral verwaltet.',
                'missing': 'Das Zeigerdesign ist nicht mehr installiert. Lade die Liste neu.',
                'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
            }.get(error, 'Der Mauszeiger konnte nicht übernommen werden.')))
            self.controls()
        payload = dict(before=self.state, theme=values[0], size=values[1])
        if restore:
            payload.update(inheritTheme=not restore['ownTheme'], inheritSize=not restore['ownSize'])
        self.backend.run(['--apply'], finished, payload=payload)
