"""The AI connection of this device: provider, key, one button. lumen-service saves the access in the
engine, chooses a model and asks it a short test question (native/service/src/connect.rs)."""
from lumen_i18n import tr

from PySide6.QtCore import QEvent, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QComboBox, QFormLayout, QLineEdit, QMenu, QVBoxLayout, QWidget

from assistant_backend import Channel
from desktop_design import FlowRow
from lumen_store import Store
from settings_dialog import button, text as label
from settings_navigation import Details

LOCAL = 'lumen-local'

# The common ones first, in the order of Lumen Server: (engine id, name, where a key is made).
PROVIDERS = (
    ('ollama-cloud', 'Ollama Cloud', 'https://ollama.com/settings/keys'),
    ('anthropic', 'Anthropic · Claude', 'https://platform.claude.com/settings/keys'),
    ('openai', 'OpenAI', 'https://platform.openai.com/api-keys'),
    (LOCAL, '', ''),
    ('google', 'Google · Gemini', 'https://aistudio.google.com/apikey'),
    ('openrouter', 'OpenRouter', 'https://openrouter.ai/settings/keys'),
    ('opencode', 'OpenCode Zen', 'https://opencode.ai/zen'),
)


def kind(identifier):
    """The list's entry for an engine provider: a program of one's own has one name per address."""
    return LOCAL if identifier.startswith(LOCAL) else identifier


def save_connection(settings, store, answer, method=''):
    """The tested model is the one the next conversation on this device uses, in both places it is kept."""
    model = answer['model']
    settings.setValue('model', model); settings.sync()
    policy = store.setting('modelPolicy', {})
    policy['model'] = model
    if 'server' in answer:  # her own program: its address belongs to the access
        policy['local_server'] = answer['server']
        if answer.get('loopback'): policy['local_model'] = model
    store.set_setting('modelPolicy', policy)
    store.set_setting('aiConnection', dict(model=model, name=answer['name'], method=method))  # method None: not known


class AiAccess(QWidget):
    changed = Signal()   # a tested access was saved
    failed = Signal(str)
    ready = Signal()     # the engine listed what it has

    def __init__(self, engine, settings, parent=None, store=None):
        """`engine` returns the host's OpenCodeBackend; nothing is started before the page is seen."""
        super().__init__(parent)
        self.engine_of, self.settings = engine, settings
        self.store = store or Store()
        self.channel = None
        self.loaded = self.loading = False
        self.load_error = ''
        self.providers, self.connected, self.ways = [], set(), {}
        self.configured_model = ''
        self.stale = False  # OpenCode's own window was opened: list again when this one is back
        self.outcome, self.stage = 'not_checked', 'not_started'

        root = QVBoxLayout(self); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(10)
        self.title = label(tr('KI-Zugang')); self.title.setStyleSheet('font-weight: 600;'); root.addWidget(self.title)
        self.state = label(''); root.addWidget(self.state)

        self.form = form = QFormLayout(); form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.provider = QComboBox(); self.provider.setAccessibleName(tr('Anbieter'))
        self.address = QLineEdit(); self.address.setAccessibleName(tr('Adresse des Programms'))
        self.address.setPlaceholderText('localhost:11434')
        self.key = QLineEdit(); self.key.setEchoMode(QLineEdit.Password); self.key.setAccessibleName(tr('API-Schlüssel'))
        self.model = QComboBox(); self.model.setAccessibleName(tr('Modell'))
        for box in (self.provider, self.model):
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon); box.setMinimumContentsLength(14)
        form.addRow(tr('Anbieter'), self.provider)
        form.addRow(tr('Adresse'), self.address)
        keys = QWidget(); under = QVBoxLayout(keys); under.setContentsMargins(0, 0, 0, 0); under.setSpacing(6)
        under.addWidget(self.key)
        self.key_help = label(''); under.addWidget(self.key_help)
        self.key_link = button('', self.open_key_page); self.key_link.setObjectName('quiet')
        links = FlowRow(); links.addWidget(self.key_link); under.addLayout(links)
        form.addRow(tr('API-Schlüssel'), keys)
        form.addRow(tr('Modell'), self.model)
        root.addLayout(form)

        actions = FlowRow()
        self.apply = button(tr('Auswahl übernehmen und testen'), self.connect_now); self.apply.setObjectName('primary')
        self.sign_in = button(tr('Mit Konto anmelden'), self.sign_in_now)
        self.cancel = button(tr('Abbrechen'), self.cancel_now); self.cancel.hide()
        for item in (self.apply, self.sign_in, self.cancel): actions.addWidget(item)
        root.addLayout(actions)
        self.status = label(''); self.status.hide(); root.addWidget(self.status)
        root.addWidget(label(tr('Zum Testen schickt Lumen eine kurze Frage ohne deine Inhalte an den Anbieter. '
                                'Dafür gelten seine Preise.')))

        root.addWidget(label(tr('Dieser Zugang gilt für Gespräche auf diesem Gerät. Ein Lumen Server hat einen eigenen.')))
        self.server_link = button(tr('KI-Zugang des Servers öffnen ↗'), self.open_server); self.server_link.setObjectName('quiet')
        server_row = FlowRow(); server_row.addWidget(self.server_link); root.addLayout(server_row)

        self.more = Details(tr('Weitere Anmeldewege')); root.addWidget(self.more)
        self.more.hide()  # until the engine says that it offers these dialogs
        self.more.content.addWidget(label(tr('Für Anbieter, die mehr als einen Schlüssel verlangen, und zum Wechsel '
                                             'zwischen gespeicherten Zugängen öffnet sich ein Fenster von OpenCode. '
                                             'Klicke danach auf „Auswahl übernehmen und testen“.')))
        dialogs = FlowRow()
        self.login = button(tr('Anbieter in OpenCode verbinden …'), lambda: self.open_dialog('login'))
        self.switch_account = button(tr('Zugang wechseln …'), lambda: self.open_dialog('switch'))
        dialogs.addWidget(self.login); dialogs.addWidget(self.switch_account); self.more.content.addLayout(dialogs)

        self.fill_providers()
        self.provider.currentIndexChanged.connect(self.provider_chosen)
        self.key.returnPressed.connect(self.connect_now)
        self.provider_chosen(); self.refresh()

    # What is shown ------------------------------------------------------------------------------

    def current(self):
        model = self.settings.value('model', '')
        return model if isinstance(model, str) else ''

    def name_of(self, identifier):
        if identifier == LOCAL: return tr('Lokales Programm')
        for known, name, _ in PROVIDERS:
            if known == identifier: return name
        return next((p.get('name') or identifier for p in self.providers if p['id'] == identifier), identifier)

    def fill_providers(self):
        saved = kind(self.current().partition('/')[0])
        chosen = self.provider.currentData() or saved or 'openai'
        common = [known for known, _, _ in PROVIDERS]
        others = {p['id'] for p in self.providers if p['id'] in self.connected
                  or any(way.get('type') == 'api' for way in self.ways.get(p['id'], []))}
        others = sorted({kind(i) for i in others | {saved} if i} - set(common),
                        key=lambda i: self.name_of(i).casefold())
        self.provider.blockSignals(True)
        self.provider.clear()
        for identifier in common + others:
            self.provider.addItem(self.name_of(identifier), identifier)
        self.provider.setCurrentIndex(max(0, self.provider.findData(chosen)))
        self.provider.blockSignals(False)

    def engine_id(self, identifier):
        if identifier != LOCAL: return identifier
        return next((p['id'] for p in self.providers if kind(p['id']) == LOCAL), LOCAL)

    def models_of(self, identifier):
        """(name, id) of what the engine lists for a connected provider, in the engine's order."""
        identifier = self.engine_id(identifier)
        if identifier not in self.connected: return []
        models = next((p.get('models', {}) for p in self.providers if p['id'] == identifier), {})
        return [(model.get('name') or key, key)
                for key, model in sorted(models.items(), key=lambda row: row[1].get('order', 0))
                if model.get('status') != 'deprecated']

    def available(self):
        return [identifier + '/' + key for identifier in sorted(self.connected)
                for _, key in self.models_of(kind(identifier))]

    def provider_chosen(self, *_):
        identifier = self.provider.currentData()
        own = identifier == LOCAL
        self.form.setRowVisible(self.address, own)
        if own and not self.address.text():
            self.address.setText(self.store.setting('modelPolicy', {}).get('local_server', {}).get('url', ''))
        self.key.clear()
        self.key.setPlaceholderText(tr('Nur falls dein Programm einen verlangt') if own else tr('Schlüssel hier einfügen'))
        link = next((url for known, _, url in PROVIDERS if known == identifier), '')
        self.key_link.setText(tr('Schlüssel bei {0} erstellen ↗', self.name_of(identifier).split(' · ')[0]))
        self.key_link.setVisible(bool(link))
        self.key_help.setText(tr('Ein Programm wie Ollama oder LM Studio auf diesem Gerät oder in deinem Netz. '
                                 'Trage seine Adresse ein.') if own else
            tr('Ein API-Schlüssel ist ein langes Kennwort, das der Anbieter in deinem Konto erstellt. '
               'Lumen zeigt ihn nie wieder an.'))
        self.fill_models()
        self.sign_in.setVisible(bool(self.accounts()))
        self.status.hide()

    def fill_models(self):
        identifier = self.provider.currentData()
        self.model.clear(); self.model.addItem(tr('Automatisch auswählen'), '')
        for name, key in self.models_of(identifier): self.model.addItem(name, key)
        provider, _, key = self.current().partition('/')
        if kind(provider) == identifier:
            self.model.setCurrentIndex(max(0, self.model.findData(key)))

    def accounts(self):
        return [way for way in self.ways.get(self.provider.currentData(), []) if way.get('type') == 'oauth']

    def refresh(self):
        """What is in use now, from what is saved."""
        model = self.current() or self.configured_model
        provider, _, key = model.partition('/')
        provider = kind(provider)
        checked = self.store.setting('aiConnection', {})
        if model and checked.get('model') == model:
            method = checked.get('method')
            way = [] if provider == LOCAL or method is None else [tr('Anmeldung mit Konto') if method else tr('API-Schlüssel')]
            said = tr('Verbunden: {0}. Die letzte Testfrage wurde beantwortet.',
                      ' · '.join([self.name_of(provider), checked.get('name') or key, *way]))
        elif model and checked.get('failed') == model:
            said = tr('Eingestellt: {0}. Die letzte Testfrage wurde nicht beantwortet.', model)
        elif provider and self.engine_id(provider) in self.connected:
            said = tr('Eingestellt: {0} · {1}. Noch nicht getestet.', self.name_of(provider),
                      next((name for name, k in self.models_of(provider) if k == key), key))
        elif model:
            said = tr('Eingestellt: {0}. Noch nicht getestet.', model)
        else:
            said = tr('Noch nicht verbunden.')
        self.state.setText(said)
        from lumen_conversation_binding import has_pairing
        self.server_link.setVisible(has_pairing())

    # What the engine knows ----------------------------------------------------------------------

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self, self.seen)  # nothing may start a process while the window is laid out

    def seen(self):
        self.refresh()
        if not self.loaded and not self.loading: self.load()

    def changeEvent(self, event):
        super().changeEvent(event)
        # Every time, until a test succeeds or the page closes: she may come back before she is done there.
        if event.type() == QEvent.ActivationChange and self.stale and self.isActiveWindow():
            QTimer.singleShot(0, self, self.load)

    def load(self):
        if self.loading or self.busy(): return
        if self.status.text() == self.load_error: self.say('')
        engine = self.engine_of()
        self.loading, self.outcome, self.stage = True, 'checking', 'engine_start'
        configured = False

        def settings(data):
            nonlocal configured
            configured = engine.facts.get('opencode_endpoint', False)
            model = data.get('model') if isinstance(data, dict) else ''
            self.configured_model = model if isinstance(model, str) else ''
            self.stage = 'provider_list'
            engine.request('GET', '/provider', callback=inventory, error=broken)

        def inventory(data):
            if not isinstance(data, dict) or not isinstance(data.get('all'), list) or not isinstance(data.get('connected'), list) \
                    or any(not isinstance(p, dict) or not isinstance(p.get('id'), str)
                           or not isinstance(p.get('models', {}), dict) for p in data['all']):
                raise ValueError('Invalid provider inventory')
            self.providers = data['all']
            self.connected = set(data['connected'])
            # OpenCode's free anonymous access is not something the person connected.
            if engine.facts.get('anonymous_opencode') and not configured:
                self.connected.discard('opencode')
            self.stage = 'authentication_methods'
            engine.request('GET', '/provider/auth', callback=ways, error=broken)

        def ways(data):
            if not isinstance(data, dict): raise ValueError('Invalid authentication methods')
            self.ways = data
            self.loading, self.loaded = False, True
            self.stage, self.outcome = 'model_selection', 'ready' if self.available() else 'no_models'
            chosen = self.provider.currentData()
            # Read again after OpenCode's window: what she picked here and did not apply yet stays.
            picked = self.model.currentData() if self.stale else None
            typed = self.key.text()
            self.more.setVisible(bool(engine.engine_facts.get('account_actions')))
            self.fill_providers()
            if self.provider.currentData() != chosen: self.provider_chosen()
            else:
                self.fill_models(); self.sign_in.setVisible(bool(self.accounts()))
                if picked is not None and self.model.findData(picked) >= 0:
                    self.model.setCurrentIndex(self.model.findData(picked))
            self.key.setText(typed)
            self.refresh()
            self.ready.emit()

        def broken(message):
            self.loading, self.outcome, self.load_error = False, 'failed', message
            self.say(message); self.failed.emit(message)

        def started():
            self.stage = 'model_configuration'
            engine.request('GET', '/config', callback=settings, error=broken)

        engine.ask('engine.start', lambda _: started(), broken)

    # Connecting ---------------------------------------------------------------------------------

    def busy(self):
        return self.channel is not None

    def connect_now(self, method=''):
        if self.busy() or not self.provider.currentData(): return
        method = method if isinstance(method, str) else ''
        engine = self.engine_of()
        answer = {}
        values = dict(provider=self.provider.currentData(), key='' if method else self.key.text().strip(),
                      model=self.model.currentData() or '', method=method,
                      address=self.address.text().strip() if self.provider.currentData() == LOCAL else '')

        def line(event):
            if event.get('event') == 'browser':
                QDesktopServices.openUrl(QUrl(str(event.get('url', ''))))
                self.say('\n'.join(filter(None, [tr('Melde dich im Browser an. Lumen merkt selbst, wenn du fertig bist.'),
                                                 str(event.get('instructions', ''))])))
            elif event.get('event') == 'testing':
                self.say(tr('Lumen fragt den Anbieter mit einer kurzen Testfrage …'))
            elif event.get('event') == 'end':
                answer.update(event)
            elif 'failed' in event:
                answer.update(ok=False, message=event['failed'])

        def closed():
            self.channel = None
            self.set_busy(False)
            self.finished(answer, values)

        self.set_busy(True)
        self.stage, self.outcome = 'connect', 'checking'
        self.say(tr('Lumen speichert den Zugang …') if values['key'] else tr('Lumen prüft den Zugang …'))
        self.channel = Channel(self, engine.payload('engine.connect', **values), line, closed)

    def finished(self, answer, values):
        method = values['method']
        if answer.get('cancelled'):
            self.outcome = 'cancelled'
            self.say(tr('Abgebrochen. Der neue Zugang ist vielleicht noch gespeichert; Lumen entfernt ihn beim nächsten Mal.')
                     if answer.get('kept') else tr('Abgebrochen. Es wurde nichts geändert.')); return
        if not answer.get('ok'):
            self.outcome = 'failed'
            message = str(answer.get('message') or tr('Die Hintergrund-Engine antwortet nicht. Bitte erneut versuchen.'))
            if answer.get('asked') and not values['key'] and not method: self.unconfirm(answer, values)
            self.say(message); return
        self.key.clear()
        if answer.get('tested') is False:  # the engine of the 1 series takes a key without a test
            if answer.get('model'):
                self.settings.setValue('model', answer['model']); self.settings.sync()
                policy = self.store.setting('modelPolicy', {})
                policy['model'] = answer['model']
                self.store.set_setting('modelPolicy', policy)
                self.changed.emit()
            self.store.set_setting('aiConnection', {})
            said = (tr('Gespeichert, aber nicht getestet: Auf diesem Gerät zeigt erst ein Gespräch, ob es funktioniert.')
                    if answer.get('model') else
                    tr('Der Schlüssel ist gespeichert, aber noch nicht getestet. Wähle jetzt ein Modell und klicke '
                       'noch einmal auf „Auswahl übernehmen und testen“.'))
        else:
            self.stale = False
            # The kind of the access that answered, as the engine lists it; not known: nothing is claimed.
            save_connection(self.settings, self.store, answer, {'key': '', 'oauth': 'oauth'}.get(answer.get('kind')))
            self.changed.emit()
            said = self.success(answer)
        self.loaded = False
        self.refresh()
        self.say(said)
        self.load_again()

    def unconfirm(self, answer, values):
        """The saved access itself was asked and did not answer: nothing claims it does."""
        checked = self.store.setting('aiConnection', {})
        provider, _, model = str(checked.get('model', '')).partition('/')
        if answer.get('provider') == provider and values['model'] in ('', model):
            self.store.set_setting('aiConnection', dict(failed=checked['model'], method=checked.get('method')))
            self.refresh()

    def load_again(self):
        """The new access brought its own models: show them, and keep what was just said."""
        said = self.status.text()
        self.load()
        self.say(said)

    def success(self, answer):
        from lumen_conversation_binding import has_pairing
        first = tr('Es funktioniert: {0} hat geantwortet.', answer['name'])
        price = answer.get('price')
        if price:
            first += ' ' + (tr('Laut Katalog kostenlos.') if not (price['input'] or price['output']) else
                            tr('Preis laut Katalog: {0} $ je Million Tokens Eingabe, {1} $ Ausgabe.',
                               f"{price['input']:g}", f"{price['output']:g}"))
        if has_pairing():  # a paired device asks the server, whatever the policy here says
            then = tr('Neue Gespräche beantwortet weiter dein Lumen Server. Dieser Zugang gilt, wenn ein Gespräch '
                      'auf diesem Gerät läuft.')
        elif self.store.setting('modelPolicy', {}).get('privacy') == 'local' and 'server' not in answer:
            then = tr('Unter „Modelle & Ressourcen“ ist aber „Nur lokaler Dienst“ eingestellt. Deshalb antwortet weiter '
                      'dein lokales Modell, bis du dort „Konfigurierte Anbieter“ wählst.')
        else:
            then = tr('Neue Gespräche benutzen ihn. Für ein begonnenes Gespräch öffne ein neues.')
        return first + ' ' + then

    def sign_in_now(self):
        ways = self.accounts()
        if len(ways) == 1: self.connect_now(ways[0]['id']); return
        menu = QMenu(self)
        for way in ways:
            menu.addAction(str(way.get('label') or way['id']).replace('&', '&&'),
                           lambda method=way['id']: self.connect_now(method))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.sign_in.mapToGlobal(self.sign_in.rect().bottomLeft()))

    def cancel_now(self):
        if self.channel:
            self.cancel.setEnabled(False)
            self.channel.send({'op': 'cancel'})

    def stop(self):
        """The window closes: a running test is given up (the service takes its access back), the key is forgotten."""
        if self.channel:
            channel, self.channel = self.channel, None
            channel.close()
            self.set_busy(False)
        self.stale = False
        self.key.clear()

    def set_busy(self, busy):
        for item in (self.provider, self.address, self.key, self.model, self.apply, self.sign_in, self.more):
            item.setEnabled(not busy)
        self.cancel.setVisible(busy); self.cancel.setEnabled(busy)

    def say(self, message):
        self.status.setText(message); self.status.setVisible(bool(message))

    def open_key_page(self):
        link = next((url for known, _, url in PROVIDERS if known == self.provider.currentData()), '')
        if link and not QDesktopServices.openUrl(QUrl(link)): self.say(link)

    def open_server(self):
        from lumen_connect_gui import open_server_page
        self.status.setVisible(True)
        open_server_page('provider', self.status)

    def open_dialog(self, action):
        from PySide6.QtCore import QProcess
        from lumen_service import program
        opened, _ = QProcess.startDetached(program(), ['engine-auth', action, '--desktop'])
        self.stale = opened
        self.say(tr('Schließe den Dialog in OpenCode ab und teste den Zugang dann hier.') if opened
                 else tr('Der OpenCode-Dialog konnte nicht geöffnet werden.'))
