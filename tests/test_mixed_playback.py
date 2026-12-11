import json
import shutil
import subprocess
from pathlib import Path
import tempfile
import time
import unittest
from datetime import datetime
from unittest.mock import patch

import foxtunes as f
import announcement_audio
import web_server as w

LOCAL = 'local:' + 'a'*64
SPOTIFY = 'spotify:track:'+'b'*22
SONG = dict(uri=LOCAL,source='local',name='Local Song',artists='Local Artist',artist_names=['Local Artist'],album='Local Album',year='2020',duration_ms=60000,explicit=None,url='',art='')


class Spotify:
    def __init__(self, events):
        self.events=events
        self.state={'item':{'uri':SPOTIFY,'name':'Spotify Song','duration_ms':60000,'artists':[]},'device':{'id':'speaker'},'is_playing':True,'progress_ms':59500}
        self.fail_pause=False
        self.fail_search=False
    def call(self,path,method='GET',payload=None,params=None):
        self.events.append(('spotify',path,method,payload))
        if path=='/search':
            if self.fail_search:raise f.Failure('Spotify unavailable')
            return {'tracks':{'items':[dict(self.state['item'])],'next':None}}
        if path=='/me/player/devices':return {'devices':[{'id':'speaker'}]}
        if path.startswith('/playlists/'):
            return {'id': path.rsplit('/', 1)[-1], 'items': {'total': 1}}
        if path.endswith('/pause'):
            if not self.fail_pause:self.state['is_playing']=False
            return {}
        if path.endswith('/play') and method=='PUT':
            uri=(payload or {}).get('uris',[SPOTIFY])[0]
            if uri.startswith('local:'):raise AssertionError('Local URI sent to Spotify')
            self.state.update(item={'uri':uri,'name':'Spotify Song','duration_ms':60000,'artists':[]},is_playing=True,progress_ms=0,device={'id':'speaker'})
            return {}
        if path=='/me/player' and method=='GET':return dict(self.state)
        return {}


class MPD:
    def __init__(self,events,spotify):
        self.events=events;self.spotify=spotify
        self.state={'state':'stop','uri':None,'song_id':None,'progress_ms':0}
        self.fail_play=False
    def call(self,action,**args):
        self.events.append(('mpd',action))
        if action=='status':return dict(self.state)
        if action=='play':
            if self.spotify.state['is_playing']:raise AssertionError('Both players active')
            self.state.update(state='play',uri=args['uri'],song_id='7',progress_ms=0)
            if self.fail_play:raise f.Failure('Reply lost',uncertain=True)
            return {'song_id':'7'}
        if action=='stop':self.state['state']='stop'
        if action=='pause':self.state['state']='pause'
        return {'ok':True}


class MixedPlaybackTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.events=[]
        self.spotify=Spotify(self.events)
        self.app=w.App(Path(self.temp.name),self.spotify)
        self.app.local_config.update(enabled=True,device='speaker')
        self.app.device='speaker';self.app.enabled=True
        self.mpd=MPD(self.events,self.spotify);self.app.local.call=self.mpd.call
        self.app.db.execute('INSERT INTO local_tracks VALUES(?,?)',(LOCAL,json.dumps(SONG)));self.app.db.commit()
        self.sid,self.session=self.app.session('');self.session['host']=True
        self.app.catalog[SPOTIFY]=w.track(self.spotify.state['item'])
    def tearDown(self):
        self.app.retire_session_announcements()
        self.app.db.close()
        self.temp.cleanup()
    def request(self,uri=LOCAL):
        self.app.submit(self.sid,uri)
        return next(r for r in self.app.queue(self.sid) if r['uri']==uri)
    def row(self,uri=LOCAL):return self.app.db.execute('SELECT * FROM songs WHERE uri=?',(uri,)).fetchone()
    def start(self):
        row=self.request();self.app.start_local_request(row,self.spotify.state);return row
    def finish(self):
        self.mpd.state['progress_ms']=57000;self.app.poll(force=True)
        self.mpd.state['state']='stop';self.app.poll(force=True)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required for announcement preparation')
    def test_quiet_mp3_is_prepared_and_reused_for_playback(self):
        raw = subprocess.check_output([
            'ffmpeg','-nostdin','-hide_banner','-loglevel','error','-f','lavfi',
            '-i','sine=frequency=440:duration=2','-af','volume=-15dB','-f','mp3','pipe:1',
        ])
        identifier = announcement_audio.upload(self.app.data, raw)['audio_id']
        original = announcement_audio.audio_path(self.app.data, identifier)
        prepared = announcement_audio.prepared_audio_path(self.app.data, identifier)
        self.assertNotEqual(prepared, original)
        self.assertEqual(original.read_bytes(), raw)
        self.assertTrue(announcement_audio.is_mp3(prepared.read_bytes()))
        with patch.object(announcement_audio.subprocess, 'run') as analyze:
            self.assertEqual(announcement_audio.prepared_audio_path(self.app.data, identifier, analyze=True), prepared)
            analyze.assert_not_called()

    def test_announcements_stage_in_playback_order_and_resume_spotify(self):
        audio_id = announcement_audio.upload(Path(self.temp.name), b'ID3fixture')['audio_id']
        later_id = announcement_audio.upload(Path(self.temp.name), b'ID3later')['audio_id']
        gathering = self.app.meta('gathering')
        provider = self.app.local
        staged = []
        def call(action, **args):
            if action == 'announcement_stage':
                staged.append(args['audio'])
                return {'ready':True}
            if action == 'announcement_ready':
                return {'ready':True, 'idle':True}
            if action == 'announcement_play':
                self.assertFalse(self.spotify.state['is_playing'])
                return {'song_id':'7'}
            if action == 'announcement_status':
                return {'state':'stop', 'owned':True}
            return {}
        provider.call = call
        entries = [
            (1, {'audio_id':audio_id, 'time':'18:00'}),
            (2, {'audio_id':later_id, 'time':'18:00'}),
            (0, {'audio_id':'0'*64, 'time':'20:00'}),
        ]
        session = announcement_audio.AnnouncementSession(Path(self.temp.name), 'speaker', gathering, provider, entries, '18:00')
        self.app.announcement_session = session
        self.assertTrue(session.immediate_done.wait(2))
        self.assertEqual(staged, [b'ID3fixture', b'ID3later'])
        payload = {'device':'speaker', 'gathering':gathering}
        route = '/api/host/announcement-play'
        result = self.app.action(self.sid, route, dict(payload, index=0))
        self.assertIn('skipped', result['notice'].lower())
        self.assertTrue(self.spotify.state['is_playing'])
        self.app.action(self.sid, route, dict(payload, index=1))
        self.assertFalse(self.spotify.state['is_playing'])
        self.app.poll(force=True)
        self.app.poll(force=True)
        self.assertTrue(self.spotify.state['is_playing'])
        self.assertIn('Spotify is playing', self.app.announcement_notice)
        self.assertIsNone(self.app.room_state(self.sid)['latest_announcement'])

    def test_saved_announcement_plays_without_profile_and_updates_guest_state(self):
        audio = announcement_audio.upload(self.app.data, b'ID3fixture')['audio_id']
        self.app.action(self.sid, '/api/host/announcement-library-save', {'audio_id':audio, 'title':'Welcome'})
        gathering = self.app.meta('gathering')
        payload = {'device':'speaker', 'gathering':gathering, 'audio_id':audio}
        route = '/api/host/announcement-play-saved'
        with patch.object(self.app.local, 'call', side_effect=lambda action, **kwargs: {
            'announcement_stage':{'ready':True},
            'announcement_ready':{'ready':True,'idle':True},
            'announcement_play':{'song_id':'7'},
            'announcement_status':{'state':'stop','owned':True},
        }.get(action, {})) as helper:
            with self.assertRaises(f.Failure):
                self.app.action(self.sid, route, dict(payload, gathering='old'))
            helper.assert_not_called()
            self.app.action(self.sid, route, payload)
            self.assertFalse(self.spotify.state['is_playing'])
            self.app.poll_announcement()
            self.app.poll_announcement()
            self.assertTrue(self.spotify.state['is_playing'])
            guest, _ = self.app.session('')
            self.assertEqual(self.app.room_state(guest)['latest_announcement']['name'], 'Welcome')
            self.app.begin_gathering({})
            self.assertIsNone(self.app.room_state(guest)['latest_announcement'])

    def timeline(self, entries):
        profile = self.app.action(self.sid, '/api/host/gathering-profile', {
            'name':'Game Day', 'timeline':{'enabled':True, 'entries':[
                dict(name='', description='', **entry) for entry in entries]}
        })['id']
        self.app.begin_gathering({'profile':profile})
        self.app.enabled = True
        now = datetime.fromisoformat('2026-12-05T18:00:00-06:00').timestamp()
        self.app.set_meta('gathering_started', now-60)
        return now

    def test_scheduled_announcements_hold_for_same_time_pause_until_manual_resume(self):
        audio = announcement_audio.upload(Path(self.temp.name), b'ID3fixture')['audio_id']
        now = self.timeline([
            {'time':'18:00', 'action':'upload_announcement','audio_id':audio,'audio_title':'Kickoff'},
            {'time':'18:00', 'action':'pause_playback'},
            {'time':'', 'action':'resume_playback'},
        ])
        with patch.object(self.app.local, 'call', side_effect=lambda action, **kwargs: {
            'announcement_stage':{'ready':True},
            'announcement_ready':{'ready':True,'idle':True},
            'announcement_play':{'song_id':'7'},
            'announcement_status':{'state':'stop','owned':True},
            'status':{'state':'stop'},
        }.get(action, {})):
            session = announcement_audio.AnnouncementSession(self.app.data,'speaker',self.app.meta('gathering'),
                self.app.local, [(0,self.app.timeline_entries()[0])], '18:00')
            self.app.announcement_session = session
            self.assertTrue(session.immediate_done.wait(2))
            self.app.poll_timeline(now)
            self.assertFalse(self.spotify.state['is_playing'])
            self.app.poll_announcement()
            self.app.poll_timeline(now+2)
            self.assertFalse(self.spotify.state['is_playing'])
            self.assertEqual(self.app.timeline_run()['results']['1']['status'],'done')
            self.app.action(self.sid, '/api/host/timeline-run', {
                'device':'speaker','gathering':self.app.meta('gathering'),'index':2})
            self.assertTrue(self.spotify.state['is_playing'])
            self.assertIsNone(self.app.timeline_paused())
            self.app.retire_session_announcements()

    def test_timed_controls_skip_missed_entries_and_wait_for_track_boundary(self):
        now = self.timeline([
            {'time':'17:30','action':'pause_playback'},
            {'time':'18:00','action':'close_requests','timing':'after_track'},
            {'time':'18:00','action':'guest_visibility',
             'guest_controls':dict.fromkeys(self.app.gathering_guest_controls(),False)},
        ])
        self.app.poll_timeline(now)
        self.assertTrue(self.app.accepting)
        self.assertEqual(self.app.timeline_run()['results']['0']['status'],'skipped')
        self.spotify.state['item'] = dict(self.spotify.state['item'],uri='spotify:track:'+'c'*22)
        self.app.poll_timeline(now+1)
        self.assertFalse(self.app.accepting)
        guest,_ = self.app.session('')
        with self.assertRaisesRegex(f.Failure, 'paused new requests'):
            self.app.submit(guest, SPOTIFY)
        self.app.submit(self.sid, SPOTIFY)
        self.app.poll_timeline(now+2)
        self.assertFalse(any(self.app.room_state(guest)['guest_controls'].values()))
        self.assertEqual(self.app.queue(guest)[0]['uri'],SPOTIFY)
        self.app.poll_timeline(now+3)
        self.assertEqual(len(self.app.timeline_run()['results']),3)

    def test_spotify_designated_track_runs_outside_the_request_queue(self):
        selected = 'spotify:track:'+'c'*22
        now = self.timeline([{'time':'18:00','action':'play_track','track_uri':selected}])
        self.app.poll_timeline(now)
        self.assertEqual(self.spotify.state['item']['uri'],selected)
        self.assertEqual(self.app.queue(self.sid),[])
        self.spotify.state['progress_ms'] = 59000
        self.app.poll_timeline(now+59)
        self.spotify.state['is_playing'] = False
        self.app.poll_timeline(now+60)
        self.app.poll_timeline(now+61)
        self.assertEqual(self.spotify.state['item']['uri'],SPOTIFY)
        self.assertEqual(self.app.timeline_run()['results']['0']['status'],'done')

    def test_search_both_and_local_only_browse(self):
        result=self.app.mixed_search({'q':['Song']})
        self.assertEqual([s['uri'] for s in result['items']],[LOCAL,SPOTIFY])
        self.events.clear()
        result=self.app.mixed_search({'source':['local']})
        self.assertEqual(result['items'][0]['source'],'local')
        self.assertFalse(any(e[0]=='spotify' for e in self.events))

    def test_artist_only_enumerates_tracks_across_releases(self):
        for title, identifier in [('Slayer', 's'*22), ('As I Lay Dying', 'a'*22)]:
            album_one, album_two, compilation = 'b'*22, 'c'*22, 'd'*22
            def song(number):
                return {'uri':'spotify:track:'+str(number).zfill(22), 'name':title+str(number),
                        'artists':[{'id':identifier,'name':title}]}
            def call(path, method='GET', payload=None, params=None):
                if path=='/search':
                    if params['type'] == 'artist':
                        return {'artists':{'items':[{'id':identifier,'name':title}]}}
                    self.assertEqual(params['q'], f'artist:"{title}"')
                    if params['offset'] == 0:
                        return {'tracks':{'items':[song(11),dict(song(13),artists=[{'id':'wrong'}]),
                                                   song(0),song(11)],'next':'page'}}
                    return {'tracks':{'items':[song(n) for n in range(1, 11)]}}
                if path.endswith('/albums'):
                    return {'items':[{'id':album_one,'name':'First'},{'id':album_two,'name':'Second'},
                                     {'id':compilation,'name':'Various'}]}
                if album_one in path:
                    return {'items':[song(i) for i in range(10)] if params['offset']==0 else [song(10)],
                            'next':'page' if params['offset']==0 else None}
                if album_two in path:
                    return {'items':[song(10),song(11),dict(song(12),is_playable=False)]}
                return {'items':[dict(song(13),artists=[{'id':'wrong'}]),song(14)]}
            with patch.object(self.app.api, 'call', side_effect=call):
                result = self.app.mixed_search({'mode':['artist'],'q':[title]})
                self.assertEqual(result['artists'][0]['id'], identifier)
                query = {'mode':['artist'],'artist_id':[identifier],'artist_name':[title],'limit':['10']}
                first = self.app.mixed_search(query)
                self.assertEqual([t['name'] for t in first['top_matches']], [title+str(n) for n in (11, 0, *range(1, 9))])
                self.assertEqual(len(first['items']), 10)
                self.assertTrue(first['more'])
                second = self.app.mixed_search(dict(query,offset=['10']))
                self.assertEqual([t['name'] for t in second['items']], [title+'10',title+'11',title+'14'])
                self.assertEqual(second['total'], 13)
                self.assertEqual(second['top_matches'], [])
                self.assertFalse(second['more'])

    def test_selected_player_browse_uses_link_and_exact_total(self):
        query = {'source':['local'], 'player':['speaker'], 'limit':['20']}
        result = self.app.mixed_search(query, host=True)
        self.assertEqual((result['total'], result['more']), (1, False))
        self.assertEqual(result['items'][0]['uri'], LOCAL)
        self.assertEqual(self.app.mixed_search(query)['items'][0]['uri'], LOCAL)
        query['player'] = ['other']
        with self.assertRaises(f.Failure):
            self.app.mixed_search(query, host=True)

    def test_filters_and_spotify_search_failure(self):
        self.assertEqual(self.app.mixed_search({'q':['Song'],'source':['local'],'year':['2021']})['items'],[])
        self.spotify.fail_search=True
        result=self.app.mixed_search({'q':['Song']})
        self.assertTrue(result['warning']);self.assertEqual(len(result['items']),1)
        with self.assertRaises(ValueError):self.app.mixed_search({'year':['bad']})

    def test_requests_start_with_vote_and_no_second_vote(self):
        row=self.request();self.app.vote(self.sid,row['id'])
        self.assertEqual(self.app.queue(self.sid)[0]['votes'],1)
        self.app.local_config['enabled']=False
        with self.assertRaises(f.Failure):self.app.submit(self.sid,'local:'+'c'*64)

    def test_spotify_paused_before_local_start(self):
        self.start()
        pause=next(i for i,e in enumerate(self.events) if e[:3]==('spotify','/me/player/pause','PUT'))
        play=self.events.index(('mpd','play'))
        self.assertLess(pause,play)
        self.app.poll(force=True)
        self.assertEqual(self.row()['state'],'playing')
        self.assertEqual(self.app.now['source'],'local')
        self.assertTrue(self.app.enabled)

    def test_unconfirmed_spotify_pause_prevents_local_start(self):
        row=self.request();self.spotify.fail_pause=True
        with patch('local_player.time.sleep'):
            with self.assertRaises(f.Failure):self.app.start_local_request(row,self.spotify.state)
        self.assertNotIn(('mpd','play'),self.events)
        self.assertEqual(self.row()['state'],'uncertain')

    def test_lost_play_response_is_held_without_replay(self):
        self.mpd.fail_play=True
        row=self.request()
        with self.assertRaises(f.Failure):self.app.start_local_request(row,self.spotify.state)
        self.app.poll(force=True);self.app.poll(force=True)
        self.assertEqual(self.events.count(('mpd','play')),1)
        self.assertEqual(self.row()['state'],'uncertain');self.assertFalse(self.app.enabled)

    def test_local_end_starts_next_spotify(self):
        self.start();self.request(SPOTIFY);self.finish()
        self.assertEqual(self.row()['state'],'past')
        self.assertEqual(self.row(SPOTIFY)['state'],'accepted')
        self.assertIsNone(self.app.local_active)
        self.assertTrue(self.spotify.state['is_playing'])
        self.app.poll(force=True)
        self.assertEqual(self.row(SPOTIFY)['state'],'playing')

    def test_empty_queue_then_new_local_request_starts(self):
        self.start();self.finish();self.assertTrue(self.app.idle_ready)
        self.app.poll(force=True);self.assertTrue(self.app.idle_ready)
        self.request();self.app.poll(force=True)
        self.assertEqual(self.events.count(('mpd','play')),2)

    def test_other_spotify_device_pauses_owned_mpd(self):
        self.start();self.spotify.state.update(device={'id':'other'},is_playing=True)
        self.app.poll(force=True)
        self.assertEqual(self.mpd.state['state'],'pause');self.assertFalse(self.app.enabled)

    def test_mpd_external_item_is_not_stopped(self):
        self.start();self.mpd.state.update(uri='local:'+'c'*64,song_id='8')
        self.app.poll(force=True)
        self.assertNotIn(('mpd','pause'),self.events);self.assertFalse(self.app.enabled)

    def test_unverified_local_end_advances_once_without_counting_completion(self):
        self.start()
        metadata = dict(json.loads(self.row()['metadata']), duration_ms=208372)
        self.app.db.execute('UPDATE songs SET metadata=? WHERE id=?', (json.dumps(metadata), self.row()['id']))
        self.mpd.state.update(duration_ms=208372, progress_ms=190592)
        self.app.poll(force=True)
        self.request(SPOTIFY)
        self.mpd.state.update(state='stop', uri=None, song_id=None)
        self.app.poll(force=True)
        self.assertTrue(self.app.enabled)
        self.assertIsNone(self.app.local_active)
        self.assertEqual(self.row()['state'], 'past')
        self.assertIn('stopped before its reported end', self.row()['detail'])
        self.assertEqual(self.app.db.execute("SELECT outcome FROM plays").fetchone()[0], 'unknown')
        self.assertEqual(self.row(SPOTIFY)['state'], 'accepted')
        self.app.poll(force=True)
        self.assertEqual(self.row(SPOTIFY)['state'], 'playing')

    def test_unverified_local_end_after_host_pause_does_not_advance(self):
        self.start()
        self.app.poll(force=True)
        self.request(SPOTIFY)
        self.app.action(self.sid, '/api/host/pause', {})
        self.mpd.state.update(state='stop', uri=None, song_id=None)
        self.app.poll(force=True)
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.row(SPOTIFY)['state'], 'waiting')

    def test_reported_mpd_error_preserves_waiting_requests(self):
        self.start()
        self.app.poll(force=True)
        self.request(SPOTIFY)
        self.mpd.state.update(state='stop', uri=None, song_id=None, error='Decoder failure')
        self.app.poll(force=True)
        self.assertFalse(self.app.enabled)
        self.assertIn('Decoder failure', self.app.error)
        self.assertEqual(self.row(SPOTIFY)['state'], 'waiting')

    def test_pause_and_skip_control_correct_source(self):
        self.start();self.app.poll(force=True)
        self.app.action(self.sid,'/api/host/pause',{})
        self.assertEqual(self.mpd.state['state'],'pause');self.assertFalse(self.app.enabled)
        self.request(SPOTIFY);self.app.skip_request()
        self.assertEqual(self.mpd.state['state'],'stop');self.assertTrue(self.spotify.state['is_playing'])

    def clear_queue(self, stop_track, **overrides):
        body = dict(confirm=True, stop_track=stop_track, device='speaker',
                    gathering=self.app.meta('gathering'))
        return self.app.action(self.sid, '/api/host/clear-queue', dict(body, **overrides))

    def test_clear_queue_can_keep_current_track_and_unresolved_requests(self):
        current = self.start()
        self.app.poll(force=True)
        waiting = self.request(SPOTIFY)
        guest, _ = self.app.session('')
        self.assertTrue(any(row['id'] == waiting['id'] for row in self.app.queue(guest)))
        self.events.clear()
        with self.assertRaises(f.Failure):
            self.clear_queue(False, confirm=False)
        self.assertEqual(self.row(SPOTIFY)['state'], 'waiting')

        self.assertEqual(self.clear_queue(False), dict(removed=1, remaining=0, stopped=False, warning=''))
        self.assertFalse(self.app.queue(guest))
        self.assertEqual(self.row()['state'], 'playing')
        self.assertEqual(self.app.local_active['id'], current['id'])
        self.assertTrue(self.app.enabled)
        self.assertFalse(self.events)

        queued = self.request(SPOTIFY)
        self.app.db.execute("UPDATE songs SET state='queued' WHERE id=?", (queued['id'],))
        self.app.db.commit()
        self.assertEqual(self.clear_queue(True), dict(removed=0, remaining=1, stopped=True, warning=''))
        self.assertEqual(self.app.db.execute('SELECT state FROM songs WHERE id=?', (queued['id'],)).fetchone()[0], 'queued')
        self.assertEqual(self.row()['state'], 'past')
        self.assertEqual(self.mpd.state['state'], 'stop')
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.app.db.execute('SELECT COUNT(*) FROM plays').fetchone()[0], 1)

    def test_clear_queue_stops_only_the_session_spotify_player(self):
        self.request()
        with self.assertRaises(f.Failure):
            self.clear_queue(True, device='other')
        self.assertEqual(self.row()['state'], 'waiting')
        self.spotify.state['device'] = {'id': 'other'}
        result = self.clear_queue(True)
        self.assertEqual(result['removed'], 1)
        self.assertIn('could not be verified', result['warning'])
        self.assertTrue(self.spotify.state['is_playing'])
        self.assertFalse(any(event[1] == '/me/player/pause' for event in self.events))
        self.spotify.state['device'] = {'id': 'speaker'}
        self.assertTrue(self.clear_queue(True)['stopped'])
        self.assertFalse(self.spotify.state['is_playing'])

    def test_next_local_waits_until_spotify_end(self):
        current=self.request(SPOTIFY)
        self.app.record_attempt(current,'direct')
        self.app.confirm_attempt(dict(self.spotify.state,progress_ms=0),dict(current,state='accepted'))
        self.request();self.spotify.state['progress_ms']=30000
        self.app.poll(force=True);self.assertNotIn(('mpd','play'),self.events)
        self.spotify.state['progress_ms']=59500;self.app.poll(force=True)
        self.assertNotIn(('mpd','play'),self.events)
        self.app.now=dict(w.track(self.spotify.state['item']),playing=True,progress_ms=59000)
        self.app.updated=time.time()-2
        self.spotify.state.update(is_playing=False,progress_ms=0)
        self.app.poll(force=True)
        self.assertIn(('mpd','play'),self.events)

    def test_spotify_natural_boundary_starts_local(self):
        self.request();self.app.now=dict(w.track(self.spotify.state['item']),playing=True,progress_ms=57000)
        self.app.updated=time.time()-4;self.app.observed_device='speaker'
        self.spotify.state['item']=dict(self.spotify.state['item'],uri='spotify:track:'+'d'*22)
        self.spotify.state['progress_ms']=1000
        self.app.poll(force=True);self.assertIn(('mpd','play'),self.events)

    def test_local_metadata_in_history_and_device_binding(self):
        self.start();self.app.poll(force=True)
        play=self.app.db.execute('SELECT metadata FROM plays WHERE uri=?',(LOCAL,)).fetchone()
        self.assertEqual(json.loads(play[0])['source'],'local')
        self.app.stop_local_owned();self.app.device='other'
        with self.assertRaises(f.Failure):self.app.submit(self.sid,LOCAL)

    def test_consecutive_local_requests_then_spotify(self):
        other=dict(SONG,uri='local:'+'c'*64,name='Second local')
        self.app.db.execute('INSERT INTO local_tracks VALUES(?,?)',(other['uri'],json.dumps(other)));self.app.db.commit()
        self.start();self.request(other['uri']);self.finish()
        self.assertEqual(self.app.local_active['uri'],other['uri'])
        self.assertFalse(self.spotify.state['is_playing'])
        self.request(SPOTIFY);self.finish()
        self.assertTrue(self.spotify.state['is_playing'])

    def test_mpd_without_current_item_at_end_advances_to_next_local_request(self):
        other = dict(SONG, uri='local:'+'c'*64, name='Second local')
        self.app.db.execute('INSERT INTO local_tracks VALUES(?,?)', (other['uri'], json.dumps(other)))
        self.app.db.commit()
        self.start()
        self.request(other['uri'])
        self.mpd.state['progress_ms'] = 57000
        self.app.poll(force=True)
        self.mpd.state.update(state='stop', uri=None, song_id=None, progress_ms=0)
        self.app.poll(force=True)
        self.assertEqual(self.row()['state'], 'past')
        self.assertEqual(self.app.local_active['uri'], other['uri'])
        self.assertEqual(self.events.count(('mpd', 'play')), 2)
        self.assertTrue(self.app.enabled)

    def test_mpd_torn_read_at_end_restores_spotify_background(self):
        self.start()
        self.mpd.state['progress_ms'] = 57000
        self.app.poll(force=True)
        playlist = 'spotify:playlist:' + 'p'*22
        self.app.set_meta('house_background', {'uri':playlist})
        torn = dict(self.mpd.state, uri=None)
        stopped = dict(state='stop', uri=None, song_id=None, progress_ms=0)
        with patch.object(self.app.local, 'call', side_effect=[torn, stopped, stopped]):
            self.app.poll(force=True)
        self.assertIn(('spotify', '/me/player/play', 'PUT', {'context_uri':playlist}), self.events)
        self.assertTrue(self.spotify.state['is_playing'])
        self.assertIsNone(self.app.local_active)
        self.assertEqual(self.row()['state'], 'past')
        self.assertTrue(self.app.enabled)

    def test_restart_preserves_local_ownership_but_disables_dispatch(self):
        self.start();f.private_write(Path(self.temp.name)/'settings.json',{'device':'speaker','accepting':True});self.app.db.close()
        self.app=w.App(Path(self.temp.name),self.spotify);self.app.local.call=self.mpd.call
        self.assertIsNotNone(self.app.local_active);self.assertFalse(self.app.enabled)
        self.app.poll(force=True)
        self.assertEqual(self.app.now['uri'],LOCAL);self.assertFalse(self.app.enabled)

    def test_uncertain_local_cannot_be_restarted_without_review(self):
        self.mpd.fail_play=True
        with self.assertRaises(f.Failure):self.start()
        with self.assertRaises(f.Failure):self.app.start_session('speaker',True)
        self.assertEqual(self.row()['state'],'uncertain')

    def test_reconcile_stops_local_before_releasing_request(self):
        self.mpd.fail_play=True
        with self.assertRaises(f.Failure):self.start()
        self.app.action(self.sid,'/api/host/reconcile',{'id':self.row()['id'],'note':'Checked the actual MPD player and stopped the uncertain track.'})
        self.assertEqual(self.mpd.state['state'],'stop');self.assertIsNone(self.app.local_active)
        self.assertEqual(self.row()['state'],'past')

    def test_idle_start_with_local_seed_never_transfers_spotify_play(self):
        self.spotify.state.update(is_playing=False,item=None)
        self.request();self.app.start_session('speaker',True)
        self.assertEqual(self.app.local_active['uri'],LOCAL);self.assertTrue(self.app.enabled)
        self.assertFalse(any(e[:3]==('spotify','/me/player','PUT') for e in self.events))

    def test_http_local_search_request_and_private_config_boundary(self):
        import http.cookiejar
        import threading
        import urllib.error
        import urllib.request
        server=w.make_server(self.app,port=0)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base='http://127.0.0.1:'+str(server.server_address[1])
        client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        def request(path,body=None,csrf=''):
            headers={'Content-Type':'application/json','Origin':base,'X-FoxTunes-CSRF':csrf}
            with client.open(urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers=headers)) as response:return json.load(response)
        try:
            state=request('/api/state');self.assertIsNone(state['local_player'])
            result=request('/api/search?source=local')
            self.assertEqual(result['items'][0]['uri'],LOCAL)
            request('/api/request',{'uri':LOCAL},state['csrf'])
            queue=request('/api/state')['queue'];self.assertEqual(queue[0]['source'],'local');self.assertEqual(queue[0]['votes'],1)
            with self.assertRaises(urllib.error.HTTPError) as denied:request('/api/host/local-test',{},state['csrf'])
            self.assertEqual(denied.exception.code,403)
        finally:
            server.shutdown();server.server_close();thread.join()

    def test_external_stop_can_be_recovered_by_host_restart(self):
        self.start();self.app.poll(force=True);self.mpd.state['state']='stop';self.app.poll(force=True)
        self.app.stop_local_owned()
        self.assertIsNone(self.app.local_active)

    def test_bound_device_change_is_blocked_while_local_active(self):
        self.start()
        with self.assertRaises(f.Failure):self.app.action(self.sid,'/api/host/local-config',{'enabled':False})

    def test_failed_spotify_poll_pauses_owned_local(self):
        self.start()
        original=self.spotify.call
        def failed(path,*args,**kwargs):
            if path=='/me/player':raise f.Failure('Connection lost')
            return original(path,*args,**kwargs)
        self.spotify.call=failed;self.app.poll(force=True)
        self.assertEqual(self.mpd.state['state'],'pause');self.assertFalse(self.app.enabled)

    def test_spotify_idle_start_refuses_external_mpd_audio(self):
        row=self.request(SPOTIFY);self.mpd.state['state']='play'
        with self.assertRaises(f.Failure):self.app.start_idle_request(row)
        self.assertFalse(any(e[:3]==('spotify','/me/player/play','PUT') for e in self.events))

    def test_wrong_device_start_does_not_stop_owned_local(self):
        self.start()
        with self.assertRaises(f.Failure):self.app.start_session('missing-device',True)
        self.assertEqual(self.mpd.state['state'],'play')
