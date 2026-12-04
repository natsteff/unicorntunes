#!/usr/bin/env python3
"""Manage the music root through a dedicated, restricted SSH command."""
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import tempfile

from local_loudness import ANALYSIS_VERSION, CACHE_FOLDER, cache, fingerprint, paths, write_json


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
        folders[:] = sorted(name for name in folders if name != CACHE_FOLDER and not name.startswith('.'))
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
    return {'files':files, 'free_bytes':shutil.disk_usage(root).free}


def safe_path(root, relative):
    path = PurePosixPath(relative)
    if (not path.parts or path.is_absolute() or path.as_posix() != relative
            or path.suffix.lower() not in AUDIO_EXTENSIONS
            or any(part.startswith('.') or part == CACHE_FOLDER for part in path.parts)):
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
        if sum(item[0] for item in incoming.values()) > current['free_bytes']:
            raise ValueError('Not enough drive space to stage all transfers.')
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

def main():
    try:
        root, state = paths()
        command = os.environ.get('SSH_ORIGINAL_COMMAND')
        if command == 'unicorntunes-library-inventory':
            print(json.dumps(inventory(root, state)))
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
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({'error':str(error)}))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
