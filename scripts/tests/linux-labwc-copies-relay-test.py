"""Verifies the synthetic relay without invoking a model or desktop."""

import http.client
import json
from pathlib import Path
import runpy
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
relay = runpy.run_path(str(Path(__file__).with_name('k3-copies-relay.py')))


class CopiesRelayTest(unittest.TestCase):
    def test_order_request_and_reply_reject_extra_fields_and_invalid_labels(self):
        valid = {'target': 'Green', 'labels': ['Violet', 'Amber', 'Green']}
        self.assertEqual(relay['order_request'](json.dumps(valid)), ('Green', valid['labels']))
        for bad in (dict(valid, image='PNG'), dict(valid, x=4), dict(valid, target='file1'),
                    dict(valid, labels=['Green'] * 3), dict(valid, labels=['Amber', 'Green', 3])):
            with self.assertRaises(relay['RejectedChoice']):
                relay['order_request'](json.dumps(bad))
        for bad in ({'choice': 'stop'}, {'choice': 'A', 'x': 4}, {'choice': ['A']}):
            with self.assertRaises(relay['RejectedChoice']):
                relay['order_choice'](json.dumps(bad))

    def test_order_relay_maps_letter_to_existing_coordinates_locally(self):
        calls = []

        def planner(target, labels):
            calls.append((target, labels))
            return 'C'

        with relay['RelayServer'](('127.0.0.1', 0), '127.0.0.1', 1, planner,
                                  handler=relay['OrderHandler']) as server:
            worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05})
            worker.start()
            try:
                client = relay['OrderRelay']('127.0.0.1', server.server_port, None)
                labels = [('Violet', 10, 20), ('Amber', 10, 40), ('Green', 10, 60)]
                self.assertEqual(client.select('Green', labels), {'tool': 'click', 'x': 10, 'y': 60})
                self.assertEqual(calls, [('Green', ['Violet', 'Amber', 'Green'])])
                self.assertEqual(len(client.inference_ms), 1)
                with self.assertRaisesRegex(relay['RejectedChoice'], '429'):
                    client.select('Green', labels)
                self.assertEqual(len(calls), 1)
            finally:
                server.shutdown()
                worker.join(timeout=2)

    def test_fixed_labels_required(self):
        valid = {'task': 'copies', 'labels': ['file1', 'dir1', 'dir2', 'dir3']}
        self.assertEqual(relay['plan_labels'](json.dumps(valid)), tuple(valid['labels']))
        for offer in [dict(valid, screen='PNG'), dict(valid, instruction='extra'), dict(valid, task='shell'),
                      dict(valid, labels=['file1', 'dir1', 'dir2', 'dir2']),
                      dict(valid, labels=['file1', 'dir1', 'dir2', '/tmp/dir3'])]:
            with self.assertRaises(relay['RejectedChoice']):
                relay['plan_labels'](json.dumps(offer))

    def test_graphical_or_arbitrary_requests_do_not_reach_model(self):
        calls = []
        with relay['RelayServer'](('127.0.0.1', 0), '127.0.0.1', 1,
                                  lambda labels: (calls.append(labels) or 'file1', ['dir2'])) as server:
            worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05})
            worker.start()
            try:
                conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                conn.request('POST', relay['ROUTE'], '{"image":"abc"}', {'Content-Type': 'application/json'})
                with conn.getresponse() as response:
                    self.assertEqual(response.status, 400)
                conn.close()
                self.assertEqual(calls, [])
                client = relay['CopiesRelay']('127.0.0.1', server.server_port)
                labels = ['file1', 'dir3', 'dir1', 'dir2']
                self.assertEqual(client.plan(relay['INSTRUCTION'], labels), ('file1', ['dir2']))
                self.assertEqual(calls, [tuple(labels)])
                with self.assertRaises(relay['RejectedChoice']):
                    client.plan(relay['INSTRUCTION'], labels)
                self.assertEqual(len(calls), 1)
            finally:
                server.shutdown()
                worker.join(timeout=2)

    def test_peer_filter(self):
        with relay['RelayServer'](('127.0.0.1', 0), '192.168.56.52', 1, None) as server:
            from unittest.mock import Mock
            self.assertFalse(server.verify_request(Mock(), ('192.168.56.53', 1234)))


if __name__ == '__main__':
    unittest.main()
