"""Offline tests for the bound Calc model-to-key path."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_calc_fixture import PROFIT_KEYS, _begin_model_profit
from labwc_local_choice import RejectedChoice
from labwc_mcp_client import DeliveryUnknown, NewDecisionRequired
from labwc_profit_policy import HEADERS, model_profit_plan, profit_keys, profit_plan, profit_request, sheet_headers


PLAN = {'header': 'Profit', 'formula': '=B2-C2', 'last_row': 5}


class ProfitPolicyTest(unittest.TestCase):
    def test_canonical_plan_uses_verified_path_without_overwriting_alternatives(self):
        self.assertEqual(profit_keys(PLAN), PROFIT_KEYS)
        different = profit_keys({'header': 'Margin', 'formula': '=C2+B2', 'last_row': 3})
        self.assertIn('Shift+m', different)
        self.assertIn('Shift+plus', different)
        self.assertEqual(different.count('Shift+Down'), 1)

    def test_scope_and_wire_contract(self):
        self.assertEqual(profit_request(json.dumps({'task': 'profit', 'headers': HEADERS})), list(HEADERS))
        for bad in (dict(PLAN, last_row=True), dict(PLAN, last_row=6),
                    dict(PLAN, formula='=SUM(B2:C2)'), dict(PLAN, formula='=B3-C3'),
                    dict(PLAN, header='A\nB'), dict(PLAN, tool='click')):
            with self.subTest(bad=bad), self.assertRaises(RejectedChoice):
                profit_plan(json.dumps(bad))
        with self.assertRaises(RejectedChoice):
            profit_request(json.dumps({'task': 'profit', 'headers': HEADERS, 'image': 'secret'}))

    def test_headers_must_share_one_row_and_match_column_order(self):
        header = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
        rows = ['5\tWeek\t65\t95\t60\t24\t91\n', '5\tSales\t270\t96\t63\t22\t96\n',
                '5\tCOGS\t490\t94\t63\t21\t95\n']
        self.assertEqual(sheet_headers(header + ''.join(rows), 900, 500), list(HEADERS))
        for bad in (rows + [rows[1]], [rows[0], rows[1].replace('\t96\t', '\t140\t'), rows[2]],
                    [rows[0], rows[1].replace('\t270\t', '\t520\t'), rows[2]]):
            with self.assertRaises(RejectedChoice):
                sheet_headers(header + ''.join(bad), 900, 500)

    def test_redacted_counts_keep_rejected_labels_and_do_not_relax_duplicates(self):
        header = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
        rows = ('5\tWeek\t65\t95\t60\t24\t91\n5\tSales\t270\t96\t63\t22\t96\n'
                '5\tSales\t270\t97\t63\t22\t30\n5\tCOGS\t490\t94\t63\t21\t95\n'
                '5\tprivate\t10\t10\t20\t18\t98\n')
        status = {}
        with self.assertRaisesRegex(RejectedChoice, 'ambiguous'):
            sheet_headers(header + rows, 900, 500, status=status)
        self.assertEqual(set(status), set(HEADERS))
        self.assertEqual(status['Sales'], {'exact': 2, 'low_confidence': 1,
                                          'invalid_bounds': 0, 'accepted': 1})

    def test_unrelated_week_word_does_not_conflict_with_the_unique_header_row(self):
        header = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
        row = ('5\tWeek\t65\t95\t60\t24\t91\n5\tSales\t270\t96\t63\t22\t96\n'
               '5\tCOGS\t490\t94\t63\t21\t95\n')
        other_week = '5\tWeek\t15\t20\t60\t24\t98\n'
        self.assertEqual(sheet_headers(header + other_week + row, 900, 500), list(HEADERS))
        with self.assertRaisesRegex(RejectedChoice, 'ambiguous'):
            sheet_headers(header + row + row.replace('\t95\t60', '\t195\t60')
                          .replace('\t96\t63', '\t196\t63').replace('\t94\t63', '\t194\t63'), 900, 500)

    def test_model_failure_does_not_get_fixed_or_replayed(self):
        valid = {'model': 'qwen2.5:0.5b', 'done': True, 'done_reason': 'stop',
                 'message': {'role': 'assistant', 'content': json.dumps(PLAN)}}
        with patch('labwc_profit_policy._post', return_value=valid):
            self.assertEqual(model_profit_plan(valid['model'], HEADERS), PLAN)
        with patch('labwc_profit_policy._post', return_value=dict(valid, done_reason='length')):
            with self.assertRaises(RejectedChoice):
                model_profit_plan(valid['model'], HEADERS)
        policy = Mock(inference_ms=[3500])
        window = Mock(model_ms=[3600], **{'step.side_effect': DeliveryUnknown('unknown delivery')})
        with self.assertRaises(DeliveryUnknown):
            _begin_model_profit(window, policy, {})
        window.step.assert_called_once()

    def test_plan_is_recomputed_only_after_known_non_delivery(self):
        policy = Mock(inference_ms=[3000, 3100])
        policy.decide.side_effect = [dict(PLAN, last_row=3), PLAN]
        metrics = {}
        actions = []

        def step(decide):
            actions.append(decide(b'isolated frame'))
            if len(actions) == 1:
                raise NewDecisionRequired('refused before delivery')
            return 'queued'

        window = Mock(model_ms=[3100, 3200], **{'step.side_effect': step})
        with patch('labwc_calc_fixture.time.sleep'):
            self.assertEqual(_begin_model_profit(window, policy, metrics), list(PROFIT_KEYS[1:]))
        self.assertEqual(metrics['profit_plan'], PLAN)
        self.assertEqual(metrics['profit_keys_queued'], 1)
        self.assertEqual(actions, [{'tool': 'press_key', 'key': 'Ctrl+Home'}] * 2)


if __name__ == '__main__':
    unittest.main()
