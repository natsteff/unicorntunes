"""Host-only announcement preparation and server-side MP3 storage."""
import base64
import binascii
import hashlib
import json
import os
import re
import tempfile
from threading import Lock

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
    if not audio or len(audio) > MAX_AUDIO_BYTES or not (
        audio.startswith(b'ID3') or (len(audio) >= 2 and audio[0] == 255 and audio[1] & 224 == 224)
    ):
        raise Failure('Google Cloud did not return a supported MP3.')
    return audio


def prepare(data, voice, text):
    _, language, cloud_voice = VOICES[voice]
    if not cloud_voice:
        raise Failure('This voice is available for browser preview only. Choose a Google voice to generate an MP3.')
    identifier = audio_id(voice, text)
    path = audio_path(data, identifier)
    if path.is_file():
        return {'audio_id': identifier}
    if not configured():
        raise Failure('Configure Google Cloud Text-to-Speech credentials on the Docker server first.')
    if not generation_lock.acquire(blocking=False):
        raise Failure('An announcement is being generated. Try again when it finishes.')
    try:
        if not path.is_file():
            audio = google_mp3(text, language, cloud_voice)
            path.parent.mkdir(mode=0o700, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
                try:
                    pending.write(audio)
                    pending.close()
                    os.replace(pending.name, path)
                finally:
                    if os.path.exists(pending.name):
                        os.unlink(pending.name)
        return {'audio_id': identifier}
    finally:
        generation_lock.release()
