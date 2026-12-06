"""Run saved gathering actions on the active session player."""
from datetime import datetime
import time
from zoneinfo import ZoneInfo

import foxtunes as f
from room import validated_guest_controls


ANNOUNCEMENTS = {'upload_announcement', 'reuse_announcement', 'speak_announcement'}
TERMINAL = {'done', 'skipped', 'failed'}


class GatheringTimeline:
    timeline_boundary = None
    timeline_spotify = None
    timeline_group = None

    def timeline_entries(self):
        timeline = self.meta('active_gathering_profile', {}).get('timeline', {})
        return timeline.get('entries', []) if timeline.get('enabled') else []

    def timeline_run(self):
        gathering = self.meta('gathering')
        run = self.meta('timeline_run', {})
        return run if run.get('gathering') == gathering else {'gathering': gathering, 'results': {}}

    def timeline_result(self, index, status, message=''):
        run = self.timeline_run()
        run['results'][str(index)] = {'status':status, 'message':message}
        self.set_meta('timeline_run', run)

    def timeline_state(self):
        entries = self.timeline_entries()
        if not entries:
            return {}
        run = self.timeline_run()
        return {**run, 'active':self.enabled and not self.startup_pending, 'timezone':self.room['timezone']}

    def set_guest_intake(self, accepting):
        f.private_write(self.data / 'settings.json', {'device':self.device, 'accepting':accepting})
        self.accepting = accepting
        if self.startup_pending:
            self.startup_pending['accepting'] = accepting

    def set_live_guest_controls(self, controls):
        if not self.meta('active_gathering_profile'):
            raise f.Failure('Start a gathering profile before changing its live controls.')
        self.set_meta('live_guest_controls', {'gathering':self.meta('gathering'),
                                             'controls':validated_guest_controls(controls)})

    def reset_timeline_runtime(self):
        self.timeline_boundary = None
        self.timeline_spotify = None
        self.timeline_group = None

    def record_timeline_pause(self, paused):
        run = self.timeline_run()
        run['paused'] = paused
        self.set_meta('timeline_run', run)

    def timeline_paused(self):
        return self.timeline_run().get('paused')

    def timeline_media_active(self):
        return bool(self.timeline_spotify or (self.announcement_session and self.announcement_session.active))

    def timeline_source(self):
        if self.local_active:
            status = self.owned_local_status(allow_stopped_without_item=True)
            return dict(source='local', device=self.device, uri=status.get('uri'),
                        song_id=status.get('song_id'), playing=status.get('state')=='play',
                        progress=status.get('progress_ms',0), duration=status.get('duration_ms',0))
        status = self.api.call('/me/player')
        item = status.get('item') or {}
        return dict(source='spotify', device=(status.get('device') or {}).get('id'), uri=item.get('uri'),
                    playing=status.get('is_playing'), progress=status.get('progress_ms') or 0,
                    duration=item.get('duration_ms') or 0)

    def timeline_playback_control(self, resume):
        paused = self.timeline_paused()
        if resume and not paused:
            raise f.Failure('There is no Timeline-paused track to resume.')
        if paused and paused.get('restore') and resume:
            source = self.timeline_source()
            if (source['device'] != self.device or paused['device'] != self.device
                    or source['playing'] is not False or source['uri'] != paused['expected_uri']):
                raise f.Failure('Spotify changed players or resumed. Automatic restoration was skipped.')
            if self.local_bound() and self.local.call('status').get('state') != 'stop':
                raise f.Failure('MPD is active. Spotify was not resumed.')
            self.api.call('/me/player/play','PUT',{'uris':[paused['uri']], 'position_ms':paused['progress']},
                          {'device_id':self.device})
            for _ in range(4):
                observed = self.timeline_source()
                if observed['device'] != self.device:
                    raise f.Failure('Spotify moved during restoration.')
                if observed['uri'] == paused['uri'] and observed['playing']:
                    break
                time.sleep(.25)
            else:
                raise f.Failure('Spotify did not confirm the previous track resumed.')
            self.record_timeline_pause(None)
            self.request_playback_refresh()
            return
        current = self.timeline_source()
        if current['device'] != self.device or not current['uri']:
            raise f.Failure('The session player has no confirmed track.')
        if paused and any(paused.get(key) != current.get(key) for key in ('device','uri','source','song_id')):
            if resume:
                raise f.Failure('The paused track or player changed. Resume it manually.')
        if resume and current['source']=='local':
            spotify = self.api.call('/me/player')
            if spotify.get('is_playing') or (spotify.get('device') or {}).get('id') not in (None,self.device):
                raise f.Failure('Spotify is active or has moved. MPD was not resumed.')
        if resume and current['source']=='spotify' and self.local_bound() and self.local.call('status').get('state') != 'stop':
            raise f.Failure('MPD is active. Spotify was not resumed.')
        if not resume:
            self.record_timeline_pause(current)
        if current['playing'] is not resume:
            if current['source']=='local':
                self.local.call('resume' if resume else 'pause')
            else:
                self.api.call('/me/player/play' if resume else '/me/player/pause','PUT',params={'device_id':self.device})
            for _ in range(4):
                observed = self.timeline_source()
                if any(observed.get(key) != current.get(key) for key in ('device','uri','source','song_id')):
                    raise f.Failure('The track or player changed while confirming playback.')
                if observed['playing'] is resume:
                    break
                time.sleep(.25)
            else:
                raise f.Failure('The player did not confirm the playback change.')
        if resume:
            self.record_timeline_pause(None)
        self.request_playback_refresh()

    def finish_timeline_media(self, index, failure=''):
        if index is not None:
            self.timeline_result(index, 'failed' if failure else 'done', failure)

    def start_designated_spotify(self, index, uri, keep_paused):
        if self.local_active or (self.local_bound() and self.local.call('status').get('state') != 'stop'):
            raise f.Failure('Wait for local playback to finish before starting a Spotify cue.')
        before = self.timeline_source()
        if before['device'] != self.device:
            raise f.Failure('Spotify is on another player.')
        cue = {'device':self.device, 'index':index, 'uri':uri, 'before':before, 'seen':False,
               'last_progress':0, 'duration':0, 'keep_paused':keep_paused, 'deadline':time.monotonic()+15}
        self.timeline_spotify = cue
        try:
            self.api.call('/me/player/play','PUT',{'uris':[uri]}, {'device_id':self.device})
        except f.Failure as error:
            self.timeline_spotify = None
            raise f.Failure('Spotify cue start was not confirmed. Check playback before retrying.') from error

    def poll_designated_spotify(self):
        cue = self.timeline_spotify
        try:
            current = self.timeline_source()
            if current['device'] != cue['device'] or self.device != cue['device']:
                raise f.Failure('Spotify moved. The previous track was not restored.')
            if cue.get('restoring'):
                if current['uri'] == cue['before']['uri'] and current['playing']:
                    self.finish_timeline_media(cue['index'])
                    self.timeline_spotify = None
                elif time.monotonic() >= cue['deadline']:
                    raise f.Failure('Spotify did not confirm it restored the previous track.')
                return
            if (not cue['seen'] and current['uri'] == cue['uri'] and cue['before']['playing']
                    and cue['before']['uri'] == cue['uri'] and current['progress'] >= cue['before']['progress'] + 2500):
                raise f.Failure('Spotify did not confirm it restarted the designated track.')
            if current['uri'] == cue['uri'] and current['playing'] and (
                not cue['seen'] or current['progress'] >= cue['last_progress']-1500
            ):
                if not cue['seen']:
                    cue['deadline'] = time.monotonic()+max(30, current['duration']/1000+20)
                cue['seen'] = True
                cue['last_progress'] = current['progress']
                cue['duration'] = current['duration']
                if time.monotonic() < cue['deadline']:
                    return
            if not cue['seen']:
                if time.monotonic() < cue['deadline']:
                    return
                raise f.Failure('Spotify did not confirm cue playback.')
            before = cue['before']
            if cue['duration'] and cue['duration'] - cue['last_progress'] > 12000:
                raise f.Failure('Spotify playback changed before the cue was near its end.')
            if (not current['duration'] and current['uri'] == cue['uri'] and current['playing']) or (
                current['uri'] == cue['uri'] and current['playing'] and
                current['progress'] >= cue['last_progress']-1500
            ):
                raise f.Failure('Spotify did not confirm the cue finished.')
            if cue['keep_paused'] or not before['playing']:
                if current['playing']:
                    self.api.call('/me/player/pause','PUT',params={'device_id':self.device})
                if before['uri']:
                    self.record_timeline_pause(dict(before, restore=True, expected_uri=current['uri']))
            elif before['uri']:
                self.api.call('/me/player/play','PUT',{'uris':[before['uri']], 'position_ms':before['progress']},
                              {'device_id':self.device})
                cue.update(restoring=True, deadline=time.monotonic()+12)
                return
            self.finish_timeline_media(cue['index'])
        except f.Failure as error:
            self.finish_timeline_media(cue['index'], str(error))
        self.timeline_spotify = None
        self.request_playback_refresh()

    def execute_timeline_entry(self, index, entry, *, keep_paused=False):
        self.timeline_result(index, 'running')
        action = entry['action']
        try:
            if action in ('open_requests','close_requests'):
                self.set_guest_intake(action == 'open_requests')
            elif action == 'guest_visibility':
                self.set_live_guest_controls(entry['guest_controls'])
            elif action in ('pause_playback','resume_playback'):
                if action == 'resume_playback' or not self.timeline_paused():
                    self.timeline_playback_control(action == 'resume_playback')
            elif action in ANNOUNCEMENTS or action == 'play_track':
                uri = entry.get('track_uri','')
                if uri.startswith('spotify:track:'):
                    self.start_designated_spotify(index, uri, keep_paused)
                    return
                result = self.start_announcement({'index':index,'device':self.device,'gathering':self.meta('gathering')},
                    local_uri=uri or None, keep_paused=keep_paused, timeline_index=index)
                if self.timeline_media_active():
                    return
                self.timeline_result(index, 'skipped', result.get('reason', result['notice']))
                return
        except f.Failure as error:
            self.timeline_result(index, 'failed', str(error))
            return
        self.timeline_result(index, 'done')

    def timeline_boundary_ready(self, index):
        current = self.timeline_source()
        if current['device'] not in (None,self.device):
            raise f.Failure('Playback moved to another player.')
        previous = self.timeline_boundary
        self.timeline_boundary = (index,current)
        if not current['playing'] or self.timeline_paused():
            return True
        if previous and previous[0] == index:
            last = previous[1]
            return (current['uri'] != last['uri'] or current.get('song_id') != last.get('song_id')
                    or (current['progress']+1500 < last['progress']
                        and last['duration'] and last['duration']-last['progress'] < 10000))
        return False

    def poll_timeline(self, now=None):
        if self.timeline_spotify:
            self.poll_designated_spotify()
            return
        if not self.enabled or self.startup_pending or self.timeline_media_active():
            return
        entries = self.timeline_entries()
        timed = sorted((entry['time'], index, entry) for index,entry in enumerate(entries) if entry['time'])
        if not timed:
            return
        zone = ZoneInfo(self.room['timezone'])
        at = datetime.fromtimestamp(time.time() if now is None else now, zone)
        origin = datetime.fromtimestamp(self.meta('gathering_started'), zone)
        results = self.timeline_run()['results']
        for position,(label,index,entry) in enumerate(timed):
            result = results.get(str(index), {})
            if result.get('status') in TERMINAL:
                continue
            if result.get('status') == 'running':
                self.timeline_result(index, 'skipped', 'Interrupted before completion could be verified.')
                continue
            hour, minute = map(int, label.split(':'))
            scheduled = origin.replace(hour=hour,minute=minute,second=0,microsecond=0)
            delay = at.timestamp()-scheduled.timestamp()
            if delay < 0:
                break
            group_started = self.timeline_group == (self.meta('gathering'),label)
            waiting = self.timeline_boundary and self.timeline_boundary[0] == index
            if scheduled < origin.replace(second=0,microsecond=0) or (delay >= 60 and not group_started and not waiting):
                self.timeline_result(index, 'skipped', 'Scheduled time passed before this action could run.')
                continue
            if entry.get('timing') == 'after_track':
                try:
                    if not self.timeline_boundary_ready(index):
                        return
                except f.Failure as error:
                    self.timeline_result(index, 'failed', str(error))
                    self.timeline_boundary = None
                    return
            self.timeline_boundary = None
            self.timeline_group = (self.meta('gathering'),label)
            following = timed[position+1] if position+1 < len(timed) else None
            hold = bool(following and following[0] == label and following[2]['action'] == 'pause_playback'
                        and following[2].get('timing') != 'after_track')
            self.execute_timeline_entry(index,entry,keep_paused=hold)
            return

    def run_manual_timeline_entry(self, body):
        index = body.get('index')
        entries = self.timeline_entries()
        if (body.get('gathering') != self.meta('gathering') or body.get('device') != self.device or not self.enabled
                or self.startup_pending or self.timeline_media_active() or type(index) is not int
                or not 0 <= index < len(entries) or entries[index]['time']
                or str(index) in self.timeline_run()['results']):
            raise f.Failure('Choose an unrun manual action in the active gathering.')
        self.execute_timeline_entry(index, entries[index])
        return {'ok':True}
