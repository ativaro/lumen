"""Native personality editor with local, illustrative preview. The catalogue, the profiles and the preview
come from the service (`persona.*`, native/service/README.md); the view keeps the QSettings."""
import json
from PySide6.QtCore import QObject, Qt, QThreadPool, Signal, Slot
from PySide6.QtWidgets import QWidget, QVBoxLayout, QFormLayout, QComboBox, QLineEdit, QPushButton, QCheckBox, QMessageBox
from lumen_i18n import tr
from lumen_service import persona_catalogue, persona_preview
from settings_navigation import Details, label
from desktop_design import PAGE_SPACING, panorama_page, scroll_past, settings_rows


def load(settings):
    """The profile the stored `personaProfile` stands for."""
    settings.sync()
    raw = settings.value('personaProfile', '{}')
    return persona_preview(raw if isinstance(raw, str) else '')['profile']


def editor_data(raw):
    from lumen_connect import read_config
    catalogue = persona_catalogue()
    preview = persona_preview(raw if isinstance(raw, str) else '')
    error = ''
    try:
        connection = read_config()
    except FileNotFoundError:
        connection = None
    except (OSError, ValueError):
        connection = None
        error = tr('Persona- oder Serverbindung nicht lesbar. Bitte Einstellungen prüfen.')
    return catalogue, preview, connection, error


class PersonaLoad(QObject):
    finished = Signal(object)

    def __init__(self, raw, override):
        super().__init__()
        self.raw, self.override = raw, override

    def run(self):
        try:
            result = editor_data(self.raw)
        except (OSError, ValueError):
            result = None
        self.finished.emit(result)


class PersonaSettingsPage(QWidget):
    """Load on first appearance and keep the same editor across navigation."""
    saved = Signal()

    def __init__(self, settings, voice_callback, parent=None):
        super().__init__(parent)
        self.settings, self.voice_callback = settings, voice_callback
        self.job = self.editor = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(PAGE_SPACING)
        outer.setAlignment(Qt.AlignTop)
        self.status = label('', 'settingsDescription')
        self.retry = QPushButton(tr('Erneut versuchen'))
        self.retry.setAutoDefault(False)
        self.retry.clicked.connect(self.refresh)
        self.retry.hide()
        outer.addWidget(self.status)
        outer.addWidget(self.retry, 0, Qt.AlignLeft)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        if not self.isVisible() or self.editor is not None or self.job is not None:
            return
        self.retry.hide()
        self.status.setText(tr('Persönlichkeit wird geladen …'))
        self.settings.sync()
        self.job = PersonaLoad(self.settings.value('personaProfile', ''),
                               self.settings.value('personaLocalOverride', False, type=bool))
        self.job.finished.connect(self.finish_load, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(self.job.run)

    @Slot(object)
    def finish_load(self, data):
        job, self.job = self.job, None
        if not self.isVisible():
            return
        if data is None:
            self.status.setText(tr('Der Lumen-Dienst antwortet nicht. Versuche erneut, die Persönlichkeit zu laden.'))
            self.retry.show()
            return
        self.status.hide()
        self.editor = PersonaEditor(self.settings, self.voice_callback, self, prepared=(job.raw, job.override, data))
        self.editor.saved.connect(self.saved)
        self.editor.save_on_change()
        self.layout().addWidget(self.editor)
        for form in self.editor.findChildren(QFormLayout):
            settings_rows(form, self.window().width() < 520)
        panorama_page(self.editor)

    def dirty(self):
        return self.editor is not None and self.editor.dirty()

    def commit(self):
        if self.editor is not None:
            self.editor.commit()


class PersonaEditor(QWidget):
    saved = Signal()

    def __init__(self, settings, voice_callback, parent=None, *, prepared=None):
        super().__init__(parent)
        self.settings = settings
        if prepared is None:
            settings.sync()
            self.original = settings.value('personaProfile', '')
            self.original_override = settings.value('personaLocalOverride', False, type=bool)
            try:
                data = editor_data(self.original)
            except (OSError, ValueError):
                self.unavailable()
                return
        else:
            self.original, self.original_override, data = prepared
        self.catalogue, preview, self.connection, connection_error = data
        self.initial = preview['profile']
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0);outer.setSpacing(PAGE_SPACING);outer.setAlignment(Qt.AlignTop)
        self.source=label(tr('Mit Serververbindung gilt dieselbe Konto-Persona wie im Web und auf Mobile. Deine lokale Persona bleibt erhalten.') if self.connection else tr('Lokale Desktop-Persona · keine Serververbindung'),'settingsDescription');outer.addWidget(self.source)
        if connection_error:self.source.setText(connection_error)
        self.account=QPushButton(tr('Konto-Persona auf dem Server bearbeiten'));self.account.setAutoDefault(False)
        self.account.clicked.connect(self.open_account);self.account.setVisible(bool(self.connection));outer.addWidget(self.account,0,Qt.AlignLeft)
        self.override=QCheckBox(tr('Eigene Persona für diesen Desktop'));self.override.setChecked(self.original_override)
        self.override.setVisible(bool(self.connection));outer.addWidget(self.override)
        self.local_panel=QWidget();outer.addWidget(self.local_panel)
        root=QVBoxLayout(self.local_panel);root.setContentsMargins(0,0,0,0);root.setSpacing(PAGE_SPACING);root.setAlignment(Qt.AlignTop)
        self.preset = QComboBox(); self.preset.setAccessibleName(tr('Persönlichkeitsvorlage'))
        for row in self.catalogue['presets']: self.preset.addItem(row['title'], row['id'])
        form = QFormLayout(); form.addRow(tr('Vorlage'), self.preset); root.addLayout(form)
        self.description = label('', 'settingsDescription'); root.addWidget(self.description)
        self.example_title = label(tr('Beispiel · „Mein NAS ist nicht erreichbar.“'), 'settingsSectionTitle')
        root.addWidget(self.example_title)
        self.example = label(''); self.example.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.example)
        self.summary = label('', 'settingsDescription'); root.addWidget(self.summary)
        root.addWidget(label(tr('Illustrative Vorschau ohne Modellanfrage. Echte Antworten hängen vom Auftrag und Modell ab.'), 'settingsDescription'))
        self.details = Details(tr('Persönlich anpassen')); root.addWidget(self.details)
        fields = QFormLayout(); fields.setRowWrapPolicy(QFormLayout.WrapLongRows); self.details.content.addLayout(fields)
        self.fields = {}
        for key, title in [('name', 'Name der Persona'), ('user_name', 'Dein bevorzugter Name')]:
            item = QLineEdit(); item.setMaxLength(60); item.setAccessibleName(tr(title))
            self.fields[key] = item; fields.addRow(tr(title), item)
            item.textChanged.connect(self.refresh)
        for field in self.catalogue['fields']:
            item = QComboBox(); item.setAccessibleName(field['title'])
            for option in field['options']: item.addItem(option['title'], option['id'])
            fields.addRow(field['title'], item); self.fields[field['id']] = item
            item.currentIndexChanged.connect(self.refresh)
        root.addWidget(label(tr('Gilt für Lumen, Suche und Files. Gedächtnis und Werkzeugfreigaben bleiben unabhängig. Die Stimme wählst du separat.'), 'settingsDescription'))
        voice = QPushButton(tr('Stimme & Vorlesen').replace('&', '&&')); voice.setAutoDefault(False); voice.setObjectName('quiet')
        voice.clicked.connect(voice_callback); root.addWidget(voice, 0, Qt.AlignLeft)
        self.set_values(self.initial, preview)
        self.preset.activated.connect(self.choose_preset)
        self.override.toggled.connect(self.scope_changed);self.scope_changed()
        self.saved_entries = self.entries()

    def entries(self):
        """What the controls hold, without asking the service for a preview."""
        return (self.preset.currentData(), self.override.isChecked(),
                tuple(item.text() if isinstance(item, QLineEdit) else item.currentData() for item in self.fields.values()))

    def dirty(self):
        return self.catalogue is not None and self.entries() != self.saved_entries

    def save_on_change(self):
        """Write each choice as it is made (the settings window); the setup assistant writes when it finishes."""
        def write(*_):
            if self.dirty(): self.commit()
        self.preset.activated.connect(write)  # after choose_preset, which fills the fields
        self.override.clicked.connect(write)
        for item in self.fields.values():
            (item.editingFinished if isinstance(item, QLineEdit) else item.activated).connect(write)
        for choice in self.findChildren(QComboBox):
            scroll_past(choice)

    def unavailable(self):
        """Without the service the page opens with a notice and changes nothing; the stored persona stays."""
        self.catalogue = self.initial = None
        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0); outer.setAlignment(Qt.AlignTop)
        outer.addWidget(label(tr('Die Persönlichkeit ist gerade nicht verfügbar, weil der Lumen-Dienst nicht antwortet. Deine gespeicherte Persona bleibt unverändert. Bitte die Einstellungen später erneut öffnen.'), 'settingsDescription'))
        # The setup summary reads this; it stays hidden and empty.
        self.preset = QComboBox(self)
        self.preset.hide()

    def scope_changed(self):
        local=not self.connection or self.override.isChecked()
        self.local_panel.setVisible(local)

    def open_account(self):
        from lumen_connect import read_config
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        try:
            if read_config()!=self.connection:raise ValueError(tr('Die Serververbindung wurde geändert. Bitte erneut öffnen.'))
            if not QDesktopServices.openUrl(QUrl(self.connection['server']+'/?app=settings&section=persona')):
                raise ValueError(tr('Die Konto-Persona konnte nicht geöffnet werden.'))
        except (OSError,ValueError) as error:QMessageBox.warning(self,tr('Persona'),str(error))

    def chosen(self, choice=''):
        """The profile and preview of the editor's values (with the traits of the preset `choice`)."""
        result = dict(preset=self.preset.currentData())
        for key, item in self.fields.items():
            result[key] = item.text() if isinstance(item, QLineEdit) else item.currentData()
        return persona_preview(json.dumps(result), choice)

    def value(self):
        return self.chosen()['profile'] if self.catalogue else self.initial

    def set_values(self, value, preview=None):
        self.preset.setCurrentIndex(self.preset.findData(value['preset']))
        for key, item in self.fields.items():
            item.blockSignals(True)
            if isinstance(item, QLineEdit): item.setText(value[key])
            else: item.setCurrentIndex(item.findData(value[key]))
            item.blockSignals(False)
        if preview is None:
            self.refresh()
        else:
            self.render_preview(preview)

    def choose_preset(self, _index):
        preview = self.chosen(self.preset.currentData())
        self.set_values(preview['profile'], preview)

    def refresh(self):
        self.render_preview(self.chosen())

    def render_preview(self, answer):
        value = answer['profile']
        self.description.setText(next(row['description'] for row in self.catalogue['presets'] if row['id'] == value['preset']))
        self.example.setText(answer['preview'])
        parts = [value['name']]
        for field in self.catalogue['fields']:
            caption = next(option['title'] for option in field['options'] if option['id'] == value[field['id']])
            parts.append(field['title'] + ': ' + caption)
        self.summary.setText(' · '.join(parts))

    def commit(self):
        from lumen_preferences import save_preferences
        try:
            from lumen_connect import read_config
            try:current=read_config()
            except FileNotFoundError:current=None
            if current!=self.connection:raise ValueError(tr('Die Serververbindung wurde geändert. Bitte erneut öffnen.'))
            values={'personaLocalOverride':self.override.isChecked()}
            expected={'personaLocalOverride':self.original_override}
            if not self.connection or self.override.isChecked():
                values['personaProfile']=json.dumps(self.value(),ensure_ascii=False);expected['personaProfile']=self.original
            save_preferences(self.settings,
                values,expected)
        except (ValueError, OSError) as exc:
            self.description.setText(str(exc));self.source.setText(str(exc));return
        self.original = self.settings.value('personaProfile', '')
        self.original_override=self.settings.value('personaLocalOverride',False,type=bool)
        self.saved_entries = self.entries()
        self.saved.emit()
