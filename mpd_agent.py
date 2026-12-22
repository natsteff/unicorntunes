#!/usr/bin/env python3
"""Restricted SSH command: one bounded JSON request to the loopback MPD instance."""
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import fcntl
import time
from pathlib import Path, PurePosixPath


class MPD:
    def __enter__(self):
        self.sock=socket.create_connection(('127.0.0.1',6601),timeout=5)
        self.file=self.sock.makefile('rwb')
        if not self.file.readline().startswith(b'OK MPD '):raise ValueError('Invalid MPD greeting')
        return self

    def __exit__(self,*args):
        self.file.close();self.sock.close()

    def command(self,name,*args):
        if not name.isidentifier():raise ValueError('Invalid command')
        encoded=[]
        for arg in args:
            text=str(arg)
            if any(c in text for c in ('\n','\r','\0')):raise ValueError('Invalid argument')
            encoded.append('"'+text.replace('\\','\\\\').replace('"','\\"')+'"')
        self.file.write((' '.join([name]+encoded)+'\n').encode());self.file.flush()
        rows=[]
        for _ in range(30000):
            line=self.file.readline(16384).decode('utf-8').rstrip('\n')
            if line=='OK':return rows
            if line.startswith('ACK '):raise ValueError('MPD rejected '+name+': '+line.split('}',1)[-1].strip()[:200])
            if not line:raise ValueError('MPD connection closed')
            if line.startswith('binary: '):
                length=int(line.split(': ',1)[1])
                if not 0 <= length <= 65536:raise ValueError('Artwork chunk too large')
                chunk=self.file.read(length)
                if len(chunk)!=length or self.file.read(1)!=b'\n':raise ValueError('Truncated artwork chunk')
                rows.append(('binary',chunk))
            elif ': ' in line:rows.append(tuple(line.split(': ',1)))
        raise ValueError('Library response too large')


def library(mpd):
    records=[];current=None
    for key,value in mpd.command('listallinfo'):
        if key=='file':
            current={'file':value};records.append(current)
        elif current is not None:current.setdefault(key,value)
    songs=[]
    for row in records:
        if len(songs)>=1000:break
        path=PurePosixPath(row['file'])
        if path.parts and path.parts[0] in ('__unicorntunes_normalized','__unicorntunes_announcements','.unicorntunes-recovery'):continue
        if path.is_absolute() or '..' in path.parts or '://' in row['file']:continue
        uri='local:'+hashlib.sha256(row['file'].encode()).hexdigest()
        duration=float(row.get('duration',row.get('Time',0)))
        songs.append({'uri':uri,'source':'local','name':row.get('Title') or path.stem,
                      'artists':row.get('Artist','Unknown artist'),'artist_names':[row.get('Artist','Unknown artist')],
                      'album':row.get('Album',''),'year':row.get('Date','')[:4],
                      'duration_ms':round(duration*1000),'art':'','url':'','explicit':None,'_file':row['file']})
    return songs


MAX_ART = 16 * 1024 * 1024


def picture(mpd, song):
    data = bytearray()
    total = None
    while True:
        response = dict(mpd.command('readpicture', song['_file'], len(data)))
        if not response: return {'data':'','type':''}
        size = int(response.get('size', 0))
        if not 0 < size <= MAX_ART: raise ValueError('Embedded artwork exceeds the 16 MiB limit')
        if total is not None and size != total: raise ValueError('Artwork changed while reading')
        total = size
        chunk = response.get('binary', b'')
        if not isinstance(chunk, bytes) or not chunk or len(data) + len(chunk) > total:
            raise ValueError('Invalid artwork chunk')
        data.extend(chunk)
        if len(data) == total: break
    raw = bytes(data)
    mime = image_type(raw)
    if not mime: raise ValueError('Unsupported artwork format; use JPEG, PNG, GIF or WebP')
    return {'data':base64.b64encode(raw).decode('ascii'), 'type':mime}


def image_type(raw):
    if raw.startswith(b'\xff\xd8\xff'): return 'image/jpeg'
    if raw.startswith(b'\x89PNG\r\n\x1a\n'): return 'image/png'
    if raw.startswith((b'GIF87a',b'GIF89a')): return 'image/gif'
    if raw.startswith(b'RIFF') and raw[8:12] == b'WEBP': return 'image/webp'
    return ''


MAINTENANCE_ACTIONS = ('soloist_update_status', 'soloist_update_check', 'soloist_update_stage', 'soloist_update_apply')
OUTPUT_ACTIONS = ('output_volume_status', 'output_volume_set')
ANNOUNCEMENT_ACTIONS = ('announcement_stage', 'announcement_ready', 'announcement_play',
                        'announcement_status', 'announcement_stop', 'announcement_cleanup')
ANNOUNCEMENT_LIMIT = 2 * 1024 * 1024
AGENT_VERSION = 15


def announcement(mpd, request, stream):
    import local_loudness as loudness

    action = request['action']
    session = request.get('session', '')
    identifier = request.get('id', '')
    if not isinstance(session, str) or not re.fullmatch(r'[a-f0-9]{24}', session):
        raise ValueError('Invalid announcement session.')
    if action != 'announcement_cleanup' and (not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{64}', identifier)):
        raise ValueError('Invalid announcement ID.')
    root, _ = loudness.paths()
    relative = PurePosixPath(loudness.ANNOUNCEMENT_CACHE, session)
    directory = root.joinpath(*relative.parts)
    if any(root.joinpath(*relative.parts[:n]).is_symlink() for n in range(1, len(relative.parts)+1)):
        raise ValueError('The announcement cache cannot be a symbolic link.')
    file = directory / (identifier + '.mp3')
    uri = (relative / file.name).as_posix()
    if file.is_symlink():
        raise ValueError('The announcement file cannot be a symbolic link.')

    if action == 'announcement_stage':
        size = request.get('size')
        if type(size) is not int or not 0 < size <= ANNOUNCEMENT_LIMIT or stream is None:
            raise ValueError('Invalid announcement size.')
        audio = stream.read(size + 1)
        if len(audio) != size or hashlib.sha256(audio).hexdigest() != identifier:
            raise ValueError('Announcement transfer did not match its checksum.')
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        current_file = dict(mpd.command('currentsong')).get('file', '')
        legacy = PurePosixPath(loudness.CACHE_FOLDER, 'announcements')
        for cache in (relative.parent, legacy):
            folder = root.joinpath(*cache.parts)
            if not folder.is_dir() or any(root.joinpath(*cache.parts[:n]).is_symlink()
                                          for n in range(1, len(cache.parts)+1)):
                continue
            for orphan in folder.iterdir():
                if (orphan != directory and re.fullmatch(r'[a-f0-9]{24}', orphan.name) and
                        not orphan.is_symlink() and orphan.is_dir() and time.time() - orphan.stat().st_mtime > 86400
                        and not current_file.startswith((cache / orphan.name).as_posix() + '/')):
                    shutil.rmtree(orphan)
                    if cache == legacy:
                        mpd.command('update', legacy.as_posix())
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as pending:
            try:
                pending.write(audio)
                pending.close()
                os.replace(pending.name, file)
            finally:
                if os.path.exists(pending.name):
                    os.unlink(pending.name)
        # MPD ignores a targeted update below a directory missing from its
        # database. A new session may introduce the entire cache tree.
        mpd.command('update', loudness.ANNOUNCEMENT_CACHE)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if dict(mpd.command('find', 'file', uri)).get('file') == uri:
                return {'ready': True}
            time.sleep(.2)
        raise ValueError('MPD could not index the temporary announcement.')

    status = dict(mpd.command('status'))
    current = dict(mpd.command('currentsong'))
    if action == 'announcement_cleanup':
        if status.get('state') in ('play','pause') and current.get('file','').startswith(relative.as_posix() + '/'):
            raise ValueError('The announcement is still active.')
        if directory.is_dir():
            shutil.rmtree(directory)
            mpd.command('update', relative.parent.as_posix())
        return {'ok':True}
    if action in ('announcement_ready','announcement_play'):
        ready = file.is_file() and dict(mpd.command('find','file',uri)).get('file') == uri
        if action == 'announcement_ready':
            return {'ready':ready, 'idle':status.get('state')=='stop'}
        if not ready or status.get('state') != 'stop':
            raise ValueError('MPD is busy or the announcement is unavailable.')
        volume = request.get('volume')
        if type(volume) is not int or not 0 <= volume <= 100:
            raise ValueError('Invalid announcement volume.')
        previous_volume = status.get('volume', '')
        previous_gain = dict(mpd.command('replay_gain_status')).get('replay_gain_mode')
        mpd.command('clear')
        for setting, value in [('repeat',0),('random',0),('single',1),('setvol',volume)]:
            mpd.command(setting,value)
        mpd.command('replay_gain_mode','off')
        song_id = dict(mpd.command('addid',uri))['Id']
        loudness.write_json(directory / 'volume.json', {'song_id': song_id, 'volume': previous_volume, 'gain': previous_gain})
        mpd.command('playid',song_id)
        return {'song_id':song_id}
    owned = current.get('file') == uri and (request.get('song_id') is None or current.get('Id') == request['song_id'])
    if action == 'announcement_stop' and owned and status.get('state') in ('play','pause'):
        mpd.command('stop')
        status = dict(mpd.command('status'))
    previous_path = directory / 'volume.json'
    if owned and status.get('state') == 'stop':
        previous = loudness.read_json(previous_path, {})
        if previous.get('song_id') == current.get('Id'):
            volume = previous.get('volume')
            if isinstance(volume, str) and volume.isdecimal() and 0 <= int(volume) <= 100:
                mpd.command('setvol', int(volume))
            if previous.get('gain') in ('off', 'track', 'album', 'auto'):
                mpd.command('replay_gain_mode', previous['gain'])
            previous_path.unlink(missing_ok=True)
    return {'state':status.get('state'), 'owned':owned, 'error':status.get('error','')}


def playback_helper_status():
    from library_agent import PLAYBACK_FILES, helper_digest
    directory = Path(__file__).resolve().parent
    managed = directory.parent.name == 'releases' and directory.parent.parent.name == 'playback'
    return {'managed':managed, 'agent_version':AGENT_VERSION,
            'digest':helper_digest(directory, PLAYBACK_FILES) if managed else None}


def update_playback_helper(request):
    from library_agent import PLAYBACK_FILES, update_release
    directory = Path(__file__).resolve().parent
    base = directory.parent.parent
    if not playback_helper_status()['managed'] or not (base / 'current').is_symlink():
        raise ValueError('Run the one-time playback helper setup to enable managed updates.')
    with (base / 'update.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return update_release(base, request, PLAYBACK_FILES)


def execute(mpd,request,stream=None):
    action=request.get('action')
    if action == 'playback_helper_status':
        return playback_helper_status()
    if action == 'playback_helper_update':
        return update_playback_helper(request)
    if action in ANNOUNCEMENT_ACTIONS:
        return announcement(mpd,request,stream)
    if action == 'power_off':
        # sudoers must allow this exact command, without a password.
        result = subprocess.run(['/usr/bin/sudo', '-n', '/usr/bin/systemd-run', '--on-active=5s',
                                 '--unit=unicorntunes-poweroff', '/usr/bin/systemctl', 'poweroff', '--no-wall'],
                                capture_output=True, timeout=5)
        if result.returncode:
            raise ValueError('Graceful shutdown is not enabled. Follow the Unicorn Player setup instructions.')
        return {'shutdown_accepted':True}
    if action == 'library_space':
        import local_loudness as loudness
        root, _ = loudness.paths()
        usage = shutil.disk_usage(root)
        return {'total_bytes':usage.total, 'free_bytes':usage.free}
    if action == 'boot_status':
        boot_id = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        uptime = float(Path('/proc/uptime').read_text().split()[0])
        return {'boot_id':boot_id, 'uptime':uptime}
    if action in MAINTENANCE_ACTIONS:
        from soloist_update import run
        if action.endswith('_apply') and dict(mpd.command('status')).get('state') != 'stop':
            raise ValueError('Local playback is active; Soloist maintenance was deferred.')
        return run(action.removeprefix('soloist_update_'))
    if action in OUTPUT_ACTIONS:
        from player_health import output_volume
        if action == 'output_volume_status':
            return output_volume()
        volume = request.get('volume')
        if type(volume) is not int or not 0 <= volume <= 100:
            raise ValueError('Output level must be a whole number from 0 to 100.')
        return output_volume(volume, request.get('sink'))
    if action == 'soloist_recover':
        from player_health import recover_soloist
        return recover_soloist(mpd, request.get('boot_id'))
    if action not in ('library','status','play','pause','resume','stop','scan','picture','volume','loudness_status','loudness_start','loudness_cancel','loudness_check','soloist_status','soloist_restart'):raise ValueError('Unknown action')
    if action in ('soloist_status','soloist_restart'):
        import player_health
        return player_health.soloist_status() if action=='soloist_status' else player_health.restart_soloist()
    if action.startswith('loudness_'):
        import local_loudness as loudness
        if action=='loudness_cancel':return loudness.cancel()
        songs=library(mpd)
        if action=='loudness_status':return loudness.status(songs,target=request.get('target',-14),reference=request.get('reference',100))
        if action=='loudness_start':return loudness.start(songs,request.get('target',-14))
        song=next((s for s in songs if s['uri']==request.get('uri')),None)
        if not song:raise ValueError('Track is not indexed.')
        root,state=loudness.paths()
        entry=loudness.measurement(root,state,song)
        return {'ready':bool(entry),'plan':loudness.playback_plan(entry,request.get('target',-14),request.get('reference',100)) if entry else None}
    if action=='scan':return {'job':dict(mpd.command('update')).get('updating_db')}
    if action=='library':
        songs = library(mpd)
        return {'items':[{k:v for k,v in song.items() if k!='_file'} for song in songs],
                'filenames':{song['uri']:PurePosixPath(song['_file']).name for song in songs}}
    if action=='status':
        status=dict(mpd.command('status'));current=dict(mpd.command('currentsong'))
        normalized=re.fullmatch(r'__unicorntunes_normalized/([a-f0-9]{64})\.flac',current.get('file',''))
        uri=('local:'+normalized[1]) if normalized else ('local:'+hashlib.sha256(current['file'].encode()).hexdigest() if current.get('file') else None)
        import local_loudness as loudness
        matched=loudness.playback_record(uri,status.get('songid'))
        if matched and str(matched.get('volume'))!=str(status.get('volume')):matched=None
        return {'agent_version':AGENT_VERSION,'state':status.get('state','stop'),'uri':uri,'song_id':status.get('songid'),
                'progress_ms':round(float(status.get('elapsed',0))*1000),
                'duration_ms':round(float(status.get('duration',0))*1000),'volume':status.get('volume'),
                'error':status.get('error',''),'normalized':bool(matched),'legacy_copy':bool(normalized),'volume_plan':matched,'updating':bool(status.get('updating_db'))}
    if action=='picture':
        song=next((s for s in library(mpd) if s['uri']==request.get('uri')),None)
        if not song:raise ValueError('Local file is not in the scanned library')
        return picture(mpd,song)
    if action=='volume':
        volume=request.get('volume')
        if type(volume) is not int or not 0<=volume<=100:raise ValueError('Invalid local volume')
        if request.get('normalize') is True:
            import local_loudness as loudness
            before=dict(mpd.command('status'));current=dict(mpd.command('currentsong'))
            uri='local:'+hashlib.sha256(current.get('file','').encode()).hexdigest()
            if not loudness.playback_record(uri,before.get('songid')):raise ValueError('No owned cached-volume playback is active.')
            song=next((s for s in library(mpd) if s['uri']==uri),None)
            if not song:raise ValueError('Current file is no longer indexed.')
            plan=loudness.cached_plan(song,request.get('target',-14),volume)
            mpd.command('setvol',plan['volume'])
            after=dict(mpd.command('status'))
            if str(after.get('volume'))!=str(plan['volume']) or after.get('songid')!=before.get('songid'):
                raise ValueError('The playback item or volume changed during adjustment.')
            loudness.remember_playback(uri,before['songid'],plan)
            return {'volume':volume,'applied_volume':plan['volume'],'plan':plan}
        mpd.command('setvol',volume)
        return {'volume':int(dict(mpd.command('status')).get('volume',-1))}
    if action=='play':
        uri=request.get('uri');song=next((s for s in library(mpd) if s['uri']==uri),None)
        if not song:raise ValueError('Local file is not in the scanned library')
        playback_file=song['_file']
        normalized=request.get('normalize') is True
        plan=None
        if normalized:
            import local_loudness as loudness
            plan=loudness.cached_plan(song,request.get('target',-14),request.get('volume',100))
        volume=request.get('volume',50)
        if not isinstance(volume,int) or not 0<=volume<=100:raise ValueError('Invalid local volume')
        if plan:volume=plan['volume']
        # Dedicated MPD queue: one file, never automatic MPD advancement into another source.
        mpd.command('stop');mpd.command('clear');mpd.command('repeat',0);mpd.command('random',0)
        mpd.command('single',1);mpd.command('replay_gain_mode','off' if normalized else 'track');mpd.command('setvol',volume)
        song_id=dict(mpd.command('addid',playback_file))['Id']
        mpd.command('playid',song_id)
        if plan:loudness.remember_playback(uri,song_id,plan)
        return {'song_id':song_id,'uri':uri,'volume':volume,'plan':plan}
    if action=='pause':mpd.command('pause',1)
    if action=='resume':mpd.command('pause',0)
    if action=='stop':mpd.command('stop')
    return {'ok':True}


def main():
    try:
        if sys.argv[1:] == ['--check-install']:
            from library_agent import PLAYBACK_FILES, helper_digest
            print(json.dumps({'digest':helper_digest(Path(__file__).resolve().parent, PLAYBACK_FILES)}))
            return 0
        raw=sys.stdin.buffer.readline(8193)
        if len(raw)>8192:raise ValueError('Request too large')
        request=json.loads(raw)
        if not isinstance(request,dict):raise ValueError('JSON object required')
        if request.get('action') in ('boot_status', 'power_off', 'library_space', 'playback_helper_status', 'playback_helper_update') or request.get('action') in OUTPUT_ACTIONS or request.get('action') in MAINTENANCE_ACTIONS[:-1]:
            result = execute(None,request)
        else:
            with MPD() as mpd:
                result = execute(mpd,request,sys.stdin.buffer) if request.get('action') == 'announcement_stage' else execute(mpd,request)
        print(json.dumps(result))
    except Exception as error:
        print(json.dumps({'error':str(error)[:300]}));return 1
    return 0


if __name__=='__main__':raise SystemExit(main())
