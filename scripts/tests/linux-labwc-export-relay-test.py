"""Check the export relay contract without a desktop or a real model."""

from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

from labwc_local_choice import RejectedChoice

RELAY = runpy.run_path(str(HERE / 'k3-copies-relay.py'))
HTML = 'HTML Document (Calc) (.html)'
LABELS = [HTML, 'ODF Spreadsheet (.ods)', 'Excel 2007–365 (.xlsx)']


class ExportRelayTest(unittest.TestCase):
    def test_client_checks_reply_membership_and_records_latency(self):
        relay = RELAY['ExportRelay']('127.0.0.1', 47847)
        for payload, accepted in ((b'{"label":"ODF Spreadsheet (.ods)"}', True),
                                  (b'{"label":"unobserved format"}', False)):
            peer = Mock()
            peer.getresponse.return_value = Mock(status=200, read=Mock(return_value=payload))
            with patch('http.client.HTTPConnection', return_value=peer):
                if accepted:
                    self.assertEqual(relay.decide(LABELS), {'label': LABELS[1]})
                else:
                    with self.assertRaises(RejectedChoice):
                        relay.decide(LABELS)
            self.assertEqual(peer.request.call_args.args[:2], ('POST', '/v1/export-plan'))
            peer.close.assert_called_once()
        self.assertEqual(len(relay.inference_ms), 2)

    def test_handler_does_not_repair_an_unobserved_model_choice(self):
        handler = object.__new__(RELAY['ExportHandler'])
        handler.server = Mock(planner=Mock(return_value={'label': 'unobserved format'}))
        with self.assertRaises(RejectedChoice):
            handler.plan_reply({'task': 'export', 'labels': LABELS})

    def test_client_refuses_oversize_before_network(self):
        relay = RELAY['ExportRelay']('127.0.0.1', 47847)
        with patch('http.client.HTTPConnection') as connect:
            with self.assertRaisesRegex(RejectedChoice, 'oversized'):
                relay.decide(['x' * 70 + str(i) for i in range(30)])
            connect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
