import hashlib
import io
from pathlib import Path
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import library_agent as agent
import local_loudness as loudness


def identity(data):
    return [len(data), hashlib.sha256(data).hexdigest()]


class LibraryAgentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'music'
        self.root.mkdir()
        self.state = Path(temp.name) / 'state'
        (self.root / 'old.mp3').write_bytes(b'child only')
        (self.root / 'keep.txt').write_bytes(b'outside the mirror')
        self.source = b'parent audio'
        self.plan = {'expected':{'old.mp3':identity(b'child only')},
                     'incoming':{'artist/new.mp3':identity(self.source)},
                     'removed':['old.mp3']}

    def test_playback_bootstrap_preserves_authorization_and_runs_managed_helper(self):
        home = self.root.parent / 'audio-user'
        base = home / '.local/lib/unicorntunes'
        base.mkdir(parents=True)
        (base / 'mpd-agent.py').write_text('# legacy playback helper')
        authorized = home / '.ssh/authorized_keys'
        authorized.parent.mkdir()
        authorized.write_text('existing restricted authorization\n')
        checkout = Path(agent.__file__).parent
        setup = runpy.run_path(str(checkout / 'deploy/authorize-local-player.py'))
        with patch.object(Path, 'home', return_value=home), \
                patch.object(sys, 'argv', ['authorize-local-player.py', '--refresh-playback']):
            setup['main']()
        self.assertEqual(authorized.read_text(), 'existing restricted authorization\n')
        output = subprocess.check_output([sys.executable, '-B', str(base / 'mpd-agent.py')],
                                         input=b'{"action":"playback_helper_status"}\n')
        response = json.loads(output)
        self.assertTrue(response['managed'])
        self.assertEqual(response['digest'], agent.helper_digest(checkout, agent.PLAYBACK_FILES))

    def test_managed_helper_activation_rolls_back_if_postcheck_fails(self):
        checkout = Path(agent.__file__).parent
        sources = {name:(checkout / name).read_bytes() for name in agent.HELPER_FILES}
        base = self.root.parent / 'library'
        first = agent.helper_digest(checkout)
        agent.activate_release(base, sources, first)
        active = base / 'current'
        self.assertEqual(active.resolve().name, first)

        sources['library_agent.py'] += b'\n# replacement release\n'
        digest = hashlib.sha256()
        for name in agent.HELPER_FILES:
            digest.update(hashlib.sha256(sources[name]).digest())
        second = digest.hexdigest()
        with self.assertRaisesRegex(ValueError, 'differs'):
            agent.activate_release(base, sources, first)
        with patch.object(agent, 'mpd_idle', side_effect=[None, ValueError('MPD stopped responding')]):
            with self.assertRaisesRegex(ValueError, 'previous helper was restored'):
                agent.activate_release(base, sources, second, idle_check=True)
        self.assertEqual(active.resolve().name, first)
        with patch.object(agent, 'mpd_idle', return_value=None):
            self.assertTrue(agent.activate_release(base, sources, second, idle_check=True)['updated'])
        self.assertEqual(active.resolve().name, second)

    def test_helper_download_rejects_non_release_tags(self):
        with patch.object(agent, 'urlopen') as download:
            with self.assertRaisesRegex(ValueError, 'versioned'):
                agent.update_release(self.root, {'tag':'../other-project', 'digest':'a'*64})
            download.assert_not_called()

    def test_interrupted_corrupt_or_low_space_transfer_preserves_child_files(self):
        for contents in (b'cut short', b'x'*len(self.source)):
            with self.subTest(contents=contents), self.assertRaisesRegex(ValueError, 'interrupted|checksum'):
                agent.apply_changes(self.root, self.state, self.plan, io.BytesIO(contents))
            self.assertEqual((self.root / 'old.mp3').read_bytes(), b'child only')
            self.assertFalse((self.root / 'artist/new.mp3').exists())
        with patch('library_agent.shutil.disk_usage', return_value=type('Usage', (), {'free':0})()):
            with self.assertRaisesRegex(ValueError, 'drive space'):
                agent.apply_changes(self.root, self.state, self.plan, io.BytesIO(self.source))
        self.assertTrue((self.root / 'old.mp3').is_file())

    def test_verified_transfer_retains_recovery_and_rebinds_measurements(self):
        self.plan['measurements'] = {'artist/new.mp3':{'version':loudness.ANALYSIS_VERSION,
             'sha256':identity(self.source)[1], 'input_lufs':-13.5, 'true_peak':-1.0}}
        result = agent.apply_changes(self.root, self.state, self.plan, io.BytesIO(self.source))
        self.assertEqual((result['added'],result['replaced'],result['removed']), (1,0,1))
        self.assertEqual((self.root / '.unicorntunes-recovery' / result['backup'] / 'old.mp3').read_bytes(), b'child only')
        self.assertEqual((self.root / 'keep.txt').read_bytes(), b'outside the mirror')
        inventory = agent.inventory(self.root, self.state)
        self.assertEqual(list(inventory['files']), ['artist/new.mp3'])
        self.assertTrue(inventory['files']['artist/new.mp3']['measured'])
        with self.assertRaisesRegex(ValueError, 'changed'):
            agent.apply_changes(self.root, self.state, self.plan, io.BytesIO(self.source))

    def test_symlink_and_parent_traversal_cannot_leave_the_library(self):
        self.state.mkdir()
        (self.root / 'outside').symlink_to(self.state)
        for path in ('../outside.mp3', 'outside/file.mp3'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                agent.safe_path(self.root, path)
        with self.assertRaisesRegex(ValueError, 'symbolic-link'):
            agent.inventory(self.root, self.state)
