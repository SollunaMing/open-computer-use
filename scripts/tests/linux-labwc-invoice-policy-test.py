"""Check the invoice policy, transport and fail-closed decision boundary."""

import json
from pathlib import Path
import runpy
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_invoice_fixture import _drag_when_ready
from labwc_invoice_policy import invoice_plan, invoice_request, invoice_total_keys, model_invoice_plan
from labwc_local_choice import RejectedChoice
from labwc_mcp_client import NewDecisionRequired


OBSERVATION = {'task': 'invoice', 'headers': ['Order', 'Amount'], 'data_rows': 4}
PLAN = {'first_row': 2, 'last_row': 5}
RELAY = runpy.run_path(str(Path(__file__).resolve().with_name('k3-copies-relay.py')))


class InvoicePolicyTest(unittest.TestCase):
    def test_wire_observation_excludes_values_pixels_and_paths(self):
        self.assertEqual(invoice_request(json.dumps(OBSERVATION)), OBSERVATION)
        for request in (dict(OBSERVATION, amounts=[100]), dict(OBSERVATION, path='/other'),
                        dict(OBSERVATION, data_rows=4.0), dict(OBSERVATION, headers=['Amount', 'Order'])):
            with self.subTest(request=request), self.assertRaises(RejectedChoice):
                invoice_request(json.dumps(request))

    def test_model_can_select_a_range_but_cannot_escape_it(self):
        for plan in (dict(PLAN, first_row=True), dict(PLAN, first_row=1), dict(PLAN, first_row=4, last_row=3),
                     dict(PLAN, last_row=6), dict(PLAN, command='Ctrl+q')):
            with self.subTest(plan=plan), self.assertRaises(RejectedChoice):
                invoice_plan(json.dumps(plan))
        keys = invoice_total_keys({'first_row': 3, 'last_row': 4})
        self.assertEqual(keys[:6], ('Ctrl+Home', 'Down', 'Down', 'Down', 'Down', 'Down'))
        self.assertEqual(keys[-7:], ('equal', 'b', '3', 'Shift+plus', 'b', '4', 'Return'))

    def test_model_failures_are_not_repaired_or_retried(self):
        reply = {'model': 'test:model', 'done': True, 'done_reason': 'stop',
                 'message': {'role': 'assistant', 'content': '{"first_row":3,"last_row":4}'}}
        with patch('labwc_invoice_policy._post', return_value=reply):
            self.assertEqual(model_invoice_plan('test:model', OBSERVATION), {'first_row': 3, 'last_row': 4})
        with patch('labwc_invoice_policy._post', return_value=dict(reply, done_reason='length')):
            with self.assertRaises(RejectedChoice):
                model_invoice_plan('test:model', OBSERVATION)

    def test_image_change_after_model_decision_does_not_repeat_request(self):
        action = {'tool': 'drag', 'from_x': 1, 'from_y': 1, 'to_x': 2, 'to_y': 2}

        def step(callback):
            self.assertEqual(callback(b'pinned-frame'), action)
            raise NewDecisionRequired('frame changed')

        window, decide = Mock(step=Mock(side_effect=step)), Mock()
        with patch('labwc_invoice_fixture._select_invoice', return_value=action):
            with self.assertRaisesRegex(NewDecisionRequired, 'frame changed'):
                _drag_when_ready(window, None, [], decide=decide)
        window.step.assert_called_once()
        decide.assert_called_once_with(OBSERVATION)

    def test_loopback_relay_preserves_the_model_decision(self):
        planner = Mock(return_value={'first_row': 3, 'last_row': 4})
        with RELAY['RelayServer'](('127.0.0.1', 0), '127.0.0.1', 1, planner,
                                  handler=RELAY['InvoiceHandler']) as server:
            server.timeout = 3
            client = RELAY['InvoiceRelay']('127.0.0.1', server.server_port, None)
            thread = threading.Thread(target=server.handle_request)
            thread.start()
            try:
                self.assertEqual(client.decide(OBSERVATION), planner.return_value)
                self.assertEqual(len(client.inference_ms), 1)
            finally:
                thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(server.remaining, 0)
        planner.assert_called_once_with(OBSERVATION)


if __name__ == '__main__':
    unittest.main()
