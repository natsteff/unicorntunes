#!/usr/bin/env python3
"""Install restricted player helpers and authorize their separate public keys."""
import base64
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile


LIBRARY_LAUNCHER = """import runpy
import sys
from pathlib import Path

release = (Path(__file__).parent / 'current').resolve(strict=True)
sys.path.insert(0, str(release))
runpy.run_path(str(release / 'library_agent.py'), run_name='__main__')
"""


def read_key():
    key = sys.stdin.readline(8193).strip()
    parts = key.split()
    if len(key) > 8192 or len(parts) < 2 or parts[0] != 'ssh-ed25519':
        raise SystemExit('Supply an ssh-ed25519 public key on stdin.')
    try:
        base64.b64decode(parts[1], validate=True)
    except ValueError:
        raise SystemExit('Invalid public key.')
    return parts[:2]


def library_setup(base, checkout, key, authorized):
    sys.path.insert(0, str(checkout))
    from library_agent import HELPER_FILES, activate_release, helper_digest

    launcher = base / 'library_agent.py'
    existing = authorized.read_text() if authorized.exists() else ''
    entry = f'restrict,command="/usr/bin/python3 \'{launcher}\'" {key[0]} {key[1]} unicorntunes-library'
    matching = [line for line in existing.splitlines() if key[1] in line.split()]
    legacy = f'restrict,command="/usr/bin/python3 {launcher}" {key[0]} {key[1]} unicorntunes-library'
    if matching not in ([], [entry], [legacy]):
        raise SystemExit('This library key already has different restrictions. Inspect authorized_keys before continuing.')
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    sources = {name: (checkout / name).read_bytes() for name in HELPER_FILES}
    activate_release(base, sources, helper_digest(checkout))
    with tempfile.NamedTemporaryFile(dir=base, mode='w', delete=False) as pending:
        pending.write(LIBRARY_LAUNCHER)
    os.replace(pending.name, launcher)
    if not matching:
        authorized.write_text(existing.rstrip('\n') + ('\n' if existing else '') + entry + '\n')
        authorized.chmod(0o600)
    print('Restricted library helper installed and library key authorized.')


def main():
    mode = sys.argv[1:]
    if mode not in ([], ['--with-library'], ['--library-only']):
        raise SystemExit('Use --with-library for both public keys or --library-only for a library key.')
    parts = read_key()
    library_key = read_key() if mode == ['--with-library'] else parts if mode == ['--library-only'] else None
    if mode == ['--with-library'] and library_key == parts:
        raise SystemExit('Use different public keys for playback and the library.')
    home = Path.home()
    agent = home / '.local/lib/unicorntunes/mpd-agent.py'
    checkout = Path(__file__).resolve().parent.parent
    source = checkout / 'mpd_agent.py'
    if not source.is_file():
        raise SystemExit('Run this helper from a downloaded UnicornTunes checkout.')
    if not re.fullmatch(r'/[A-Za-z0-9_./ -]+', str(agent)):
        raise SystemExit('Unsupported home directory characters.')
    ssh = home / '.ssh'
    ssh.mkdir(mode=0o700, exist_ok=True)
    ssh.chmod(0o700)
    authorized = ssh / 'authorized_keys'
    if mode == ['--library-only']:
        library_setup(agent.parent / 'library', checkout, library_key, authorized)
        return
    agent.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, agent)
    agent.chmod(0o600)
    loudness=source.parent/'local_loudness.py'
    shutil.copyfile(loudness,agent.parent/'local_loudness.py')
    (agent.parent/'local_loudness.py').chmod(0o600)
    shutil.copyfile(source.parent/'player_health.py',agent.parent/'player_health.py')
    (agent.parent/'player_health.py').chmod(0o600)
    shutil.copyfile(source.parent/'soloist_update.py', agent.parent/'soloist_update.py')
    (agent.parent/'soloist_update.py').chmod(0o600)
    existing = authorized.read_text() if authorized.exists() else ''
    # The forced command ignores any command requested by the SSH client.
    entry = f'restrict,command="/usr/bin/python3 \'{agent}\'" {parts[0]} {parts[1]} unicorntunes-local-player'
    lines = existing.splitlines()
    if any(parts[1] in line.split() for line in lines):
        raise SystemExit('This public key already exists. Inspect its restrictions before replacing it.')
    authorized.write_text(existing.rstrip('\n') + ('\n' if existing else '') + entry + '\n')
    authorized.chmod(0o600)
    print('Restricted local-player key installed. No playback was started.')
    if library_key:
        library_setup(agent.parent / 'library', checkout, library_key, authorized)


if __name__ == '__main__':
    main()
