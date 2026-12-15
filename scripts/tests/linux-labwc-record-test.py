"""Numeric evidence, not a screenshot or an action acknowledgement, is recorded."""

import json
import unittest

from labwc_copies_record import EOF_MARK, PREFIX, SOURCE, latency, summarize


def output(**changes):
    row = {'source_id': SOURCE, 'suite': 'public-json-offline-v1', 'trial': 2,
           'model': 'example:1', 'phase': 'score', 'execution_complete': True,
           'file_score': {'passed': True, 'reason': ''}, 'inference_ms': [13, 25],
           'operation_ms': list(range(61, 0, -1)), 'screenshot': 'private-data'}
    row.update(changes)
    return 'private-log\n' + PREFIX + json.dumps(row) + '\n' + EOF_MARK + '\n'


class RecordTests(unittest.TestCase):
    def test_derive_count_and_nearest_rank_from_same_samples(self):
        row = summarize(output(operation_ms_stats={'count': 56}), 0, 2, 'example:1')
        self.assertEqual(row['operation_ms_stats'], {'count': 61, 'p50': 31, 'p95': 58})
        self.assertEqual(row['operation_ms'], list(range(61, 0, -1)))
        self.assertTrue(row['passed'])
        self.assertNotIn('private', json.dumps(row))

    def test_invalid_rows_are_not_accepted(self):
        for raw in ('', output() * 2, output(trial=True), output(model='unrelated'),
                    output(trial=1), output(operation_ms=[False]), output(inference_ms=[-1]),
                    output().replace('"trial": 2', '"trial": 1, "trial": 2')):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                summarize(raw, 0, 2, 'example:1')

    def test_file_score_does_not_override_incomplete_execution(self):
        for raw, code in ((output(), 1), (output().replace(EOF_MARK, ''), 0),
                          (output(inference_ms=[]), 0), (output(operation_ms=[]), 0),
                          (output(phase='close', execution_complete=False), 0),
                          (output(file_score={'passed': False, 'reason': 'mismatch'}), 0)):
            with self.subTest(code=code):
                self.assertFalse(summarize(raw, code, 2, 'example:1')['passed'])

    def test_nearest_rank_for_even_counts(self):
        self.assertEqual(latency([3, 2, 4, 1]), {'count': 4, 'p50': 2, 'p95': 4})
        self.assertEqual(latency([]), {'count': 0, 'p50': None, 'p95': None})


if __name__ == '__main__':
    unittest.main()
