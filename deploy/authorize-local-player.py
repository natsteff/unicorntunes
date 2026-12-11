#!/usr/bin/env python3
"""Install restricted player helpers and authorize their separate public keys."""
import base64
import os
from pathlib import Path
import re
import sys
import tempfile


HELPER_LAUNCHER = """import runpy
import sys
from pathlib import Path

release = (Path(__file__).parent / {release!r}).resolve(strict=True)
sys.path.insert(0, str(release))
runpy.run_path(str(release / {filename!r}), run_name='__main__')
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


def install_helper(launcher, base, checkout, filenames):
    from library_agent import activate_release, helper_digest

    sources = {name: (checkout / name).read_bytes() for name in filenames}
    activate_release(base, sources, helper_digest(checkout, filenames), files=filenames)
    script = HELPER_LAUNCHER.format(release=os.path.relpath(base / 'current', launcher.parent),
                                    filename=filenames[0])
    with tempfile.NamedTemporaryFile(dir=launcher.parent, mode='w', delete=False) as pending:
        pending.write(script)
    os.replace(pending.name, launcher)


def library_setup(base, checkout, key, authorized):
    sys.path.insert(0, str(checkout))
    from library_agent import HELPER_FILES

    launcher = base / 'library_agent.py'
    existing = authorized.read_text() if authorized.exists() else ''
    entry = f'restrict,command="/usr/bin/python3 \'{launcher}\'" {key[0]} {key[1]} unicorntunes-library'
    matching = [line for line in existing.splitlines() if key[1] in line.split()]
    legacy = f'restrict,command="/usr/bin/python3 {launcher}" {key[0]} {key[1]} unicorntunes-library'
    if matching not in ([], [entry], [legacy]):
        raise SystemExit('This library key already has different restrictions. Inspect authorized_keys before continuing.')
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    install_helper(launcher, base, checkout, HELPER_FILES)
    if not matching:
        authorized.write_text(existing.rstrip('\n') + ('\n' if existing else '') + entry + '\n')
        authorized.chmod(0o600)
    print('Restricted library helper installed and library key authorized.')


def main():
    mode = sys.argv[1:]
    if mode not in ([], ['--with-library'], ['--library-only'], ['--refresh-playback']):
        raise SystemExit('Use --with-library, --library-only, or --refresh-playback.')
    home = Path.home()
    agent = home / '.local/lib/unicorntunes/mpd-agent.py'
    checkout = Path(__file__).resolve().parent.parent
    if not (checkout / 'mpd_agent.py').is_file():
        raise SystemExit('Run this helper from a numbered UnicornTunes release checkout.')
    if not re.fullmatch(r'/[A-Za-z0-9_./ -]+', str(agent)):
        raise SystemExit('Unsupported home directory characters.')
    ssh = home / '.ssh'
    authorized = ssh / 'authorized_keys'
    sys.path.insert(0, str(checkout))
    from library_agent import PLAYBACK_FILES
    if mode == ['--refresh-playback']:
        if not agent.is_file():
            raise SystemExit('Install the playback helper and authorize its public key first.')
        install_helper(agent, agent.parent / 'playback', checkout, PLAYBACK_FILES)
        print('Managed playback helper installed. Existing SSH authorization and audio services were preserved.')
        return
    parts = read_key()
    library_key = read_key() if mode == ['--with-library'] else parts if mode == ['--library-only'] else None
    if mode == ['--with-library'] and library_key == parts:
        raise SystemExit('Use different public keys for playback and the library.')
    ssh.mkdir(mode=0o700, exist_ok=True)
    ssh.chmod(0o700)
    if mode == ['--library-only']:
        library_setup(agent.parent / 'library', checkout, library_key, authorized)
        return
    existing = authorized.read_text() if authorized.exists() else ''
    # The forced command ignores any command requested by the SSH client.
    entry = f'restrict,command="/usr/bin/python3 \'{agent}\'" {parts[0]} {parts[1]} unicorntunes-local-player'
    if any(parts[1] in line.split() for line in existing.splitlines()):
        raise SystemExit('This public key already exists. Use --refresh-playback to preserve it.')
    agent.parent.mkdir(parents=True, exist_ok=True)
    install_helper(agent, agent.parent / 'playback', checkout, PLAYBACK_FILES)
    authorized.write_text(existing.rstrip('\n') + ('\n' if existing else '') + entry + '\n')
    authorized.chmod(0o600)
    print('Restricted local-player key installed. No playback was started.')
    if library_key:
        library_setup(agent.parent / 'library', checkout, library_key, authorized)


if __name__ == '__main__':
    main()
