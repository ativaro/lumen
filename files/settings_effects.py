"""Manage the compositor's installed desktop effects from Lumen Settings."""
import shutil

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QToolButton,
                               QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from lumen_i18n import tr, worker_process
from lumen_launch import executable
from settings_process import SettingsProcess


class EffectList(QTreeWidget):
    def sizeHint(self):
        size = super().sizeHint()
        rows = [i for i in range(self.topLevelItemCount()) if not self.topLevelItem(i).isHidden()][:6]
        height = sum(self.sizeHintForRow(i) for i in rows)
        size.setHeight(self.header().sizeHint().height() + max(height, self.fontMetrics().height()) + 2 * self.frameWidth())
        return size


class DesktopEffects(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-colors')
        self.refresh_timer = QTimer(self, singleShot=True, interval=1200)
        self.refresh_timer.timeout.connect(self.refresh_live_state)
        self.effects = {}
        self.feedback = ''
        self.session = self.busy = self.writing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        filters = QHBoxLayout()
        self.search = QLineEdit(clearButtonEnabled=True)
        self.search.setPlaceholderText(tr('Effekte suchen …'))
        self.search.setAccessibleName(tr('Effekte suchen'))
        filters.addWidget(self.search, 1)
        self.filter = QComboBox()
        self.filter.setAccessibleName(tr('Effekte filtern'))
        for label, key in [('Verfügbare Effekte', 'supported'), ('Geladene Effekte', 'loaded'), ('Alle Effekte', 'all')]:
            self.filter.addItem(tr(label), key)
        filters.addWidget(self.filter)
        more = QToolButton()
        more.setText('…')
        more.setAccessibleName(tr('Weitere Aktionen'))
        more.setToolTip(tr('Weitere Aktionen'))
        more.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(more)
        self.reload = menu.addAction(tr('Neu laden'))
        if shutil.which('knewstuff-dialog6'):
            menu.addAction(tr('Weitere Effekte beziehen …'), self.open_catalogue)
        more.setMenu(menu)
        filters.addWidget(more)
        layout.addLayout(filters)
        self.list = EffectList(rootIsDecorated=False, uniformRowHeights=True)
        self.list.setHeaderLabels([tr('Effekt'), tr('Zustand')])
        self.list.setAccessibleName(tr('Arbeitsflächeneffekte'))
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        layout.addWidget(self.list, 1)
        self.description = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.description)
        actions = QHBoxLayout()
        self.toggle = QPushButton()
        self.toggle.setObjectName('primary')
        self.reset = QPushButton(tr('Systemvorgabe verwenden'))
        self.configure = QPushButton(tr('Effekt einstellen …'))
        for button in (self.toggle, self.reset, self.configure):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self.status)
        self.search.textChanged.connect(self.filter_rows)
        self.filter.currentIndexChanged.connect(self.filter_rows)
        self.list.currentItemChanged.connect(self.controls)
        self.toggle.clicked.connect(self.toggle_effect)
        self.reset.clicked.connect(lambda: self.save('default'))
        self.configure.clicked.connect(self.configure_effect)
        self.reload.triggered.connect(self.load)
        self.controls()

    def current(self):
        item = self.list.currentItem()
        return self.effects.get(item.data(0, Qt.UserRole), {}) if item else {}

    def showEvent(self, event):
        super().showEvent(event)
        if not self.busy:
            self.load()

    def refresh_live_state(self):
        if self.isVisible() and not self.busy:
            self.load(message=self.feedback)

    def load(self, checked=False, *, message=''):
        self.refresh_timer.stop()
        self.busy = True
        self.controls()
        self.worker.run(['--effects'], lambda reply: self.render(reply, message))

    def render(self, reply, message=''):
        selected = self.current().get('id')
        self.effects = reply.get('effects', {})
        self.session = reply.get('session', False)
        self.busy = self.writing = False
        self.list.blockSignals(True)
        self.list.clear()
        for effect in sorted(self.effects.values(), key=lambda e: e['name'].casefold()):
            if effect['loaded'] is True:
                state = tr('Geladen')
            elif not self.session:
                state = tr('Sitzung nicht erreichbar')
            elif not effect['supported']:
                state = tr('Nicht unterstützt')
            else:
                state = tr('Aus')
            item = QTreeWidgetItem(self.list, [effect['name'], state])
            item.setData(0, Qt.UserRole, effect['id'])
            item.setToolTip(0, effect['name'] + ' · ' + effect['category'])
            if effect['id'] == selected:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.feedback = message or ('' if self.session else tr('Die Effekte der laufenden Sitzung sind nicht erreichbar.'))
        self.feedback_query = (self.search.text(), self.filter.currentData())
        self.filter_rows()

    def filter_rows(self, *_):
        query = self.search.text().strip().casefold()
        mode = self.filter.currentData()
        first = None
        for i in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(i)
            effect = self.effects[item.data(0, Qt.UserRole)]
            visible = (mode != 'loaded' or effect['loaded'] is True) and (mode != 'supported' or effect['supported'])
            if query:
                visible = visible and any(query in effect[key].casefold() for key in ('id', 'name', 'description', 'category'))
            item.setHidden(not visible)
            if visible and first is None:
                first = item
        selected = self.list.currentItem()
        if not selected or selected.isHidden():
            self.list.setCurrentItem(first)
        if (self.search.text(), mode) != getattr(self, 'feedback_query', None) and self.session:
            self.feedback = ''
        self.list.updateGeometry()
        self.message(self.feedback or ('' if first else tr('Keine passenden Effekte.')))
        self.controls()

    @staticmethod
    def enabled(effect):
        return effect['enabled'] == 1 or (effect['enabled'] < 0 and effect['loaded'] is True)

    def controls(self, *_):
        effect = self.current()
        ready = bool(effect and self.session and not self.busy)
        on = bool(effect and self.enabled(effect))
        self.toggle.setText(tr('Ausschalten') if on else tr('Einschalten'))
        self.toggle.setEnabled(bool(ready and not effect['locked'] and (on or effect['supported'])))
        self.reset.setEnabled(bool(ready and not effect['locked'] and effect['choice'] != 'default'))
        self.configure.setVisible(bool(effect.get('configurable')))
        self.configure.setEnabled(ready)
        self.reload.setEnabled(not self.busy)
        self.list.setEnabled(not self.writing)
        hints = []
        if effect:
            hints.append(tr({'default': 'Folgt der Systemvorgabe.', 'on': 'Zum Laden eingestellt.',
                             'off': 'Zum Ausschalten eingestellt.'}[effect['choice']]))
            if effect['locked']:
                hints.append(tr('Diese Einstellung wird zentral verwaltet.'))
            elif effect['group'] and not on:
                peers = [e['name'] for e in self.effects.values() if e['group'] == effect['group']
                         and e['id'] != effect['id'] and self.enabled(e)]
                if peers:
                    hints.append(tr('Beim Einschalten wird abgelöst: {names}.').format(names=', '.join(peers)))
        self.description.setText(' · '.join(filter(None, (effect.get('description'), ' '.join(hints)))))
        self.description.setVisible(bool(hints))

    def message(self, text):
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def toggle_effect(self):
        effect = self.current()
        if effect:
            self.save('off' if self.enabled(effect) else 'on')

    def save(self, choice):
        effect = self.current()
        if not effect or self.busy:
            return
        self.refresh_timer.stop()
        self.busy = self.writing = True
        self.controls()
        def saved(reply):
            if 'effects' in reply:
                message = tr('Übernommen.') if reply.get('confirmed') else tr('Gespeichert. Der Desktop hat den Wechsel noch nicht bestätigt.')
                follows_hardware = choice == 'default' and effect['default'] == -1
                self.render(reply, tr('Systemvorgabe gespeichert.') if follows_hardware else message)
                if follows_hardware or not reply.get('confirmed'):
                    self.refresh_timer.start()
            else:
                reason = {'locked': 'Eine betroffene Einstellung wird zentral verwaltet.',
                          'changed': 'Die Vorgabe wurde inzwischen geändert. Prüfe den aktuellen Stand.',
                          'unsupported': 'Dieser Effekt wird in der Sitzung nicht unterstützt.',
                          'busy': 'Ein anderes Fenster speichert gerade. Versuche es gleich erneut.'}
                self.load(message=tr(reason.get(reply.get('error'), 'Der Effekt konnte nicht geändert werden.')))
        self.worker.run(['--effect-apply'], saved, payload={'id':effect['id'], 'stamp':effect['stamp'], 'choice':choice})

    def configure_effect(self):
        effect = self.current()
        if not effect.get('configurable'):
            return
        try:
            program = executable('lumen-color-platform')
            job = worker_process(self)
            job.setProgram(program)
            job.setArguments(['--effect-settings', effect['id']])
            started = job.startDetached()
            job.deleteLater()
        except FileNotFoundError:
            started = False
        if not started:
            self.message(tr('Die Effekteinstellungen konnten nicht geöffnet werden.'))

    def open_catalogue(self):
        started, _ = QProcess.startDetached('knewstuff-dialog6', ['kwineffect.knsrc'])
        if not started:
            self.message(tr('Der Effektkatalog konnte nicht geöffnet werden.'))
