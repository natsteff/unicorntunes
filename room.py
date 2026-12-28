"""Persistent guest, queue, curation and observed-play features for UnicornTunes."""
import copy
import hashlib
import json
import re
import secrets
import sqlite3
import os
import time
from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import foxtunes as f
import announcement_audio
from request_history import RequestHistory

SOFT_WAITING_LIMIT = 5

SHY = '<Shy guy - name not provided>'
TIMELINE_ACTIONS = {'open_requests', 'close_requests', 'pause_playback', 'resume_playback',
                    'play_track', 'speak_announcement', 'upload_announcement', 'reuse_announcement',
                    'guest_visibility'}


def timeline_settings(value, data, enabled_voices, previous_entries, library, filenames=None):
    from local_player import LOCAL

    if not isinstance(value, dict) or type(value.get('enabled')) is not bool:
        raise f.Failure('Choose whether to enable the Timeline.')
    entries = value.get('entries')
    if not isinstance(entries, list) or len(entries) > 50:
        raise f.Failure('A Timeline can contain up to 50 actions.')
    filenames = filenames if filenames is not None else {}
    saved = []
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise f.Failure(f'Check Timeline action {number}.')
        when, action = entry.get('time'), entry.get('action')
        name, description = entry.get('name'), entry.get('description')
        if not isinstance(when, str) or (when and not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', when)):
            raise f.Failure(f'Choose a valid time for Timeline action {number}, or leave it blank for a manual action.')
        if not isinstance(action, str) or action not in TIMELINE_ACTIONS:
            raise f.Failure(f'Choose a valid Timeline action for entry {number}.')
        if not isinstance(name, str) or len(name) > 100 or not isinstance(description, str) or len(description) > 300:
            raise f.Failure(f'Check the name and description for Timeline action {number}.')
        settings = dict(time=when, action=action, name=name.strip(), description=description.strip())
        timing = entry.get('timing', 'at_time')
        if timing not in ('at_time', 'after_track'):
            raise f.Failure(f'Choose a timing option for Timeline action {number}.')
        if 'timing' in entry or timing != 'at_time':
            settings['timing'] = timing
        if action == 'guest_visibility':
            settings['guest_controls'] = validated_guest_controls(entry.get('guest_controls'))
        if action == 'play_track':
            uri, title = entry.get('track_uri'), entry.get('track_title', '')
            if not isinstance(uri, str) or not (f.TRACK.fullmatch(uri) or LOCAL.fullmatch(uri)):
                raise f.Failure(f'Select a Spotify track or local file for Timeline action {number}.')
            if not isinstance(title, str) or len(title) > 200:
                raise f.Failure(f'Check the track title for Timeline action {number}.')
            settings.update(track_uri=uri, track_title=title.strip())
        elif action == 'speak_announcement':
            announcement = entry.get('announcement')
            if not isinstance(announcement, str) or not announcement.strip() or len(announcement) > 500:
                raise f.Failure(f'Enter announcement text of up to 500 characters for Timeline action {number}.')
            text = announcement.strip()
            settings['announcement'] = text
            voice, approved = entry.get('voice', ''), entry.get('audio_id', '')
            if not isinstance(voice, str) or (voice and voice not in announcement_audio.VOICES):
                raise f.Failure(f'Choose a valid voice for Timeline action {number}.')
            if voice and voice not in enabled_voices and not any(
                prior.get('voice') == voice and prior.get('announcement') == text for prior in previous_entries
            ):
                raise f.Failure(f'Choose a voice enabled in Setup for Timeline action {number}.')
            if voice:
                settings['voice'] = voice
            if approved:
                if (not voice or not announcement_audio.VOICES[voice][2]
                        or approved != announcement_audio.audio_id(voice, text)
                        or not announcement_audio.audio_path(data, approved).is_file()):
                    raise f.Failure(f'Generate and approve audio for the current text and voice in Timeline action {number}.')
                settings['audio_id'] = approved
        elif action in ('upload_announcement', 'reuse_announcement'):
            identifier = entry.get('audio_id')
            title = entry.get('audio_title')
            try:
                available = announcement_audio.audio_path(data, identifier).is_file()
            except LookupError:
                available = False
            prior = any(item.get('audio_id') == identifier and item.get('action') == action for item in previous_entries)
            if (not available and not prior) or (action == 'reuse_announcement' and identifier not in library and not prior):
                raise f.Failure(f'Choose an available MP3 for Timeline action {number}.')
            if not isinstance(title, str) or not 1 <= len(title.strip()) <= 200:
                raise f.Failure(f'Enter an announcement title for Timeline action {number}.')
            filename = announcement_audio.mp3_filename(entry.get('audio_filename')) or filenames.get(identifier, '')
            if action == 'upload_announcement' and entry.get('save_to_library') is True:
                library[identifier] = title.strip()
                if filename:
                    filenames[identifier] = filename
            settings.update(audio_id=identifier, audio_title=title.strip())
            if filename:
                settings['audio_filename'] = filename
        saved.append(settings)
    return dict(enabled=value['enabled'], entries=saved)


COPY = {
    'tagline': "THE ROOM'S SOUNDTRACK",
    'headline': 'What should we play next?',
    'idle_headline': 'Welcome to UnicornTunes',
    'footer': 'One room. Everyone gets a say.'}
PRESETS = {
    'tagline': ["THE ROOM'S SOUNDTRACK", 'YOUR PEOPLE. YOUR SOUNDTRACK.', 'POWERED BY GOOD TASTE. MOSTLY.', 'THE SOUND OF HANGING OUT.'],
    'headline': ['What should we play next?', 'What’s your pick?', 'Your turn. What’s next?', 'Got a song in mind?'],
    'footer': [COPY['footer'], 'A little your taste. A little everyone else’s.', 'Everyone brings something to the mix.', 'The best nights have a little of everyone in them.']}
DEFAULTS = {'copy': COPY, 'fair_queue': True, 'theme': '', 'theme_searches': [], 'headline_accent': '',
            'block_explicit': False, 'max_minutes': 0, 'blocked_tracks': [], 'blocked_artists': [],
            'repeat_minutes': 0, 'waiting_limit': None, 'locations': {}, 'timezone': 'America/Chicago'}

GATHERING_RULES = ('fair_queue', 'block_explicit', 'max_minutes', 'repeat_minutes', 'theme', 'theme_searches', 'waiting_limit')
GUEST_CONTROLS = ('stats', 'search', 'favorites', 'playlists', 'local_files')


def validated_guest_controls(visibility):
    if not isinstance(visibility, dict) or set(visibility) != set(GUEST_CONTROLS) or any(
        type(value) is not bool for value in visibility.values()
    ):
        raise f.Failure('Choose which guest controls to show.')
    return visibility
BLOCKLISTS = ('blocked_tracks', 'blocked_artists')


def rule_settings(body, keys):
    values = {}
    for key in keys:
        if key not in body:
            continue
        value = body[key]
        if key in ('fair_queue', 'block_explicit'):
            if type(value) is not bool:
                raise f.Failure('Invalid switch setting.')
        elif key in ('max_minutes', 'repeat_minutes'):
            if type(value) is not int or not 0 <= value <= 1440:
                raise f.Failure('Enter a whole number between 0 and 1440 minutes.')
        elif key == 'waiting_limit':
            if value is not None and (type(value) is not int or not 1 <= value <= 1000):
                raise f.Failure('Enter a waiting request limit from 1 to 1000 or leave it blank.')
        elif key in (*BLOCKLISTS, 'theme_searches'):
            if not isinstance(value, list) or len(value) > 100:
                raise f.Failure('Use at most 100 entries per list.')
            value = [str(item).strip()[:150] for item in value if str(item).strip()]
        else:
            value = str(value).strip()[:100]
        values[key] = value
    return values


class RoomFeatures(RequestHistory):
    def room_init(self):
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS guests(id TEXT PRIMARY KEY,name TEXT NOT NULL,named INTEGER DEFAULT 0);
          CREATE TABLE IF NOT EXISTS room_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS shared_playlists(id TEXT PRIMARY KEY,metadata TEXT NOT NULL,created REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS favorites(uri TEXT PRIMARY KEY,metadata TEXT NOT NULL,created REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS plays(id INTEGER PRIMARY KEY,song INTEGER,uri TEXT NOT NULL,metadata TEXT NOT NULL,
            requester TEXT,guest TEXT,gathering INTEGER,started REAL NOT NULL,listened REAL DEFAULT 0,
            last_progress INTEGER DEFAULT 0,last_seen REAL NOT NULL,qualified INTEGER DEFAULT 0,outcome TEXT DEFAULT 'observing');
          CREATE INDEX IF NOT EXISTS plays_started ON plays(started);
          CREATE INDEX IF NOT EXISTS plays_uri ON plays(uri,qualified);
          CREATE INDEX IF NOT EXISTS songs_guest ON songs(guest,state);
          CREATE TABLE IF NOT EXISTS reactions(play INTEGER,guest TEXT,reaction TEXT,PRIMARY KEY(play,guest));
        ''')
        columns = {r['name'] for r in self.db.execute('PRAGMA table_info(songs)')}
        migrating = 'requested_by' not in columns
        if migrating and self.db.execute('SELECT 1 FROM songs LIMIT 1').fetchone():
            backup_path = self.data / 'web-pre-0.2.0.sqlite3'
            if not backup_path.exists():
                backup = sqlite3.connect(str(backup_path))
                try:
                    self.db.backup(backup)
                finally:
                    backup.close()
                os.chmod(backup_path, 0o600)
        for name, definition in [('requested_by', "TEXT DEFAULT ''"), ('gathering', 'INTEGER DEFAULT 1'), ('guaranteed', 'INTEGER DEFAULT 0')]:
            if name not in columns:
                self.db.execute('ALTER TABLE songs ADD COLUMN ' + name + ' ' + definition)
        if migrating:
            self.db.execute("UPDATE songs SET guaranteed=1 WHERE id IN (SELECT min(id) FROM songs WHERE state='waiting' GROUP BY guest)")
        if 'voter_name' not in {r['name'] for r in self.db.execute('PRAGMA table_info(votes)')}:
            self.db.execute("ALTER TABLE votes ADD COLUMN voter_name TEXT DEFAULT ''")
        if 'created' not in {r['name'] for r in self.db.execute('PRAGMA table_info(votes)')}:
            self.db.execute('ALTER TABLE votes ADD COLUMN created REAL DEFAULT 0')
        self.db.execute("INSERT OR IGNORE INTO votes(song,guest,voter_name) SELECT id,guest,requested_by FROM songs")
        self.db.commit()
        self.history_init()
        path = self.data / 'room.json'
        saved = f.load(path) if path.exists() else {}
        self.room = copy.deepcopy(DEFAULTS)
        self.room.update({k: v for k, v in saved.items() if k in DEFAULTS})
        saved_copy = saved.get('copy', {})
        self.room['copy'] = {key: saved_copy.get(key, default) for key, default in COPY.items()}
        if self.device and not self.meta('player_welcome_migrated'):
            # Preserve player welcomes from releases that stored them as an eyebrow.
            legacy_default = 'GOOD COMPANY. GREAT MUSIC.'
            legacy = saved_copy.get('eyebrow', legacy_default)
            hide_legacy = saved.get('hide_eyebrow', False)
            if hide_legacy or legacy != legacy_default:
                welcomes = self.meta('player_welcomes', {})
                welcomes.setdefault(self.device, '' if hide_legacy else legacy.strip())
                self.set_meta('player_welcomes', welcomes)
            self.set_meta('player_welcome_migrated', True)
        if not self.meta('gathering'):
            self.set_meta('gathering', 1)
            self.set_meta('gathering_started', time.time())
        self.spotify_upcoming = {'items': [], 'updated': 0, 'error': ''}
        self.upcoming_due = 0
        self.playlist_cache = {}
        self.playlist_details_cache = {}
        self.playlist_auth_identity = None
        # Across restarts, never infer elapsed listening from wall-clock downtime.
        self.db.execute("UPDATE plays SET outcome='unknown' WHERE outcome='observing'")
        self.db.commit()

    def meta(self, key, default=None):
        row = self.db.execute('SELECT value FROM room_meta WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO room_meta VALUES(?,?)', (key, json.dumps(value)))
        self.db.commit()

    def guest_id(self, sid):
        return self.sessions.get(sid, {}).get('guest', sid)

    def guest_name(self, guest):
        row = self.db.execute('SELECT name FROM guests WHERE id=?', (guest,)).fetchone()
        return row[0] if row else SHY

    def attach_guest(self, sid, token):
        guest = hashlib.sha256(token.encode()).hexdigest() if token else ''
        if not guest or not self.db.execute('SELECT id FROM guests WHERE id=?', (guest,)).fetchone():
            token = secrets.token_urlsafe(32)
            guest = hashlib.sha256(token.encode()).hexdigest()
            self.db.execute('INSERT INTO guests VALUES(?,?,0)', (guest, SHY))
            self.db.commit()
        self.sessions[sid]['guest'] = guest
        return token

    def queue_rows(self, sid):
        guest = self.guest_id(sid)
        rows = self.db.execute('''SELECT s.*,count(v.guest) AS votes,
          max(CASE WHEN v.guest=? THEN 1 ELSE 0 END) AS voted FROM songs s
          LEFT JOIN votes v ON v.song=s.id WHERE s.state NOT IN ('removed','past','playing')
          GROUP BY s.id ORDER BY s.created,s.id''', (guest,)).fetchall()
        result = []
        for r in rows:
            names = [v[0] or SHY for v in self.db.execute('SELECT voter_name FROM votes WHERE song=? AND guest!=? ORDER BY rowid', (r['id'], r['guest']))]
            result.append(dict(json.loads(r['metadata']), id=r['id'], state=r['state'], votes=r['votes'],
                               voted=bool(r['voted']), mine=r['guest'] == guest, requested_by=r['requested_by'] or SHY,
                               upvoted_by=names, guaranteed=bool(r['guaranteed']), created=r['created'],
                               queue_guest=r['guest']))
        return result

    def queue(self, sid):
        rows = self.queue_rows(sid)
        handed = sorted([r for r in rows if r['state'] != 'waiting'], key=lambda r: r['id'])
        waiting = [r for r in rows if r['state'] == 'waiting']
        guest_waiting = Counter()
        for row in waiting:
            guest_waiting[row['queue_guest']] += 1
            row['overflow'] = guest_waiting[row['queue_guest']] > SOFT_WAITING_LIMIT
        reserved = self.meta('next_request')
        locked = next((r for r in waiting if r['id'] == reserved), None)
        ordered = []
        count = self.meta('selection_count', 0)
        if locked:
            locked['protected'] = True
            ordered.append(locked)
            waiting.remove(locked)
            count += 1
        fair_queue = self.gathering_rules()['fair_queue']
        def vote_order(row):
            return (-row['votes'], row['created'], row['id'])

        while waiting:
            if fair_queue and (count + 1) % 3 == 0:
                chosen = min(waiting, key=lambda r: (r['created'], r['id']))
            elif fair_queue and any(r['guaranteed'] for r in waiting):
                chosen = next(r for r in waiting if r['guaranteed'])
            else:
                chosen = min(waiting, key=vote_order)
                if chosen['overflow']:
                    alternatives = (r for r in waiting
                                    if not r['overflow'] and guest_waiting[r['queue_guest']] < guest_waiting[chosen['queue_guest']])
                    chosen = min(alternatives, key=vote_order, default=chosen)
            ordered.append(chosen)
            waiting.remove(chosen)
            count += 1
        for row in rows:
            del row['queue_guest']
        return handed + ordered

    def reserve_next(self):
        if self.db.execute("SELECT 1 FROM songs WHERE state IN ('sending','accepted','queued','uncertain')").fetchone():
            return
        current = self.meta('next_request')
        if current and self.db.execute("SELECT 1 FROM songs WHERE id=? AND state='waiting'", (current,)).fetchone():
            return
        rows = self.queue('')
        self.set_meta('next_request', rows[0]['id'] if rows else None)

    def commit_selection(self, song):
        # Commit the scheduling slot and sending state together before any remote mutation.
        # A restart must hold the same request for reconciliation, never select a replacement.
        with self.db:
            if self.meta('last_selection') != song:
                for key, value in [('selection_count', self.meta('selection_count', 0) + 1), ('last_selection', song)]:
                    self.db.execute('INSERT OR REPLACE INTO room_meta VALUES(?,?)', (key, json.dumps(value)))
            if self.meta('next_request') == song:
                self.db.execute("INSERT OR REPLACE INTO room_meta VALUES('next_request','null')")
            self.db.execute("UPDATE songs SET state='sending' WHERE id=? AND state='waiting'", (song,))

    def gathering_rules(self):
        active = self.meta('active_gathering_profile', {})
        return {key: active.get('rules', {}).get(key, self.room[key]) for key in GATHERING_RULES}

    def gathering_guest_controls(self):
        override = self.meta('live_guest_controls', {})
        if override.get('gathering') == self.meta('gathering'):
            return override['controls']
        visibility = self.meta('active_gathering_profile', {}).get('guest_controls', {})
        return {key: visibility.get(key, True) for key in GUEST_CONTROLS}

    def waiting_request_limit(self):
        override = self.gathering_rules()['waiting_limit']
        if override is not None:
            return {'limit': override, 'source': 'gathering'}
        player = self.meta('player_waiting_limits', {}).get(self.device)
        if player is not None:
            return {'limit': player, 'source': 'player'}
        return {'limit': 20, 'source': 'application default'}

    def player_blocklists(self, device):
        saved = self.meta('player_blocklists', {}).get(device)
        return saved if saved is not None else {key: self.room[key] for key in BLOCKLISTS}

    def announcement_voices(self):
        return self.meta('announcement_voices', list(announcement_audio.VOICES))

    def save_gathering_profile(self, body):
        from background_playback import context_uri

        profiles = self.meta('gathering_profiles', {})
        identifier = body.get('id', '')
        if not isinstance(identifier, str) or (identifier and identifier not in profiles):
            raise f.Failure('That gathering profile no longer exists.')
        library = self.meta('announcement_library', {})
        filenames = self.meta('announcement_filenames', {})
        if body.get('remove') is True:
            if not identifier:
                raise f.Failure('Choose a gathering profile to delete.')
            del profiles[identifier]
        else:
            name = str(body.get('name', '')).strip()
            if not 1 <= len(name) <= 100:
                raise f.Failure('Enter a profile name of up to 100 characters.')
            if any(item['name'].casefold() == name.casefold()
                   for key, item in profiles.items() if key != identifier):
                raise f.Failure('A gathering profile already uses that name.')
            if not identifier and len(profiles) >= 100:
                raise f.Failure('At most 100 gathering profiles can be saved.')
            supplied = body.get('rules', {})
            if not isinstance(supplied, dict):
                raise f.Failure('Invalid gathering rules.')
            previous = profiles.get(identifier, {})
            visibility = body.get('guest_controls', previous.get('guest_controls', {}))
            if not isinstance(visibility, dict) or any(key not in GUEST_CONTROLS or type(value) is not bool
                                                      for key, value in visibility.items()):
                raise f.Failure('Choose which guest controls to show.')
            uri = context_uri(body.get('uri', ''))
            background_name = str(body.get('background_name') or '').strip()[:200] if uri else ''
            if not background_name and previous.get('uri') == uri:
                background_name = previous.get('background_name', '')
            timeline = previous.get('timeline', {'enabled': False, 'entries': []})
            if 'timeline' in body:
                # A clone can retain disabled choices from its source, just as
                # editing an existing profile can.
                source = profiles.get(body.get('clone_from', ''), {}) if isinstance(body.get('clone_from'), str) else {}
                previous_entries = timeline['entries'] if identifier else source.get('timeline', {}).get('entries', [])
                timeline = timeline_settings(body['timeline'], self.data, self.announcement_voices(), previous_entries, library, filenames)
            identifier = identifier or secrets.token_hex(12)
            profiles[identifier] = {
                'name': name, 'uri': uri, 'background_name': background_name,
                'rules': dict(previous.get('rules', dict(self.gathering_rules(), theme='')),
                              **rule_settings(supplied, GATHERING_RULES)),
                'guest_controls': {key: visibility.get(key, True) for key in GUEST_CONTROLS},
                'timeline': timeline,
            }
        with self.db:
            self.db.executemany('INSERT OR REPLACE INTO room_meta VALUES(?,?)', [
                ('gathering_profiles', json.dumps(profiles)), ('announcement_library', json.dumps(library)),
                ('announcement_filenames', json.dumps(filenames)),
            ])
        return {'id': identifier}

    def begin_gathering(self, body):
        if self.startup_pending:
            raise f.Failure('Wait for startup confirmation or stop the session first.')
        if self.db.execute("SELECT 1 FROM songs WHERE state IN ('sending','accepted','queued','uncertain')").fetchone():
            raise f.Failure('Resolve handed-off tracks before starting a new gathering.')
        if 'gathering' in body and body['gathering'] != self.meta('gathering'):
            raise f.Failure('The gathering changed. Review Playback and try again.')
        waiting = self.db.execute("SELECT count(*) FROM songs WHERE state='waiting'").fetchone()[0]
        if 'waiting' in body and body['waiting'] != waiting:
            raise f.Failure('The request count changed. Review the queue and confirm again.')
        identifier = body.get('profile', '')
        if not isinstance(identifier, str):
            raise f.Failure('Choose a valid gathering profile.')
        profile = self.meta('gathering_profiles', {}).get(identifier)
        if identifier and not profile:
            raise f.Failure('That gathering profile no longer exists.')
        if profile and profile['uri'].startswith('spotify:playlist:') and not self.playlist_allowed(profile['uri'].split(':')[-1]):
            raise f.Failure('Spotify did not confirm access to the profile playlist. Check the playlist in Gathering Setup.')
        gathering = self.meta('gathering') + 1
        background = {}
        if profile and profile['uri']:
            background = {'uri': profile['uri'], 'name': profile['background_name'], 'gathering': gathering}
        meta = {'gathering': gathering, 'gathering_started': time.time(), 'background_override': background,
                'selection_count': 0, 'last_selection': None, 'next_request': None,
                'active_gathering_profile': dict(profile, id=identifier) if profile else {},
                'start_gathering_background': bool(background)}
        with self.db:
            self.db.execute("UPDATE songs SET state='removed',detail='Archived by new gathering' WHERE state='waiting'")
            self.db.executemany('INSERT OR REPLACE INTO room_meta VALUES(?,?)',
                                [(key, json.dumps(value)) for key, value in meta.items()])
        self.retire_session_announcements()
        self.reset_timeline_runtime()
        self.spotify_request_verification = None
        self.enabled = False
        self.idle_ready = False
        self.background_armed = False
        self.background_pending = None
        self.background_message = ''
        self.reason = 'Handoff stopped by host.'
        self.error = ''
        return {'ok': True}

    def check_rules(self, song, device=None):
        rules = self.gathering_rules()
        blocklists = self.player_blocklists(self.device if device is None else device)
        if rules['block_explicit'] and song.get('explicit') is not False:
            raise f.Failure('Explicit tracks or tracks with unknown content rating are not allowed by the host.')
        limit = rules['max_minutes']
        if limit and (not song.get('duration_ms') or song['duration_ms'] > limit * 60000):
            raise f.Failure('This track exceeds the host track-length limit or has no verified duration.')
        blocked = {x.casefold() for x in blocklists['blocked_tracks']}
        if song['uri'].casefold() in blocked or song.get('name', '').casefold() in blocked:
            raise f.Failure('This track is blocked by the host.')
        artists = song.get('artist_names') or [song.get('artists', '')]
        if any(a.casefold() in {x.casefold() for x in blocklists['blocked_artists']} for a in artists):
            raise f.Failure('This artist is blocked by the host.')
        if rules['repeat_minutes']:
            if self.db.execute('SELECT 1 FROM requested_plays WHERE uri=? AND started>?', (song['uri'], time.time() - rules['repeat_minutes'] * 60)).fetchone():
                raise f.Failure('This song was played recently. Try another favorite.')

    def history_track(self, uri):
        row = self.db.execute('SELECT metadata FROM songs WHERE uri=? ORDER BY id DESC LIMIT 1', (uri,)).fetchone()
        return json.loads(row[0]) if row else None

    def submit(self, sid, uri, approved_limit=None):
        from local_player import LOCAL
        local = bool(LOCAL.fullmatch(str(uri)))
        if not f.TRACK.fullmatch(str(uri)) and not local:
            raise f.Failure('This track cannot be requested.')
        if local and not self.local_bound():
            raise f.Failure('The host must enable local playback for this room first.')
        if not self.accepting and not self.sessions.get(sid, {}).get('host'):
            raise f.Failure('The host has paused new requests.')
        favorite = self.db.execute('SELECT metadata FROM favorites WHERE uri=?', (uri,)).fetchone()
        song = self.catalog.get(uri) or (json.loads(favorite[0]) if favorite else self.history_track(uri))
        if local:
            indexed = None if self.player_index_needs_scan(self.local) else self.indexed_tracks(uri=uri).fetchone()
            song = json.loads(indexed['metadata']) if indexed else None
            if song and self.local_config.get('normalization_enabled'):
                if not self.local.call('loudness_check',uri=uri,target=self.local_config.get('loudness_target',-14),reference=self.local_config.get('normalized_volume',100)).get('ready'):
                    raise f.Failure('This file is waiting for loudness analysis. Scan the local library and request it once analyzed.')
        if not song:
            raise f.Failure('Search for this track first.')
        self.check_rules(song)
        if self.db.execute("SELECT id FROM songs WHERE uri=? AND state NOT IN ('past','removed')", (uri,)).fetchone():
            raise f.Failure('Already requested. Give it a vote instead.')
        guest = self.guest_id(sid)
        waiting = self.db.execute("SELECT count(*) FROM songs WHERE guest=? AND state='waiting'", (guest,)).fetchone()[0]
        limit = self.waiting_request_limit()['limit']
        if waiting >= limit:
            if not self.sessions.get(sid, {}).get('host'):
                raise f.Failure(f'You can have up to {limit} waiting requests.')
            if approved_limit != {'count': waiting, 'limit': limit}:
                return {'confirmation': {'count': waiting, 'limit': limit}}
        gathering = self.meta('gathering')
        first = not self.db.execute("SELECT 1 FROM songs WHERE guest=? AND gathering=? AND state!='removed'", (guest, gathering)).fetchone()
        name = self.guest_name(guest)
        requester = 'HOST - name not provided' if name == SHY and self.sessions.get(sid, {}).get('host') else name
        with self.db:
            row = self.db.execute('INSERT INTO songs(guest,uri,metadata,created,requested_by,gathering,guaranteed) VALUES(?,?,?,?,?,?,?)',
                                  (guest, uri, json.dumps(song), time.time(), requester, gathering, first))
            self.db.execute('INSERT INTO votes(song,guest,voter_name,created) VALUES(?,?,?,?)', (row.lastrowid, guest, name, time.time()))
        self.reserve_next()
        self.next_poll = 0

    def vote(self, sid, song):
        row = self.db.execute('SELECT state FROM songs WHERE id=?', (song,)).fetchone()
        if not row or row['state'] != 'waiting':
            raise f.Failure('This track is locked for playback.')
        guest = self.guest_id(sid)
        self.db.execute('INSERT OR IGNORE INTO votes(song,guest,voter_name,created) VALUES(?,?,?,?)', (song, guest, self.guest_name(guest), time.time()))
        self.db.commit()

    def observe_play(self, state, skipped=False):
        return self.observe_requested_play(state,skipped)

    def refresh_upcoming(self):
        if time.monotonic() < self.upcoming_due:
            return
        self.upcoming_due = time.monotonic() + 30
        from web_server import track
        try:
            data = self.api.call('/me/player/queue')
            items = [track(x) for x in data.get('queue', [])[:20]]
            repeated = any(a.get('uri') and a.get('uri') == b.get('uri') for a, b in zip(items, items[1:]))
            uninformative = repeated and len({item.get('uri') for item in items}) == 1
            self.spotify_upcoming = {'items': [] if uninformative else items, 'updated': time.time(), 'error': '',
                                     'warning': ('Spotify returned only repeated copies of one track. Upcoming order is unavailable.'
                                                 if uninformative else 'Spotify returned repeated tracks. Upcoming order may be inaccurate.' if repeated else '')}
        except f.Failure as error:
            self.spotify_upcoming['error'] = str(error)

    @staticmethod
    def playlist_summary(item):
        return {'id': item.get('id'), 'name': item.get('name') or 'Untitled playlist',
                'artists': (item.get('owner') or {}).get('display_name') or (item.get('owner') or {}).get('id', ''),
                'art': next((i.get('url', '') for i in item.get('images') or []), ''),
                'url': (item.get('external_urls') or {}).get('spotify', ''),
                'total': (item.get('items') or item.get('tracks') or {}).get('total'),
                'public': item.get('public')}

    def playlist_call(self, path, params=None):
        try:
            return self.api.call(path, params=params)
        except f.Failure as error:
            if error.status == 401:
                raise f.Failure('Spotify authorization expired. Reconnect Spotify from Host Desk.') from error
            if error.status == 403 or '403' in str(error):
                if path.endswith('/items'):
                    raise f.Failure('Spotify denied access to this playlist’s tracks. Following a playlist can make it visible in your library. To preview it or share its tracks with guests, use a playlist the connected account owns or collaborates on.') from error
                raise f.Failure('Spotify denied playlist access. Check which account is connected and its playlist permissions.', status=403) from error
            raise

    def sync_playlist_authorization(self):
        token_file = self.data / 'tokens.json'
        stat = token_file.stat() if token_file.exists() else None
        identity = (stat.st_ino, stat.st_mtime_ns) if stat else None
        if identity != self.playlist_auth_identity:
            self.playlist_details_cache.clear()
            self.playlist_cache.clear()
            self.playlist_auth_identity = identity

    def playlist_details(self, playlist_id, refresh=False):
        self.sync_playlist_authorization()
        cached = self.playlist_details_cache.get(playlist_id)
        if cached and not refresh and time.monotonic() < cached[0]:
            return cached[1]
        try:
            item = self.playlist_call('/playlists/' + playlist_id,
                                      {'fields': 'id,name,owner,images,external_urls,public,items(total)'})
        except f.Failure as error:
            if error.status not in (403, 404):
                raise
            item = {}
        if len(self.playlist_details_cache) >= 300:
            self.playlist_details_cache.clear()
        self.playlist_details_cache[playlist_id] = (time.monotonic() + 300, item)
        return item

    def restrict_playlists(self):
        return self.meta('restrict_playlists', True)

    def playlist_allowed(self, playlist_id):
        if not self.restrict_playlists():
            return True
        # Spotify's full playlist response only includes items for an owner or collaborator.
        # The simplified library response and collaborative flag alone do not prove access.
        item = self.playlist_details(playlist_id)
        return isinstance(item.get('items'), dict)

    def shared_playlists(self, host=False, refresh=False):
        rows = self.db.execute('SELECT id, metadata FROM shared_playlists ORDER BY created,id').fetchall()
        items = []
        updates = []
        for row in rows:
            saved = json.loads(row['metadata'])
            if not (refresh or self.restrict_playlists()):
                items.append(saved)
                continue
            details = self.playlist_details(row['id'], refresh=refresh)
            allowed = not self.restrict_playlists() or isinstance(details.get('items'), dict)
            if (allowed or host) and details.get('id'):
                summary = self.playlist_summary(details)
                updated = dict(saved, **{key: value for key, value in summary.items() if value not in ('', None)})
                if updated != saved:
                    updates.append((json.dumps(updated), row['id']))
                saved = updated
            if allowed or host:
                items.append(dict(saved, restricted=not allowed))
        if updates:
            with self.db:
                self.db.executemany('UPDATE shared_playlists SET metadata=? WHERE id=?', updates)
        return items

    def list_playlists(self, sid, query):
        if not self.sessions[sid]['host']:
            raise PermissionError('Host access required.')
        offset = int(query.get('offset', ['0'])[0])
        if not 0 <= offset <= 100000:
            raise f.Failure('Invalid playlist page.')
        text = query.get('q', [''])[0].strip()
        if len(text) > 150:
            raise f.Failure('Playlist search must be at most 150 characters.')
        if text:
            if offset > 990:
                raise f.Failure('No more search pages.')
            result = self.playlist_call('/search', {'q': text, 'type': 'playlist', 'limit': 10, 'offset': offset}).get('playlists', {})
            step = 10
        else:
            step = 10 if self.restrict_playlists() else 50
            result = self.playlist_call('/me/playlists', {'limit': step, 'offset': offset})
        shared = {r['id']: json.loads(r['metadata']) for r in self.db.execute('SELECT id, metadata FROM shared_playlists')}
        items = []
        artwork_updates = []
        for raw in result.get('items', []):
            if not raw or not raw.get('id') or not self.playlist_allowed(raw['id']):
                continue
            item = self.playlist_summary(raw)
            saved = shared.get(item['id'], {})
            detail = self.playlist_summary(self.playlist_details(item['id'])) if self.restrict_playlists() else {}
            item['art'] = detail.get('art') or item['art'] or saved.get('art', '')
            item['total'] = detail.get('total') if detail.get('total') is not None else item['total']
            if saved and item['art'] and saved.get('art') != item['art']:
                artwork_updates.append((json.dumps(dict(saved, art=item['art'])), item['id']))
            items.append(dict(item, enabled=item['id'] in shared))
        if artwork_updates:
            with self.db:
                self.db.executemany('UPDATE shared_playlists SET metadata=? WHERE id=?', artwork_updates)
        sizes = self.meta('background_playlist_sizes', {})
        updated = dict(sizes)
        for playlist in items:
            size = playlist['total']
            if type(size) is int and 0 < size <= 100000:
                updated[playlist['id']] = size
        if updated != sizes:
            self.set_meta('background_playlist_sizes', dict(list(updated.items())[-500:]))
        return {'items': items,
                'more': bool(result.get('next')) and offset + step <= (990 if text else 100000), 'next_offset': offset + step}

    def playlist_tracks(self, sid, playlist_id, offset=0):
        if not f.re.fullmatch(r'[A-Za-z0-9]{22}', playlist_id) or not 0 <= offset <= 100000:
            raise f.Failure('Invalid playlist or page.')
        shared = self.db.execute('SELECT metadata FROM shared_playlists WHERE id=?', (playlist_id,)).fetchone()
        host = self.sessions[sid]['host']
        if not host and not shared:
            raise PermissionError('This playlist is not enabled for guests.')
        if not self.playlist_allowed(playlist_id):
            raise f.Failure('This playlist is hidden by the owned and collaborative playlist setting.')
        self.sync_playlist_authorization()
        key = (playlist_id, offset)
        cached = self.playlist_cache.get(key)
        if cached and time.monotonic() < cached[0]:
            result = copy.deepcopy(cached[1])
        else:
            from web_server import track
            summary = json.loads(shared[0]) if shared else self.playlist_summary(self.playlist_details(playlist_id))
            if not summary['id']:
                raise f.Failure('Spotify did not return this playlist.')
            page = self.playlist_call('/playlists/' + playlist_id + '/items', {'limit': 50, 'offset': offset})
            items = []
            for entry in page.get('items', []):
                raw = (entry or {}).get('item') or (entry or {}).get('track')
                if not raw:
                    items.append({'name': 'Unavailable track', 'artists': '', 'requestable': False, 'reason': 'Spotify did not return this item.'})
                    continue
                local = bool(entry.get('is_local') or raw.get('is_local') or str(raw.get('uri', '')).startswith('spotify:local:'))
                song = track(raw)
                requestable = not local and bool(f.TRACK.fullmatch(str(song['uri']))) and raw.get('is_playable') is not False
                items.append(dict(song, is_local=local, requestable=requestable,
                                  reason='Local file · Soloist playback not verified' if local else ('' if requestable else 'Unavailable or not a supported music track')))
            result = {'playlist': summary, 'items': items, 'more': bool(page.get('next')) and offset + 50 <= 100000,
                      'next_offset': offset + 50}
            if len(self.playlist_cache) >= 100:
                self.playlist_cache.clear()
            self.playlist_cache[key] = (time.monotonic() + 30, copy.deepcopy(result))
        if len(self.catalog) > 2000:
            self.catalog.clear()
        for song in result['items']:
            if song.get('requestable'):
                song['house_favorite'] = bool(self.db.execute('SELECT 1 FROM favorites WHERE uri=?', (song['uri'],)).fetchone())
                self.catalog[song['uri']] = song
        return result

    def favorites(self):
        return [dict(json.loads(r['metadata']), plays=r['plays']) for r in self.db.execute('''
          SELECT f.*, (SELECT count(*) FROM requested_plays p WHERE p.uri=f.uri AND p.qualified=1) AS plays
          FROM favorites f ORDER BY plays DESC, f.created,f.uri''')]

    def stats(self, period, sid):
        zone = ZoneInfo(self.room['timezone'])
        now = datetime.now(zone)
        cutoffs = {'tonight': self.meta('gathering_started'), 'week': (now - timedelta(days=7)).timestamp(),
                   'month': now.replace(day=1,hour=0,minute=0,second=0,microsecond=0).timestamp(), 'all': 0}
        if period not in cutoffs:
            raise f.Failure('Unknown stats period.')
        since = cutoffs[period]
        rows = self.db.execute('SELECT * FROM requested_plays WHERE started>=? ORDER BY started DESC LIMIT 100', (since,)).fetchall()
        recent = [dict(json.loads(r['metadata']), requested_by=r['requester'] or 'Background music', started=r['started'],
                       outcome=r['outcome'], qualified=bool(r['qualified'])) for r in rows]
        top = [dict(json.loads(r['metadata']), plays=r['plays']) for r in self.db.execute('''
          SELECT uri,metadata,count(*) AS plays FROM requested_plays WHERE started>=? AND qualified=1
          GROUP BY uri ORDER BY plays DESC,uri LIMIT 40''', (since,))]
        users = {r['requester']: {'name':r['requester'], 'plays':r['plays'], 'votes':0} for r in self.db.execute('''
          SELECT requester,count(*) AS plays FROM requested_plays WHERE started>=? AND qualified=1 AND requester!='' AND requester!=?
          GROUP BY requester''', (since, SHY))}
        favorites = [dict(json.loads(r['metadata']), votes=r['votes']) for r in self.db.execute('''
          SELECT s.uri,s.metadata,count(*) AS votes FROM songs s JOIN votes v ON v.song=s.id
          WHERE v.created>=? AND v.guest!=s.guest GROUP BY s.uri ORDER BY votes DESC,s.uri LIMIT 40''', (since,))]
        for r in self.db.execute('''
          SELECT s.requested_by,count(*) AS votes FROM songs s JOIN votes v ON v.song=s.id
          WHERE v.created>=? AND v.guest!=s.guest AND s.requested_by!='' AND s.requested_by!=? GROUP BY s.requested_by''', (since, SHY)):
            users.setdefault(r['requested_by'], {'name': r['requested_by'], 'plays': 0, 'votes': 0})['votes'] = r['votes']
        crowd = [dict(json.loads(r['metadata']), supporters=r['supporters']) for r in self.db.execute('''
          SELECT s.uri,s.metadata,count(DISTINCT v.guest) AS supporters FROM songs s JOIN votes v ON v.song=s.id
          WHERE v.created>=? AND v.guest!=s.guest GROUP BY s.uri ORDER BY supporters DESC,s.uri LIMIT 40''', (since,))]
        discovery = [dict(json.loads(r['metadata']), requested_by=r['requested_by'] or SHY, votes=r['votes']) for r in self.db.execute('''
          SELECT s.*,count(*) AS votes FROM songs s JOIN votes v ON v.song=s.id
          WHERE v.created>=? AND v.guest!=s.guest
            AND EXISTS(SELECT 1 FROM requested_plays p WHERE p.song=s.id AND p.qualified=1)
            AND NOT EXISTS(SELECT 1 FROM requested_plays p WHERE p.uri=s.uri AND p.started<s.created AND p.qualified=1)
          GROUP BY s.id ORDER BY votes DESC,s.created LIMIT 1''', (since,))]
        mine = [dict(json.loads(r['metadata']), state=r['state'], requested=r['created'], votes=r['votes']) for r in self.db.execute('''
          SELECT s.*,count(v.guest) AS votes FROM songs s LEFT JOIN votes v ON v.song=s.id
          WHERE s.guest=? AND s.created>=? GROUP BY s.id ORDER BY s.created DESC LIMIT 100''', (self.guest_id(sid), since))]
        reactions = self.db.execute('SELECT count(*) FROM reactions r JOIN requested_plays p ON p.id=r.play WHERE p.started>=?', (since,)).fetchone()[0]
        host = self.sessions[sid]['host']
        saved = {row[0] for row in self.db.execute('SELECT uri FROM favorites')} if host else set()
        from local_player import LOCAL
        eligibility = {}
        for song in (*recent, *top, *favorites, *crowd, *discovery, *mine):
            uri = song.get('uri') or ''
            if uri not in eligibility:
                local = bool(LOCAL.fullmatch(uri))
                indexed = local and self.indexed_tracks(uri=uri).fetchone()
                eligibility[uri] = bool(f.TRACK.fullmatch(uri) or indexed), local
            eligible, local = eligibility[uri]
            song['requestable'] = eligible and (not local or self.local_bound())
            if host:
                song.update(favorite_eligible=eligible, house_favorite=uri in saved)
        return {'recent': recent[:100], 'top': top, 'votes': favorites, 'crowd': crowd, 'discovery': discovery,
                'users': sorted(users.values(), key=lambda x: (-x['plays'], -x['votes'], x['name'])),
                'mine': mine, 'recap': {'plays': self.db.execute('SELECT count(*) FROM requested_plays WHERE started>=? AND qualified=1', (since,)).fetchone()[0],
                                      'guests': self.db.execute('SELECT count(DISTINCT guest) FROM songs WHERE created>=?', (since,)).fetchone()[0],
                                      'reactions': reactions}, 'truncated': False}

    def room_state(self, sid):
        announcement = self.meta('latest_announcement', {})
        guest = self.guest_id(sid)
        profile = self.db.execute('SELECT * FROM guests WHERE id=?', (guest,)).fetchone()
        current = self.db.execute("SELECT id FROM requested_plays WHERE outcome='observing' ORDER BY id DESC LIMIT 1").fetchone()
        reactions = []
        if current:
            reactions = [dict(r) for r in self.db.execute('SELECT reaction,count(*) AS count FROM reactions WHERE play=? GROUP BY reaction', (current['id'],))]
        now = dict(self.now) if self.now else None
        if now:
            owner = self.db.execute("SELECT s.requested_by FROM songs s JOIN request_attempts a ON a.song=s.id WHERE s.uri=? AND s.state='playing' AND a.confirmed=1 ORDER BY s.id DESC LIMIT 1", (now['uri'],)).fetchone()
            if owner:
                now['requested_by'] = owner[0] or SHY
        host = self.sessions.get(sid, {}).get('host')
        if host and now:
            from local_player import LOCAL
            uri = now.get('uri') or ''
            now['favorite_eligible'] = bool(f.TRACK.fullmatch(uri) or LOCAL.fullmatch(uri))
            now['house_favorite'] = bool(self.db.execute('SELECT 1 FROM favorites WHERE uri=?', (uri,)).fetchone())
        welcomes = self.meta('player_welcomes', {})
        player_names = self.meta('player_names', {})
        aliases = self.meta('player_aliases', {})
        player_name = aliases.get(self.device) or player_names.get(self.device)
        headline_modes = self.meta('player_main_headline', {})
        use_main = not self.device or headline_modes.get(self.device, False)
        custom_welcome = welcomes.get(self.device, '').strip()
        welcome = None if use_main else custom_welcome or ('Welcome to ' + player_name if player_name else None)
        maintenance = self.meta('soloist_update_status', {}) if host else {}
        expires = (maintenance.get('installed') or {}).get('expires_at') if maintenance.get('device') == self.device else None
        warn_days = self.meta('soloist_update_schedule', {}).get('warn_days', 14) if host else 14
        expiry_warning = expires if type(expires) in (float, int) and 0 < expires <= time.time() + warn_days * 86400 else None
        wifi = self.meta('guest_wifi', {})
        return {'welcome_headline': welcome,
                'session_active': self.session_started or self.enabled,
                'guest_wifi_available': bool(wifi.get('ssid')),
                'guest_wifi_popup': {
                    'title': wifi.get('popup_title') or 'Join the Wi-Fi network',
                    'instructions': wifi.get('popup_instructions') or
                        'Scan this code with your phone’s camera to join the network used by UnicornTunes.',
                },
                'guest_wifi_settings': {key:wifi[key] for key in ('ssid','security','popup_title','popup_instructions') if key in wifi} if host else {},
                'soloist_recovery': self.soloist_recovery_status() if host else {},
                'player_auto_start': self.meta('player_auto_start', {}) if host else {},
                'player_names': dict(player_names, **aliases) if host else {},
                'player_aliases': aliases if host else {},
                'player_settings_visibility': self.meta('player_settings_visibility', {}) if host else {},
                'boot_start_status': {
                    device: dict(status, message=status.get('message', '').replace('Pine64', self.player_display_name(device)))
                    for device, status in self.meta('boot_start_status', {}).items()
                } if host else {},
                'soloist_expiry_warning': expiry_warning,
                'soloist_schedule_messages': self.meta('soloist_update_schedule_messages', {}) if host else {},
                'guest_library': {'device':self.device, 'name':player_name} if self.local_bound() else None,
                'player_welcomes': welcomes if host else {},
                'player_main_headline': headline_modes if host else {},
                'player_background_shuffle': self.meta('player_background_shuffle', {}) if host else {},
                'shutdown_progress': self.visible_shutdown_progress() if host else {},
                'end_session_device': self.end_session_device() if host else None,
                'ended_session': self.visible_ended_session() if host else {},
                'shutdown_shortcut_players': sorted(self.shutdown_shortcut_credentials()) if host else [],
                'player_spotify_levels': {device:entry['volume'] for device, entry in self.meta('player_spotify_volume', {}).items()} if host else {},
                'restrict_playlists': self.restrict_playlists() if host else None,
                'restricted_background_playlists': [
                    'spotify:playlist:' + playlist_id
                    for playlist_id, (expires, item) in self.playlist_details_cache.items()
                    if expires > time.monotonic() and not isinstance(item.get('items'), dict)
                ] if host and self.restrict_playlists() else [],
                'player_shortcut_links': self.meta('player_shortcut_links', {}) if host else {},
                'player_accents': self.meta('player_welcome_accents', {}) if host else {},
                'headline_accent': self.meta('player_welcome_accents', {}).get(self.device, '')
                    if not use_main and custom_welcome else self.room.get('headline_accent', '') if use_main else player_name or '',
                'soloist_update_schedule': self.meta('soloist_update_schedule', {}) if host else {},
                'background_music': self.background_state() if self.sessions.get(sid, {}).get('host') else None, 'now': now, 'profile': {'name': profile['name'] if profile else SHY, 'named': bool(profile and profile['named'])},
                'local_player': self.local_connection_state(self.local) if host else None,
                'local_players': {p.config['device']:self.local_connection_state(p)
                                  for p in [self.primary_local, *self.additional_locals.values()] if p.config.get('device')} if host else {},
                'room': dict(self.room, **self.gathering_rules()),
                'gathering_profiles': self.meta('gathering_profiles', {}) if host else {},
                'announcement_voices': {
                    'catalog': announcement_audio.catalog(), 'enabled': self.announcement_voices(),
                    'google_configured': announcement_audio.configured(),
                } if host else {},
                'announcement_filenames': self.meta('announcement_filenames', {}) if host else {},
                'announcement_library': self.meta('announcement_library', {}) if host else {},
                'latest_announcement': ({'name': announcement['name'], 'played_at': announcement['played_at']}
                                        if announcement.get('gathering') == self.meta('gathering') else None),
                'announcement_playback': self.announcement_state() if host else {},
                'timeline_playback': self.timeline_state() if host else {},
                'active_gathering': self.meta('active_gathering_profile', {}) if host else {},
                'guest_controls': self.gathering_guest_controls(),
                'waiting_request_limit': self.waiting_request_limit(),
                'playback_helper_maintenance': self.playback_maintenance_state() if host else {},
                'library_helper_maintenance': self.library_maintenance_state() if host else {},
                'local_library_roles': self.meta('local_library_roles', {}) if host else {},
                'local_library_verified': {device:self.library_helper_verified(device)
                                           for device in self.meta('local_library_verified', {})} if host else {},
                'playback_helpers_verified': {device:self.playback_helper_verified(device)
                                              for device in self.meta('playback_helpers_verified', {})} if host else {},
                'player_waiting_limits': self.meta('player_waiting_limits', {}) if host else {},
                'player_blocklists': self.meta('player_blocklists', {}) if host else {},
                'version': os.environ.get('UNICORNTUNES_VERSION', '0.3.0-dev'),
                'spotify_upcoming': self.spotify_upcoming, 'play_id': current['id'] if current else None,
                'reactions': reactions, 'liked': bool(current and self.db.execute('SELECT 1 FROM reactions WHERE play=? AND guest=?',(current['id'],guest)).fetchone()), 'history_cleanup': self.meta('history_cleanup',{}) if self.sessions.get(sid,{}).get('host') else None, 'background': bool(self.now and not self.db.execute("SELECT 1 FROM songs WHERE state='playing'").fetchone()),
                'gathering': self.meta('gathering'), 'presets': PRESETS if self.sessions.get(sid, {}).get('host') else {}}

    def room_action(self, sid, route, body):
        guest = self.guest_id(sid)
        if route == '/api/profile':
            name = str(body.get('name', '')).strip()[:48]
            kiosk = self.sessions[sid].get('kiosk', False)
            self.db.execute('INSERT OR REPLACE INTO guests VALUES(?,?,?)',
                            (guest, name or ('Kiosk User' if kiosk else SHY), int(bool(name) or not kiosk)))
            self.db.commit()
        elif route == '/api/guest/switch':
            # Returning a new token makes switching on a shared tablet distinct from renaming a person.
            token = self.attach_guest(sid, '')
            self.sessions[sid]['kiosk'] = body.get('kiosk') is True
            if self.sessions[sid]['kiosk']:
                self.db.execute('UPDATE guests SET name=?,named=0 WHERE id=?', ('Kiosk User', self.guest_id(sid)))
                self.db.commit()
            return {'ok': True, '_guest_token': token}
        elif route == '/api/react':
            play = self.db.execute("SELECT id FROM requested_plays WHERE outcome='observing' ORDER BY id DESC LIMIT 1").fetchone()
            reaction = body.get('reaction')
            if play and 'play' in body and body['play']!=play['id']:
                raise f.Failure('The song changed. Refresh before liking the next one.')
            if not play or reaction not in ('like','love','fire','great-pick'):
                raise f.Failure('Choose a reaction to the current song.')
            self.db.execute('INSERT OR REPLACE INTO reactions VALUES(?,?,?)', (play['id'], guest, 'like'))
            self.db.commit()
        elif route == '/api/host/history-reset':
            return self.reset_play_history()
        elif route == '/api/host/playlist':
            playlist_id = str(body.get('id', ''))
            if not f.re.fullmatch(r'[A-Za-z0-9]{22}', playlist_id):
                raise f.Failure('Invalid playlist ID.')
            if body.get('remove'):
                self.db.execute('DELETE FROM shared_playlists WHERE id=?', (playlist_id,))
            else:
                # Verify contents access before exposing private playlist details to guests.
                data = self.playlist_tracks(sid, playlist_id)
                if self.db.execute('SELECT count(*) FROM shared_playlists').fetchone()[0] >= 100 and not self.db.execute('SELECT 1 FROM shared_playlists WHERE id=?', (playlist_id,)).fetchone():
                    raise f.Failure('At most 100 guest playlists can be enabled.')
                self.db.execute('INSERT OR REPLACE INTO shared_playlists VALUES(?,?,?)',
                                (playlist_id, json.dumps(data['playlist']), time.time()))
            self.db.commit()
        elif route == '/api/host/playlist-restriction':
            if not isinstance(body.get('enabled'), bool):
                raise f.Failure('Invalid playlist restriction setting.')
            self.set_meta('restrict_playlists', body['enabled'])
            self.playlist_details_cache.clear()
            self.playlist_cache.clear()
        elif route == '/api/host/refresh-shared-playlists':
            return {'items': self.shared_playlists(host=True, refresh=True)}
        elif route == '/api/host/favorite':
            uri = body.get('uri')
            if body.get('remove'):
                self.db.execute('DELETE FROM favorites WHERE uri=?', (uri,))
            else:
                from local_player import LOCAL
                if LOCAL.fullmatch(str(uri)):
                    row = self.indexed_tracks(uri=uri).fetchone()
                    song = json.loads(row['metadata']) if row else self.catalog.get(uri)
                elif f.TRACK.fullmatch(str(uri)):
                    song = self.catalog.get(uri) or self.history_track(uri)
                else:
                    song = None
                if not song and self.now and self.now.get('uri') == uri and (
                        f.TRACK.fullmatch(str(uri)) or LOCAL.fullmatch(str(uri))):
                    song = {key: value for key, value in self.now.items()
                            if key not in ('playing', 'progress_ms', 'requested_by')}
                if not song:
                    raise f.Failure('Search for this song first.')
                self.db.execute('INSERT OR IGNORE INTO favorites VALUES(?,?,?)', (uri, json.dumps(song), time.time()))
            self.db.commit()
        elif route == '/api/host/gathering-profile':
            return self.save_gathering_profile(body)
        elif route == '/api/host/gathering-rules':
            if body.get('gathering') != self.meta('gathering'):
                raise f.Failure('The gathering changed. Reopen its settings.')
            values = rule_settings(body, GATHERING_RULES)
            active = self.meta('active_gathering_profile', {})
            if active:
                self.set_meta('active_gathering_profile', dict(active, rules=dict(active['rules'], **values)))
            else:
                proposal = dict(self.room, **values)
                f.private_write(self.data / 'room.json', proposal)
                self.room = proposal
        elif route == '/api/host/player-alias':
            device, value = body.get('device'), body.get('name')
            names = self.meta('player_names', {})
            if not isinstance(device, str) or device not in names:
                raise f.Failure('Refresh players and select a playback device first.')
            if not isinstance(value, str) or len(value.strip()) > 100:
                raise f.Failure('Use a player alias of up to 100 characters.')
            alias = value.strip()
            aliases = self.meta('player_aliases', {})
            if alias and alias != names[device]:
                aliases[device] = alias
            else:
                aliases.pop(device, None)
            self.set_meta('player_aliases', aliases)
            return {'name': aliases.get(device, names[device])}
        elif route == '/api/host/player-waiting-limit':
            device = body.get('device')
            if not isinstance(device, str) or not device or len(device) > 200:
                raise f.Failure('Choose a playback device first.')
            saved = self.meta('player_waiting_limits', {})
            saved[device] = rule_settings(body, ('waiting_limit',)).get('waiting_limit')
            self.set_meta('player_waiting_limits', saved)
        elif route == '/api/host/player-blocklists':
            device = body.get('device')
            if not isinstance(device, str) or not device or len(device) > 200:
                raise f.Failure('Choose a playback device first.')
            saved = self.meta('player_blocklists', {})
            saved[device] = dict(self.player_blocklists(device), **rule_settings(body, BLOCKLISTS))
            self.set_meta('player_blocklists', saved)
        elif route == '/api/host/config':
            proposal = copy.deepcopy(self.room)
            if body.get('defaults'):
                proposal['copy'] = dict(COPY)
                proposal['headline_accent'] = ''
            for key in ('fair_queue', 'block_explicit'):
                if key in body:
                    if not isinstance(body[key], bool):
                        raise f.Failure('Invalid switch setting.')
                    proposal[key] = body[key]
            for key in ('max_minutes', 'repeat_minutes'):
                if key in body:
                    value = int(body[key])
                    if not 0 <= value <= 1440:
                        raise f.Failure('Limits must be between 0 and 1440 minutes.')
                    proposal[key] = value
            for key in ('blocked_tracks', 'blocked_artists', 'theme_searches'):
                if key in body:
                    if not isinstance(body[key], list) or len(body[key]) > 100:
                        raise f.Failure('Use at most 100 entries.')
                    proposal[key] = [str(v).strip()[:150] for v in body[key] if str(v).strip()]
            if 'theme' in body:
                proposal['theme'] = str(body['theme']).strip()[:100]
            if 'timezone' in body:
                try:
                    ZoneInfo(str(body['timezone']))
                except (KeyError, ValueError):
                    raise f.Failure('Unknown timezone.')
                proposal['timezone'] = str(body['timezone'])
            if 'copy' in body:
                if not isinstance(body['copy'], dict):
                    raise f.Failure('Invalid copy settings.')
                for key in COPY:
                    if key in body['copy']:
                        proposal['copy'][key] = str(body['copy'][key])[:300]
            if 'headline_accent' in body:
                accent = str(body['headline_accent'])[:300]
                proposal['headline_accent'] = accent if accent in proposal['copy']['headline'] else ''
            # Rules affect future selections too. Host can remove newly blocked waiting tracks explicitly.
            f.private_write(self.data / 'room.json', proposal)
            self.room = proposal
        elif route in ('/api/host/player-welcome', '/api/host/player-auto-start', '/api/host/player-headline-mode', '/api/host/player-background-shuffle', '/api/host/player-shortcut-links'):
            device = body.get('device')
            self.require_settings_player(device)
            if route.endswith('shortcut-links'):
                links = {}
                for key in ('shortcut', 'guide'):
                    value = body.get(key, '')
                    if not isinstance(value, str) or len(value) > 2048:
                        raise f.Failure('Enter a valid HTTPS link.')
                    value = value.strip()
                    if not value:
                        continue
                    parsed = urlsplit(value)
                    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None or
                            '\\' in value or any(char.isspace() or ord(char) < 32 for char in value)):
                        raise f.Failure('Enter a valid HTTPS link.')
                    if key == 'shortcut' and (parsed.netloc != 'www.icloud.com' or
                            not f.re.fullmatch(r'/shortcuts/[a-zA-Z0-9]+/?', parsed.path) or
                            parsed.query or parsed.fragment):
                        raise f.Failure('Paste the iCloud link from the shortcut’s Share menu.')
                    links[key] = value
                saved = self.meta('player_shortcut_links', {})
                if links:
                    saved[device] = links
                else:
                    saved.pop(device, None)
                self.set_meta('player_shortcut_links', saved)
                return {'ok': True}
            if route in ('/api/host/player-headline-mode', '/api/host/player-background-shuffle'):
                enabled = body.get('enabled')
                if type(enabled) is not bool:
                    raise f.Failure('Choose whether to enable this setting.')
                key = 'player_main_headline' if route.endswith('headline-mode') else 'player_background_shuffle'
                values = self.meta(key, {})
                values[device] = enabled
                self.set_meta(key, values)
                return {'ok':True}
            if route.endswith('auto-start'):
                enabled = body.get('enabled')
                if type(enabled) is not bool:
                    raise f.Failure('Choose whether this player should start at power-on.')
                self.set_meta('player_auto_start', dict(self.meta('player_auto_start', {}), **{device:enabled}))
                return {'ok':True}
            values = self.meta('player_welcomes', {})
            accents = self.meta('player_welcome_accents', {})
            value = str(body.get('welcome', '')).strip()[:300]
            accents.pop(device, None)
            if body.get('restore'):
                values.pop(device, None)
            else:
                values[device] = value
                accent = str(body.get('accent', ''))[:300]
                if accent and accent in value:
                    accents[device] = accent
            self.set_meta('player_welcomes', values)
            self.set_meta('player_welcome_accents', accents)
        elif route == '/api/host/location':
            name, device = str(body.get('name', '')).strip()[:60], str(body.get('device', ''))
            if not name:
                raise f.Failure('Enter a location name.')
            proposal = copy.deepcopy(self.room)
            if body.get('remove'):
                proposal['locations'].pop(name, None)
            else:
                devices = self.api.call('/me/player/devices').get('devices', [])
                if not any(d.get('id') == device and not d.get('is_restricted') for d in devices):
                    raise f.Failure('Choose an available player.')
                if len(proposal['locations']) >= 20 and name not in proposal['locations']:
                    raise f.Failure('At most 20 saved locations.')
                proposal['locations'][name] = device
            f.private_write(self.data / 'room.json', proposal)
            self.room = proposal
        elif route == '/api/host/gathering':
            return self.begin_gathering(body)
        else:
            return None
        return {'ok': True}
