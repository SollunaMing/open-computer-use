"""No display, D-Bus or applications required."""
import os
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest

from unittest.mock import Mock, patch

host = runpy.run_path(str(Path(__file__).with_name('file-client.py')))
Fixture = host['Fixture']
TreeFixture = host['TreeFixture']


class PopupConfirmation(unittest.TestCase):
    def setUp(self):
        self.window = Mock(box=(10, 20, 600, 420))
        self.window.current.return_value = {'content': self.window.box, 'activated': True}
        self.window.client._capture.return_value = ('parent', None)
        self.request = self.window.client._request
        self.request.side_effect = [dict(isError=False, content=[{}, {'data': 'YWJj'}],
                                         structuredContent={'popup_observation_id': 'once'}),
                                    dict(isError=True)]

    def test_unrecognized_image_no_click(self):
        self.assertRaisesRegex(RuntimeError, 'unrecognized', host['confirm_copy'], self.window, Mock())
        self.request.assert_called_once_with('observe_window_popup_for_click', observation_id='parent')

    def test_inactive_no_observation(self):
        self.window.current.return_value['activated'] = False
        self.assertRaises(RuntimeError, host['confirm_copy'], self.window, Mock())
        self.request.assert_not_called()

    def test_uncertain_click_not_replayed(self):
        with patch('hashlib.sha256') as digest:
            digest.return_value.hexdigest.return_value = 'a2a3402265b1db5e8d466dc692c754af754281cbef079006be9aa6e0ba6cfed8'
            self.assertRaisesRegex(RuntimeError, 'not acknowledged', host['confirm_copy'], self.window, Mock())
        self.assertEqual(self.request.call_count, 2)
        self.request.assert_called_with('click_window_popup', popup_observation_id='once', x=65, y=21)


class CopyEvidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Fixture(Path(tmp.name))
        self.sources, self.targets = self.case.sources, self.case.targets
        self.src, self.dst = self.sources[0], self.targets[0]
        self.case.verify(False)

    def test_default_single_pair(self):
        self.assertIsInstance(self.sources, tuple)
        self.assertIsInstance(self.targets, tuple)
        self.assertEqual(self.sources, (self.src,))
        self.assertEqual(self.targets, (self.dst,))
        self.assertEqual(self.src.name, self.dst.name)

    def test_independent_copy(self):
        self.dst.write_bytes(self.src.read_bytes())
        self.case.verify(True)
        self.assertRaises(RuntimeError, self.case.verify, False)

    def test_missing(self):
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_moved(self):
        self.src.rename(self.dst)
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_same_length_wrong_data(self):
        self.dst.write_bytes(bytes(self.src.stat().st_size))
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_hard_link(self):
        self.dst.hardlink_to(self.src)
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_symlink(self):
        self.dst.symlink_to(self.src)
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_fifo(self):
        os.mkfifo(self.dst)
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_replaced_source(self):
        self.src.rename(self.dst)
        self.src.write_bytes(self.dst.read_bytes())
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_extra_output(self):
        self.dst.write_bytes(self.src.read_bytes())
        (self.dst.parent / '.extra').touch()
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_replaced_directory(self):
        self.dst.parent.rename(self.dst.parent.with_name('old'))
        self.dst.parent.mkdir()
        self.assertRaises(RuntimeError, self.case.verify, False)


class MultiFileEvidence(unittest.TestCase):
    def setUp(self):
        self.case = self.fresh()
        self.sources, self.targets = self.case.sources, self.case.targets
        self.case.verify(False)

    def fresh(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        case = Fixture(Path(tmp.name), count=3)
        case.verify(False)
        return case

    def copy_all(self, case=None):
        case = case or self.case
        for src, dst in zip(case.sources, case.targets):
            dst.write_bytes(src.read_bytes())

    def test_three_file_shape_and_order(self):
        self.assertIsInstance(self.sources, tuple)
        self.assertIsInstance(self.targets, tuple)
        self.assertEqual(len(self.sources), 3)
        self.assertEqual(len(self.targets), 3)
        self.assertTrue(all(isinstance(path, Path) for path in self.sources + self.targets))
        self.assertEqual([path.name for path in self.sources], [path.name for path in self.targets])
        self.assertEqual(len(set(self.sources)), 3)
        self.assertEqual(len(set(self.targets)), 3)
        self.assertEqual(len({path.parent for path in self.sources}), 1)
        self.assertEqual(len({path.parent for path in self.targets}), 1)
        self.assertNotEqual(self.sources[0].parent, self.targets[0].parent)
        # Equal-length targets holding another file's bytes must be distinguishable.
        self.assertEqual(len({path.read_bytes() for path in self.sources}), 3)
        for path in self.targets:
            self.assertFalse(path.exists())

    def test_independent_three_file_copy(self):
        self.copy_all()
        self.case.verify(True)
        self.assertRaises(RuntimeError, self.case.verify, False)
        for src, dst in zip(self.sources, self.targets):
            self.assertEqual(dst.read_bytes(), src.read_bytes())
            self.assertFalse(os.path.samestat(src.stat(), dst.stat()))

    def test_partial_copy_rejected(self):
        for copied in (1, 2):
            with self.subTest(copied=copied):
                case = self.fresh()
                for src, dst in zip(case.sources[:copied], case.targets[:copied]):
                    dst.write_bytes(src.read_bytes())
                self.assertRaises(RuntimeError, case.verify, True)
                self.assertRaises(RuntimeError, case.verify, False)
                for src, dst in zip(case.sources[copied:], case.targets[copied:]):
                    dst.write_bytes(src.read_bytes())
                case.verify(True)

    def test_missing_any_target_rejected(self):
        for index in range(3):
            with self.subTest(index=index):
                case = self.fresh()
                self.copy_all(case)
                case.targets[index].unlink()
                self.assertRaises(RuntimeError, case.verify, True)
                self.assertRaises(RuntimeError, case.verify, False)

    def test_swapped_target_contents_rejected(self):
        for first, second in ((0, 1), (0, 2), (1, 2)):
            with self.subTest(swap=(first, second)):
                case = self.fresh()
                self.copy_all(case)
                a, b = case.targets[first], case.targets[second]
                first_bytes, second_bytes = a.read_bytes(), b.read_bytes()
                self.assertNotEqual(first_bytes, second_bytes)
                a.write_bytes(second_bytes)
                b.write_bytes(first_bytes)
                self.assertRaises(RuntimeError, case.verify, True)

    def test_rotated_target_contents_rejected(self):
        case = self.fresh()
        self.copy_all(case)
        contents = [target.read_bytes() for target in case.targets]
        self.assertEqual(len(set(contents)), 3)
        for index, target in enumerate(case.targets):
            target.write_bytes(contents[(index + 1) % 3])
        self.assertRaises(RuntimeError, case.verify, True)

    def test_swapped_sources_rejected(self):
        case = self.fresh()
        self.copy_all(case)
        first, second = case.sources[0], case.sources[1]
        staged = case.sources[0].with_name('.swap')
        first.rename(staged)
        second.rename(first)
        staged.rename(second)
        for copied in (False, True):
            self.assertRaises(RuntimeError, case.verify, copied)

    def test_moved_sources_rejected(self):
        case = self.fresh()
        for src, dst in zip(case.sources, case.targets):
            src.rename(dst)
        for copied in (False, True):
            self.assertRaises(RuntimeError, case.verify, copied)
        for index in range(3):
            with self.subTest(index=index):
                case = self.fresh()
                self.copy_all(case)
                case.targets[index].unlink()
                case.sources[index].rename(case.targets[index])
                self.assertRaises(RuntimeError, case.verify, True)

    def test_hard_linked_targets_rejected(self):
        for index in range(3):
            with self.subTest(index=index):
                case = self.fresh()
                self.copy_all(case)
                target = case.targets[index]
                target.unlink()
                target.hardlink_to(case.sources[index])
                self.assertRaises(RuntimeError, case.verify, True)

    def test_cross_hard_linked_target_rejected(self):
        case = self.fresh()
        self.copy_all(case)
        target = case.targets[0]
        target.unlink()
        target.hardlink_to(case.sources[1])
        self.assertRaises(RuntimeError, case.verify, True)

    def test_hard_linked_targets_to_each_other_rejected(self):
        case = self.fresh()
        self.copy_all(case)
        case.targets[1].unlink()
        case.targets[1].hardlink_to(case.targets[0])
        self.assertRaises(RuntimeError, case.verify, True)

    def test_symlinked_targets_rejected(self):
        for index in range(3):
            with self.subTest(index=index):
                case = self.fresh()
                self.copy_all(case)
                target = case.targets[index]
                target.unlink()
                target.symlink_to(case.sources[index])
                self.assertRaises(RuntimeError, case.verify, True)

    def test_cross_symlinked_target_rejected(self):
        case = self.fresh()
        self.copy_all(case)
        target = case.targets[0]
        target.unlink()
        target.symlink_to(case.sources[1])
        self.assertRaises(RuntimeError, case.verify, True)

    def test_wrong_target_content_rejected(self):
        for index in range(3):
            with self.subTest(index=index):
                case = self.fresh()
                self.copy_all(case)
                target = case.targets[index]
                target.write_bytes(bytes(len(target.read_bytes())))
                self.assertRaises(RuntimeError, case.verify, True)

    def test_truncated_target_rejected(self):
        case = self.fresh()
        self.copy_all(case)
        target = case.targets[1]
        target.write_bytes(target.read_bytes()[:-1])
        self.assertRaises(RuntimeError, case.verify, True)

    def test_non_regular_target_rejected(self):
        for kind in ('fifo', 'directory'):
            with self.subTest(kind=kind):
                case = self.fresh()
                self.copy_all(case)
                target = case.targets[1]
                target.unlink()
                if kind == 'fifo':
                    os.mkfifo(target)
                else:
                    target.mkdir()
                self.assertRaises(RuntimeError, case.verify, True)

    def test_moved_target_rejected(self):
        case = self.fresh()
        self.copy_all(case)
        case.targets[1].rename(case.targets[1].parent / '.moved')
        self.assertRaises(RuntimeError, case.verify, True)

    def test_extra_items_rejected(self):
        extras = {
            'hidden-file-outbox': lambda case: (case.targets[0].parent / '.extra').touch(),
            'file-outbox': lambda case: (case.targets[0].parent / 'K3-extra').write_bytes(case.sources[0].read_bytes()),
            'directory-outbox': lambda case: (case.targets[0].parent / 'K3-extra-dir').mkdir(),
            'hidden-file-inbox': lambda case: (case.sources[0].parent / '.extra').touch(),
            'file-inbox': lambda case: (case.sources[0].parent / 'K3-extra').write_bytes(case.sources[0].read_bytes()),
            'directory-inbox': lambda case: (case.sources[0].parent / 'K3-extra-dir').mkdir(),
        }
        for name, add_extra in extras.items():
            with self.subTest(extra=name):
                case = self.fresh()
                self.copy_all(case)
                add_extra(case)
                self.assertRaises(RuntimeError, case.verify, True)
                self.assertRaises(RuntimeError, case.verify, False)

    def test_extra_item_before_copy_rejected(self):
        for where in ('inbox', 'outbox'):
            with self.subTest(where=where):
                case = self.fresh()
                directory = case.sources[0].parent if where == 'inbox' else case.targets[0].parent
                (directory / '.extra').touch()
                self.assertRaises(RuntimeError, case.verify, False)
                self.copy_all(case)
                self.assertRaises(RuntimeError, case.verify, True)

    def test_replaced_directory_rejected(self):
        for which in ('inbox', 'outbox'):
            with self.subTest(which=which):
                case = self.fresh()
                self.copy_all(case)
                directory = case.sources[0].parent if which == 'inbox' else case.targets[0].parent
                directory.rename(directory.with_name('old'))
                directory.mkdir()
                self.assertRaises(RuntimeError, case.verify, True)
                self.assertRaises(RuntimeError, case.verify, False)


class TreeEvidence(unittest.TestCase):
    def fresh(self, copied=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        case = TreeFixture(Path(tmp.name))
        if copied:
            shutil.copytree(case.source, case.target)
        return case

    def test_source_and_complete_copy(self):
        case = self.fresh()
        case.verify(False)
        self.assertRaises((RuntimeError, OSError), case.verify, True)
        self.assertEqual(set(os.listdir(case.source)),
                         {'空目录', '子目录', '说明.txt', '.hidden'})
        self.assertEqual(os.listdir(case.source / '空目录'), [])
        case = self.fresh(True)
        case.verify(True)
        self.assertRaises((RuntimeError, OSError), case.verify, False)
        self.assertEqual(os.listdir(case.target / '空目录'), [])
        for name in ('说明.txt', '.hidden', '子目录/data.bin'):
            self.assertEqual((case.target / name).read_bytes(), (case.source / name).read_bytes())
            self.assertFalse(os.path.samestat((case.source / name).stat(), (case.target / name).stat()))

    def test_tamper_rejected(self):
        def swap(path, other, hard=False, directory=False):
            (path.rmdir if directory else path.unlink)()
            (path.hardlink_to if hard else path.symlink_to)(other)
        changes = {
            'missing-empty-dir': lambda c: (c.target / '空目录').rmdir(),
            'extra-in-empty-dir': lambda c: (c.target / '空目录' / 'x').touch(),
            'missing-hidden': lambda c: (c.target / '.hidden').unlink(),
            'extra-hidden': lambda c: (c.target / '.extra').touch(),
            'extra-in-subdir': lambda c: (c.target / '子目录' / 'x').touch(),
            'text-content': lambda c: (c.target / '说明.txt').write_bytes(bytes(128)),
            'hidden-content': lambda c: (c.target / '.hidden').write_bytes(bytes(32)),
            'binary-content': lambda c: (c.target / '子目录/data.bin').write_bytes(bytes(8194)),
            'target-file-symlink': lambda c: swap(c.target / '说明.txt', c.source / '说明.txt'),
            'target-dir-symlink': lambda c: swap(c.target / '空目录', c.source / '空目录', directory=True),
            'target-hardlink': lambda c: swap(c.target / '.hidden', c.source / '.hidden', True),
            'target-root-symlink': lambda c: (shutil.rmtree(c.target), c.target.symlink_to(c.source)),
            'source-symlink': lambda c: swap(c.source / '说明.txt', c.source / '.hidden'),
            'source-hardlink': lambda c: swap(c.source / '说明.txt', c.source / '子目录/data.bin', True),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                case = self.fresh(True)
                change(case)
                self.assertRaises((RuntimeError, OSError), case.verify, True)

    def test_same_name_target_precheck(self):
        for kind in ('file', 'directory'):
            with self.subTest(kind=kind):
                case = self.fresh()
                sentinel = b'keep'
                kept = case.target if kind == 'file' else case.target / '.keep'
                if kind == 'file':
                    case.target.write_bytes(sentinel)
                else:
                    case.target.mkdir()
                    kept.write_bytes(sentinel)
                info = kept.lstat()
                self.assertRaises((RuntimeError, OSError), case.verify, False)
                self.assertRaises((RuntimeError, OSError), case.verify, True)
                self.assertTrue(os.path.samestat(info, kept.lstat()))
                self.assertEqual(kept.read_bytes(), sentinel)


if __name__ == '__main__':
    unittest.main()
