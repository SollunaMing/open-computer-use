"""Offline checks for the pinned photos fixture."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_mcp_client import DeliveryUnknown, NewDecisionRequired
from labwc_photos_fixture import observed_entries, open_selected_directory, photo_point


HEADER = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
LABEL = '5\tcover.jpg\t30\t60\t60\t18\t94\n'


class PhotosTest(unittest.TestCase):
    def test_label_must_be_an_exact_unique_confident_match_in_bounds(self):
        self.assertEqual(photo_point(HEADER + LABEL, 100, 100, 'cover.jpg'), (20, 23))
        for text in (LABEL * 2, LABEL.replace('94', '69'), LABEL.replace('cover.jpg', 'cover.jpg.txt'),
                     LABEL.replace('\t30\t', '\t290\t')):
            with self.subTest(text=text), self.assertRaises(NewDecisionRequired):
                photo_point(HEADER + text, 100, 100, 'cover.jpg')

    def test_model_receives_only_visible_labels_including_distractors(self):
        confusable = LABEL.replace('cover.jpg', 'notes.jpg.txt').replace('\t30\t', '\t180\t')
        unrelated = LABEL.replace('cover.jpg', 'unrelated').replace('\t30\t', '\t100\t')
        breadcrumb = LABEL.replace('cover.jpg', 'trip').replace('\t60\t60\t', '\t15\t60\t')
        rows = (HEADER + LABEL + unrelated, HEADER + confusable + breadcrumb)
        with patch('labwc_photos_fixture.photo_readings', return_value=[(row, 100, 100) for row in rows]):
            self.assertEqual(observed_entries(b'bound frame', None, ancestors=('photos', 'trip')),
                             ['cover.jpg', 'notes.jpg.txt'])
        moved = LABEL.replace('\t30\t', '\t60\t')
        with patch('labwc_photos_fixture.photo_readings', return_value=[(HEADER + row, 100, 100)
                                                                       for row in (LABEL, moved)]), \
             self.assertRaisesRegex(ValueError, 'disagreed'):
            observed_entries(b'bound frame', None)

    def test_open_requires_two_observations_of_the_changed_selection(self):
        window = Mock()
        actions = []
        window.step.side_effect = lambda decide: actions.append(decide(b'bound frame')) or 'queued'
        before = ((640, 480), b'normal')
        after = ((640, 480), b'selected')
        with patch('labwc_copies_fixture.time.sleep'), \
             patch('labwc_photos_fixture.label_state', side_effect=[before, after, after]):
            open_selected_directory(window, (20, 23), before)
        self.assertEqual(window.step.call_count, 3)
        self.assertEqual(actions, [{'tool': 'press_key', 'key': 'Return'}])

    def test_resized_window_and_unconfirmed_delivery_are_not_retried(self):
        before = ((640, 480), b'normal')
        window = Mock()
        window.step.side_effect = lambda decide: decide(b'bound frame')
        with patch('labwc_photos_fixture.label_state', return_value=((800, 600), b'selected')), \
             self.assertRaisesRegex(ValueError, 'resized'):
            open_selected_directory(window, (20, 23), before)
        window.step.assert_called_once()
        window.reset_mock()
        window.step.side_effect = DeliveryUnknown('unconfirmed Return')
        with self.assertRaises(DeliveryUnknown):
            open_selected_directory(window, (20, 23), before)
        window.step.assert_called_once()


if __name__ == '__main__':
    unittest.main()
