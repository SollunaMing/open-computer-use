"""Offline checks for the private browser OCR/model adapter."""

from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from labwc_local_choice import LocalChoice, RejectedChoice, candidates
from labwc_choice_fixture import order_cases, select_order
from labwc_mcp_client import DeliveryUnknown, NewDecisionRequired


MODEL = "qwen2.5:0.5b"
ROWS = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t80\t200\t100\t30\t95.3\tGreen\n"
        "5\t1\t1\t1\t2\t1\t80\t100\t100\t30\t93.5\tViolet\n"
        "5\t1\t1\t1\t3\t1\t80\t300\t100\t30\t96.9\tAmber\n")


def reply(text):
    return {"model": MODEL, "done": True, "done_reason": "stop",
            "message": {"role": "assistant", "content": text}}


class OrderTests(unittest.TestCase):
    def test_distinct_routes_and_decision_inputs(self):
        targets, layouts, quantities = order_cases()
        self.assertEqual(len(targets), 3)
        self.assertEqual(len(set(quantities.values())), 27)
        self.assertEqual(len(quantities), 27)
        self.assertIn('/'.join(targets), quantities)
        self.assertEqual(len(set(map(tuple, layouts))), 3)
        for labels in layouts:
            self.assertCountEqual(labels, targets)

    def test_fresh_decisions_after_stale_input(self):
        targets = ['Green', 'Amber', 'Violet']
        seen = []
        verified = []

        class Window:
            def step(self, decide):
                self.result = decide(b'png')
                if len(seen) == 2:
                    raise NewDecisionRequired('before input')
                return 'queued'

        def decide(target, image):
            seen.append((target, image))
            return {'tool': 'click', 'x': 1, 'y': 1}

        select_order(Window(), targets, decide, verified.append)
        self.assertEqual([label for label, _ in seen], ['Green', 'Amber', 'Amber', 'Violet'])
        self.assertEqual(verified, [0, 1, 1, 2, 3])

    def test_unknown_delivery_stops_before_next_step(self):
        class Window:
            def step(self, decide):
                raise DeliveryUnknown('missing acknowledgement')

        seen = []
        with self.assertRaises(DeliveryUnknown):
            select_order(Window(), ['Green', 'Violet', 'Amber'], None, seen.append)
        self.assertEqual(seen, [0])

    def test_unconfirmed_progress_is_not_replayed(self):
        calls = []

        class Window:
            def step(self, decide):
                calls.append('click')
                return 'queued'

        def verify(index):
            if index == 1:
                raise RuntimeError('wrong window')

        with self.assertRaisesRegex(RuntimeError, 'wrong window'):
            select_order(Window(), ['Green', 'Violet', 'Amber'], None, verify)
        self.assertEqual(calls, ['click'])


class ChoiceTests(unittest.TestCase):
    def test_ocr_requires_unique_bounded_labels(self):
        self.assertEqual(candidates(ROWS, 500, 400),
                         [("Violet", 130, 115), ("Green", 130, 215), ("Amber", 130, 315)])
        for bad in (ROWS.replace("Green", "Amber"), ROWS.replace("80\t100", "-1\t100"),
                    ROWS.replace("Green", "open terminal"), ROWS.replace("95.3", "10"),
                    ROWS.replace("95.3", "NaN"), ROWS.replace("300", "398"), ""):
            with self.subTest(data=bad), self.assertRaises(RejectedChoice):
                candidates(bad, 500, 400)

    def test_model_receives_only_labels_and_task(self):
        with patch("labwc_local_choice._post", side_effect=[
            {"capabilities": ["completion"]}, reply('{"choice":"B"}')
        ]) as post:
            policy = LocalChoice(MODEL)
            result = policy.select("Green", candidates(ROWS, 500, 400))
        self.assertEqual(result, {"tool": "click", "x": 130, "y": 215})
        self.assertEqual(post.call_count, 2)
        payload = post.call_args.args[1]
        prompt = json.dumps(payload["messages"])
        self.assertIn("B: Green", prompt)
        for private in ("130", "215", "observation_id", "view_id", "png", "tools"):
            self.assertNotIn(private, prompt)
        self.assertEqual(len(policy.inference_ms), 1)

    def test_wrong_valid_choice_is_not_corrected_by_the_harness(self):
        with patch("labwc_local_choice._post", side_effect=[
            {"capabilities": ["completion"]}, reply('{"choice":"C"}')
        ]):
            result = LocalChoice(MODEL).select("Green", candidates(ROWS, 500, 400))
        self.assertEqual(result["y"], 315)

    def test_remote_or_unavailable_models_are_not_called(self):
        for meta in ({}, {"capabilities": ["completion"], "remote_host": "external"},
                     {"capabilities": ["completion"], "remote_model": "other"}):
            with patch("labwc_local_choice._post", return_value=meta) as post:
                with self.assertRaises(RejectedChoice):
                    LocalChoice(MODEL)
                self.assertEqual(post.call_count, 1)
        for invalid in ("", "cloud:model", "test:cloud", "test/remote", "test\n"):
            with patch("labwc_local_choice._post") as post:
                with self.assertRaises(RejectedChoice):
                    LocalChoice(invalid)
                post.assert_not_called()

    def test_stop_and_untrusted_or_ambiguous_output_send_nothing(self):
        for response in (reply('{"choice":"stop"}'), reply('{"choice":"D"}'),
                         reply('{"choice":"A","choice":"B"}'),
                         reply('{"choice":"B","x":0}'), reply('["B"]'), reply('not JSON'),
                         {**reply('{"choice":"B"}'), "done": False},
                         {**reply('{"choice":"B"}'), "model": "other"},
                         {**reply('{"choice":"B"}'), "done_reason": "length"}):
            with patch("labwc_local_choice._post", side_effect=[{"capabilities": ["completion"]}, response]):
                with self.assertRaises(RejectedChoice):
                    LocalChoice(MODEL).select("Green", candidates(ROWS, 500, 400))


if __name__ == "__main__":
    unittest.main()
