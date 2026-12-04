import hashlib
import io
from pathlib import Path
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
