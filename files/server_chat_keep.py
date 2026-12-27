"""What Chat & Meet keeps over a restart of its window: the page hands this window one text per account (the words of
its drafts and its unsent messages, never a file) and gets it back at the next start.

The page knows it as `window.lumenKept`: `get()` answers the text (empty: nothing is kept) and rejects when it cannot read
it, never "nothing" for a failure; `set(text)` keeps it (an empty text takes it away) and answers whether it was kept.
The window knows whose it is: server, account and device come from its binding, so the page cannot ask for another
account's text. The text lies in the user's own file beside the pairing, written and read by the Lumen service
(`native/service/src/kept.rs`, `kept.*`); it goes with the pairing (`lumen_connect.forget_kept`)."""
import hashlib
import json

from PySide6.QtCore import QObject, Slot
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEngineScript

import lumen_service
from lumen_i18n import tr
from server_code_host import channel_source


def scope(binding):
    """The file of one server, account and device: the service takes nothing else for a path."""
    return hashlib.sha256(json.dumps([binding.origin, binding.account, binding.device]).encode()).hexdigest()


class Keep(QObject):
    def __init__(self, window):
        super().__init__()
        self.window = window
        # The page's last read or write was kept: only then the window may tell the person that it will be there again.
        self.kept = False

    def _ours(self):
        w = self.window
        # A window that is still open when its pairing ends keeps nothing and gives nothing. One that only lost its
        # connection goes on keeping: what she writes meanwhile must survive closing it.
        return bool(not w._disposed and (w._live and w.session.usable or w._away) and w.page is not None
                    and not w._disconnected()
                    and w.session.binding == w._binding
                    and w.page.url().toString().startswith(w._binding.origin + '/'))

    def _ask(self, request):
        try:
            answer = lumen_service.ask(dict(request, scope=scope(self.window._binding)))
        except (OSError, ValueError, OverflowError):
            answer = {}
        self.kept = self._ours() and ('text' in answer or answer.get('ok') is True)
        return answer

    @Slot(result=str)
    def get(self):
        """`{"text": …}` as JSON, or nothing at all when it could not be read: the page must not take a failure for "nothing kept"."""
        if not self._ours():
            return ''
        answer = self._ask(dict(op='kept.read'))
        return json.dumps(dict(text=answer['text'])) if isinstance(answer.get('text'), str) else ''

    @Slot(str, result=bool)
    def set(self, text):
        if not self._ours():
            return False
        self._ask(dict(op='kept.write', text=text))
        return self.kept

    @property
    def question(self):
        """What closing the window asks instead of the general question: a file or recording is lost, words and unsent messages stay."""
        return tr('Datei oder Aufnahme verwerfen und schließen? '
                  'Nicht gesendete Nachrichten und Entwürfe bleiben für das nächste Öffnen erhalten.')


def install(window):
    channel = QWebChannel(window.page)
    keep = Keep(window)
    channel.registerObject('keep', keep)
    window.page.setWebChannel(channel)
    script = QWebEngineScript()
    script.setName('Lumen Chat kept text')
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setRunsOnSubFrames(False)
    # `window.lumenKept` exists at once; its calls wait for the channel. Only this window's own origin gets it.
    script.setSourceCode(channel_source() + "\n(()=>{if(location.origin!==" + json.dumps(window._binding.origin) + ")return;"
        "const ready=new Promise(done=>new QWebChannel(qt.webChannelTransport,c=>done(c.objects.keep)));"
        "Object.defineProperty(window,'lumenKept',{value:Object.freeze({"
        "get:()=>ready.then(keep=>new Promise((done,fail)=>keep.get(r=>{try{if(r==='')throw 0;done(JSON.parse(r).text);}catch(e){fail(new Error('not read'));}}))),"
        "set:text=>ready.then(keep=>new Promise(done=>keep.set(String(text),done)))})});})();")
    window.page.scripts().insert(script)
    window._chat_keep, window._chat_channel = keep, channel
