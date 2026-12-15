"""Offline regression checks for model-planned public file copies."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from labwc_copies_fixture import ALLOWED, copy_after_selection, entries, parse_plan, select
from labwc_local_choice import RejectedChoice
from labwc_mcp_client import DeliveryUnknown


def tsv(*rows):
    return 'level\ttext\tleft\ttop\twidth\theight\tconf\n' + ''.join(
        f'5\t{name}\t{left}\t450\t90\t36\t{confidence}\n'
        for name, left, confidence in rows
    )


FOLDERS = (('dir1', 582, 86), ('dir2', 885, 93), ('dir3', 1188, 93))


class CopiesTest(unittest.TestCase):
    def check_selection(self, frames, *, error=None):
        clock = [0.0]
        actions = []
        before = ((640, 480), 'normal')
        sequence = iter(frames)

        class Window:
            def step(self, decide):
                frame = next(sequence, before)
                actions.append((clock[0], decide(frame)))
                if error:
                    raise error
                return 'queued'

        def advance(delay):
            clock[0] += delay

        self.actions = actions
        with patch('labwc_copies_fixture.label_state', side_effect=lambda frame, point: frame), \
             patch('labwc_copies_fixture.time.monotonic', side_effect=lambda: clock[0]), \
             patch('labwc_copies_fixture.time.sleep', side_effect=advance):
            copy_after_selection(Window(), (507, 161), before)

    def test_only_stable_changed_selection_can_copy(self):
        normal = ((640, 480), 'normal')
        selected = ((640, 480), 'selected')
        self.check_selection([normal, selected, selected, normal] + [selected] * 10)
        self.assertEqual(len(self.actions), 1)
        self.assertGreaterEqual(self.actions[0][0], 4 * 0.12 + 0.65)
        self.assertEqual(self.actions[0][1], {'tool': 'press_key', 'key': 'Ctrl+c'})

    def test_no_copy_on_timeout_or_window_resize(self):
        for frames in ([], [((641, 480), 'selected')]):
            with self.subTest(frames=frames), self.assertRaises(RejectedChoice):
                self.check_selection(frames)
            self.assertEqual(self.actions, [])

    def test_uncertain_copy_is_not_repeated(self):
        with self.assertRaises(DeliveryUnknown):
            self.check_selection([((640, 480), 'selected')] * 10, error=DeliveryUnknown('lost'))
        self.assertEqual(len(self.actions), 1)

    def test_selected_file_is_missing_only_after_planning(self):
        full = tsv(*FOLDERS, ('file1', 1488, 91))
        self.assertEqual(entries(full, 640, 480).keys(), ALLOWED)
        with self.assertRaises(RejectedChoice):
            entries(tsv(*FOLDERS), 640, 480)
        self.assertEqual(entries(tsv(*FOLDERS), 640, 480, destination='dir1'),
                         {'dir1': (209, 156)})

    def test_navigation_requires_exact_unique_visible_destination(self):
        for data in (tsv(*FOLDERS[1:]), tsv(*FOLDERS, ('dir1', 1488, 98)),
                     tsv(('dirt', 582, 98)), tsv(('dir1', 582, 69)),
                     tsv(('dir1', 582, 'NaN')), tsv(('dir1', 1900, 88)),
                     tsv(('dir1', 582, 98), ('dir2', 590, 91))):
            with self.subTest(data=data), self.assertRaises(RejectedChoice):
                entries(data, 640, 480, destination='dir1')
        for invalid in ('file1', 'dir4', '../dir1'):
            with self.assertRaises(RejectedChoice):
                entries(tsv(*FOLDERS), 640, 480, destination=invalid)

    def test_no_plan_completion_or_target_substitution(self):
        partial = '{"source":"file1","destinations":["dir3","dir1"]}'
        self.assertEqual(parse_plan(partial, ALLOWED), ('file1', ['dir3', 'dir1']))
        for plan in (partial.replace('dir3', 'dir1'), partial.replace('dir3', '../dir1'),
                     partial.replace('file1', 'dir2'), partial.replace('dir3', 'file1'),
                     partial.replace('{', '{"app":123,'), partial.replace('{', '{"source":"file1",')):
            with self.subTest(plan=plan), self.assertRaises(RejectedChoice):
                parse_plan(plan, ALLOWED)

    def test_no_retry_on_missing_acknowledgement(self):
        calls = []

        class Window:
            def step(self, decide):
                calls.append('sent')
                raise DeliveryUnknown('no acknowledgement')

        with self.assertRaises(DeliveryUnknown):
            select(Window(), None)
        self.assertEqual(calls, ['sent'])


if __name__ == '__main__':
    unittest.main()
