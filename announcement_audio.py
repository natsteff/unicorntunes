"""Host-only announcement preparation and server-side MP3 storage."""
import base64
import binascii
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from secrets import token_hex
from threading import Event, Lock, Thread
from zoneinfo import ZoneInfo

from foxtunes import Failure


# Cloud voices are alternatives in the same locale. Browser voice names are
# not Cloud TTS identifiers, and Apple voices have no Cloud mapping.
VOICES = {
    'google-us': ('Google US English', 'en-US', 'en-US-Neural2-F'),
    'samantha': ('Samantha', 'en-US', ''),
    'bad-news': ('Bad News', 'en-US', ''),
    'daniel': ('Daniel', 'en-GB', ''),
    'google-uk-female': ('Google UK English Female', 'en-GB', 'en-GB-Neural2-A'),
    'google-uk-male': ('Google UK English Male', 'en-GB', 'en-GB-Neural2-B'),
    'google-br': ('Google português do Brasil', 'pt-BR', 'pt-BR-Chirp3-HD-Sulafat'),
}
MAX_AUDIO_BYTES = 2 * 1024 * 1024
AUDIO_ID = re.compile(r'[a-f0-9]{64}')
generation_lock = Lock()


def catalog():
    return [{'id': key, 'name': name, 'language': language, 'cloud_voice': cloud_voice}
            for key, (name, language, cloud_voice) in VOICES.items()]


def configured():
    return bool(os.environ.get('GOOGLE_APPLICATION_CREDENTIALS'))


def audio_id(voice, text):
    cloud_voice = VOICES[voice][2]
    return hashlib.sha256(json.dumps([voice, cloud_voice, 'MP3', text]).encode()).hexdigest()


def audio_path(data, identifier):
    if not isinstance(identifier, str) or not AUDIO_ID.fullmatch(identifier):
        raise LookupError('Announcement audio not found.')
    return data / 'announcement-audio' / (identifier + '.mp3')


def mp3_filename(value):
    if not isinstance(value, str):
        return ''
    name = value.replace('\\', '/').rsplit('/', 1)[-1]
    if 4 < len(name) <= 255 and name.lower().endswith('.mp3') and all(character.isprintable() for character in name):
        return name
    return ''


def is_mp3(audio):
    return bool(audio and len(audio) <= MAX_AUDIO_BYTES and (
        audio.startswith(b'ID3') or (len(audio) >= 2 and audio[0] == 255 and audio[1] & 224 == 224)
    ))


def store(data, identifier, audio):
    store_file(audio_path(data, identifier), audio)


def store_file(path, audio):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        try:
            pending.write(audio)
            pending.close()
            os.replace(pending.name, path)
        finally:
            if os.path.exists(pending.name):
                os.unlink(pending.name)


def prepared_audio_path(data, identifier, *, analyze=False):
    source = audio_path(data, identifier)
    prepared = source.with_suffix('.level-v1.mp3')
    if prepared.is_file():
        return prepared
    if not analyze or not shutil.which('ffmpeg') or not source.is_file():
        return source
    command = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'info', '-threads', '1',
               '-filter_threads', '1', '-i', str(source), '-map', '0:a:0', '-t', '90']
    try:
        duration = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                   '-of', 'default=nw=1:nk=1', str(source)], capture_output=True,
                                  text=True, timeout=5, check=True)
        if not 0 < float(duration.stdout.strip()) <= 90:
            return source
        result = subprocess.run(command + ['-af', 'loudnorm=I=-16:TP=-2:LRA=50:print_format=json',
                                           '-f', 'null', '-'], capture_output=True, text=True, timeout=15, check=True)
        measurement = json.JSONDecoder().raw_decode(result.stderr[result.stderr.rfind('{'):])[0]
        loudness, peak = (float(measurement[key]) for key in ('input_i', 'input_tp'))
        if not math.isfinite(loudness) or not math.isfinite(peak):
            return source
        # Leave headroom for MP3 encoding and bound amplification of very quiet sources.
        gain = min(18, -16 - loudness, -3 - peak)
        if abs(gain) < .25:
            store_file(prepared, source.read_bytes())
            return prepared
        rendered = subprocess.run(command + ['-af', f'volume={gain:.2f}dB', '-ar', '48000',
                                             '-b:a', '128k', '-f', 'mp3', 'pipe:1'],
                                  capture_output=True, timeout=15, check=True).stdout
        if is_mp3(rendered):
            store_file(prepared, rendered)
            return prepared
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    return source


def upload(data, audio):
    if not is_mp3(audio):
        raise Failure('Choose an MP3 announcement up to 2 MiB.')
    identifier = hashlib.sha256(audio).hexdigest()
    store(data, identifier, audio)
    prepared_audio_path(data, identifier, analyze=True)
    return {'audio_id': identifier}


def google_mp3(text, language, cloud_voice):
    import google.auth
    from google.auth.exceptions import GoogleAuthError
    from google.auth.transport.requests import AuthorizedSession
    from requests.exceptions import RequestException

    try:
        credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/cloud-platform'])
        with AuthorizedSession(credentials) as session:
            with session.post('https://texttospeech.googleapis.com/v1/text:synthesize', json={
                'input': {'text': text},
                'voice': {'languageCode': language, 'name': cloud_voice},
                'audioConfig': {'audioEncoding': 'MP3'},
            }, timeout=15, max_allowed_time=30, stream=True) as response:
                if response.status_code != 200:
                    raise Failure(f'Google Cloud Text-to-Speech returned HTTP {response.status_code}. Check credentials, billing and API access.')
                raw = bytearray()
                for chunk in response.iter_content(65536):
                    raw.extend(chunk)
                    if len(raw) > MAX_AUDIO_BYTES * 2:
                        raise Failure('The generated announcement is too large.')
        audio = base64.b64decode(json.loads(raw)['audioContent'], validate=True)
    except (GoogleAuthError, RequestException, KeyError, TypeError, ValueError, binascii.Error) as error:
        raise Failure('Google Cloud could not generate the announcement. Check the Docker credentials and connection.') from error
    if not is_mp3(audio):
        raise Failure('Google Cloud did not return a supported MP3.')
    return audio


def prepare(data, voice, text):
    _, language, cloud_voice = VOICES[voice]
    if not cloud_voice:
        raise Failure('This voice is available for browser preview only. Choose a Google voice to generate an MP3.')
    identifier = audio_id(voice, text)
    path = audio_path(data, identifier)
    if path.is_file():
        prepared_audio_path(data, identifier, analyze=True)
        return {'audio_id': identifier}
    if not configured():
        raise Failure('Configure Google Cloud Text-to-Speech credentials on the Docker server first.')
    if not generation_lock.acquire(blocking=False):
        raise Failure('An announcement is being generated. Try again when it finishes.')
    try:
        if not path.is_file():
            store(data, identifier, google_mp3(text, language, cloud_voice))
        prepared_audio_path(data, identifier, analyze=True)
        return {'audio_id': identifier}
    finally:
        generation_lock.release()


class AnnouncementSession:
    def __init__(self, data, device, gathering, provider, entries, now):
        self.token = token_hex(12)
        self.device, self.gathering, self.provider = device, gathering, provider
        self.cancelled, self.immediate_done = Event(), Event()
        self.entries = {index:entry for index, entry in entries}
        self.states = {index:'Waiting to transfer' for index in self.entries}
        self.ready = {}
        self.immediate = {index for index, entry in entries if entry.get('time') == now}
        self.active = None
        Thread(target=self.transfer, args=(data, entries), daemon=True).start()

    def transfer(self, data, entries):
        transferred = set()
        try:
            for index, entry in entries:
                if self.cancelled.is_set():
                    break
                if not any(self.states[key] == 'Waiting to transfer' for key in self.immediate):
                    self.immediate_done.set()
                try:
                    self.ready[index] = self.stage(data, entry.get('audio_id'), transferred)
                    self.states[index] = 'Ready on the player'
                except (LookupError, FileNotFoundError):
                    self.states[index] = 'Skipped: the saved announcement is missing.'
                except (Failure, OSError) as error:
                    message = str(error)
                    if 'Unknown action' in message:
                        message = 'Update the MPD helper to play announcements.'
                    self.states[index] = 'Skipped: ' + message
            self.immediate_done.set()
            if self.provider and self.provider.config.get('enabled'):
                self.cancelled.wait()
        finally:
            self.immediate_done.set()
            if self.provider and self.provider.config.get('enabled'):
                try:
                    self.provider.call('announcement_cleanup', session=self.token)
                except Failure:
                    pass

    def stage(self, data, identifier, transferred):
        if not self.provider or not self.provider.config.get('enabled'):
            raise Failure('This player has no linked MPD helper.')
        with prepared_audio_path(data, identifier, analyze=True).open('rb') as stream:
            audio = stream.read(MAX_AUDIO_BYTES + 1)
        if not is_mp3(audio):
            raise Failure('The saved MP3 is invalid or too large.')
        digest = hashlib.sha256(audio).hexdigest()
        if digest not in transferred:
            result = self.provider.call('announcement_stage', session=self.token, id=digest,
                                        size=len(audio), audio=audio)
            if result.get('ready') is not True:
                raise Failure('The player did not verify the announcement.')
            transferred.add(digest)
        return digest


class AnnouncementPlayback:
    announcement_session = None
    announcement_notice = ''

    def prepare_session_announcements(self, device, provider):
        profile = self.meta('active_gathering_profile', {})
        timeline = profile.get('timeline', {})
        entries = [(index, entry) for index, entry in enumerate(timeline.get('entries', []))
                   if entry.get('action') in ('upload_announcement','reuse_announcement','speak_announcement')]
        if not timeline.get('enabled'):
            entries = []
        gathering = self.meta('gathering')
        previous = self.announcement_session
        if (previous and previous.device == device and previous.gathering == gathering
                and previous.provider is provider):
            return
        self.retire_session_announcements()
        self.announcement_notice = ''
        if not entries and not (timeline.get('enabled') and any(
            entry.get('track_uri','').startswith('local:') for entry in timeline.get('entries', [])
        )):
            return
        now = datetime.now(ZoneInfo(self.room['timezone'])).strftime('%H:%M')
        # Same-minute cues are immediate. Future timed clips and manual
        # entries follow in chronological and explicit editor order.
        entries.sort(key=lambda row: (row[1].get('time','') != now, row[1].get('time') or '99:99', row[0]))
        session = AnnouncementSession(self.data, device, gathering, provider, entries, now)
        self.announcement_session = session
        if session.immediate and not session.immediate_done.wait(7):
            self.announcement_notice = 'Session started while an immediate announcement was still transferring. Skip it if it is unavailable when needed.'

    def retire_session_announcements(self):
        session = self.announcement_session
        if session:
            session.cancelled.set()
            self.announcement_session = None

    def announcement_state(self):
        session = self.announcement_session
        return {'device': session.device, 'gathering': session.gathering, 'entries': dict(session.states),
                'playing': bool(session.active), 'notice':self.announcement_notice} if session else {}

    def play_saved_announcement(self, body):
        device, gathering = body.get('device'), body.get('gathering')
        if device != self.device or gathering != self.meta('gathering') or not self.enabled or self.startup_pending:
            raise Failure('The playback session changed. Reopen Announcements and try again.')
        provider = self.linked_player(device)
        if not provider or not provider.config.get('enabled'):
            raise Failure('The playback player has no linked MPD helper.')
        if self.timeline_media_active() or self.local_active or self.library_writes_running(device):
            raise Failure('Wait for the current cue, local playback, or library operation to finish.')
        session = self.announcement_session
        if session is None:
            session = self.announcement_session = AnnouncementSession(self.data, device, gathering, provider, [], None)
        if session.device != device or session.gathering != gathering or session.provider is not provider:
            raise Failure('The player connection changed. Restart the session and try again.')
        if 'index' in body:
            index = body['index']
            if type(index) is not int or index not in session.entries:
                raise Failure('Choose an announcement from the current session.')
            entry = session.entries[index]
            return self.start_announcement(body, public_name=self.announcement_title(entry))
        identifier = body.get('audio_id')
        library = self.meta('announcement_library', {})
        if not isinstance(identifier, str) or identifier not in library:
            raise Failure('Choose an available clip from the announcement library.')
        index = 'library:' + identifier
        if index not in session.ready:
            transferred = {session.ready[key] for key, entry in session.entries.items()
                           if entry.get('audio_id') == identifier and key in session.ready}
            try:
                session.ready[index] = session.stage(self.data, identifier, transferred)
            except (LookupError, OSError) as error:
                raise Failure('The saved announcement audio is unavailable.') from error
        session.states[index] = 'Ready on the player'
        return self.start_announcement({**body, 'index': index}, public_name=library[identifier])

    @staticmethod
    def announcement_title(entry):
        return entry.get('name') or entry.get('audio_title') or 'Announcement'

    def start_announcement(self, body, *, local_uri=None, keep_paused=False, timeline_index=None, public_name=None):
        session, index = self.announcement_session, body.get('index')
        if (not session or not self.enabled or self.startup_pending or session.active or (type(index) is not int and not public_name)
                or body.get('device') != self.device or self.device != session.device
                or body.get('gathering') != session.gathering or session.gathering != self.meta('gathering')
                or (not local_uri and index not in session.entries and (not public_name or index not in session.ready))):
            raise Failure('Start the intended gathering and player before running an announcement.')
        identifier = session.ready.get(index)
        if session.provider and session.provider is not self.linked_player(session.device):
            raise Failure('The player connection changed. Restart the session to prepare its announcements again.')
        if not identifier and not local_uri:
            reason = session.states[index].removeprefix('Skipped: ')
            self.announcement_notice = 'Announcement skipped. ' + reason
            return {'notice': self.announcement_notice, 'reason':reason}
        if self.local_active or self.library_writes_running(session.device):
            raise Failure('Wait for the current local playback or library operation.')
        if not session.provider or not session.provider.config.get('enabled'):
            raise Failure('This player has no linked MPD helper.')
        expected = {'session':session.token, 'id':identifier}
        if local_uri:
            indexed = not self.player_index_needs_scan(session.provider) and self.indexed_tracks(uri=local_uri).fetchone()
            status = session.provider.call('status')
            ready = {'ready':bool(indexed), 'idle':status.get('state')=='stop' and not status.get('error')}
        else:
            ready = session.provider.call('announcement_ready', **expected)
        if not ready.get('ready'):
            missing = session.ready.pop(index, None)
            for key, digest in list(session.ready.items()):
                if digest == missing:
                    del session.ready[key]
                    session.states[key] = 'Skipped: the player copy is missing.'
            session.states[index] = 'Skipped: the player copy is missing.'
            self.announcement_notice = session.states[index]
            return {'notice': self.announcement_notice, 'reason':'The player copy is missing.'}
        if not ready.get('idle'):
            raise Failure('MPD is already playing on this player.')
        spotify = self.api.call('/me/player')
        if (spotify.get('device') or {}).get('id') != session.device:
            raise Failure('Spotify is no longer on the session player.')
        uri = (spotify.get('item') or {}).get('uri')
        playing = bool(spotify.get('is_playing'))
        if playing and not uri:
            raise Failure('Spotify did not identify the current track.')
        session.active = dict(expected, resume=uri if playing and not keep_paused else None,
                              recovery=uri if playing else None, local_uri=local_uri,
                              hold=keep_paused and playing, timeline_index=timeline_index, public_name=public_name,
                              deadline=time.monotonic()+(3600 if local_uri else 90),
                              attempt=False, song_id=None)
        try:
            if playing:
                self.api.call('/me/player/pause', 'PUT', params={'device_id':session.device})
                for _ in range(4):
                    observed = self.api.call('/me/player')
                    if (observed.get('device') or {}).get('id') != session.device or (observed.get('item') or {}).get('uri') != uri:
                        raise Failure('Spotify changed while preparing the announcement.')
                    if observed.get('is_playing') is False:
                        break
                    time.sleep(.25)
                else:
                    raise Failure('Spotify pause could not be confirmed.')
            session.active['attempt'] = True
            volume = session.provider.config.get('volume',50)
            if local_uri:
                config = session.provider.config
                normalized = config.get('normalization_enabled', False)
                started = session.provider.call('play', uri=local_uri,
                    volume=config.get('normalized_volume',100) if normalized else volume,
                    normalize=normalized, target=config.get('loudness_target',-14))
            else:
                started = session.provider.call('announcement_play', volume=volume, **expected)
            if started.get('song_id') is None:
                raise Failure('MPD did not identify the announcement.')
            session.active['song_id'] = str(started['song_id'])
            session.active['started_at'] = time.time()
            self.announcement_notice = 'Announcement started on the session player.'
        except Failure as error:
            session.active.update(failure=str(error), deadline=time.monotonic()+8)
            session.active['resume'] = session.active['recovery']
            session.active['hold'] = False
            self.announcement_notice = 'Announcement skipped. Checking playback recovery.'
        self.request_playback_refresh()
        return {'notice':self.announcement_notice}

    def poll_announcement(self):
        session = self.announcement_session
        if not session or not session.active:
            return False
        self.next_poll = time.monotonic()+1
        cue = session.active
        try:
            if cue['attempt']:
                expected = {key:cue[key] for key in ('session','id','song_id')}
                expired = time.monotonic() >= cue['deadline']
                should_stop = expired or cue.get('failure')
                if cue['local_uri']:
                    status = session.provider.call('status')
                    status['owned'] = (status.get('uri') == cue['local_uri']
                        and (cue['song_id'] is None or str(status.get('song_id')) == cue['song_id']))
                    if should_stop and status.get('owned') and status.get('state') in ('play','pause'):
                        session.provider.call('stop')
                        status = session.provider.call('status')
                else:
                    status = session.provider.call('announcement_stop' if should_stop else
                                                   'announcement_status', **expected)
                if status.get('state') in ('play','pause'):
                    if not status.get('owned'):
                        raise Failure('MPD ownership changed. Check the player before resuming Spotify.')
                    return True
                if status.get('state') != 'stop':
                    raise Failure('MPD did not confirm that playback ended.')
                if expired or status.get('error'):
                    cue.setdefault('failure', 'MPD did not finish the announcement normally.')
                    cue['resume'] = cue['recovery']
                    cue['hold'] = False
            if cue['hold']:
                self.record_timeline_pause({'device':session.device,'uri':cue['recovery'],'source':'spotify'})
            if cue['resume']:
                spotify = self.api.call('/me/player')
                if ((spotify.get('device') or {}).get('id') != session.device
                        or (spotify.get('item') or {}).get('uri') != cue['resume']):
                    raise Failure('Spotify moved or changed tracks. Automatic resume was skipped.')
                if spotify.get('is_playing') is False:
                    if not cue.get('resume_requested'):
                        self.api.call('/me/player/play', 'PUT', params={'device_id':session.device})
                        cue['resume_requested'] = time.monotonic()
                    if time.monotonic() - cue['resume_requested'] < 8:
                        return True
                    raise Failure('Spotify did not confirm it resumed.')
                if spotify.get('is_playing') is not True:
                    raise Failure('Spotify’s playback state could not be verified.')
            self.announcement_notice = ('Announcement skipped. '+cue['failure'] if cue.get('failure')
                                        else 'Announcement finished.' + (' Spotify is playing.' if cue['resume'] else ''))
        except Failure as error:
            self.announcement_notice = str(error)
            self.enabled = False
            self.reason = self.announcement_notice
            cue['failure'] = str(error)
        index = cue['timeline_index']
        name = cue.get('public_name')
        if index is not None and not cue['local_uri']:
            name = self.announcement_title(self.timeline_entries()[index])
        if name and not cue.get('failure') and cue.get('started_at'):
            self.set_meta('latest_announcement', {
                'gathering': session.gathering,
                'name': name,
                'played_at': cue['started_at'],
            })
        self.finish_timeline_media(index, cue.get('failure',''))
        session.active = None
        self.request_playback_refresh()
        return True
