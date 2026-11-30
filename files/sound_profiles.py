"""Inspect the available sound cards and explicitly apply one hardware profile."""
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QPushButton, QVBoxLayout, QWidget)

from lumen_i18n import tr
from settings_process import SettingsProcess
from tools_ui import label


def profile_name(profile):
    return tr('Aus') if profile['id'] == 'off' else profile['name'] or profile['id']


def selector(title):
    combo = QComboBox()
    combo.setAccessibleName(title)
    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(8)
    return combo


class CardProfileDialog(QDialog):
    confirmed = Signal(dict)

    def __init__(self, parent, card):
        super().__init__(parent)
        self.setWindowTitle(tr('Hardwareprofil ändern'))
        self.setWindowModality(Qt.WindowModal)
        self.worker = SettingsProcess(self, 'lumen-audio-devices')
        self.key = card['key']
        self.card = None
        self.writing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        self.name = label(card['name'], 'heading')
        layout.addWidget(self.name)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.profile = selector(tr('Hardwareprofil'))
        self.profile.setPlaceholderText(tr('Kein aktives Profil gemeldet'))
        form.addRow(tr('Hardwareprofil'), self.profile)
        layout.addLayout(form)
        self.status = label('', 'muted')
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Cancel)
        self.apply_button = self.buttons.button(QDialogButtonBox.Apply)
        self.apply_button.setText(tr('Anwenden'))
        self.buttons.button(QDialogButtonBox.Cancel).setText(tr('Abbrechen'))
        self.reload = self.buttons.addButton(tr('Neu laden'), QDialogButtonBox.ResetRole)
        self.reload.clicked.connect(self.load)
        self.apply_button.clicked.connect(self.apply)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.profile.currentIndexChanged.connect(self.select)
        self.show_card(card)
        self.setSizeGripEnabled(True)
        self.adjustSize()
        options = [self.profile.itemText(i) for i in range(self.profile.count())]
        longest = max((self.fontMetrics().horizontalAdvance(s) for s in options), default=0)
        margins = self.width() - self.profile.width()
        self.resize(max(self.width(), min(parent.window().width(), longest + margins + 48)), self.height())

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.LayoutRequest and self.isVisible():
            layout = self.layout()
            required = layout.totalHeightForWidth(self.width())
            if required > self.height():
                self.resize(self.width(), required)
        return handled

    def show_card(self, card):
        self.card = card
        self.name.setText(card['name'])
        self.profile.blockSignals(True)
        self.profile.clear()
        for profile in card['profiles']:
            name = profile_name(profile)
            if not profile['available']:
                name = tr('{0} (nicht verfügbar)').format(name)
            self.profile.addItem(name, profile['id'])
            item = self.profile.model().item(self.profile.count() - 1)
            item.setEnabled(profile['available'])
            item.setToolTip(name)
        self.profile.setCurrentIndex(self.profile.findData(card['active']))
        self.profile.blockSignals(False)
        self.profile.setEnabled(True)
        self.reload.hide()
        self.select()

    def select(self):
        key = self.profile.currentData()
        allowed = self.card and any(p['id'] == key and p['available'] for p in self.card['profiles'])
        self.apply_button.setEnabled(bool(allowed and not self.writing and key != self.card['active']))
        self.profile.setToolTip(self.profile.currentText())
        warning = self.apply_button.isEnabled() and key == 'off'
        self.status.setText(tr('Schaltet die Ein- und Ausgänge dieser Soundkarte aus.') if warning else '')
        self.status.setVisible(bool(warning))

    def message(self, text, retry=False):
        self.profile.setEnabled(False)
        self.apply_button.setEnabled(False)
        self.status.setText(text)
        self.status.show()
        self.reload.setVisible(retry)

    def load(self):
        if self.writing:
            return
        self.message(tr('Soundkarten werden gelesen …'))
        self.worker.run(['--cards'], self.loaded)

    def loaded(self, reply):
        if 'cards' in reply:
            card = next((c for c in reply['cards'] if c['key'] == self.key), None)
            if card:
                self.show_card(card)
                return
            self.message(tr('Diese Soundkarte ist nicht mehr verbunden.'), retry=True)
        else:
            self.message(tr('Soundkarten konnten nicht gelesen werden.'), retry=True)

    def apply(self):
        if not self.apply_button.isEnabled() or self.writing:
            return
        profile = self.profile.currentData()
        self.writing = True
        self.buttons.button(QDialogButtonBox.Cancel).setEnabled(False)
        self.message(tr('Hardwareprofil wird angewendet …'))
        self.worker.run(['--set-card-profile', self.key, self.card['stamp'], profile],
                        lambda reply: self.applied(reply, profile))

    def applied(self, reply, profile):
        self.writing = False
        self.buttons.button(QDialogButtonBox.Cancel).setEnabled(True)
        if any(c['key'] == self.key and c['active'] == profile for c in reply.get('cards', [])):
            self.confirmed.emit(reply)
            self.accept()
            return
        self.message({
            'changed': tr('Die Soundkarte hat sich geändert. Lade die Profile neu.'),
            'busy': tr('Eine Audioeinstellung wird bereits geändert.'),
        }.get(reply.get('error'), tr('Der Audioserver hat die Änderung nicht bestätigt.')), retry=True)
        self.reload.setFocus(Qt.OtherFocusReason)

    def reject(self):
        if not self.writing:
            super().reject()


class SoundProfiles(QWidget):
    changed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.worker = SettingsProcess(self, 'lumen-audio-devices')
        self.cards = []
        self.dialog = None
        self.card = selector(tr('Soundkarte'))
        self.state = label('')
        self.edit = QPushButton(tr('Profil ändern …'))
        self.edit.clicked.connect(self.open_editor)
        self.card.currentIndexChanged.connect(self.select)
        self.form = QFormLayout(self)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.form.addRow(tr('Soundkarte'), self.card)
        active = QHBoxLayout()
        active.setSpacing(8)
        active.addWidget(self.state)
        active.addWidget(self.edit)
        active.addStretch()
        self.form.addRow(tr('Aktives Profil'), active)

    def refresh(self):
        if self.isVisible() and self.dialog is None and self.worker.job is None and not self.card.view().isVisible():
            self.worker.run(['--cards'], self.read_finished)

    def read_finished(self, reply):
        if self.isVisible() and self.dialog is None and not self.card.view().isVisible():
            self.render(reply)

    def showEvent(self, event):
        super().showEvent(event)
        self.card.setEnabled(False)
        self.edit.setEnabled(False)
        self.state.setText(tr('Soundkarten werden gelesen …'))
        self.refresh()

    def hideEvent(self, event):
        self.worker.cancel()
        if self.dialog is not None:
            self.dialog.reject()
        super().hideEvent(event)

    def selected(self):
        index = self.card.currentIndex()
        return self.cards[index] if 0 <= index < len(self.cards) else None

    def render(self, reply):
        cards = reply.get('cards', [])
        if self.cards != cards:
            previous = self.card.currentData()
            self.cards = cards
            self.card.blockSignals(True)
            self.card.clear()
            for card in cards:
                self.card.addItem(card['name'], card['key'])
                self.card.setItemData(self.card.count() - 1, card['name'], Qt.ToolTipRole)
            index = self.card.findData(previous)
            self.card.setCurrentIndex(max(0, index) if cards else -1)
            self.card.blockSignals(False)
        self.card.setEnabled(bool(cards))
        self.edit.setVisible(bool(cards))
        self.select()
        if not cards:
            self.state.setText(tr('Keine Soundkarten verfügbar.') if 'cards' in reply else
                               tr('Soundkarten konnten nicht gelesen werden.'))

    def select(self):
        card = self.selected()
        self.card.setToolTip(self.card.currentText())
        active = next((profile_name(p) for p in card['profiles'] if p['id'] == card['active']), '') if card else ''
        self.state.setText((active or card['active'] or tr('Kein aktives Profil gemeldet')) if card else '')
        self.edit.setEnabled(bool(card and any(p['available'] and p['id'] != card['active']
                                                for p in card['profiles'])))

    def open_editor(self):
        card = self.selected()
        if self.dialog is not None or not card or not self.edit.isEnabled():
            return
        self.worker.cancel()
        self.dialog = CardProfileDialog(self, card)
        self.dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.dialog.confirmed.connect(self.confirmed)
        self.dialog.finished.connect(self.closed)
        self.dialog.open()

    def confirmed(self, reply):
        self.render(reply)
        self.changed.emit()

    def closed(self, result):
        self.dialog = None
        if result == QDialog.Rejected:
            self.refresh()
