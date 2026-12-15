"""Offline checks for the file manager fixture; no D-Bus or display needed."""

from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from labwc_files_fixture import _verify, _wait_closed


class CloseTest(unittest.TestCase):
    def test_window_can_close_without_process_exit(self):
        proc = Mock(pid=20, **{'poll.return_value': None})
        snapshot = Mock(side_effect=[{'pid': 10, 'views': [{'pid': 20, 'id': 7, 'visible': True}]},
                                     {'pid': 10, 'views': [{'pid': 30, 'id': 9, 'visible': True}]}])
        _wait_closed(proc, snapshot, (10, 7))
        proc.wait.assert_not_called()

    def test_different_compositor_is_not_success(self):
        proc = Mock(pid=20, **{'poll.return_value': None})
        with self.assertRaisesRegex(RuntimeError, 'different compositor'):
            _wait_closed(proc, lambda: {'pid': 11, 'views': []}, (10, 7))

    def test_replacement_window_is_not_success(self):
        proc = Mock(pid=20, **{'poll.return_value': None})
        with self.assertRaisesRegex(RuntimeError, 'window replaced'):
            _wait_closed(proc, lambda: {'pid': 10, 'views': [{'pid': 20, 'id': 8, 'visible': True}]}, (10, 7))

    def test_managed_exit_rejects_unfinished_or_forcibly_killed_process(self):
        snapshot = lambda: {'pid': 10, 'views': []}
        for status in (None, -signal.SIGKILL):
            proc = Mock(pid=20, **{'poll.return_value': status})
            with self.assertRaisesRegex(RuntimeError, 'process status'):
                _wait_closed(proc, snapshot, (10, 7), managed_exit=True)

    def test_managed_sigterm_requires_closed_window(self):
        proc = Mock(pid=20, **{'poll.return_value': -signal.SIGTERM})
        snapshot = Mock(side_effect=[{'pid': 10, 'views': [{'pid': 20, 'id': 7, 'visible': True}]},
                                     {'pid': 10, 'views': []}])
        _wait_closed(proc, snapshot, (10, 7), managed_exit=True)
        self.assertEqual(snapshot.call_count, 2)


class FileResultTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(prefix="files-check-")
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.source = self.root / "out" / "in" / "order.txt"
        self.source.parent.mkdir(parents=True)
        self.target = self.root / "out" / "order.txt"
        self.data = b"synthetic order 74"
        self.source.write_bytes(self.data)
        self.before = self.source.lstat()

    def verify(self):
        _verify(self.source, self.target, self.data, self.before)

    def test_independent_copy(self):
        self.target.write_bytes(self.data)
        self.verify()

    def test_missing_copy(self):
        with self.assertRaises(RuntimeError):
            self.verify()

    def test_different_bytes_same_length(self):
        self.target.write_bytes(self.data[::-1])
        with self.assertRaises(RuntimeError):
            self.verify()

    def test_extra_file(self):
        self.target.write_bytes(self.data)
        (self.target.parent / "unexpected").touch()
        with self.assertRaises(RuntimeError):
            self.verify()

    def test_symlink(self):
        self.target.symlink_to(self.source)
        with self.assertRaises(RuntimeError):
            self.verify()

    def test_hardlink(self):
        self.target.hardlink_to(self.source)
        with self.assertRaises(RuntimeError):
            self.verify()

    def test_recreated_source_with_same_bytes(self):
        self.target.write_bytes(self.data)
        # Allocate the replacement while the original inode still exists.
        replacement = self.root / "replacement"
        replacement.write_bytes(self.data)
        self.assertNotEqual(replacement.stat().st_ino, self.before.st_ino)
        self.assertEqual(self.source.resolve(strict=True), self.root / "out" / "in" / "order.txt")
        self.assertEqual(replacement.resolve(strict=True), self.root / "replacement")
        replacement.replace(self.source)
        with self.assertRaises(RuntimeError):
            self.verify()


if __name__ == "__main__":
    unittest.main()
