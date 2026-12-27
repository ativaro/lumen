"""Native app-session boundary. No renderer, settings lookup or automatic writes."""
from dataclasses import dataclass
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
import hashlib
import http.client
import json
import re
import secrets
import ssl
import time
import urllib.error
import urllib.request

import lumen_connect
from lumen_i18n import tr


APPS = {'notes': ('note', 'notes'), 'projects': ('projects', 'projects'),
        'code': ('code', 'code'), 'compose': ('translate', 'translate'), 'audio': ('media', 'media'),
        'vault': ('vault', 'vault_sync'), 'inbox': ('inbox', 'inbox'), 'photos': ('photos', 'photos'),
        'chat': ('chat', 'chat')}
APP_NAMES = {'notes': ('Lumen Notes', 'lumen-wissen'), 'projects': ('Lumen Projekte', 'lumen-workbench'),
             'code': ('Lumen Code', 'lumen-code'), 'audio': ('Lumen Audio Studio', 'lumen-meetings'),
             'vault': ('Lumen Vault', 'lumen-vault'), 'inbox': ('Lumen Inbox', 'lumen-inbox'),
             'photos': ('Lumen Photos', 'lumen-photos'), 'chat': ('Lumen Chat & Meet', 'lumen-chat')}


def no_answer(error):
    """The Server said nothing, or only a gateway that there is none: the connection is missing, nothing is refused. A proxy
    that takes the connection and closes it says nothing either. A certificate or another TLS failure is an answer, and a
    file of this computer that cannot be read is neither."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code in (502, 503, 504)
    if isinstance(error, urllib.error.URLError):
        if not isinstance(error.reason, ssl.SSLError):
            return True
        error = error.reason
    return isinstance(error, (ConnectionError, TimeoutError, http.client.HTTPException, ssl.SSLEOFError))


class SessionError(ValueError):
    def __init__(self, kind='unavailable'):
        self.kind = kind
        super().__init__(tr('Die Lumen-App-Sitzung ist nicht verfügbar.'))


def origin(value):
    if not isinstance(value, str) or len(value) > 4096 or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127 or c in '\\%' for c in value):
        raise SessionError('identity')
    try:
        u = urlsplit(value)
        if (u.scheme != 'https' or not u.hostname or u.geturl() != value or u.path
                or u.query or u.fragment or u.username is not None or u.password is not None
                or u.netloc.endswith(':') or u.port is not None and not 0 < u.port <= 65535):
            raise ValueError
    except ValueError:
        raise SessionError('identity') from None
    return value


def meeting_service(value):
    """(host, port) of a `wss:` address, else None."""
    try:
        url = urlsplit(value)
        if url.scheme != 'wss' or not url.hostname or '*' in url.hostname or url.username is not None:return None
        return url.hostname, url.port or 443
    except ValueError:
        return None


def meeting_services(headers):
    """The services the Server's own page names beside itself: the `wss:` sources of `connect-src` in the policy sent
    with it, which is how it names the meeting service. `headers` maps a name to the raw values, both as bytes
    (Qt hands them over as QByteArray)."""
    found = set()
    for name, values in headers.items():
        if bytes(name).lower() != b'content-security-policy':continue
        for value in values:
            for directive in bytes(value).decode('latin-1').split(';'):
                words = directive.split()
                if words[:1] == ['connect-src']:found.update(filter(None, map(meeting_service, words[1:])))
    return found


@dataclass(frozen=True)
class Binding:
    origin: str
    account: str
    device: str
    app: str

    def __post_init__(self):
        origin(self.origin)
        try:
            if self.app not in APPS or any(str(UUID(x)) != x for x in (self.account, self.device)):
                raise ValueError
        except (TypeError, ValueError, AttributeError):
            raise SessionError('identity') from None

    @property
    def url(self):
        return self.origin + '/?app=' + APPS[self.app][0] + '&presentation=desktop'

    def navigation(self, value):
        """Only this single app document; no arbitrary links or secret query fields."""
        try:
            if not isinstance(value, str) or any(ord(c)<32 or ord(c)==127 or c=='\\' for c in value):return False
            u = urlsplit(value)
            query=parse_qs(u.query, keep_blank_values=True, strict_parsing=True)
            key={'notes':'note','projects':'project','code':'entry','audio':'record','inbox':'mail','photos':'photo','chat':'chat'}.get(self.app)
            calendar=self.app=='inbox' and 'calendar' in query
            if calendar:key='calendar'
            selected=None
            if key and key in query:
                selected=query.pop(key)
                if len(selected)!=1 or str(UUID(selected[0]))!=selected[0]:return False
            if calendar:
                item=query.pop('event',[])
                if not selected or len(item)!=1 or str(UUID(item[0]))!=item[0]:return False
            if self.app=='chat' and 'message' in query:
                from server_app_links import CHAT_MESSAGE
                item=query.pop('message')
                if not selected or len(item)!=1 or not CHAT_MESSAGE.fullmatch(item[0]):return False
            if self.app=='chat' and 'meeting' in query:
                item=query.pop('meeting')
                if not selected or len(item)!=1 or str(UUID(item[0]))!=item[0]:return False
            if self.app=='projects' and 'project_task' in query:
                item=query.pop('project_task')
                if not selected or len(item)!=1 or str(UUID(item[0]))!=item[0]:return False
            return (value.startswith(self.origin + '/') and origin(u.scheme+'://'+u.netloc) == self.origin
                    and u.path == '/' and u.fragment in ('', 'main-content')
                    and query == {
                        'app': [APPS[self.app][0]], 'presentation': ['desktop']})
        except (ValueError, SessionError):
            return False

    def reference_url(self, reference):
        from server_app_links import navigation
        if not isinstance(reference,dict) or reference.get('app')!=APPS[self.app][0]:raise SessionError('identity')
        try:route=navigation(reference,dict(server=self.origin,account=self.account))['route']
        except ValueError:raise SessionError('identity') from None
        value=self.origin+route+'&presentation=desktop'
        if not self.navigation(value):raise SessionError('identity')
        return value

    def oauth_launch(self, value):
        if self.app != 'inbox' or not self.resource(value):return False
        url = urlsplit(value)
        return bool(not url.query and not url.fragment and re.fullmatch(r'/api/inbox/oauth/launch/[A-Za-z0-9_-]{43}', url.path))

    def attachment(self, value):
        """The address that downloads a file of a chat message (a picture links to its preview), else None."""
        if self.app != 'chat' or not self.resource(value):return None
        url = urlsplit(value)
        if (url.fragment or url.query not in ('', 'preview=1')
                or not re.fullmatch(r'/api/chats/[0-9a-f-]{36}/messages/[0-9a-f-]{36}/file', url.path)):return None
        return self.origin + url.path

    def resource(self, value):
        try:
            if not isinstance(value, str) or any(ord(c)<32 or ord(c)==127 or c=='\\' for c in value):return False
            u = urlsplit(value)
            return (value.startswith(self.origin + '/') and origin(u.scheme+'://'+u.netloc) == self.origin
                    and not u.username and not u.password)
        except (ValueError, SessionError):
            return False

    def preview_navigation(self, value):
        """Only this app's sandbox documents; API previews retain their source guards."""
        if self.app=='inbox':return value==self.origin+'/inbox-message.html'
        if self.app!='code':return False
        if value=='about:srcdoc':return True
        try:
            if not isinstance(value,str) or len(value)>8192 or not self.resource(value):return False
            url=urlsplit(value);parts=url.path.split('/')
            if (url.fragment or len(parts)!=5 or parts[1:3]!=['api','code-library']
                    or str(UUID(parts[3]))!=parts[3]):return False
            allowed=({'entry_revision','repo_revision','sha256','channel','run_id','render'}
                if parts[4]=='code-document' else {'revision','channel','draft','render'} if parts[4]=='document' else set())
            query=parse_qs(url.query,keep_blank_values=True,strict_parsing=True)
            return bool(allowed and not set(query)-allowed and all(len(values)==1 for values in query.values()))
        except (ValueError,TypeError,AttributeError):return False


def standby_clock():
    """Seconds that also count while the computer sleeps: the Server's session runs on then, `time.monotonic` does not."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class AppSession:
    def __init__(self, config, binding, *, now=None, clock=standby_clock):
        if (origin(config.get('server')) != binding.origin or config.get('device_id') != binding.device
                or not isinstance(config.get('token'), str) or not config['token']
                or len(config['token']) > 200 or any(not 33 <= ord(c) <= 126 for c in config['token'])):
            raise SessionError('identity')
        self.binding = binding
        self._config = {k:config[k] for k in ('server', 'device_id', 'token', 'ca_file') if k in config}
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._clock = clock
        self._cookie = b''
        self._csrf = ''
        self._deadline = 0
        self._draft = ''
        self._generation = 0
        self.missed = 0  # failed reads of the session since the last good one
        self.answered = False  # the last of them was an answer (an error, a certificate), not silence (`no_answer`)
        self.uncertain = False
        self.state = 'disconnected'
        # What the service did with the ticket: "used" (the person's own key), "missing" or "rejected" (issued
        # with the device token, so that the Server does not count its tasks as hers); None until it is known.
        self.seat = None
        self.access = 'read'
        self.capabilities = ()  # the rights the device held when the session last connected (`/bridge/me`)

    @property
    def url(self):
        return self.binding.url

    @property
    def usable(self):
        if self._cookie and self._clock() >= self._deadline and self.state!='expired':
            self._generation += 1
            self.state = 'expired'
        return bool(self._cookie) and self.state == 'ready' and not self.uncertain

    @property
    def has_cookie(self):
        return bool(self._cookie) and self._clock() < self._deadline

    @property
    def can_renew(self):
        return bool(self._cookie) and not self.uncertain and self.state not in ('identity','revoked')

    def _ttl(self, value, maximum):
        try:
            ttl = (datetime.fromisoformat(value.replace('Z', '+00:00')) - self._now()).total_seconds()
            # Right after standby the clock can be a little behind the Server's: never use more than it may give.
            if not 0 < ttl <= maximum + 60:raise ValueError
            return min(ttl, maximum)
        except (TypeError, ValueError, AttributeError):
            raise SessionError('expired') from None

    def _http(self, path, body=None, *, max_bytes=65536):
        headers = {'Origin': self.binding.origin}
        if body is not None:headers['Content-Type'] = 'application/json'
        if self._cookie:
            headers['Cookie'] = 'lumen_session=' + self._cookie.decode('ascii')
            headers['X-Lumen-CSRF'] = self._csrf
        request = urllib.request.Request(self.binding.origin + path, headers=headers,
                                        data=json.dumps(body).encode() if body is not None else None)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=lumen_connect.tls_context(self._config)), lumen_connect.NoRedirect())
        with opener.open(request, timeout=10) as response:
            raw = response.read(max_bytes+1)
            if len(raw) > max_bytes:raise SessionError()
            return json.loads(raw), response.headers

    def request(self, path, body=None, *, max_bytes=65536):
        """Native reviewed handoffs use the same restricted app cookie and live proof."""
        if (type(max_bytes) is not int or not 1<=max_bytes<=16*1024**2 or not isinstance(path,str)
                or len(path)>4096 or any(c.isspace() or ord(c)<32 or ord(c)==127 or c=='\\' for c in path)):
            raise SessionError('request')
        target=urlsplit(path)
        if (target.scheme or target.netloc or target.fragment or target.geturl()!=path
                or not target.path.startswith('/api/') or '%' in target.path
                or any(part in ('','.','..') for part in target.path.split('/')[1:])):
            raise SessionError('request')
        if not self.check() or not self.usable:raise SessionError(self.state)
        generation=self._generation
        writing=body is not None
        try:
            result,_=self._http(path,body,max_bytes=max_bytes)
        except urllib.error.HTTPError as error:
            if generation!=self._generation or not self.usable:
                error.close()
                if writing:self.uncertain=True
                raise SessionError(self.state) from None
            if error.code in (401,403):self.close(self._refused())
            if 400<=error.code<500 and error.code!=408:
                if error.code not in (401,403) and not self.check():
                    error.close()
                    if writing:self.uncertain=True
                    raise SessionError(self.state) from None
                raise
            error.close()
            if writing:self.uncertain=True
            self.suspend()
            raise SessionError(self.state) from None
        except Exception:
            if writing:self.uncertain=True
            self.suspend()
            raise SessionError(self.state) from None
        if generation!=self._generation or not self.usable or not self.check():
            if writing:self.uncertain=True
            raise SessionError(self.state)
        return result

    def post_keyed(self, path, body):
        """One write that carries its own key, so that sending it again stores nothing twice: it leaves this session as
        it is, whatever comes back (`request` ends it on a refusal and locks it on a lost connection, which would shut
        the window that lends it). {"status": the Server's}, 0 when it went out and nothing came back."""
        try:
            self._http(path, body)
        except urllib.error.HTTPError as error:
            error.close()
            return {'status': error.code}
        except Exception:
            return {'status': 0}
        return {'status': 200}

    def connect(self):
        if self.uncertain:raise SessionError('uncertain')
        self.close()
        generation = self._generation
        try:
            me = lumen_connect.request(self._config, '/bridge/me', timeout=10)
            if generation != self._generation:raise SessionError('disconnected')
            if (me.get('id') != self.binding.account or me.get('device_id') != self.binding.device
                    or APPS[self.binding.app][1] not in me.get('capabilities', [])):
                raise SessionError('identity')
            self.capabilities = tuple(item for item in me['capabilities'] if isinstance(item, str))
            verifier = secrets.token_urlsafe(32)
            # The service presents the person's own key of this desktop with the ticket when it holds one: only a
            # session issued with it is hers for the server (its tasks are watched); the key never reaches here.
            ticket = lumen_connect.request(self._config, '/bridge/apps/session-ticket',
                {'app':self.binding.app, 'challenge':hashlib.sha256(verifier.encode()).hexdigest()}, timeout=10, seat=True)
            if generation != self._generation:raise SessionError('disconnected')
            self.seat = getattr(ticket, 'seat', None)
            if not re.fullmatch(r'[A-Za-z0-9_-]{43}', ticket.get('ticket', '')):raise SessionError()
            self._ttl(ticket.get('expires'), 30)
            result, headers = self._http('/api/auth/desktop/exchange',
                dict(ticket=ticket['ticket'], verifier=verifier, user_id=self.binding.account,
                     device_id=self.binding.device, app=self.binding.app))
            if generation != self._generation:raise SessionError('disconnected')
            if (result.get('user_id'), result.get('device_id'), result.get('app')) != (
                    self.binding.account, self.binding.device, self.binding.app):raise SessionError('identity')
            if result.get('access') not in ('read', 'read_write'):raise SessionError()
            ttl = self._ttl(result.get('expires'), 900)
            values = headers.get_all('Set-Cookie', [])
            cookie = SimpleCookie()
            if len(values) != 1:raise SessionError()
            cookie.load(values[0])
            if set(cookie) != {'lumen_session'}:raise SessionError()
            c = cookie['lumen_session']
            if (not re.fullmatch(r'(?:[A-Za-z0-9_-]{43}|[A-Za-z0-9_-]{64})', c.value) or not c['secure'] or not c['httponly']
                    or c['samesite'].lower() != 'strict' or c['domain'] or c['path'] != '/'
                    or not c['max-age'].isdigit() or not 0 < int(c['max-age']) <= 900):raise SessionError()
            csrf = result.get('csrf')
            if not isinstance(csrf, str) or not csrf or len(csrf) > 256:raise SessionError()
            self._cookie = c.value.encode('ascii'); self._csrf = csrf
            self._deadline = self._clock() + min(ttl, int(c['max-age']))
            self.access = result['access']
            if not self.check():raise SessionError(self.state)
        except SessionError as e:
            self.close(e.kind); raise
        except urllib.error.HTTPError as e:
            e.close(); self.close(self._refused() if e.code == 401 else 'offline' if no_answer(e) else 'unavailable')
            raise SessionError(self.state) from None
        except Exception as e:
            self.close('offline' if no_answer(e) else 'unavailable'); raise SessionError(self.state) from None

    def _rights_fit(self, rights):
        """A window holds the one right of its app; the chat window the rights of its device, among them chat, as the Server
        gives them to it. A device without chat keeps it shut."""
        area = APPS[self.binding.app][1]
        return rights == [area] or (self.binding.app == 'chat' and isinstance(rights, list) and area in rights)

    def check(self, *, display_role=None):
        if not self._cookie:
            self.close('expired'); return False
        try:
            # Note a deadline that passed (standby) first: noted by a page's request meanwhile, it would void this read.
            self.usable
            generation = self._generation
            if self.can_renew and self._deadline-self._clock()<=60:
                renewal = lumen_connect.request(self._config, '/bridge/apps/session-renew',
                    dict(app=self.binding.app, session_hash=hashlib.sha256(self._cookie).hexdigest()), timeout=10)
                if generation!=self._generation:return False
                if (renewal.get('user_id'),renewal.get('device_id'),renewal.get('app')) != (
                        self.binding.account,self.binding.device,self.binding.app):raise SessionError('identity')
                self._deadline=self._clock()+self._ttl(renewal.get('expires'),900)
            if self._clock()>=self._deadline:return False
            value, _ = self._http('/api/me')
            if generation != self._generation:return False
            user = value.get('user', {})
            if (user.get('id') != self.binding.account or user.get('device_id') != self.binding.device
                    or user.get('desktop_app') != self.binding.app or user.get('device_kind') != 'desktop'
                    or user.get('admin') is not False or not self._rights_fit(user.get('capabilities'))
                    or user.get('csrf') != self._csrf):
                self.close('identity'); return False
            self.state = 'uncertain' if self.uncertain else 'ready'
            self.missed = 0; self.answered = False
            if display_role is not None and self.usable:
                from lumen_service import account_role
                display_role(account_role(user, self.seat))
            return generation == self._generation and self.usable
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 410):self.close(self._refused())
            else:self._miss(e)
            e.close()
        except SessionError as e:
            self.close(e.kind)
        except Exception as e:
            self._miss(e)
        return False

    def _miss(self, error):
        """One rule for every window: a ready session outlives two failed reads in a row, so that a short drop neither
        locks a window nor takes a running meeting's page; the third locks, and the window then keeps trying."""
        self.missed += 1; self.answered = not no_answer(error)
        if not (self.state=='ready' and self.missed<3):self.suspend('offline')

    def _refused(self):
        """What a refused session means. Only a 401 on the device key says that the Server no longer knows this
        device; anything else, changed device rights above all, ends just this session."""
        try:lumen_connect.request(self._config, '/bridge/me', timeout=10)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 401:return 'revoked'
        except Exception:pass
        return 'expired'

    def web_cookie(self):
        if not self.usable:raise SessionError(self.state)
        return b'lumen_session=' + self._cookie + b'; Path=/; Secure; HttpOnly; SameSite=Strict'

    def suspend(self, reason='offline'):
        self._generation += 1
        # A withdrawn device stays one: neither a later event nor an unconfirmed write hides it.
        if self.state == 'revoked':reason = 'revoked'
        self.state = reason if reason in ('identity','revoked') else 'uncertain' if self.uncertain else reason

    def remember_draft(self, text):
        if not isinstance(text, str) or self.binding.app!='code' and len(text.encode('utf-8')) > 1024*1024:
            raise SessionError('draft')
        self._draft = text

    def draft(self, binding):
        if binding != self.binding:raise SessionError('identity')
        return self._draft

    def close(self, state='disconnected'):
        self._generation += 1
        self._cookie = b''; self._csrf = ''; self._deadline = 0
        self.state = state
