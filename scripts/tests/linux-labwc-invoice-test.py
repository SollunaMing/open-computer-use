"""Offline tests for visual invoice selection."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from labwc_invoice_fixture import _drag_when_ready, _without_grid, invoice_drag
from labwc_mcp_client import DeliveryUnknown, NewDecisionRequired


TSV = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'


def word(label, x, y, width=27, confidence=95):
    return f'5\t{label}\t{x}\t{y}\t{width}\t15\t{confidence}\n'


def table():
    return (word('Order', 42, 100, 40) + word('Amount', 130, 100, 48)
            + ''.join(word(f'{letter}-{i}01', 35, 150+i*50, 50)
                      + word(str(i*19), 131, 150+i*50) for i, letter in enumerate('ABCD', 1)))


class InvoiceTest(unittest.TestCase):
    def test_grid_removal_preserves_position_size_and_short_text_strokes(self):
        from PIL import Image, ImageDraw

        frame = Image.new('L', (120, 100), 255)
        draw = ImageDraw.Draw(frame)
        draw.rectangle((10, 10, 100, 90), outline=0)
        draw.line((10, 55, 100, 55), fill=60)
        draw.line((55, 10, 55, 90), fill=100)
        draw.rectangle((25, 25, 34, 36), outline=0)
        before = frame.tobytes()
        unruled, counts = _without_grid(frame)
        self.assertEqual(frame.tobytes(), before)
        self.assertEqual(unruled.size, frame.size)
        self.assertEqual(counts, {'horizontal_rules': 3, 'vertical_rules': 3})
        self.assertEqual(unruled.crop((25, 25, 35, 37)).tobytes(), frame.crop((25, 25, 35, 37)).tobytes())
        self.assertEqual(unruled.getpixel((55, 55)), 255)
        self.assertEqual(unruled.getpixel((10, 90)), 255)

    def test_drag_spans_only_table_text(self):
        self.assertEqual(invoice_drag(TSV + word('Invoice', 25, 35) + table(), 900, 702),
                         {'tool': 'drag', 'from_x': 11, 'from_y': 35, 'to_x': 55, 'to_y': 119})

    def test_drag_rejects_ambiguous_or_malformed_table(self):
        for text in (table().replace('D-401', 'E-401'), table() + word('Amount', 210, 100),
                     table() + word('99', 133, 350), table().replace('95\n', '45\n'),
                     table().replace('\t131\t', '\t1000\t')):
            with self.subTest(text=text), self.assertRaises(NewDecisionRequired):
                invoice_drag(TSV + text, 900, 702)

    def test_rejected_header_counts_report_no_recognized_text(self):
        status = {}
        with self.assertRaisesRegex(NewDecisionRequired, 'headers'):
            invoice_drag(TSV + table().replace('Amount', 'other') + word('private', 10, 20),
                         900, 702, status=status)
        self.assertEqual(status, {'recognized_words': 11, 'invoice_heading': False,
                                  'order_words': 1, 'amount_words': 0, 'header_pairs': 0,
                                  'order_labels': 4, 'numeric_words': 4})

    def test_readiness_retries_only_confirmed_non_delivery(self):
        checks = []
        window = Mock(**{'step.side_effect': [NewDecisionRequired('not painted'), 'queued']})
        with patch('labwc_invoice_fixture.time.sleep'):
            _drag_when_ready(window, None, checks)
        self.assertEqual(window.step.call_count, 2)
        self.assertEqual(checks, [{'attempt': 1, 'rejection': 'not painted'}, {'attempt': 2}])

    def test_uncertain_drag_is_never_replayed(self):
        window = Mock(**{'step.side_effect': DeliveryUnknown('uncertain drag')})
        with self.assertRaises(DeliveryUnknown):
            _drag_when_ready(window, None, [])
        window.step.assert_called_once()


if __name__ == '__main__':
    unittest.main()
