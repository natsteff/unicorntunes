#!/usr/bin/env python3
"""Manage the music root through a dedicated, restricted SSH command."""
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import shutil
import socket
import subprocess
import stat
import sys
import tempfile
from urllib.request import urlopen
import re

from local_loudness import ANALYSIS_VERSION, ANNOUNCEMENT_CACHE, CACHE_FOLDER, cache, fingerprint, paths, write_json


AUDIO_EXTENSIONS = {'.aac', '.aiff', '.alac', '.ape', '.flac', '.m4a', '.mp3',
                    '.ogg', '.opus', '.wav', '.wma'}
MAX_ENTRIES = 1000


def inventory(root, state):
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError('The managed music folder is unavailable.')
    files = {}
    measurements = cache(state)

    def fail(error):
        raise error

    for directory, folders, names in os.walk(root, onerror=fail):
        directory = Path(directory)
        folders[:] = sorted(name for name in folders if name not in (CACHE_FOLDER, ANNOUNCEMENT_CACHE) and not name.startswith('.'))
        for name in folders:
            if (directory / name).is_symlink():
                raise ValueError('The managed library contains a symbolic-link directory.')
        for name in sorted(names):
            path = directory / name
            if name.startswith('.') or path.suffix.lower() not in AUDIO_EXTENSIONS:
                continue
            relative = path.relative_to(root).as_posix()
            if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
                raise ValueError('The managed library contains a non-regular audio file.')
            if len(files) >= MAX_ENTRIES:
                raise ValueError('The managed library exceeds the 1000-file limit.')
            before = fingerprint(path)
            with path.open('rb') as stream:
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            if before != fingerprint(path):
                raise ValueError('An audio file changed during the inventory. Preview again.')
            checksum = digest.hexdigest()
            uri = 'local:' + hashlib.sha256(relative.encode()).hexdigest()
            entry = measurements.get(uri, {})
            compatible = (entry.get('version') == ANALYSIS_VERSION and entry.get('path') == relative
                          and entry.get('source') == before and entry.get('sha256') == checksum
                          and valid_measurement(entry))
            files[relative] = {'size':before[0], 'sha256':checksum, 'measured':compatible,
                               'measurement':{key:entry[key] for key in ('version','input_lufs','true_peak','sha256')}
                               if compatible else None}
    block_size = os.statvfs(root).f_frsize
    return {'files':files, 'free_bytes':shutil.disk_usage(root).free, 'block_size':block_size}


def safe_path(root, relative):
    path = PurePosixPath(relative)
    if (not path.parts or path.is_absolute() or path.as_posix() != relative
            or path.suffix.lower() not in AUDIO_EXTENSIONS
            or any(part.startswith('.') or part in (CACHE_FOLDER, ANNOUNCEMENT_CACHE) for part in path.parts)):
        raise ValueError('Invalid managed audio path.')
    target = root
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError('Symbolic links cannot be managed.')
    return target


def signature(files):
    return {name: [item['size'], item['sha256']] for name, item in files.items()}


def valid_measurement(entry):
    return (isinstance(entry, dict) and entry.get('version') == ANALYSIS_VERSION
            and all(type(entry.get(key)) in (int, float) and math.isfinite(entry[key])
                    for key in ('input_lufs', 'true_peak')))


def staging_bytes(sizes, block_size, metadata_entries=0, metadata_bytes=0):
    block = max(1, block_size)
    return (sum((size + block - 1) // block * block for size in sizes)
            + metadata_bytes + metadata_entries * block)


def apply_changes(root, state, request, stream):
    root = root.resolve(strict=True)
    expected, incoming, removed = (request[key] for key in ('expected', 'incoming', 'removed'))
    if (not isinstance(expected, dict) or not isinstance(incoming, dict) or not isinstance(removed, list)
            or max(len(expected), len(incoming), len(removed)) > MAX_ENTRIES):
        raise ValueError('Invalid library changes.')
    if set(removed) & incoming.keys() or not set(removed) <= expected.keys():
        raise ValueError('Invalid library removals.')
    targets = {path:safe_path(root, path) for path in [*incoming, *removed]}
    for length, digest in incoming.values():
        if type(length) is not int or length < 1 or not isinstance(digest, str) or len(digest) != 64:
            raise ValueError('Invalid incoming file checksum or size.')
    work_root = root / '.unicorntunes-recovery'
    if work_root.is_symlink():
        raise ValueError('The recovery directory cannot be a symbolic link.')
    work_root.mkdir(mode=0o700, exist_ok=True)
    state.mkdir(mode=0o700, exist_ok=True, parents=True)
    with (work_root / 'lock').open('a') as lock, (state / 'job.lock').open('a') as analysis_lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fcntl.flock(analysis_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('Wait for the player’s loudness analysis to finish.') from error
        current = inventory(root, state)
        if signature(current['files']) != expected:
            raise ValueError('The destination library changed. Preview again.')
        if len(expected.keys() - set(removed) | incoming.keys()) > MAX_ENTRIES:
            raise ValueError('The resulting library would exceed the 1000-file limit.')
        required = staging_bytes((item[0] for item in incoming.values()), current['block_size'],
                                 len(incoming) + len(removed) + len(request.get('measurements', {})) + 2)
        if required > current['free_bytes']:
            raise ValueError(f'Not enough Child drive space for staging: {required} bytes required, {current["free_bytes"]} available.')
        with tempfile.TemporaryDirectory(prefix='stage-', dir=work_root) as staging:
            staged = {}
            for index, (path, (remaining, checksum)) in enumerate(incoming.items()):
                staged[path] = Path(staging) / str(index)
                digest = hashlib.sha256()
                with staged[path].open('wb') as output:
                    while remaining:
                        block = stream.read(min(remaining, 1024 * 1024))
                        if not block:
                            raise ValueError('The file transfer was interrupted.')
                        output.write(block)
                        digest.update(block)
                        remaining -= len(block)
                    output.flush()
                    os.fsync(output.fileno())
                if digest.hexdigest() != checksum:
                    raise ValueError('An incoming checksum did not match.')
            if stream.read(1):
                raise ValueError('Unexpected trailing file data.')
            if signature(inventory(root, state)['files']) != expected:
                raise ValueError('The destination library changed during transfer.')
            changed_old = [path for path in targets if path in expected]
            backup = None
            if changed_old:
                backup = Path(tempfile.mkdtemp(prefix='backup-', dir=work_root))
                (backup / 'changes.json').write_text(json.dumps(dict(expected=expected, incoming=incoming, removed=removed)))
            replaced = []
            saved = []
            try:
                for path in changed_old:
                    original = safe_path(root, path)
                    copy = backup / path
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    original.replace(copy)
                    saved.append((original, copy))
                for path, stage in staged.items():
                    target = safe_path(root, path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    stage.replace(target)
                    replaced.append(target)
            except (OSError, ValueError):
                for target in reversed(replaced):
                    target.unlink(missing_ok=True)
                for original, copy in reversed(saved):
                    copy.replace(original)
                raise
        measurements = request.get('measurements', {})
        if measurements:
            entries = cache(state)
            destination = dict(expected, **incoming)
            for path in removed:
                destination.pop(path, None)
            for path, entry in measurements.items():
                if (path not in destination or not valid_measurement(entry)
                        or destination[path][1] != entry.get('sha256')):
                    continue
                if path not in incoming and current['files'].get(path, {}).get('measured'):
                    continue
                uri = 'local:' + hashlib.sha256(path.encode()).hexdigest()
                entries[uri] = dict(entry, path=path, source=fingerprint(safe_path(root, path)))
            write_json(state / 'measurements.json', entries)
    return {'added':len(incoming.keys()-expected.keys()), 'replaced':len(incoming.keys() & expected.keys()),
            'removed':len(removed), 'backup':backup.name if backup else None}

HELPER_FILES = ('library_agent.py', 'local_loudness.py')
PLAYBACK_FILES = ('mpd_agent.py', 'local_loudness.py', 'player_health.py', 'soloist_update.py', 'library_agent.py')
RELEASE_TAG = re.compile(r'v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}')


def helper_digest(directory, files=HELPER_FILES):
    digest = hashlib.sha256()
    for name in files:
        digest.update(hashlib.sha256((directory / name).read_bytes()).digest())
    return digest.hexdigest()


def mpd_idle():
    with socket.create_connection(('127.0.0.1', 6601), timeout=3) as connection, connection.makefile('rwb') as stream:
        if not stream.readline(4096).startswith(b'OK MPD '):
            raise ValueError('MPD status could not be verified.')
        stream.write(b'status\n')
        stream.flush()
        state = None
        for _ in range(100):
            line = stream.readline(4096)
            if line.startswith(b'state: '):
                state = line.strip().split()[-1]
            if line == b'OK\n':
                if state not in (b'stop', b'pause'):
                    raise ValueError('Wait for MPD to be idle before updating the library helper.')
                return
            if not line or line.startswith(b'ACK'):
                break
    raise ValueError('MPD status could not be verified.')


def activate_release(base, sources, expected, *, idle_check=False, files=HELPER_FILES):
    releases = base / 'releases'
    releases.mkdir(mode=0o700, parents=True, exist_ok=True)
    active = base / 'current'
    if active.exists() and not active.is_symlink():
        raise ValueError('The helper activation path is not a symlink.')
    previous = os.readlink(active) if active.is_symlink() else None
    with tempfile.TemporaryDirectory(prefix='update-', dir=releases) as staging:
        work = Path(staging)
        staged = work / 'release'
        staged.mkdir()
        for name in files:
            file = staged / name
            file.write_bytes(sources[name])
            file.chmod(0o600)
        if helper_digest(staged, files) != expected:
            raise ValueError('The download differs from the library helper bundled with UnicornTunes.')
        candidate = releases / expected

        def verify(directory):
            check = subprocess.run([sys.executable, '-B', str(directory / files[0]), '--check-install'],
                                   capture_output=True, text=True, timeout=8, check=True)
            if json.loads(check.stdout).get('digest') != expected:
                raise ValueError('The updated helper did not report the expected version.')

        def select(target):
            pending = work / 'link'
            pending.symlink_to(target)
            os.replace(pending, active)

        verify(staged)
        if not candidate.exists():
            staged.replace(candidate)
        elif helper_digest(candidate, files) != expected:
            raise ValueError('The saved helper release is incomplete. Reinstall it from the setup guide.')
        if idle_check:
            mpd_idle()
        select(f'releases/{expected}')
        try:
            verify(active)
            if idle_check:
                mpd_idle()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            if previous is None:
                active.unlink()
            else:
                select(previous)
            raise ValueError('Verification failed. The previous helper was restored.') from error
    return {'digest':expected, 'updated':True}


def update_release(base, request, files=HELPER_FILES):
    tag, expected = request.get('tag'), request.get('digest')
    if (not isinstance(tag, str) or not RELEASE_TAG.fullmatch(tag) or
            not isinstance(expected, str) or not re.fullmatch(r'[a-f0-9]{64}', expected)):
        raise ValueError('A versioned UnicornTunes release is required.')
    sources = {}
    for name in files:
        url = f'https://raw.githubusercontent.com/natsteff/unicorntunes/{tag}/{name}'
        with urlopen(url, timeout=10) as response:
            source = response.read(262145)
        if not 0 < len(source) <= 262144:
            raise ValueError('The helper download has an invalid size.')
        sources[name] = source
    return activate_release(base, sources, expected, idle_check=True, files=files)


def main():
    try:
        root, state = paths()
        directory = Path(__file__).resolve().parent
        if sys.argv[1:] == ['--check-install']:
            print(json.dumps({'digest':helper_digest(directory)}))
            return 0
        command = os.environ.get('SSH_ORIGINAL_COMMAND')
        if command == 'unicorntunes-library-status':
            print(json.dumps({'digest':helper_digest(directory), 'managed':directory.parent.name == 'releases'}))
        elif command == 'unicorntunes-library-update':
            base = directory.parent.parent
            if directory.parent.name != 'releases' or base.name != 'library' or not (base / 'current').is_symlink():
                raise ValueError('Run the library helper setup once to enable managed updates.')
            with (base / 'update.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                request = json.loads(sys.stdin.buffer.readline(1025))
                print(json.dumps(update_release(base, request)))
        elif command == 'unicorntunes-library-inventory':
            print(json.dumps(dict(inventory(root, state), helper_digest=helper_digest(directory))))
        elif command == 'unicorntunes-library-read':
            path = safe_path(root.resolve(strict=True), json.loads(sys.stdin.buffer.readline(8192)))
            if not path.is_file():
                raise ValueError('The Parent file is unavailable.')
            with path.open('rb') as source:
                shutil.copyfileobj(source, sys.stdout.buffer, 1024 * 1024)
        elif command == 'unicorntunes-library-apply':
            header = sys.stdin.buffer.readline(4_000_001)
            if len(header) > 4_000_000:
                raise ValueError('Library manifest exceeds the request limit.')
            print(json.dumps(apply_changes(root, state, json.loads(header), sys.stdin.buffer)))
        else:
            raise ValueError('Unsupported library command.')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(json.dumps({'error':str(error)}))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
