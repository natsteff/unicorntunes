import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import foxtunes as f
import local_player
import mpd_agent
import web_server


class LocalPlayerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = web_server.App(Path(self.temp.name), Mock())
        self.sid, session = self.app.session('')
        session['host'] = True

    def tearDown(self):
        self.app.db.close()
        self.temp.cleanup()

    def test_config_persists_and_is_private(self):
        config = dict(enabled=True, host='player.example', user='audio', port=22, device='speaker', volume=50)
        self.app.action(self.sid, '/api/host/local-config', config)
        self.assertEqual(self.app.room_state(self.sid)['local_player']['host'], 'player.example')
        guest, _ = self.app.session('')
        self.assertIsNone(self.app.room_state(guest)['local_player'])
        with self.assertRaises(PermissionError):
            self.app.action(guest, '/api/host/local-test', {})
        self.assertEqual(json.loads((Path(self.temp.name)/'local-player.json').read_text()), dict(config,loudness_method='cached-volume-v1',normalization_enabled=False))

    def test_two_connections_persist_and_boot_does_not_take_over(self):
        for device in ('garage', 'lounge'):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', port=22, device=device, volume=50))
        self.app.db.close()
        self.app = web_server.App(Path(self.temp.name), Mock())
        self.app.device = 'garage'
        self.assertEqual(self.app.local.config['host'], 'garage.example')
        lounge = self.app.linked_player('lounge')
        self.assertEqual(lounge.config['host'], 'lounge.example')
        lounge.call = Mock(return_value={'state':'stop'})
        self.app.local.call = Mock()
        sid, session = self.app.session('')
        session['host'] = True
        self.app.action(sid, '/api/host/local-test', {'device':'lounge'})
        self.app.local.call.assert_not_called()
        lounge.call.assert_called_once_with('status')

        self.app.enabled = True
        snapshot = {'boot_id':'d'*36, 'uptime':15}
        with patch.object(self.app, 'start_session') as start:
            self.app.handle_player_boot('lounge', snapshot)
            start.assert_not_called()
            self.assertIn('Another player owns', self.app.meta('boot_start_status')['lounge']['message'])
            self.app.enabled = False
            self.app.api.api.call.side_effect = [{'devices':[{'id':'lounge'}]}, {}]
            self.app.handle_player_boot('lounge', dict(snapshot, boot_id='e'*36))
            start.assert_called_once_with('lounge', True, local_status={'state':'stop'})

    def test_automatic_library_update_targets_only_opted_in_idle_player(self):
        for device in ('garage', 'lounge'):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', port=22, device=device))
            self.app.remember_playback_helper(self.app.linked_player(device))
        garage = self.app.linked_player('garage')
        lounge = self.app.linked_player('lounge')
        garage.library_maintenance = Mock()
        expected = self.app.bundled_library_digest
        lounge.library_maintenance = Mock(side_effect=[
            {'managed':True, 'digest':'old'}, {'updated':True}, {'managed':True, 'digest':expected},
        ])
        self.app.action(self.sid, '/api/host/library-helper-auto', {'device':'lounge','enabled':True})
        with patch.dict('os.environ', {'UNICORNTUNES_VERSION':'0.8.53'}), \
                patch('local_player.threading.Thread', side_effect=lambda target, daemon:Mock(start=target)), \
                patch.object(self.app, 'library_player_playback', return_value='playing') as playback:
            self.app.scheduled_library_update()
            lounge.library_maintenance.assert_not_called()
            self.app.library_maintenance_due.clear()
            playback.return_value = 'idle'
            self.app.scheduled_library_update()
            lounge.library_maintenance.assert_any_call('update', {'tag':'v0.8.53', 'digest':expected})
        garage.library_maintenance.assert_not_called()
        self.assertEqual(self.app.library_maintenance_state()['players']['lounge']['phase'], 'ready')

    def test_released_sync_rejects_legacy_helper_before_writes(self):
        player = Mock()
        player.library_inventory.return_value = {'files':{}, 'free_bytes':1000}
        with patch.dict('os.environ', {'UNICORNTUNES_VERSION':'0.8.53'}):
            with self.assertRaisesRegex(f.Failure, 'differs from the released version'):
                self.app.sync_library_inventory(player)
            player.library_inventory.return_value['helper_digest'] = self.app.bundled_library_digest
            self.assertEqual(self.app.sync_library_inventory(player)['files'], {})
        player.apply_library_changes.assert_not_called()

    def test_missing_playback_bundle_does_not_prevent_startup(self):
        digest = self.app.bundled_library_digest
        with self.assertLogs('local_player', level='WARNING'), \
                patch('local_player.helper_digest', side_effect=[digest, FileNotFoundError('soloist_update.py')]):
            with tempfile.TemporaryDirectory() as data:
                app = web_server.App(Path(data), Mock())
                try:
                    sid, session = app.session('')
                    session['host'] = True
                    state = app.room_state(sid)
                    self.assertTrue(state['library_helper_maintenance']['bundle_available'])
                    self.assertFalse(state['playback_helper_maintenance']['bundle_available'])
                finally:
                    app.db.close()

    def test_helper_opt_in_verifies_existing_connection_on_demand(self):
        self.app.action(self.sid, '/api/host/local-config',
                        dict(enabled=True, host='lounge.example', user='audio', port=22, device='lounge'))
        lounge = self.app.linked_player('lounge')
        lounge.call = Mock(side_effect=[f.Failure('Player unreachable'), {'agent_version':12}])
        route = '/api/host/library-helper-auto'
        payload = {'device':'lounge', 'enabled':True}
        with self.assertRaisesRegex(f.Failure, 'Player unreachable'):
            self.app.action(self.sid, route, payload)
        self.assertFalse(self.app.meta('library_auto_update', {}))
        self.app.action(self.sid, route, payload)
        self.assertTrue(self.app.meta('library_auto_update')['lounge'])
        self.assertTrue(self.app.playback_helper_verified('lounge'))

    def test_playback_helper_update_targets_idle_selected_player(self):
        for device in ('garage', 'lounge'):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', port=22, device=device))
        garage, lounge = (self.app.linked_player(device) for device in ('garage', 'lounge'))
        garage.call = Mock()
        digest = self.app.bundled_playback_digest
        lounge.call = Mock(side_effect=[
            {'managed':True, 'agent_version':12, 'digest':'old'},
            {'updated':True},
            {'managed':True, 'agent_version':13, 'digest':digest},
        ])
        route = '/api/host/playback-helper-update'
        with patch.dict('os.environ', {'UNICORNTUNES_VERSION':'0.8.54'}), \
                patch('local_player.threading.Thread', side_effect=lambda target, daemon:Mock(start=target)), \
                patch.object(self.app, 'library_player_playback', return_value='playing') as playback:
            with self.assertRaisesRegex(f.Failure, 'confirmed idle'):
                self.app.action(self.sid, route, {'device':'lounge'})
            lounge.call.assert_not_called()
            playback.return_value = 'idle'
            self.app.action(self.sid, route, {'device':'lounge'})
        garage.call.assert_not_called()
        lounge.call.assert_any_call('playback_helper_update', tag='v0.8.54', digest=digest)
        self.assertEqual(self.app.playback_maintenance_state()['players']['lounge']['installed_version'], 13)

    def test_library_roles_can_be_saved_offline_and_enforce_one_parent(self):
        roles = '/api/host/local-library-role'
        for device in ('garage','lounge'):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', port=22, device=device, volume=50))
        with self.assertRaisesRegex(f.Failure, 'Parent first'):
            self.app.action(self.sid, roles, {'device':'lounge','role':'child'})
        with self.assertRaisesRegex(f.Failure, 'Verify'):
            self.app.action(self.sid, roles, {'device':'garage','role':'parent'})
        for device in ('garage','lounge'):
            self.app.linked_player(device).library_inventory = Mock(return_value={'files':{},'free_bytes':1000})
            self.app.linked_player(device).call = Mock(return_value={'state':'stop'})
        self.app.api.api.call.return_value = {}
        with patch('local_player.threading.Thread', side_effect=lambda target, daemon:Mock(start=target)):
            for device in ('garage','lounge'):
                self.app.action(self.sid, '/api/host/local-library-verify', {'device':device})
        self.app.action(self.sid, roles, {'device':'garage','role':'parent'})
        with self.assertRaisesRegex(f.Failure, 'already has a Parent'):
            self.app.action(self.sid, roles, {'device':'lounge','role':'parent'})
        self.app.action(self.sid, roles, {'device':'lounge','role':'child'})
        with self.assertRaisesRegex(f.Failure, 'before removing'):
            self.app.action(self.sid, roles, {'device':'garage','role':'solitary'})
        state = self.app.room_state(self.sid)
        self.assertEqual(state['local_library_roles'], {'garage':'parent','lounge':'child'})
        guest, _ = self.app.session('')
        self.assertEqual(self.app.room_state(guest)['local_library_roles'], {})
        route = '/api/host/local-library-overview'
        with self.assertRaises(PermissionError):
            self.app.action(guest, route, {'device':'garage'})
        data = self.app.action(self.sid, route, {'device':'garage'})
        self.assertEqual([p['device'] for p in data['players']], ['garage','lounge'])
        self.assertIsNone(data['index_verified_at'])
        self.assertTrue(data['index_needs_scan'])
        garage = self.app.linked_player('garage')
        garage.call = Mock(side_effect=[{}, {'updating':False, 'agent_version':6},
                                        {'items':[]}, {'started':True}])
        with patch('local_player.time.time', return_value=1234):
            self.app.scan_local(garage)
        data = self.app.action(self.sid, route, {'device':'garage'})
        self.assertEqual(data['index_verified_at'], 1234)
        self.assertFalse(data['index_needs_scan'])
        self.assertTrue(all(call.args[0]=='/me/player' and call.args[1]=='GET' for call in self.app.api.api.call.call_args_list))

    def test_verify_library_helper_during_playback_requires_explicit_confirmation(self):
        self.app.action(self.sid, '/api/host/local-config',
                        dict(enabled=True, host='garage.example', user='audio', device='garage'))
        garage = self.app.linked_player('garage')
        garage.library_inventory = Mock(return_value={'files':{}, 'free_bytes':1000})
        self.app.device = 'garage'
        self.app.enabled = True
        route = '/api/host/local-library-verify'
        self.assertEqual(self.app.action(self.sid, route, {'device':'garage'}), {'phase':'confirm_playback','playback':'playing'})
        self.assertFalse(self.app.library_helper_verified('garage'))
        garage.library_inventory.assert_not_called()
        self.app.library_preview_job = {'phase':'running'}
        with self.assertRaisesRegex(f.Failure, 'current library operation'):
            self.app.action(self.sid, route, {'device':'garage','allow_playback':True})
        self.app.library_preview_job = None
        with patch('local_player.threading.Thread', side_effect=lambda target, daemon:Mock(start=target)):
            self.assertEqual(self.app.action(self.sid, route, {'device':'garage','allow_playback':True}),
                             {'phase':'ready'})
        self.assertTrue(self.app.library_helper_verified('garage'))
        self.assertTrue(self.app.enabled)
        self.assertEqual(self.app.device, 'garage')
        self.app.api.api.call.assert_not_called()

    def test_standby_parent_batch_upload_skips_duplicates_without_starting_analysis(self):
        from io import BytesIO
        for device in ('garage','lounge'):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', device=device))
        garage = self.app.linked_player('garage')
        self.app.set_meta('local_library_verified', {'garage':['garage.example','audio',22]})
        self.app.set_library_role('garage', 'parent')
        self.app.device = 'lounge'
        self.app.enabled = True
        self.app.api.api.call.return_value = {'is_playing':True, 'device':{'id':'lounge'}}
        garage.call = Mock(return_value={'state':'stop'})
        garage.library_inventory = Mock(return_value={'files':{'old.mp3':{'size':3,'sha256':'a'*64}},'free_bytes':1000})
        route = '/api/host/local-library-verify'
        applied = []

        def save(payload):
            self.assertTrue(self.app.library_writes_running('garage'))
            self.assertFalse(self.app.library_writes_running('lounge'))
            header = json.loads(payload.readline())
            applied.append((next(iter(header['incoming'])), payload.read()))
            return {'added':1}

        garage.apply_library_changes = save
        with patch('local_player.threading.Thread', side_effect=lambda target, daemon:Mock(start=target)), \
                patch.object(self.app, 'scan_local', return_value={'count':3}) as scan:
            self.assertEqual(self.app.action(self.sid, route, {'device':'garage'})['phase'], 'ready')
            job = self.app.parent_library_upload('garage',
                    [('old.mp3',0,3),('new.mp3',3,3),('last.mp3',6,4)], BytesIO(b'oldnewlast'))
        self.assertEqual(applied, [('new.mp3',b'new'),('last.mp3',b'last')])
        self.assertIn('already exists', job['results'][0]['error'])
        self.assertTrue(job['remind_analysis'])
        scan.assert_called_once_with(garage, start_analysis=False)
        self.assertTrue(self.app.enabled)
        self.assertEqual(self.app.device, 'lounge')

    def test_parent_overview_sorts_and_labels_by_host_only_filename(self):
        import hashlib
        self.app.action(self.sid, '/api/host/local-config',
                        dict(enabled=True, host='garage.example', user='audio', device='garage'))
        self.app.set_meta('local_library_verified', {'garage':['garage.example','audio',22]})
        self.app.set_library_role('garage', 'parent')
        filenames = ['Z.mp3','a.mp3']
        for filename in filenames:
            uri = 'local:'+hashlib.sha256(filename.encode()).hexdigest()
            self.app.db.execute('INSERT INTO local_tracks VALUES(?,?)',
                                (uri,json.dumps({'uri':uri,'name':'Demo','artists':'Artist'})))
        self.app.save_library_filenames('garage', {'files':dict.fromkeys(filenames)})
        data = self.app.action(self.sid, '/api/host/local-library-overview', {'device':'garage'})
        self.assertEqual([row['filename'] for row in data['tracks']], ['a.mp3','Z.mp3'])
        self.assertTrue(all('filename' not in json.loads(row['metadata']) for row in self.app.indexed_tracks('garage')))

    def test_saved_index_can_fill_missing_filenames_without_scan_or_space_probe(self):
        self.app.action(self.sid, '/api/host/local-config',
                        dict(enabled=True, host='garage.example', user='audio', device='garage'))
        self.app.set_meta('local_library_verified', {'garage':['garage.example','audio',22]})
        self.app.set_library_role('garage', 'parent')
        garage = self.app.linked_player('garage')
        uri = 'local:'+'a'*64
        self.app.db.execute('INSERT INTO local_tracks VALUES(?,?)', (uri,json.dumps({'uri':uri,'name':'Demo'})))
        self.app.db.commit()
        garage.call = Mock(return_value={'filenames':{uri:'Demo.mp3'}})
        route = '/api/host/local-library-overview'
        with patch('local_player.threading.Thread', side_effect=lambda target, daemon:Mock(start=target)):
            previously_saved = self.app.action(self.sid, route, {'device':'garage','resolve_filenames':True})
        self.assertIsNone(previously_saved['tracks'][0]['filename'])
        self.assertEqual(self.app.action(self.sid, route, {'device':'garage'})['tracks'][0]['filename'],'Demo.mp3')
        garage.call.assert_called_once_with('library')

    def test_scan_warning_names_the_library_player_and_host_control(self):
        for device in ('garage', 'lounge'):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', device=device))
        self.app.set_meta('player_names', {'garage':'Unicorn Garage', 'lounge':'Unicorn Lounge'})
        self.app.device = 'garage'
        query = {'source':['local'], 'player':['lounge']}
        warning = self.app.mixed_search(query, host=True)['warning']
        self.assertIn('select Unicorn Lounge', warning)
        self.assertIn('Under Volume controls, expand Local library scan & loudness matching', warning)
        self.assertIn('choose Scan library changes', warning)
        warning = self.app.mixed_search(dict(query, player=['garage']))['warning']
        self.assertIn('Ask the host', warning)

    def test_rejects_shell_arguments(self):
        for host in ['-oProxyCommand=bad', 'host;bad', 'host\nbad']:
            with self.assertRaises(f.Failure):
                self.app.action(self.sid, '/api/host/local-config', dict(enabled=True, host=host,user='audio',device='speaker'))

    def test_scan_does_not_play_or_call_spotify(self):
        self.app.local_config['enabled'] = True
        song = dict(uri='local:'+'a'*64,name='Test', artists='Artist',album='',year='')
        self.app.local.call = Mock()
        self.app.local.call.side_effect = [{'job':'1'}, {'updating':False,'agent_version':6}, {'items':[song]}, {'started':True}]
        self.assertEqual(self.app.scan_local(), {'count':1,'loudness':{'started':True}})
        self.assertEqual([c.args[0] for c in self.app.local.call.call_args_list], ['scan','status','library','loudness_start'])
        self.app.api.api.call.assert_not_called()
        self.assertEqual(self.app.db.execute('SELECT count(*) FROM local_tracks').fetchone()[0], 1)

    def test_old_agent_indexes_without_starting_obsolete_copy_job(self):
        self.app.local_config['enabled']=True;self.app.primary_local.call=Mock()
        self.app.local.call.side_effect=[{}, {'updating':False,'agent_version':5}, {'items':[]}]
        result=self.app.scan_local()
        self.assertIn('v0.7.0',result['loudness_error'])
        self.assertEqual([c.args[0] for c in self.app.local.call.call_args_list],['scan','status','library'])

    def test_remote_requires_dedicated_keys(self):
        with self.assertRaisesRegex(f.Failure, 'dedicated'):
            local_player.RemoteMPD(Path(self.temp.name),dict(host='player.example',user='audio')).call('status')

    def test_agent_library_has_stable_ids_and_no_paths(self):
        mpd=Mock()
        mpd.command.return_value=[('file','Artist/song.mp3'),('Title','Title'),('Artist','Artist'),('duration','123.5')]
        result=mpd_agent.execute(mpd,{'action':'library'})['items'][0]
        self.assertRegex(result['uri'],r'^local:[a-f0-9]{64}$')
        self.assertNotIn('_file',result)
        self.assertEqual(result['duration_ms'],123500)
        self.assertEqual(result['uri'],mpd_agent.execute(mpd,{'action':'library'})['items'][0]['uri'])

    def test_agent_rejects_arbitrary_actions(self):
        mpd=Mock()
        with self.assertRaises(ValueError):mpd_agent.execute(mpd,{'action':'shell'})
        mpd.command.assert_not_called()

    def test_output_volume_targets_linked_device_and_verified_sink(self):
        self.app.local_config.update(enabled=True, device='speaker')
        self.app.local.call = Mock()
        with self.assertRaises(f.Failure):
            self.app.action(self.sid, '/api/host/output-volume', {'device':'other','sink':'analog','volume':40})
        self.app.local.call.assert_not_called()
        self.app.action(self.sid, '/api/host/output-volume', {'device':'speaker','sink':'analog','volume':40})
        self.app.local.call.assert_called_once_with('output_volume_set', sink='analog', volume=40)

        def command(args):
            output = {'get-default-sink':'analog', 'get-sink-volume':'front-left: 25000 / 40% / -2 dB',
                      'get-sink-mute':'Mute: yes', 'set-sink-volume':''}
            return Mock(returncode=0, stdout=output[args[1]])

        with patch('player_health.command', side_effect=command) as pulse:
            with self.assertRaisesRegex(ValueError, 'default output changed'):
                mpd_agent.execute(None, {'action':'output_volume_set','sink':'old','volume':40})
            pulse.assert_called_once_with(['pactl','get-default-sink'])
            result = mpd_agent.execute(None, {'action':'output_volume_set','sink':'analog','volume':40})
            self.assertEqual(result, {'sink':'analog','volume':40,'muted':True})
            self.assertEqual([args[0] for args, _ in pulse.call_args_list if args[0][1].startswith('set')],
                             [['pactl','set-sink-volume','analog','40%']])

    def test_local_volume_status_distinguishes_reference_from_live_level(self):
        for device, volume in (('garage', 63), ('lounge', 45)):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', device=device, volume=volume))
        self.app.device = 'garage'
        garage, lounge = (self.app.linked_player(device) for device in ('garage','lounge'))
        lounge.config.update(normalization_enabled=True, normalized_volume=95)
        lounge.call = Mock(return_value={'state':'play','volume':'61'})
        garage.call = Mock(return_value={'state':'stop','volume':'-1'})
        route = '/api/host/local-volume-status'
        self.assertEqual(self.app.action(self.sid, route, {'device':'lounge'}),
                         {'reference':95,'mpd_volume':61,'state':'play'})
        garage.call.assert_not_called()
        self.assertEqual(self.app.action(self.sid, route, {'device':'garage'}),
                         {'fixed':63,'mpd_volume':None,'state':'stop'})
        lounge.call.assert_called_once_with('status')
        self.app.api.api.call.assert_not_called()

    def test_spotify_volume_requires_host_and_explicit_supported_device(self):
        guest, _ = self.app.session('')
        route = '/api/host/spotify-volume'
        body = {'device':'speaker','volume':0}
        with self.assertRaises(PermissionError):
            self.app.action(guest, route, body)
        self.app.api.api.call.return_value = {'devices':[{'id':'speaker','supports_volume':False}]}
        with self.assertRaises(f.Failure):
            self.app.action(self.sid, route, body)
        self.app.api.api.call.return_value = {'devices':[{'id':'speaker','supports_volume':True}]}
        self.app.action(self.sid, route, body)
        self.app.api.api.call.assert_called_with('/me/player/volume', 'PUT', None, {'device_id':'speaker','volume_percent':0})

    def test_managed_spotify_volume_restores_once_per_boot_and_targets_only_that_player(self):
        self.app.local_config.update(enabled=True, device='garage')
        self.app.set_meta('player_auto_start', {'garage':False})
        self.app.device = 'lounge'
        self.app.enabled = True
        self.app.api.api.call.return_value = {'devices':[
            {'id':'garage','supports_volume':True,'volume_percent':40},
            {'id':'lounge','supports_volume':True,'volume_percent':35}]}
        with patch('local_player.time.time', return_value=1000):
            self.app.action(self.sid, '/api/host/spotify-volume', {'device':'garage','volume':75})
        self.app.api.api.call.reset_mock()
        with patch('local_player.time.time', return_value=1050):
            self.app.handle_player_boot('garage', {'boot_id':'a'*36, 'uptime':100})
        self.app.api.api.call.assert_not_called()
        with patch('local_player.time.time', return_value=1200):
            snapshot = {'boot_id':'b'*36, 'uptime':20}
            self.app.handle_player_boot('garage', snapshot)
            self.assertEqual(self.app.meta('player_spotify_volume_boot', {}), {})
            self.app.api.api.call.assert_called_with('/me/player/volume', 'PUT', None,
                                                   {'device_id':'garage','volume_percent':75})
            self.app.handle_player_boot('garage', snapshot)
            self.assertEqual(self.app.api.api.call.call_count, 4)
            self.app.api.api.call.return_value['devices'][0]['volume_percent'] = 75
            self.app.handle_player_boot('garage', snapshot)
            self.app.api.api.call.return_value['devices'][0]['volume_percent'] = 40
            self.app.handle_player_boot('garage', snapshot)
        self.assertEqual(self.app.meta('player_spotify_volume_boot'), {'garage':'b'*36})
        self.assertEqual(self.app.api.api.call.call_count, 5)
        self.assertTrue(self.app.enabled)
        self.assertEqual(self.app.device, 'lounge')

    def test_session_soloist_expiry_warning_is_host_only_and_configurable(self):
        self.app.device = 'speaker'
        self.app.local_config.update(enabled=True, device='speaker')
        self.app.local.call = Mock()
        expires = local_player.time.time() + 12 * 86400
        self.app.local.call.return_value = {'installed':{'expires_at':expires}}
        with patch('local_player.threading.Thread') as thread:
            self.app.check_soloist_on_session_start()
            self.assertIsNone(self.app.room_state(self.sid)['soloist_expiry_warning'])
            thread.call_args.kwargs['target']()
        self.app.collect_soloist_session_status()
        self.assertEqual(self.app.room_state(self.sid)['soloist_expiry_warning'], expires)
        guest, _ = self.app.session('')
        self.assertIsNone(self.app.room_state(guest)['soloist_expiry_warning'])
        self.app.action(self.sid, '/api/host/soloist-update',
                        {'action':'schedule','enabled':False,'hour':3,'warn_days':7})
        self.assertIsNone(self.app.room_state(self.sid)['soloist_expiry_warning'])

    def test_soloist_recovery_retries_once_and_verifies_same_device(self):
        self.app.device = 'garage'
        self.app.local_config.update(enabled=True, device='garage')
        provider = self.app.local
        provider.call = Mock(return_value={'restarted':True})
        boot_id = 'a'*36
        self.app.soloist_recovery_boots['garage'] = (provider, {'boot_id':boot_id,'uptime':90})
        listing = {'devices':[{'id':'other'}]}
        self.app.api.api.call.side_effect = lambda path, *args: listing if path.endswith('/devices') else {}
        with patch.object(self.app, 'linked_player_recently_reachable', return_value=True), \
                patch('local_player.threading.Thread', side_effect=lambda target, daemon:Mock(start=target)), \
                patch('local_player.time.monotonic', return_value=100) as clock:
            self.app.check_soloist_recovery()
            provider.call.assert_not_called()
            clock.return_value = 125
            self.app.check_soloist_recovery()
            provider.call.assert_called_once_with('soloist_recover', boot_id=boot_id)
            clock.return_value = 150
            self.app.check_soloist_recovery()
            self.assertEqual(self.app.soloist_recovery_status()['garage'], 'verifying')
            clock.return_value = 225
            self.app.check_soloist_recovery()
            provider.call.assert_called_once()
            self.assertEqual(self.app.soloist_recovery_status()['garage'], 'missing')
            listing['devices'].append({'id':'garage'})
            clock.return_value = 250
            self.app.check_soloist_recovery()
        self.assertEqual(self.app.soloist_recovery_status()['garage'], 'available')
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.app.device, 'garage')

    def test_soloist_schedule_updates_idle_settings_player_while_other_player_plays(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        self.app.device = 'garage'
        self.app.enabled = True
        self.app.local_config.update(enabled=True, device='garage')
        garage = self.app.local
        garage.call = Mock()
        self.app.action(self.sid, '/api/host/local-config',
                        dict(enabled=True, host='lounge.example', user='audio', device='lounge'))
        lounge = self.app.linked_player('lounge')
        lounge.call = Mock(side_effect=[{'staged':{'version':'next'}}, {'state':'stop'}, {'installed':{'version':'next'}}])
        devices = [{'id':'garage'}, {'id':'lounge'}]
        self.app.api.api.call.side_effect = lambda path, *args: (
            {'is_playing':True, 'device':{'id':'garage'}} if path == '/me/player' else {'devices':devices})
        route = '/api/host/soloist-update'
        hour = datetime.now(ZoneInfo(self.app.room['timezone'])).hour
        self.app.action(self.sid, route, {'action':'schedule','hour':hour,'warn_days':14})
        for device in ('garage','lounge'):
            self.app.action(self.sid, route, {'action':'opt-in','device':device,'enabled':True})
        self.app.scheduled_soloist_update()
        self.app.scheduled_soloist_update()

        self.assertEqual([call.args[0] for call in lounge.call.call_args_list],
                         ['soloist_update_status','status','soloist_update_apply'])
        garage.call.assert_not_called()
        self.assertEqual(self.app.device, 'garage')
        self.assertTrue(self.app.enabled)

    def test_soloist_update_rejects_active_playback_before_remote_apply(self):
        self.app.local_config.update(enabled=True, device='speaker')
        self.app.device = 'speaker'
        self.app.local.call = Mock()
        self.app.api.api.call.return_value = {'is_playing':True}
        route = '/api/host/soloist-update'
        with self.assertRaisesRegex(f.Failure, 'Spotify is playing'):
            self.app.action(self.sid, route, {'action':'apply'})
        self.app.local.call.assert_not_called()
        mpd = Mock()
        mpd.command.return_value = [('state','play')]
        with patch('soloist_update.run') as update:
            with self.assertRaisesRegex(ValueError, 'Local playback is active'):
                mpd_agent.execute(mpd, {'action':'soloist_update_apply'})
            update.assert_not_called()

    def test_power_on_starts_only_linked_player_once_and_respects_off(self):
        self.app.local_config.update(enabled=True, device='speaker')
        self.app.api.api.call.side_effect = lambda path, *_: (
            {'devices':[{'id':'speaker'}]} if path.endswith('/devices') else {'is_playing':False}
        )
        self.app.local.call = Mock()
        status = {'state':'stop'}
        self.app.local.call.side_effect = [f.Failure('Connection refused'), status]
        first = {'boot_id':'a'*36,'uptime':30}
        self.app.set_meta('shutdown_progress', {'speaker':{
            'phase':'offline', 'accepted_at':local_player.time.time()-60, 'boot_id':'z'*36}})
        with patch.object(self.app, 'start_session') as start:
            self.app.handle_player_boot('speaker', first)
            start.assert_not_called()
            self.assertFalse(self.app.meta('boot_start_status')['speaker']['consumed'])
            self.assertNotIn('speaker', self.app.meta('shutdown_progress'))
            self.app.handle_player_boot('speaker', first)
            self.app.handle_player_boot('speaker', first)
            start.assert_called_once_with('speaker', True, local_status=status)
            self.app.set_meta('player_auto_start', {'speaker':False})
            self.app.handle_player_boot('speaker', {'boot_id':'b'*36,'uptime':60})
            self.assertEqual(start.call_count, 1)
            self.app.set_meta('player_auto_start', {'speaker':True})
            self.app.enabled, self.app.device = True, 'other'
            self.app.handle_player_boot('speaker', {'boot_id':'c'*36,'uptime':60})
            self.assertEqual(start.call_count, 1)
            self.assertIn('Another player', self.app.meta('boot_start_status')['speaker']['message'])

    def test_power_on_with_saved_gathering_uses_existing_start_flow(self):
        self.app.action(self.sid, '/api/host/gathering-profile', {'name': 'Girls Night', 'rules': {'theme': 'Dance'}})
        self.app.local_config.update(enabled=True, device='speaker')
        self.app.api.api.call.side_effect = lambda path, *_: (
            {'devices': [{'id': 'speaker'}]} if path.endswith('/devices') else {'is_playing': False}
        )
        self.app.local.call = Mock()
        status = {'state': 'stop'}
        self.app.local.call.return_value = status
        with patch.object(self.app, 'start_session') as start:
            self.app.handle_player_boot('speaker', {'boot_id': 'a'*36, 'uptime': 30})
            start.assert_called_once_with('speaker', True, local_status=status)
        self.assertFalse(self.app.gathering_rules()['theme'])
        self.assertEqual(self.app.meta('gathering'), 1)

    def test_end_session_archives_only_after_linked_board_acknowledges(self):
        self.app.device = 'speaker'
        self.app.local_config.update(enabled=True, device='speaker')
        self.app.db.execute("INSERT INTO songs(guest,uri,metadata,created,state) VALUES('guest','test','{}',0,'waiting')")
        self.app.db.commit()
        self.app.local.call = Mock()
        route = '/api/host/end-session'
        with self.assertRaises(f.Failure):
            self.app.action(self.sid, route, {'device':'other','confirm':True})
        self.app.local.call.assert_not_called()
        self.app.local.call.side_effect = [{'agent_version': 10, 'state':'stop'}, {}]
        with self.assertRaises(f.Failure):
            self.app.action(self.sid, route, {'device':'speaker','confirm':True})
        self.assertEqual(self.app.db.execute('SELECT state FROM songs').fetchone()[0], 'waiting')
        self.app.local.call.side_effect = [{'agent_version': 10, 'state':'pause'}, {}, {'state':'stop'}, {'shutdown_accepted':True}]
        self.app.action(self.sid, route, {'device':'speaker','confirm':True})
        self.assertEqual(self.app.db.execute('SELECT state FROM songs').fetchone()[0], 'removed')
        self.assertEqual(self.app.meta('gathering'), 2)
        self.assertFalse(self.app.enabled)

    def test_standby_shutdown_checks_ownership_and_stops_only_target(self):
        self.app.device = 'garage'
        self.app.enabled = True
        route = '/api/host/shutdown-standby'
        for device in ('garage', 'lounge'):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', port=22, device=device, volume=50))
        garage = self.app.linked_player('garage')
        garage.call = Mock()
        lounge = self.app.linked_player('lounge')
        lounge.call = Mock()
        with self.assertRaisesRegex(f.Failure, 'Use End Session'):
            self.app.action(self.sid, route, {'device':'garage', 'confirm':True})
        garage.call.assert_not_called()
        self.app.api.api.call.side_effect = [
            {'devices':[{'id':'lounge'}]}, {'device':{'id':'garage'}},
            {'devices':[{'id':'lounge'}]}, {'device':{'id':'garage'}}]
        lounge.call.side_effect = [{'agent_version':10,'state':'pause'}, {}, {'state':'pause'},
                                   {'agent_version':10,'state':'pause'}, {}, {'state':'stop'}, {'shutdown_accepted':True}]
        body = {'device':'lounge', 'confirm':True}
        with self.assertRaisesRegex(f.Failure, 'did not confirm'):
            self.app.action(self.sid, route, body)
        self.assertEqual([call.args[0] for call in lounge.call.call_args_list], ['status','stop','status'])
        gathering = self.app.meta('gathering')
        self.app.action(self.sid, route, body)
        self.assertEqual([call.args[0] for call in lounge.call.call_args_list][-4:], ['status','stop','status','power_off'])
        self.assertTrue(self.app.enabled)
        self.assertEqual(self.app.device, 'garage')
        self.assertEqual(self.app.meta('gathering'), gathering)
        garage.call.assert_not_called()

    def test_shutdown_notice_lifetime_and_dismissal(self):
        self.app.set_meta('shutdown_progress', {'garage':{'phase':'offline','accepted_at':100,'completed_at':110},
                                                 'lounge':{'phase':'unknown','accepted_at':100}})
        with patch('local_player.time.time', return_value=229):
            self.assertIn('garage', self.app.visible_shutdown_progress())
            self.app.dismiss_shutdown_notice('lounge', 99)
            self.assertIn('lounge', self.app.visible_shutdown_progress())
            self.app.dismiss_shutdown_notice('lounge', 100)
            self.assertNotIn('lounge', self.app.visible_shutdown_progress())
        with patch('local_player.time.time', return_value=230):
            self.assertNotIn('garage', self.app.visible_shutdown_progress())

    def test_session_end_notice_expires_without_removing_duplicate_protection(self):
        self.app.device = 'garage'
        with patch('local_player.time.time', return_value=100):
            result = self.app.finish_session_end('garage', {})
        with patch('local_player.time.time', return_value=219):
            self.assertEqual(self.app.room_state(self.sid)['ended_session']['device'], 'garage')
        with patch('local_player.time.time', return_value=220):
            self.assertEqual(self.app.room_state(self.sid)['ended_session'], {})
            self.assertEqual(self.app.end_session('garage'), result)
        self.assertEqual(self.app.meta('ended_session')['completed_at'], 100)
        self.app.set_meta('ended_session', {'device':'garage', 'message':'Session ended.'})
        self.assertEqual(self.app.visible_ended_session(), {})
        self.app.set_meta('ended_session', {'device':'garage', 'pause_warning':True, 'message':'Check for audio.'})
        self.assertEqual(self.app.visible_ended_session()['message'], 'Check for audio.')

    def test_managed_session_notice_uses_its_shutdown_completion_time(self):
        self.app.device = 'garage'
        with patch('local_player.time.time', return_value=100):
            self.app.finish_session_end('garage', {}, shutdown=True)
        self.assertEqual(self.app.visible_ended_session(), {})
        with patch('local_player.time.time', return_value=110):
            self.app.update_shutdown_probe('garage', {'offline':True})
            self.app.update_shutdown_probe('garage', {'offline':True})
        with patch('local_player.time.time', return_value=229):
            self.assertEqual(self.app.visible_ended_session()['device'], 'garage')
        with patch('local_player.time.time', return_value=230):
            self.assertEqual(self.app.visible_ended_session(), {})
            self.assertIn('garage', self.app.meta('shutdown_progress'))

    def test_hidden_player_restores_and_confirmed_delete_preserves_other_players(self):
        for device in ('garage','lounge'):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', device=device))
        self.app.device = 'lounge'
        prefix = '/api/host/saved-player/'
        with self.assertRaises(f.Failure):
            self.app.action(self.sid, prefix+'hide', {'device':'lounge'})
        self.app.action(self.sid, prefix+'hide', {'device':'garage'})
        self.assertIs(self.app.room_state(self.sid)['player_settings_visibility']['garage'], False)
        self.app.action(self.sid, prefix+'restore', {'device':'garage'})
        self.assertIs(self.app.room_state(self.sid)['player_settings_visibility']['garage'], True)
        self.app.set_meta('player_welcomes', {'garage':'Garage', 'lounge':'Lounge'})
        self.app.action(self.sid, prefix+'hide', {'device':'garage'})
        with self.assertRaises(f.Failure):
            self.app.action(self.sid, prefix+'delete', {'device':'garage'})
        self.app.set_meta('local_library_verified', {'garage':['garage.example','audio',22]})
        self.app.set_library_role('garage', 'parent')
        with self.assertRaises(f.Failure):
            self.app.action(self.sid, prefix+'delete', {'device':'garage', 'confirm':True})
        self.app.set_library_role('garage', 'solitary')
        self.app.action(self.sid, prefix+'delete', {'device':'garage', 'confirm':True})
        self.assertIsNone(self.app.linked_player('garage'))
        self.assertEqual(self.app.meta('player_welcomes'), {'lounge':'Lounge'})
        self.assertEqual(self.app.local.config['device'], 'lounge')
        self.assertEqual(self.app.device, 'lounge')

    def test_sync_rechecks_preview_and_keeps_unreachable_child_pending(self):
        import hashlib
        self.app.set_meta('local_library_verified', {device:[device+'.example','audio',22]
                                                   for device in ('garage','lounge','spare')})
        for device in ('garage','lounge','spare'):
            self.app.action(self.sid, '/api/host/local-config',
                            dict(enabled=True, host=device+'.example', user='audio', device=device))
            self.app.set_library_role(device, 'parent' if device == 'garage' else 'child')
        parent, child, spare = (self.app.linked_player(device) for device in ('garage','lounge','spare'))
        audio = b'new audio'
        source = {'files':{'artist/new.mp3':{'size':len(audio), 'sha256':hashlib.sha256(audio).hexdigest(),
                                            'measured':False}}, 'free_bytes':1000}
        destination = {'files':{}, 'free_bytes':1000}
        parent.library_inventory = Mock(return_value=source)
        parent.fetch_library_file = Mock(side_effect=lambda path, out:out.write(audio))
        child.library_inventory = Mock(return_value=destination)
        child.call = Mock(return_value={'state':'stop'})
        child.apply_library_changes = Mock(return_value={'added':1, 'replaced':0, 'removed':0})
        spare.library_inventory = Mock(side_effect=f.Failure('Player unreachable'))
        prefix = '/api/host/local-library-'
        with patch('local_player.threading.Thread', side_effect=lambda target, daemon:Mock(start=target)), \
                patch.object(self.app, 'scan_local', return_value={}) as scan:
            self.app.enabled = True
            self.app.action(self.sid, prefix+'preview', {'device':'garage'})
            self.assertTrue(self.app.enabled)
            child.apply_library_changes.assert_not_called()
            preview = self.app.action(self.sid, prefix+'preview-status', {'device':'garage'})
            self.assertEqual(preview['missing_measurements'], ['artist/new.mp3'])
            self.assertNotIn('connections', preview)
            confirm = {'device':'garage','preview':preview['id'],'confirm':True}
            with self.assertRaisesRegex(f.Failure, 'Stop playback'):
                self.app.action(self.sid, prefix+'sync', confirm)
            self.app.enabled = False
            with self.assertRaisesRegex(f.Failure, 'Some Children'):
                self.app.action(self.sid, prefix+'sync', confirm)
            self.app.action(self.sid, prefix+'sync', dict(confirm, allow_pending=True))
        result = self.app.action(self.sid, prefix+'preview-status', {'device':'garage'})
        self.assertEqual(result['phase'], 'finished')
        self.assertTrue(result['pending'])
        self.assertEqual(result['results'][1]['error'], 'Player unreachable')
        child.apply_library_changes.assert_called_once()
        scan.assert_called_once_with(child)

    def test_end_session_can_stop_a_linked_player_without_shutting_it_down(self):
        self.app.device = 'garage'
        self.app.enabled = True
        self.app.local_config.update(enabled=True, device='garage')
        self.app.local.call = Mock(side_effect=[{'state':'play','agent_version':10}, {}, {'state':'stop'}])
        self.app.db.execute("INSERT INTO songs(guest,uri,metadata,created,state) VALUES('guest','test','{}',0,'waiting')")
        self.app.db.commit()
        self.app.api.api.call.return_value = {'device':{'id':'lounge'}, 'is_playing':True}
        result = self.app.action(self.sid, '/api/host/end-session',
                                 {'device':'garage','confirm':True,'shutdown':False})
        self.assertFalse(result['shutdown_accepted'])
        self.assertEqual([c.args[0] for c in self.app.local.call.call_args_list], ['status','stop','status'])
        self.app.api.api.call.assert_called_once_with('/me/player', 'GET', None, None)
        self.assertFalse(self.app.enabled)
        self.assertFalse(self.app.queue(''))
        self.assertFalse(self.app.meta('shutdown_progress'))

    def test_end_session_works_for_running_and_stopped_standard_players(self):
        for running, player_state in ((True, True), (False, False)):
            with self.subTest(running=running):
                self.app.device = 'speaker'
                self.app.enabled = running
                self.app.set_meta('ended_session', {})
                self.app.set_meta('active_gathering_profile', {'name':'Girls Night'})
                self.app.set_meta('background_override', {'uri':'spotify:playlist:'+'p'*22})
                self.app.db.execute("INSERT INTO songs(guest,uri,metadata,created,state) VALUES('guest','test','{}',0,'uncertain')")
                self.app.db.commit()
                gathering = self.app.meta('gathering')
                current = {'device': {'id':'speaker'}, 'is_playing':player_state}
                paused = dict(current, is_playing=False)
                with patch.object(self.app.api, 'call', side_effect=[current, {}, paused] if running else [current]) as call:
                    result = self.app.action(self.sid, '/api/host/end-session',
                                             {'device':'speaker','confirm':True,'gathering':gathering})
                if running:
                    call.assert_any_call('/me/player/pause', 'PUT', params={'device_id':'speaker'})
                else:
                    call.assert_called_once_with('/me/player')
                self.assertEqual(result, {'shutdown_accepted':False,'message':'Session ended.','pause_warning':False})
                self.assertFalse(self.app.enabled)
                self.assertEqual(self.app.meta('gathering'), gathering+1)
                self.assertFalse(self.app.meta('active_gathering_profile'))
                self.assertFalse(self.app.meta('background_override'))
                self.assertFalse(self.app.meta('shutdown_progress'))
                self.assertFalse(self.app.queue(''))

    def test_end_session_leaves_other_device_alone_and_cleans_up_failed_pause(self):
        self.app.device = 'speaker'
        with patch.object(self.app.api, 'call', return_value={'device':{'id':'other'},'is_playing':True}) as call:
            self.app.action(self.sid, '/api/host/end-session', {'device':'speaker','confirm':True})
        call.assert_called_once_with('/me/player')
        self.app.set_meta('ended_session', {})
        self.app.startup_pending = {'device':'speaker'}
        self.app.spotify_request_verification = {'deadline': 0}
        self.app.local_config.update(enabled=True, device='speaker')
        self.app.local.call = Mock()
        self.app.local.call.return_value = {'agent_version':9}
        with patch.object(self.app.api, 'call', side_effect=f.Failure('Unavailable')):
            result = self.app.action(self.sid, '/api/host/end-session', {'device':'speaker','confirm':True})
        self.app.local.call.assert_called_once_with('status')
        self.assertTrue(result['pause_warning'])
        self.assertFalse(result['shutdown_accepted'])
        self.assertIsNone(self.app.startup_pending)
        self.assertIsNone(self.app.spotify_request_verification)
        self.assertFalse(self.app.enabled)
        self.assertEqual(self.app.meta('ended_session')['message'], result['message'])

    def test_shutdown_offline_requires_consecutive_probe_failures(self):
        self.app.set_meta('shutdown_progress', {'speaker':{'phase':'waiting','accepted_at':0,'failures':0}})
        with patch('local_player.time.time', return_value=8):
            self.app.update_shutdown_probe('speaker', {'offline':True})
            self.assertEqual(self.app.meta('shutdown_progress')['speaker']['phase'], 'waiting')
            self.app.update_shutdown_probe('speaker', {'boot_id':'present'})
            self.app.update_shutdown_probe('speaker', {'offline':True})
            self.assertEqual(self.app.meta('shutdown_progress')['speaker']['phase'], 'waiting')
            self.app.update_shutdown_probe('speaker', {'offline':True})
            result = self.app.meta('shutdown_progress')['speaker']
            self.assertEqual(result['phase'], 'offline')
            self.assertIn('Confirm it has finished', result['message'])

    def test_power_off_uses_only_fixed_graceful_shutdown_command(self):
        with patch('mpd_agent.subprocess.run', return_value=Mock(returncode=0)) as run:
            self.assertTrue(mpd_agent.execute(None, {'action':'power_off','command':'ignored'})['shutdown_accepted'])
            run.assert_called_once_with(['/usr/bin/sudo','-n','/usr/bin/systemd-run','--on-active=5s',
                '--unit=unicorntunes-poweroff','/usr/bin/systemctl','poweroff','--no-wall'],capture_output=True,timeout=5)

    def test_protocol_quotes_filename_and_rejects_newlines(self):
        mpd=mpd_agent.MPD();mpd.file=io.BytesIO()
        # Validate before any command reaches the socket.
        with self.assertRaises(ValueError):mpd.command('addid','file\nstop')
        self.assertEqual(mpd.file.getvalue(),b'')

    def test_announcement_cache_is_private_to_the_player_session(self):
        import hashlib
        from library_agent import inventory
        audio = b'ID3test'
        digest = hashlib.sha256(audio).hexdigest()
        session = 'b'*24
        uri = '__unicorntunes_announcements/' + session + '/' + digest + '.mp3'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mpd = Mock()
            indexed = False
            def command(name, *args):
                nonlocal indexed
                if name == 'update' and args == ('__unicorntunes_announcements',):
                    indexed = True
                if name in ('find', 'listallinfo'):
                    return [('file',uri)] if indexed and (root / uri).exists() else []
                if name == 'status':
                    return [('state','stop')]
                return []
            mpd.command.side_effect = command
            request = {'action':'announcement_stage', 'session':session, 'id':digest,'size':len(audio)}
            with patch('local_loudness.paths', return_value=(root,root/'state')):
                self.assertTrue(mpd_agent.execute(mpd, request, io.BytesIO(audio))['ready'])
                self.assertEqual((root / uri).read_bytes(), audio)
                self.assertEqual(mpd_agent.library(mpd), [])
                self.assertEqual(inventory(root, root/'state')['files'], {})
                mpd_agent.execute(mpd, {'action':'announcement_cleanup', 'session':session})
                self.assertFalse((root / uri).exists())
