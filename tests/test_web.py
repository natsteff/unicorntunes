import http.cookiejar
import http.client
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import foxtunes as f
import web_server as w

A, B, C = ['spotify:track:' + c * 22 for c in 'abc']


class FakeSpotify:
    def __init__(self):
        self.calls = []
        self.state = {'item': {'uri': 'spotify:track:'+'x'*22, 'duration_ms': 100000},
                      'device': {'id': 'speaker'}, 'progress_ms': 90000, 'is_playing': True}
        self.error = None

    def call(self, path, method='GET', payload=None, params=None):
        self.calls.append((path, method, params))
        if method != 'GET':
            if self.error:
                raise self.error
            return {}
        if path == '/me/player':
            return self.state
        if path == '/me/player/devices':
            return {'devices': [{'id': 'speaker', 'name': 'UnicornPlayer - Garage', 'is_active': True}]}
        if path == '/search':
            return {'tracks': {'items': [{'uri': A, 'name': '<script>safe text</script>', 'artists': []}], 'next': 'next'}}
        return {}


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.api = FakeSpotify()
        self.app = w.App(Path(self.temp.name), self.api)
        self.sessions = [self.app.session('')[0] for _ in range(3)]
        for uri in (A, B, C):
            self.app.catalog[uri] = {'uri': uri, 'name': uri, 'artists': '', 'url': '', 'art': ''}

    def tearDown(self):
        self.app.db.close()
        self.temp.cleanup()

    def test_guest_wifi_settings_are_host_only_and_password_is_write_only(self):
        guest, host = self.sessions[:2]
        self.app.sessions[host]['host'] = True
        route = '/api/host/guest-wifi'
        fields = {'ssid':'Guest;Network', 'security':'WPA', 'password':'test;password'}
        with self.assertRaises(PermissionError):
            self.app.action(guest, route, fields)
        self.app.action(host, route, fields)
        self.assertTrue(self.app.room_state(guest)['guest_wifi_available'])
        self.assertEqual(self.app.room_state(guest)['guest_wifi_settings'], {})
        self.assertEqual(self.app.room_state(host)['guest_wifi_settings'],
                         {'ssid':'Guest;Network','security':'WPA','popup_title':'','popup_instructions':''})
        self.assertEqual(self.app.room_state(guest)['guest_wifi_popup']['title'], 'Join the Wi-Fi network')
        self.app.action(host, route, dict(fields, password='', popup_title='Join the Lounge network',
                                          popup_instructions='Scan to connect.'))
        self.assertEqual(self.app.room_state(guest)['guest_wifi_popup'],
                         {'title':'Join the Lounge network','instructions':'Scan to connect.'})
        self.app.action(host, route, dict(fields, password='', popup_title=' ', popup_instructions=''))
        self.assertEqual(self.app.room_state(guest)['guest_wifi_popup']['title'], 'Join the Wi-Fi network')
        self.app.action(host, route, dict(fields, password=''))
        self.assertEqual(self.app.meta('guest_wifi')['password'], fields['password'])
        self.app.action(host, route, dict(fields, security='nopass', password=''))
        self.assertEqual(self.app.meta('guest_wifi')['password'], '')
        self.app.action(host, route, dict(fields, ssid=''))
        self.assertFalse(self.app.room_state(guest)['guest_wifi_available'])

    def test_shopdesk_play_now_preserves_other_requests_and_requires_host(self):
        guest, host = self.sessions[:2]
        self.app.sessions[host]['host'] = True
        self.app.device = 'speaker'
        route = '/api/host/shopdesk-play-now'
        body = {'device':'speaker','uri':B}
        self.app.submit(guest, A)
        with self.assertRaises(PermissionError):
            self.app.action(guest, route, body)
        with self.assertRaises(PermissionError):
            self.app.action(guest, '/api/host/shopdesk-queue', body)
        with self.assertRaisesRegex(f.Failure, 'Select the playback player'):
            self.app.action(host, route, dict(body, device='other'))
        gathering = self.app.meta('gathering')
        self.assertEqual(self.app.action(host, route, body), {'ok':True})
        rows = {row['uri']:row['state'] for row in self.app.queue(host)}
        self.assertEqual(rows, {A:'waiting', B:'accepted'})
        self.assertEqual(self.app.meta('gathering'), gathering)
        self.assertFalse(self.app.enabled)

    def test_vote_order_ties_duplicate_vote_and_lock(self):
        for sid, uri in zip(self.sessions, (A, B, C)):
            self.app.submit(sid, uri)
        self.assertEqual([r['uri'] for r in self.app.queue('')], [A, B, C])
        self.app.vote(self.sessions[0], 3)
        self.app.vote(self.sessions[0], 3)
        self.assertEqual(self.app.queue('')[0]['uri'], A)
        self.assertEqual(next(r for r in self.app.queue('') if r['uri']==C)['votes'], 2)
        self.assertEqual(self.app.queue('')[0]['votes'], 1)
        self.app.vote(self.sessions[1], 2)
        self.assertEqual([r['uri'] for r in self.app.queue('')], [A, B, C])
        self.app.db.execute("UPDATE songs SET state='accepted' WHERE id=2")
        with self.assertRaises(f.Failure):
            self.app.vote(self.sessions[2], 2)

    def test_duplicate_and_configured_request_cap(self):
        self.app.set_meta('player_waiting_limits', {self.app.device: 3})
        for uri in (A, B, C):
            self.app.submit(self.sessions[0], uri)
        with self.assertRaises(f.Failure):
            self.app.submit(self.sessions[1], A)
        extra = 'spotify:track:'+'d'*22
        self.app.catalog[extra] = {'uri': extra}
        with self.assertRaises(f.Failure):
            self.app.submit(self.sessions[0], extra)

    def test_waiting_limit_override_and_host_confirmation(self):
        host, guest = self.sessions[:2]
        self.app.sessions[host]['host'] = True
        self.app.device = 'lounge'
        self.assertEqual(self.app.waiting_request_limit(), {'limit':20,'source':'application default'})
        self.app.action(host, '/api/host/player-waiting-limit', {'device':'lounge','waiting_limit':2})
        self.assertEqual(self.app.waiting_request_limit(), {'limit':2,'source':'player'})
        self.app.set_meta('active_gathering_profile', {'rules':{'waiting_limit':1}})
        self.app.submit(host, A)
        confirm = self.app.action(host, '/api/request', {'uri':B})['confirmation']
        self.assertEqual(confirm, {'count':1,'limit':1})
        self.assertEqual(len(self.app.queue(host)), 1)
        self.app.action(host, '/api/request', {'uri':B,'approved_limit':confirm})
        self.assertEqual(len(self.app.queue(host)), 2)
        self.app.submit(guest, C)
        extra = 'spotify:track:'+'d'*22
        self.app.catalog[extra] = {'uri':extra}
        with self.assertRaisesRegex(f.Failure, 'up to 1'):
            self.app.submit(guest, extra, confirm)

    def test_guests_cannot_call_any_host_action(self):
        for route in ('devices', 'settings', 'pause', 'skip', 'remove', 'logout'):
            with self.assertRaises(PermissionError):
                self.app.action(self.sessions[0], '/api/host/'+route, {})
        self.assertFalse(self.api.calls)

    def test_player_shortcut_links_are_host_only_and_player_specific(self):
        host, guest = self.sessions[:2]
        self.app.sessions[host]['host'] = True
        self.app.device = 'living-room'
        route = '/api/host/player-shortcut-links'
        shortcut = 'https://www.icloud.com/shortcuts/0123abc'
        guide = 'https://example.com/nfc#setup'
        body = {'device': 'speaker', 'shortcut': shortcut, 'guide': guide}
        with self.assertRaises(PermissionError):
            self.app.action(guest, route, body)
        self.app.action(host, route, body)
        self.app.action(host, route, {'device': 'living-room', 'guide': guide})
        self.assertEqual(self.app.room_state(host)['player_shortcut_links'], {
            'speaker': {'shortcut': shortcut, 'guide': guide}, 'living-room': {'guide': guide}})
        self.assertEqual(self.app.room_state(guest)['player_shortcut_links'], {})
        for invalid in ('https://www.icloud.com.example.com/shortcuts/abc',
                        'https://www.icloud.com/shortcuts/abc?token=abc', 'javascript:alert(1)'):
            with self.assertRaises(f.Failure):
                self.app.action(host, route, dict(body, shortcut=invalid))
        with self.assertRaises(f.Failure):
            self.app.action(host, route, dict(body, guide='http://example.com/nfc'))
        self.app.action(host, route, {'device': 'speaker', 'shortcut': '', 'guide': ''})
        self.assertEqual(self.app.room_state(host)['player_shortcut_links'], {'living-room': {'guide': guide}})

    def test_room_stats_track_can_be_requested_and_favorited_after_catalog_clear(self):
        host, guest = self.sessions[:2]
        self.app.sessions[host]['host'] = True
        self.app.submit(guest, A)
        self.app.db.execute("UPDATE songs SET state='past' WHERE uri=?", (A,))
        self.app.catalog.clear()
        self.assertTrue(self.app.stats('all', guest)['mine'][0]['requestable'])
        self.assertNotIn('favorite_eligible', self.app.stats('all', guest)['mine'][0])
        with self.assertRaises(PermissionError):
            self.app.action(guest, '/api/host/favorite', {'uri': A})
        self.app.action(host, '/api/host/favorite', {'uri': A})
        self.app.db.execute('DELETE FROM favorites WHERE uri=?', (A,))
        self.app.submit(guest, A)
        self.assertEqual(self.app.queue(guest)[0]['uri'], A)

    def test_library_upload_http_checks_host_and_csrf_before_handing_off_file(self):
        host, guest = self.sessions[:2]
        self.app.sessions[host]['host'] = True
        captured = []

        def edit(device, path, *, upload):
            with upload:
                captured.append((device, path, upload.read()))
            return {'phase':'syncing'}

        def batch(device, items, upload):
            with upload:
                captured.append((device, items, upload.read()))
            return {'phase':'syncing'}

        self.app.parent_library_edit = edit
        self.app.parent_library_upload = batch
        server = w.make_server(self.app, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = 'http://127.0.0.1:'+str(server.server_port)

        def upload(sid, csrf, query='device=garage&path=Test.mp3', content=b'audio bytes'):
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
            try:
                conn.request('POST', '/api/host/local-library-upload?'+query,
                             content, headers={'Origin':origin, 'Cookie':'ft_session='+sid,
                             'X-FoxTunes-CSRF':csrf, 'Content-Type':'application/octet-stream'})
                response = conn.getresponse()
                response.read()
                return response.status
            finally:
                conn.close()

        self.assertEqual(upload(guest, self.app.sessions[guest]['csrf']), 403)
        self.assertEqual(upload(host, 'incorrect'), 403)
        self.assertFalse(captured)
        self.assertEqual(upload(host, self.app.sessions[host]['csrf']), 200)
        self.assertEqual(captured, [('garage','Test.mp3',b'audio bytes')])
        manifest = b'[{"name":"One.mp3","size":3},{"name":"Two.mp3","size":4}]\n'
        self.assertEqual(upload(host, self.app.sessions[host]['csrf'], 'device=garage&batch=1', manifest+b'one'), 409)
        self.assertEqual(upload(host, self.app.sessions[host]['csrf'], 'device=garage&batch=1', manifest+b'onetwoo'), 200)
        self.assertEqual(captured[-1], ('garage',[('One.mp3',0,3),('Two.mp3',3,4)],b'onetwoo'))

    def test_shutdown_shortcut_http_scope_status_and_revocation(self):
        self.app.public_url = 'https://foxtunes.example'
        self.app.device = 'speaker'
        self.app.local_config.update(enabled=True, device='speaker')
        calls = []

        def local_call(action):
            calls.append(action)
            return {'state':'stop'} if action=='status' else {'shutdown_accepted': True}

        self.app.local.call = local_call
        self.app.submit(self.sessions[0], A)
        create = '/api/host/shutdown-shortcut/create'
        with self.assertRaises(PermissionError):
            self.app.action(self.sessions[0], create, {})
        host = self.sessions[1]
        self.app.sessions[host]['host'] = True
        credential = self.app.action(host, create, {})
        token = credential['token']
        self.assertNotIn(token, json.dumps(self.app.meta('shutdown_shortcut')))
        self.assertEqual(credential['url'], 'https://foxtunes.example/api/shortcuts/end-session')

        server = w.make_server(self.app, port=0, allowed=['foxtunes.example'])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def request(method, path='/api/shortcuts/end-session', auth=token, scheme='https'):
            headers = {'Host': 'foxtunes.example', 'X-Forwarded-Proto': scheme}
            if auth is not None:
                headers['Authorization'] = 'Bearer ' + auth
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
            try:
                conn.request(method, path, headers=headers)
                response = conn.getresponse()
                self.assertIsNone(response.getheader('Set-Cookie'))
                return response.status, json.loads(response.read())
            finally:
                conn.close()

        self.assertEqual(request('POST', auth=None)[0], 403)
        self.assertEqual(request('POST', scheme='http')[0], 403)
        self.assertEqual(request('POST', path='/api/shortcuts/end-session?token=x')[0], 403)
        self.assertEqual(request('POST', path='/api/host/end-session')[0], 403)
        self.assertEqual(request('GET')[1]['phase'], 'idle')
        # Simulate a credential saved by the original single-player release.
        self.app.set_meta('shutdown_shortcut', self.app.meta('shutdown_shortcut')['speaker'])
        self.app.action(host, '/api/host/local-config',
                        dict(enabled=True, host='lounge.example', user='audio', device='lounge'))
        lounge = self.app.action(host, create, {'device':'lounge'})['token']
        self.assertEqual(request('GET')[1]['phase'], 'idle')
        self.assertEqual(request('GET', auth=lounge)[1]['phase'], 'idle')
        self.assertEqual(request('POST', auth=lounge)[0], 409)
        self.app.action(host, '/api/host/shutdown-shortcut/revoke', {'device':'lounge'})
        self.assertEqual(request('GET', auth=lounge)[0], 403)
        self.assertEqual(request('GET')[1]['phase'], 'idle')
        self.app.device = 'other'
        self.assertEqual(request('POST')[0], 409)
        self.app.device = 'speaker'
        self.app.local_config['host'] = 'different-player'
        self.assertEqual(request('POST')[0], 409)
        self.app.local_config['host'] = ''
        self.assertEqual(calls, [])

        self.app.local.call = lambda action: {'state':'stop'} if action=='status' else {'shutdown_accepted': False}
        self.assertEqual(request('POST')[0], 409)
        self.assertEqual([row['uri'] for row in self.app.queue('')], [A])
        self.assertEqual(request('GET')[1]['phase'], 'idle')
        self.app.local.call = local_call
        gathering = self.app.meta('gathering')
        self.assertEqual(request('POST')[0], 202)
        self.assertEqual(request('POST')[0], 202)
        self.assertEqual(request('GET')[1]['phase'], 'waiting')
        self.assertEqual(calls, ['status', 'power_off'])
        self.assertEqual(self.app.queue(''), [])
        self.assertEqual(self.app.meta('gathering'), gathering + 1)
        progress = self.app.meta('shutdown_progress')
        progress['speaker']['accepted_at'] = 0
        self.app.set_meta('shutdown_progress', progress)
        self.app.update_shutdown_probe('speaker', {'offline': True})
        self.assertEqual(request('GET')[1]['phase'], 'unknown')
        self.assertEqual(request('POST')[1]['phase'], 'unknown')
        self.assertEqual(calls, ['status', 'power_off'])
        replacement = self.app.action(host, create, {})['token']
        self.assertEqual(request('GET')[0], 403)
        self.assertEqual(request('GET', auth=replacement)[1]['phase'], 'unknown')
        self.app.action(host, '/api/host/shutdown-shortcut/revoke', {})
        self.assertEqual(request('POST', auth=replacement)[0], 403)

    def test_scheduler_off_then_protected_next_only_and_no_retry(self):
        for sid, uri in zip(self.sessions, (A, B, C)):
            self.app.submit(sid, uri)
        self.app.vote(self.sessions[1], 3)
        # Exercise near-end queue insertion behind an existing requested song.
        self.app.db.execute("INSERT INTO songs(uri,metadata,state) VALUES(?,?,'playing')",
                            (self.api.state['item']['uri'], '{}'))
        self.app.db.commit()
        self.app.poll(True)
        self.assertFalse(any(c[1] != 'GET' for c in self.api.calls))
        self.app.device, self.app.enabled = 'speaker', True
        self.app.poll(True)
        writes = [c for c in self.api.calls if c[1] != 'GET']
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][0], '/me/player/queue')
        self.assertEqual(writes[0][2]['uri'], A)
        self.app.poll(True)
        self.assertEqual(len([c for c in self.api.calls if c[1] != 'GET']), 1)
        self.assertEqual(self.app.queue('')[0]['state'], 'accepted')

    def test_uncertain_and_takeover_stop_worker(self):
        self.app.submit(self.sessions[0], A)
        self.app.enabled, self.app.device = True, 'speaker'
        self.api.error = f.Failure('timeout', uncertain=True)
        self.app.poll(True)
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.app.queue('')[0]['state'], 'uncertain')
        self.app.enabled = True
        self.api.state['device']['id'] = 'other'
        self.app.poll(True)
        self.assertFalse(self.app.enabled)

    def test_paused_and_not_near_end_do_not_dispatch(self):
        self.app.submit(self.sessions[0], A)
        # An owned requested song must retain its turn, even with waiting requests.
        self.app.db.execute("INSERT INTO songs(uri,metadata,state) VALUES(?,?,'playing')",
                            (self.api.state['item']['uri'], '{}'))
        self.app.db.commit()
        self.app.enabled, self.app.device = True, 'speaker'
        self.api.state['progress_ms'] = 1000
        self.app.poll(True)
        self.api.state['is_playing'] = False
        self.api.state['progress_ms'] = 99000
        self.app.poll(True)
        self.assertFalse(any(c[1] != 'GET' for c in self.api.calls))

    def test_frontend_load_and_revision_bypass_playback_lock(self):
        server = w.make_server(self.app, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_address[1]}'
        try:
            with self.app.lock:
                with urllib.request.urlopen(base + '/api/frontend-version', timeout=2) as response:
                    revision = json.load(response)['revision']
                    self.assertEqual(response.headers['Cache-Control'], 'no-store')
                    self.assertIsNone(response.headers['Set-Cookie'])
                for path in ('/', '/host'):
                    with urllib.request.urlopen(base + path, timeout=2) as response:
                        html = response.read().decode()
                        self.assertIsNone(response.headers['Set-Cookie'])
                    version = w.os.environ.get('UNICORNTUNES_VERSION', '0.3.0-dev')
                    self.assertIn(f'data-revision="{revision}">v{w.escape(version)}</span>', html)
                    self.assertNotIn('Loading version…', html)
                with urllib.request.urlopen(base + '/app.js', timeout=2) as response:
                    self.assertEqual(response.status, 200)
            for path in ('/host', '/api/frontend-version'):
                request = urllib.request.Request(base + path, headers={'Host': 'invalid.example'})
                with self.assertRaises(urllib.error.HTTPError) as denied:
                    urllib.request.urlopen(request, timeout=2)
                self.assertEqual(denied.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_qr_share_destinations_use_configured_origin(self):
        self.app.public_url = 'https://unicorntunes.example'
        server = w.make_server(self.app, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_address[1]}'
        try:
            from guest_flyer import guest_qr

            for query, suffix in (('', '/'), ('?page=host', '/host')):
                expected = self.app.public_url + suffix
                with urllib.request.urlopen(base + '/api/share' + query, timeout=2) as response:
                    self.assertEqual(json.load(response), {'url': expected})
                with urllib.request.urlopen(base + '/api/share/qr.png' + query, timeout=2) as response:
                    self.assertEqual(response.headers['Content-Type'], 'image/png')
                    actual = response.read()
                image = guest_qr(expected, Path(w.__file__).parent / 'web')
                png = BytesIO()
                image.save(png, 'PNG')
                self.assertEqual(actual, png.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_http_three_sessions_csrf_host_boundary_and_search_pages(self):
        server = w.make_server(self.app, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = 'http://127.0.0.1:'+str(server.server_address[1])
        clients = [urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())) for _ in range(3)]
        def request(client, path, body=None, csrf=None, origin=None):
            headers = {}
            if body is not None:
                headers = {'Content-Type': 'application/json', 'Origin': origin or base, 'X-FoxTunes-CSRF': csrf or ''}
            req = urllib.request.Request(base+path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
            with client.open(req) as response:
                return json.load(response)
        try:
            with clients[0].open(base+'/host') as response:
                html = response.read().decode()
            with clients[0].open(base+'/host?mode=shopdesk') as response:
                compact = response.read().decode()
            self.assertIn('<title>UnicornTunes ShopDesk</title>', compact)
            self.assertRegex(compact, r'src="/shopdesk\.js\?v=[0-9a-f]{12}"')
            self.assertIn('<title>Host Desk</title>', html)
            self.assertIn('href="/host.webmanifest"', html)
            self.assertRegex(html, r'src="/app\.js\?v=[0-9a-f]{12}"')
            self.assertRegex(html, r'href="/style\.css\?v=[0-9a-f]{12}"')
            self.assertEqual(request(clients[0], '/host.webmanifest')['start_url'], '/host')
            with self.assertRaises(urllib.error.HTTPError) as disabled:
                clients[0].open(base+'/api/share/wifi.png')
            self.assertEqual(disabled.exception.code, 404)
            self.app.set_meta('guest_wifi', {'ssid':'Guest','security':'nopass','password':''})
            with clients[0].open(base+'/api/share/wifi.png') as response:
                self.assertEqual(response.headers.get_content_type(), 'image/png')
                self.assertEqual(response.headers['Cache-Control'], 'no-store')
                self.assertTrue(response.read().startswith(bytes.fromhex('89504e470d0a1a0a')))
            states = [request(c, '/api/state') for c in clients]
            self.assertEqual(len({s['csrf'] for s in states}), 3)
            with self.assertRaises(urllib.error.HTTPError) as bad:
                request(clients[0], '/api/request', {'uri': A}, states[0]['csrf'], 'http://evil.example')
            self.assertEqual(bad.exception.code, 403)
            for c, state, uri in zip(clients, states, (A, B, C)):
                request(c, '/api/request', {'uri': uri}, state['csrf'])
            request(clients[2], '/api/vote', {'id': 1}, states[2]['csrf'])
            with self.assertRaises(urllib.error.HTTPError) as forbidden:
                request(clients[0], '/api/host/skip', {}, states[0]['csrf'])
            self.assertEqual(forbidden.exception.code, 403)
            request(clients[0], '/api/search?q=test&offset=10&limit=10')
            self.assertEqual(self.api.calls[-1][2]['offset'], 10)
            from urllib.parse import urlencode
            options = urlencode({'track': '<SCRIPT>safe text</SCRIPT>', 'artist': 'Example', 'year': '2000-2009', 'exact': '1'})
            exact = request(clients[0], '/api/search?limit=10&' + options)
            self.assertEqual(len(exact['items']), 1)
            self.assertIn('year:2000-2009', self.api.calls[-1][2]['q'])
            no_match = request(clients[0], '/api/search?track=Different&exact=1')
            self.assertEqual(no_match['items'], [])
            self.assertTrue(no_match['more'])
            visible = request(clients[1], '/api/state')
            self.assertEqual(len(visible['queue']), 3)
            self.assertEqual(visible['queue'][0]['votes'], 2)
            encoded = json.dumps(visible)
            self.assertNotIn(self.app.password, encoded)
            self.assertNotIn('access_token', encoded)
            request(clients[0], '/api/host/login', {'password': self.app.password}, states[0]['csrf'])
            self.assertTrue(request(clients[0], '/api/state')['host'])
            self.app.reason = self.app.error = 'Private startup diagnostic.'
            host_state = request(clients[0], '/api/state')
            guest_state = request(clients[1], '/api/state')
            self.assertEqual(host_state['handoff']['reason'], 'Private startup diagnostic.')
            self.assertNotIn('Private startup diagnostic.', json.dumps(guest_state))
            self.assertEqual(
                request(clients[0], '/api/host/devices')['devices'],
                [{'id': 'speaker', 'name': 'UnicornPlayer - Garage', 'is_active': True}],
            )
            self.assertFalse(request(clients[0], '/api/search?q=test')['items'][0]['house_favorite'])
            request(clients[0], '/api/host/favorite', {'uri': A}, states[0]['csrf'])
            self.assertTrue(request(clients[0], '/api/search?q=test')['items'][0]['house_favorite'])
            request(clients[0], '/api/host/favorite', {'uri': A, 'remove': True}, states[0]['csrf'])
            self.assertFalse(request(clients[0], '/api/search?q=test')['items'][0]['house_favorite'])
            self.assertFalse(request(clients[1], '/api/state')['host'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()

class PackagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.api = FakeSpotify()
        self.app = w.App(self.path, self.api)
        self.sid, session = self.app.session('')
        session['host'] = True

    def tearDown(self):
        self.app.db.close()
        self.temp.cleanup()

    def test_failed_settings_preserve_running_configuration(self):
        self.app.device, self.app.enabled, self.app.accepting = 'speaker', True, True
        with self.assertRaises(f.Failure):
            self.app.action(self.sid, '/api/host/settings', {'device': 'missing', 'enabled': True, 'accepting': False})
        self.assertEqual((self.app.device, self.app.enabled, self.app.accepting), ('speaker', True, True))
        self.api.state['device']['id'] = 'other'
        with self.assertRaises(f.Failure):
            self.app.action(self.sid, '/api/host/settings', {'device': 'speaker', 'enabled': True, 'accepting': False})
        self.assertEqual((self.app.device, self.app.enabled, self.app.accepting), ('speaker', True, True))

    def test_success_persists_settings_but_restart_never_dispatches(self):
        self.app.action(self.sid, '/api/host/settings', {'device': 'speaker', 'enabled': True, 'accepting': False})
        self.assertTrue(self.app.enabled)
        other = w.App(self.path, self.api)
        self.assertEqual(other.device, 'speaker')
        self.assertFalse(other.accepting)
        self.assertFalse(other.enabled)
        other.db.close()

    def test_health_reason_survives_successful_reads(self):
        self.app.device, self.app.enabled = 'missing', True
        self.app.poll(True)
        reason = self.app.reason
        self.assertEqual(self.app.health()['status'], 'Needs attention')
        self.app.poll(True)
        self.assertEqual(self.app.reason, reason)
        self.assertEqual(self.app.health()['status'], 'Needs attention')

    def test_https_pkce_state_expiry_and_no_token_disclosure(self):
        from unittest.mock import patch
        import time
        from urllib.parse import urlsplit, parse_qs
        f.private_write(self.path / 'config.json', {'client_id': 'a'*32})
        self.app.public_url = 'https://foxtunes.example'
        session = self.app.sessions[self.sid]
        url = self.app.oauth_start(session)
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query['redirect_uri'], ['https://foxtunes.example/callback'])
        with self.assertRaises(PermissionError):
            self.app.oauth_finish(session, {'state': ['bad'], 'code': ['code']})
        self.app.oauth_start(session)
        state = session['oauth']['state']
        with patch.object(f, 'request_json', return_value={'access_token': 'secret', 'refresh_token': 'refresh', 'expires_in': 3600}):
            self.app.oauth_finish(session, {'state': [state], 'code': ['code']})
        self.assertEqual(f.load(self.path / 'tokens.json')['access_token'], 'secret')
        with self.assertRaises(PermissionError):
            self.app.oauth_finish(session, {'state': [state], 'code': ['code']})
        self.app.oauth_start(session)
        session['oauth']['expires'] = time.time() - 1
        with self.assertRaises(PermissionError):
            self.app.oauth_finish(session, {'state': [session['oauth']['state']], 'code': ['code']})

    def test_http_hostname_oauth_requires_loopback_fallback(self):
        self.app.public_url = 'http://foxtunes.nate'
        with self.assertRaises(f.Failure):
            self.app.oauth_start(self.app.sessions[self.sid])

    def test_proxy_https_origin_and_cookie(self):
        self.app.public_url = 'https://foxtunes.example'
        server = w.make_server(self.app, port=0, allowed=['foxtunes.example'])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = 'http://127.0.0.1:'+str(server.server_address[1])
        try:
            req = urllib.request.Request(base+'/api/state', headers={'Host':'foxtunes.example'})
            with urllib.request.urlopen(req) as response:
                state = json.load(response)
                cookie = response.headers['Set-Cookie']
                self.assertIn('Secure', cookie)
                self.assertIn('HttpOnly', cookie)
                self.assertIn('SameSite=Lax', cookie)
            headers={'Host':'foxtunes.example', 'Origin':'https://foxtunes.example',
                     'Cookie':cookie.split(';')[0], 'Content-Type':'application/json',
                     'X-FoxTunes-CSRF':state['csrf']}
            req=urllib.request.Request(base+'/api/host/login',data=json.dumps({'password':self.app.password}).encode(),headers=headers)
            with urllib.request.urlopen(req) as response:
                self.assertEqual(response.status,200)
            with urllib.request.urlopen(urllib.request.Request(base+'/healthz',headers={'Host':'foxtunes.example'})) as response:
                self.assertEqual(json.load(response),{'ok':True})
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def test_proxy_allows_both_schemes_and_rejects_cross_origin(self):
        self.app.public_url = 'http://foxtunes.example'
        server = w.make_server(self.app, port=0, allowed=['foxtunes.example'])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = 'http://127.0.0.1:'+str(server.server_address[1])
        try:
            for scheme, uri in (('http', A), ('https', B)):
                self.app.catalog[uri] = {'uri':uri,'name':'Test track','artists':'Test artist'}
                headers = {'Host':'foxtunes.example', 'X-Forwarded-Proto':scheme}
                with urllib.request.urlopen(urllib.request.Request(base+'/api/state',headers=headers)) as response:
                    state = json.load(response)
                    cookie = response.headers['Set-Cookie']
                    self.assertEqual('Secure' in cookie, scheme == 'https')
                headers.update({'Origin':'https://wrong.example', 'Cookie':cookie.split(';')[0],
                                'Content-Type':'application/json', 'X-FoxTunes-CSRF':state['csrf']})
                login = json.dumps({'password':self.app.password}).encode()
                for wrong_origin in ('https://wrong.example', ('http' if scheme=='https' else 'https')+'://foxtunes.example'):
                    headers['Origin'] = wrong_origin
                    with self.assertRaises(urllib.error.HTTPError) as rejected:
                        urllib.request.urlopen(urllib.request.Request(base+'/api/host/login',data=login,headers=headers))
                    self.assertEqual(rejected.exception.code, 403)
                headers['Origin'] = scheme+'://foxtunes.example'
                request = json.dumps({'uri':uri}).encode()
                with urllib.request.urlopen(urllib.request.Request(base+'/api/request',data=request,headers=headers)) as response:
                    self.assertEqual(response.status,200)
                with urllib.request.urlopen(urllib.request.Request(base+'/api/host/login',data=login,headers=headers)) as response:
                    self.assertEqual(response.status,200)
        finally:
            server.shutdown(); server.server_close(); thread.join()

class SessionStartTests(unittest.TestCase):
    setUp = WebTests.setUp
    tearDown = WebTests.tearDown

    def test_start_activates_without_other_spotify_app(self):
        from unittest.mock import patch
        session=self.app.sessions[self.sessions[0]]
        session['host']=True
        self.api.state['device']['id']='other'
        self.api.state['is_playing']=False
        original=self.api.call
        def call(path,method='GET',payload=None,params=None):
            result=original(path,method,payload,params)
            if path=='/me/player' and method=='PUT':
                self.api.state['device']['id']=payload['device_ids'][0]
            if path=='/me/player/play':
                self.api.state['is_playing']=True
            return result
        with patch.object(self.api,'call',side_effect=call):
            self.app.action(self.sessions[0],'/api/host/start',{'device':'speaker'})
        self.assertTrue(self.app.enabled)
        self.assertEqual(self.app.device,'speaker')
        self.app.action(self.sessions[0],'/api/host/stop',{})
        self.assertFalse(self.app.enabled)

    def test_start_on_active_background_keeps_audio_and_waiting_request(self):
        self.api.state.update(shuffle_state=False, repeat_state='off')
        self.app.submit(self.sessions[0], B)
        self.app.start_session('speaker', True)
        self.assertTrue(self.app.enabled)
        self.assertFalse(any(method != 'GET' for _, method, _ in self.api.calls))
        self.app.poll(force=True)
        self.assertTrue(any(path == '/me/player/play' and method == 'PUT' for path, method, _ in self.api.calls))

    def test_start_no_context_seeds_local_request(self):
        from unittest.mock import patch
        self.app.submit(self.sessions[0],A)
        self.api.state['item']=None
        self.api.state['is_playing']=False
        original=self.api.call
        def call(path,method='GET',payload=None,params=None):
            result=original(path,method,payload,params)
            if path=='/me/player/play':
                self.api.state['item']={'uri':payload['uris'][0],'duration_ms':100000}
                self.api.state['progress_ms']=0
                self.api.state['is_playing']=True
            return result
        with patch.object(self.api,'call',side_effect=call):
            self.app.start_session('speaker',True)
        self.assertTrue(self.app.enabled)
        self.assertEqual(self.app.db.execute('SELECT state FROM songs').fetchone()[0],'playing')

    def test_transfer_not_observed_never_enables(self):
        from unittest.mock import patch
        self.api.state['device']['id']='other'
        with patch.object(w.time,'sleep'),self.assertRaises(f.Failure):
            self.app.start_session('speaker',True)
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.app.health()['status'],'Needs attention')

    def test_guest_start_and_stop_forbidden(self):
        for route in ('start','stop'):
            with self.assertRaises(PermissionError):
                self.app.action(self.sessions[0],'/api/host/'+route,{'device':'speaker'})
        self.assertFalse(self.api.calls)

    def test_start_waits_for_target_after_shuffle_404_then_dispatches(self):
        from unittest.mock import patch
        self.api.state.update(shuffle_state=True, repeat_state='off')
        original = self.api.call

        def call(path, method='GET', payload=None, params=None):
            if path == '/me/player/shuffle' and method == 'PUT':
                raise f.Failure('device unavailable', status=404)
            return original(path, method, payload, params)

        with patch.object(self.api, 'call', side_effect=call):
            self.app.start_session('speaker', True)
            self.assertEqual(self.app.health()['status'], 'Starting')
            with patch.dict(self.api.state, {'device':None}):
                self.app.poll(True)
                self.assertFalse(self.app.enabled)
            self.api.state['shuffle_state'] = False
            self.app.poll(True)
            self.assertTrue(self.app.enabled)
            with patch.dict(self.api.state, {'device':None}):
                self.app.poll(True)
                self.assertTrue(self.app.enabled)
            self.app.submit(self.sessions[0], B)
            self.app.poll(True)
            writes = [(path, method) for path, method, _ in self.api.calls if method != 'GET']
            self.assertEqual(writes, [('/me/player/play', 'PUT')])

    def test_mutation_failure_stops_without_retry(self):
        self.app.enabled=True
        self.api.state['shuffle_state'] = True
        self.api.error=f.Failure('timeout',uncertain=True)
        with self.assertRaises(f.Failure):
            self.app.start_session('speaker',True)
        self.assertFalse(self.app.enabled)
        self.assertEqual(len([c for c in self.api.calls if c[1]!='GET']),1)

class SkipRequestTests(unittest.TestCase):
    setUp = WebTests.setUp
    tearDown = WebTests.tearDown

    def prepare(self):
        self.app.device,self.app.enabled='speaker',True
        self.app.sessions[self.sessions[0]]['host']=True
        original=self.api.call
        def call(path,method='GET',payload=None,params=None):
            result=original(path,method,payload,params)
            if path=='/me/player/play':
                self.api.state['item']={'uri':payload['uris'][0],'duration_ms':100000}
                self.api.state['progress_ms']=0
            elif path=='/me/player/next':
                self.api.state['item']={'uri':getattr(self,'next_uri',C),'duration_ms':100000}
            return result
        return call

    def test_skip_confirms_play_502_without_replaying(self):
        from unittest.mock import patch
        self.app.submit(self.sessions[0], A)
        original = self.prepare()

        def call(path, method='GET', payload=None, params=None):
            response = original(path, method, payload, params)
            if path == '/me/player/play' and method == 'PUT':
                raise f.Failure('Bad gateway', status=502)
            return response

        with patch.object(self.api, 'call', side_effect=call):
            self.app.skip_request()
        self.assertEqual(self.app.now['uri'], A)
        self.assertTrue(self.app.enabled)
        self.assertEqual(len([c for c in self.api.calls if c[:2]==('/me/player/play','PUT')]),1)

    def test_skip_respects_protected_next_and_keeps_running(self):
        from unittest.mock import patch
        for sid,uri in zip(self.sessions,(A,B,C)):self.app.submit(sid,uri)
        self.app.vote(self.sessions[1],2)
        with patch.object(self.api,'call',side_effect=self.prepare()):
            self.app.action(self.sessions[0],'/api/host/skip',{})
        self.assertTrue(self.app.enabled)
        self.assertEqual(self.app.now['uri'],A)
        self.assertEqual(self.app.db.execute('SELECT state FROM songs WHERE id=1').fetchone()[0],'playing')
        writes=[c for c in self.api.calls if c[1]!='GET']
        self.assertEqual([c[0] for c in writes],['/me/player/play'])

    def test_already_handed_off_track_is_not_added_or_played_twice(self):
        from unittest.mock import patch
        self.app.submit(self.sessions[0],A)
        self.app.db.execute("UPDATE songs SET state='accepted'");self.app.db.commit()
        self.next_uri=A
        with patch.object(self.api,'call',side_effect=self.prepare()):self.app.skip_request()
        self.assertTrue(self.app.enabled)
        self.assertEqual([c[0] for c in self.api.calls if c[1]!='GET'],['/me/player/next'])

    def test_empty_queue_uses_normal_skip_and_keeps_running(self):
        from unittest.mock import patch
        with patch.object(self.api,'call',side_effect=self.prepare()):self.app.skip_request()
        self.assertTrue(self.app.enabled)
        self.assertEqual(self.app.now['uri'],C)

    def test_timeout_marks_request_uncertain_and_does_not_retry(self):
        from unittest.mock import patch
        self.app.submit(self.sessions[0],A)
        call=self.prepare()
        self.api.error=f.Failure('timeout',uncertain=True)
        with patch.object(self.api,'call',side_effect=call),self.assertRaises(f.Failure):self.app.skip_request()
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.app.queue('')[0]['state'],'uncertain')
        writes=len([c for c in self.api.calls if c[1]!='GET'])
        with self.assertRaises(f.Failure):self.app.skip_request()
        self.assertEqual(len([c for c in self.api.calls if c[1]!='GET']),writes)

    def test_unconfirmed_track_change_stops(self):
        from unittest.mock import patch
        self.app.submit(self.sessions[0],A)
        self.app.device,self.app.enabled='speaker',True
        with patch.object(w.time,'sleep'),self.assertRaises(f.Failure):self.app.skip_request()
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.app.queue('')[0]['state'],'uncertain')

class ShareTests(unittest.TestCase):
    def test_share_uses_server_origin_without_host_path_or_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            app=w.App(Path(temp),FakeSpotify())
            app.public_url='http://foxtunes.nate'
            server=w.make_server(app,port=0)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            base='http://127.0.0.1:'+str(server.server_address[1])
            try:
                with urllib.request.urlopen(base+'/api/share') as response:
                    payload=json.load(response)
                    self.assertEqual(payload,{'url':'http://foxtunes.nate/'})
                    self.assertNotIn(app.password,json.dumps(payload))
                with urllib.request.urlopen(base+'/vendor/qrcode.min.js') as response:
                    self.assertEqual(response.headers.get_content_type(),'text/javascript')
                    response.read()
                with urllib.request.urlopen(base+'/foxtunes-logo.png') as response:
                    self.assertEqual(response.headers.get_content_type(),'image/png')
                    response.read()
            finally:
                server.shutdown();server.server_close();thread.join();app.db.close()


class SearchOptionsTests(unittest.TestCase):
    def test_combined_filters_and_exact_title(self):
        query = {k: [v] for k, v in {'track': 'Through Struggle', 'artist': 'As I Lay Dying', 'album': 'Shadows Are Security', 'year': '2005', 'exact': '1'}.items()}
        text, exact = w.search_options(query)
        self.assertEqual(text, 'track:"Through Struggle" artist:"As I Lay Dying" album:"Shadows Are Security" year:2005')
        self.assertEqual(exact, 'through struggle')

    def test_invalid_filters(self):
        for query in ({}, {'year': ['2009-2000']}, {'year': ['20xx']}, {'exact': ['1'], 'q': ['song']}, {'artist': ['bad"field']}, {'q': ['x' * 151]}):
            with self.subTest(query=query), self.assertRaises(ValueError):
                w.search_options(query)

    def test_album_metadata_and_missing_album(self):
        song = w.track({'album': {'name': 'Example', 'release_date': '2005-06-14'}})
        self.assertEqual((song['album'], song['year']), ('Example', '2005'))
        self.assertEqual(w.track({})['year'], '')
