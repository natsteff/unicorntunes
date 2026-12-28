import copy
import http.cookiejar
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.request
from urllib.error import HTTPError
from unittest.mock import patch

import foxtunes as f
import announcement_audio
import web_server as w
from room import COPY, SHY
from test_web import FakeSpotify, A, B, C


class RoomTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.api = FakeSpotify()
        self.app = w.App(self.path, self.api)
        self.sids = [self.app.session('')[0] for _ in range(4)]
        self.host = self.sids[0]
        self.app.sessions[self.host]['host'] = True
        for index, uri in enumerate((A, B, C, 'spotify:track:'+'d'*22, 'spotify:track:'+'e'*22, 'spotify:track:'+'f'*22)):
            self.app.catalog[uri] = {'uri': uri, 'name': 'Song '+str(index), 'artists': 'Artist', 'artist_names': ['Artist'], 'duration_ms': 100000, 'explicit': False}

    def tearDown(self):
        self.app.db.close()
        self.temp.cleanup()

    def owned_state(self, uri=A):
        self.app.device='speaker'
        self.app.submit(self.sids[1],uri)
        row=next(r for r in self.app.queue('') if r['uri']==uri)
        self.app.record_attempt(row,'direct')
        self.app.db.execute("UPDATE songs SET state='accepted' WHERE id=?",(row['id'],));self.app.db.commit()
        state=copy.deepcopy(self.api.state)
        state['item']=dict(self.app.catalog[uri],artists=[{'name':'Artist'}]);state['progress_ms']=0
        self.app.confirm_attempt(state,dict(row,state='accepted'))
        return state

    def play_selection(self):
        chosen = next(x for x in self.app.queue('') if x['state']=='waiting')
        self.app.commit_selection(chosen['id'])
        self.app.db.execute("UPDATE songs SET state='past' WHERE id=?", (chosen['id'],))
        self.app.db.commit()
        self.app.reserve_next()
        return chosen

    def test_saved_gathering_is_applied_only_explicitly_and_copies_rules(self):
        save = '/api/host/gathering-profile'
        begin = '/api/host/gathering'
        uri = 'spotify:album:' + 'a' * 22
        profile = self.app.action(self.host, save, {'name': 'Bourbon Night', 'uri': uri,
            'rules': {'fair_queue': False, 'max_minutes': 3, 'theme': 'Bourbon Night'}})['id']
        with self.assertRaises(PermissionError):
            self.app.action(self.sids[1], begin, {'profile': profile})
        self.app.submit(self.sids[1], A)
        self.assertTrue(self.app.gathering_rules()['fair_queue'])
        with self.assertRaisesRegex(f.Failure, 'request count changed'):
            self.app.action(self.host, begin, {'profile': profile, 'waiting': 0})
        with self.app.db:
            self.app.db.execute("UPDATE songs SET state='uncertain' WHERE uri=?", (A,))
        with self.assertRaisesRegex(f.Failure, 'Resolve handed-off tracks'):
            self.app.action(self.host, begin, {'profile': profile})
        with self.app.db:
            self.app.db.execute("UPDATE songs SET state='waiting' WHERE uri=?", (A,))
        self.app.enabled = True
        self.app.action(self.host, begin, {'profile': profile, 'gathering': 1, 'waiting': 1})
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.app.meta('gathering'), 2)
        self.assertFalse(self.app.queue(''))
        self.assertEqual(self.app.effective_background('speaker')['uri'], uri)
        self.assertFalse(self.app.gathering_rules()['fair_queue'])
        self.assertEqual(self.app.room_state(self.sids[1])['gathering_profiles'], {})
        self.app.action(self.host, '/api/host/gathering-rules', {'gathering': 2, 'max_minutes': 5})
        self.assertEqual(self.app.gathering_rules()['max_minutes'], 5)
        self.assertEqual(self.app.meta('gathering_profiles')[profile]['rules']['max_minutes'], 3)
        with patch.object(self.app, 'start_session') as start:
            self.app.action(self.host, '/api/host/start', {'device': 'speaker', 'accepting': True})
            start.assert_called_once_with('speaker', True, gathering_background=True)
            self.assertFalse(self.app.meta('start_gathering_background'))
        self.app.action(self.host, save, {'id': profile, 'remove': True})
        self.assertEqual(self.app.meta('active_gathering_profile')['name'], 'Bourbon Night')
        self.app.action(self.host, begin, {'gathering': 2, 'waiting': 0})
        self.assertEqual(self.app.meta('active_gathering_profile'), {})
        self.assertTrue(self.app.gathering_rules()['fair_queue'])
        self.assertFalse(self.app.effective_background('speaker').get('uri'))

    def test_gathering_guest_controls_default_on_and_change_only_after_activation(self):
        save, begin = '/api/host/gathering-profile', '/api/host/gathering'
        guest = self.sids[1]
        initial = self.app.room_state(guest)['guest_controls']
        self.assertTrue(all(initial.values()))
        visibility = dict.fromkeys(initial, False)
        uri = 'spotify:album:' + 'a' * 22
        profile = self.app.action(self.host, save, {'name':'Background only','uri':uri,
                                                   'guest_controls':visibility})['id']
        self.assertEqual(self.app.room_state(guest)['guest_controls'], initial)
        self.app.action(self.host, begin, {'profile':profile})
        self.assertEqual(self.app.room_state(guest)['guest_controls'], visibility)
        self.assertEqual(self.app.queue(''), [])
        self.assertEqual(self.app.effective_background('speaker')['uri'], uri)
        self.app.submit(self.host, A)
        self.assertEqual(self.app.queue('')[0]['uri'], A)
        self.app.action(self.host, begin, {})
        self.assertEqual(self.app.room_state(guest)['guest_controls'], initial)
        with self.assertRaisesRegex(f.Failure, 'guest controls'):
            self.app.action(self.host, save, {'name':'Invalid','guest_controls':{'search':'off'}})

    def test_timeline_draft_saves_with_profile_and_preserves_order_when_disabled(self):
        save = '/api/host/gathering-profile'
        profile = self.app.action(self.host, save, {'name':'Game Day'})['id']
        def timeline():
            return self.app.room_state(self.host)['gathering_profiles'][profile]['timeline']

        self.assertEqual(timeline(), {'enabled':False, 'entries':[]})
        entries = [
            {'time':'19:00', 'action':'close_requests', 'name':'Kickoff', 'description':''},
            {'time':'19:00', 'action':'pause_playback', 'name':'During game', 'description':''},
            {'time':'', 'action':'resume_playback', 'name':'Postgame', 'description':'Resume when ready'},
        ]
        draft = {'enabled':True, 'entries':entries}
        profile_body = {'id':profile, 'name':'Game Day'}
        self.app.action(self.host, save, dict(profile_body, timeline=draft))
        self.assertEqual(timeline(), draft)
        self.app.action(self.host, '/api/host/gathering', {'profile':profile})
        self.assertEqual(self.app.room_state(self.sids[1])['gathering_profiles'], {})
        self.assertEqual(self.app.room_state(self.sids[1])['active_gathering'], {})
        self.assertTrue(self.app.accepting)

        with self.assertRaisesRegex(f.Failure, 'valid time'):
            invalid = dict(draft, entries=[dict(entries[0], time='25:00')])
            self.app.action(self.host, save, dict(profile_body, timeline=invalid))
        self.assertEqual(timeline(), draft)
        disabled = dict(draft, enabled=False)
        self.app.action(self.host, save, dict(profile_body, timeline=disabled))
        self.app.action(self.host, save, profile_body)
        self.assertEqual(timeline(), disabled)

    def test_new_gathering_has_blank_theme_and_clone_preserves_settings(self):
        save, begin = '/api/host/gathering-profile', '/api/host/gathering'
        original = self.app.action(self.host, save, {'name':'Game Day', 'rules':{'theme':'Kickoff'},
                                                    'guest_controls':{'search':False}})['id']
        self.app.action(self.host, begin, {'profile':original})
        fresh = self.app.action(self.host, save, {'name':'New profile'})['id']
        profiles = self.app.room_state(self.host)['gathering_profiles']
        self.assertEqual(profiles[fresh]['rules']['theme'], '')
        clone = self.app.action(self.host, save, dict(profiles[original], name='Game Day copy'))['id']
        self.app.action(self.host, save, {'id':clone, 'name':'Game Day copy', 'rules':{'theme':'Postgame'}})
        profiles = self.app.room_state(self.host)['gathering_profiles']
        self.assertNotEqual(original, clone)
        self.assertFalse(profiles[clone]['guest_controls']['search'])
        self.assertEqual(profiles[original]['rules']['theme'], 'Kickoff')
        self.assertEqual(self.app.meta('active_gathering_profile')['rules']['theme'], 'Kickoff')
        self.app.action(self.host, begin, {'profile':fresh})
        self.assertEqual(self.app.gathering_rules()['theme'], '')

    def test_media_timeline_drafts_and_host_test_request_target(self):
        def entry(action, **options):
            return dict(action=action, time='', name='', description='', **options)

        save = '/api/host/gathering-profile'
        entries = [entry('play_track', track_uri=A, track_title='Spotify track'),
                   entry('play_track', track_uri='local:'+'a'*64),
                   entry('speak_announcement', announcement='Welcome to Garage.')]
        draft = dict(enabled=True, entries=entries)
        profile = self.app.action(self.host, save, {'name':'Soundcheck', 'timeline':draft})['id']
        saved = self.app.meta('gathering_profiles')[profile]['timeline']['entries']
        self.assertEqual(saved[0]['track_uri'], A)
        self.assertEqual(saved[1]['track_uri'], 'local:'+'a'*64)
        self.assertEqual(saved[2]['announcement'], 'Welcome to Garage.')
        with self.assertRaises(f.Failure):
            self.app.action(self.host, save, {'name':'Bad cue', 'timeline':dict(draft, entries=[
                entry('play_track', track_uri='https://example.invalid/audio')])})
        with self.assertRaises(f.Failure):
            self.app.action(self.host, save, {'name':'Empty cue', 'timeline':dict(draft, entries=[
                entry('speak_announcement', announcement=' ')])})

        test_request = '/api/host/timeline-test-request'
        self.app.device, self.app.enabled = 'speaker', True
        payload = dict(uri=A, device='speaker', gathering=self.app.meta('gathering'))
        with self.assertRaises(PermissionError):
            self.app.action(self.sids[1], test_request, payload)
        with self.assertRaises(f.Failure):
            self.app.action(self.host, test_request, dict(payload, device='other'))
        self.assertFalse(self.app.queue(self.host))
        self.assertEqual(self.app.action(self.host, test_request, payload), {'ok':True})
        self.assertEqual(self.app.queue(self.host)[0]['uri'], A)

    def test_start_session_applies_optional_profile_and_everyday_keeps_requests(self):
        profile = self.app.action(self.host, '/api/host/gathering-profile',
                                  {'name': 'Girls Night', 'rules': {'theme': 'Dance'}})['id']
        self.app.submit(self.sids[1], A)
        route = '/api/host/start'
        payload = {'device': 'speaker', 'profile': profile, 'gathering': 1, 'waiting': 1}
        with patch.object(self.app, 'start_session') as start:
            with self.assertRaisesRegex(f.Failure, 'Player unavailable'):
                self.app.action(self.host, route, dict(payload, device='missing'))
            self.assertEqual(len(self.app.queue('')), 1)
            start.assert_not_called()
            self.app.action(self.host, route, payload)
            self.assertEqual(start.call_count, 1)
            self.assertEqual(self.app.meta('gathering'), 2)
            self.assertEqual(self.app.gathering_rules()['theme'], 'Dance')
            self.assertEqual(self.app.queue(''), [])
            self.app.submit(self.sids[2], B)
            self.app.action(self.host, route, {'device': 'speaker', 'profile': ''})
            self.assertEqual(start.call_count, 2)
            self.assertEqual(self.app.meta('gathering'), 2)
            self.assertEqual(self.app.gathering_rules()['theme'], '')
            self.assertEqual([item['uri'] for item in self.app.queue('')], [B])

    def test_player_blocklists_preserve_legacy_rules_and_allow_per_device_changes(self):
        self.app.room['blocked_artists'] = ['artist']
        song = self.app.catalog[A]
        self.app.device = 'speaker'
        with self.assertRaisesRegex(f.Failure, 'artist is blocked'):
            self.app.check_rules(song)
        self.app.action(self.host, '/api/host/player-blocklists',
                        {'device': 'speaker', 'blocked_artists': [], 'blocked_tracks': [B.upper()]})
        self.app.check_rules(song)
        with self.assertRaisesRegex(f.Failure, 'track is blocked'):
            self.app.check_rules(self.app.catalog[B])
        with self.assertRaisesRegex(f.Failure, 'artist is blocked'):
            self.app.check_rules(song, 'another-speaker')
        self.app.action(self.host, '/api/host/gathering', {})
        self.assertEqual(self.app.player_blocklists('speaker')['blocked_artists'], [])
        self.assertEqual(self.app.room_state(self.sids[1])['player_blocklists'], {})

    def test_player_alias_updates_display_only_and_blank_restores_reported_name(self):
        self.app.device = 'speaker'
        self.app.set_meta('player_names', {'speaker': 'DESKTOP-DEMO', 'other': 'Other player'})
        route = '/api/host/player-alias'
        with self.assertRaises(PermissionError):
            self.app.action(self.sids[1], route, {'device': 'speaker', 'name': 'Living Room'})
        self.app.action(self.host, route, {'device': 'speaker', 'name': ' Living Room '})
        self.assertEqual(self.app.player_display_name('speaker'), 'Living Room')
        self.assertEqual(self.app.player_display_name('other'), 'Other player')
        self.assertEqual(self.app.room_state(self.host)['player_names']['speaker'], 'Living Room')
        self.assertEqual(self.app.room_state(self.sids[1])['welcome_headline'], 'Welcome to Living Room')
        self.assertEqual(self.app.room_state(self.sids[1])['player_aliases'], {})
        self.assertEqual(self.app.meta('player_names')['speaker'], 'DESKTOP-DEMO')
        self.assertEqual(self.app.device, 'speaker')
        result = self.app.action(self.host, route, {'device': 'speaker', 'name': '  '})
        self.assertEqual(result, {'name': 'DESKTOP-DEMO'})
        self.assertEqual(self.app.room_state(self.sids[1])['welcome_headline'], 'Welcome to DESKTOP-DEMO')

    def test_initial_vote_ownership_and_distinct_additional_names(self):
        self.app.room_action(self.sids[1], '/api/profile', {'name': 'Nate'})
        self.app.submit(self.sids[1], A)
        self.app.vote(self.sids[1], 1)
        self.assertEqual(self.app.queue(self.sids[1])[0]['votes'], 1)
        self.assertTrue(self.app.queue(self.sids[1])[0]['voted'])
        self.assertTrue(self.app.queue(self.sids[1])[0]['mine'])
        self.app.room_action(self.sids[2], '/api/profile', {'name': 'Sam'})
        self.app.vote(self.sids[2], 1)
        song = self.app.queue(self.sids[2])[0]
        self.assertEqual((song['requested_by'], song['upvoted_by'], song['votes']), ('Nate', ['Sam'], 2))
        self.assertFalse(song['mine'])

    def test_guest_identity_survives_app_restart_without_host_auth(self):
        token = self.app.attach_guest(self.host, '')
        self.app.room_action(self.host, '/api/profile', {'name': 'Nate'})
        self.app.submit(self.host, A)
        other = w.App(self.path, self.api)
        try:
            sid, session = other.session('')
            self.assertEqual(other.attach_guest(sid, token), token)
            self.assertFalse(session['host'])
            self.assertEqual(other.room_state(sid)['profile']['name'], 'Nate')
            other.vote(sid, 1)
            self.assertEqual(other.queue(sid)[0]['votes'], 1)
            self.assertTrue(other.queue(sid)[0]['mine'])
            self.assertFalse(other.enabled)
        finally:
            other.db.close()

    def test_shared_tablet_switch_is_distinct_guest(self):
        self.app.attach_guest(self.host, '')
        original = self.app.guest_id(self.host)
        self.app.submit(self.host, A)
        result = self.app.room_action(self.host, '/api/guest/switch', {})
        self.assertIn('_guest_token', result)
        self.assertNotEqual(original, self.app.guest_id(self.host))
        self.assertFalse(self.app.queue(self.host)[0]['mine'])
        self.assertFalse(self.app.room_state(self.host)['profile']['named'])

    def test_guaranteed_first_turn_and_every_third_oldest(self):
        uris = list(self.app.catalog)
        self.app.submit(self.sids[1], uris[0])
        self.app.submit(self.sids[1], uris[1])  # oldest second request
        self.app.submit(self.sids[2], uris[2])  # another guest's protected turn
        self.app.submit(self.sids[2], uris[3])
        self.app.vote(self.sids[3], 4)
        self.app.vote(self.host, 4)
        # Votes cannot bump A or the next guest's protected first turn.
        self.assertEqual(self.play_selection()['uri'], uris[0])
        self.assertEqual(self.play_selection()['uri'], uris[2])
        self.assertEqual(self.play_selection()['uri'], uris[1])  # third = oldest
        self.assertEqual(self.play_selection()['uri'], uris[3])
        self.assertEqual(self.app.meta('selection_count'), 4)

    def test_reservation_survives_restart_and_host_removal(self):
        self.app.submit(self.sids[1], A)
        self.app.submit(self.sids[2], B)
        self.app.vote(self.host, 2)
        self.assertEqual(self.app.queue('')[0]['uri'], A)
        other = w.App(self.path, self.api)
        try:
            self.assertEqual(other.queue('')[0]['uri'], A)
        finally:
            other.db.close()
        self.app.action(self.host, '/api/host/remove', {'id': 1})
        self.assertEqual(self.app.queue('')[0]['uri'], B)
        self.assertTrue(self.app.queue('')[0]['protected'])

    def test_host_can_favorite_uncatalogued_now_playing(self):
        background_uri = 'spotify:track:' + 'z' * 22
        self.app.now = {'uri': background_uri, 'name': 'Background track', 'playing': True, 'progress_ms': 25}
        guest = self.sids[1]
        self.assertNotIn('favorite_eligible', self.app.room_state(guest)['now'])
        self.assertTrue(self.app.room_state(self.host)['now']['favorite_eligible'])
        with self.assertRaises(PermissionError):
            self.app.action(guest, '/api/host/favorite', {'uri': background_uri})
        self.app.action(self.host, '/api/host/favorite', {'uri': background_uri})
        self.assertTrue(self.app.room_state(self.host)['now']['house_favorite'])
        self.assertNotIn('progress_ms', self.app.favorites()[0])

    def test_favorite_sort_and_requests_enforce_host_rules(self):
        self.app.action(self.host, '/api/host/favorite', {'uri': A})
        self.app.action(self.host, '/api/host/favorite', {'uri': A})
        self.assertEqual(len(self.app.favorites()), 1)
        self.assertFalse(self.app.queue(''))
        self.app.action(self.host, '/api/host/config', {'blocked_artists': ['Artist']})
        with self.assertRaises(f.Failure):
            self.app.submit(self.sids[1], A)
        self.app.action(self.host, '/api/host/config', {'blocked_artists': [], 'max_minutes': 1})
        with self.assertRaises(f.Failure):
            self.app.submit(self.sids[1], A)
        self.app.action(self.host, '/api/host/config', {'max_minutes': 0, 'block_explicit': True})
        self.app.catalog[A]['explicit'] = None
        with self.assertRaises(f.Failure):
            self.app.submit(self.sids[1], A)

    def test_guests_cannot_change_any_host_features(self):
        for route in ('config', 'favorite', 'gathering', 'location'):
            with self.assertRaises(PermissionError):
                self.app.action(self.sids[1], '/api/host/'+route, {'uri': A})
        self.assertEqual(self.app.room['copy'], COPY)

    def test_config_persists_defaults_and_validates_atomically(self):
        self.app.action(self.host, '/api/host/config', {'copy': {'headline': '<script>plain text</script>'}, 'theme': 'Metal night'})
        other = w.App(self.path, self.api)
        try:
            self.assertEqual(other.room['copy']['headline'], '<script>plain text</script>')
        finally:
            other.db.close()
        before = copy.deepcopy(self.app.room)
        with self.assertRaises(f.Failure):
            self.app.action(self.host, '/api/host/config', {'theme': 'Lost', 'max_minutes': -1})
        self.assertEqual(self.app.room, before)
        self.app.action(self.host, '/api/host/config', {'defaults': True})
        self.assertEqual(self.app.room['copy'], COPY)
        self.assertEqual(self.app.room['theme'], 'Metal night')

    def test_idle_welcome_ignores_saved_player_and_survives_pause(self):
        self.app.device = 'speaker'
        self.app.set_meta('player_welcomes', {'speaker': 'Welcome to Garage'})
        self.app.action(self.host, '/api/host/config', {'copy': {'idle_headline': 'Welcome, guests'}})
        self.assertFalse(self.app.room_state(self.sids[1])['session_active'])
        self.assertEqual(self.app.room_state(self.sids[1])['room']['copy']['idle_headline'], 'Welcome, guests')
        self.app.session_started = True
        self.assertTrue(self.app.room_state(self.sids[1])['session_active'])
        self.assertEqual(self.app.room_state(self.sids[1])['welcome_headline'], 'Welcome to Garage')
        self.app.finish_session_end('speaker', {})
        self.assertFalse(self.app.room_state(self.sids[1])['session_active'])

    def test_extra_requests_yield_to_another_guest_without_changing_locked_next(self):
        guest, other = self.sids[1:3]
        self.app.room['fair_queue'] = False
        tracks = list(self.app.catalog)
        for uri in tracks:
            self.app.submit(guest, uri)
        self.app.vote(other, 6)
        self.assertEqual([row['id'] for row in self.app.queue(guest)][:2], [1, 6])
        another = 'spotify:track:' + 'z' * 22
        self.app.catalog[another] = dict(self.app.catalog[tracks[0]], uri=another)
        self.app.submit(other, another)
        queue = self.app.queue(guest)
        self.assertEqual(queue[0]['id'], 1)
        self.assertTrue(queue[0]['protected'])
        self.assertLess([row['id'] for row in queue].index(7), [row['id'] for row in queue].index(6))
        self.assertNotIn('queue_guest', queue[0])

    def test_player_wording_preserves_blank_and_restores_inheritance(self):
        host, session = self.app.session('')
        session['host'] = True
        guest, _ = self.app.session('')
        self.app.device = 'speaker'
        self.app.set_meta('player_names', {'speaker':'UnicornPlayer - Garage'})
        self.app.set_meta('player_headlines', {'speaker':'This is a test'})
        self.assertEqual(self.app.room_state(guest)['welcome_headline'], 'Welcome to UnicornPlayer - Garage')
        self.assertEqual(self.app.room_state(guest)['headline_accent'], 'UnicornPlayer - Garage')
        self.app.action(host, '/api/host/player-welcome', {'device':'speaker','welcome':'  '})
        self.assertEqual(self.app.room_state(guest)['welcome_headline'], 'Welcome to UnicornPlayer - Garage')
        self.app.action(host, '/api/host/player-welcome', {'device':'speaker','restore':True})
        self.assertEqual(self.app.room_state(guest)['welcome_headline'], 'Welcome to UnicornPlayer - Garage')
        self.app.action(host, '/api/host/player-welcome', {'device':'speaker','welcome':'Welcome to the Unicorn Garage','accent':'Unicorn Garage'})
        self.assertEqual(self.app.room_state(guest)['headline_accent'], 'Unicorn Garage')
        self.app.action(host, '/api/host/player-headline-mode', {'device':'speaker','enabled':True})
        self.assertIsNone(self.app.room_state(guest)['welcome_headline'])
        self.app.action(host, '/api/host/player-headline-mode', {'device':'speaker','enabled':False})
        self.assertEqual(self.app.room_state(guest)['welcome_headline'], 'Welcome to the Unicorn Garage')
        self.assertEqual(self.app.meta('player_headlines')['speaker'], 'This is a test')
        self.app.device = ''
        self.assertIsNone(self.app.room_state(guest)['welcome_headline'])

    def test_saved_offline_player_settings_do_not_change_the_session_player(self):
        host, session = self.app.session('')
        session['host'] = True
        self.app.device = 'garage'
        self.app.enabled = True
        self.app.set_meta('player_names', {'garage': 'Garage', 'lounge': 'Lounge'})
        self.app.set_meta('player_welcomes', {'garage': 'Welcome to Garage'})
        self.app.action(host, '/api/host/player-welcome',
                        {'device': 'lounge', 'welcome': 'Welcome to Lounge', 'accent': 'Lounge'})
        self.app.action(host, '/api/host/player-headline-mode', {'device': 'lounge', 'enabled': True})
        self.app.action(host, '/api/host/player-auto-start', {'device': 'lounge', 'enabled': False})
        self.app.action(host, '/api/host/background',
                        {'device': 'lounge', 'uri': 'spotify:album:' + 'a' * 22})
        with self.assertRaises(f.Failure):
            self.app.action(host, '/api/host/player-welcome', {'welcome': 'Missing player'})
        self.assertTrue(self.app.enabled)
        self.assertEqual(self.app.device, 'garage')
        self.assertEqual(self.app.meta('player_welcomes'),
                         {'garage': 'Welcome to Garage', 'lounge': 'Welcome to Lounge'})
        self.assertEqual(self.app.meta('player_welcome_accents'), {'lounge': 'Lounge'})
        self.assertEqual(self.app.meta('player_main_headline'), {'lounge': True})
        self.assertEqual(self.app.meta('player_auto_start'), {'lounge': False})
        self.assertEqual(self.app.background_default('lounge')['uri'], 'spotify:album:' + 'a' * 22)

    def test_new_gathering_resets_guarantee_retains_history_and_holds_uncertain(self):
        self.app.submit(self.sids[1], A)
        self.app.action(self.host, '/api/host/gathering', {})
        self.assertEqual(self.app.meta('gathering'), 2)
        self.assertFalse(self.app.queue(''))
        self.app.submit(self.sids[1], B)
        self.assertTrue(self.app.queue('')[0]['guaranteed'])
        self.app.db.execute("UPDATE songs SET state='uncertain' WHERE id=2")
        with self.assertRaises(f.Failure):
            self.app.action(self.host, '/api/host/gathering', {})

    def test_play_counts_require_observed_progress_and_ignore_seeks(self):
        self.app.device = 'speaker'
        state = self.owned_state(A)
        state['progress_ms'] = 0
        with patch('room.time.time', return_value=1000): self.app.observe_play(state)
        state['progress_ms'] = 90000
        with patch('room.time.time', return_value=1005): self.app.observe_play(state)
        self.assertEqual(self.app.db.execute('SELECT qualified FROM plays').fetchone()[0], 0)
        state['progress_ms'] = 95000
        with patch('room.time.time', return_value=1010): self.app.observe_play(state)
        self.assertEqual(self.app.db.execute('SELECT listened FROM plays').fetchone()[0], 5)
        state = self.owned_state(B)
        with patch('room.time.time', return_value=1015): self.app.observe_play(state, skipped=True)
        self.assertEqual(self.app.db.execute('SELECT outcome FROM plays WHERE id=1').fetchone()[0], 'skipped')
        for i in range(1, 7):
            state['progress_ms'] = i*5000
            with patch('room.time.time', return_value=1015+i*5): self.app.observe_play(state)
        self.assertEqual(self.app.db.execute('SELECT qualified FROM plays WHERE id=2').fetchone()[0], 1)
        stats = self.app.stats('all', self.sids[1])
        self.assertEqual(stats['top'][0]['uri'], B)
        self.assertEqual(stats['recap']['plays'], 1)

    def test_observation_gap_and_other_device_do_not_count(self):
        self.app.device = 'speaker'
        state = self.owned_state(A)
        with patch('room.time.time', return_value=100): self.app.observe_play(state)
        state['progress_ms']=60000
        with patch('room.time.time', return_value=160): self.app.observe_play(state)
        self.assertEqual(self.app.db.execute('SELECT listened FROM plays').fetchone()[0], 0)
        state['device']['id']='elsewhere'
        self.app.observe_play(state)
        self.assertEqual(self.app.db.execute('SELECT outcome FROM plays').fetchone()[0], 'unknown')

    def test_upcoming_shared_cache_not_per_guest(self):
        self.app.refresh_upcoming()
        self.app.refresh_upcoming()
        self.assertEqual(len([c for c in self.api.calls if c[0]=='/me/player/queue']), 1)
        self.assertEqual(self.app.spotify_upcoming['items'], [])

    def test_http_guest_cookie_profile_and_endpoints(self):
        server = w.make_server(self.app, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
        base = 'http://127.0.0.1:'+str(server.server_address[1])
        jar = http.cookiejar.CookieJar()
        client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        try:
            def get(path):
                with client.open(base+path) as response:return json.load(response)
            state = get('/api/state')
            self.assertFalse(state['profile']['named'])
            req = urllib.request.Request(base+'/api/profile', data=json.dumps({'name':'<b>Nate</b>'}).encode(), headers={'Content-Type':'application/json','Origin':base,'X-FoxTunes-CSRF':state['csrf']})
            with client.open(req) as response:response.read()
            self.app.sessions.clear()
            state = get('/api/state')
            self.assertEqual(state['profile']['name'], '<b>Nate</b>')
            self.assertFalse(state['host'])
            self.assertEqual(get('/api/favorites'), {'items':[]})
            self.assertEqual(get('/api/stats?period=all')['top'], [])
            with client.open(base+'/display') as response:self.assertEqual(response.status,200)
        finally:
            server.shutdown();server.server_close();thread.join()

    def test_announcement_voice_settings_and_host_only_mp3_preparation(self):
        server = w.make_server(self.app, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = 'http://127.0.0.1:' + str(server.server_address[1])
        client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        try:
            with client.open(base + '/api/state') as response:
                state = json.load(response)
            self.assertEqual(state['announcement_voices'], {})
            def post(path, body):
                request = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                    headers={'Content-Type': 'application/json', 'Origin': base, 'X-FoxTunes-CSRF': state['csrf']})
                with client.open(request) as response:
                    return json.load(response)

            generation = '/api/host/announcement-generate'
            sample = {'voice':'google-us', 'announcement':'Welcome to Garage.'}
            with self.assertRaises(HTTPError) as denied:
                post(generation, sample)
            self.assertEqual(denied.exception.code, 403)
            post('/api/host/login', {'password':self.app.password})
            uploaded = urllib.request.Request(base + '/api/host/announcement-upload', data=b'ID3fixture',
                headers={'Content-Type':'application/octet-stream','Origin':base,'X-FoxTunes-CSRF':state['csrf']})
            with client.open(uploaded) as response:
                uploaded_id = json.load(response)['audio_id']
            save = '/api/host/gathering-profile'
            file_entry = dict(action='upload_announcement', time='', name='', description='',
                              audio_id=uploaded_id, audio_title='Kickoff', audio_filename='Original Kickoff.mp3', save_to_library=True)
            post(save, {'name':'Upload test', 'timeline':{'enabled':True, 'entries':[file_entry]}})
            self.assertEqual(self.app.meta('announcement_library'), {uploaded_id:'Kickoff'})
            reuse = post(save, {'name':'Reuse test', 'timeline':{'enabled':True, 'entries':[
                dict(file_entry, action='reuse_announcement', audio_filename='')]}})
            self.assertEqual(self.app.meta('announcement_filenames'), {uploaded_id:'Original Kickoff.mp3'})
            entry = self.app.meta('gathering_profiles')[reuse['id']]['timeline']['entries'][0]
            self.assertEqual(entry['audio_filename'], 'Original Kickoff.mp3')
            self.assertEqual(len(self.app.announcement_voices()), 7)
            post('/api/host/announcement-voices', {'enabled':['google-us', 'samantha']})
            with self.assertRaises(HTTPError) as unsupported:
                post(generation, dict(sample, voice='samantha'))
            self.assertEqual(unsupported.exception.code, 409)

            with patch.object(announcement_audio, 'configured', return_value=True), \
                    patch.object(announcement_audio, 'google_mp3', return_value=b'ID3test') as synthesize:
                generated = post(generation, sample)
                self.assertEqual(post(generation, sample), generated)
            synthesize.assert_called_once_with(sample['announcement'], 'en-US', 'en-US-Neural2-F')
            url = base + '/api/host/announcement-audio?id=' + generated['audio_id']
            with client.open(url) as response:
                self.assertEqual(response.headers['Content-Type'], 'audio/mpeg')
                self.assertEqual(response.read(), b'ID3test')
            with self.assertRaises(HTTPError) as private:
                urllib.request.urlopen(url)
            self.assertEqual(private.exception.code, 403)

            entry = dict(sample, action='speak_announcement', time='', name='', description='', **generated)
            profile = post(save, {'name':'Game Day', 'timeline':{'enabled':True, 'entries':[entry]}})['id']
            post('/api/host/announcement-voices', {'enabled':['samantha']})
            post(save, {'id':profile, 'name':'Game Day', 'timeline':{'enabled':True, 'entries':[entry]}})
            stored = self.app.meta('gathering_profiles')[profile]['timeline']['entries'][0]
            self.assertEqual(stored, entry)
            with self.assertRaises(HTTPError) as mismatched:
                post(save, {'id':profile, 'name':'Game Day', 'timeline':{'enabled':True, 'entries':[
                    dict(entry, voice='samantha', announcement='Different announcement.')]}})
            self.assertEqual(mismatched.exception.code, 409)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_migration_backs_up_old_database_and_is_idempotent(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)
            db=sqlite3.connect(str(path/'web.sqlite3'))
            db.executescript("CREATE TABLE songs(id INTEGER PRIMARY KEY,guest TEXT,uri TEXT,metadata TEXT,state TEXT DEFAULT 'waiting',created REAL,detail TEXT DEFAULT ''); CREATE TABLE votes(song INTEGER,guest TEXT,PRIMARY KEY(song,guest));")
            db.execute('INSERT INTO songs(guest,uri,metadata,created) VALUES(?,?,?,?)', ('old', A,json.dumps(self.app.catalog[A]),time.time()))
            db.commit();db.close()
            app=w.App(path,self.api)
            self.assertTrue((path/'web-pre-0.2.0.sqlite3').exists())
            self.assertEqual(app.queue('old')[0]['votes'],1)
            app.db.close()
            app=w.App(path,self.api)
            self.assertEqual(app.queue('old')[0]['votes'],1)
            app.db.close()

    def test_rule_change_blocks_dispatch_without_losing_protected_track(self):
        self.app.submit(self.sids[1],A)
        self.app.action(self.host,'/api/host/config',{'blocked_tracks':['Song 0']})
        self.app.device,self.app.enabled='speaker',True
        self.app.poll(True)
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.app.meta('selection_count',0),0)
        self.assertEqual(self.app.queue('')[0]['uri'],A)
        self.assertFalse([x for x in self.api.calls if x[1]!='GET'])

    def test_duplicate_display_names_combine_and_unnamed_excluded(self):
        for sid,uri in zip(self.sids[1:3],(A,B)):
            self.app.room_action(sid,'/api/profile',{'name':'Nate'})
            self.app.submit(sid,uri)
        self.app.submit(self.sids[3],C)
        for song in (1,2,3):self.app.vote(self.host,song)
        stats=self.app.stats('all',self.host)
        self.assertEqual(stats['users'],[{'name':'Nate','plays':0,'votes':2}])
        self.assertEqual(len(stats['votes']),3)
        self.assertEqual(len(stats['crowd']),3)

    def test_counted_favorites_sort_and_repeat_cooldown(self):
        for uri in (A,B):self.app.action(self.host,'/api/host/favorite',{'uri':uri})
        state=self.owned_state(B)
        self.app.observe_play(state)
        self.app.db.execute("UPDATE plays SET qualified=1,outcome='unknown' WHERE uri=?",(B,))
        self.app.db.commit()
        self.assertEqual(self.app.favorites()[0]['uri'],B)
        self.assertEqual(self.app.favorites()[0]['plays'],1)
        self.app.action(self.host,'/api/host/config',{'repeat_minutes':60})
        with self.assertRaises(f.Failure):self.app.submit(self.sids[1],B)

    def test_reaction_is_one_per_guest_and_active_play_only(self):
        self.app.observe_play(self.owned_state(A))
        self.app.room_action(self.host,'/api/react',{'reaction':'love'})
        self.app.room_action(self.host,'/api/react',{'reaction':'fire'})
        self.assertEqual(self.app.db.execute('SELECT count(*) FROM reactions').fetchone()[0],1)
        with self.assertRaises(f.Failure):self.app.room_action(self.host,'/api/react',{'reaction':'invalid'})

    def test_saved_location_requires_available_device(self):
        self.app.action(self.host,'/api/host/location',{'name':'Kitchen','device':'speaker'})
        self.assertEqual(self.app.room['locations']['Kitchen'],'speaker')
        with self.assertRaises(f.Failure):self.app.action(self.host,'/api/host/location',{'name':'Garage','device':'offline'})
        self.app.action(self.host,'/api/host/location',{'name':'Kitchen','remove':True})
        self.assertFalse(self.app.room['locations'])
