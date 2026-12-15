"""Exercise rollback only against synthetic filesystem entries."""

import hashlib
from pathlib import Path
import runpy
import tempfile
import unittest


TOOL = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'linux-labwc-rollback-dropin.py'))
REMOVE = TOOL['remove_override']
NAME = TOOL['NAME']


class RollbackDropinTest(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix='dropin-'))
        self.root = Path(scratch).resolve(strict=True)
        self.config = self.root / 'config'
        self.config.mkdir(mode=0o700)
        self.override = self.config / NAME
        self.original = self.config / 'original.conf'
        self.original.write_bytes(b'leave original\n')
        self.body = b'[Service]\n# trial fixture\n'
        self.pin = hashlib.sha256(self.body).hexdigest()

    def test_remove_only_pinned_file_and_allow_repeated_rollback(self):
        self.override.write_bytes(self.body)
        self.assertTrue(REMOVE(self.config, self.pin))
        self.assertFalse(REMOVE(self.config, self.pin))
        self.assertEqual(self.original.read_bytes(), b'leave original\n')

    def test_keep_replaced_override(self):
        self.override.write_bytes(b'replacement')
        with self.assertRaisesRegex(ValueError, 'digest'):
            REMOVE(self.config, self.pin)
        self.assertEqual(self.override.read_bytes(), b'replacement')

    def test_refuse_symlink_without_touching_its_target(self):
        self.override.symlink_to(self.original)
        with self.assertRaises(OSError):
            REMOVE(self.config, self.pin)
        self.assertTrue(self.override.is_symlink())
        self.assertEqual(self.original.read_bytes(), b'leave original\n')

    def test_refuse_hardlink(self):
        source = self.root / 'another.conf'
        source.write_bytes(self.body)
        self.override.hardlink_to(source)
        with self.assertRaisesRegex(ValueError, 'untrusted'):
            REMOVE(self.config, self.pin)
        self.assertEqual(source.stat().st_nlink, 2)

    def test_refuse_untrusted_directory(self):
        self.override.write_bytes(self.body)
        alias = self.root / 'alias'
        alias.symlink_to(self.config, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlinks'):
            REMOVE(alias, self.pin)
        self.config.chmod(0o777)
        with self.assertRaisesRegex(ValueError, 'untrusted'):
            REMOVE(self.config, self.pin)
        self.assertEqual(self.override.read_bytes(), self.body)


if __name__ == '__main__':
    unittest.main()
