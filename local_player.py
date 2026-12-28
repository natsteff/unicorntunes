"""Optional local playback provider. No hardcoded player address or shared shell access."""
import base64
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
import threading

import foxtunes as f
from library_agent import PLAYBACK_FILES, RELEASE_TAG, helper_digest, staging_bytes
from mpd_agent import AGENT_VERSION

LOCAL=re.compile(r'^local:[a-f0-9]{64}$')
SESSION_NOTICE_SECONDS = 120


def artwork_thumbnail(raw):
    from PIL import Image, ImageOps, UnidentifiedImageError
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.width * image.height > 24_000_000:
                    raise f.Failure('Cover dimensions exceed the 24 megapixel limit.')
                image = ImageOps.exif_transpose(image)
                image.thumbnail((320,320), Image.Resampling.LANCZOS)
                if image.mode in ('RGBA','LA') or (image.mode=='P' and 'transparency' in image.info):
                    rgba=image.convert('RGBA')
                    background=Image.new('RGB',rgba.size,(18,18,18));background.paste(rgba,mask=rgba.getchannel('A'))
                    image=background
                else:image=image.convert('RGB')
                output=io.BytesIO();image.save(output,format='JPEG',quality=85,optimize=True)
                return 'image/jpeg', output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise f.Failure('Embedded cover image could not be decoded safely.') from error


class RemoteMPD:
    def __init__(self,data,config):
        self.data,self.config=data,config

    def shutdown_reachability(self):
        host = self.config.get('host', '')
        port = self.config.get('port', 22)
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}', host) or type(port) is not int or not 1 <= port <= 65535:
            return {}
        try:
            with socket.create_connection((host,port),timeout=1):
                return {'reachable':True}
        except socket.gaierror:
            return {}
        except OSError:
            return {'offline':True}

    def ssh_command(self, key_name, remote_command, *, reuse=False):
        host=self.config.get('host','');user=self.config.get('user','')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}',host) or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}',user):
            raise f.Failure('Configure the local-player hostname and SSH user in the host desk.')
        port=int(self.config.get('port',22))
        if not 1<=port<=65535:raise f.Failure('Invalid local-player SSH port.')
        key=self.data/key_name;known=self.data/'local-player.known_hosts'
        if not key.exists() or not known.exists():raise f.Failure('Install the dedicated SSH key and verified host key using the local-player setup guide.')
        command=['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=5','-o','StrictHostKeyChecking=yes',
                 '-o','IdentitiesOnly=yes','-o','GlobalKnownHostsFile=/dev/null','-o','UserKnownHostsFile='+str(known)]
        if reuse:
            command += ['-o','ControlMaster=auto','-o','ControlPersist=30','-o','ControlPath=/tmp/unicorntunes-mpd-%C']
        else:
            command += ['-o','ControlPath=none']
        return command+['-i',str(key),'-p',str(port),user+'@'+host,remote_command]

    def library_inventory(self):
        command = self.ssh_command('local-library.key', 'unicorntunes-library-inventory')
        try:
            response = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
            if not response.stdout or len(response.stdout) > 8_000_000:
                raise ValueError('Install or check the dedicated library inventory helper.')
            result = json.loads(response.stdout)
            if response.returncode or not isinstance(result.get('files'), dict) or type(result.get('free_bytes')) is not int:
                raise ValueError(str(result.get('error', 'The helper returned an incomplete inventory.'))[:300])
            return result
        except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError) as error:
            raise f.Failure('Could not inventory the player library: '+str(error)) from error

    def library_maintenance(self, action, request=None):
        command = self.ssh_command('local-library.key', 'unicorntunes-library-' + action)
        try:
            response = subprocess.run(command, input=json.dumps(request or {}) + '\n',
                                      capture_output=True, text=True, timeout=40)
            if not response.stdout:
                raise ValueError('The library helper did not respond. Check the library key and player connection.')
            result = json.loads(response.stdout)
            if action == 'status' and result.get('error') == 'Unsupported library command.':
                return {'legacy':True}
            if response.returncode or not isinstance(result, dict):
                raise ValueError(result.get('error', 'Invalid helper response.'))
            return result
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError) as error:
            raise f.Failure(str(error)) from error

    def fetch_library_file(self, path, output):
        command = self.ssh_command('local-library.key', 'unicorntunes-library-read')
        completed = subprocess.run(command, input=(json.dumps(path)+'\n').encode(),
                                   stdout=output, stderr=subprocess.DEVNULL, timeout=300)
        if completed.returncode:
            raise f.Failure('Could not read '+path+' from the Parent.')

    def apply_library_changes(self, payload):
        command = self.ssh_command('local-library.key', 'unicorntunes-library-apply')
        completed = subprocess.run(command, stdin=payload, capture_output=True, timeout=900)
        try:
            result = json.loads(completed.stdout)
        except ValueError as error:
            raise f.Failure('The player did not confirm the change. Preview again and check its recovery folder.') from error
        if completed.returncode:
            raise f.Failure(str(result.get('error', 'The player could not apply the change.'))[:300])
        return result

    def call(self,action,*,audio=None,**args):
        command=self.ssh_command('local-player.key', 'unicorntunes-mpd', reuse=True)
        try:
            payload=(json.dumps(dict(action=action,**args))+'\n').encode()
            result=subprocess.run(command,input=payload+(audio or b''),capture_output=True,timeout=90 if action in ('playback_helper_update','soloist_recover') else 125 if action.startswith('soloist_update_') else 45 if action in ('picture','soloist_restart','soloist_status','output_volume_status','output_volume_set') else 12)
            if len(result.stdout)>24_000_000:raise f.Failure('Local library response is too large.')
            if not result.stdout.strip():raise f.Failure('Local-player SSH connection failed. Check its address, dedicated key and pinned host key.')
            payload=json.loads(result.stdout)
            if result.returncode or payload.get('error'):raise f.Failure('Local player: '+str(payload.get('error','command failed'))[:300],uncertain=action in ('play','pause','stop'))
            return payload
        except (OSError,subprocess.TimeoutExpired,ValueError) as error:
            raise f.Failure('Local-player connection/response failed; check the player before retrying playback.',uncertain=action in ('play','pause','stop')) from error


class LocalPlayback:
    def local_init(self):
        path=self.data/'local-player.json'
        self.primary_local_config=f.load(path) if path.exists() else {'enabled':False,'host':'','user':'','port':22,'device':'','volume':50}
        if self.primary_local_config.get('loudness_method')!='cached-volume-v1':
            self.primary_local_config.update(normalization_enabled=False,loudness_method='cached-volume-v1')
            if path.exists():f.private_write(path,self.primary_local_config)
        self.primary_local = RemoteMPD(self.data, self.primary_local_config)
        self.additional_locals = {device: RemoteMPD(self.data, config)
                                  for device, config in self.meta('additional_local_players', {}).items()}
        self.db.execute('CREATE TABLE IF NOT EXISTS player_local_tracks(device TEXT, uri TEXT, metadata TEXT NOT NULL, PRIMARY KEY(device,uri))')
        self.db.execute('CREATE TABLE IF NOT EXISTS local_tracks(uri TEXT PRIMARY KEY,metadata TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS local_art(uri TEXT PRIMARY KEY, mime TEXT, data BLOB, updated REAL)')
        self.db.commit()
        if self.meta('local_art_cache_version') != 2:
            self.db.execute('DELETE FROM local_art')
            self.db.commit()
            self.set_meta('local_art_cache_version',2)
        self.art_lock=threading.Lock()
        self.art_errors={}
        self.local_active=self.meta('local_active')
        self.local_error=''
        self.player_missing=False
        self.soloist_maintenance_jobs = {}
        schedule = self.meta('soloist_update_schedule', {})
        if 'enabled' in schedule:
            owner = self.linked_player(self.device)
            if schedule.pop('enabled') and owner and owner.config.get('enabled'):
                schedule['players'] = {self.device: True}
            self.set_meta('soloist_update_schedule', schedule)
        self.soloist_session_check = None
        self.boot_probe = None
        self.boot_probe_devices = {}
        self.spotify_volume_restore = {}
        self.linked_reachability = {}
        self.soloist_recovery_boots = {}
        self.soloist_recovery_entries = {}
        self.soloist_recovery_job = None
        self.soloist_recovery_due = 0
        self.artist_catalog_cache = {}
        self.library_preview_job = None
        self.library_verification_jobs = {}
        self.library_maintenance_jobs = {}
        self.library_maintenance_due = {}
        self.playback_maintenance_jobs = {}
        directory = Path(__file__).resolve().parent
        self.bundled_library_digest = self.optional_helper_digest(directory, label="Library")
        self.bundled_playback_digest = self.optional_helper_digest(directory, PLAYBACK_FILES, label="Playback")
        self.library_filename_jobs = {}

    @staticmethod
    def optional_helper_digest(directory, files=None, *, label):
        try:
            return helper_digest(directory, files) if files else helper_digest(directory)
        except OSError as error:
            logging.getLogger(__name__).warning('%s helper updates unavailable: %s', label, error)
            return None

    def linked_player(self, device):
        if device and self.primary_local_config.get('device') == device:
            return self.primary_local
        return self.additional_locals.get(device)

    @property
    def local(self):
        return self.linked_player(self.device) or self.primary_local

    @property
    def local_config(self):
        return self.local.config

    def persist_local_connection(self, config, *, replace=False):
        device = config.get('device')
        primary_device = self.primary_local_config.get('device')
        provider = self.linked_player(device)
        if device == primary_device or (not primary_device and provider is None):
            f.private_write(self.data / 'local-player.json', config)
            self.primary_local_config = config
            if replace:
                self.primary_local = RemoteMPD(self.data, config)
            else:
                self.primary_local.config = config
        else:
            saved = self.meta('additional_local_players', {})
            saved[device] = config
            self.set_meta('additional_local_players', saved)
            if replace or provider is None:
                self.additional_locals[device] = RemoteMPD(self.data, config)
            else:
                provider.config = config

    def indexed_tracks(self, device=None, uri=None):
        device = device or self.local_config.get('device')
        if device == self.primary_local_config.get('device'):
            return self.db.execute('SELECT uri,metadata FROM local_tracks WHERE (? IS NULL OR uri=?) ORDER BY uri', (uri,uri))
        return self.db.execute('SELECT uri,metadata FROM player_local_tracks WHERE device=? AND (? IS NULL OR uri=?) ORDER BY uri',
                               (device,uri,uri))

    def set_library_role(self, device, role):
        if self.library_writes_running():
            raise f.Failure('Wait for the library operation to finish before changing roles.')
        if not isinstance(device, str) or not device:
            raise f.Failure('Choose a player first.')
        if role not in ('solitary', 'parent', 'child'):
            raise f.Failure('Choose Solitary, Parent, or Child.')
        roles = self.meta('local_library_roles', {})
        parent = next((key for key, value in roles.items() if value == 'parent'), None)
        if role == 'parent' and parent and parent != device:
            raise f.Failure('This installation already has a Parent.')
        if role == 'child' and (not parent or parent == device):
            raise f.Failure('Assign a different player as Parent first.')
        if device == parent and role != 'parent' and 'child' in roles.values():
            raise f.Failure('Change the roles of the Children before removing their Parent.')
        if role == 'solitary':
            roles.pop(device, None)
        else:
            if not self.library_helper_verified(device):
                raise f.Failure('Verify the library helper on this player before assigning Parent or Child.')
            roles[device] = role
        self.set_meta('local_library_roles', roles)
        return {'role':role}

    @staticmethod
    def library_connection_signature(provider):
        return [provider.config.get(key) for key in ('host', 'user', 'port')]

    def library_helper_verified(self, device):
        provider = self.linked_player(device)
        return bool(provider and provider.config.get('enabled') and
                    self.meta('local_library_verified', {}).get(device) == self.library_connection_signature(provider))

    def remember_playback_helper(self, provider):
        device = provider.config.get('device')
        if device:
            helpers = self.meta('playback_helpers_verified', {})
            signature = self.library_connection_signature(provider)
            if helpers.get(device) != signature:
                helpers[device] = signature
                self.set_meta('playback_helpers_verified', helpers)

    def playback_helper_verified(self, device):
        provider = self.linked_player(device)
        return bool(provider and provider.config.get('enabled') and
                    self.meta('playback_helpers_verified', {}).get(device) == self.library_connection_signature(provider))

    def check_library_helper(self, device, *, allow_playback=False):
        provider = self.linked_player(device)
        if not provider or not provider.config.get('enabled'):
            raise f.Failure('Save and enable a managed connection first.')
        job = self.library_verification_jobs.get(device, {})
        if job.get('phase') == 'running':
            return dict(job)
        if self.library_operation_running():
            raise f.Failure('Wait for the current library operation before checking the helper.')
        if allow_playback is not True:
            playback = self.library_player_playback(device, provider)
            if playback != 'idle':
                return {'phase':'confirm_playback', 'playback':playback}
        signature = self.library_connection_signature(provider)
        job = {'phase':'running'}
        self.library_verification_jobs[device] = job

        def verify():
            try:
                source = provider.library_inventory()
                with self.lock:
                    if self.linked_player(device) is not provider or not provider.config.get('enabled'):
                        raise f.Failure('The connection changed. Check the library helper again.')
                    verified = self.meta('local_library_verified', {})
                    verified[device] = signature
                    self.set_meta('local_library_verified', verified)
                    self.save_library_filenames(device, source)
            except (f.Failure, OSError) as error:
                job.update(phase='failed', error=str(error))
            else:
                job.update(phase='ready')

        threading.Thread(target=verify, daemon=True).start()
        return dict(job)

    def helper_maintenance_state(self, jobs):
        return {
            device: {key:value for key,value in job.items() if key not in ('provider', 'signature')}
            for device, job in jobs.items()
            if job['provider'] is self.linked_player(device)
            and job['signature'] == self.library_connection_signature(job['provider'])
        }

    def library_maintenance_state(self):
        return {'players':self.helper_maintenance_state(self.library_maintenance_jobs),
                'automatic':self.meta('library_auto_update', {}),
                'bundle_available':self.bundled_library_digest is not None}

    def playback_maintenance_state(self):
        return {'players':self.helper_maintenance_state(self.playback_maintenance_jobs),
                'bundled_version':AGENT_VERSION if self.bundled_playback_digest else None,
                'bundle_available':self.bundled_playback_digest is not None}

    def maintain_helper(self, device, action, *, playback=False):
        provider = self.linked_player(device)
        if not provider or not provider.config.get('enabled'):
            raise f.Failure('Save and enable the linked playback connection first.')
        if not playback and not self.playback_helper_verified(device):
            raise f.Failure('Save and test the linked playback connection first.')
        if self.library_operation_running():
            raise f.Failure('Wait for the current helper or library operation to finish.')
        if action != 'status' and self.library_player_playback(device, provider) != 'idle':
            raise f.Failure('The linked player must be confirmed idle before updating its helper.')
        tag = 'v' + os.environ.get('UNICORNTUNES_VERSION', '')
        if action != 'status' and not RELEASE_TAG.fullmatch(tag):
            raise f.Failure('Helper updates require a numbered Docker release.')
        expected = self.bundled_playback_digest if playback else self.bundled_library_digest
        label = 'Playback helper' if playback else 'Library helper'
        if action != 'status' and expected is None:
            raise f.Failure(f'{label} updates are unavailable because the Docker image is missing its helper bundle.')
        jobs = self.playback_maintenance_jobs if playback else self.library_maintenance_jobs
        job = {'provider':provider, 'signature':self.library_connection_signature(provider),
               'phase':'checking' if action == 'status' else 'updating'}
        jobs[device] = job

        def call(operation, **fields):
            if not playback:
                return provider.library_maintenance(operation, fields) if fields else provider.library_maintenance(operation)
            try:
                return provider.call('playback_helper_' + operation, **fields)
            except f.Failure as error:
                if operation != 'status' or 'Unknown action' not in str(error):
                    raise
                return {'legacy':True, **provider.call('status')}

        def maintain():
            try:
                status = call('status')
                job['installed_version'] = status.get('agent_version')
                if expected is None:
                    job.update(phase='unavailable', message=f'The Docker image is missing its {label.lower()} bundle.')
                    return
                if status.get('legacy') or not status.get('managed'):
                    job.update(phase='outdated', message=f'Run the one-time {label.lower()} setup to enable managed updates.')
                    return
                if action != 'status' and status.get('digest') != expected:
                    with self.lock:
                        if self.linked_player(device) is not provider or job['signature'] != self.library_connection_signature(provider):
                            raise f.Failure('The linked player changed. Check the helper again.')
                        if self.library_player_playback(device, provider) != 'idle':
                            raise f.Failure('Playback started. The helper update was deferred.')
                    call('update', tag=tag, digest=expected)
                    status = call('status')
                    job['installed_version'] = status.get('agent_version')
                    if status.get('digest') != expected:
                        raise f.Failure('The player did not confirm the new helper.')
                ready = status.get('digest') == expected
                job.update(phase='ready' if ready else 'outdated',
                           message=f'{label} matches this release.' if ready else f'A {label.lower()} update is available.',
                           can_update=not ready and bool(RELEASE_TAG.fullmatch(tag)))
            except f.Failure as error:
                job.update(phase='unavailable', message=str(error))

        threading.Thread(target=maintain, daemon=True).start()
        return {'phase':job['phase']}

    def scheduled_library_update(self):
        if self.bundled_library_digest is None or self.library_operation_running():
            return
        now = time.monotonic()
        for device, enabled in self.meta('library_auto_update', {}).items():
            if not enabled or now < self.library_maintenance_due.get(device, 0):
                continue
            self.library_maintenance_due[device] = now + 3600
            try:
                self.maintain_helper(device, 'update')
            except f.Failure:
                self.library_maintenance_due[device] = now + 300
            else:
                break

    def sync_library_inventory(self, provider):
        inventory = provider.library_inventory()
        tag = 'v' + os.environ.get('UNICORNTUNES_VERSION', '')
        if RELEASE_TAG.fullmatch(tag):
            if self.bundled_library_digest is None:
                raise f.Failure('Library sync is unavailable because the Docker image is missing its helper bundle.')
            if inventory.get('helper_digest') != self.bundled_library_digest:
                raise f.Failure('This player’s library helper differs from the released version. Check Library role in Player settings before syncing.')
        return inventory

    @staticmethod
    def library_difference(parent, child):
        source, destination = parent['files'], child['files']
        added = sorted(source.keys() - destination.keys())
        replaced = sorted(path for path in source.keys() & destination.keys()
                          if source[path]['sha256'] != destination[path]['sha256'])
        removed = sorted(destination.keys() - source.keys())
        paths = added + replaced
        block = child.get('block_size', 1)
        measurements = sum(bool(item.get('measurement')) and
                           (path in paths or not destination.get(path, {}).get('measured'))
                           for path, item in source.items())
        overhead = len(paths) + len(removed) + measurements + 2 if paths or removed or measurements else 0
        required = staging_bytes((source[path]['size'] for path in paths), block, overhead if block > 1 else 0)
        return {'added':added, 'replaced':replaced, 'removed':removed,
                'unchanged':len(source)-len(added)-len(replaced),
                'required_bytes':required, 'free_bytes':child['free_bytes'],
                'enough_space':required <= child['free_bytes']}

    @staticmethod
    def library_signature(inventory):
        return {path:[item['size'], item['sha256']] for path, item in inventory['files'].items()}

    def library_writes_running(self, device=None):
        job = self.library_preview_job or {}
        return (any(entry.get('phase') == 'updating' and (not device or key == device)
                    for jobs in (self.library_maintenance_jobs, self.playback_maintenance_jobs) for key, entry in jobs.items()) or
                (job.get('phase') == 'syncing' and (not device or not job.get('upload') or job['device'] == device)))

    def library_operation_running(self):
        return (any(job.get('phase') in ('checking', 'updating') for jobs in (self.library_maintenance_jobs, self.playback_maintenance_jobs) for job in jobs.values()) or
                (self.library_preview_job or {}).get('phase') in ('running', 'syncing') or
                any(job['phase'] == 'running' for jobs in (self.library_verification_jobs, self.library_filename_jobs)
                    for job in jobs.values()))

    def library_idle(self):
        return not (self.enabled or self.startup_pending or self.local_active or (self.now or {}).get('playing'))

    def library_player_playback(self, device, provider):
        if ((self.startup_pending or {}).get('device') == device
                or (self.device == device and (self.enabled or self.local_active))):
            return 'playing'
        try:
            spotify = self.api.call('/me/player')
            spotify_device = (spotify.get('device') or {}).get('id')
            if spotify.get('is_playing') and not spotify_device:
                return 'unknown'
            if spotify.get('is_playing') and spotify_device == device:
                return 'playing'
            mpd = provider.call('status').get('state')
        except (f.Failure, OSError):
            return 'unknown'
        return 'idle' if mpd in ('stop','pause') else 'playing' if mpd == 'play' else 'unknown'

    def require_upload_idle(self, device, provider):
        playback = self.library_player_playback(device, provider)
        if playback == 'playing':
            raise f.Failure('Pause playback on the Parent before uploading.')
        if playback != 'idle':
            raise f.Failure('Could not confirm the Parent is idle. Check the player and retry.')

    def save_library_filenames(self, device, inventory):
        names = self.meta('local_library_filenames', {})
        names[device] = {'local:'+hashlib.sha256(path.encode()).hexdigest():path.rsplit('/',1)[-1]
                         for path in inventory['files']}
        self.set_meta('local_library_filenames', names)

    def resolve_library_filenames(self, device, provider):
        job = self.library_filename_jobs.get(device, {})
        if job.get('phase') == 'running':
            return {'phase':'running'}
        if not provider or not provider.config.get('enabled'):
            return {'phase':'unavailable', 'error':'Filename metadata is unavailable until the Parent reconnects.'}
        if self.library_operation_running():
            return {'phase':'unavailable', 'error':'A library operation is active. Refresh indexed music when it finishes.'}
        job = {'phase':'running'}
        self.library_filename_jobs[device] = job

        def read():
            try:
                response = provider.call('library')
                filenames = response.get('filenames')
                if not isinstance(filenames, dict):
                    if not self.library_helper_verified(device) or self.library_player_playback(device, provider) != 'idle':
                        raise f.Failure('Filename metadata is unavailable. Update the playback helper, or verify the library helper and refresh while the Parent is idle.')
                    inventory = provider.library_inventory()
                with self.lock:
                    if self.linked_player(device) is not provider:
                        raise f.Failure('The player connection changed. Refresh indexed music.')
                    if isinstance(filenames, dict):
                        saved = self.meta('local_library_filenames', {})
                        saved[device] = filenames
                        self.set_meta('local_library_filenames', saved)
                    else:
                        self.save_library_filenames(device, inventory)
            except (f.Failure, OSError, ValueError, KeyError) as error:
                job.update(error=str(error), phase='unavailable')
            else:
                job.update(phase='ready')

        threading.Thread(target=read, daemon=True).start()
        return {'phase':'running'}

    def parent_library_edit(self, device, path, *, upload=None):
        if upload is not None:
            return self.parent_library_upload(device, [(path, 0, upload.seek(0, 2))], upload)
        from library_agent import safe_path
        try:
            safe_path(self.data, path)
        except (TypeError, ValueError) as error:
            raise f.Failure('Choose a supported audio file inside the managed library.') from error
        provider = self.linked_player(device)
        if self.meta('local_library_roles', {}).get(device) != 'parent' or not provider or not provider.config.get('enabled'):
            raise f.Failure('Select an available Parent with an enabled managed connection.')
        if not self.library_helper_verified(device):
            raise f.Failure('Verify the Parent’s library helper before managing files.')
        if not self.library_idle() or self.library_operation_running():
            raise f.Failure('Stop playback and wait for the current library operation.')
        job = {'device':device, 'phase':'syncing'}
        self.library_preview_job = job

        def edit():
            try:
                current = provider.library_inventory()
                expected = self.library_signature(current)
                if path not in expected:
                    raise f.Failure('That file is no longer in the Parent library.')
                with tempfile.TemporaryFile(dir=self.data, buffering=0) as payload:
                    payload.write((json.dumps(dict(expected=expected, incoming={}, removed=[path]))+'\n').encode())
                    if not self.library_idle() or provider.call('status').get('state') == 'play':
                        raise f.Failure('Stop Parent playback before managing its library.')
                    with self.lock:
                        self.set_player_index_scan(device, True)
                    payload.seek(0)
                    outcome = provider.apply_library_changes(payload)
                with self.lock:
                    scan = self.scan_local(provider)
                job.update(phase='finished', results=[dict(outcome, name=self.player_display_name(device),
                                                         warning=scan.get('loudness_error'))])
            except (f.Failure, OSError, subprocess.TimeoutExpired, ValueError, KeyError) as error:
                job.update(phase='failed', error=str(error))

        threading.Thread(target=edit, daemon=True).start()
        return {'phase':'syncing'}

    def parent_library_upload(self, device, files, upload):
        from library_agent import safe_path
        provider = self.linked_player(device)
        if self.meta('local_library_roles', {}).get(device) != 'parent' or not self.library_helper_verified(device):
            raise f.Failure('Select the Parent and verify its library helper before uploading.')
        if self.library_operation_running():
            raise f.Failure('Wait for the current library operation to finish.')
        job = {'device':device, 'phase':'syncing', 'upload':True, 'total':len(files), 'completed':0}
        self.library_preview_job = job

        def transfer():
            results = []
            warning = ''
            try:
                self.require_upload_idle(device, provider)
                current = provider.library_inventory()
                expected = self.library_signature(current)
                for path, offset, length in files:
                    row = {'name':path}
                    results.append(row)
                    try:
                        safe_path(self.data, path)
                        if path in expected:
                            raise f.Failure('A file with that name already exists.')
                        with tempfile.TemporaryFile(dir=self.data, buffering=0) as payload:
                            digest = hashlib.sha256()
                            upload.seek(offset)
                            remaining = length
                            while remaining:
                                block = upload.read(min(remaining, 1024*1024))
                                if not block:
                                    raise f.Failure('The upload was interrupted.')
                                digest.update(block)
                                remaining -= len(block)
                            incoming = {path:[length, digest.hexdigest()]}
                            payload.write((json.dumps(dict(expected=expected, incoming=incoming, removed=[]))+'\n').encode())
                            upload.seek(offset)
                            remaining = length
                            while remaining:
                                block = upload.read(min(remaining, 1024*1024))
                                if not block:
                                    raise f.Failure('The upload was interrupted.')
                                payload.write(block)
                                remaining -= len(block)
                            self.require_upload_idle(device, provider)
                            with self.lock:
                                self.set_player_index_scan(device, True)
                            payload.seek(0)
                            row.update(provider.apply_library_changes(payload))
                            expected.update(incoming)
                    except (f.Failure, OSError, subprocess.TimeoutExpired, ValueError) as error:
                        row['error'] = str(error)
                    finally:
                        job['completed'] = len(results)
                if any(row.get('added') for row in results):
                    job['refreshing_index'] = True
                    try:
                        scan = self.scan_local(provider, start_analysis=False)
                        with self.lock:
                            self.save_library_filenames(device, {'files':expected})
                    except (f.Failure, OSError) as error:
                        warning = 'Files uploaded, but the index could not refresh. '+str(error)
            except (f.Failure, OSError, ValueError, KeyError) as error:
                job.update(phase='failed', error=str(error))
            else:
                job.update(phase='finished', results=results, warning=warning,
                           remind_analysis=any(row.get('added') for row in results))
            finally:
                upload.close()

        threading.Thread(target=transfer, daemon=True).start()
        return dict(job)

    def force_library_sync(self, device, preview_id, allow_pending):
        job = self.library_preview_job or {}
        if job.get('device') != device or job.get('id') != preview_id or job.get('phase') != 'ready':
            raise f.Failure('Run a fresh sync preview first.')
        if not self.library_idle():
            raise f.Failure('Stop playback before syncing a library.')
        if self.library_operation_running():
            raise f.Failure('Wait for the current library operation before syncing.')
        if not self.library_helper_verified(device):
            raise f.Failure('Verify the Parent’s library helper before syncing.')
        pending = [child for child in job['children'] if child.get('error') or not child['enough_space']]
        if pending and allow_pending is not True:
            raise f.Failure('Some Children cannot sync. Wait or explicitly sync only reachable players with enough space.')
        roles = self.meta('local_library_roles', {})
        children = {key:self.linked_player(key) for key, role in roles.items() if role == 'child'}
        parent = self.linked_player(device)
        if not parent or not parent.config.get('enabled') or set(children) != {row['device'] for row in job['children']}:
            raise f.Failure('The player configuration changed. Run a fresh preview.')
        connections = {key:dict(provider.config) for key, provider in children.items() if provider}
        connections[device] = dict(parent.config)
        if connections != job['connections']:
            raise f.Failure('The player connections changed. Run a fresh preview.')
        started = time.monotonic()
        job.update(phase='syncing', progress={'stage':'Checking Parent inventory'})

        def sync():
            results = []
            try:
                source = self.sync_library_inventory(parent)
                if self.library_signature(source) != job['source_signature']:
                    raise f.Failure('The Parent library changed. Preview again before applying any changes.')
                for row in job['children']:
                    result = {'device':row['device'], 'name':row['name']}
                    results.append(result)
                    if row in pending:
                        result['error'] = row.get('error') or 'Not enough drive space.'
                        continue
                    provider = children[row['device']]
                    job['progress'] = {'stage':'Checking Child inventory', 'child':row['name']}
                    try:
                        if not self.library_idle():
                            raise f.Failure('Playback started. This Child is still pending.')
                        current = self.sync_library_inventory(provider)
                        if self.library_signature(current) != job['child_signatures'][row['device']]:
                            raise f.Failure('The Child library changed. Preview again.')
                        changes = self.library_difference(source, current)
                        if not changes['enough_space']:
                            raise f.Failure('Not enough drive space to stage changes.')
                        incoming = {path:job['source_signature'][path] for path in changes['added']+changes['replaced']}
                        measurements = {path:item['measurement'] for path,item in source['files'].items()
                                        if item.get('measurement') and
                                        (path in incoming or not current['files'].get(path, {}).get('measured'))}
                        if incoming or changes['removed'] or measurements:
                            with tempfile.TemporaryFile(dir=self.data, buffering=0) as payload:
                                header = {'expected':self.library_signature(current), 'incoming':incoming,
                                          'removed':changes['removed'],
                                          'measurements':measurements}
                                manifest = (json.dumps(header)+'\n').encode()
                                required = staging_bytes([sum(length for length, _ in incoming.values()) + len(manifest)],
                                                         os.statvfs(self.data).f_frsize)
                                available = shutil.disk_usage(self.data).free
                                if required > available:
                                    raise f.Failure(f'The Docker data volume needs {required} staging bytes; {available} available.')
                                payload.write(manifest)
                                for completed, (path, (length, checksum)) in enumerate(incoming.items()):
                                    job['progress'] = {'stage':'Reading Parent files', 'child':row['name'],
                                                       'completed':completed, 'total':len(incoming)}
                                    start = payload.tell()
                                    parent.fetch_library_file(path, payload)
                                    if payload.tell()-start != length:
                                        raise f.Failure('The Parent file changed during transfer: '+path)
                                if self.library_signature(self.sync_library_inventory(parent)) != job['source_signature']:
                                    raise f.Failure('The Parent inventory changed during transfer. Preview again.')
                                if not self.library_idle():
                                    raise f.Failure('Playback started. This Child is still pending.')
                                payload.seek(0)
                                if provider.call('status').get('state') == 'play':
                                    raise f.Failure('The Child is playing local audio. Stop it before syncing.')
                                with self.lock:
                                    self.set_player_index_scan(row['device'], True)
                                job['progress'] = {'stage':'Transferring, verifying, and applying files', 'child':row['name'],
                                                   'completed':len(incoming), 'total':len(incoming)}
                                result.update(provider.apply_library_changes(payload))
                        result['skipped'] = changes['unchanged']
                        job['progress'] = {'stage':'Refreshing the Child index', 'child':row['name']}
                        with self.lock:
                            scan = self.scan_local(provider)
                        if scan.get('loudness_error'):
                            result['warning'] = scan['loudness_error']
                    except (f.Failure, OSError, subprocess.TimeoutExpired, ValueError, KeyError) as error:
                        result['error'] = str(error)
            except (f.Failure, OSError, ValueError, KeyError) as error:
                job.update(error=str(error), phase='failed')
            else:
                job.update(results=results, phase='finished', elapsed_seconds=round(time.monotonic()-started),
                           pending=any(row.get('error') for row in results))

        threading.Thread(target=sync, daemon=True).start()
        return {'phase':'syncing'}

    def preview_library_sync(self, device):
        roles = self.meta('local_library_roles', {})
        parent = self.linked_player(device)
        if roles.get(device) != 'parent' or not parent or not parent.config.get('enabled'):
            raise f.Failure('Select the Parent with an enabled managed connection.')
        if not self.library_helper_verified(device):
            raise f.Failure('Verify the Parent’s library helper before previewing a sync.')
        if self.library_operation_running():
            raise f.Failure('Wait for the current library operation before previewing sync.')
        children = [(key, self.player_display_name(key), self.linked_player(key), self.library_helper_verified(key))
                    for key, role in roles.items() if role == 'child']
        import secrets
        connections = {key:dict(provider.config) for key, _, provider, _ in children if provider}
        connections[device] = dict(parent.config)
        job = {'device':device, 'phase':'running','id':secrets.token_urlsafe(18), 'connections':connections}
        self.library_preview_job = job

        def run():
            try:
                source = self.sync_library_inventory(parent)
                with self.lock:
                    self.save_library_filenames(device, source)
                source_signature = self.library_signature(source)
                missing = sorted(path for path, item in source['files'].items() if not item['measured'])
                results = []
                signatures = {}
                for key, name, provider, verified in children:
                    result = {'device':key, 'name':name}
                    if not provider or not provider.config.get('enabled'):
                        result['error'] = 'The managed connection is disabled or missing.'
                    elif not verified:
                        result['error'] = 'Verify this Child’s library helper in Player settings.'
                    else:
                        try:
                            destination = self.sync_library_inventory(provider)
                            result.update(self.library_difference(source, destination))
                            incoming = {path:source_signature[path] for path in result['added']+result['replaced']}
                            header = {'expected': self.library_signature(destination), 'incoming':incoming,
                                      'removed':result['removed'], 'measurements':{path:item['measurement']
                                           for path,item in source['files'].items() if item.get('measurement') and
                                           (path in incoming or not destination['files'].get(path, {}).get('measured'))}}
                            size = 0
                            if incoming or header['removed'] or header['measurements']:
                                size = sum(length for length, _ in incoming.values()) + len((json.dumps(header)+'\n').encode())
                            result['docker_required_bytes'] = staging_bytes([size], os.statvfs(self.data).f_frsize)
                            result['docker_free_bytes'] = shutil.disk_usage(self.data).free
                            if result['docker_required_bytes'] > result['docker_free_bytes']:
                                result['error'] = 'Not enough Docker staging space.'
                            signatures[key] = self.library_signature(destination)
                        except (f.Failure, OSError) as error:
                            result['error'] = str(error)
                    results.append(result)
            except (f.Failure, KeyError, TypeError) as error:
                job.update(error=str(error), phase='failed')
            else:
                job.update(children=results, missing_measurements=missing, phase='ready',
                           parent_files=sorted(source['files']), source_signature=source_signature,
                           child_signatures=signatures)

        threading.Thread(target=run, daemon=True).start()
        return {'phase':'running'}

    def local_connection_state(self, provider):
        return dict(provider.config, count=sum(1 for _ in self.indexed_tracks(provider.config.get('device'))))

    def player_index_needs_scan(self, provider):
        if provider is self.primary_local:
            return self.meta('local_index_needs_scan', False)
        return provider.config.get('device') in self.meta('player_indexes_need_scan', [])

    def set_player_index_scan(self, device, needed):
        if device == self.primary_local_config.get('device'):
            self.set_meta('local_index_needs_scan', needed)
        else:
            devices = set(self.meta('player_indexes_need_scan', []))
            if needed:
                devices.add(device)
            else:
                devices.discard(device)
            self.set_meta('player_indexes_need_scan', sorted(devices))

    def player_display_name(self, device=None):
        device = self.device if device is None else device
        return (self.meta('player_aliases', {}).get(device) or
                self.meta('player_names', {}).get(device) or 'Unicorn Player')

    def local_bound(self):
        return bool(self.local_config.get('enabled') and self.device and self.local_config.get('device')==self.device)

    def scan_local(self, provider=None, *, start_analysis=True):
        provider = provider or self.local
        device = provider.config.get('device')
        if not provider.config.get('enabled'):raise f.Failure('Enable and configure the local player first.')
        provider.call('scan')
        for _ in range(20):
            player_status=provider.call('status')
            if not player_status.get('updating'):break
            time.sleep(.25)
        else:raise f.Failure('Local library scan is still running; try again shortly.')
        result=provider.call('library')
        songs=result.get('items',[])
        if not isinstance(songs,list) or len(songs)>1000:raise f.Failure('Local library must contain at most 1000 indexed tracks.')
        cleaned=[]
        for song in songs:
            if not isinstance(song,dict) or not LOCAL.fullmatch(str(song.get('uri',''))):raise f.Failure('Invalid local track returned by player.')
            cleaned.append(dict(song,source='local',url='',art='/api/local-art/'+song['uri'][6:]))
        with self.lock:
            verified_at = self.meta('local_library_index_verified_at', {})
            if device:
                verified_at[device] = time.time()
            with self.db:
                self.db.execute('DELETE FROM local_art')
                self.art_errors.clear()
                if provider is self.primary_local:
                    self.db.execute('DELETE FROM local_tracks')
                    self.db.executemany('INSERT INTO local_tracks VALUES(?,?)', [(s['uri'],json.dumps(s)) for s in cleaned])
                else:
                    self.db.execute('DELETE FROM player_local_tracks WHERE device=?', (device,))
                    self.db.executemany('INSERT INTO player_local_tracks VALUES(?,?,?)',
                                        [(device,s['uri'],json.dumps(s)) for s in cleaned])
                self.db.execute('INSERT OR REPLACE INTO room_meta VALUES(?,?)',
                                ('local_library_index_verified_at', json.dumps(verified_at)))
            if isinstance(result.get('filenames'), dict):
                names = self.meta('local_library_filenames', {})
                names[device] = result['filenames']
                self.set_meta('local_library_filenames', names)
            self.set_player_index_scan(device, False)
            self.local_error=''
        response={'count':len(cleaned)}
        if not start_analysis:
            return response
        try:
            if player_status.get('agent_version',0)<6:raise f.Failure('Update the Unicorn Player agent to v0.7.0 before cached analysis. No old copy job was started.')
            response['loudness']=provider.call('loudness_start',target=provider.config.get('loudness_target',-14))
        except f.Failure as error:response['loudness_error']=str(error)
        return response

    def local_search(self,query,offset,limit,device=None):
        terms=query.get('q',[''])[0].strip().casefold().split()
        title=query.get('track',[''])[0].strip().casefold();artist=query.get('artist',[''])[0].strip().casefold()
        album=query.get('album',[''])[0].strip().casefold();year=query.get('year',[''])[0].strip()
        exact=query.get('exact',['0'])[0]=='1'
        if exact and not title:raise f.Failure('Enter a title for exact matching.')
        matches=[]
        for row in self.indexed_tracks(device):
            song=json.loads(row['metadata']);name=song.get('name','').casefold()
            hay=' '.join(str(song.get(k,'')) for k in ('name','artists','album','year')).casefold()
            if any(t not in hay for t in terms):continue
            if title and (name!=title if exact else title not in name):continue
            if artist and artist not in song.get('artists','').casefold():continue
            if album and album not in song.get('album','').casefold():continue
            if year:
                bounds=year.split('-')
                if len(bounds)>2 or any(not re.fullmatch(r'\d{4}',v) for v in bounds) or bounds[0]>bounds[-1]:raise f.Failure('Use a four-digit year or year range.')
                if not bounds[0]<=song.get('year','')<=bounds[-1]:continue
            song['house_favorite']=bool(self.db.execute('SELECT 1 FROM favorites WHERE uri=?',(song['uri'],)).fetchone())
            matches.append(song)
        matches.sort(key=lambda s:(s['name'].casefold(),s['uri']))
        return matches[offset:offset+limit],len(matches)

    def local_artwork(self, digest):
        # Artwork SSH work must never hold the playback worker's global lock.
        with self.art_lock:
            return self.fetch_local_artwork(digest)

    def fetch_local_artwork(self, digest):
        from mpd_agent import image_type, MAX_ART
        uri = 'local:' + digest
        with self.lock:
            if not LOCAL.fullmatch(uri) or not self.local_config.get('enabled'):
                raise LookupError('Local artwork unavailable.')
            if self.player_index_needs_scan(self.local) or not self.indexed_tracks(uri=uri).fetchone():
                raise LookupError('Local file not indexed.')
            provider = self.local
            cache_key = uri if provider is self.primary_local else provider.config['device'] + ':' + uri
            cached = self.db.execute('SELECT * FROM local_art WHERE uri=?',(cache_key,)).fetchone()
            if cached and (cached['data'] or time.time()-cached['updated'] < 300):
                return cached['mime'], bytes(cached['data'])
        failed = self.art_errors.get(cache_key)
        if failed and time.monotonic() < failed[0]:
            raise f.Failure(failed[1])
        try: result = provider.call('picture', uri=uri)
        except f.Failure as error:
            with self.lock:
                if len(self.art_errors)>=256:self.art_errors.pop(next(iter(self.art_errors)))
                self.art_errors[cache_key]=(time.monotonic()+30,str(error))
            raise
        encoded = result.get('data', '')
        if not isinstance(encoded, str) or len(encoded) > (MAX_ART+2)//3*4:
            raise f.Failure('Local artwork response is too large.')
        try: raw = base64.b64decode(encoded, validate=True)
        except ValueError as error: raise f.Failure('Invalid local artwork response.') from error
        mime = image_type(raw) if raw else ''
        if raw and (not mime or len(raw)>MAX_ART): raise f.Failure('Unsupported local artwork.')
        if raw:
            mime, raw = artwork_thumbnail(raw)
        self.art_errors.pop(cache_key, None)
        with self.lock, self.db:
            size = self.db.execute('SELECT coalesce(sum(length(data)),0) FROM local_art').fetchone()[0]
            while size + len(raw) > 64*1024*1024:
                old = self.db.execute('SELECT uri,length(data) FROM local_art ORDER BY updated LIMIT 1').fetchone()
                if not old: break
                self.db.execute('DELETE FROM local_art WHERE uri=?',(old[0],));size-=old[1]
            self.db.execute('INSERT OR REPLACE INTO local_art VALUES(?,?,?,?)',(cache_key,mime,raw,time.time()))
        return mime, raw

    def apply_local_volume(self, volume, provider=None):
        if type(volume) is not int or not 0 <= volume <= 100:
            raise f.Failure('Local volume must be a whole number from 0 to 100.')
        provider = provider or self.local
        live = bool(self.local_active and provider is self.local)
        if live:
            self.owned_local_status()
            options={'volume':volume}
            if provider.config.get('normalization_enabled'):options.update(normalize=True,target=provider.config.get('loudness_target',-14))
            result = provider.call('volume', **options)
            if result.get('volume') != volume: raise f.Failure('MPD did not confirm the requested volume.')
        key='normalized_volume' if provider.config.get('normalization_enabled') else 'volume'
        config = dict(provider.config, **{key:volume})
        self.persist_local_connection(config)
        response={'volume':volume,'live':live}
        if live and provider.config.get('normalization_enabled') and 'applied_volume' in result:
            response['applied_volume']=result['applied_volume']
        return response

    def mark_manual_playback_stop(self):
        self.spotify_request_verification = None
        self.startup_pending = None
        self.set_meta('manual_playback_stop', time.time())

    def update_boot_status(self, device, boot_id, message, consumed=False):
        statuses = self.meta('boot_start_status', {})
        update = {'boot_id':boot_id, 'message':message, 'consumed':consumed}
        if statuses.get(device) != update:
            statuses[device] = update
            self.set_meta('boot_start_status', statuses)

    def handle_player_boot(self, device, snapshot):
        if self.soloist_recovery_running(device):
            return
        boot_id, uptime = snapshot.get('boot_id'), snapshot.get('uptime')
        if not isinstance(boot_id, str) or not re.fullmatch(r'[a-f0-9-]{36}', boot_id) or type(uptime) not in (int,float) or not uptime >= 0:
            return
        progress = self.meta('shutdown_progress', {})
        shutdown = progress.get(device)
        if shutdown and (boot_id != shutdown.get('boot_id') and
                         time.time() - uptime > shutdown['accepted_at']):
            del progress[device]
            self.set_meta('shutdown_progress', progress)
        previous = self.meta('boot_start_status', {}).get(device, {})
        saved = self.meta('player_spotify_volume', {}).get(device, {})
        restored = self.meta('player_spotify_volume_boot', {})
        devices = None
        pending = self.spotify_volume_restore.get(device)
        expired = pending and pending['boot_id'] == boot_id and time.monotonic() >= pending['deadline']
        if (not expired and not self.library_writes_running(device) and type(saved.get('volume')) is int
                and saved.get('applied_at', 0) < time.time() - uptime
                and restored.get(device) != boot_id):
            try:
                devices = self.api.call('/me/player/devices').get('devices', [])
                selected = next((row for row in devices if row.get('id') == device
                                 and not row.get('is_restricted') and row.get('supports_volume') is True), None)
                if selected:
                    restore = self.spotify_volume_restore.get(device)
                    if not restore or restore['boot_id'] != boot_id:
                        restore = {'boot_id':boot_id, 'attempts':0, 'deadline':time.monotonic()+60}
                        self.spotify_volume_restore[device] = restore
                    if selected.get('volume_percent') == saved['volume']:
                        restored[device] = boot_id
                        self.set_meta('player_spotify_volume_boot', restored)
                        self.spotify_volume_restore.pop(device, None)
                    elif restore['attempts'] < 3 and time.monotonic() < restore['deadline']:
                        restore['attempts'] += 1
                        self.api.call('/me/player/volume', 'PUT',
                                      params={'device_id':device, 'volume_percent':saved['volume']})
            except f.Failure:
                # Connect can report the device before accepting a volume command.
                # Retry on the next boot probe without blocking session startup.
                devices = None
        if uptime > 600:
            if previous.get('boot_id') == boot_id and not previous.get('consumed'):
                self.update_boot_status(device, boot_id, 'Power-on start timed out waiting for playback.', True)
            return
        if previous.get('boot_id') == boot_id and previous.get('consumed'):
            return
        def report(message, consumed=False):
            self.update_boot_status(device, boot_id, message, consumed)

        if self.library_writes_running(device):
            report('Power-on start is waiting for the library operation to finish.')
            return
        if self.meta('player_auto_start', {}).get(device, True) is not True:
            report('Power-on start is off for this player.', True)
            return
        if self.meta('manual_playback_stop', 0) >= time.time() - uptime - 2:
            report('Power-on start skipped because the host stopped or paused playback.', True)
            return
        if self.enabled or self.startup_pending or self.local_active:
            owner = self.startup_pending['device'] if self.startup_pending else self.device
            report('Session already active for this player.' if owner == device
                   else 'Another player owns the session. Use the Host Desk to move it.', True)
            return
        if self.db.execute("SELECT 1 FROM songs WHERE state IN ('sending','accepted','queued','uncertain')").fetchone():
            report('Power-on start is held until outstanding playback is reconciled.', True)
            return
        local_status = None
        try:
            if devices is None:
                devices = self.api.call('/me/player/devices').get('devices', [])
            if not any(item.get('id') == device and not item.get('is_restricted') for item in devices):
                report(f'{self.player_display_name(device)} booted. Waiting for its Soloist player to appear.')
                return
            current = self.api.call('/me/player')
            actual = (current.get('device') or {}).get('id')
            if current.get('is_playing') and actual != device:
                report('Spotify is playing on another device. Use the Host Desk to move it.', True)
                return
            provider = self.linked_player(device)
            if provider:
                try:
                    local_status = provider.call('status')
                except f.Failure:
                    report(f'{self.player_display_name(device)} booted. Waiting for local playback to be ready.')
                    return
                if local_status.get('state') in ('play', 'pause'):
                    report('MPD is active outside this session. Stop it before starting Spotify.', True)
                    return
        except f.Failure:
            report(f'{self.player_display_name(device)} booted. Waiting to verify Spotify playback.')
            return
        # Persist the decision before making a playback mutation. Never replay it after a lost response.
        report('Starting this player after power-on.', True)
        try:
            self.start_session(device, self.accepting, local_status=local_status)
        except (f.Failure, OSError) as error:
            report('Power-on start needs attention: ' + str(error), True)
        else:
            report('Power-on startup sent. See Playback for current session status.' if self.startup_pending
                   else 'Session started after power-on.', True)

    def update_shutdown_probe(self, device, result):
        progress = self.meta('shutdown_progress', {})
        current = progress.get(device)
        if not current or current.get('phase') != 'waiting':
            return
        elapsed = time.time() - current['accepted_at']
        if result.get('boot_id') or result.get('reachable'):
            current['failures'] = 0
        elif result.get('offline') and elapsed >= 5:
            current['failures'] += 1
            if current['failures'] >= 2:
                current.update(phase='offline', completed_at=time.time(), message=f'{self.player_display_name(device)} is offline after shutdown. Confirm it has finished shutting down before switching off the amp.')
        if current['phase']=='waiting' and elapsed >= 90:
            current.update(phase='unknown', message=f'Shutdown completion could not be verified. Check {self.player_display_name(device)} before switching off the amp.')
        self.set_meta('shutdown_progress', progress)

    def check_linked_player_boot(self):
        probe = self.boot_probe
        if probe and 'result' in probe:
            self.boot_probe = None
            if probe['connection'] is self.linked_player(probe['device']):
                self.update_shutdown_probe(probe['device'], probe['result'])
                result = probe['result']
                if result.get('boot_id') or result.get('reachable') or result.get('upgrade_required'):
                    self.linked_reachability[probe['device']] = (probe['connection'], time.monotonic())
                else:
                    self.linked_reachability.pop(probe['device'], None)
                if probe['result'].get('upgrade_required'):
                    self.update_boot_status(probe['device'], '', 'Playback helper update needed.')
                else:
                    snapshot = probe['result']
                    if snapshot.get('boot_id') and not self.meta('boot_start_status', {}).get(probe['device'], {}).get('boot_id'):
                        self.update_boot_status(probe['device'], '', 'Playback helper is ready for power-on start.')
                    if snapshot.get('boot_id'):
                        self.soloist_recovery_boots[probe['device']] = (probe['connection'], snapshot)
                    self.handle_player_boot(probe['device'], snapshot)
            probe = None
        due = time.monotonic()
        if probe:
            return
        providers = [self.primary_local, *self.additional_locals.values()]
        ready = [p for p in providers if p.config.get('enabled') and p.config.get('device')
                 and self.boot_probe_devices.get(p.config['device'], 0) <= due]
        if not ready:
            return
        connection = min(ready, key=lambda p: self.boot_probe_devices.get(p.config['device'], 0))
        device = connection.config['device']
        shutdown = self.meta('shutdown_progress', {}).get(device, {})
        boot = self.meta('boot_start_status', {}).get(device, {})
        awaiting_readiness = boot.get('boot_id') and not boot.get('consumed')
        self.boot_probe_devices[device] = due + (2 if shutdown.get('phase') == 'waiting' else 5 if awaiting_readiness else 15)
        probe = {'device':device, 'connection':connection}
        self.boot_probe = probe

        def read_boot():
            try:
                if shutdown.get('phase') == 'waiting':
                    reachability = connection.shutdown_reachability()
                    if not reachability.get('reachable'):
                        probe['result'] = reachability
                        return
                probe['result'] = connection.call('boot_status')
            except f.Failure as error:
                message = str(error)
                probe['result'] = {'upgrade_required':'Unknown action' in message,
                                   'offline':'SSH connection failed' in message or 'connection/response failed' in message}
            except Exception:
                probe['result'] = {}

        threading.Thread(target=read_boot, daemon=True).start()

    def linked_player_recently_reachable(self, device):
        provider, checked = self.linked_reachability.get(device, (None, 0))
        return provider is not None and provider is self.linked_player(device) and time.monotonic() - checked < 45

    def soloist_recovery_status(self):
        return {device:entry.get('status', '') for device, entry in self.soloist_recovery_entries.items()
                if entry.get('connection') is self.linked_player(device)}

    def set_soloist_recovery_status(self, device, entry, status):
        if entry.get('status') != status:
            entry['status'] = status
            self.diagnostics.emit('soloist.recovery', device=self.diagnostics.opaque(device), status=status)

    def check_soloist_recovery(self):
        now = time.monotonic()
        job = self.soloist_recovery_job
        if job:
            if 'result' not in job:
                return
            self.soloist_recovery_job = None
            device, entry, result = job['device'], job['entry'], job['result']
            if entry['connection'] is self.linked_player(device):
                status = result.get('deferred') or ('verifying' if result.get('restarted') else
                                                   'helper' if result.get('unsupported') else 'failed')
                entry['next_retry'] = now + 60
                self.set_soloist_recovery_status(device, entry, status)
                if result.get('deferred'):
                    attempts = self.meta('soloist_recovery_attempts', {})
                    if attempts.get(device) == entry['boot_id']:
                        attempts.pop(device)
                        self.set_meta('soloist_recovery_attempts', attempts)
        if now < self.soloist_recovery_due:
            return
        self.soloist_recovery_due = now + 25
        reachable = [(device, connection, snapshot)
                     for device, (connection, snapshot) in self.soloist_recovery_boots.items()
                     if self.linked_player_recently_reachable(device) and connection is self.linked_player(device)
                     and snapshot.get('uptime', 0) >= 45]
        if not reachable:
            return
        try:
            listing = self.api.call('/me/player/devices').get('devices')
            if not isinstance(listing, list):
                return
        except f.Failure:
            return
        listed = {item.get('id') for item in listing if not item.get('is_restricted')}
        attempts = self.meta('soloist_recovery_attempts', {})
        for device, connection, snapshot in reachable:
            entry = self.soloist_recovery_entries.get(device)
            boot_id = snapshot['boot_id']
            if device in listed:
                if entry and entry.get('status') != 'available':
                    self.set_soloist_recovery_status(device, entry, 'available')
                    entry.pop('missing_since', None)
                continue
            if not entry or entry['connection'] is not connection or entry['boot_id'] != boot_id:
                entry = {'connection':connection, 'boot_id':boot_id}
                self.soloist_recovery_entries[device] = entry
            if 'missing_since' not in entry:
                entry['missing_since'] = now
                self.set_soloist_recovery_status(device, entry, 'waiting')
                continue
            if entry.get('status') == 'verifying':
                if now >= entry.get('next_retry', 0):
                    self.set_soloist_recovery_status(device, entry, 'missing')
                continue
            if attempts.get(device) == boot_id:
                if entry.get('status') == 'waiting':
                    self.set_soloist_recovery_status(device, entry, 'missing')
                continue
            if now - entry['missing_since'] < 20 or now < entry.get('next_retry', 0):
                continue
            shutdown = self.meta('shutdown_progress', {}).get(device, {})
            if (shutdown.get('phase') in ('waiting','offline') or
                    self.soloist_maintenance_jobs.get(device, {}).get('pending')):
                continue
            try:
                self.soloist_apply_idle(device)
            except f.Failure:
                self.set_soloist_recovery_status(device, entry, 'busy')
                continue
            attempts[device] = boot_id
            self.set_meta('soloist_recovery_attempts', attempts)
            self.set_soloist_recovery_status(device, entry, 'checking')
            self.queue_soloist_recovery(device, entry)
            break

    def queue_soloist_recovery(self, device, entry):
        job = {'device':device, 'entry':entry}
        self.soloist_recovery_job = job

        def recover():
            try:
                job['result'] = entry['connection'].call('soloist_recover', boot_id=entry['boot_id'])
            except f.Failure as error:
                job['result'] = {'unsupported':'Unknown action' in str(error)}
            except Exception:
                job['result'] = {}

        threading.Thread(target=recover, daemon=True).start()

    def soloist_recovery_running(self, device):
        return bool(self.soloist_recovery_job and self.soloist_recovery_job['device'] == device)

    def end_session_device(self):
        return (self.startup_pending or {}).get('device') or self.device

    def stop_session_handoff(self):
        self.background_request_hold = None
        self.mark_manual_playback_stop()
        self.enabled = False
        self.idle_ready = False
        self.background_armed = False
        self.background_pending = None
        self.background_message = ''
        self.background_shuffle_command = None
        self.shuffle_disable_retry = None
        self.verified_background_context = None
        self.startup_settle_until = 0

    def visible_shutdown_progress(self):
        now = time.time()
        return {device: item for device, item in self.meta('shutdown_progress', {}).items()
                if not item.get('dismissed') and
                (item.get('phase') != 'offline' or now < item.get('completed_at', item['accepted_at']) + SESSION_NOTICE_SECONDS)}

    def visible_ended_session(self):
        record = self.meta('ended_session', {})
        if record.get('pause_warning'):
            return record
        if record.get('shutdown_accepted'):
            progress = self.visible_shutdown_progress().get(record.get('device'), {})
            if progress.get('scope') != 'session' or progress.get('phase') != 'offline':
                return {}
            completed_at = progress.get('completed_at')
        else:
            completed_at = record.get('completed_at')
        if isinstance(completed_at, (int, float)) and time.time() < completed_at + SESSION_NOTICE_SECONDS:
            return record
        return {}

    def dismiss_shutdown_notice(self, device, accepted_at):
        progress = self.meta('shutdown_progress', {})
        item = progress.get(device)
        if item and item.get('accepted_at') == accepted_at and item.get('phase') in ('offline','unknown'):
            item['dismissed'] = True
            self.set_meta('shutdown_progress', progress)
        return {'ok':True}

    def shutdown_notice(self, device, scope):
        return {'accepted_at':time.time(), 'phase':'waiting', 'failures':0, 'scope':scope,
                'boot_id':self.meta('boot_start_status', {}).get(device, {}).get('boot_id'),
                'message':f'{self.player_display_name(device)} is shutting down. Wait before switching off the amp.'}

    def stop_and_verify_mpd(self, provider, status):
        if status.get('state') == 'stop':
            return
        try:
            provider.call('stop')
            stopped = provider.call('status').get('state') == 'stop'
        except f.Failure as error:
            raise f.Failure('Could not stop local playback. Check the player and try again.') from error
        if not stopped:
            raise f.Failure('Local playback did not confirm it stopped. Check the player and try again.')

    def request_player_poweroff(self, provider, status):
        self.stop_and_verify_mpd(provider, status)
        if provider.call('power_off').get('shutdown_accepted') is not True:
            raise f.Failure('The player did not confirm the shutdown request.')

    def shutdown_standby_player(self, device):
        if self.library_writes_running(device):
            raise f.Failure('Wait for the local library operation before shutting down a player.')
        provider = self.linked_player(device)
        if not provider or not provider.config.get('enabled'):
            raise f.Failure('Select an available linked Unicorn Player.')
        if device in (self.device, self.end_session_device()):
            raise f.Failure('This player is the session target. Use End Session.')
        progress = self.meta('shutdown_progress', {})
        if progress.get(device, {}).get('phase') == 'waiting':
            return {'shutdown_accepted':True}
        online = self.api.call('/me/player/devices').get('devices', [])
        target = next((item for item in online if item.get('id') == device and not item.get('is_restricted')), None)
        if not target:
            raise f.Failure('This player is unavailable. Refresh players and try again.')
        status = provider.call('status')
        if type(status.get('agent_version')) is not int or status['agent_version'] < 10:
            raise f.Failure('Update this player’s playback helper to enable graceful shutdown.')
        playback = self.api.call('/me/player')
        if target.get('is_active') or (playback.get('device') or {}).get('id') == device or status.get('state') == 'play':
            raise f.Failure('This player is active. Stop its playback or use End Session for the current session.')
        self.request_player_poweroff(provider, status)
        progress[device] = self.shutdown_notice(device, 'standby')
        self.set_meta('shutdown_progress', progress)
        self.boot_probe_devices.pop(device, None)
        return {'shutdown_accepted':True}

    def finish_session_end(self, device, progress, *, shutdown=False, warning=''):
        self.retire_session_announcements()
        now = time.time()
        gathering = self.meta('gathering') + 1
        if shutdown:
            progress[device] = self.shutdown_notice(device, 'session')
            result = {'shutdown_accepted': True}
        else:
            progress.pop(device, None)
            result = {'shutdown_accepted': False, 'message': 'Session ended. ' + warning if warning else 'Session ended.',
                      'pause_warning': bool(warning)}
        settings = {'local_active':None, 'next_request':None, 'selection_count':0, 'last_selection':None,
                    'background_override':{}, 'active_gathering_profile':{}, 'start_gathering_background':False,
                    'gathering':gathering, 'gathering_started':now, 'shutdown_progress':progress,
                    'ended_session':dict(result, device=device, gathering=gathering,
                                         completed_at=None if shutdown else now)}
        with self.db:
            self.db.execute("UPDATE songs SET state='removed',detail='Archived at end of session' "
                            "WHERE state IN ('waiting','sending','accepted','queued','uncertain')")
            self.db.execute("UPDATE songs SET state='past',detail='Session ended' WHERE state='playing'")
            self.db.execute("UPDATE plays SET outcome='unknown' WHERE outcome='observing'")
            self.db.executemany('INSERT OR REPLACE INTO room_meta VALUES(?,?)',
                                [(key,json.dumps(value)) for key, value in settings.items()])
        self.session_started = False
        self.local_active = self.now = self.observed_device = None
        self.spotify_upcoming = {'items':[], 'updated':0, 'error':''}
        self.boot_probe_devices.pop(device, None)
        self.reason, self.error = 'Handoff stopped by host.', ''
        self.request_playback_refresh()
        return result

    def end_linked_session(self, device, status=None):
        if self.timeline_media_active():
            raise f.Failure('Wait for the current announcement to finish.')
        if self.library_writes_running(device):
            raise f.Failure('Wait for the local library operation before shutting down this player.')
        if not device or device != self.device or self.end_session_device() != device or not self.local_bound():
            raise f.Failure('Select the active session’s linked Unicorn Player before ending it.')
        progress = self.meta('shutdown_progress', {})
        if progress.get(device, {}).get('phase') in ('waiting', 'offline'):
            return {'shutdown_accepted': True}
        self.stop_session_handoff()
        try:
            self.request_player_poweroff(self.local, self.local.call('status') if status is None else status)
        except f.Failure as error:
            self.reason = self.error = ('Handoff stopped. Playback helper update needed for graceful shutdown.'
                                        if 'Unknown action' in str(error) else 'Handoff stopped. ' + str(error))
            self.reason = self.error = self.error.rstrip('.') + '. The queue was kept.'
            raise f.Failure(self.error) from error
        return self.finish_session_end(device, progress, shutdown=True)

    def end_session(self, device, gathering=None, *, shutdown=None):
        if self.timeline_media_active():
            raise f.Failure('Wait for the current announcement to finish.')
        if self.library_writes_running(device):
            raise f.Failure('Wait for the local library operation before ending the session.')
        if not device or device != self.end_session_device():
            raise f.Failure('Select the current session player before ending it.')
        if gathering is not None and gathering != self.meta('gathering'):
            raise f.Failure('The gathering changed. Refresh Playback before ending it.')
        progress = self.meta('shutdown_progress', {})
        if progress.get(device, {}).get('phase') in ('waiting', 'offline') and not self.enabled:
            return {'shutdown_accepted': True}
        previous = self.meta('ended_session', {})
        if (not self.enabled and not self.startup_pending and previous.get('gathering') == self.meta('gathering')
                and previous.get('device') == device
                and not self.db.execute("SELECT 1 FROM songs WHERE state='waiting'").fetchone()):
            return {key: value for key, value in previous.items() if key not in ('device', 'gathering', 'completed_at')}

        # Stop dispatch before any remote check. A failed or slow pause cannot resume handoff.
        self.stop_session_handoff()
        provider = self.linked_player(device)
        linked = provider and provider.config.get('enabled')
        if shutdown is not False and device == self.device and self.local_bound():
            try:
                status = self.local.call('status')
                helper = status.get('agent_version')
            except f.Failure:
                helper = None
            if type(helper) is int and helper >= 10:
                return self.end_linked_session(device, status)
        if shutdown is True:
            raise f.Failure('Managed shutdown could not be verified. Check the helper or end the session and leave the player on.')

        warnings = []
        if shutdown is False and linked and not self.local_active:
            self.stop_and_verify_mpd(provider, provider.call('status'))
        if self.local_active:
            if device != self.device or not self.local_bound():
                raise f.Failure('Local playback ownership needs review before ending the session.')
            # Keep local ownership if MPD cannot be confirmed stopped.
            try:
                self.stop_local_owned()
            except f.Failure as error:
                self.reason = self.error = 'Handoff stopped. ' + str(error)
                raise
        try:
            state = self.api.call('/me/player')
            if state.get('is_playing') and (state.get('device') or {}).get('id') == device:
                self.api.call('/me/player/pause', 'PUT', params={'device_id': device})
                state = self.api.call('/me/player')
                if state.get('is_playing') and (state.get('device') or {}).get('id') in (None, device):
                    warnings.append('The session ended, but Spotify did not confirm that playback stopped. Check the player for audio.')
            elif not (state.get('device') or {}).get('id'):
                warnings.append('Spotify did not report an active player. Check the device if music continues.')
        except f.Failure:
            warnings.append('The session ended, but Spotify did not confirm that playback stopped. Check the player for audio.')
        # A startup may have targeted a new device that was never committed as the saved player.
        return self.finish_session_end(device, progress, warning=' '.join(warnings))

    def soloist_connection(self, device):
        provider = self.linked_player(device)
        if not provider or not provider.config.get('enabled'):
            raise f.Failure('Select a linked Unicorn Player in Player settings.')
        return provider

    def soloist_apply_idle(self, device):
        if (self.soloist_recovery_running(device) or self.startup_pending or self.timeline_media_active()
                or self.library_writes_running(device)
                or (device == self.device and (self.enabled or self.local_active or self.db.execute(
                    "SELECT 1 FROM songs WHERE state IN ('sending','accepted','queued','uncertain','playing')"
                ).fetchone()))):
            raise f.Failure('Wait for the player to be idle before updating Soloist.')
        playback = self.api.call('/me/player')
        if playback.get('is_playing') and (playback.get('device') or {}).get('id') in (None, device):
            raise f.Failure('Spotify is playing. Soloist maintenance was deferred.')

    def soloist_update(self, action, device):
        connection = self.soloist_connection(device)
        if self.soloist_maintenance_jobs.get(device, {}).get('pending'):
            raise f.Failure('Soloist is checking or staging an update on this player.')
        if action == 'apply':
            self.soloist_apply_idle(device)
        try:
            result = connection.call('soloist_update_'+action)
        except f.Failure as error:
            if 'Unknown action' in str(error):
                raise f.Failure('Install the updated agent on the linked Unicorn Player first.') from error
            raise
        if action == 'apply':
            try:
                devices = self.api.call('/me/player/devices').get('devices', [])
                discovered = any(item.get('id') == device and not item.get('is_restricted') for item in devices)
            except f.Failure:
                discovered = False
            result['discovery_confirmed'] = discovered
            results = self.meta('soloist_update_results', {})
            results[device] = result
            self.set_meta('soloist_update_results', results)
        elif action == 'status':
            previous = self.meta('soloist_update_results', {}).get(device, {})
            if previous.get('installed') == result.get('installed'):
                result['discovery_confirmed'] = previous.get('discovery_confirmed')
        if device == self.device:
            self.set_meta('soloist_update_status', {'device':device, **result})
        return result

    def check_soloist_on_session_start(self):
        if not self.local_bound():
            return
        device, connection = self.device, self.local
        job = self.soloist_session_check = {'device':device, 'connection':connection}
        self.set_meta('soloist_update_status', {})

        def read():
            try:
                job['result'] = connection.call('soloist_update_status')
            except f.Failure:
                job['result'] = None

        threading.Thread(target=read, daemon=True).start()

    def collect_soloist_session_status(self):
        job = self.soloist_session_check
        if not job or 'result' not in job:
            return
        self.soloist_session_check = None
        if job['result'] and job['device'] == self.device and job['connection'] is self.local:
            self.set_meta('soloist_update_status', {**job['result'], 'device':self.device})

    def queue_soloist_update(self, action, device):
        connection = self.soloist_connection(device)
        if self.soloist_maintenance_jobs.get(device, {}).get('pending'):
            raise f.Failure('Soloist is already checking or staging an update on this player.')
        job = {'pending':True, 'connection':connection}
        self.soloist_maintenance_jobs[device] = job

        def run():
            try:
                result = connection.call('soloist_update_'+action)
            except f.Failure as error:
                result = {'error': 'Install the updated agent on the linked Unicorn Player first.'
                          if 'Unknown action' in str(error) else str(error)}
            except Exception:
                result = {'error':'The Soloist maintenance check failed.'}
            job.update(result, pending=False)

        threading.Thread(target=run, daemon=True).start()
        return {'pending':True}

    def scheduled_soloist_update(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        settings = self.meta('soloist_update_schedule', {})
        now = datetime.now(ZoneInfo(self.room['timezone']))
        if now.hour != settings.get('hour', 3):
            return
        today = now.strftime('%Y-%m-%d')
        attempts = self.meta('soloist_update_attempts', {})
        messages = self.meta('soloist_update_schedule_messages', {})
        for device, opted_in in settings.get('players', {}).items():
            provider = self.linked_player(device)
            if not opted_in or not provider or not provider.config.get('enabled') or attempts.get(device) == today:
                continue
            try:
                self.soloist_apply_idle(device)
                devices = self.api.call('/me/player/devices').get('devices', [])
                if not any(item.get('id') == device and not item.get('is_restricted') for item in devices):
                    raise f.Failure('Scheduled update deferred because the linked Spotify player is unavailable.')
                staged = self.soloist_update('status', device).get('staged')
                if staged and provider.call('status').get('state') != 'stop':
                    raise f.Failure('Local playback is active. Soloist maintenance was deferred.')
                attempts[device] = today
                self.set_meta('soloist_update_attempts', attempts)
                if staged:
                    self.soloist_update('apply', device)
                messages.pop(device, None)
            except f.Failure as error:
                messages[device] = str(error)
            self.set_meta('soloist_update_schedule_messages', messages)

    def local_action(self,sid,route,body):
        if route in ('/api/host/playback-helper-check', '/api/host/playback-helper-update'):
            device = body.get('device')
            if not isinstance(device, str) or not device:
                raise f.Failure('Choose a player first.')
            return self.maintain_helper(device, 'status' if route.endswith('-check') else 'update', playback=True)
        if route in ('/api/host/library-helper-check', '/api/host/library-helper-update', '/api/host/library-helper-auto'):
            device = body.get('device')
            if not isinstance(device, str) or not device:
                raise f.Failure('Choose a player first.')
            if route.endswith('-auto'):
                enabled = body.get('enabled')
                if type(enabled) is not bool:
                    raise f.Failure('Choose whether to update automatically.')
                if enabled and not self.playback_helper_verified(device):
                    provider = self.linked_player(device)
                    if not provider or not provider.config.get('enabled'):
                        raise f.Failure('Save and enable the managed connection first.')
                    status = provider.call('status')
                    if type(status.get('agent_version')) is not int:
                        raise f.Failure('The playback helper did not report its version.')
                    self.remember_playback_helper(provider)
                settings = self.meta('library_auto_update', {})
                settings[device] = enabled
                self.set_meta('library_auto_update', settings)
                self.library_maintenance_due.pop(device, None)
                return {'enabled':enabled}
            return self.maintain_helper(device, 'status' if route.endswith('-check') else 'update')
        if route in ('/api/host/local-library-verify', '/api/host/local-library-verify-status'):
            device = body.get('device')
            if not isinstance(device, str) or not device:
                raise f.Failure('Choose a player first.')
            if route.endswith('-status'):
                return dict(self.library_verification_jobs.get(device, {'phase':'idle'}))
            return self.check_library_helper(device, allow_playback=body.get('allow_playback'))
        if route == '/api/host/local-library-delete':
            if body.get('confirm') is not True:
                raise f.Failure('Confirm the Parent file to delete.')
            return self.parent_library_edit(body.get('device'), body.get('path'))
        if route in ('/api/host/local-library-preview', '/api/host/local-library-preview-status',
                     '/api/host/local-library-sync'):
            device = body.get('device')
            if not isinstance(device, str) or self.meta('local_library_roles', {}).get(device) != 'parent':
                raise f.Failure('Select the Parent library first.')
            if route.endswith('-status'):
                job = dict(self.library_preview_job or {})
                return {key:value for key,value in job.items()
                        if key not in ('connections','source_signature','child_signatures')} if job.get('device') == device else {'phase':'idle'}
            if route.endswith('-sync'):
                if body.get('confirm') is not True:
                    raise f.Failure('Review and confirm the sync preview first.')
                return self.force_library_sync(device, body.get('preview'), body.get('allow_pending'))
            return self.preview_library_sync(device)
        if route == '/api/host/local-library-overview':
            device = body.get('device')
            roles = self.meta('local_library_roles', {})
            if not isinstance(device, str) or roles.get(device) != 'parent':
                raise f.Failure('Select the Parent library first.')
            names = self.meta('local_library_filenames', {}).get(device, {})
            tracks = [json.loads(row['metadata']) for row in self.indexed_tracks(device)]
            for track in tracks:
                track['filename'] = names.get(track['uri'])
            tracks.sort(key=lambda track:(not track['filename'], (track['filename'] or '').casefold(), track['uri']))
            players = [
                {'device':key, 'name':self.player_display_name(key), 'role':role}
                for key, role in roles.items() if role in ('parent','child')
            ]
            provider = self.linked_player(device)
            filename_job = {}
            if any(not track['filename'] for track in tracks):
                filename_job = (self.resolve_library_filenames(device, provider) if body.get('resolve_filenames') is True
                                else self.library_filename_jobs.get(device, {}))
            return {'tracks':tracks, 'players':players,
                    'filename_job':dict(filename_job),
                    'index_verified_at':self.meta('local_library_index_verified_at', {}).get(device),
                    'index_needs_scan':not provider or self.player_index_needs_scan(provider),
                    'space':self.meta('local_library_space', {})}
        if route == '/api/host/local-library-space':
            device = body.get('device')
            provider = self.linked_player(device) if isinstance(device, str) else None
            if not provider or not provider.config.get('enabled'):
                raise f.Failure('Enable a managed connection for this player.')
            try:
                result = provider.call('library_space')
            except f.Failure as error:
                if 'Unknown action' in str(error):
                    raise f.Failure('Update the player helper to read free space.') from error
                raise
            free, total = result.get('free_bytes'), result.get('total_bytes')
            if type(free) is not int or type(total) is not int or not 0 <= free <= total:
                raise f.Failure('The player did not report valid drive space.')
            reading = {'free_bytes':free, 'total_bytes':total, 'checked_at':time.time()}
            readings = self.meta('local_library_space', {})
            readings[device] = reading
            self.set_meta('local_library_space', readings)
            return reading
        if route == '/api/host/local-library-role':
            return self.set_library_role(body.get('device'), body.get('role'))
        if route == '/api/host/playback-helper':
            device = body.get('device')
            provider = self.linked_player(device)
            if not provider or not provider.config.get('enabled'):
                raise f.Failure('Link this player to a Unicorn Player before checking its playback helper.')
            status = provider.call('status')
            version = status.get('agent_version')
            ready = type(version) is int and version >= 9
            if ready:
                self.boot_probe_devices.pop(device, None)
                previous = self.meta('boot_start_status', {}).get(device, {})
                if not previous.get('boot_id'):
                    self.update_boot_status(device, '', 'Playback helper is ready for power-on start.')
            return {'version':version,'ready':ready,'shutdown_supported':type(version) is int and version >= 10}
        if route == '/api/host/soloist-update':
            action = body.get('action', 'status')
            device = body.get('device', self.device)
            schedule = self.meta('soloist_update_schedule', {})
            if action == 'schedule':
                hour, warn_days = body.get('hour'), body.get('warn_days', 14)
                if type(hour) is not int or not 0 <= hour <= 23:
                    raise f.Failure('Choose a maintenance hour from 0 to 23.')
                if type(warn_days) is not int or not 0 <= warn_days <= 90:
                    raise f.Failure('Choose an expiry warning threshold from 0 to 90 days.')
                self.set_meta('soloist_update_schedule', dict(schedule, hour=hour, warn_days=warn_days))
                return {'ok':True}
            if not isinstance(device, str) or not device:
                raise f.Failure('Select a linked Unicorn Player in Player settings.')
            connection = self.soloist_connection(device)
            if action == 'opt-in':
                enabled = body.get('enabled')
                if type(enabled) is not bool:
                    raise f.Failure('Choose whether to apply staged updates when idle.')
                schedule.setdefault('players', {})[device] = enabled
                self.set_meta('soloist_update_schedule', schedule)
                return {'ok':True}
            if action in ('check', 'stage'):
                return self.queue_soloist_update(action, device)
            if action == 'job':
                job = self.soloist_maintenance_jobs.get(device)
                if not job or job['connection'] is not connection:
                    raise f.Failure('No update check is running for this player.')
                return {key:value for key,value in job.items() if key != 'connection'}
            if action not in ('status', 'apply'):
                raise f.Failure('Unknown Soloist maintenance action.')
            result = self.soloist_update(action, device)
            result['schedule_message'] = self.meta('soloist_update_schedule_messages', {}).get(device, '')
            return result
        if route in ('/api/host/output-volume', '/api/host/output-volume-status'):
            device = body.get('device')
            provider = self.linked_player(device)
            if not provider or not provider.config.get('enabled'):
                raise f.Failure('Link this player in Player settings before controlling its output.')
            if route.endswith('-status'):
                action, options = 'output_volume_status', {}
            else:
                volume = body.get('volume')
                if type(volume) is not int or not 0 <= volume <= 100:
                    raise f.Failure('Output level must be a whole number from 0 to 100.')
                action, options = 'output_volume_set', {'volume':volume, 'sink':body.get('sink')}
            try:
                return provider.call(action, **options)
            except f.Failure as error:
                if 'Unknown action' in str(error):
                    raise f.Failure('Update the restricted playback-device agent to enable output volume.') from error
                raise
        if route=='/api/host/player-diagnostics':
            device = body.get('device') or self.device
            provider = self.linked_player(device)
            if not provider or not provider.config.get('enabled'):
                raise f.Failure('Configure the playback-device connection first.')
            result=provider.call('soloist_status')
            devices=self.api.call('/me/player/devices').get('devices',[])
            selected=next((d for d in devices if d.get('id')==device),None)
            result['spotify_device_available']=bool(selected and not selected.get('is_restricted'))
            result['spotify_device_active']=bool(selected and selected.get('is_active'))
            return result
        if route=='/api/host/player-restart':
            if self.soloist_recovery_running(self.device):
                raise f.Failure('Automatic Soloist recovery is already running.')
            if body.get('device') and body['device'] != self.device:
                raise f.Failure('Restart is available for the current session player.')
            if not self.local_bound():raise f.Failure('Select the Spotify device linked to this playback-device connection.')
            if self.local_active:raise f.Failure('Finish or stop the local track before restarting Soloist.')
            if self.db.execute("SELECT 1 FROM songs WHERE state IN ('sending','accepted','queued','uncertain')").fetchone():
                raise f.Failure('Reconcile handed-off or uncertain requests before restarting Soloist.')
            self.enabled=False;self.idle_ready=False
            self.reason='Soloist recovery requested. Refresh devices and start the session after it returns.'
            self.error='';self.next_poll=0
            return self.local.call('soloist_restart')
        if route in ('/api/host/local-volume', '/api/host/local-volume-status',
                     '/api/host/loudness-status', '/api/host/loudness-start',
                     '/api/host/loudness-cancel', '/api/host/loudness-config'):
            device = body.get('device')
            provider = self.linked_player(device) if device else self.local
            if provider is None:
                raise f.Failure('Save a connection for this player first.')
            config = provider.config
            if route.endswith('/local-volume-status'):
                if not device or not config.get('enabled'):
                    raise f.Failure('Select a player with an enabled local connection.')
                status = provider.call('status')
                automatic = bool(config.get('normalization_enabled'))
                try:
                    measured = int(status.get('volume'))
                except (TypeError, ValueError):
                    measured = -1
                settings = {'reference':config.get('normalized_volume', 100)} if automatic else {'fixed':config.get('volume', 50)}
                return dict(settings, mpd_volume=measured if 0 <= measured <= 100 else None,
                            state=status.get('state'))
            if route.endswith('/local-volume'):
                return self.apply_local_volume(body.get('volume'), provider)
            if route.endswith('/loudness-status'):
                return provider.call('loudness_status', target=config.get('loudness_target',-14),
                                     reference=config.get('normalized_volume',100))
            if route.endswith('/loudness-cancel'):
                return provider.call('loudness_cancel')
            from local_loudness import validate_target
            target = validate_target(body.get('target',-14))
            if route.endswith('/loudness-start'):
                if provider.call('status').get('agent_version',0)<6:
                    raise f.Failure('Update the playback-device agent to v0.7.0 before starting cached analysis.')
                return provider.call('loudness_start', target=target)
            if self.local_active and provider is self.local:
                raise f.Failure('Finish local playback before changing loudness mode.')
            enabled = body.get('enabled') is True
            volume = body.get('volume',100)
            if type(volume) is not int or not 0<=volume<=100:
                raise f.Failure('Output level must be between 0 and 100.')
            if enabled:
                status = provider.call('loudness_status', target=target, reference=volume)
                if status.get('method')!='cached-volume-v1':
                    raise f.Failure('Update the playback-device agent for cached-volume analysis.')
                if not status.get('ready'):
                    raise f.Failure('Analyze at least one local file before enabling cached-volume playback. Unanalyzed files remain unavailable until scanned.')
            self.persist_local_connection(dict(config, normalization_enabled=enabled, loudness_target=target,
                                               normalized_volume=volume, loudness_method='cached-volume-v1'))
            return {'enabled':enabled,'volume':volume,'target':target}
        if route=='/api/host/local-config':
            if self.library_writes_running():
                raise f.Failure('Wait for the library operation before changing connections.')
            device = str(body.get('device',''))
            if not device or len(device) > 200:
                raise f.Failure('Choose the matching Spotify playback device.')
            if self.local_active and (device == self.device or not self.primary_local_config.get('device')):
                raise f.Failure('Stop or finish local playback before changing its connection.')
            provider = self.linked_player(device)
            previous = provider.config if provider else {'loudness_method':'cached-volume-v1', 'normalization_enabled':False}
            config=dict(previous,**{'enabled':bool(body.get('enabled')),'host':str(body.get('host','')).strip(),
                    'user':str(body.get('user','')).strip(),'port':int(body.get('port',22)),
                    'device':str(body.get('device','')),'volume':int(body.get('volume',50))})
            if not 1<=config['port']<=65535 or not 0<=config['volume']<=100:raise f.Failure('Invalid port or local volume.')
            if config['enabled']:
                if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}',config['host']) or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}',config['user']):raise f.Failure('Enter a valid player hostname/IP and SSH username.')
                if not config['device']:raise f.Failure('Select the matching Spotify playback device before binding local playback.')
            if config.get('normalization_enabled'):
                config['normalized_volume']=int(body.get('volume',100))
                config['volume']=previous.get('volume',50)
            self.persist_local_connection(config, replace=True)
            if any(config.get(key) != previous.get(key) for key in ('host','user','port','device')):
                self.set_player_index_scan(device, True)
            self.boot_probe_devices.pop(device, None)
            return {'ok':True}
        if route in ('/api/host/local-scan','/api/host/local-test'):
            device = body.get('device')
            provider = self.linked_player(device) if device else self.local
            if not provider or not provider.config.get('enabled'):
                raise f.Failure('Save a connection for this player first.')
            if route.endswith('-scan'):
                if self.library_operation_running():
                    raise f.Failure('Wait for the current library operation before scanning.')
                return self.scan_local(provider)
            status = provider.call('status')
            if type(status.get('agent_version')) is int:
                self.remember_playback_helper(provider)
            return status
        return None

    def find_artists(self, text, offset):
        if not text or len(text) > 150 or not 0 <= offset <= 990:
            raise ValueError('Enter an artist name.')
        results = self.api.call('/search', params={'q':text, 'type':'artist', 'limit':10, 'offset':offset}).get('artists', {})
        artists = []
        for entry in results.get('items', []):
            if entry and re.fullmatch(r'[A-Za-z0-9]{22}', entry.get('id') or ''):
                artists.append({'id':entry['id'], 'name':entry.get('name') or 'Unknown artist',
                                'art':next((image.get('url','') for image in (entry.get('images') or [])), '')})
        return {'artists':artists, 'items':[], 'more':bool(results.get('next')) and offset < 990,
                'offset':offset, 'artist_page_size':10, 'total':None}

    def artist_catalog(self, artist_id, query, offset, limit):
        from web_server import search_options, track
        if not re.fullmatch(r'[A-Za-z0-9]{22}', artist_id):
            raise ValueError('Select a valid Spotify artist.')
        fields = {name:query.get(name, [''])[0].strip() for name in ('track','album','year','exact')}
        if any(fields[k] for k in ('track','album','year')) or fields['exact']=='1':
            search_options(dict(query, q=[''], artist=['']))
        key = (artist_id, *fields.values())
        now = time.monotonic()
        cache = self.artist_catalog_cache
        entry = cache.get(key)
        if not entry or entry['expires'] <= now:
            if len(cache) >= 12:
                cache.pop(next(iter(cache)))
            entry = cache[key] = {'tracks':[], 'seen':set(), 'albums_seen':set(), 'albums':[],
                                  'album_offset':0, 'track_offset':0, 'more_albums':True, 'expires':now+900}
        def more():
            return bool(entry['albums'] or entry['more_albums'])
        calls = 0
        warning = ''
        try:
            while len(entry['tracks']) < offset+limit and more() and calls < 6:
                calls += 1
                if not entry['albums']:
                    page = self.api.call('/artists/'+artist_id+'/albums',
                                         params={'include_groups':'album,single,appears_on,compilation','limit':10,
                                                 'offset':entry['album_offset']})
                    entry['album_offset'] += 10
                    entry['more_albums'] = bool(page.get('next'))
                    for album in page.get('items', []):
                        if not album or not re.fullmatch(r'[A-Za-z0-9]{22}', album.get('id') or '') or album['id'] in entry['albums_seen']:
                            continue
                        entry['albums_seen'].add(album['id'])
                        year = (album.get('release_date') or '')[:4]
                        bounds = fields['year'].split('-')
                        if fields['year'] and not bounds[0] <= year <= bounds[-1]:
                            continue
                        if fields['album'].casefold() not in (album.get('name') or '').casefold():
                            continue
                        entry['albums'].append(album)
                    continue
                album = entry['albums'][0]
                page = self.api.call('/albums/'+album['id']+'/tracks',
                                     params={'limit':10,'offset':entry['track_offset']})
                for item in page.get('items', []):
                    if not item or item.get('is_playable') is False or item.get('restrictions') or not any(
                        artist.get('id') == artist_id for artist in (item.get('artists') or [])
                    ):
                        continue
                    uri = item.get('uri', '')
                    name = (item.get('name') or '').strip().casefold()
                    title = fields['track'].casefold()
                    if (not uri.startswith('spotify:track:') or uri in entry['seen'] or
                            (fields['exact']=='1' and title != name) or (title and title not in name)):
                        continue
                    entry['seen'].add(uri)
                    entry['tracks'].append(track(dict(item, album=album)))
                if page.get('next'):
                    entry['track_offset'] += 10
                else:
                    entry['track_offset'] = 0
                    entry['albums'].pop(0)
        except f.Failure as error:
            if not entry['tracks'][offset:offset+limit]:
                raise
            warning = 'Spotify did not finish loading this catalog page: ' + str(error)
        items = entry['tracks'][offset:offset+limit]
        name = query.get('artist_name', [''])[0].strip()
        if not offset and name and len(name) <= 150 and not any(fields[k] for k in ('track','album','year')) and fields['exact'] != '1':
            if 'top_matches' not in entry:
                matches = {}
                search_artist = name.replace('"', '').replace(chr(92), '')
                for page_offset in range(0, 40, 10):
                    try:
                        ranked = self.api.call('/search', params={
                            'q':'artist:"' + search_artist + '"', 'type':'track',
                            'limit':10, 'offset':page_offset,
                        }).get('tracks', {})
                    except f.Failure:
                        break
                    for item in ranked.get('items', []):
                        if (item and f.TRACK.fullmatch(item.get('uri') or '') and item.get('is_playable') is not False
                                and not item.get('restrictions') and any(a.get('id') == artist_id for a in item.get('artists') or [])):
                            matches.setdefault(item['uri'], track(item))
                            if len(matches) == 10:
                                break
                    if len(matches) == 10 or not ranked.get('next'):
                        break
                entry['top_matches'] = list(matches.values())
            top_matches = entry['top_matches']
        else:
            top_matches = []
        if len(self.catalog) > 2000:
            self.catalog.clear()
        for song in top_matches + items:
            song['house_favorite'] = bool(self.db.execute('SELECT 1 FROM favorites WHERE uri=?',(song['uri'],)).fetchone())
            self.catalog[song['uri']] = song
        return {'items':items, 'top_matches':top_matches, 'total':None if more() else len(entry['tracks']), 'offset':offset,
                'more':len(entry['tracks']) > offset+limit or more(),
                'continue_page':len(entry['tracks']) < offset+limit and more(),
                'warning':warning, 'artist_catalog':True}

    def mixed_search(self, query, *, host=False):
        from web_server import search_options, track
        offset = int(query.get('offset', ['0'])[0])
        limit = int(query.get('limit', ['20'])[0])
        source = query.get('source', ['all'])[0]
        if source not in ('all', 'spotify', 'local') or not 0 <= offset <= 1000000 or limit not in (10, 20, 30):
            raise ValueError('Invalid search source or page.')
        device = query.get('player', [''])[0]
        provider = self.linked_player(device) if device else self.local
        if device and ((not host and device != self.device) or source != 'local' or not provider
                       or not provider.config.get('enabled')):
            raise f.Failure('No local library is linked to this player.')
        mode = query.get('mode', [''])[0]
        if mode not in ('', 'track', 'artist'):
            raise ValueError('Invalid quick search filter.')
        if mode == 'artist' and source != 'local':
            artist_id = query.get('artist_id', [''])[0]
            if artist_id:
                return self.artist_catalog(artist_id, query, offset, limit)
            if query.get('artist', [''])[0].strip():
                raise ValueError('Use either the quick artist filter or the advanced artist field.')
            return self.find_artists(query.get('q', [''])[0].strip(), offset)
        if mode and query.get('q', [''])[0].strip():
            if query.get(mode, [''])[0].strip():
                raise ValueError('Use either the quick filter or the matching advanced field.')
            query = dict(query, **{mode:query['q'], 'q':['']})
        blank = not any(query.get(k, [''])[0].strip() for k in ('q', 'track', 'artist', 'album', 'year'))
        if blank and source != 'local':
            raise ValueError('Enter search text, or choose Local files to browse the library.')
        text, exact = search_options(query) if not blank else ('', None)
        items, local_total, warning = [], 0, ''
        index_ready = provider and provider.config.get('enabled') and not self.player_index_needs_scan(provider)
        if source != 'spotify' and index_ready and (host or self.local_bound()):
            items, local_total = self.local_search(query, offset, limit, provider.config.get('device'))
        more = local_total > offset + limit
        total = local_total if source == 'local' else None
        spotify_offset = max(0, offset - local_total)
        if source != 'local' and len(items) == limit and offset + limit == local_total:
            # Probe the first Spotify page so Next reflects actual availability.
            try:
                spotify = self.api.call('/search', params={'q':text,'type':'track','limit':1,'offset':0}).get('tracks', {})
                more = bool(spotify.get('items'))
                if exact is None and type(spotify.get('total')) is int:
                    total = local_total + spotify['total']
            except f.Failure:
                warning = 'Spotify search is unavailable. Showing matching local files.'
        if source != 'local' and len(items) < limit and spotify_offset <= 990:
            try:
                remaining = limit - len(items)
                while remaining and spotify_offset <= 990:
                    batch = min(remaining, 10)
                    result = self.api.call('/search', params={'q':text,'type':'track','limit':batch,'offset':spotify_offset}).get('tracks', {})
                    items += [track(t) for t in result.get('items', []) if t and (exact is None or t.get('name', '').strip().casefold() == exact)]
                    remaining -= batch
                    spotify_offset += batch
                    more = bool(result.get('next')) and spotify_offset <= 990
                    if exact is None and type(result.get('total')) is int:
                        total = local_total + result['total']
                    if not more:
                        break
            except f.Failure:
                if not items:
                    raise
                total, more = None, False
                warning = 'Spotify search is unavailable. Showing the results retrieved so far.'
        if source == 'local' and not index_ready:
            warning = 'The local library is unavailable.'
            if provider and provider.config.get('enabled'):
                if host:
                    name = self.player_display_name(provider.config.get('device'))
                    warning = (f'The local library for {name} needs a scan. In Host Desk, open Player settings '
                               f'and select {name}. Under Volume controls, expand Local library scan & loudness '
                               'matching and choose Scan library changes.')
                else:
                    warning = 'The local library needs a scan. Ask the host to scan this player’s library.'
            total = None
        if len(self.catalog) > 2000:
            self.catalog.clear()
        for song in items:
            song['house_favorite'] = bool(self.db.execute('SELECT 1 FROM favorites WHERE uri=?',(song['uri'],)).fetchone())
            self.catalog[song['uri']] = song
        return {'items':items, 'more':more, 'offset':offset, 'total':total, 'warning':warning}

    def start_local_request(self, row, spotify):
        if not self.local_bound():
            raise f.Failure('Local playback is not linked to the selected Spotify device. Save its connection in the host desk.')
        status = self.local.call('status')
        if status.get('state') in ('play', 'pause'):
            raise f.Failure('MPD has another active track. Stop it before starting local playback.')
        if status.get('error'): raise f.Failure('MPD reports an error: ' + status['error'])
        self.capture_background(spotify)
        self.arm_background()
        self.check_rules(row)
        normalized=self.local_config.get('normalization_enabled',False)
        if normalized and not self.local.call('loudness_check',uri=row['uri'],target=self.local_config.get('loudness_target',-14),reference=self.local_config.get('normalized_volume',100)).get('ready'):
            raise f.Failure('This local track needs loudness analysis before playback.')
        actual = (spotify.get('device') or {}).get('id')
        if actual and actual != self.device: raise f.Failure('Another Spotify device is active; local playback was not started.')
        self.commit_selection(row['id'])
        self.record_attempt(row,'local')
        self.local_active = {'id':row['id'], 'uri':row['uri'], 'song_id':None, 'starting':True}
        self.set_meta('local_active', self.local_active)
        self.set_meta('local_last_progress', 0)
        try:
            if spotify.get('is_playing'):
                self.api.call('/me/player/pause', 'PUT', params={'device_id':self.device})
                for _ in range(4):
                    observed = self.api.call('/me/player')
                    active_device = (observed.get('device') or {}).get('id')
                    if active_device and active_device != self.device:
                        raise f.Failure('Spotify device changed while pausing; local playback was not started.')
                    if not observed.get('is_playing'): break
                    time.sleep(.25)
                else: raise f.Failure('Spotify pause was not confirmed; local playback was not started.')
            options={'uri':row['uri'],'volume':self.local_config.get('normalized_volume',100) if normalized else self.local_config.get('volume',50)}
            if normalized:options.update(normalize=True,target=self.local_config.get('loudness_target',-14))
            result = self.local.call('play', **options)
            if result.get('song_id') is None: raise f.Failure('Local start response did not identify the MPD queue item.')
            self.local_active.update(song_id=str(result['song_id']), starting=False)
            self.set_meta('local_active', self.local_active)
            self.db.execute("UPDATE songs SET state='past',detail='Replaced at local-source transition' WHERE state='playing'")
            self.db.execute("UPDATE songs SET state='accepted',detail='Local start accepted; awaiting observed playback' WHERE id=?", (row['id'],))
            self.db.commit()
            self.idle_ready = False
        except f.Failure as error:
            self.db.execute("UPDATE songs SET state='uncertain',detail=? WHERE id=?", (str(error),row['id']))
            self.db.commit()
            raise

    def owned_local_status(self, *, allow_stopped_without_item=False):
        active = self.local_active
        for _ in range(2):
            status = self.local.call('status')
            uri, song_id = status.get('uri'), status.get('song_id')
            if not active or (uri == active['uri'] and
                              (active.get('song_id') is None or str(song_id) == active['song_id'])):
                return status
            # A stop with no item can follow natural completion. poll_local
            # still checks the last observed progress before advancing.
            if allow_stopped_without_item and status.get('state') == 'stop' and uri is None and song_id is None:
                return status
            # Older helpers can combine the previous song ID with an empty
            # current item. Retry only an incomplete identity.
            if (uri is None) == (song_id is None):
                break
        raise f.Failure('MPD track ownership changed. Check the local player before reconciling.')

    def stop_local_owned(self):
        if not self.local_active: return
        status = self.local.call('status')
        if status.get('state') != 'stop':
            self.owned_local_status()
            self.local.call('stop')
        if self.local.call('status').get('state') != 'stop':
            raise f.Failure('MPD stop could not be confirmed. Spotify was not started.')
        self.db.execute("UPDATE songs SET state='past',detail='Local playback stopped by host' WHERE id=?", (self.local_active['id'],))
        self.db.commit()
        self.local_active = None
        self.set_meta('local_active', None)

    def poll_local(self):
        active = self.local_active
        status = self.owned_local_status(allow_stopped_without_item=True)
        if active.get('starting'):
            raise f.Failure('Local start is unresolved. Check MPD and reconcile the request before restarting.')
        row = self.db.execute('SELECT * FROM songs WHERE id=?',(active['id'],)).fetchone()
        if not row or row['state'] == 'uncertain':
            raise f.Failure('Local playback requires host reconciliation.')
        try:
            spotify = self.api.call('/me/player')
        except f.Failure:
            if status.get('state') == 'play': self.local.call('pause')
            raise
        actual = (spotify.get('device') or {}).get('id')
        if spotify.get('is_playing') or (actual and actual != self.device):
            # Never stop someone else's MPD item; ownership was verified above.
            if status['state'] != 'stop':
                self.local.call('pause')
                raise f.Failure('Spotify playback resumed or moved during a local track. MPD paused; check both players before restarting.')
            raise f.Failure('Spotify playback resumed or moved during a local track. Check both players before restarting.')
        if status.get('error'): raise f.Failure('MPD reports an error: ' + status['error'])
        song = json.loads(row['metadata'])
        self.now = dict(song, playing=status['state']=='play', progress_ms=status.get('progress_ms',0), normalized=bool(status.get('normalized')))
        self.updated = time.time()
        self.error = ''
        if status['state'] == 'play':
            self.confirm_attempt({'item':song,'device':{'id':self.device},'is_playing':True,'progress_ms':status.get('progress_ms',0)},row,local=True)
            self.set_meta('local_last_progress', status.get('progress_ms',0))
            self.observe_play({'item':song,'device':{'id':self.device},'is_playing':True,'progress_ms':status.get('progress_ms',0)})
            return
        if status['state'] == 'pause':
            return
        if status['state'] != 'stop' or row['state'] != 'playing':
            raise f.Failure('Local playback state could not be confirmed. Check MPD before restarting.')
        duration = song.get('duration_ms') or 0
        previous = self.meta('local_last_progress', 0)
        near_end = duration and previous >= max(0, duration-10000)
        detail = ('Local near-end followed by stop; full completion unverified' if near_end else
                  'Local player stopped before its reported end; completion unverified')
        self.db.execute("UPDATE songs SET state='past',detail=? WHERE id=?", (detail, row['id']))
        self.db.execute("UPDATE plays SET outcome='unknown' WHERE outcome='observing' AND song=?", (row['id'],))
        if not near_end:
            self.diagnostics.emit('playback.local_end_unverified', progress_ms=previous, duration_ms=duration)
        self.db.commit()
        self.local_active = None
        self.set_meta('local_active', None)
        self.idle_ready = True
        if self.enabled and not self.timeline_boundary and not self.timeline_paused():
            next_row = next((r for r in self.queue('') if r['state']=='waiting'),None)
            if next_row: self.start_idle_request(next_row)
            else: self.restore_background(spotify)
    def skip_mixed_request(self):
        pending = self.db.execute("SELECT id FROM songs WHERE state IN ('accepted','queued')").fetchall()
        if any(not self.local_active or r['id'] != self.local_active['id'] for r in pending):
            raise f.Failure('A Spotify request is already handed off. Wait for it or reconcile it before switching sources.')
        if self.db.execute("SELECT id FROM songs WHERE state IN ('sending','uncertain')").fetchone():
            raise f.Failure('Reconcile the uncertain request before skipping.')
        row = next((r for r in self.queue('') if r['state']=='waiting'),None)
        if row: self.check_rules(row)
        enabled = self.enabled
        self.enabled = False
        try:
            if self.local_active: self.stop_local_owned()
            state = self.api.call('/me/player')
            actual = (state.get('device') or {}).get('id')
            if actual and actual != self.device:
                raise f.Failure('Another Spotify device is active; restart on the selected player.')
            if row: self.start_idle_request(row)
            elif enabled:
                self.finish_last_request_skip(state)
                return
            else:
                self.idle_ready = True
                self.now = None
            self.enabled = enabled
            self.reason, self.error, self.next_poll = '', '', 0
        except f.Failure as error:
            self.reason = self.error = 'Skip needs attention: ' + str(error)
            raise
