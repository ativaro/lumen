"""Live native application mixer, backed by the existing Pulse-compatible server."""
from lumen_i18n import tr
import time
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFrame, QScrollArea,
    QTabWidget, QSlider, QComboBox, QCheckBox, QSpinBox, QTreeWidget, QTreeWidgetItem,
    QDialog, QDialogButtonBox, QFormLayout, QInputDialog, QMessageBox)
from tools_ui import ToolWindow, Job, button, label, row
import sound_data as sound


class Sound(ToolWindow):
    def __init__(self,root=None):
        super().__init__('sound',tr('Lumen Sound'),tr('Jede Anwendung am richtigen Ort. Musik und Gespräche im Gleichgewicht.'),'lumen-sound',root)
        self.current=sound.settings(self.library)['id'];self.sidebar.hide();self.poller=None;self.data=None;self.cards={};self.closing=False
        self.content.setContentsMargins(0,0,0,0)
        self.summary=label(tr('Audiogeräte werden gelesen …'),'heading');self.content.addWidget(self.summary)
        self.tabs=QTabWidget();self.content.addWidget(self.tabs,1)
        mixer=QWidget();ml=QVBoxLayout(mixer);ml.setContentsMargins(0,16,0,0)
        self.empty=label(tr('Spiele etwas ab oder öffne das Mikrofon in einer App. Ihre Audioregler erscheinen hier.'),'muted');ml.addWidget(self.empty)
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setFrameShape(QScrollArea.NoFrame)
        self.streams=QWidget();self.stream_layout=QVBoxLayout(self.streams);self.stream_layout.setContentsMargins(0,0,8,0);self.stream_layout.setSpacing(12);self.stream_layout.addStretch()
        scroll.setWidget(self.streams);ml.addWidget(scroll,1);self.tabs.addTab(mixer,tr('Anwendungen'))
        automation=QWidget();al=QVBoxLayout(automation);al.setContentsMargins(0,16,0,0);al.setSpacing(14)
        al.addWidget(label(tr('Deine App-Regeln'),'heading'));al.addWidget(label(tr('Gespeicherte Regeln gelten für neue Streams derselben App. Bei Browsern umfasst eine App mehrere Tabs. Änderungen an laufenden Streams bleiben bis zum nächsten Start erhalten.'),'muted'))
        self.rules=QTreeWidget();self.rules.setHeaderLabels([tr('Anwendung'),tr('Lautstärke'),tr('Ausgabe'),tr('Rolle')]);self.rules.setRootIsDecorated(False);self.rules.setAccessibleName(tr('Gespeicherte Audioregeln'));al.addWidget(self.rules,1)
        al.addWidget(row(button(tr('App-Regel hinzufügen'),lambda:self.safe(self.choose_rule),'list-add'),button(tr('Bearbeiten'),lambda:self.safe(self.edit_rule),'configure'),button(tr('Entfernen'),lambda:self.safe(self.remove_rule),'list-remove')))
        self.duck=QCheckBox(tr('Musik während eines Gesprächs automatisch absenken'));self.duck.setAccessibleName(self.duck.text());al.addWidget(self.duck)
        self.level=QSpinBox();self.level.setRange(5,100);self.level.setSuffix(' %');self.level.setAccessibleName(tr('Verbleibender Musikpegel während Gesprächen'))
        al.addWidget(row(label(tr('Währenddessen auf')),self.level,label(tr('des vorherigen Pegels')),button(tr('Absenkung speichern'),lambda:self.safe(self.save_duck),'document-save')))
        al.addWidget(label(tr('Rollen „Musik“ und „Gespräch“ in den App-Regeln wählen. Auslöser ist eine aktive Mikrofonverbindung oder ein als Gespräch gemeldeter Audiostream. Es wird kein Ton aufgenommen. Manuelle Lautstärkeänderungen haben Vorrang.'),'muted'))
        self.autostart=QComboBox();self.autostart.setAccessibleName(tr('Automatik und Start bei Anmeldung'))
        for title,value in [(tr('Automatik aus'),'off'),(tr('Für diese Anmeldung aktiv'),'session'),(tr('Bei jeder Anmeldung starten'),'login')]:self.autostart.addItem(title,value)
        al.addWidget(row(self.autostart,button(tr('Übernehmen'),lambda:self.safe(self.set_mode),'dialog-ok-apply',True)))
        self.activity=label('','muted');al.addWidget(self.activity);self.tabs.addTab(automation,tr('Regeln & Gespräche').replace('&','&&'))
        from sound_devices import SoundDevices
        self.devices = SoundDevices()
        self.tabs.addTab(self.devices, tr('Geräte'))
        self.tabs.currentChanged.connect(self.tab_changed)
        self.content.addWidget(row(label(tr('Lokal · PipeWire / PulseAudio'),'muted'),button(tr('Aktualisieren'),self.refresh_tab,'view-refresh')))
        self.timer=QTimer(self);self.timer.setInterval(1500);self.timer.timeout.connect(self.poll);self.timer.start()
        self.load_rules();QTimer.singleShot(0,self.poll)

    def focus_record(self,key):self.current=key;self.load_rules()
    def create(self):pass
    def load(self,record):self.load_rules()

    def refresh_tab(self):
        if self.tabs.currentWidget() is self.devices:
            self.devices.refresh()
        else:
            self.poll()

    def tab_changed(self):
        if self.tabs.currentWidget() is self.devices:
            self.summary.setText(tr('Audiogeräte'))
            self.status.setText('')
        else:
            self.poll()

    def poll(self):
        if self.poller or self.job or self.closing or self.tabs.currentWidget() is self.devices:return
        self.poller=Job(lambda _:sound.snapshot(),self);self.poller.result.connect(self.update_audio)
        self.poller.failed.connect(lambda _:self.status.setText(tr('Audioserver nicht erreichbar. PipeWire/PulseAudio und libpulse prüfen.')))
        self.poller.finished.connect(self.poll_finished);self.poller.start()

    def poll_finished(self):
        self.poller.deleteLater();self.poller=None
        if self.closing:QTimer.singleShot(0,self.close)

    def update_audio(self,data):
        self.data = data
        recordings = [r for r in data['recordings']
                      if r.get('client') is not None or r.get('owner_module') is None]
        active = {('playback', s['token']): s for s in data['streams']}
        active.update({('recording', s['token']): s for s in recordings})
        for key in self.cards.keys() - active.keys():
            card = self.cards.pop(key)
            self.stream_layout.removeWidget(card['frame'])
            card['frame'].hide()
            card['frame'].deleteLater()
        for key, stream in active.items():
            recording = key[0] == 'recording'
            if key not in self.cards:
                self.cards[key] = self.make_card(key, stream)
            card = self.cards[key]
            if card['slider'].isSliderDown() or card['debounce'].isActive() or card['sink'].view().isVisible():
                continue
            devices = data['sources' if recording else 'sinks']
            address = 'token' if recording else 'name'
            port = stream.get('source' if recording else 'sink')
            selected = next((d[address] for d in devices if d['index'] == port), None)
            choices = [(d.get('description') or d['name'], d[address]) for d in devices]
            combo = card['sink']
            if choices != card['choices']:
                combo.clear()
                for title, value in choices:
                    combo.addItem(title, value)
                card['choices'] = choices
            combo.setCurrentIndex(combo.findData(selected))
            combo.setEnabled(bool(choices))
            adjustable = bool(stream['levels']) and stream.get('volume_writable', True)
            card['slider'].setEnabled(adjustable)
            card['slider'].setValue(min(100, stream['percent']))
            card['percent'].setText(str(stream['percent']) + ' %' if adjustable else '—')
            card['mute'].setEnabled(isinstance(stream.get('mute'), bool))
            card['mute'].setChecked(stream.get('mute') is True)
            if recording:
                status = tr('Aufnahme pausiert') if stream.get('corked') else tr('Aufnahme')
            else:
                status = tr('Pausiert') if stream.get('corked') else tr('Wiedergabe verbunden')
            card['detail'].setText(status)
            card['title'].setText(stream['title'])
            media = stream.get('properties', {}).get('media.name')
            card['title'].setToolTip(media if isinstance(media, str) else '')
        self.empty.setVisible(not active)
        plays, captures, outputs = len(data['streams']), len(recordings), len(data['sinks'])
        self.summary.setText(' · '.join((
            tr('1 Wiedergabe') if plays == 1 else tr('{0} Wiedergaben', plays),
            tr('1 Aufnahme') if captures == 1 else tr('{0} Aufnahmen', captures),
            tr('1 Ausgang') if outputs == 1 else tr('{0} Ausgänge', outputs))))
        if self.tabs.currentWidget() is self.devices:
            self.tab_changed()
        config=sound.settings(self.library);self.activity.setText(config.get('last_error') or config.get('activity',tr('Automatik aus')))
        if config['mode']!='off' and time.time()-config.get('heartbeat',0)>10:self.activity.setText(tr('Automatik ist gespeichert, meldet sich aber gerade nicht. Erneut übernehmen oder Dienst prüfen.'))
        if not self.job and self.tabs.currentWidget() is not self.devices:self.status.setText(tr('Live-Ansicht · Änderungen betreffen nur den gewählten Audiostream'))

    def make_card(self, key, stream):
        recording = key[0] == 'recording'
        frame = QFrame()
        frame.setObjectName('toolAudio')
        frame.setStyleSheet('QFrame#toolAudio { background: palette(base); border: 1px solid palette(mid); border-radius: 12px; }')
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)
        title = label(stream['title'], 'heading')
        detail = label('', 'muted')
        layout.addWidget(row(title, detail))

        slider = QSlider(Qt.Horizontal)
        slider.setRange(0, 100)
        slider.setAccessibleName(tr('Aufnahmepegel für {0}', stream['title']) if recording else tr('Lautstärke ') + stream['title'])
        percent = label('')
        percent.setMinimumWidth(60)
        slider.valueChanged.connect(lambda value: percent.setText(str(value) + ' %'))
        debounce = QTimer(slider, singleShot=True, interval=150)
        debounce.timeout.connect(lambda: self.apply(key, 'volume', slider.value()))
        slider.actionTriggered.connect(lambda _: debounce.start() if not slider.isSliderDown() else None)
        slider.sliderPressed.connect(debounce.stop)
        slider.sliderReleased.connect(lambda: self.apply(key, 'volume', slider.value()))
        mute = QCheckBox(tr('Stumm'))
        mute.setAccessibleName(tr('Aufnahme von {0} stummschalten', stream['title']) if recording else tr('Stummschalten ') + stream['title'])
        mute.clicked.connect(lambda value: self.apply(key, 'mute', value))
        layout.addWidget(row(slider, percent, mute))

        device = QComboBox()
        device.setAccessibleName(tr('Eingang für {0}', stream['title']) if recording else tr('Ausgabegerät ') + stream['title'])
        device.activated.connect(lambda _: self.apply(key, 'source' if recording else 'sink', device.currentData()))
        controls = QHBoxLayout()
        controls.addWidget(label(tr('Eingang') if recording else tr('Ausgabe')))
        controls.addWidget(device, 1)
        if not recording:
            controls.addWidget(button(tr('Für App merken'), lambda: self.safe(self.rule_dialog, stream['app']), 'document-save'))
        layout.addLayout(controls)
        self.stream_layout.insertWidget(self.stream_layout.count()-1, frame)
        return dict(frame=frame, title=title, detail=detail, slider=slider, debounce=debounce,
                    percent=percent, mute=mute, sink=device, choices=[])

    def apply(self, key, action, value):
        if value is None or key not in self.cards:
            return
        direction, token = key
        def change(_):
            if direction == 'recording':
                return sound.change_recording(token, action, value)
            return sound.change(self.library, token, action, value)
        self.work(tr('Audioeinstellung übernehmen …'), change,
                  lambda _: self.status.setText(tr('Audioeinstellung übernommen.')), finished=self.poll)

    def load_rules(self):
        config=sound.settings(self.library);self.rules.clear();names={s['name']:s.get('description',s['name']) for s in self.data['sinks']} if self.data else {}
        for key,rule in config['rules'].items():
            item=QTreeWidgetItem([rule['title'],str(rule['volume'])+' %'+(tr(' · stumm') if rule['mute'] else ''),names.get(rule['sink'],rule['sink']) or tr('Aktuelle Ausgabe'),{'none':tr('Keine'),'music':tr('Musik'),'call':tr('Gespräch')}[rule['role']]]);item.setData(0,Qt.UserRole,key);self.rules.addTopLevelItem(item)
        self.duck.setChecked(config.get('duck',False));self.level.setValue(config.get('level',25));self.autostart.setCurrentIndex(self.autostart.findData(config['mode']))

    def choose_rule(self):
        if not self.data:raise ValueError(tr('Zuerst den Audioserver verbinden.'))
        apps={s['app']:s['title'] for s in self.data['streams']+self.data['recordings'] if s['app']}
        if not apps:raise ValueError(tr('Die gewünschte App zuerst mit Musik oder einem Gespräch starten.'))
        keys=list(apps);names=[apps[k]+' · '+k.split(':',1)[-1] for k in keys];name,ok=QInputDialog.getItem(self,tr('App-Regel hinzufügen'),tr('Aktive Anwendung'),names,0,False)
        if ok:self.rule_dialog(keys[names.index(name)])

    def edit_rule(self):
        item=self.rules.currentItem()
        if item:self.rule_dialog(item.data(0,Qt.UserRole))

    def rule_dialog(self,key):
        if not key:raise ValueError(tr('Diese Anwendung liefert keine stabile App-Kennung.'))
        config=sound.settings(self.library);old=config['rules'].get(key,{})
        live=next((s for s in self.data['streams']+self.data['recordings'] if s['app']==key),{}) if self.data else {}
        title=old.get('title') or live.get('title') or key;dialog=QDialog(self);dialog.setWindowTitle(tr('Audioregel · ')+title);dialog.resize(580,350);form=QFormLayout(dialog)
        volume=QSpinBox();volume.setRange(0,100);volume.setSuffix(' %');volume.setValue(old.get('volume',min(100,live.get('percent',100))));form.addRow(tr('Lautstärke'),volume)
        output=QComboBox();output.addItem(tr('Aktuelle Ausgabe beibehalten'),'')
        for sink in self.data['sinks'] if self.data else []:output.addItem(sink.get('description',sink['name']),sink['name'])
        target=old['sink'] if 'sink' in old else next((s['name'] for s in self.data['sinks'] if s['index']==live.get('sink')),'') if self.data else ''
        if target and output.findData(target)<0:output.addItem(tr('Nicht verbunden · ')+target,target)
        output.setCurrentIndex(max(0,output.findData(target)));form.addRow(tr('Ausgabegerät'),output)
        mute=QCheckBox(tr('Stumm starten'));mute.setChecked(old.get('mute',live.get('mute',False)));form.addRow(mute)
        role=QComboBox()
        for name,value in [(tr('Keine besondere Rolle'),'none'),(tr('Musik – während Gesprächen absenken'),'music'),(tr('Gespräch – löst Absenkung aus'),'call')]:role.addItem(name,value)
        role.setCurrentIndex(role.findData(old.get('role','none')));form.addRow(tr('Rolle'),role)
        form.addRow(label(tr('Gilt für alle Wiedergaben dieser App. Regeln werden erst nach Aktivierung der Automatik angewandt.'),'muted'))
        buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel);buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);form.addRow(buttons)
        if dialog.exec()!=QDialog.Accepted:return
        values=(key,title,volume.value(),output.currentData(),mute.isChecked(),role.currentData())
        self.work(tr('App-Regel speichern …'),lambda _:sound.save_rule(self.library,*values),lambda _:self.load_rules())

    def remove_rule(self):
        item=self.rules.currentItem()
        if item:
            key=item.data(0,Qt.UserRole)
            self.work(tr('Regel entfernen …'),lambda _:sound.remove_rule(self.library,key),lambda _:self.load_rules())

    def save_duck(self):
        config=sound.settings(self.library);self.library.update(config['id'],duck=self.duck.isChecked(),level=self.level.value());self.status.setText(tr('Gesprächsabsenkung gespeichert. Sie gilt bei aktiver Automatik.'))

    def set_mode(self):
        mode=self.autostart.currentData()
        self.work(tr('Automatik übernehmen …'),lambda _:sound.service(self.library,mode),lambda _:self.load_rules())

    def closeEvent(self,event):
        self.closing=True;self.timer.stop()
        if self.poller:event.ignore();return
        super().closeEvent(event)
        if not event.isAccepted():self.closing=False;self.timer.start()
