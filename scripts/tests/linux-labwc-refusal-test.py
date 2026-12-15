"""Only a matching structured response is evidence of stale non-delivery."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from labwc_mcp_client import confirmed_stale_refusal


class RefusalTest(unittest.TestCase):
    def setUp(self):
        self.token = 'f' * 32
        self.result = {
            'isError': True,
            'structuredContent': {
                'code': 'STALE', 'delivery': 'not_delivered', 'tool': 'press_key',
                'app': '42', 'observation_id': self.token,
            },
            'content': [{'type': 'text', 'text': 'Observation changed; no input sent.'}],
        }

    def test_matching_reply(self):
        self.assertTrue(confirmed_stale_refusal(self.result, 'press_key', '42', self.token))

    def test_mismatched_request(self):
        for tool, pid, token in [('drag', '42', self.token), ('observe_window', '42', self.token),
                                 ('press_key', '41', self.token), ('press_key', '42', 'a' * 32),
                                 ('press_key', '42', None)]:
            with self.subTest(tool=tool, pid=pid, token=token):
                self.assertFalse(confirmed_stale_refusal(self.result, tool, pid, token))

    def test_text_without_matching_state_does_not_prove_non_delivery(self):
        for overrides in ({'structuredContent': None}, {'isError': False}, {'content': []}):
            self.assertFalse(confirmed_stale_refusal(dict(self.result, **overrides), 'press_key', '42', self.token))
        for code, delivery in [('STALE', 'uncertain'), ('STATE_UNAVAILABLE', 'not_delivered')]:
            payload = dict(self.result['structuredContent'], code=code, delivery=delivery)
            self.assertFalse(confirmed_stale_refusal(dict(self.result, structuredContent=payload),
                                                     'press_key', '42', self.token))


if __name__ == '__main__':
    unittest.main()
