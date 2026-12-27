import io
import json
import ssl
import unittest
from datetime import datetime, timedelta, timezone
from email.message import Message
from unittest.mock import patch

import server_app_session as host


USER = '72000000-0000-4000-8000-000000000001'
DEVICE = '72000000-0000-4000-8000-000000000002'
ORIGIN = 'https://lumen.test'
NOW = datetime(2026, 10, 21, tzinfo=timezone.utc)


class Response(io.BytesIO):
    def __init__(self, data, cookie=None):
        super().__init__(json.dumps(data).encode())
        self.headers = Message()
        if cookie is not None:
            self.headers.add_header('Set-Cookie', cookie)


class SessionTest(unittest.TestCase):
    def test_photos_is_one_scoped_server_app(self):
        photo = host.Binding(ORIGIN, USER, DEVICE, 'photos')
        self.assertEqual(host.APPS['photos'], ('photos', 'photos'))
        self.assertEqual(host.APP_NAMES['photos'], ('Lumen Photos', 'lumen-photos'))
        self.assertEqual(photo.url, ORIGIN + '/?app=photos&presentation=desktop')
        self.assertTrue(photo.navigation(photo.url + '&photo=' + USER))
        for value in (photo.url + '&app=inbox', photo.url + '&token=secret',
                      photo.url.replace(ORIGIN, 'https://other.test'), ORIGIN + '/inbox-message.html'):
            self.assertFalse(photo.navigation(value))
        self.assertFalse(photo.preview_navigation(ORIGIN + '/inbox-message.html'))

    def test_chat_is_one_scoped_server_app_that_opens_at_a_message(self):
        chat = host.Binding(ORIGIN, USER, DEVICE, 'chat')
        self.assertEqual((host.APPS['chat'], host.APP_NAMES['chat']), (('chat', 'chat'), ('Lumen Chat & Meet', 'lumen-chat')))
        self.assertEqual(chat.url, ORIGIN + '/?app=chat&presentation=desktop')
        for message in ('7', USER):
            self.assertTrue(chat.navigation(chat.url + '&chat=' + USER + '&message=' + message))
        for value in (chat.url + '&message=7', chat.url + '&chat=' + USER + '&message=0',
                      chat.url + '&chat=' + USER + '&message=7&message=8', chat.url + '&chat=nobody',
                      chat.url + '&token=secret', chat.url.replace(ORIGIN, 'https://other.test')):
            self.assertFalse(chat.navigation(value), value)
        photos = host.Binding(ORIGIN, USER, DEVICE, 'photos')
        self.assertFalse(photos.navigation(photos.url + '&message=7'))
        from server_app_links import clicked_reference
        ref = dict(version=2, app='chat', id=DEVICE, title='Lumen Chat & Meet', item_id='7',
                   locator=dict(server=ORIGIN, account=USER))
        address = chat.reference_url(ref)
        self.assertEqual(address, ORIGIN + '/?app=chat&chat=' + DEVICE + '&message=7&presentation=desktop')
        self.assertEqual(clicked_reference(address, chat), ref)
        for wrong in ('0', '../x', None):
            with self.assertRaises(host.SessionError):
                chat.reference_url(dict(ref, item_id=wrong))

    def test_inbox_browser_handoff_only_allows_own_exact_authorization_launch(self):
        inbox = host.Binding(ORIGIN, USER, DEVICE, 'inbox')
        path = ORIGIN + '/api/inbox/oauth/launch/' + 'a' * 43
        self.assertTrue(inbox.oauth_launch(path))
        for bad in (path+'?redirect=x',path+'#x',path+'/extra',path.replace(ORIGIN,'https://evil.test'),
                    path.replace('/launch/','/callback/'),path+'a', 'https://accounts.google.com/'):
            self.assertFalse(inbox.oauth_launch(bad),bad)
        self.assertFalse(self.binding.oauth_launch(path))

    def test_code_draft_keeps_large_unicode_text_without_a_size_rule(self):
        config=dict(server=ORIGIN,device_id=DEVICE,token='synthetic-device-token')
        code=host.AppSession(config,host.Binding(ORIGIN,USER,DEVICE,'code'))
        text='Ungekürzter Code · ä\n'*100000
        code.remember_draft(text)
        self.assertEqual(code.draft(code.binding),text)
        with self.assertRaises(host.SessionError):code.remember_draft(None)
        other=host.AppSession(config,host.Binding(ORIGIN,USER,DEVICE,'compose'))
        with self.assertRaises(host.SessionError):other.remember_draft(text)

    def test_only_code_can_embed_known_sandbox_preview_routes(self):
        code=host.Binding(ORIGIN,USER,DEVICE,'code')
        path=ORIGIN+'/api/code-library/'+USER
        for value in (path+'/code-document?entry_revision=1&repo_revision=1&sha256='+('a'*64)+'&channel='+('b'*32),
                      path+'/document?revision=1&channel='+('b'*32)+'&draft=true', 'about:srcdoc'):
            with self.subTest(value=value):
                self.assertTrue(code.preview_navigation(value))
                for app in host.APPS:
                    if app!='code':self.assertFalse(host.Binding(ORIGIN,USER,DEVICE,app).preview_navigation(value))
        for value in (path+'/code-document?token=x',path+'/document?channel=a&channel=b',
                      path+'/document#secret',path.replace(ORIGIN,'https://foreign.test')+'/document',
                      path+'/app-note',path+'/document/extra',path.replace(USER,'../secret')+'/document',
                      ORIGIN+'/?app=code&presentation=desktop','about:blank','about:srcdoc?token=x',
                      'data:text/html,unsafe','file:///etc/passwd',None):
            with self.subTest(value=value):self.assertFalse(code.preview_navigation(value))

    def test_only_inbox_can_embed_its_exact_mail_document(self):
        inbox=host.Binding(ORIGIN,USER,DEVICE,'inbox')
        document=ORIGIN+'/inbox-message.html'
        self.assertTrue(inbox.preview_navigation(document))
        self.assertFalse(inbox.navigation(document))
        for app in host.APPS:
            if app!='inbox':self.assertFalse(host.Binding(ORIGIN,USER,DEVICE,app).preview_navigation(document))
        for value in (document+'?token=x',document+'#mail',document+'/',
                      document.replace(ORIGIN,'https://foreign.test'),
                      document.replace(ORIGIN,ORIGIN+'.foreign.test'),
                      document.replace('https://','https://user@'),
                      ORIGIN+'/api/me',ORIGIN+'/?app=inbox&presentation=desktop',
                      'about:srcdoc','about:blank','blob:'+document,'data:text/html,unsafe',None):
            with self.subTest(value=value):self.assertFalse(inbox.preview_navigation(value))

    def setUp(self):
        self.binding = host.Binding(ORIGIN, USER, DEVICE, 'compose')
        self.config = dict(server=ORIGIN, device_id=DEVICE, token='native-only-fixture')
        self.native_calls, self.web_calls, self.native_options = [], [], []
        self.clock = 10
        self.exchange = dict(user_id=USER, device_id=DEVICE, app='compose', access='read',
                             csrf='csrf-fixture', expires=(NOW + timedelta(seconds=900)).isoformat())
        self.me = dict(user=dict(id=USER, device_id=DEVICE, desktop_app='compose',
                                device_kind='desktop', admin=False, capabilities=['translate'],
                                csrf='csrf-fixture'))
        self.cookie = 'lumen_session=' + 'c' * 43 + '; Path=/; Max-Age=900; Secure; HttpOnly; SameSite=Strict'
        self.native = patch.object(host.lumen_connect, 'request', self.native_request).start()
        patch.object(host.lumen_connect, 'tls_context', return_value=None).start()
        self.opener = patch.object(host.urllib.request, 'build_opener').start().return_value
        self.opener.open.side_effect = self.web_request
        self.addCleanup(patch.stopall)

    def native_request(self, config, path, body=None, **kwargs):
        self.native_calls.append((dict(config), path, body))
        self.native_options.append((path, kwargs))
        if path == '/bridge/me':
            return dict(id=USER, device_id=DEVICE, capabilities=['translate'])
        if path == '/bridge/apps/session-renew':
            return {k:self.exchange[k] for k in ('user_id','device_id','app','expires')}
        return dict(ticket='t' * 43, expires=(NOW + timedelta(seconds=30)).isoformat())

    def web_request(self, request, **kwargs):
        self.web_calls.append(request)
        if request.full_url.endswith('/exchange'):
            return Response(self.exchange, self.cookie)
        return Response(self.me)

    def session(self):
        return host.AppSession(self.config, self.binding, now=lambda: NOW, clock=lambda: self.clock)

    def test_only_the_ticket_asks_the_service_to_present_the_persons_key(self):
        """The key is presented by the service, never passed through here; only the ticket asks for it."""
        session = self.session(); session.connect()
        options = dict((path, kwargs) for path, kwargs in self.native_options)
        self.assertIs(options['/bridge/apps/session-ticket'].get('seat'), True)
        self.assertFalse(options['/bridge/me'].get('seat'))
        self.clock = 860
        session.check()
        renewals = [kwargs for path, kwargs in self.native_options if path == '/bridge/apps/session-renew']
        self.assertTrue(renewals and not any(kwargs.get('seat') for kwargs in renewals))
        self.assertNotIn('native-only-fixture', json.dumps([kwargs for _, kwargs in self.native_options]))

    def test_the_session_keeps_what_the_service_did_with_the_ticket(self):
        """Every window shows its one calm line from it (seat_notice.py): "used", "missing" or "rejected"."""
        from lumen_connect import Answer
        for state in ('used', 'missing', 'rejected'):
            def request(config, path, body=None, **kwargs):
                value = self.native_request(config, path, body, **kwargs)
                if path.endswith('/session-ticket'):
                    value = Answer(value); value.seat = state
                return value
            with patch.object(host.lumen_connect, 'request', side_effect=request):
                session = self.session(); session.connect()
            self.assertEqual(session.seat, state)
        # A service that says nothing (an older one, a fake): unknown, so no line.
        session = self.session()
        self.assertIsNone(session.seat)
        session.connect()
        self.assertIsNone(session.seat)

    def test_exchange_and_me_use_separate_credentials(self):
        session = self.session(); session.connect()
        self.assertTrue(session.usable)
        self.assertEqual(session.url, ORIGIN + '/?app=translate&presentation=desktop')
        ticket = self.native_calls[1]
        self.assertEqual(ticket[1], '/bridge/apps/session-ticket')
        self.assertEqual(ticket[2]['app'], 'compose')
        self.assertRegex(ticket[2]['challenge'], '^[a-f0-9]{64}$')
        payload = json.loads(self.web_calls[0].data)
        self.assertEqual(payload['user_id'], USER)
        self.assertEqual(payload['device_id'], DEVICE)
        self.assertEqual(payload['app'], 'compose')
        for request in self.web_calls:
            self.assertIsNone(request.get_header('Authorization'))
            self.assertNotIn(self.config['token'], request.full_url)
            self.assertNotIn(self.config['token'], str(request.headers))
        self.assertIn('lumen_session=', self.web_calls[1].get_header('Cookie'))
        self.assertNotIn(self.config['token'], repr(session))

    def test_current_server_64_character_cookie_uses_existing_transport(self):
        token = 'Aa0_' * 16
        self.cookie = self.cookie.replace('c' * 43, token)
        session = self.session(); session.connect()
        self.assertTrue(session.usable)
        self.assertEqual(session._cookie, token.encode('ascii'))
        self.assertEqual(self.web_calls[1].get_header('Cookie'), 'lumen_session=' + token)
        self.assertEqual(len(self.native_calls[1][2]['challenge']), 64)
        self.assertEqual(len(json.loads(self.web_calls[0].data)['verifier']), 43)
        self.assertTrue(all(request.get_header('Authorization') is None for request in self.web_calls))

    def test_native_request_keeps_cookie_scope_and_checks_current_identity(self):
        session=self.session();session.connect()
        result={'id':USER,'body':'x'*100000}
        def response(request,**kwargs):
            self.web_calls.append(request)
            return Response(result if request.full_url.endswith('/documents') else self.me)
        self.opener.open.side_effect=response
        self.assertEqual(session.request('/api/documents',{'title':'Lumen'},max_bytes=1024**2),result)
        sent=[r for r in self.web_calls if r.full_url.endswith('/documents')]
        self.assertEqual(len(sent),1);self.assertEqual(sent[0].get_header('Origin'),ORIGIN)
        self.assertEqual(sent[0].get_header('X-lumen-csrf'),'csrf-fixture')
        self.assertIsNone(sent[0].get_header('Authorization'))
        self.assertTrue(session.usable)

    def test_native_request_rejects_external_paths_and_unbounded_responses_before_io(self):
        session=self.session();session.connect();before=len(self.web_calls)
        for path in ('https://other.invalid/api/documents','//other.invalid/api/documents','/bridge/me',
                     '/api/documents#fragment','/api/documents\n','/api/../bridge/me','/api/%2e%2e/bridge/me'):
            with self.subTest(path=path),self.assertRaises(host.SessionError):session.request(path)
        for maximum in (0,-1,16*1024**2+1,True,'100'):
            with self.subTest(maximum=maximum),self.assertRaises(host.SessionError):session.request('/api/documents',max_bytes=maximum)
        self.assertEqual(len(self.web_calls),before)

    def test_uncertain_native_write_never_retries(self):
        session=self.session();session.connect();sent=[]
        def response(request,**kwargs):
            if request.full_url.endswith('/documents'):
                sent.append(request);raise TimeoutError()
            return Response(self.me)
        self.opener.open.side_effect=response
        with self.assertRaises(host.SessionError):session.request('/api/documents',{'title':'Lumen'})
        self.assertTrue(session.uncertain);self.assertFalse(session.usable)
        with self.assertRaises(host.SessionError):session.request('/api/documents',{'title':'Lumen'})
        session.suspend('offline')
        self.assertFalse(session.check())
        with self.assertRaises(host.SessionError):session.connect()
        self.assertEqual(len(sent),1)

    def test_known_native_conflict_is_not_an_uncertain_write(self):
        session=self.session();session.connect()
        def response(request,**kwargs):
            if request.full_url.endswith('/documents'):
                raise host.urllib.error.HTTPError(request.full_url,409,'Conflict',{},None)
            return Response(self.me)
        self.opener.open.side_effect=response
        with self.assertRaises(host.urllib.error.HTTPError):session.request('/api/documents',{'title':'Lumen'})
        self.assertFalse(session.uncertain);self.assertTrue(session.usable)

    def test_native_write_result_is_not_released_after_identity_changes(self):
        session=self.session();session.connect()
        def response(request,**kwargs):
            if request.full_url.endswith('/documents'):
                session.close('identity');return Response({'id':USER})
            return Response(self.me)
        self.opener.open.side_effect=response
        with self.assertRaises(host.SessionError):session.request('/api/documents',{'title':'Lumen'})
        self.assertFalse(session.usable);self.assertTrue(session.uncertain)

    def test_late_native_conflict_body_is_closed_after_expiry_or_identity_change(self):
        for change in ('identity','expired'):
            session=self.session();session.connect();response_body=io.BytesIO(b'Old account response')
            def response(request,**kwargs):
                if request.full_url.endswith('/documents'):
                    if change=='identity':session.close('identity')
                    else:self.clock+=901
                    raise host.urllib.error.HTTPError(request.full_url,409,'Conflict',{},response_body)
                return Response(self.me)
            self.opener.open.side_effect=response
            with self.subTest(change=change),self.assertRaises(host.SessionError):session.request('/api/documents',{'title':'Lumen'})
            self.assertTrue(response_body.closed);self.assertTrue(session.uncertain)
            self.opener.open.side_effect=self.web_request

    def test_cookie_rejects_other_lengths_and_invalid_alphabet(self):
        original = self.cookie
        for token in ['c' * n for n in (42, 44, 63, 65)] + ['c' * 42 + '!', 'c' * 63 + '!']:
            with self.subTest(length=len(token), invalid_alphabet='!' in token):
                self.cookie = original.replace('c' * 43, token)
                session = self.session(); before = len(self.web_calls)
                with self.assertRaises(host.SessionError): session.connect()
                self.assertFalse(session.usable)
                self.assertEqual(len(self.web_calls), before + 1)

    def test_64_character_ticket_is_not_a_valid_session_ticket(self):
        def oversized_ticket(config, path, body=None, **kwargs):
            value = self.native_request(config, path, body, **kwargs)
            return dict(value, ticket='t' * 64) if path.endswith('/session-ticket') else value
        with patch.object(host.lumen_connect, 'request', side_effect=oversized_ticket):
            with self.assertRaises(host.SessionError): self.session().connect()
        self.assertEqual(self.web_calls, [])

    def test_origin_and_ids_reject_ambiguous_or_foreign_binding(self):
        for origin in ['http://lumen.test', ORIGIN+'/', ORIGIN+'?x=1', ORIGIN+'#x',
                       'https://user@lumen.test', ORIGIN+'\\evil', ORIGIN+'%2f', ORIGIN+'\n']:
            with self.subTest(origin=origin), self.assertRaises(host.SessionError):
                host.Binding(origin, USER, DEVICE, 'compose')
        for app in ['reader', 'files', 'translate', 'constructor']:
            with self.subTest(app=app), self.assertRaises(host.SessionError):
                host.Binding(ORIGIN, USER, DEVICE, app)
        with self.assertRaises(host.SessionError):
            host.AppSession(dict(self.config, server='https://other.test'), self.binding)
        with self.assertRaises(host.SessionError):
            host.Binding(ORIGIN, 'not-a-uuid', DEVICE, 'compose')

    def test_exchange_rejects_wrong_actor_app_device_and_deadline(self):
        for key,value in [('user_id',DEVICE),('device_id',USER),('app','notes'),('access','admin'),
                          ('expires',(NOW-timedelta(seconds=1)).isoformat()),
                          ('expires',(NOW+timedelta(hours=1)).isoformat())]:
            with self.subTest(key=key,value=value):
                original=self.exchange; self.exchange=dict(original, **{key:value})
                with self.assertRaises(host.SessionError):self.session().connect()
                self.exchange=original

    def test_cookie_must_be_host_only_secure_and_http_only(self):
        original=self.cookie
        for cookie in [original.replace('; Secure',''),original.replace('; HttpOnly',''),
                       original.replace('Strict','Lax'),original+'; Domain=other.test',
                       original.replace('Max-Age=900','Max-Age=9000'),original.replace('Path=/','Path=/api'),
                       'other=secret; Secure; HttpOnly; SameSite=Strict']:
            with self.subTest(cookie=cookie):
                self.cookie=cookie
                with self.assertRaises(host.SessionError):self.session().connect()
        self.cookie=original

    def test_me_checks_current_binding_and_never_admin(self):
        for key,value in [('id',DEVICE),('device_id',USER),('desktop_app','notes'),
                          ('device_kind','mobile'),('admin',True),('capabilities',['translate','vault']),
                          ('csrf','different')]:
            with self.subTest(key=key):
                original=self.me;self.me=dict(user=dict(original['user'],**{key:value}))
                with self.assertRaises(host.SessionError):self.session().connect()
                self.me=original

    def test_the_chat_window_stays_open_while_its_device_holds_chat_and_more(self):
        """The Server gives the chat window the rights of its device; every other window keeps the one right it asked for,
        and a device without chat keeps the chat window shut."""
        def request(config, path, body=None, **kwargs):
            value = self.native_request(config, path, body, **kwargs)
            return dict(value, capabilities=['chat', 'notes', 'tasks']) if path == '/bridge/me' else value
        for app, rights, opens in (('chat', ['chat'], True), ('chat', ['chat', 'tasks'], True),
                                   ('chat', ['tasks', 'drive', 'chat'], True), ('chat', ['tasks'], False),
                                   ('chat', [], False), ('chat', 'chat', False),
                                   ('notes', ['notes'], True), ('notes', ['notes', 'tasks'], False)):
            with self.subTest(app=app, rights=rights), patch.object(host.lumen_connect, 'request', side_effect=request):
                self.binding = host.Binding(ORIGIN, USER, DEVICE, app)
                self.exchange = dict(self.exchange, app=app)
                self.me = dict(user=dict(self.me['user'], desktop_app=app, capabilities=rights))
                if opens:
                    session = self.session(); session.connect()
                    self.assertTrue(session.usable)
                    self.assertTrue(session.check())
                else:
                    with self.assertRaises(host.SessionError):self.session().connect()

    def test_monotonic_expiry_and_revoke_close_access(self):
        session=self.session();session.connect();self.clock=911
        self.assertFalse(session.usable)
        self.assertEqual(session.state,'expired')
        session=self.session();self.clock=10;session.connect()
        self.opener.open.side_effect=host.urllib.error.HTTPError(ORIGIN+'/api/me',403,'fixture',{},None)
        self.assertFalse(session.check())
        self.assertEqual(session.state,'expired')
        self.assertFalse(session.usable)

    def test_near_expiry_renews_only_auth_without_rotating_cookie_or_losing_draft(self):
        session=self.session();session.connect();session.remember_draft('Noch nicht gespeichert')
        cookie,csrf=session._cookie,session._csrf
        self.clock=860
        self.assertTrue(session.check())
        self.assertEqual(session._cookie,cookie);self.assertEqual(session._csrf,csrf)
        self.assertEqual(session.draft(self.binding),'Noch nicht gespeichert')
        self.assertGreater(session._deadline,1000)
        self.assertEqual(self.native_calls[-1][1],'/bridge/apps/session-renew')
        self.assertEqual(self.native_calls[-1][2],dict(app='compose',session_hash=host.hashlib.sha256(cookie).hexdigest()))
        self.assertEqual(sum(r.get_method()=='POST' for r in self.web_calls),1)

    def test_expired_bound_session_can_be_verified_again_without_a_new_web_login(self):
        session=self.session();session.connect();self.clock=911
        self.assertFalse(session.usable)
        self.assertTrue(session.check());self.assertTrue(session.usable)
        self.assertEqual(sum(r.get_method()=='POST' for r in self.web_calls),1)

    def test_late_or_wrong_renewal_never_reopens_session(self):
        for change in ('closed','account','app','deadline'):
            self.clock=10;session=self.session();session.connect();self.clock=860
            def renewal(config,path,body=None,**kwargs):
                if path.endswith('/session-renew'):
                    value={k:self.exchange[k] for k in ('user_id','device_id','app','expires')}
                    if change=='closed':session.close()
                    elif change=='account':value['user_id']=DEVICE
                    elif change=='app':value['app']='notes'
                    else:value['expires']=(NOW+timedelta(hours=2)).isoformat()
                    return value
                return self.native_request(config,path,body,**kwargs)
            with patch.object(host.lumen_connect,'request',side_effect=renewal):
                self.assertFalse(session.check());self.assertFalse(session.usable)

    def test_interruption_preserves_bound_draft_without_replay(self):
        session=self.session();session.connect();session.remember_draft('Ungesendeter Text')
        calls=len(self.web_calls);session.suspend('offline')
        self.assertEqual(session.draft(self.binding),'Ungesendeter Text')
        self.assertTrue(session.check())
        self.assertEqual(len(self.web_calls),calls+1)
        self.assertTrue(all(r.get_method()=='GET' for r in self.web_calls[calls:]))
        with self.assertRaises(host.SessionError):session.draft(host.Binding(ORIGIN,DEVICE,USER,'compose'))

    def test_late_metadata_response_does_not_reopen_closed_session(self):
        session=self.session();session.connect()
        def late(*args,**kwargs):
            session.close();return Response(self.me)
        self.opener.open.side_effect=late
        self.assertFalse(session.check())
        self.assertFalse(session.usable)

    def test_navigation_accepts_only_exact_app_document_and_bound_origin(self):
        self.assertTrue(self.binding.navigation(self.binding.url))
        self.assertTrue(self.binding.navigation(self.binding.url+'#main-content'))
        for value in (None,ORIGIN+'\n/?app=translate&presentation=desktop',
                      ORIGIN+'/?app=translate&app=note&presentation=desktop',
                      ORIGIN+'/?app=translate&presentation=desktop&token=fixture',
                      ORIGIN+'/?app=translate&presentation=desktop#other',
                      ORIGIN+'.evil/?app=translate&presentation=desktop'):
            with self.subTest(value=value):self.assertFalse(self.binding.navigation(value))
        for value in (None,ORIGIN+'\t/api/me','http://lumen.test/api/me',
                      ORIGIN+'.evil/api/me',ORIGIN+'@other.test/api/me',ORIGIN+'\\api/me'):
            with self.subTest(value=value):self.assertFalse(self.binding.resource(value))

    def test_typed_reference_navigation_is_scoped_and_canonical(self):
        for app,page,key in (('notes','note','note'),('projects','projects','project'),('code','code','entry')):
            binding=host.Binding(ORIGIN,USER,DEVICE,app)
            ref=dict(version=2,app=page,id=USER,title='Lumen source',locator=dict(server=ORIGIN,account=USER))
            value=binding.reference_url(ref)
            self.assertTrue(binding.navigation(value));self.assertIn(key+'='+USER,value)
            self.assertNotIn('account',value)
            for invalid in (value+'&'+key+'='+DEVICE,value.replace(USER,'../note'),value+'&token=secret'):
                with self.subTest(value=invalid):self.assertFalse(binding.navigation(invalid))
            for foreign in (dict(ref,locator=dict(server=ORIGIN,account=DEVICE)),dict(ref,app='note' if page!='note' else 'projects')):
                with self.assertRaises(ValueError):binding.reference_url(foreign)

    def test_only_wss_sources_of_connect_src_name_a_meeting_service(self):
        policy = (b"default-src 'self' wss://default.test; connect-src 'self' wss://Meet.test ws://plain.test "
                  b"https://web.test wss: wss://*.wild.test wss://who@user.test wss://other.test:7443/rtc; "
                  b"media-src wss://media.test")
        self.assertEqual(host.meeting_services({b'content-security-policy': [policy], b'X-Other': [b'wss://x.test']}),
                         {('meet.test', 443), ('other.test', 7443)})
        self.assertEqual(host.meeting_services({b'Content-Security-Policy': [b"connect-src 'self'"]}), set())
        for address in ('https://meet.test/rtc', 'ws://meet.test', 'wss://meet.test:99999', 'wss:///rtc'):
            self.assertIsNone(host.meeting_service(address), address)

    def test_a_connect_without_an_answer_is_a_lost_connection_not_a_refusal(self):
        gateway=lambda code:host.urllib.error.HTTPError(ORIGIN,code,'fixture',Message(),None)
        unreachable=host.urllib.error.URLError(ConnectionRefusedError())
        certificate=host.urllib.error.URLError(ssl.SSLCertVerificationError(1,'unknown issuer'))
        for failure,state in ((ConnectionRefusedError(),'offline'),(unreachable,'offline'),(TimeoutError(),'offline'),
                              (gateway(502),'offline'),(gateway(503),'offline'),(gateway(500),'unavailable'),
                              (gateway(403),'unavailable'),(certificate,'unavailable'),
                              (FileNotFoundError(2,'the CA file'),'unavailable'),
                              # A proxy that takes the connection and closes it says nothing, whatever TLS calls that.
                              (host.urllib.error.URLError(ssl.SSLEOFError(8,'eof')),'offline'),
                              (ssl.SSLEOFError(8,'eof'),'offline')):
            with self.subTest(failure=repr(failure)),patch.object(host.lumen_connect,'request',side_effect=failure):
                session=self.session()
                with self.assertRaises(host.SessionError) as caught:session.connect()
                self.assertEqual((session.state,caught.exception.kind),(state,state))

    def test_a_device_the_server_no_longer_knows_is_revoked_not_unavailable(self):
        session=self.session()
        refused=host.urllib.error.HTTPError(ORIGIN,401,'unknown',Message(),None)
        with patch.object(host.lumen_connect,'request',side_effect=refused):
            with self.assertRaises(host.SessionError):session.connect()
        self.assertEqual(session.state,'revoked')
        # An unconfirmed write does not hide it either.
        session=self.session();session.connect();session.uncertain=True
        session.close('revoked');session.suspend('revoked');session.suspend('offline')
        self.assertEqual(session.state,'revoked')

    def test_a_refused_session_is_revoked_only_when_the_device_key_gets_a_401(self):
        refuse=lambda code:host.urllib.error.HTTPError(ORIGIN,code,'fixture',Message(),None)
        for device,state in ((None,'expired'),(403,'expired'),(401,'revoked')):
            def native(config,path,body=None,**kwargs):
                if device and path=='/bridge/me':raise refuse(device)
                return self.native_request(config,path,body,**kwargs)
            for code,call in ((401,'check'),(403,'request'),(410,'check'),(403,'renew')):
                with self.subTest(device=device,code=code,call=call):
                    self.opener.open.side_effect=self.web_request;self.clock=10
                    session=self.session();session.connect()
                    def web(request,**kwargs):
                        if request.full_url.endswith('/documents' if call=='request' else '/api/me'):raise refuse(code)
                        return Response(self.me)
                    self.opener.open.side_effect=web
                    with patch.object(host.lumen_connect,'request',side_effect=native):
                        if call=='request':
                            with self.assertRaises(host.urllib.error.HTTPError):session.request('/api/documents')
                        elif call=='renew':
                            self.clock=860
                            with patch.object(host.lumen_connect,'request',side_effect=lambda c,path,body=None,**k:
                                    (_ for _ in ()).throw(refuse(code)) if path.endswith('/session-renew') else native(c,path,body,**k)):
                                self.assertFalse(session.check())
                        else:self.assertFalse(session.check())
                    self.assertEqual(session.state,state)

    def test_a_ready_session_outlives_two_failed_reads_in_every_window(self):
        session=self.session();session.connect()
        self.opener.open.side_effect=OSError('timeout')
        for usable in (True,True,False):
            self.assertFalse(session.check())
            self.assertEqual(session.usable,usable)
        self.assertEqual((session.state,session.can_renew),('offline',True))
        self.opener.open.side_effect=self.web_request
        self.assertTrue(session.check());self.assertEqual(session.missed,0)
        # A session past its time proves nothing any more: the first failed read ends it.
        self.clock+=901;self.opener.open.side_effect=OSError('timeout')
        self.assertFalse(session.check());self.assertEqual(session.state,'offline')

    def test_the_window_clock_counts_standby(self):
        """The Server's session runs on while the computer sleeps, `time.monotonic` does not: the window knows that its
        session ran out and renews it before it asks the Server anything."""
        boot,order=[1000.0],[]
        native,web=self.native_request,self.web_request
        self.opener.open.side_effect=lambda request,**kwargs:(order.append(request.full_url[len(ORIGIN):]),web(request))[1]
        def clock(kind):
            self.assertEqual(kind,host.time.CLOCK_BOOTTIME)
            return boot[0]
        with patch.object(host.time,'clock_gettime',clock),patch.object(host.lumen_connect,'request',
                side_effect=lambda c,path,body=None,**k:(order.append(path),native(c,path,body,**k))[1]):
            session=host.AppSession(self.config,self.binding,now=lambda:NOW)
            session.connect();order.clear();self.assertTrue(session.usable)
            boot[0]+=16*60  # asleep: only the clock that counts standby moved
            self.assertFalse(session.usable)
            self.assertTrue(session.check())
        self.assertEqual(order,['/bridge/apps/session-renew','/api/me'])

    def test_a_page_request_during_the_renewal_after_standby_does_not_void_it(self):
        session=self.session();session.connect();self.clock=911
        def renewal(config,path,body=None,**kwargs):
            if path.endswith('/session-renew'):self.assertFalse(session.usable)  # asked for every request of the page
            return self.native_request(config,path,body,**kwargs)
        with patch.object(host.lumen_connect,'request',side_effect=renewal):
            self.assertTrue(session.check())
        self.assertTrue(session.usable)

    def test_a_clock_a_little_behind_the_server_neither_locks_nor_lengthens_the_session(self):
        """Right after standby the clock can be a little behind: the Server's deadlines then look further away."""
        later=lambda seconds:(NOW+timedelta(seconds=seconds)).isoformat()
        self.exchange=dict(self.exchange,expires=later(902))
        def request(config,path,body=None,**kwargs):
            value=self.native_request(config,path,body,**kwargs)
            return dict(value,expires=later(32)) if path.endswith('/session-ticket') else value
        with patch.object(host.lumen_connect,'request',side_effect=request):
            session=self.session();session.connect();self.clock=860
            self.assertTrue(session.check())
        self.assertEqual(session._deadline,860+900)

    def test_close_during_ticket_creation_prevents_exchange(self):
        session=self.session();original=self.native_request
        def close_after_ticket(config,path,body=None,**kwargs):
            value=original(config,path,body,**kwargs)
            if path.endswith('/session-ticket'):session.close()
            return value
        with patch.object(host.lumen_connect,'request',side_effect=close_after_ticket):
            with self.assertRaises(host.SessionError):session.connect()
        self.assertFalse(session.usable);self.assertEqual(self.web_calls,[])


if __name__ == '__main__':unittest.main()
