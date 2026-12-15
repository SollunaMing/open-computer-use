"""Offline checks for the Calc add-sheet diagnostic."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_mcp_client import DeliveryUnknown, NewDecisionRequired
from labwc_totals_fixture import create_sheet2, dialog_text_hints, plus_point, sheet_tabs, verified_tab_word


class TotalsTest(unittest.TestCase):
    def test_dialog_hints_return_no_text_and_match_whole_words(self):
        hints = dialog_text_hints('  Sheet\n\tNAME: Sheet2\nOK Cancel\nprivate-text')
        self.assertTrue(hints['sheet_name'] and hints['sheet2'] and hints['cancel'] and hints['ok'])
        self.assertFalse(hints['insert_sheet'] or hints['error'])
        self.assertNotIn('private-text', str(hints))
        wrong = dialog_text_hints('Filename resave Sheet20 spoken Canceled')
        self.assertFalse(any(wrong[key] for key in ('name', 'sheet2', 'cancel', 'save', 'ok')))

    def test_tabs_must_be_unique_ordered_and_in_the_bottom_strip(self):
        header = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
        first = '5\tSheet1\t90\t181\t38\t10\t97\n'
        second = '5\tSheet2\t147\t181\t42\t10\t95\n'
        content = '5\tSheet1\t110\t40\t38\t10\t98\n'
        self.assertEqual(sheet_tabs(header + content + first + second, 400, 200, ('sheet1', 'sheet2')),
                         {'sheet1': (90, 181, 128, 191), 'sheet2': (147, 181, 189, 191)})
        for rows in (first, first + second * 2, first + second.replace('147', '40'),
                     first + second.replace('\t95\n', '\t40\n')):
            with self.subTest(rows=rows), self.assertRaises(NewDecisionRequired):
                sheet_tabs(header + rows, 400, 200, ('sheet1', 'sheet2'))

    def test_plus_detector_rejects_absent_or_multiple_crosses(self):
        frame = Image.new('RGB', (400, 200), 'white')
        sheet1 = (90, 181, 128, 191)
        with self.assertRaises(NewDecisionRequired):
            plus_point(frame, sheet1)
        draw = ImageDraw.Draw(frame)
        draw.line((67, 186, 73, 186), fill='black')
        draw.line((70, 183, 70, 189), fill='black')
        self.assertEqual(plus_point(frame, sheet1), (70, 186))
        draw.line((47, 186, 53, 186), fill='black')
        draw.line((50, 183, 50, 189), fill='black')
        with self.assertRaisesRegex(NewDecisionRequired, 'ambiguous'):
            plus_point(frame, sheet1)

    def test_cropped_tab_geometry_and_redacted_failure_counts(self):
        header = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
        first = '5\tSheet1\t90\t21\t38\t10\t97\n'
        second = '5\tSheet2\t147\t21\t42\t10\t95\n'
        self.assertEqual(sheet_tabs(header + first + second, 400, 200, ('sheet1', 'sheet2'), origin_y=160),
                         {'sheet1': (90, 181, 128, 191), 'sheet2': (147, 181, 189, 191)})
        status = {}
        with self.assertRaisesRegex(NewDecisionRequired, 'confidence'):
            sheet_tabs(header + first + second.replace('\t95\n', '\t40\n'), 400, 200,
                       ('sheet1', 'sheet2'), origin_y=160, status=status)
        self.assertEqual(status['sheet2'], {'exact': 1, 'outside_strip': 0, 'low_confidence': 1,
                                          'invalid_bounds': 0, 'duplicates': 0, 'accepted': 0})

    def test_single_word_confirmation_never_overrides_duplicate_tabs(self):
        header = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
        first = '5\tSheet1\t90\t21\t38\t10\t42\n'
        verify = Mock(return_value=True)
        self.assertEqual(sheet_tabs(header + first, 400, 200, ('sheet1',), origin_y=160,
                                    verify_weak=verify), {'sheet1': (90, 181, 128, 191)})
        verify.assert_called_once_with('sheet1', (90, 181, 128, 191))
        verify.reset_mock()
        with self.assertRaises(NewDecisionRequired):
            sheet_tabs(header + first*2, 400, 200, ('sheet1',), origin_y=160, verify_weak=verify)
        verify.assert_not_called()

    def test_word_confirmation_keeps_confidence_bounds_and_exact_label(self):
        header = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
        first = '5\tSheet1\t15\t15\t38\t10\t90\n'
        self.assertTrue(verified_tab_word(header + first, 'sheet1', 70, 40))
        for rows in (first*2, first.replace('Sheet1', 'Sheet2'), first.replace('90', '69'),
                     first.replace('38', '138')):
            self.assertFalse(verified_tab_word(header + rows, 'sheet1', 70, 40))

    def test_does_not_repeat_acknowledged_add_when_effect_is_missing(self):
        window = Mock(**{'step.return_value': 'queued'})
        with patch('labwc_totals_fixture.time.sleep'), patch('labwc_totals_fixture._image_and_tabs',
                                                           side_effect=NewDecisionRequired('no Sheet2')):
            with self.assertRaisesRegex(NewDecisionRequired, 'no Sheet2'):
                create_sheet2(window, None)
        window.step.assert_called_once()
        self.assertEqual(window.observe.call_count, 4)

    def test_uncertain_delivery_stops_without_retrying_or_taking_more_images(self):
        window = Mock(**{'step.side_effect': DeliveryUnknown('connection lost')})
        with self.assertRaises(DeliveryUnknown):
            create_sheet2(window, None)
        window.step.assert_called_once()
        window.observe.assert_not_called()


if __name__ == '__main__':
    unittest.main()
