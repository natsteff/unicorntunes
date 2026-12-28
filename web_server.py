#!/usr/bin/env python3
"""Local/LAN UnicornTunes browser feasibility prototype."""
import argparse
import base64
import hashlib
from html import escape
from collections import defaultdict, deque
from http.cookies import SimpleCookie
import http.server
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit, urlencode

import foxtunes as f
import announcement_audio
from room import RoomFeatures
from local_player import LocalPlayback, RemoteMPD
from background_playback import BackgroundPlayback
from diagnostics import Diagnostics, ObservedSpotify, DiagnosticFeatures, category
from gathering_timeline import GatheringTimeline


def track(item):
    if item.get('source') == 'local':
        return dict(item)
    return {'uri': item.get('uri'), 'name': item.get('name') or 'Unknown track',
            'artists': ', '.join(a.get('name') or 'Unknown artist' for a in (item.get('artists') or [])),
            'art': next((i['url'] for i in ((item.get('album') or {}).get('images') or [])[-1:]), ''),
            'url': (item.get('external_urls') or {}).get('spotify', ''),
            'duration_ms': item.get('duration_ms') or 0,
            'album': (item.get('album') or {}).get('name', ''),
            'year': ((item.get('album') or {}).get('release_date') or '')[:4],
            'explicit': item.get('explicit'),
            'artist_names': [a.get('name') or 'Unknown artist' for a in (item.get('artists') or [])]}


def search_options(query):
    text = query.get('q', [''])[0].strip()
    if len(text) > 150:
        raise ValueError('Search text must be at most 150 characters.')
    parts = [text] if text else []
    for field in ('track', 'artist', 'album'):
        value = query.get(field, [''])[0].strip()
        if len(value) > 150 or any(c in value for c in ('"', '\\')):
            raise ValueError('Search fields must be at most 150 characters without quotes or backslashes.')
        if value:
            parts.append(field + ':"' + value + '"')
    year = query.get('year', [''])[0].strip()
    if year:
        bounds = year.split('-')
        if len(bounds) > 2 or any(len(y) != 4 or not y.isascii() or not y.isdigit() for y in bounds) or bounds[0] > bounds[-1]:
            raise ValueError('Use a year like 2005 or a range like 2000-2009.')
        parts.append('year:' + year)
    exact = query.get('exact', ['0'])[0] == '1'
    title = query.get('track', [''])[0].strip()
    if exact and not title:
        raise ValueError('Enter a song title to use exact title matching.')
    if not parts:
        raise ValueError('Enter search text or at least one search option.')
    return ' '.join(parts), title.casefold() if exact else None


class App(RoomFeatures, LocalPlayback, BackgroundPlayback, DiagnosticFeatures,
          announcement_audio.AnnouncementPlayback, GatheringTimeline):
    def __init__(self, data=f.DATA, api=None):
        self.data, self.api = data, api or f.Spotify(data)
        data.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(str(data / 'web.sqlite3'), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        os.chmod(data / 'web.sqlite3', 0o600)
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS songs(id INTEGER PRIMARY KEY, guest TEXT, uri TEXT,
            metadata TEXT, state TEXT DEFAULT 'waiting', created REAL, detail TEXT DEFAULT '');
          CREATE TABLE IF NOT EXISTS votes(song INTEGER,guest TEXT,PRIMARY KEY(song,guest));
        ''')
        self.db.execute("UPDATE songs SET state='uncertain', detail='Server restarted during handoff; host reconciliation required' WHERE state='sending'")
        self.db.commit()
        self.lock = threading.RLock()
        self.library_upload_receiving = threading.Lock()
        self.sessions, self.catalog = {}, {}
        self.limits = defaultdict(deque)
        self.now, self.error, self.updated = None, '', 0
        settings_file = data / 'settings.json'
        saved = f.load(settings_file) if settings_file.exists() else {}
        self.enabled, self.device, self.accepting = False, saved.get('device', ''), saved.get('accepting', True)
        self.reason = 'Session stopped after startup. Verify device and enable handoff.'
        self.public_url = os.environ.get('FOXTUNES_PUBLIC_URL', '').rstrip('/')
        if self.public_url:
            parsed = urlsplit(self.public_url)
            if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.path or parsed.query or parsed.fragment or parsed.username:
                raise ValueError('FOXTUNES_PUBLIC_URL must be an HTTP(S) origin without path.')
        client = os.environ.get('SPOTIFY_CLIENT_ID', '').strip()
        if client:
            if not f.re.fullmatch(r'[a-fA-F0-9]{32}', client):
                raise ValueError('Invalid SPOTIFY_CLIENT_ID.')
            existing = f.load(data / 'config.json') if (data / 'config.json').exists() else {}
            if existing.get('client_id') not in (None, client) and (data / 'tokens.json').exists():
                raise ValueError('Disconnect Spotify before changing its client ID.')
            f.private_write(data / 'config.json', {'client_id': client})
        self.background_armed, self.background_message, self.quick_poll_until = False, "", 0
        self.background_pending = None
        self.startup_pending = None
        self.startup_settle_until = 0
        self.spotify_status_retry = None
        self.background_shuffle_command = None
        self.shuffle_disable_retry = None
        self.spotify_request_verification = None
        self.verified_background_context = None
        self.last_poll, self.next_poll = 0, 0
        hostfile = data / 'web-host.json'
        if not hostfile.exists():
            f.private_write(hostfile, {'password': secrets.token_urlsafe(24)})
        self.password = f.load(hostfile)['password']
        self.room_init()
        self.idle_ready = False
        self.background_request_hold = None
        self.session_started = False
        self.local_init()
        self.diagnostics = Diagnostics()
        self.account_cache = {'status':'unverified','display_name':None,'verified_at':None}
        self.account_due, self.account_fingerprint = 0, None
        self.api = ObservedSpotify(self.api, self)
        self.last_dispatch_reason = None
        self.diagnostics.emit('server.started', snapshot=self.diagnostic_snapshot())

    def session(self, sid, create=True):
        now = time.time()
        def discard(key):
            del self.sessions[key]
            # Session rate limits must not outlive the sessions they protect.
            for bucket in list(self.limits):
                if isinstance(bucket, tuple) and key in bucket[1:]:
                    del self.limits[bucket]
        for key, value in list(self.sessions.items()):
            if value['expires'] <= now or (not value['host'] and
                    value.get('seen', now) <= now - 30 * 60):
                discard(key)
        if sid not in self.sessions:
            if not create:
                raise PermissionError('Browser session expired. Refresh the page, then try again. Host controls may require signing in again.')
            if len(self.sessions) >= 500:
                # Under pressure, reclaim inactive guests, never hosts or recently active guests.
                for key, value in list(self.sessions.items()):
                    if not value['host'] and value.get('seen', now) <= now - 5 * 60:
                        discard(key)
            if len(self.sessions) >= 500:
                raise f.Failure('Browser session capacity reached. Please try again after inactive sessions expire.')
            sid = secrets.token_urlsafe(24)
            self.sessions[sid] = {'csrf': secrets.token_urlsafe(24), 'host': False, 'expires': now + 8 * 3600}
        self.sessions[sid]['seen'] = now
        return sid, self.sessions[sid]

    def limit(self, key, count, seconds=60):
        now = time.monotonic()
        q = self.limits[key]
        while q and q[0] < now - seconds:
            q.popleft()
        if len(q) >= count:
            raise f.Failure('Please wait before trying again.')
        q.append(now)

    def request_timing_track(self):
        now = self.now or {}
        if (not self.enabled or not self.device or getattr(self, 'observed_device', None) != self.device
                or not now.get('playing') or self.local_active or self.timeline_spotify
                or not self.updated or time.time() - self.updated > 15):
            return None
        if self.db.execute("SELECT 1 FROM songs WHERE state IN ('sending','accepted','queued','uncertain','playing')").fetchone():
            return None
        return now.get('uri')

    def update_idle_state(self, state):
        """Recognize a fresh observed end, not an arbitrary pause or inactive player."""
        item = state.get('item') or {}
        actual = (state.get('device') or {}).get('id')
        previous = self.now or {}
        if state.get('is_playing') or (actual and actual != self.device):
            self.idle_ready = False
            return
        if self.idle_ready:
            if previous.get('source') != 'local' and item.get('uri') and item.get('uri') != previous.get('uri'):
                self.idle_ready = False
            return
        duration = previous.get('duration_ms') or 0
        remaining = max(0, duration - (previous.get('progress_ms') or 0))
        elapsed = time.time() - self.updated if self.updated else float('inf')
        progress = state.get('progress_ms') or 0
        ended_position = not item or progress == 0 or (duration and progress >= duration - 1000)
        owned_previous = self.db.execute("SELECT 1 FROM songs s JOIN request_attempts a ON a.song=s.id WHERE s.uri=? AND s.state='playing' AND a.confirmed=1 AND a.device=?", (previous.get('uri'), self.device)).fetchone()
        # A standalone request list can expose its original seed again after
        # the last queued track ends. Accept only a fresh observed owned end.
        same_track = not item or item.get('uri') == previous.get('uri') or bool(owned_previous and progress == 0)
        if (self.enabled and previous.get('playing') and duration and 0 <= remaining <= 15000
                and getattr(self, 'observed_device', None) == self.device and self.device
                and 0 <= elapsed <= 30 and elapsed + 1 >= remaining / 1000
                and ended_position and same_track):
            self.idle_ready = True
            self.db.execute("UPDATE songs SET state='past',detail='Observed end; ready for next request' WHERE state='playing'")
            self.db.execute("UPDATE plays SET outcome='unknown' WHERE outcome='observing'")
            self.db.commit()

    def sync_background_shuffle(self, state, enabled):
        if (state.get('device') or {}).get('id') != self.device:
            return not enabled
        observed = state.get('shuffle_state')
        sent = self.background_shuffle_command
        enabling = not enabled and sent and sent[:2] == (self.device, True)
        retry = self.shuffle_disable_retry if not enabled else None
        if retry and retry['device'] != self.device:
            retry = self.shuffle_disable_retry = None
        if retry and retry.get('device_disappeared'):
            now = time.monotonic()
            if now >= retry['deadline']:
                raise f.Failure('Spotify did not confirm the selected player had stabilized. Requests are held.')
            if now < retry.setdefault('stable_since', now) + 1:
                self.next_poll = now + 1
                return False
        if not enabling and (observed is enabled or (not enabled and observed is None and not (sent or retry))):
            if sent and sent[:2] == (self.device, enabled):
                self.diagnostics.emit('background.shuffle_confirmed', enabled=enabled)
                if enabled:
                    self.upcoming_due = 0
            self.background_shuffle_command = None
            if not enabled:
                self.shuffle_disable_retry = None
            return True
        if retry:
            if time.monotonic() >= retry['deadline']:
                raise f.Failure('Spotify did not confirm shuffle was off. Request order is on hold.')
            if observed is not True or time.monotonic() < retry['next_attempt']:
                return False
            if retry['status'] == 404:
                devices = self.api.call('/me/player/devices').get('devices', [])
                if not any(d.get('id') == self.device and not d.get('is_restricted') for d in devices):
                    return False
        key = (self.device, enabled)
        if sent and sent[:2] == key:
            if not enabled and time.monotonic()-sent[2] >= 12:
                raise f.Failure('Spotify did not confirm shuffle was off. Request order is on hold.')
            return False
        try:
            self.api.call('/me/player/shuffle', 'PUT', params={'state':'true' if enabled else 'false','device_id':self.device})
        except f.Failure as error:
            if enabled or error.status not in (404, 502, 503, 504):
                raise
            if retry:
                raise f.Failure('Spotify still could not turn shuffle off on the selected player. Check player availability and shuffle before resuming requests.',
                                status=error.status, provider_reason=error.provider_reason) from error
            now = time.monotonic()
            self.background_shuffle_command = None
            self.shuffle_disable_retry = {'device':self.device, 'next_attempt':now+2, 'deadline':now+12, 'status':error.status}
            self.diagnostics.emit('background.shuffle_rechecking', status=error.status)
            self.request_playback_refresh()
            return False
        self.background_shuffle_command = (*key, time.monotonic())
        self.diagnostics.emit('background.shuffle_requested', enabled=enabled)
        self.request_playback_refresh()
        return False

    def play_requested_spotify(self, row):
        try:
            self.api.call('/me/player/play', 'PUT', {'uris':[row['uri']]}, {'device_id':self.device})
        except f.Failure as error:
            if error.status not in (502, 503, 504) and not error.uncertain:
                raise
            attempt = self.db.execute('SELECT before_uri FROM request_attempts WHERE song=?', (row['id'],)).fetchone()
            for _ in range(3):
                try:
                    observed = self.api.call('/me/player')
                except f.Failure:
                    break
                actual = (observed.get('device') or {}).get('id')
                if actual and actual != self.device:
                    break
                if (actual == self.device and attempt and attempt['before_uri'] != row['uri'] and
                        self.confirm_attempt(observed, dict(row, state='accepted'))):
                    self.diagnostics.emit('request.play_confirmed_after_error', status=error.status)
                    return observed
                time.sleep(.5)
            raise f.Failure('Spotify did not confirm the requested track after a play error. Check the selected player and reconcile the request before retrying.',
                            uncertain=True, status=error.status) from error
        return None

    def start_idle_request(self, row):
        if row['uri'].startswith('local:'):
            return self.start_local_request(row, self.api.call('/me/player'))
        self.check_rules(row)
        self.arm_background()
        if self.local_bound() and self.local.call('status').get('state') in ('play', 'pause'):
            raise f.Failure('MPD is still active. Spotify was not started; check the local player.')
        self.commit_selection(row['id'])
        self.record_attempt(row,'direct')
        self.idle_ready = False
        try:
            # Queue insertion alone cannot start an exhausted Spotify player.
            observed = self.play_requested_spotify(row)
        except f.Failure as error:
            self.db.execute("UPDATE songs SET state='uncertain',detail=? WHERE id=?", (str(error), row['id']))
            self.db.commit()
            if error.status in (502, 503, 504):
                self.spotify_request_verification = {'id':row['id'], 'device':self.device, 'deadline':time.monotonic()+15}
                self.request_playback_refresh()
                self.reason = 'Checking whether Spotify started the requested track.'
                return
            raise
        if observed:
            self.observe_play(observed)
            self.request_playback_refresh()
        else:
            self.db.execute("UPDATE songs SET state='accepted',detail='Request start accepted; awaiting observed playback' WHERE id=?", (row['id'],))
            self.db.commit()

    def shopdesk_play_now(self, sid, device, uri, approved_limit):
        if not device or device != self.device:
            raise f.Failure('Select the playback player in Host Desk and try again.')
        if (self.soloist_recovery_running(device) or self.startup_pending or self.timeline_paused()
                or self.timeline_boundary or self.library_writes_running(device)):
            raise f.Failure('Wait for the current playback operation before starting a track.')
        if self.db.execute("SELECT 1 FROM songs WHERE state IN ('sending','accepted','queued','uncertain')").fetchone():
            raise f.Failure('Resolve the pending handoff in Host Desk before starting a track.')
        playback = self.api.call('/me/player')
        actual = (playback.get('device') or {}).get('id')
        if actual and actual != device:
            raise f.Failure('Spotify is active on a different player. Select the intended player in Host Desk.')
        devices = self.api.call('/me/player/devices').get('devices', [])
        if not any(item.get('id') == device and not item.get('is_restricted') for item in devices):
            raise f.Failure('The playback player is unavailable. Refresh players in Host Desk.')
        if self.local_active:
            if not self.local_bound():
                raise f.Failure('Check the linked local player before changing playback.')
            self.owned_local_status(allow_stopped_without_item=True)
        elif self.local_bound() and self.local.call('status').get('state') != 'stop':
            raise f.Failure('Local playback is active outside this session.')
        row = next((item for item in self.queue(sid) if item['uri'] == uri and item['state'] == 'waiting'), None)
        if row is None:
            confirmation = self.submit(sid, uri, approved_limit)
            if confirmation:
                return confirmation
            row = next((item for item in self.queue(sid) if item['uri'] == uri and item['state'] == 'waiting'), None)
        self.check_rules(row)
        try:
            if self.local_active:
                self.stop_local_owned()
            self.capture_background(playback)
            self.start_idle_request(row)
        except f.Failure:
            self.stop_session_handoff()
            raise
        self.request_playback_refresh()
        return {'ok':True}

    def verify_uncertain_spotify_request(self, state):
        check = self.spotify_request_verification
        if not check:
            return True
        row = self.db.execute("SELECT * FROM songs WHERE id=? AND state='uncertain'", (check['id'],)).fetchone()
        if not self.enabled or not row or self.device != check['device']:
            self.spotify_request_verification = None
            return True
        actual = (state.get('device') or {}).get('id')
        if actual == check['device']:
            attempt = self.db.execute('SELECT before_uri FROM request_attempts WHERE song=?', (row['id'],)).fetchone()
            if attempt and attempt['before_uri'] != row['uri'] and self.confirm_attempt(state, dict(row, state='accepted')):
                self.diagnostics.emit('request.play_confirmed_after_error')
                self.spotify_request_verification = None
                self.reason = ''
                return True
        if (actual and actual != check['device']) or time.monotonic() >= check['deadline']:
            self.spotify_request_verification = None
            raise f.Failure('Spotify did not confirm the requested track. Verify the selected player and reconcile the locked request.')
        self.next_poll = time.monotonic() + 1
        return False

    def poll(self, force=False):
        if not self.spotify_status_retry:
            self.poll_timeline()
        if not force and time.monotonic() < self.next_poll:
            return
        with self.diagnostics.operation():
            before = self.diagnostic_snapshot()
            old_failure = (self.error, self.reason)
            try:
                return self._poll_state(force)
            except Exception as error:
                self.diagnostics.failure('poll.failure', before, category(error))
                raise
            finally:
                if (self.error, self.reason) != old_failure and self.error:
                    self.diagnostics.failure('playback.failure', before, 'handoff_stopped')
                if not before['idle'] and self.idle_ready:
                    self.diagnostics.emit('playback.end_observed', snapshot=before)
                self.diagnostics.observe(self.diagnostic_snapshot())
                reason = self.dispatch_reason()
                if reason != self.last_dispatch_reason:
                    self.last_dispatch_reason = reason
                    self.diagnostics.emit('dispatch.state', reason=reason)

    def _poll_state(self, force=False):
        if not force and time.monotonic() < self.next_poll:
            return
        self.next_poll = time.monotonic() + (1 if time.monotonic() < self.quick_poll_until else 5 if self.enabled else 20)
        try:
            if self.poll_announcement():
                return
            if self.timeline_spotify:
                return
            if self.local_active:
                self.poll_local()
                return
            shutdown = self.meta('shutdown_progress', {}).get(self.device, {})
            if not self.enabled and not self.startup_pending and shutdown.get('phase') in ('waiting', 'offline'):
                self.now = None
                self.observed_device = None
                self.updated = time.time()
                self.spotify_upcoming = {'items':[], 'updated':0, 'error':''}
                return
            previous = self.now or {}
            previous_updated = self.updated
            previous_device = getattr(self, 'observed_device', None)
            try:
                state = self.api.call('/me/player')
            except f.Failure as error:
                if self.enabled and error.status is not None and 500 <= error.status < 600:
                    retry = self.spotify_status_retry
                    if retry is None:
                        retry = self.spotify_status_retry = {'device': self.device, 'attempts': 0}
                    if retry['attempts'] < 3:
                        delay = 2 ** retry['attempts']
                        retry['attempts'] += 1
                        self.reason = 'Spotify playback status temporarily unavailable. Retrying before sending requests.'
                        self.next_poll = time.monotonic() + delay
                        return
                    raise
                if ((self.spotify_request_verification and self.enabled and
                     time.monotonic() < self.spotify_request_verification['deadline']) or
                        (self.shuffle_disable_retry and self.enabled and error.status == 404 and
                     time.monotonic() < self.shuffle_disable_retry['deadline']) or
                        (self.startup_pending and time.monotonic() < self.startup_pending['deadline']) or
                        (self.enabled and time.monotonic() < self.startup_settle_until and error.status == 404)):
                    self.next_poll = time.monotonic() + 1
                    return
                raise
            if self.spotify_status_retry:
                actual = (state.get('device') or {}).get('id')
                if self.enabled and (actual != self.device or actual != self.spotify_status_retry['device']):
                    raise f.Failure('Spotify did not confirm the same playback device after a status error. Check the player and restart handoff.')
                self.spotify_status_retry = None
                if self.enabled:
                    self.reason = ''
            if (self.enabled and self.shuffle_disable_retry and
                    time.monotonic() < self.shuffle_disable_retry['deadline'] and
                    not (state.get('device') or {}).get('id')):
                self.shuffle_disable_retry['device_disappeared'] = True
                self.shuffle_disable_retry.pop('stable_since', None)
                self.next_poll = time.monotonic() + 1
                return
            if (self.enabled and time.monotonic() < self.startup_settle_until and
                    not (state.get('device') or {}).get('id') and not self.idle_ready):
                self.next_poll = time.monotonic() + 1
                return
            self.update_idle_state(state)
            self.updated = time.time()
            self.error = ''
            item = state.get('item') or {}
            actual = (state.get('device') or {}).get('id')
            self.observed_device = actual
            self.now = dict(track(item), playing=bool(state.get('is_playing')), progress_ms=state.get('progress_ms', 0)) if item else None
            ended = self.meta('ended_session', {})
            if (not self.enabled and not self.startup_pending and ended.get('device') == actual
                    and ended.get('gathering') == self.meta('gathering') and not state.get('is_playing')):
                self.now = None
            if self.startup_pending and not self.confirm_background_start(state):
                return
            if not self.verify_uncertain_spotify_request(state):
                return
            if not self.verify_background(state):
                return
            self.capture_background(state)
            pending = self.db.execute("SELECT * FROM songs WHERE state IN ('sending','accepted','queued','uncertain') ORDER BY id LIMIT 1").fetchone()
            if pending:self.confirm_attempt(state,pending)
            self.db.execute("UPDATE songs SET state='past', detail='No longer current; completion unverified' WHERE state='playing' AND uri!=?", (item.get('uri', ''),))
            self.db.commit()
            self.observe_play(state)
            self.refresh_upcoming()
            if not self.enabled or self.timeline_paused() or self.timeline_boundary:
                return
            if actual != self.device and not (self.idle_ready and not actual):
                raise f.Failure('Selected Spotify player is unavailable. Check player health, then refresh devices and start the session.' if not actual else 'Spotify playback moved to another device. Handoff stopped; choose a player and start the session again.')
            if self.db.execute("SELECT id FROM songs WHERE state IN ('sending','accepted','queued','uncertain')").fetchone():
                return
            row=next((r for r in self.queue('') if r['state']=='waiting'),None)
            owned = self.db.execute("SELECT 1 FROM songs WHERE state='playing' AND uri=?", (item.get('uri'),)).fetchone()
            if self.background_request_hold:
                held = (self.device, self.meta('gathering'), item.get('uri'))
                replayed = (previous.get('uri') == held[2] and previous.get('duration_ms')
                            and previous['duration_ms'] - (previous.get('progress_ms') or 0) <= 15000
                            and (state.get('progress_ms') or 0) + 15000 < (previous.get('progress_ms') or 0))
                if row and not owned and not self.idle_ready and not replayed and held == self.background_request_hold:
                    remaining_ms = (item.get('duration_ms') or 0) - (state.get('progress_ms') or 0)
                    if state.get('is_playing') and 0 <= remaining_ms <= 10000:
                        self.next_poll = time.monotonic() + 1
                    return
                self.background_request_hold = None

            if not (row or owned):
                self.shuffle_disable_retry = None
            if (row or owned) and actual == self.device:
                if not self.sync_background_shuffle(state, False):
                    return
            configured = self.effective_background(self.device).get('uri') or ''
            context = self.normalized_context(state)
            fallback = self.meta('house_background', {}).get('uri')
            if fallback and (context == fallback or (not context and self.verified_background_context == (self.device, fallback))):
                configured = fallback
            if row or owned or (context and context != configured):
                self.verified_background_context = None
            verified = context == configured or (not context and self.verified_background_context == (self.device, configured))
            if not row and not owned and state.get('is_playing') and configured.startswith('spotify:playlist:') and verified:
                wanted = self.meta('player_background_shuffle', {}).get(self.device, True)
                try:
                    self.sync_background_shuffle(state, wanted)
                except f.Failure as error:
                    self.background_shuffle_command = (self.device, wanted, time.monotonic())
                    self.background_message = 'Could not change background shuffle: ' + str(error)
            # Decide from this poll's verified playback, not a submission-time
            # empty-queue snapshot: stale playing rows may have just been retired.
            if row and item.get('uri') and state.get('is_playing'):
                protected=self.db.execute("SELECT 1 FROM songs WHERE state='playing' AND uri=?",(item.get('uri'),)).fetchone()
                if not protected:
                    self.start_idle_request(row)
                    return
            if self.idle_ready:
                row = next((r for r in self.queue('') if r['state'] == 'waiting'), None)
                if row:
                    self.start_idle_request(row)
                else:
                    self.restore_background(state)
                return
            next_row = next((r for r in self.queue('') if r['state']=='waiting'), None)
            remaining = (previous.get('duration_ms') or 0) - (previous.get('progress_ms') or 0)
            elapsed = time.time() - previous_updated if previous_updated else float('inf')
            boundary = (previous.get('playing') and previous.get('uri') != item.get('uri')
                        and previous.get('duration_ms') and 0 <= remaining <= 10000
                        and 0 <= elapsed <= 20 and elapsed + 1 >= remaining / 1000
                        and previous_device == self.device)
            if next_row and next_row['uri'].startswith('local:') and boundary:
                self.start_local_request(next_row, state)
                return
            if not state.get('is_playing') or not item.get('duration_ms') or item['duration_ms'] - (state.get('progress_ms') or 0) > 15000:
                return
            rows = self.queue('')
            row = next((r for r in rows if r['state'] == 'waiting'), None)
            if not row:
                return
            if row['uri'].startswith('local:'):
                # Never cut off the Spotify track's tail. Observe its end/boundary first.
                self.next_poll = time.monotonic() + 1
                return
            self.check_rules(row)
            self.commit_selection(row['id'])
            self.arm_background()
            self.record_attempt(row,'queued')
            self.db.execute("UPDATE songs SET state='sending' WHERE id=?", (row['id'],))
            self.db.commit()
            try:
                self.api.call('/me/player/queue', 'POST', params={'uri': row['uri'], 'device_id': self.device})
            except f.Failure as error:
                self.db.execute("UPDATE songs SET state='uncertain',detail=? WHERE id=?", (str(error), row['id']))
                self.db.commit()
                raise
            self.db.execute("UPDATE songs SET state='accepted' WHERE id=?", (row['id'],))
            self.db.commit()
        except f.Failure as error:
            self.spotify_status_retry = None
            self.error = str(error)
            self.reason = str(error)
            self.startup_pending = None
            self.spotify_request_verification = None
            self.enabled = False
            self.next_poll = time.monotonic() + 60

    def health(self):
        status = 'Starting' if self.startup_pending else 'Running' if self.enabled else ('Needs attention' if self.reason and self.reason not in (
            'Session stopped after startup. Verify device and enable handoff.', 'Handoff stopped by host.',
            'Handoff stopped after host reconciliation.', 'Handoff stopped after host playback control.') else 'Stopped')
        return {'status': status, 'reason': self.reason, 'idle': self.enabled and self.idle_ready, 'stale': not self.updated or time.time()-self.updated>45,
                'accepting': self.accepting, 'error': self.error,
                'player_active': bool(self.now),
                'background_message': self.background_message,
                'recovery': ('Reconnect Spotify from the host desk.' if any(x in self.error.lower() for x in ('token','authoriz','401','login')) else
                             'Refresh devices and start the session on an available player.') if self.error or (not self.now and not (self.enabled and self.idle_ready)) else ''}

    def oauth_start(self, session):
        if not session['host']:
            raise PermissionError('Host access required.')
        parsed = urlsplit(self.public_url)
        if parsed.scheme != 'https' and parsed.hostname not in ('127.0.0.1', '::1'):
            raise f.Failure('Spotify hostname login requires HTTPS. Use the documented loopback CLI sign-in instead.')
        config = f.load(self.data / 'config.json')
        verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(32)
        session['oauth'] = {'verifier': verifier, 'state': state, 'expires': time.time() + 180}
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        return 'https://accounts.spotify.com/authorize?' + urlencode({
            'client_id': config['client_id'], 'response_type': 'code', 'redirect_uri': self.public_url + '/callback',
            'scope': f.SCOPES, 'state': state, 'code_challenge_method': 'S256', 'code_challenge': challenge})

    def oauth_finish(self, session, query):
        flow = session.pop('oauth', None)
        if not session['host'] or not flow or flow['expires'] < time.time() or not secrets.compare_digest(flow['state'], query.get('state', [''])[0]):
            raise PermissionError('Expired or invalid Spotify login. Start again from the host desk.')
        if not query.get('code'):
            raise f.Failure('Spotify authorization was declined.')
        config = f.load(self.data / 'config.json')
        tokens = f.request_json('https://accounts.spotify.com/api/token', 'POST', urlencode({
            'client_id': config['client_id'], 'grant_type': 'authorization_code', 'code': query['code'][0],
            'redirect_uri': self.public_url + '/callback', 'code_verifier': flow['verifier']}).encode(),
            {'Content-Type': 'application/x-www-form-urlencoded'})
        if not tokens.get('access_token') or not tokens.get('refresh_token'):
            raise f.Failure('Spotify did not return the required credentials.')
        tokens['expires_at'] = time.time() + tokens.get('expires_in', 3600)
        f.private_write(self.data / 'tokens.json', tokens)
        self.artist_catalog_cache.clear()
        self.next_poll = 0

    def finish_session_start(self, device, accepting, observed, seed=None, idle=False):
        f.private_write(self.data / 'settings.json', {'device': device, 'accepting': accepting})
        self.device, self.accepting = device, accepting
        if self.timeline_paused():
            self.record_timeline_pause(None)
        self.timeline_boundary = None
        self.check_soloist_on_session_start()
        self.enabled, self.reason, self.error = True, '', ''
        self.session_started = True
        self.idle_ready = idle
        self.background_request_hold = None
        self.startup_settle_until = time.monotonic() + 25
        self.upcoming_due = 0
        item = observed.get('item')
        self.now = dict(track(item), playing=True, progress_ms=observed.get('progress_ms', 0)) if item else None
        self.updated = time.time()
        self.observed_device = (observed.get('device') or {}).get('id')
        if seed and (item or {}).get('uri') == seed['uri']:
            self.confirm_attempt(observed,dict(seed,state='accepted'))
        self.observe_play(observed)
        if self.db.execute("SELECT 1 FROM songs WHERE state IN ('playing','accepted','queued')").fetchone():
            self.arm_background()
        self.request_playback_refresh()

    @staticmethod
    def spotify_track_playing(state):
        item = state.get('item') or {}
        duration = item.get('duration_ms') or 0
        return bool(state.get('is_playing') and item.get('uri') and
                    (not duration or (state.get('progress_ms') or 0) < duration))

    def confirm_background_start(self, state):
        pending = self.startup_pending
        device = pending['device']
        actual = (state.get('device') or {}).get('id')
        context = self.normalized_context(state)
        playing = actual == device and self.spotify_track_playing(state)
        now = time.monotonic()
        if actual == device:
            pending['seen_target'] = True
        elif actual and (pending.get('seen_target') or actual != pending.get('previous_device')):
            raise f.Failure('Spotify moved to another player during startup. Handoff stayed stopped.')
        if playing and not context:
            sample = ((state.get('item') or {}).get('uri'), state.get('progress_ms') or 0)
            earlier = pending.setdefault('sample', sample)
            fresh_item = sample[0] != pending.get('previous_track') or earlier[1] < pending.get('previous_progress', 0)
            progressed = fresh_item and sample[0] == earlier[0] and sample[1] > earlier[1]
        else:
            pending.pop('sample', None)
            progressed = False
        expected = pending['uri']
        seed = pending.get('seed')
        confirmed = playing and (not expected or context == expected or
                                 (not context and progressed and now >= pending['grace']))
        if confirmed:
            allow_shuffle = (bool(expected and expected.startswith('spotify:playlist:')) and
                             self.meta('player_background_shuffle', {}).get(device, True))
            needs_shuffle_off = state.get('shuffle_state') is True and not allow_shuffle
            if not needs_shuffle_off and state.get('repeat_state') in (None, 'off'):
                try:
                    self.finish_session_start(device, pending['accepting'], state, seed)
                except OSError as error:
                    raise f.Failure('Could not save the player configuration.') from error
                if expected:
                    self.verified_background_context = (device, expected)
                self.startup_pending = None
                self.diagnostics.emit('background.start_confirmed', context_reported=bool(context))
                return True
            settings = (('shuffle', needs_shuffle_off, 'false'),
                        ('repeat', state.get('repeat_state') not in (None, 'off'), 'off'))
            for name, needs_change, value in settings:
                if not needs_change or now < pending.get(name + '_retry_at', 0) or pending.get(name + '_sent'):
                    continue
                try:
                    self.api.call('/me/player/' + name, 'PUT', params={'state':value, 'device_id':device})
                except f.Failure as error:
                    if error.status not in (404, 502, 503, 504) or error.uncertain:
                        raise
                    pending[name + '_retry_at'] = now + 2
                else:
                    pending[name + '_sent'] = True
        # After a confirmed API read with no playback, give Connect time to
        # settle before replaying a saved context once on the same target.
        if expected and not state.get('is_playing') and actual is None:
            missing_since = pending.setdefault('missing_since', now)
            if not pending.get('recovery_checked') and 5 <= now - missing_since and now < pending['deadline']:
                pending['recovery_checked'] = True
                devices = self.api.call('/me/player/devices').get('devices', [])
                available = any(d.get('id') == device and not d.get('is_restricted') for d in devices)
                elsewhere = any(d.get('is_active') and d.get('id') != device for d in devices)
                if available and not elsewhere:
                    self.diagnostics.emit('background.start_recovering')
                    self.api.call('/me/player/play', 'PUT', {'context_uri':expected}, {'device_id':device})
                    pending.update(grace=now+4, deadline=now+18)
        else:
            pending.pop('missing_since', None)
        if now >= pending['deadline']:
            self.diagnostics.emit('background.start_unconfirmed', target_observed=actual==device,
                                  context_state='matched' if context==pending['uri'] else 'different' if context else 'missing',
                                  playing=bool(playing))
            if confirmed:
                raise f.Failure('Playback is active, but Spotify shuffle or repeat could not be turned off. Handoff stayed stopped.')
            raise f.Failure('Playback could not be confirmed on this player. Check Spotify playback before starting again.')
        self.next_poll = now + 1
        return False

    def start_session(self, device, accepting, *, local_status=None, gathering_background=False, devices=None):
        if self.soloist_recovery_running(device):
            raise f.Failure('Wait for the selected player’s Soloist recovery to finish.')
        if self.timeline_media_active():
            raise f.Failure('Wait for the current announcement to finish.')
        if self.library_writes_running(device):
            raise f.Failure('Wait for the local library operation to finish before starting playback on this player.')
        if self.startup_pending:
            raise f.Failure('Wait for the current startup check or stop it before starting another session.')
        if self.device and self.device != device and self.db.execute(
            "SELECT 1 FROM songs WHERE uri LIKE 'local:%' AND state IN ('waiting','sending','accepted','queued','uncertain')"
        ).fetchone():
            raise f.Failure('Finish or remove outstanding local requests before moving to another player.')
        progress = self.meta('shutdown_progress', {})
        if progress.get(device, {}).get('phase') == 'waiting':
            raise f.Failure('Wait for this player’s shutdown to finish before starting it again.')
        self.enabled = False
        self.shuffle_disable_retry = None
        self.background_armed = False
        self.background_pending = None
        if self.db.execute("SELECT id FROM songs WHERE state IN ('sending','uncertain')").fetchone():
            raise f.Failure('Reconcile the uncertain handoff before starting a session.')
        if devices is None:
            devices = self.api.call('/me/player/devices').get('devices', [])
        selected = next((item for item in devices if item.get('id') == device and not item.get('is_restricted')), None)
        if not selected:
            raise f.Failure('Player unavailable. Refresh devices and check that Soloist is running.')
        if self.meta('ended_session'):
            self.set_meta('ended_session', {})
        if device in progress:
            del progress[device]
            self.set_meta('shutdown_progress', progress)
        names = self.meta('player_names', {})
        if selected.get('name') and names.get(device) != selected['name']:
            self.set_meta('player_names', dict(names, **{device:selected['name']}))
        if self.local_active:
            self.stop_local_owned()
        provider = self.linked_player(device)
        if provider and provider.config.get('enabled'):
            status = local_status if local_status is not None else provider.call('status')
            if status.get('state') in ('play', 'pause'):
                raise f.Failure('MPD is active outside this session. Stop it before starting Spotify.')
        self.prepare_session_announcements(device, provider)
        seed_local = next((r for r in self.queue('') if r['state']=='waiting'), None)
        current = self.api.call('/me/player') if seed_local and seed_local['uri'].startswith('local:') else None
        if current is not None and not current.get('is_playing'):
            if not provider or not provider.config.get('enabled'):
                raise f.Failure('Choose the Spotify device linked to the local player.')
            self.device, self.accepting = device, accepting
            self.start_local_request(seed_local, current)
            f.private_write(self.data / 'settings.json', {'device':device,'accepting':accepting})
            self.check_soloist_on_session_start()
            self.enabled, self.error, self.reason, self.next_poll = True, '', '', 0
            return
        locked = self.db.execute("SELECT 1 FROM songs WHERE state IN ('accepted','queued','playing')").fetchone()
        startup_context = None if seed_local or locked else self.effective_background(device).get('uri')
        start_waiting_spotify = bool(seed_local and not locked and not seed_local['uri'].startswith('local:'))
        current = self.api.call('/me/player')
        already_selected = (current.get('device') or {}).get('id') == device
        playing_on_target = already_selected and self.spotify_track_playing(current)
        keep_background = bool(playing_on_target and startup_context and self.normalized_context(current) == startup_context)
        if playing_on_target and not keep_background and not gathering_background:
            startup_context = None
        # A remote mutation may change playback even if its response is lost.
        # Stop dispatch until the selected target and playing state are observed.
        self.enabled = False
        self.reason = 'Starting selected player.'
        try:
            if startup_context:
                if not keep_background:
                    startup_context = self.play_background({'uri': startup_context}, device)
                started = time.monotonic()
                self.startup_pending = {'uri':startup_context, 'device':device, 'accepting':accepting,
                                        'previous_device':(current.get('device') or {}).get('id'),
                                        'previous_track':(current.get('item') or {}).get('uri'),
                                        'previous_progress':current.get('progress_ms') or 0,
                                        'grace':started + 4, 'deadline':started + 18}
                self.error = ''
                try:
                    state = self.api.call('/me/player')
                except f.Failure:
                    self.request_playback_refresh()
                else:
                    if not self.confirm_background_start(state):
                        self.request_playback_refresh()
                return
            observed = current
            if not already_selected:
                self.api.call('/me/player', 'PUT', {'device_ids': [device], 'play': not start_waiting_spotify})
                for delay in (0, 0.5, 0.5, 0.5, 1, 1):
                    if delay:
                        time.sleep(delay)
                    observed = self.api.call('/me/player')
                    if (observed.get('device') or {}).get('id') == device:
                        break
            if (observed.get('device') or {}).get('id') != device:
                raise f.Failure('Spotify accepted the transfer but the player has not become active. Handoff remains stopped; try Start again after checking player status.')
            previous_device = self.device
            self.device = device
            self.capture_background(observed)
            self.device = previous_device
            seed = None
            if not observed.get('is_playing'):
                if observed.get('item') and not start_waiting_spotify:
                    self.api.call('/me/player/play', 'PUT', {}, {'device_id': device})
                else:
                    seed = next((r for r in self.queue('') if r['state'] == 'waiting'), None)
                    if self.db.execute("SELECT id FROM songs WHERE state IN ('accepted','queued')").fetchone():
                        raise f.Failure('An earlier handoff remains unresolved. Reconcile it before starting a new track.')
                    if not seed:
                        self.finish_session_start(device, accepting, observed, idle=True)
                        self.background_message = 'Choose background music or request a song. The player is ready.'
                        return
                    if seed['uri'].startswith('local:'):
                        raise f.Failure('Spotify state changed during startup. Start again to begin the local request safely.')
                    self.check_rules(seed, device)
                    self.commit_selection(seed['id'])
                    self.arm_background()
                    self.record_attempt(seed,'direct',device)
                    self.db.execute("UPDATE songs SET state='sending' WHERE id=?", (seed['id'],))
                    self.db.commit()
                    try:
                        self.api.call('/me/player/play', 'PUT', {'uris': [seed['uri']]}, {'device_id': device})
                    except f.Failure:
                        self.db.execute("UPDATE songs SET state='uncertain',detail='Start-track result uncertain; reconcile before retry' WHERE id=?", (seed['id'],))
                        self.db.commit()
                        raise
                    self.db.execute("UPDATE songs SET state='accepted' WHERE id=?", (seed['id'],))
                    self.db.commit()
            started = time.monotonic()
            self.startup_pending = {'uri':None, 'device':device, 'accepting':accepting,
                                    'seed':seed, 'previous_device':device,
                                    'grace':started, 'deadline':started + 18}
            try:
                latest = self.api.call('/me/player')
            except f.Failure:
                self.request_playback_refresh()
            else:
                if not self.confirm_background_start(latest):
                    self.request_playback_refresh()
        except (f.Failure, OSError) as error:
            self.startup_pending = None
            self.reason = 'Session start needs attention: ' + (str(error) if isinstance(error, f.Failure) else 'Could not save configuration.')
            self.error = self.reason
            self.enabled = False
            self.next_poll = time.monotonic() + 30
            raise f.Failure(self.reason)

    def clear_request_queue(self, body):
        stop_track = body.get('stop_track')
        if body.get('confirm') is not True or type(stop_track) is not bool:
            raise f.Failure('Confirm clearing the queue and choose whether to stop playback.')
        device = body.get('device')
        if not device or device != self.device or body.get('gathering') != self.meta('gathering'):
            raise f.Failure('The session player or gathering changed. Refresh Playback and try again.')
        if stop_track and self.startup_pending:
            raise f.Failure('Wait for session startup to finish before stopping playback.')
        with self.db:
            removed = self.db.execute(
                "UPDATE songs SET state='removed',detail='Cleared by host' WHERE state='waiting'"
            ).rowcount
            self.db.execute("INSERT OR REPLACE INTO room_meta VALUES('next_request','null')")
        self.background_request_hold = None
        warning = ''
        if stop_track:
            self.stop_session_handoff()
            self.reason = 'Handoff stopped after the host cleared the queue.'
            try:
                if self.local_active:
                    row = self.db.execute('SELECT state FROM songs WHERE id=?', (self.local_active['id'],)).fetchone()
                    if not self.local_bound() or self.local_active.get('starting') or not row or row['state'] == 'uncertain':
                        raise f.Failure('Check the linked player and reconcile the local request.')
                    self.stop_local_owned()
                    if self.now:
                        self.now = dict(self.now, playing=False)
                else:
                    state = self.api.call('/me/player')
                    if (state.get('device') or {}).get('id') != device:
                        raise f.Failure('Spotify could not confirm that the session player is active.')
                    if state.get('is_playing'):
                        self.api.call('/me/player/pause', 'PUT', params={'device_id': device})
                        for _ in range(4):
                            observed = self.api.call('/me/player')
                            if (observed.get('device') or {}).get('id') != device:
                                break
                            if observed.get('is_playing') is False:
                                break
                            time.sleep(.25)
                        if (observed.get('device') or {}).get('id') != device or observed.get('is_playing') is not False:
                            raise f.Failure('Spotify pause could not be confirmed.')
            except f.Failure as error:
                warning = 'Playback stop could not be verified. ' + str(error)
            self.error = warning
        remaining = self.db.execute(
            "SELECT COUNT(*) FROM songs WHERE state IN ('sending','accepted','queued','uncertain')"
        ).fetchone()[0]
        self.request_playback_refresh()
        return {'removed': removed, 'remaining': remaining, 'stopped': stop_track and not warning, 'warning': warning}

    def skip_request(self):
        next_local = next((r for r in self.queue('') if r['state']=='waiting'), None)
        if self.local_active or (next_local and next_local['uri'].startswith('local:')):
            return self.skip_mixed_request()
        if not self.device:
            raise f.Failure('Start a session on the selected player first.')
        if self.db.execute("SELECT id FROM songs WHERE state IN ('sending','uncertain')").fetchone():
            raise f.Failure('Reconcile the uncertain handoff before skipping.')
        resume = self.enabled
        chosen = None
        mutated = False
        self.enabled = False
        try:
            before = self.api.call('/me/player')
            before_uri = (before.get('item') or {}).get('uri')
            if (before.get('device') or {}).get('id') != self.device:
                raise f.Failure('Selected player is no longer active. Start the session again before skipping.')
            # A handed-off request is locked ahead of still-votable requests.
            pending = self.db.execute("SELECT * FROM songs WHERE state IN ('accepted','queued') ORDER BY id LIMIT 1").fetchone()
            if pending:
                chosen = dict(pending)
                # Already playing but not yet reconciled: do not replay it.
                if (before.get('item') or {}).get('uri') == chosen['uri'] and before.get('is_playing'):
                    self.db.execute("UPDATE songs SET state='playing' WHERE id=?", (chosen['id'],))
                    self.db.commit()
                    pending = chosen = None
            if not pending:
                chosen = next((r for r in self.queue('') if r['state'] == 'waiting'), None)
            owned = self.db.execute(
                "SELECT 1 FROM songs s JOIN request_attempts a ON a.song=s.id "
                "WHERE s.state='playing' AND s.uri=? AND a.device=? AND a.confirmed=1",
                (before_uri, self.device),
            ).fetchone()
            if not chosen and owned and resume:
                self.finish_last_request_skip(before)
                return
            recovered = None
            if chosen and not pending:
                if not self.sync_background_shuffle(before, False):
                    for _ in range(4):
                        observed = self.api.call('/me/player')
                        if (observed.get('device') or {}).get('id') not in (None, self.device):
                            raise f.Failure('Spotify moved to another player during Next track.')
                        if (observed.get('device') or {}).get('id') == self.device and self.sync_background_shuffle(observed, False):
                            break
                        time.sleep(1)
                    else:
                        raise f.Failure('Spotify has not confirmed shuffle is off. Wait and try Next track again.')
                self.check_rules(chosen)
                self.commit_selection(chosen['id'])
                self.capture_background(before)
                self.arm_background()
                self.record_attempt(chosen, 'direct', before={'uri':before_uri,
                    'progress_ms':before.get('progress_ms'), 'playing':before.get('is_playing')})
                self.db.execute("UPDATE songs SET state='sending' WHERE id=?", (chosen['id'],))
                self.db.commit()
                mutated = True
                recovered = self.play_requested_spotify(chosen)
            else:
                # Do not queue or directly play an already-handed-off URI twice.
                mutated = True
                self.api.call('/me/player/next', 'POST', params={'device_id': self.device})
            for attempt in range(4):
                observed = recovered or self.api.call('/me/player')
                item = observed.get('item') or {}
                target = chosen['uri'] if chosen else None
                changed = item.get('uri') == target if target else bool(item.get('uri') and item.get('uri') != before_uri)
                if (observed.get('device') or {}).get('id') == self.device and observed.get('is_playing') and changed:
                    break
                time.sleep(0.5)
            else:
                raise f.Failure('Next track could not be confirmed. Handoff stopped; reconcile before trying again.')
            self.db.execute("UPDATE songs SET state='past',detail='Host skipped; full playback not claimed' WHERE state='playing'")
            if chosen:
                self.confirm_attempt(observed,dict(chosen,state='accepted'))
            self.db.commit()
            self.now = dict(track(observed.get('item') or {}), playing=True, progress_ms=observed.get('progress_ms', 0))
            self.updated = time.time()
            self.observe_play(observed, skipped=True)
            self.enabled = resume
            self.reason = '' if resume else 'Handoff stopped by host.'
            self.error = ''
            self.next_poll = time.monotonic() + 5
        except f.Failure as error:
            if chosen and mutated:
                self.db.execute("UPDATE songs SET state='uncertain',detail=? WHERE id=?", (str(error), chosen['id']))
                self.db.commit()
            self.reason = 'Skip needs attention: ' + str(error)
            self.error = self.reason
            self.next_poll = time.monotonic() + 30
            raise f.Failure(self.reason)

    def shutdown_shortcut_player(self, device):
        provider = self.linked_player(device)
        if provider and provider.config.get('enabled'):
            return [provider.config.get(key) for key in ('device', 'host', 'user', 'port')]
        return None

    def shutdown_shortcut_credentials(self):
        saved = self.meta('shutdown_shortcut', {})
        if isinstance(saved.get('player'), list) and 'digest' in saved:
            return {saved['player'][0]: saved}
        return saved

    def shutdown_shortcut(self, authorization, start):
        scheme, _, token = authorization.partition(' ')
        if scheme.lower() != 'bearer' or len(token) != 43 or not token.isascii():
            raise PermissionError('Invalid End Session shortcut credential.')
        digest = hashlib.sha256(token.encode()).hexdigest()
        credentials = self.shutdown_shortcut_credentials()
        device = next((key for key, entry in credentials.items()
                       if secrets.compare_digest(digest, entry['digest'])), None)
        if device is None:
            raise PermissionError('Invalid End Session shortcut credential.')
        if credentials[device]['player'] != self.shutdown_shortcut_player(device):
            raise f.Failure('The linked player changed. Create a new shortcut credential in Player settings.')
        progress = self.meta('shutdown_progress', {}).get(device, {})
        if start and not progress:
            self.limit(('shutdown-shortcut', device), 3)
            self.end_linked_session(device)
            progress = self.meta('shutdown_progress', {}).get(device, {})
        return {'phase': progress.get('phase', 'idle'),
                'message': progress.get('message', 'No shutdown is being tracked for this player.').replace('Pine64', self.player_display_name(device))}

    def saved_player_ids(self, names=None):
        if names is None:
            names = self.meta('player_names', {})
        known = set(names) | set(self.additional_locals) | set(self.meta('player_aliases', {}))
        known.update(device for device in (self.primary_local_config.get('device'), self.device) if device)
        return known

    def require_settings_player(self, device):
        if not isinstance(device, str) or not device:
            raise f.Failure('Choose a player in Player settings.')
        if device in self.saved_player_ids():
            return
        devices = self.api.call('/me/player/devices').get('devices', [])
        if not any(row.get('id') == device and not row.get('is_restricted') for row in devices):
            raise f.Failure('Refresh players and choose a player in Player settings.')

    def change_saved_player(self, device, action, confirmed):
        if not isinstance(device, str) or device not in self.saved_player_ids():
            raise f.Failure('Choose a saved player.')
        visibility = self.meta('player_settings_visibility', {})
        if action == 'restore':
            visibility[device] = True
        else:
            if device in (self.device, self.end_session_device()):
                raise f.Failure('Choose another session player before hiding or deleting this entry.')
            if action == 'hide':
                visibility[device] = False
            else:
                if confirmed is not True or visibility.get(device) is not False:
                    raise f.Failure('Hide the player and confirm before deleting its entry.')
                if device in self.meta('local_library_roles', {}):
                    raise f.Failure('Restore the player and change its library role to Solitary before deleting it.')
                self.delete_saved_player(device, visibility)
                return {'ok': True}
        self.set_meta('player_settings_visibility', visibility)
        return {'ok': True}

    def delete_saved_player(self, device, visibility):
        if self.library_writes_running():
            raise f.Failure('Wait for the library operation before deleting a player entry.')
        updates = {}
        for key in ('player_names', 'player_aliases', 'player_welcomes', 'player_welcome_accents',
                    'player_main_headline', 'player_background_shuffle', 'player_auto_start',
                    'player_shortcut_links', 'player_waiting_limits', 'player_blocklists',
                    'background_defaults', 'boot_start_status', 'shutdown_progress',
                    'local_library_space', 'local_library_index_verified_at', 'local_library_filenames', 'additional_local_players',
                    'player_spotify_volume', 'player_spotify_volume_boot', 'local_library_verified',
                    'playback_helpers_verified', 'soloist_update_results', 'soloist_update_attempts',
                    'soloist_update_schedule_messages'):
            values = self.meta(key, {})
            if device in values:
                values.pop(device)
                updates[key] = values
        soloist_schedule = self.meta('soloist_update_schedule', {})
        if device in soloist_schedule.get('players', {}):
            soloist_schedule['players'].pop(device)
            updates['soloist_update_schedule'] = soloist_schedule
        credentials = self.shutdown_shortcut_credentials()
        if device in credentials:
            credentials.pop(device)
            updates['shutdown_shortcut'] = credentials
        visibility.pop(device)
        updates['player_settings_visibility'] = visibility
        updates['player_indexes_need_scan'] = [
            item for item in self.meta('player_indexes_need_scan', []) if item != device]
        if self.meta('background_context', {}).get('device') == device:
            updates['background_context'] = {}
        primary = self.primary_local_config.get('device') == device
        if primary:
            config = dict(enabled=False, host='', user='', port=22, device='', volume=50,
                          loudness_method='cached-volume-v1', normalization_enabled=False)
            f.private_write(self.data / 'local-player.json', config)
            updates['local_index_needs_scan'] = False
        with self.db:
            if primary:
                self.db.execute('DELETE FROM local_tracks')
            self.db.execute('DELETE FROM player_local_tracks WHERE device=?', (device,))
            self.db.executemany('INSERT OR REPLACE INTO room_meta VALUES(?,?)',
                                [(key, json.dumps(value)) for key, value in updates.items()])
        if primary:
            self.primary_local_config = config
            self.primary_local = RemoteMPD(self.data, config)
        self.additional_locals.pop(device, None)
        self.boot_probe_devices.pop(device, None)

    def action(self, sid, route, body):
        observed = route in ('/api/host/start','/api/host/stop','/api/host/pause',
                            '/api/host/resume','/api/host/skip','/api/host/background','/api/host/end-session',
                            '/api/host/reconcile','/api/host/clear-queue','/api/host/shopdesk-play-now','/api/host/shopdesk-queue','/api/request','/api/vote')
        with self.diagnostics.operation():
            before = self.diagnostic_snapshot()
            if observed:self.diagnostics.emit('action.started', action=route, snapshot=before)
            try:
                result = self._action(sid, route, body)
            except Exception as error:
                if observed or (route.startswith('/api/host/') and self.sessions.get(sid,{}).get('host')):
                    action = route if observed or route in ('/api/host/playback-helper',
                                                             '/api/host/player-health',
                                                             '/api/host/soloist-update') else 'host.other'
                    self.diagnostics.failure('action.failed', before, category(error),
                                             action=action, cooldown=0 if observed else 300)
                raise
            if observed:
                self.diagnostics.emit('action.completed', action=route, snapshot=self.diagnostic_snapshot())
            return result

    def _action(self, sid, route, body):
        session = self.sessions[sid]
        if route == '/api/host/login':
            self.limit('login', 10, 300)
            if not secrets.compare_digest(str(body.get('password', '')), self.password):
                raise PermissionError('Host password is incorrect.')
            session['host'] = True
            return {'ok': True}
        if route.startswith('/api/host/') and not session['host']:
            raise PermissionError('Host access required.')
        if route in ('/api/host/pause', '/api/host/resume', '/api/host/skip', '/api/host/announcement-play-saved',
                     '/api/host/end-session') and self.soloist_recovery_running(self.device):
            raise f.Failure('Wait for the current player’s Soloist recovery to finish.')
        if self.spotify_status_retry and route in (
            '/api/host/start', '/api/host/gathering', '/api/host/pause', '/api/host/resume',
            '/api/host/skip', '/api/host/clear-queue', '/api/host/end-session',
            '/api/host/player-restart', '/api/host/reconcile', '/api/host/announcement-play',
            '/api/host/timeline-run', '/api/host/timeline-test-request', '/api/host/announcement-play-saved',
            '/api/host/spotify-volume', '/api/host/shopdesk-play-now',
        ):
            raise f.Failure('Wait for Spotify playback status to recover before changing playback.')
        if self.timeline_media_active() and route in (
            '/api/host/start', '/api/host/gathering', '/api/host/stop', '/api/host/pause', '/api/host/resume',
            '/api/host/skip', '/api/host/clear-queue', '/api/host/end-session', '/api/host/settings',
            '/api/host/player-restart', '/api/host/reconcile', '/api/host/shopdesk-play-now',
        ):
            raise f.Failure('Wait for the current announcement to finish.')
        if route == '/api/host/shopdesk-queue':
            self.limit(('submit', sid), 60)
            if not body.get('device') or body['device'] != self.device:
                raise f.Failure('Select the playback player in Host Desk and try again.')
            return self.submit(sid, body.get('uri'), body.get('approved_limit')) or {'ok':True}
        if route == '/api/host/shopdesk-play-now':
            self.limit(('submit', sid), 60)
            uri = body.get('uri')
            if not isinstance(uri, str):
                raise f.Failure('Choose a track from search.')
            return self.shopdesk_play_now(sid, body.get('device'), uri, body.get('approved_limit'))
        if route == '/api/host/announcement-play-saved':
            return self.play_saved_announcement(body)
        if route == '/api/host/announcement-library-save':
            identifier, title = body.get('audio_id'), body.get('title')
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 200:
                raise f.Failure('Enter an announcement title of up to 200 characters.')
            if not announcement_audio.audio_path(self.data, identifier).is_file():
                raise f.Failure('The uploaded announcement could not be found.')
            library = self.meta('announcement_library', {})
            library[identifier] = title.strip()
            filename = announcement_audio.mp3_filename(body.get('filename'))
            filenames = self.meta('announcement_filenames', {})
            if filename:
                filenames[identifier] = filename
            with self.db:
                self.db.executemany('INSERT OR REPLACE INTO room_meta VALUES(?,?)', [
                    ('announcement_library', json.dumps(library)), ('announcement_filenames', json.dumps(filenames)),
                ])
            return {'ok': True}
        if route == '/api/host/announcement-play':
            if self.timeline_spotify:
                raise f.Failure('Wait for the current cue to finish.')
            return self.start_announcement(body)
        if route == '/api/host/timeline-run':
            return self.run_manual_timeline_entry(body)
        if route == '/api/host/live-guest-controls':
            if body.get('gathering') != self.meta('gathering'):
                raise f.Failure('The gathering changed. Reopen its controls and try again.')
            self.set_live_guest_controls(body.get('guest_controls'))
            return {'ok': True}
        if route in ('/api/host/saved-player/hide', '/api/host/saved-player/restore', '/api/host/saved-player/delete'):
            return self.change_saved_player(body.get('device'), route.rsplit('/', 1)[-1], body.get('confirm'))
        if route in ('/api/host/shutdown-shortcut/create', '/api/host/shutdown-shortcut/revoke'):
            device = body.get('device', self.device)
            self.require_settings_player(device)
            credentials = self.shutdown_shortcut_credentials()
            if route.endswith('/revoke'):
                credentials.pop(device, None)
                self.set_meta('shutdown_shortcut', credentials)
                return {'ok': True}
            player = self.shutdown_shortcut_player(device)
            if urlsplit(self.public_url).scheme != 'https' or not player:
                raise f.Failure('Configure an HTTPS public URL and select a linked Unicorn Player.')
            token = secrets.token_urlsafe(32)
            credentials[device] = {'digest':hashlib.sha256(token.encode()).hexdigest(), 'player':player}
            self.set_meta('shutdown_shortcut', credentials)
            return {'url':self.public_url + '/api/shortcuts/end-session', 'token':token}
        if route == '/api/host/spotify-volume':
            device, volume = body.get('device'), body.get('volume')
            if not device or type(volume) is not int or not 0 <= volume <= 100:
                raise f.Failure('Select a player and enter a whole-number volume from 0 to 100.')
            devices = self.api.call('/me/player/devices').get('devices', [])
            selected = next((item for item in devices if item.get('id') == device), None)
            if not selected or selected.get('is_restricted') or selected.get('supports_volume') is not True:
                raise f.Failure('Spotify volume control is unavailable for this player.')
            self.api.call('/me/player/volume', 'PUT', params={'device_id':device, 'volume_percent':volume})
            provider = self.linked_player(device)
            if provider and provider.config.get('enabled'):
                values = self.meta('player_spotify_volume', {})
                values[device] = {'volume':volume, 'applied_at':time.time()}
                self.set_meta('player_spotify_volume', values)
            return {'accepted':True}
        if route == '/api/host/guest-wifi':
            ssid, security, password = (body.get(key) for key in ('ssid', 'security', 'password'))
            if (not isinstance(ssid, str) or len(ssid.encode()) > 32 or
                    any(ord(char) < 32 or ord(char) == 127 for char in ssid)
                    or security not in ('WPA', 'nopass') or not isinstance(password, str)):
                raise f.Failure('Enter a network name of up to 32 bytes and choose a security type.')
            saved = self.meta('guest_wifi', {})
            title = body.get('popup_title', saved.get('popup_title', ''))
            instructions = body.get('popup_instructions', saved.get('popup_instructions', ''))
            if (not isinstance(title, str) or len(title) > 80 or
                    not isinstance(instructions, str) or len(instructions) > 240):
                raise f.Failure('Use up to 80 characters for the title and 240 for the instructions.')
            if ssid and security == 'WPA':
                if not password and saved.get('ssid') == ssid and saved.get('security') == security:
                    password = saved.get('password', '')
                if not (8 <= len(password) <= 63 and all(32 <= ord(char) < 127 for char in password)
                        or re.fullmatch(r'[0-9a-fA-F]{64}', password)):
                    raise f.Failure('Enter a WPA passphrase of 8–63 printable ASCII characters or a 64-digit hex key.')
            else:
                password = ''
            self.set_meta('guest_wifi', {'ssid':ssid,'security':security,'password':password,
                                         'popup_title':title.strip(),'popup_instructions':instructions.strip()})
            return {'ok':True}
        if route == '/api/host/diagnostics':
            return self.diagnostic_report()
        if route == '/api/host/account':
            return self.account_info()
        if route == '/api/host/announcement-voices':
            voices = body.get('enabled')
            if (not isinstance(voices, list) or len(voices) > len(announcement_audio.VOICES)
                    or any(not isinstance(voice, str) or voice not in announcement_audio.VOICES for voice in voices)):
                raise f.Failure('Select voices from the Setup list.')
            self.set_meta('announcement_voices', list(dict.fromkeys(voices)))
            return {'ok': True}
        if route == '/api/host/timeline-test-request':
            if (not self.device or body.get('device') != self.device
                    or body.get('gathering') != self.meta('gathering') or not self.enabled or self.startup_pending):
                raise f.Failure('Start the intended session player in Playback before queuing a test track.')
            self.limit(('submit', sid), 60)
            uri = body.get('uri')
            if not isinstance(uri, str):
                raise f.Failure('Select a test track first.')
            if f.TRACK.fullmatch(uri) and uri not in self.catalog:
                item = self.api.call('/tracks/' + uri.rsplit(':', 1)[-1])
                if item.get('uri') != uri:
                    raise f.Failure('Spotify could not confirm this track. Search for it again.')
                self.catalog[uri] = track(item)
            return self.submit(sid, uri, body.get('approved_limit')) or {'ok': True}
        handled = self.local_action(sid, route, body)
        if handled is not None:
            return handled
        handled = self.room_action(sid, route, body)
        if handled is not None:
            return handled
        if route == '/api/request':
            self.limit(('submit', sid), 60 if self.sessions.get(sid, {}).get('host') else 30)
            timing = body.get('finish_background')
            if timing is not None and type(timing) is not bool:
                raise f.Failure('Choose whether to let the current track finish.')
            result = self.submit(sid, body.get('uri'), body.get('approved_limit'))
            if result is not None:
                return result
            if timing is not None:
                current = self.request_timing_track()
                if current and current == body.get('background_uri'):
                    self.background_request_hold = (self.device, self.meta('gathering'), current) if timing else None
        elif route == '/api/vote':
            self.limit(('vote', sid), 30)
            self.vote(sid, int(body['id']))
        elif route == '/api/host/accepting':
            if type(body.get('accepting')) is not bool:
                raise f.Failure('Choose whether to accept guest requests.')
            self.set_guest_intake(body['accepting'])
        elif route == '/api/host/shutdown-standby':
            if body.get('confirm') is not True or not isinstance(body.get('device'), str):
                raise f.Failure('Confirm the selected standby player before shutting it down.')
            return self.shutdown_standby_player(body['device'])
        elif route == '/api/host/dismiss-shutdown':
            device = body.get('device')
            if not isinstance(device, str):
                raise f.Failure('Choose a player shutdown notice.')
            return self.dismiss_shutdown_notice(device, body.get('accepted_at'))
        elif route == '/api/host/end-session':
            if body.get('confirm') is not True:
                raise f.Failure('Confirm before ending the session.')
            if 'shutdown' in body and type(body['shutdown']) is not bool:
                raise f.Failure('Choose whether to shut down the player.')
            return self.end_session(body.get('device'), body.get('gathering'), shutdown=body.get('shutdown'))
        elif route == '/api/host/start':
            device, accepting = str(body.get('device', '')), bool(body.get('accepting', True))
            profile = body.get('profile', '')
            if not isinstance(profile, str):
                raise f.Failure('Choose a valid gathering profile.')
            everyday = 'profile' in body and not profile and bool(self.meta('active_gathering_profile', {}))
            if profile or everyday:
                if self.startup_pending or self.db.execute(
                        "SELECT 1 FROM songs WHERE state IN ('sending','accepted','queued','uncertain')").fetchone():
                    raise f.Failure('Wait for startup or resolve handed-off tracks before changing the gathering.')
                devices = self.api.call('/me/player/devices').get('devices', [])
                if not any(item.get('id') == device and not item.get('is_restricted') for item in devices):
                    raise f.Failure('Player unavailable. Refresh players before starting the session.')
                if profile:
                    self.begin_gathering(body)
                else:
                    with self.db:
                        self.db.executemany('INSERT OR REPLACE INTO room_meta VALUES(?,?)',
                                            [('active_gathering_profile', '{}'), ('background_override', '{}'),
                                             ('live_guest_controls', '{}'), ('timeline_run', '{}'),
                                             ('start_gathering_background', 'false')])
                try:
                    self.start_session(device, accepting, gathering_background=True, devices=devices)
                except f.Failure as error:
                    detail = 'Gathering applied' if profile else 'Everyday settings applied'
                    raise f.Failure(f'{detail}, but playback could not start. {error}',
                                    status=error.status, uncertain=error.uncertain,
                                    provider_reason=error.provider_reason) from error
                self.set_meta('start_gathering_background', False)
            elif self.meta('start_gathering_background', False):
                self.start_session(device, accepting, gathering_background=True)
                self.set_meta('start_gathering_background', False)
            else:
                self.start_session(device, accepting)
        elif route == '/api/host/stop':
            self.spotify_status_retry = None
            self.mark_manual_playback_stop()
            self.background_armed = False
            self.background_pending = None
            self.enabled = False
            self.idle_ready = False
            self.reason = 'Handoff stopped by host.'
            self.error = ''
            self.request_playback_refresh()
        elif route == '/api/host/settings':
            if self.startup_pending:
                raise f.Failure('Wait for startup confirmation or stop the session first.')
            accepting = bool(body.get('accepting', True))
            enabled = bool(body.get('enabled'))
            device = str(body.get('device', ''))
            if self.local_active and device != self.device:
                raise f.Failure('Stop local playback before changing the playback device.')
            devices = self.api.call('/me/player/devices').get('devices', [])
            if not any(d.get('id') == device and not d.get('is_restricted') for d in devices):
                raise f.Failure('Choose an available unrestricted playback device.')
            if enabled:
                state = self.api.call('/me/player')
                if (state.get('device') or {}).get('id') != device:
                    raise f.Failure('Activate that device in Spotify first, then enable handoff.')
                if state.get('shuffle_state') or (state.get('repeat_state') not in (None, 'off')):
                    raise f.Failure('Turn off Spotify shuffle/repeat before enabling handoff.')
            # Commit only after the whole proposal validates, including persistence.
            f.private_write(self.data / 'settings.json', {'device': device, 'accepting': accepting})
            self.device, self.accepting, self.enabled = device, accepting, enabled
            self.session_started = self.session_started or enabled
            self.reason = '' if enabled else 'Handoff stopped by host.'
            self.error = ''
            self.next_poll = 0
        elif route == '/api/host/clear-queue':
            return self.clear_request_queue(body)
        elif route == '/api/host/remove':
            row = self.db.execute('SELECT state FROM songs WHERE id=?', (int(body['id']),)).fetchone()
            if not row or row['state'] != 'waiting':
                raise f.Failure('Only waiting requests can be removed. Reconcile handed-off tracks in Spotify.')
            self.db.execute("UPDATE songs SET state='removed' WHERE id=?", (int(body['id']),))
            self.db.commit()
            self.reserve_next()
        elif route == '/api/host/reconcile':
            note = str(body.get('note', '')).strip()
            if len(note) < 10:
                raise f.Failure('Describe what you checked in Spotify before releasing this request.')
            row = self.db.execute('SELECT state FROM songs WHERE id=?', (int(body['id']),)).fetchone()
            if not row or row['state'] not in ('uncertain', 'accepted', 'queued'):
                raise f.Failure('Only an unresolved handoff can be reconciled.')
            if self.local_active and self.local_active['id'] == int(body['id']):
                self.stop_local_owned()
            self.enabled = False
            self.reason = 'Handoff stopped after host reconciliation.'
            self.db.execute("UPDATE songs SET state='past', detail=? WHERE id=?",
                            ('Host reconciled; no completion claim: ' + note[:300], int(body['id'])))
            self.db.commit()
        elif route == '/api/host/skip':
            if self.timeline_paused():
                raise f.Failure('Resume the Timeline-paused track before skipping.')
            if self.startup_pending:
                raise f.Failure('Wait for startup confirmation or stop the session first.')
            self.skip_request()
            self.request_playback_refresh()
        elif route in ('/api/host/pause', '/api/host/resume'):
            if 'device' in body and body['device'] != self.device:
                raise f.Failure('The playback player changed. Check the current track and try again.')
            if route.endswith('/resume') and self.timeline_paused():
                self.timeline_playback_control(True)
                return {'ok':True}
            if route.endswith('/resume') and self.library_writes_running(self.device):
                raise f.Failure('Wait for the local library operation before resuming playback.')
            self.mark_manual_playback_stop()
            self.playback_control(resume=route.endswith('/resume'))
        elif route == '/api/host/background':
            from background_playback import context_uri
            device = str(body.get('device', ''))
            uri = context_uri(body.get('uri'))
            if uri.startswith('spotify:playlist:') and not self.playlist_allowed(uri.split(':')[-1]):
                raise f.Failure('Spotify did not confirm ownership or collaboration. Choose another playlist or change the playlist visibility setting.')
            scope = body.get('scope', 'player')
            name = str(body.get('name') or '').strip()[:200]
            if scope == 'gathering':
                if 'gathering' in body and body['gathering'] != self.meta('gathering'):
                    raise f.Failure('The gathering changed. Recheck the active settings and try again.')
                self.set_meta('background_override', {'uri': uri, 'name': name, 'gathering': self.meta('gathering')} if uri else {})
                if not uri:
                    self.set_meta('start_gathering_background', False)
            elif scope == 'house':
                self.set_meta('house_background', {'uri': uri, 'name': name} if uri else {})
            elif scope == 'player':
                self.require_settings_player(body.get('device'))
                self.save_background_default(device, uri, True, name)
            else:
                raise ValueError('Invalid background scope.')
            self.background_message = ''
        elif route == '/api/host/logout':
            session['host'] = False
        else:
            raise LookupError('Unknown action.')
        return {'ok': True}


STATIC_FILES = {'/browse-top-forty.svg': 'browse-top-forty.svg', '/browse-playlists.svg': 'browse-playlists.svg', '/browse-local-music.svg': 'browse-local-music.svg', '/browse-house-favorites.svg': 'browse-house-favorites.svg', '/host?mode=shopdesk': 'shopdesk.html', '/shopdesk.js': 'shopdesk.js', '/shopdesk.css': 'shopdesk.css', '/display.webmanifest': 'display.webmanifest', '/host.webmanifest': 'host.webmanifest', '/legacy': 'legacy.html', '/legacy/': 'legacy.html', '/legacy.js': 'legacy.js', '/legacy.css': 'legacy.css', '/site.webmanifest': 'site.webmanifest', '/favicon.png': 'favicon.png', '/playlists.js': 'playlists.js', '/room.js': 'room.js', '/room.css': 'room.css', '/display': 'index.html', '/': 'index.html', '/host': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css', '/foxtunes-logo.png': 'foxtunes-logo.png', '/vendor/qrcode.min.js': 'vendor/qrcode.min.js', '/kiosk.js': 'kiosk.js', '/host.js': 'host.js', '/host.css': 'host.css'}
STATIC_TYPES = {'browse-top-forty.svg': 'image/svg+xml', 'browse-playlists.svg': 'image/svg+xml', 'browse-local-music.svg': 'image/svg+xml', 'browse-house-favorites.svg': 'image/svg+xml', 'shopdesk.html': 'text/html; charset=utf-8', 'shopdesk.js': 'text/javascript', 'shopdesk.css': 'text/css', 'display.webmanifest': 'application/manifest+json', 'host.webmanifest': 'application/manifest+json', 'legacy.html': 'text/html; charset=utf-8', 'legacy.js': 'text/javascript', 'legacy.css': 'text/css', 'site.webmanifest': 'application/manifest+json', 'favicon.png': 'image/png', 'playlists.js': 'text/javascript', 'room.js': 'text/javascript', 'room.css': 'text/css', 'index.html': 'text/html; charset=utf-8', 'app.js': 'text/javascript', 'style.css': 'text/css', 'foxtunes-logo.png': 'image/png', 'vendor/qrcode.min.js': 'text/javascript', 'kiosk.js': 'text/javascript', 'host.js': 'text/javascript', 'host.css': 'text/css'}


def handler(app):
    web_root = Path(__file__).parent / 'web'
    version = os.environ.get('UNICORNTUNES_VERSION', '0.3.0-dev')
    assets = {url: (web_root / filename).read_bytes() for url, filename in STATIC_FILES.items()}
    fingerprint = hashlib.sha256(version.encode())
    for url, raw in sorted(assets.items()):
        fingerprint.update(url.encode())
        fingerprint.update(hashlib.sha256(raw).digest())
    frontend_revision = fingerprint.hexdigest()[:20]
    for path in ('/', '/host', '/display', '/host?mode=shopdesk'):
        raw = assets[path]
        for url, content in assets.items():
            if url.endswith(('.css', '.js')):
                revision = hashlib.sha256(content).hexdigest()[:12]
                raw = raw.replace(f'"{url}"'.encode(), f'"{url}?v={revision}"'.encode())
        raw = raw.replace(b'id="version"></span>',
                          f'id="version" data-revision="{frontend_revision}">v{escape(version)}</span>'.encode(), 1)
        if path == '/':
            raw = raw.replace(b'<body>', b'<body class="guest-page">', 1)
            raw = raw.replace(b'class="now"', b'class="now guest-now"', 1)
        if path == '/display':
            raw = raw.replace(b'href="/site.webmanifest"', b'href="/display.webmanifest"', 1)
            raw = raw.replace(b'<title>UnicornTunes</title>', b'<title>UnicornTunes Guest kiosk</title>', 1)
            raw = raw.replace(b'name="apple-mobile-web-app-title" content="UnicornTunes"',
                              b'name="apple-mobile-web-app-title" content="Guest kiosk"', 1)
        if path == '/host':
            raw = raw.replace(b'content="UnicornTunes"', b'content="Host Desk"', 2)
            raw = raw.replace(b'<title>UnicornTunes</title>', b'<title>Host Desk</title>', 1)
            raw = raw.replace(b'href="/site.webmanifest"', b'href="/host.webmanifest"', 1)
        assets[path] = raw

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, code, payload, content='application/json', cookie=None, cache='no-store'):
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(code)
            self.send_header('Content-Type', content)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', cache)
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' https://i.scdn.co https://mosaic.scdn.co https://image-cdn-ak.spotifycdn.com https://image-cdn-fa.spotifycdn.com data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            secure = '; Secure' if getattr(self, 'secure_origin', False) else ''
            if cookie:
                self.send_header('Set-Cookie', self.session_cookie + '=' + cookie + '; HttpOnly; SameSite=Lax; Path=/; Max-Age=28800' + secure)
            if getattr(self, 'guest_token', None):
                self.send_header('Set-Cookie', self.guest_cookie + '=' + self.guest_token + '; HttpOnly; SameSite=Lax; Path=/; Max-Age=31536000' + secure)
            self.end_headers()
            self.wfile.write(raw)

        def handle_route(self, post=False):
            try:
                parsed = urlsplit(self.path)
                host = self.headers.get('Host', '')
                # Validate the authority before serving even public assets.
                if host not in self.server.allowed_hosts:
                    raise PermissionError('Unknown host.')
                if not post:
                    if parsed.path == '/healthz':
                        self.respond(200, {'ok': True})
                        return
                    if parsed.path == '/api/frontend-version':
                        self.respond(200, {'revision': frontend_revision})
                        return
                    asset_path = parsed.path
                    if asset_path == '/host' and parse_qs(parsed.query).get('mode') == ['shopdesk']:
                        asset_path = '/host?mode=shopdesk'
                    if asset_path in assets:
                        self.respond(200, assets[asset_path], STATIC_TYPES[STATIC_FILES[asset_path]])
                        return
                    if parsed.path.startswith('/api/local-art/'):
                        with app.lock:
                            app.limit(('local-art', self.client_address[0]), 180)
                        mime, raw = app.local_artwork(parsed.path[len('/api/local-art/'):])
                        self.respond(200 if raw else 204, raw, mime or 'application/octet-stream', cache='private, max-age=300')
                        return
                with app.lock:
                    primary = app.public_url or 'http://' + host
                    configured = urlsplit(primary)
                    scheme = self.headers.get('X-Forwarded-Proto', '')
                    origin = (scheme + '://' + host if app.public_url and host == configured.netloc and
                              scheme in ('http', 'https') else primary)
                    self.secure_origin = origin.startswith('https://')
                    alternate = origin != primary
                    prefix = ('__Secure-' if self.secure_origin else 'http-') if alternate else ''
                    self.session_cookie, self.guest_cookie = prefix + 'ft_session', prefix + 'ft_guest'
                    if parsed.path == '/api/shortcuts/end-session':
                        if (configured.scheme != 'https' or host != configured.netloc or scheme != 'https'
                                or parsed.query or parsed.netloc):
                            raise PermissionError('Use the configured HTTPS shortcut URL without query parameters.')
                        payload = app.shutdown_shortcut(self.headers.get('Authorization', ''), start=post)
                        self.respond(202 if post and payload['phase'] == 'waiting' else 200, payload)
                        return
                    if not post:
                        if parsed.path == '/api/share/wifi.png':
                            from guest_flyer import wifi_qr
                            network = app.meta('guest_wifi', {})
                            if not network.get('ssid'):
                                raise LookupError('Guest Wi-Fi QR is not configured.')
                            app.limit(('share-wifi-qr', self.client_address[0]), 60)
                            png = BytesIO()
                            wifi_qr(network).save(png, 'PNG')
                            self.respond(200, png.getvalue(), 'image/png')
                            return
                        if parsed.path in ('/api/share', '/api/share/qr.png'):
                            page = parse_qs(parsed.query).get('page', ['guest'])[0]
                            if page not in ('guest', 'host'):
                                raise ValueError('Invalid QR destination.')
                            url = primary + ('/host' if page == 'host' else '/')
                            if parsed.path == '/api/share':
                                self.respond(200, {'url': url})
                            else:
                                from guest_flyer import guest_qr
                                app.limit(('share-qr', self.client_address[0]), 60)
                                png = BytesIO()
                                guest_qr(url, web_root).save(png, 'PNG')
                                self.respond(200, png.getvalue(), 'image/png')
                            return
                        if parsed.path == '/api/favorites':
                            self.respond(200, {'items': app.favorites()})
                            return
                        if parsed.path == '/api/playlists':
                            self.respond(200, {'items': app.shared_playlists()})
                            return
                        if parsed.path not in ('/api/state', '/api/search', '/api/stats', '/api/playlist-items',
                                '/api/host/playlists', '/api/host/devices', '/api/host/spotify-login',
                                '/api/host/qr-flyer.pdf', '/api/host/shared-playlists', '/callback',
                                '/api/host/announcement-audio'):
                            raise LookupError('Not found.')
                    elif self.headers.get('Origin') != origin:
                        page = '/host' if parsed.path.startswith('/api/host/') else '/'
                        raise PermissionError('Open UnicornTunes at ' + origin + page + ' and try again.')
                    cookies = SimpleCookie(self.headers.get('Cookie', ''))
                    old = cookies.get(self.session_cookie)
                    sid, session = app.session(old.value if old else '', create=not post)
                    guest_cookie = cookies.get(self.guest_cookie)
                    self.guest_token = app.attach_guest(sid, guest_cookie.value if guest_cookie else '')
                    if post:
                        if self.headers.get('X-FoxTunes-CSRF') != session['csrf']:
                            raise PermissionError('Your session changed. Reload this page and try again.')
                        if parsed.path == '/api/host/announcement-upload':
                            if not session['host']:
                                raise PermissionError('Host access required.')
                            length = int(self.headers.get('Content-Length', 0))
                            if (self.headers.get('Content-Type') != 'application/octet-stream'
                                    or not 0 < length <= announcement_audio.MAX_AUDIO_BYTES):
                                raise f.Failure('Upload an MP3 up to 2 MiB.')
                            app.limit('announcement-upload', 24)
                        elif parsed.path == '/api/host/local-library-upload':
                            if not session['host']:
                                raise PermissionError('Host access required.')
                            params = parse_qs(parsed.query)
                            batch = params.get('batch') == ['1']
                            if self.headers.get('Content-Type') != 'application/octet-stream':
                                raise ValueError('Audio file required.')
                            length = int(self.headers.get('Content-Length', 0))
                            maximum = 1024**3 + 65536 if batch else 256*1024**2
                            if not 0 < length <= maximum:
                                raise f.Failure('Upload up to 1 GiB per batch or 256 MiB per individual file.')
                            app.limit(('library-upload', self.client_address[0]), 12)
                        else:
                            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                                raise ValueError('JSON required.')
                            length = int(self.headers.get('Content-Length', 0))
                            if not 0 < length <= 32768:
                                raise ValueError('Invalid request size.')
                            app.limit(('ip', self.client_address[0]), 100)
                            body = json.loads(self.rfile.read(length))
                            if not isinstance(body, dict):
                                raise ValueError('JSON object required.')
                            if parsed.path == '/api/host/announcement-generate':
                                if not session['host']:
                                    raise PermissionError('Host access required.')
                                voice, text = body.get('voice'), body.get('announcement')
                                if not isinstance(voice, str) or voice not in app.announcement_voices():
                                    raise f.Failure('Select a voice enabled in Setup.')
                                if not isinstance(text, str) or not text.strip() or len(text) > 500:
                                    raise f.Failure('Enter up to 500 characters of announcement text.')
                                app.limit('announcement-generate', 12)
                            else:
                                payload = app.action(sid, parsed.path, body)
                                if '_guest_token' in payload:
                                    self.guest_token = payload.pop('_guest_token')
                    else:
                        parsed = urlsplit(self.path)
                        query = parse_qs(parsed.query)
                        if parsed.path == '/api/host/announcement-audio':
                            if not session['host']:
                                raise PermissionError('Host access required.')
                            path = announcement_audio.prepared_audio_path(app.data, query.get('id', [''])[0])
                            try:
                                with path.open('rb') as stream:
                                    audio = stream.read(announcement_audio.MAX_AUDIO_BYTES + 1)
                            except FileNotFoundError as error:
                                raise LookupError('Announcement audio not found.') from error
                            if not 0 < len(audio) <= announcement_audio.MAX_AUDIO_BYTES:
                                raise LookupError('Announcement audio not found.')
                            self.respond(200, audio, 'audio/mpeg')
                            return
                        if parsed.path == '/api/host/shared-playlists':
                            if not session['host']:
                                raise PermissionError('Host access required.')
                            self.respond(200, {'items': app.shared_playlists(host=True)})
                            return
                        if parsed.path == '/api/host/qr-flyer.pdf':
                            from guest_flyer import guest_flyer
                            if not session['host']:
                                raise PermissionError('Host access required.')
                            self.respond(200, guest_flyer(primary + '/', web_root,
                                                          monochrome=query.get('format') == ['bw']), 'application/pdf')
                            return
                        if parsed.path == '/api/host/spotify-login':
                            url = app.oauth_start(session)
                            self.send_response(303)
                            self.send_header('Location', url)
                            self.send_header('Cache-Control', 'no-store')
                            self.send_header('Content-Length', '0')
                            self.end_headers()
                            return
                        if parsed.path == '/callback':
                            app.oauth_finish(session, query)
                            self.respond(200, b'<!doctype html><title>UnicornTunes connected</title><p>Spotify connected. <a href="/host">Return to host desk</a></p>', 'text/html')
                            return
                        if parsed.path == '/api/host/playlists':
                            app.limit(('playlists', sid), 30)
                            payload = app.list_playlists(sid, query)
                        elif parsed.path == '/api/playlist-items':
                            app.limit(('playlist-items', sid), 30)
                            payload = app.playlist_tracks(sid, query.get('id', [''])[0], int(query.get('offset', ['0'])[0]))
                        elif parsed.path == '/api/stats':
                            payload = app.stats(query.get('period', ['tonight'])[0], sid)
                        elif parsed.path == '/api/state':
                            payload = {'csrf': session['csrf'], 'host': session['host'], 'now': app.now,
                                       'queue': app.queue(sid), 'accepting': app.accepting, 'enabled': app.enabled,
                                       'error': app.error, 'updated': app.updated, 'handoff': app.health(), 'request_timing_track': app.request_timing_track(), **app.room_state(sid)}
                            if not session['host']:
                                payload['error'] = ''
                                for field in ('reason','error','recovery','background_message'):
                                    payload['handoff'][field] = ''
                            if session['host']:
                                payload['device'] = app.device
                                payload['observed_device'] = getattr(app, 'observed_device', None)
                                payload['spotify_connected'] = (app.data / 'tokens.json').exists()
                        elif parsed.path == '/api/search':
                            app.limit(('search', sid), 15)
                            app.limit(('search-ip', self.client_address[0]), 60)
                            payload = app.mixed_search(query, host=session['host'])
                        elif parsed.path == '/api/host/devices':
                            if not session['host']:
                                raise PermissionError('Host access required.')
                            discovery_error = ''
                            try:
                                devices = app.api.call('/me/player/devices').get('devices', [])
                            except f.Failure:
                                devices = []
                                discovery_error = 'Spotify availability could not be verified. Saved settings are still available.'
                            names = app.meta('player_names', {})
                            updated_names = dict(names, **{item['id']: item['name'] for item in devices
                                              if item.get('id') and item.get('name') and not item.get('is_restricted')})
                            if updated_names != names:
                                app.set_meta('player_names', updated_names)
                            known = app.saved_player_ids(updated_names)
                            discovered = {item.get('id') for item in devices if not item.get('is_restricted')}
                            payload = {'devices': devices + [
                                {'id':device, 'name':updated_names.get(device, 'Saved player'),
                                 'availability':'unknown' if discovery_error else 'spotify_missing'
                                   if app.linked_player_recently_reachable(device) else 'offline'}
                                for device in sorted(known - discovered)
                            ], 'discovery_error': discovery_error}
                        else:
                            raise LookupError('Not found.')
                    if not post or parsed.path not in ('/api/host/local-library-upload', '/api/host/announcement-generate',
                                                       '/api/host/announcement-upload'):
                        self.respond(200, payload, cookie=sid)
                        return
                if parsed.path == '/api/host/announcement-generate':
                    self.respond(200, announcement_audio.prepare(app.data, voice, text.strip()), cookie=sid)
                    return
                if parsed.path == '/api/host/announcement-upload':
                    self.connection.settimeout(15)
                    audio = self.rfile.read(length)
                    if len(audio) != length:
                        raise f.Failure('The announcement upload was interrupted.')
                    self.respond(200, announcement_audio.upload(app.data, audio), cookie=sid)
                    return
                if not app.library_upload_receiving.acquire(blocking=False):
                    raise f.Failure('Wait for the current upload to finish.')
                try:
                    self.connection.settimeout(30)
                    with tempfile.TemporaryFile(dir=app.data) as received:
                        remaining = length
                        if batch:
                            manifest = self.rfile.readline(min(length,65537))
                            if not manifest.endswith(b'\n') or len(manifest) > 65536:
                                raise f.Failure('The upload file list is invalid or too large.')
                            remaining -= len(manifest)
                            files = []
                            offset = 0
                            headers = json.loads(manifest)
                            if not isinstance(headers,list) or not 1 <= len(headers) <= 64:
                                raise f.Failure('Choose 1 to 64 files per upload.')
                            for item in headers:
                                if not isinstance(item,dict):
                                    raise f.Failure('The upload file list is invalid.')
                                name, size = item.get('name'), item.get('size')
                                if (not isinstance(name,str) or not name or '/' in name or '\\' in name
                                        or len(name.encode()) > 255 or type(size) is not int or not 0 < size <= 256*1024**2):
                                    raise f.Failure('Each upload needs a filename and a size up to 256 MiB.')
                                files.append((name, offset, size))
                                offset += size
                            if offset != remaining or offset > 1024**3:
                                raise f.Failure('The upload size does not match the batch or exceeds 1 GiB.')
                        if remaining > shutil.disk_usage(app.data).free:
                            raise f.Failure('The Docker data volume does not have enough space for this upload.')
                        while remaining:
                            block = self.rfile.read(min(remaining, 1024 * 1024))
                            if not block:
                                raise f.Failure('The upload was interrupted.')
                            received.write(block)
                            remaining -= len(block)
                        received.flush()
                        received.seek(0)
                        upload = os.fdopen(os.dup(received.fileno()), 'rb')
                        try:
                            with app.lock:
                                if not app.sessions.get(sid, {}).get('host'):
                                    raise PermissionError('Host access required.')
                                device = params.get('device', [''])[0]
                                if batch:
                                    payload = app.parent_library_upload(device, files, upload)
                                else:
                                    payload = app.parent_library_edit(device, params.get('path', [''])[0], upload=upload)
                        except Exception:
                            upload.close()
                            raise
                finally:
                    app.library_upload_receiving.release()
                self.respond(200, payload, cookie=sid)
            except PermissionError as error:
                self.respond(403, {'error': str(error)})
            except LookupError as error:
                self.respond(404, {'error': str(error)})
            except (ValueError, TypeError, json.JSONDecodeError):
                self.respond(400, {'error': 'Invalid request.'})
            except f.Failure as error:
                self.respond(409, {'error': str(error)})
            except Exception:
                self.respond(500, {'error': 'Local operation failed. Check host setup.'})

        def do_GET(self):
            self.handle_route()

        def do_POST(self):
            self.handle_route(True)
    return Handler


def make_server(app, bind='127.0.0.1', port=8863, allowed=None):
    server = http.server.ThreadingHTTPServer((bind, port), handler(app))
    server.daemon_threads = True
    actual = server.server_address[1]
    server.allowed_hosts = set(allowed or ['127.0.0.1:' + str(actual), 'localhost:' + str(actual)])
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8863)
    parser.add_argument('--lan-host', help='LAN IP used in browser URLs, required for LAN binding')
    args = parser.parse_args()
    if args.bind != '127.0.0.1' and not args.lan_host and not os.environ.get('FOXTUNES_PUBLIC_URL'):
        parser.error('LAN binding requires --lan-host with this computer\'s LAN IP.')
    os.umask(0o077)
    app = App()
    allowed = ['127.0.0.1:%s' % args.port, 'localhost:%s' % args.port]
    if args.lan_host:
        allowed.append('%s:%s' % (args.lan_host, args.port))
    if app.public_url:
        allowed.append(urlsplit(app.public_url).netloc)
    server = make_server(app, args.bind, args.port, allowed)
    stop = threading.Event()

    def worker():
        maintenance_check = 0
        while not stop.wait(1):
            with app.lock:
                app.poll()
                app.check_linked_player_boot()
                app.collect_soloist_session_status()
                app.check_soloist_recovery()
                now = time.monotonic()
                if now >= maintenance_check:
                    maintenance_check = now + 300
                    app.scheduled_soloist_update()
                    app.scheduled_library_update()
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    print('UnicornTunes: http://127.0.0.1:%s' % args.port, flush=True)
    print('Host page: /host. Password is in private .local-work/runtime/web-host.json', flush=True)
    print('Automatic handoff starts OFF; enable it only for a deliberate host test.', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
        thread.join(timeout=20)
        app.retire_session_announcements()
        app.db.close()


if __name__ == '__main__':
    main()
