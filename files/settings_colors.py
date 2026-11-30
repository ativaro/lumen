"""Desktop palette selection inside Panorama settings."""
from collections import Counter
from pathlib import Path
from shutil import which
from lumen_file_picker import choose_local_path
from PySide6.QtCore import QProcess, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (QColorDialog, QComboBox, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton, QVBoxLayout, QWidget)
from lumen_i18n import tr
from settings_color_variant import ColorVariant, scheme_error
from settings_process import SettingsProcess
from settings_palette_editor import PaletteEditor


class SystemColors(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.backend = SettingsProcess(self, 'lumen-colors')
        self.preview = SettingsProcess(self, 'lumen-colors')
        self.state = {}
        self.schemes = {}
        self.wallpaper = ''
        self.custom = '#3584e4'
        self.confirmed = None
        self.loading = False
        self.stale = False
        self.writing = False
        self.timer = QTimer(self, singleShot=True, interval=100)
        self.timer.timeout.connect(self.render)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.scheme = QComboBox()
        self.manage = QPushButton(tr('Verwalten'))
        self.manage.setAccessibleName(tr('Farbschemata verwalten'))
        menu = QMenu(self.manage)
        self.variant = menu.addAction(tr('Farbvariante erstellen …'), self.edit_scheme)
        menu.addAction(tr('Aus Datei hinzufügen …'), self.import_scheme)
        self.export = menu.addAction(tr('Als Datei exportieren …'), self.export_scheme)
        self.remove = menu.addAction(tr('Farbschema in den Papierkorb verschieben …'), self.remove_scheme)
        menu.addSeparator()
        self.editor = menu.addAction(tr('Farbschema bearbeiten …'), self.open_editor)
        self.online = menu.addAction(tr('Weitere Farbschemata beziehen …'),
                                     lambda: self.open_external('knewstuff-dialog6', ['colorschemes.knsrc']))
        self.manage.setMenu(menu)
        schemes = QHBoxLayout()
        schemes.addWidget(self.scheme, 1)
        schemes.addWidget(self.manage)
        self.mode = QComboBox()
        self.mode.addItem(tr('Aus dem Farbschema'), 'scheme')
        self.mode.addItem(tr('Eigene Farbe'), 'custom')
        self.mode.addItem(tr('Vom Hintergrundbild'), 'wallpaper')
        self.pick = QPushButton()
        self.pick.clicked.connect(self.choose_color)
        scheme_label = QLabel(tr('Farbschema'))
        scheme_label.setBuddy(self.scheme)
        form.addRow(scheme_label, schemes)
        form.addRow(tr('Akzentfarbe'), self.mode)
        form.addRow('', self.pick)
        layout.addLayout(form)

        self.sample = QFrame()
        self.sample.setObjectName('schemeSample')
        self.sample.setAccessibleName(tr('Farbvorschau'))
        policy = self.sample.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.sample.setSizePolicy(policy)
        samples = QVBoxLayout(self.sample)
        samples.setContentsMargins(20, 16, 20, 16)
        self.sample_name = QLabel(' ')
        self.sample_name.setTextFormat(Qt.PlainText)
        self.sample_name.setWordWrap(True)
        self.sample_name.setObjectName('schemeTitle')
        self.sample_selection = QLabel(tr('Ausgewählter Text'))
        self.sample_selection.setObjectName('schemeSelection')
        samples.addWidget(self.sample_name)
        samples.addWidget(self.sample_selection, 0, Qt.AlignLeft)
        layout.addWidget(self.sample)

        actions = QHBoxLayout()
        self.apply = QPushButton(tr('Systemfarben übernehmen'))
        self.apply.setObjectName('primary')
        self.reload = QPushButton(tr('Neu laden'))
        self.apply.clicked.connect(self.save)
        self.reload.clicked.connect(self.load)
        for control in (self.apply, self.reload):
            actions.addWidget(control)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        self.scheme.currentIndexChanged.connect(self.changed)
        self.mode.currentIndexChanged.connect(self.changed)
        self.controls()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.state and not self.loading:
            self.load()

    def load(self):
        if self.loading:
            return
        self.loading = True
        self.controls()
        self.backend.run(['--list'], self.loaded)

    def loaded(self, reply, added=None, edited=False):
        self.loading = False
        self.stale = False
        self.state = reply.get('state') or {}
        self.schemes = {s['id']: s for s in reply.get('schemes', [])}
        self.wallpaper = reply.get('wallpaper', '')
        self.custom = (self.state.get('color') if self.state.get('mode') == 'custom'
                       else self.state.get('last')) or '#3584e4'
        self.scheme.blockSignals(True)
        self.scheme.clear()
        names = Counter(s['name'] for s in self.schemes.values())
        for item in sorted(self.schemes.values(), key=lambda s: (s['name'].casefold(), s['id'])):
            name = item['name']
            self.scheme.addItem(name if names[name] == 1 else f"{name} ({item['id']})", item['id'])
        self.scheme.setCurrentIndex(self.scheme.findData(added or self.state.get('scheme')))
        self.scheme.blockSignals(False)
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(self.mode.findData('scheme' if added else self.state.get('mode', 'scheme')))
        self.mode.blockSignals(False)
        self.status.setText('')
        if not self.state:
            self.status.setText(tr('Systemfarben konnten nicht gelesen werden.'))
        elif self.state.get('locked'):
            self.status.setText(tr('Diese Einstellung wird zentral verwaltet.'))
        elif self.scheme.currentIndex() < 0:
            self.status.setText(tr('Das bisherige Farbschema fehlt. Wähle ein installiertes Schema.'))
        elif added:
            self.status.setText(tr('Farbschema gespeichert. Du kannst es jetzt übernehmen.') if edited else
                                tr('Farbschema hinzugefügt. Du kannst es jetzt übernehmen.'))
        self.changed()

    def added(self, reply):
        scheme = reply.get('scheme')
        if scheme:
            self.backend.run(['--list'], lambda state: self.loaded(state, scheme))
        else:
            self.loading = False
            self.status.setText(scheme_error(reply.get('error')))
            self.controls()

    def import_scheme(self):
        path = choose_local_path(self, tr('Farbschema hinzufügen'), '',
                                 tr('Farbschemata (*.colors)'))
        if path:
            self.loading = True
            self.controls()
            self.backend.run(['--scheme-import'], self.added, payload={'path': path})

    def edit_scheme(self):
        item = self.schemes.get(self.scheme.currentData())
        if not item:
            return
        self.loading = True
        self.controls()
        base = {'scheme': item['id'], 'file': item['file']}
        def ready(reply):
            palette = reply.get('palette', {})
            if all(QColor(palette.get(k, '')).isValid() for k in ('window', 'text', 'selection', 'selectedText')):
                editor = ColorVariant(self, base, palette)
                editor.exec()
                created = editor.created
                editor.deleteLater()
                if created:
                    self.added({'scheme': created})
                    return
            else:
                self.status.setText(tr('Die Vorschau ist nicht verfügbar. Lade die Farbschemata neu.'))
            self.loading = False
            self.controls()
            self.timer.start()
        self.backend.run(['--scheme-palette'], ready, payload=base)

    def open_editor(self):
        item = self.schemes.get(self.scheme.currentData())
        if not item:
            return
        base = {'scheme': item['id'], 'file': item['file']}
        if self.remove.isEnabled():
            base['removal'] = item['removal']
        self.loading = True
        self.controls()

        def ready(reply):
            if 'entries' in reply:
                editor = PaletteEditor(self, base, reply['entries'])
                editor.exec()
                created = editor.created
                editor.deleteLater()
                if created:
                    self.backend.run(['--list'], lambda state: self.loaded(state, created, edited=created == base['scheme']))
                    return
            else:
                self.status.setText(scheme_error(reply.get('error')))
            self.loading = False
            self.controls()

        self.backend.run(['--scheme-details'], ready, payload=base)

    def open_external(self, program, args):
        started, _ = QProcess.startDetached(program, args)
        self.status.setText(tr('Nach Änderungen hier „Neu laden“ wählen.') if started
                            else tr('Das Programm konnte nicht geöffnet werden.'))

    def confirm(self, title, message):
        box = QMessageBox(QMessageBox.Question, title, '', QMessageBox.Yes | QMessageBox.Cancel, self)
        # Applying a system palette can change the defaults for new top-level dialogs.
        # Keep the confirmation legible in the theme of the settings panel.
        background = self.palette().color(QPalette.Window).name()
        foreground = self.palette().color(QPalette.WindowText).name()
        box.setStyleSheet(f'QMessageBox {{ background-color: {background}; }} QLabel {{ color: {foreground}; }}')
        box.setTextFormat(Qt.PlainText)
        box.setText(message)
        box.setDefaultButton(QMessageBox.Cancel)
        return box.exec() == QMessageBox.Yes

    def export_scheme(self):
        item = self.schemes.get(self.scheme.currentData())
        if not item:
            return
        documents = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        suggested = Path(documents) / (item['id'] + '.colors')
        path = choose_local_path(self, tr('Farbschema exportieren'), str(suggested),
                                 tr('Farbschemata (*.colors)'), mode='save', confirm_overwrite=False)
        if path:
            if not path.endswith('.colors'):
                path += '.colors'
            self.change_library('--scheme-export', {'scheme': item['id'], 'file': item['file'], 'path': path})

    def remove_scheme(self):
        item = self.schemes.get(self.scheme.currentData())
        if item and self.remove.isEnabled() and self.confirm(tr('Farbschema entfernen'),
                tr('„{0}“ in den Papierkorb verschieben?', self.scheme.currentText())):
            self.change_library('--scheme-remove', {'scheme': item['id'], 'file': item['file'],
                                                    'removal': item['removal']})

    def change_library(self, op, request):
        self.loading = self.writing = True
        self.controls()

        def finished(reply):
            if 'overwrite' in reply:
                if self.confirm(tr('Datei ersetzen'), tr('Die vorhandene Datei „{0}“ ersetzen?', Path(request['path']).name)):
                    self.change_library(op, {**request, 'overwrite': reply['overwrite']})
                    return
                self.loading = self.writing = False
                self.controls()
                return
            if 'removed' in reply:
                def refresh(result):
                    self.writing = False
                    self.loaded(result)
                    if self.state:
                        self.status.setText(tr('Farbschema in den Papierkorb verschoben.'))
                self.backend.run(['--list'], refresh)
                return
            self.loading = self.writing = False
            if 'exported' in reply:
                self.status.setText(tr('Farbschema exportiert.'))
            else:
                self.status.setText(scheme_error(reply.get('error')))
            self.controls()
        self.backend.run([op], finished, payload=request)

    def selection(self):
        mode = self.mode.currentData()
        entry = self.schemes.get(self.scheme.currentData())
        if not entry or not self.state:
            return None
        color = ''
        if mode == 'custom':
            color = self.custom
        elif mode == 'wallpaper':
            color = self.wallpaper or (self.state['color'] if self.state['mode'] == mode else '')
            if not color:
                return None
        return dict(scheme=entry['id'], file=entry['file'], stamp=self.state['stamp'], mode=mode, color=color)

    def changed(self):
        self.confirmed = None
        self.sample.hide()
        self.pick.setVisible(self.mode.currentData() == 'custom')
        self.pick.setText(tr('Farbe wählen … {0}', self.custom.upper()))
        if self.mode.currentData() == 'wallpaper' and not self.selection() and self.state:
            self.status.setText(tr('Der Desktop liefert gerade keine Hintergrundfarbe.'))
        elif self.status.text() in (tr('Der Desktop liefert gerade keine Hintergrundfarbe.'),
                                    tr('Systemfarben übernommen.'),
                                    tr('Die Vorschau ist nicht verfügbar. Lade die Farbschemata neu.')):
            self.status.clear()
        self.controls()
        self.timer.start()

    def choose_color(self):
        color = QColorDialog.getColor(QColor(self.custom), self, tr('Akzentfarbe wählen'))
        if color.isValid():
            self.custom = color.name()
            self.changed()

    def controls(self):
        enabled = bool(self.state) and not self.loading and not self.stale
        for control in (self.scheme, self.mode, self.pick):
            control.setEnabled(enabled)
        self.reload.setEnabled(not self.loading)
        self.manage.setEnabled(not self.loading)
        item = self.schemes.get(self.scheme.currentData(), {})
        self.variant.setEnabled(enabled and bool(item))
        self.export.setEnabled(enabled and bool(item))
        self.remove.setEnabled(bool(enabled and item.get('removal') and item['id'] != self.state.get('scheme')
                                    and not self.state.get('locked')))
        self.editor.setEnabled(enabled and bool(item))
        self.online.setEnabled(bool(which('knewstuff-dialog6')))
        target = self.selection()
        dirty = target and any(target[key] != self.state[key] for key in ('scheme', 'mode', 'color'))
        self.apply.setEnabled(bool(enabled and not self.state.get('locked') and dirty and self.confirmed == target))

    def render(self):
        target = self.selection()
        if not target or self.preview.job is not None or self.loading:
            return

        def drawn(reply):
            if target != self.selection():
                self.timer.start()
                return
            palette = reply.get('palette', {})
            values = [QColor(palette.get(key, '')) for key in ('window', 'text', 'selection', 'selectedText')]
            if not all(c.isValid() for c in values):
                self.status.setText(tr('Die Vorschau ist nicht verfügbar. Lade die Farbschemata neu.'))
                self.confirmed = None
            else:
                window, text, accent, selected = (c.name() for c in values)
                self.sample.setStyleSheet(
                    f'QFrame#schemeSample {{ background-color: {window}; border: 1px solid palette(mid); border-radius: 8px; }}'
                    f'QLabel#schemeTitle {{ color: {text}; background-color: {window}; }}'
                    f'QLabel#schemeSelection {{ color: {selected}; background-color: {accent}; padding: 3px 7px; }}')
                self.sample_name.setText(self.scheme.currentText())
                self.sample.show()
                self.confirmed = target
            self.controls()
        self.preview.run(['--preview'], drawn, payload=target)

    def save(self):
        target = self.selection()
        if not self.apply.isEnabled() or target != self.confirmed:
            return
        self.loading = True
        self.controls()
        def saved(reply):
            self.loading = False
            if reply.get('state'):
                self.state = reply['state']
                self.confirmed = None
                self.status.setText(tr('Systemfarben übernommen.'))
                self.timer.start()
            else:
                code = reply.get('error')
                self.stale = code in ('changed', 'missing', 'locked', 'write')
                self.status.setText(tr({
                    'changed': 'Die Farben wurden inzwischen geändert. Lade sie neu.',
                    'missing': 'Das Farbschema wurde entfernt. Lade die Liste neu.',
                    'locked': 'Diese Einstellung wird zentral verwaltet.',
                    'wallpaper': 'Der Desktop liefert gerade keine Hintergrundfarbe.',
                    'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.',
                }.get(code, 'Der Desktop hat die Farbänderung nicht bestätigt.')))
            self.controls()
        self.backend.run(['--apply'], saved, timeout_ms=12000, payload=target)
