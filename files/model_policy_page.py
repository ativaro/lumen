"""Settings page for the model policy: allowed models, privacy and limits for background work."""
from lumen_i18n import tr
from pathlib import Path

from PySide6.QtCore import QObject
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QLabel, QSizePolicy,
    QSpinBox, QVBoxLayout, QWidget)
from lumen_store import Store
from plan_dialog import buttons


class ModelPolicyPage(QObject):
    def __init__(self, window, store=None):
        super().__init__(window); self.window = window
        self.store = store or (window.chat.tracker.store if hasattr(window, 'chat') else Store())
        self.model_backend = None
        widget = self.build_models(); widget.setParent(window); self.models_page = widget

    def autosave(self, *_):
        if not self.dirty(): return
        try: self.save_models()
        except Exception as exc: self.model_status.setText(str(exc))

    def build_models(self):
        widget = QWidget(); box = QVBoxLayout(widget); box.setContentsMargins(0, 0, 0, 0)  # the settings page brings the title
        info = QLabel(tr('Wähle, welche Modelle Lumen verwenden darf. „Lokaler Dienst“ erzwingt eine Loopback-Adresse; dessen eigene Weiterleitungen bleiben dessen Verantwortung.'))
        info.setWordWrap(True); info.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed); box.addWidget(info)
        form = QFormLayout(); box.addLayout(form); policy = self.store.setting('modelPolicy', {})
        self.privacy = QComboBox(); self.privacy.addItem(tr('Konfigurierte Anbieter (auch Cloud)'), 'configured'); self.privacy.addItem(tr('Nur lokaler Dienst'), 'local')
        self.privacy.setCurrentIndex(1 if policy.get('privacy') == 'local' else 0); form.addRow(tr('Verarbeitung'), self.privacy)
        self.model_controls = {}
        for key, title in [('model', tr('Standardmodell')), ('background_model', tr('Modell für wiederkehrende KI-Aufträge')), ('local_model', tr('Lokales Modell'))]:
            control = QComboBox(); control.setEditable(True); control.addItem(policy.get(key, '')); control.setAccessibleName(title)
            form.addRow(title, control); self.model_controls[key] = control
        self.timeout = QSpinBox(); self.timeout.setRange(1, 120); self.timeout.setValue(int(policy.get('timeout_seconds', 900))//60); self.timeout.setSuffix(tr(' Minuten')); form.addRow(tr('Zeitlimit pro KI-Auftrag'), self.timeout)
        self.gpu = QSpinBox(); self.gpu.setRange(1,100); self.gpu.setValue(int(policy.get('gpu_limit',90))); self.gpu.setSuffix(' %'); form.addRow(tr('Hintergrundarbeit pausiert ab GPU-Auslastung'), self.gpu)
        self.pause_background = QCheckBox(tr('Alle Hintergrundaufträge pausieren')); self.pause_background.setChecked(policy.get('pause_background',False)); box.addWidget(self.pause_background)
        self.model_status = QLabel(tr('GPU-Prüfung verwendet NVIDIA-SMI, wenn verfügbar. 100 % deaktiviert die GPU-Grenze.')); self.model_status.setWordWrap(True); box.addWidget(self.model_status)
        buttons(box, [(tr('Verfügbare Modelle laden'), self.load_models)]); box.addStretch()
        self.saved_entries = self.entries()
        self.privacy.activated.connect(self.autosave)
        self.pause_background.clicked.connect(self.autosave)
        for control in (self.timeout, self.gpu):
            control.editingFinished.connect(self.autosave)
        for control in self.model_controls.values():
            control.activated.connect(self.autosave); control.lineEdit().editingFinished.connect(self.autosave)
        return widget

    def entries(self):
        return (self.privacy.currentData(), tuple(c.currentText().strip() for c in self.model_controls.values()),
                self.timeout.value(), self.gpu.value(), self.pause_background.isChecked())

    def dirty(self):
        return self.entries() != self.saved_entries

    def load_models(self):
        if hasattr(self.window, 'chat'): backend = self.window.chat.backend
        else:
            if self.model_backend is None:
                from desktop_backend import DesktopBackend
                self.model_backend = DesktopBackend(self.directory(), self)
            backend = self.model_backend
        def loaded(data):
            names = [p['id'] + '/' + model for p in data.get('providers', []) for model in p.get('models', {})]
            for control in self.model_controls.values():
                old = control.currentText(); control.clear(); control.addItem(''); control.addItems(names); control.setCurrentText(old)
            self.model_status.setText(tr('{0} Modelle verfügbar. Lokale Anbieter in den Verbindungseinstellungen konfigurieren.', len(names)))
        backend.ensure_server(lambda: backend.request('GET','/config/providers',callback=loaded))

    def save_models(self):
        policy = self.store.setting('modelPolicy', {})
        policy.update({key: c.currentText().strip() for key,c in self.model_controls.items()})
        if self.privacy.currentData() == 'local' and '/' not in policy['local_model']: raise ValueError(tr('Lokales Modell als anbieter/modell auswählen.'))
        policy.update(privacy=self.privacy.currentData(),timeout_seconds=self.timeout.value()*60,gpu_limit=self.gpu.value(),pause_background=self.pause_background.isChecked())
        from PySide6.QtCore import QSettings
        settings = self.window.chat.settings if hasattr(self.window, 'chat') else getattr(self.window, 'assistant', None) or QSettings('Lumen', 'Assistant')
        if hasattr(self.window, 'preferencesChanged'): self.window.save(settings, {'model': policy['model']})
        else: settings.setValue('model', policy['model']); settings.sync()
        self.store.set_setting('modelPolicy',policy)
        self.saved_entries = self.entries()
        self.model_status.setText(tr('Gespeichert. Die Richtlinie gilt ab dem nächsten Auftrag.'))

    def adopt_model(self, selected):
        """The dialog saved the default model elsewhere: show it here and count it as saved."""
        self.model_controls['model'].setCurrentText(selected)
        policy = self.store.setting('modelPolicy', {})
        self.store.set_setting('modelPolicy', dict(policy, model=selected))
        self.adopt_saved()

    def adopt_saved(self):
        """The default and the local model as they are saved, so that a later change here keeps them."""
        policy = self.store.setting('modelPolicy', {})
        privacy, models, *rest = self.saved_entries
        models = list(models)
        for index, (key, control) in enumerate(self.model_controls.items()):
            if key in ('model', 'local_model'):
                models[index] = policy.get(key, '')
                control.setCurrentText(models[index])
        self.saved_entries = (privacy, tuple(models), *rest)

    def can_close(self):
        return True

    def directory(self):
        if hasattr(self.window, 'chat'): return self.window.chat.backend.directory
        from PySide6.QtCore import QSettings
        return QSettings('Lumen', 'Assistant').value('workdir', str(Path.home()))

    def shutdown(self):
        if self.model_backend is not None: self.model_backend.shutdown()
