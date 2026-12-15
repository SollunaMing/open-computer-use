"""Check visual column order and constrain model-selected sort operations."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from labwc_local_choice import RejectedChoice
from labwc_sort_policy import model_sort_plan, sort_headers, sort_keys, sort_request


TSV = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
ORDER = '5\tOrder\t10\t30\t36\t10\t96\n'
AMOUNT = '5\tAmount\t80\t30\t48\t10\t96\n'


class SortPolicyTest(unittest.TestCase):
    def test_header_order_comes_from_geometry(self):
        self.assertEqual(sort_headers(TSV + AMOUNT + ORDER, 200, 100, {}), ['Order', 'Amount'])
        swapped = AMOUNT.replace('\t80\t', '\t10\t') + ORDER.replace('\t10\t30\t', '\t90\t30\t')
        self.assertEqual(sort_headers(TSV + swapped, 200, 100, {}), ['Amount', 'Order'])

    def test_ambiguous_weak_and_misaligned_headers_are_refused(self):
        for text in (ORDER + ORDER + AMOUNT, ORDER + AMOUNT.replace('96', '32'),
                     ORDER + AMOUNT.replace('\t30\t', '\t50\t')):
            with self.subTest(text=text), self.assertRaises(RejectedChoice):
                sort_headers(TSV + text, 200, 100, {})

    def test_wire_request_excludes_numeric_values_and_coordinates(self):
        allowed = {'task': 'sort', 'headers': ['Order', 'Amount']}
        self.assertEqual(sort_request(json.dumps(allowed)), allowed['headers'])
        for extra in ({'values': [47]}, {'coordinates': [12, 32]}):
            with self.assertRaises(RejectedChoice):
                sort_request(json.dumps(allowed | extra))

    def test_different_model_decisions_produce_different_keys(self):
        self.assertEqual(sort_keys({'column': 'B', 'direction': 'ascending'}),
                         ('Ctrl+Home', 'Right', 'Down', 'Shift+F12'))
        self.assertEqual(sort_keys({'column': 'A', 'direction': 'descending'}),
                         ('Ctrl+Home', 'Down', 'Shift+F11'))
        with self.assertRaises(RejectedChoice):
            sort_keys({'column': 'C', 'direction': 'ascending'})

    def test_response_is_not_corrected_or_accepted_when_truncated(self):
        plan = {'column': 'A', 'direction': 'descending'}
        reply = {'model': 'test:model', 'done': True, 'done_reason': 'stop',
                 'message': {'role': 'assistant', 'content': json.dumps(plan)}}
        with patch('labwc_sort_policy._post', return_value=reply) as post:
            self.assertEqual(model_sort_plan('test:model', ['Amount', 'Order']), plan)
            self.assertIn('A=Amount, B=Order', post.call_args.args[1]['messages'][1]['content'])
        with patch('labwc_sort_policy._post', return_value=reply | {'done_reason': 'length'}):
            with self.assertRaises(RejectedChoice):
                model_sort_plan('test:model', ['Order', 'Amount'])


if __name__ == '__main__':
    unittest.main()
