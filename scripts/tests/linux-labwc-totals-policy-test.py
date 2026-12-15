"""Offline regressions for source-header perception and model-plan execution."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_calc_fixture import _add_sheet_shortcut
from labwc_local_choice import RejectedChoice
from labwc_mcp_client import DeliveryUnknown, NewDecisionRequired
from labwc_totals_policy import model_totals_plan, totals_headers, totals_keys, totals_plan, totals_request


TSV = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
WEEK = '5\tWeek\t10\t65\t26\t10\t95\n'
REVENUE = '5\tRevenue\t80\t65\t35\t10\t95\n'
EXPENSES = '5\tTotal\t150\t65\t22\t10\t95\n5\tExpenses\t176\t65\t43\t10\t95\n'
PLAN = dict(revenue='B', expenses='C', first_row=2, last_row=5)
LABELS = ['Week', 'Revenue', 'Total Expenses']


class TotalsPolicyTest(unittest.TestCase):
    def test_headers_are_perceived_in_visual_order(self):
        self.assertEqual(totals_headers(TSV + EXPENSES + WEEK + REVENUE, 300, 200), LABELS)
        swapped = (TSV + WEEK + REVENUE.replace('\t80\t', '\t235\t') + EXPENSES)
        self.assertEqual(totals_headers(swapped, 300, 200), [LABELS[0], LABELS[2], LABELS[1]])
        off_row = WEEK.replace('\t65\t', '\t100\t')
        self.assertEqual(totals_headers(TSV + off_row + WEEK + REVENUE + EXPENSES, 300, 200), LABELS)

    def test_ambiguous_low_confidence_and_misaligned_headers_are_rejected(self):
        for extra in (EXPENSES + REVENUE, EXPENSES.replace('95', '45'), EXPENSES.replace('\t65\t', '\t105\t')):
            with self.subTest(extra=extra), self.assertRaises(RejectedChoice):
                totals_headers(TSV + WEEK + REVENUE + extra, 300, 200)

    def test_relay_receives_only_labels_and_plan_is_bounded(self):
        self.assertEqual(totals_request(json.dumps({'task': 'totals', 'headers': LABELS})), LABELS)
        with self.assertRaises(RejectedChoice):
            totals_request(json.dumps({'task': 'totals', 'headers': LABELS, 'values': [123]}))
        for plan in (dict(PLAN, revenue='D'), dict(PLAN, revenue='=B2'), dict(PLAN, first_row=True),
                     dict(PLAN, last_row=6), dict(PLAN, first_row=4, last_row=3), dict(PLAN, tool='click')):
            with self.subTest(plan=plan), self.assertRaises(RejectedChoice):
                totals_plan(json.dumps(plan))

    def test_key_translation_preserves_the_model_decisions(self):
        def decode(seq):
            named = {'equal': '=', 'Space': ' ', 'period': '.', 'Shift+plus': '+'}
            return ''.join(named.get(key, key[-1].upper() if key.startswith('Shift+') else key) for key in seq)

        chosen = dict(PLAN, revenue='C', expenses='B', first_row=3, last_row=4)
        keys = totals_keys(chosen)
        self.assertEqual(keys[:1], ('Ctrl+Home',))
        self.assertEqual(keys[-1:], ('Ctrl+s',))
        text = decode(keys[1:-1])
        self.assertIn('Total RevenueReturn=sheet1.c3+sheet1.c4Return', text)
        self.assertIn('Total ExpensesReturn=sheet1.b3+sheet1.b4Return', text)
        self.assertNotIn('sheet1.c2', text)
        self.assertNotIn('sheet1.b5', text)

    def test_model_result_is_not_rewritten_and_truncation_is_rejected(self):
        choice = dict(PLAN, revenue='C', expenses='C', last_row=4)
        response = dict(model='synthetic:model', done=True, done_reason='stop',
                        message=dict(role='assistant', content=json.dumps(choice)))
        with patch('labwc_totals_policy._post', return_value=response) as post:
            self.assertEqual(model_totals_plan('synthetic:model', LABELS), choice)
        self.assertIn('B=Revenue, C=Total Expenses', post.call_args.args[1]['messages'][1]['content'])
        with patch('labwc_totals_policy._post', return_value=dict(response, done_reason='length')):
            with self.assertRaises(RejectedChoice):
                model_totals_plan('synthetic:model', LABELS)

    def test_sheet_creation_does_not_fall_back_after_a_failed_model_step(self):
        for failure in (NewDecisionRequired('frame changed'), DeliveryUnknown('unconfirmed')):
            window = Mock(**{'step.side_effect': failure})
            inspect, snapshot, plan = Mock(), Mock(), Mock()
            with self.subTest(failure=failure), patch('labwc_calc_fixture._press') as raw_press:
                with self.assertRaises(type(failure)):
                    _add_sheet_shortcut(window, Mock(pid=42), snapshot, (99, 0), {},
                                        inspect_dialog=inspect, prepare=plan)
                window.step.assert_called_once_with(plan)
                raw_press.assert_not_called()
                snapshot.assert_not_called()
                inspect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
