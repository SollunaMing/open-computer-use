import os
import tempfile
import unittest
from pathlib import Path

from session import trusted_client


class ClientTest(unittest.TestCase):
    def test_client_is_explicit_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'client'
            self.assertIsNone(trusted_client(path))
            path.touch(mode=0o700)
            self.assertEqual(trusted_client(path), path)
            path.chmod(0o777)
            with self.assertRaises(ValueError):
                trusted_client(path)
            link = path.with_name('link')
            link.symlink_to(path)
            path.chmod(0o700)
            with self.assertRaises(ValueError):
                trusted_client(link)
            os.chmod(tmp, 0o777)
            with self.assertRaises(ValueError):
                trusted_client(path)


if __name__ == '__main__':
    unittest.main()
