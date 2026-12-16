"""Exercise the model-facing client without a display, a model or a bus."""

import base64
from pathlib import Path
from struct import pack
import sys
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from labwc_mcp_client import ControlledWindow, DeliveryUnknown, NewDecisionRequired, drag_between


OLD = "1" * 32
NEW = "2" * 32
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
CLICK = {"tool": "click", "x": 0, "y": 0}
SCROLL = {"tool": "scroll", "x": 0, "y": 0, "direction": "down", "steps": 3}
SCROLL_ACK = "Targeted scroll queued; application effect unverified."


def sized_png(width, height):
    def chunk(kind, data):
        return pack(">I", len(data)) + kind + data + pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(width * height))) + chunk(b"IEND", b""))


def reply(text):
    return {"isError": False, "content": [{"type": "text", "text": text}]}


def state():
    result = reply(
        'App=Editor (pid 123)\nWindow: "Fixture", App: Editor.\n'
        f'For one coordinate click or same-window drag, pass observation_id={OLD} '
        '(valid for at most two seconds).\n'
        'Accessibility omitted; previous element indexes invalidated. Read AX before element-targeted actions.'
    )
    result["content"].append({"type": "image", "mimeType": "image/png", "data": PNG})
    return result


def refreshed(observation=NEW):
    return reply(f"Unchanged window image; observation_id={observation} (one use within two seconds). No input sent.")


class DropTest(unittest.TestCase):
    def pair(self, outcome, change=0):
        self.calls = []
        def call(tool, **args):
            self.calls.append((tool, args))
            if tool == 'observe_window':
                result = state()
                msg = result['content'][0]
                msg['text'] = msg['text'].replace('pid 123', 'pid ' + args['app']).replace(OLD, str(len(self.calls))*32)
                if len(self.calls) == change:
                    result['content'][1]['data'] = base64.b64encode(sized_png(2, 2)).decode()
                return result
            if tool == 'prepare_drop':
                return reply('Drop destination reserved; no input sent.')
            return outcome
        return [ControlledWindow(call, i, compositor_pid=1, view_id=i) for i in (123, 456)]

    def test_two_fresh_pins(self):
        pair = self.pair(reply('Targeted drag_between queued; application effect unverified.'))
        self.assertEqual(drag_between(*pair, lambda *_: (0,)*4), 'queued')
        self.assertEqual([args['app'] for _, args in self.calls], ['123','456','456','456','123','123'])
        self.assertEqual(self.calls[-1][1]['target_observation_id'], '3'*32)
        self.assertEqual(self.calls[-1][1]['observation_id'], '5'*32)

    def test_changed_endpoint_never_drags(self):
        for index in (3, 5):
            with self.assertRaises(NewDecisionRequired):
                drag_between(*self.pair(None, index), lambda *_: (0,)*4)
            self.assertNotIn('drag_between', [tool for tool, _ in self.calls])

    def test_missing_ack_stops_both(self):
        pair = self.pair(None)
        with self.assertRaises(DeliveryUnknown):
            drag_between(*pair, lambda *_: (0,)*4)
        for client in pair:
            with self.assertRaises(DeliveryUnknown):
                client.observe()
        self.assertEqual(len(self.calls), 6)


class ClientTest(unittest.TestCase):
    def test_text_commit_requires_fresh_id_and_preserves_unicode(self):
        self.answers[-1] = reply('Targeted text queued; application effect unverified.')
        self.assertEqual(self.client.step(lambda _: {'tool': 'commit_text', 'text': '中文 K3。'}), 'queued')
        self.assertEqual(self.calls[-1], ('commit_text', {'app': '123', 'observation_id': NEW, 'text': '中文 K3。'}))

    def test_text_commit_rejects_unprintable_or_oversized(self):
        for text in ('', '\n', 'a\x00', '中' * 342, '\u202e', True):
            self.answers = [state()]
            with self.assertRaises(ValueError):
                self.client.step(lambda _: {'tool': 'commit_text', 'text': text})

    def setUp(self):
        self.calls = []
        self.answers = [state(), refreshed(), reply("Targeted click queued; application effect unverified.")]
        self.clock = 0
        fake_time = patch("labwc_mcp_client.monotonic_ns", side_effect=lambda: self.clock)
        fake_time.start()
        self.addCleanup(fake_time.stop)
        self.client = ControlledWindow(self.call, 123, compositor_pid=456, view_id=9007199254740993)

    def call(self, tool, **args):
        self.calls.append((tool, args))
        self.clock += 11_000_000
        response = self.answers.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def slow_model(self, png):
        self.assertEqual(png, base64.b64decode(PNG))
        self.clock += 4_200_000_000
        return CLICK.copy()

    def slow_scroll(self, png):
        self.assertEqual(png, base64.b64decode(PNG))
        self.clock += 4_200_000_000
        return SCROLL.copy()

    def test_readback_only_returns_the_pinned_image(self):
        self.assertEqual(self.client.observe(), base64.b64decode(PNG))
        self.assertEqual([c[0] for c in self.calls], ["observe_window"])
        self.assertEqual(self.client.operation_ms, [11])
        self.assertEqual(self.client.model_ms, [])

    def test_slow_decision_recaptures_before_one_click(self):
        self.assertEqual(self.client.step(self.slow_model), "queued")
        self.assertEqual(self.calls, [
            ("observe_window", {"app": "123", "compositor_pid": "456", "view_id": "9007199254740993"}),
            ("reobserve_window", {"app": "123", "observation_id": OLD}),
            ("click", {"app": "123", "x": 0, "y": 0, "observation_id": NEW}),
        ])
        self.assertEqual(self.client.model_ms, [4200])
        self.assertEqual(self.client.operation_ms, [11, 11, 11])

    def test_fast_key_still_reobserves(self):
        self.answers[2] = reply("Targeted key queued; application effect unverified.")
        self.client.step(lambda _: {"tool": "press_key", "key": "Ctrl+a"})
        self.assertEqual(self.calls[-1], ("press_key", {"app": "123", "key": "Ctrl+a", "observation_id": NEW}))

    def test_scroll_uses_new_id_and_exact_arguments(self):
        self.answers = [state(), refreshed(), reply(SCROLL_ACK)]
        self.assertEqual(self.client.step(self.slow_scroll), "queued")
        self.assertEqual(self.calls, [
            ("observe_window", {"app": "123", "compositor_pid": "456", "view_id": "9007199254740993"}),
            ("reobserve_window", {"app": "123", "observation_id": OLD}),
            ("scroll", {"app": "123", "x": 0, "y": 0, "direction": "down", "steps": 3,
                        "observation_id": NEW}),
        ])
        self.assertEqual(self.client.model_ms, [4200])
        self.assertEqual(self.client.operation_ms, [11, 11, 11])

    def test_scroll_accepts_every_direction_and_boundary_step(self):
        for direction in ("up", "down", "left", "right"):
            for steps in (1, 8):
                with self.subTest(direction=direction, steps=steps):
                    self.calls.clear()
                    decision = {"tool": "scroll", "x": 0, "y": 0, "direction": direction, "steps": steps}
                    self.answers = [state(), refreshed(), reply(SCROLL_ACK)]
                    client = ControlledWindow(self.call, 123, compositor_pid=456, view_id=7)
                    self.assertEqual(client.step(lambda _: decision), "queued")
                    self.assertEqual(self.calls, [
                        ("observe_window", {"app": "123", "compositor_pid": "456", "view_id": "7"}),
                        ("reobserve_window", {"app": "123", "observation_id": OLD}),
                        ("scroll", {"app": "123", "x": 0, "y": 0, "direction": direction,
                                    "steps": steps, "observation_id": NEW}),
                    ])

    def test_scroll_coordinates_stay_inside_the_reported_image(self):
        png = sized_png(320, 200)

        def large_state():
            result = state()
            result["content"][1]["data"] = base64.b64encode(png).decode()
            return result

        for x, y in ((319, 199), (0, 0)):
            with self.subTest(x=x, y=y):
                self.calls.clear()
                self.answers = [large_state(), refreshed(), reply(SCROLL_ACK)]
                client = ControlledWindow(self.call, 123, compositor_pid=456, view_id=7)
                decision = {"tool": "scroll", "x": x, "y": y, "direction": "up", "steps": 1}
                self.assertEqual(client.step(lambda _: decision), "queued")
                self.assertEqual(self.calls[-1], (
                    "scroll", {"app": "123", "x": x, "y": y, "direction": "up", "steps": 1,
                               "observation_id": NEW}))
        for x, y in ((320, 199), (319, 200), (-1, 0), (0, -1)):
            with self.subTest(x=x, y=y):
                self.calls.clear()
                self.answers = [large_state()]
                with self.assertRaises(ValueError):
                    self.client.step(lambda _: {"tool": "scroll", "x": x, "y": y,
                                                "direction": "up", "steps": 1})
                self.assertEqual([c[0] for c in self.calls], ["observe_window"])

    def test_reject_invalid_or_overriding_scroll_decisions(self):
        bad = (
            {**SCROLL, "app": "other"}, {**SCROLL, "observation_id": OLD},
            {**SCROLL, "x": 1}, {**SCROLL, "x": -1}, {**SCROLL, "x": True},
            {**SCROLL, "x": 0.0}, {**SCROLL, "x": "0"},
            {**SCROLL, "y": 1}, {**SCROLL, "y": -1}, {**SCROLL, "y": True},
            {**SCROLL, "direction": "UP"}, {**SCROLL, "direction": "sideways"},
            {**SCROLL, "direction": ""}, {**SCROLL, "direction": None},
            {**SCROLL, "steps": 0}, {**SCROLL, "steps": 9}, {**SCROLL, "steps": -1},
            {**SCROLL, "steps": True}, {**SCROLL, "steps": 1.0}, {**SCROLL, "steps": "1"},
            {**SCROLL, "steps": None},
            {"tool": "scroll", "x": 0, "y": 0, "direction": "down"},
            {"tool": "scroll", "x": 0, "y": 0, "direction": "down", "steps": 1, "pages": 1},
            {"tool": "scroll", "x": 0, "y": 0, "direction": "down", "steps": 1, "element_index": "1"},
            {"tool": "scroll", "x": 0, "y": 0, "direction": "down", "steps": 1, "to_x": 1},
            {"tool": "scroll", "y": 0, "direction": "down", "steps": 1},
            {"tool": "scroll", "x": 0, "direction": "down", "steps": 1},
            {"tool": "scroll", "x": 0, "y": 0, "steps": 1},
        )
        for decision in bad:
            with self.subTest(decision=decision):
                self.answers = [state()]
                self.calls.clear()
                with self.assertRaises(ValueError):
                    self.client.step(lambda _: decision)
                self.assertEqual([c[0] for c in self.calls], ["observe_window"])

    def test_chinese_model_label_uses_new_observation_for_first_key(self):
        from types import SimpleNamespace

        from labwc_calc_fixture import UNICODE_PROBE, begin_unicode_model_entry, calc_unicode_keys

        self.answers[2] = reply("Targeted key queued; application effect unverified.")
        policy = SimpleNamespace(model='fixture-model', inference_ms=[])

        def decide():
            self.clock += 4_200_000_000
            policy.inference_ms.append(4200)
            return {'label': UNICODE_PROBE}

        policy.decide = decide
        metrics = {}
        keys = begin_unicode_model_entry(self.client, policy, metrics)
        self.assertEqual(keys, calc_unicode_keys(UNICODE_PROBE)[1:])
        self.assertEqual([tool for tool, _ in self.calls], ['observe_window', 'reobserve_window', 'press_key'])
        self.assertEqual(self.calls[1][1]['observation_id'], OLD)
        self.assertEqual(self.calls[2][1], {'app': '123', 'key': 'Ctrl+Home', 'observation_id': NEW})
        self.assertEqual(metrics['unicode_model_inference_ms'], [4200])
        self.assertTrue(metrics['unicode_model_reobserved'])

    def test_chinese_model_wrong_label_or_short_inference_does_not_send(self):
        from types import SimpleNamespace

        from labwc_calc_fixture import UNICODE_PROBE, begin_unicode_model_entry

        for label, duration in (('\u53d1\u7968', 4200), (UNICODE_PROBE, 2000)):
            with self.subTest(label=label, duration=duration):
                self.answers = [state()]
                self.calls.clear()
                policy = SimpleNamespace(model='fixture-model', inference_ms=[duration],
                                         decide=lambda: {'label': label})
                with self.assertRaises(ValueError):
                    begin_unicode_model_entry(self.client, policy, {})
                self.assertEqual([tool for tool, _ in self.calls], ['observe_window'])

    def test_drag_uses_new_id_and_unchanged_endpoints(self):
        from struct import pack

        def chunk(kind, data):
            return pack(">I", len(data)) + kind + data + pack(">I", zlib.crc32(kind + data))

        image = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", 320, 200, 8, 0, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(bytes(321 * 200))) + chunk(b"IEND", b""))
        self.answers[0]["content"][1]["data"] = base64.b64encode(image).decode()
        self.answers[2] = reply("Targeted drag queued; application effect unverified.")
        coords = dict(from_x=37, from_y=53, to_x=263, to_y=131)
        self.client.step(lambda _: {"tool": "drag", **coords})
        self.assertEqual(self.calls[-1], ("drag", {"app": "123", **coords, "observation_id": NEW}))

    def test_rejected_or_ambiguous_refresh_never_dispatches(self):
        for value in ({"isError": True}, refreshed(OLD), refreshed("short"),
                      refreshed(NEW + " observation_id=" + OLD), {}, None):
            with self.subTest(value=value):
                self.calls.clear()
                self.answers = [state(), value]
                with self.assertRaises(NewDecisionRequired):
                    self.client.step(self.slow_model)
                self.assertEqual([c[0] for c in self.calls], ["observe_window", "reobserve_window"])

    def test_new_decision_after_changed_frame(self):
        self.answers = [state(), {"isError": True}, state(), refreshed(), self.answers[-1]]
        with self.assertRaises(NewDecisionRequired):
            self.client.step(self.slow_model)
        self.client.step(self.slow_model)
        self.assertEqual(self.client.model_ms, [4200, 4200])
        self.assertEqual([c[0] for c in self.calls].count("click"), 1)

    def test_expiry_during_refresh_does_not_send(self):
        def delayed(tool, **args):
            if tool == "reobserve_window":
                self.clock += 2_000_000_000
            return self.call(tool, **args)
        with self.assertRaises(NewDecisionRequired):
            ControlledWindow(delayed, 123, compositor_pid=456, view_id=7).step(self.slow_model)
        self.assertEqual(len(self.calls), 2)

    def test_no_model_input_on_wrong_pid_or_invalid_capture(self):
        for change in ("pid", "no image", "extra image", "bad png", "duplicate ID", "error"):
            with self.subTest(change=change):
                bad = state()
                content = bad["content"]
                if change == "pid":
                    content[0]["text"] = content[0]["text"].replace("123", "1234")
                elif change == "no image":
                    content.pop()
                elif change == "extra image":
                    content.append(content[1])
                elif change == "bad png":
                    content[1]["data"] = "aW1hZ2U="
                elif change == "duplicate ID":
                    content[0]["text"] += f"\nobservation_id={OLD}"
                else:
                    bad["isError"] = True
                self.answers = [bad]
                with self.assertRaises(NewDecisionRequired):
                    self.client.step(lambda _: self.fail("unexpected model call"))

    def test_reject_model_target_overrides_and_non_coordinate_actions(self):
        for decision in ({**CLICK, "app": "other"}, {**CLICK, "observation_id": OLD},
                         {**CLICK, "x": True}, {**CLICK, "x": 1}, {**CLICK, "x": -1},
                         {"tool": "click", "element_index": 1}, {"tool": "type_text", "text": "x"},
                         {"tool": "press_key", "key": ""}, {"tool": "list_apps"},
                         {"tool": "drag", "from_x": 0, "from_y": 0, "to_x": 0, "to_y": 0}):
            with self.subTest(decision=decision):
                self.answers = [state()]
                self.calls.clear()
                with self.assertRaises(ValueError):
                    self.client.step(lambda _: decision)
                self.assertEqual(len(self.calls), 1)

    def test_stale_no_delivery_requires_a_new_decision(self):
        stale = self.stale_refusal()
        self.answers = [state(), refreshed(), stale, state(), refreshed(), self.answers[-1]]
        with self.assertRaises(NewDecisionRequired):
            self.client.step(self.slow_model)
        self.assertEqual(len(self.calls), 3, "step must never replay on its own")
        self.assertEqual(self.client.step(self.slow_model), "queued")
        self.assertEqual([c[0] for c in self.calls], ["observe_window", "reobserve_window", "click"] * 2)
        self.assertEqual(self.client.model_ms, [4200, 4200])

    def test_scroll_stale_refusal_requires_new_decision_without_replay(self):
        stale = self.stale_refusal(tool="scroll")
        self.answers = [state(), refreshed(), stale, state(), refreshed(), reply(SCROLL_ACK)]
        with self.assertRaises(NewDecisionRequired):
            self.client.step(self.slow_scroll)
        self.assertEqual([c[0] for c in self.calls], ["observe_window", "reobserve_window", "scroll"])
        self.assertEqual(self.client.step(self.slow_scroll), "queued")
        self.assertEqual([c[0] for c in self.calls], ["observe_window", "reobserve_window", "scroll"] * 2)
        self.assertEqual(self.client.model_ms, [4200, 4200])

    def test_scroll_unrelated_stale_refusal_stops_trial(self):
        self.answers = [state(), refreshed(), self.stale_refusal()]
        client = ControlledWindow(self.call, 123, compositor_pid=456, view_id=7)
        with self.assertRaises(DeliveryUnknown):
            client.step(self.slow_scroll)
        self.assertEqual([c[0] for c in self.calls], ["observe_window", "reobserve_window", "scroll"])
        with self.assertRaises(DeliveryUnknown):
            client.step(self.slow_scroll)
        with self.assertRaises(DeliveryUnknown):
            client.observe()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(client.operation_ms), 3)

    @staticmethod
    def stale_refusal(**overrides):
        fields = dict(code="STALE", delivery="not_delivered", tool="click", app="123", observation_id=NEW)
        fields.update(overrides)
        return {"isError": True, "structuredContent": fields,
                "content": [{"type": "text", "text": "Observation changed; no input sent."}]}

    def test_lost_or_unrecognised_ack_ends_client_without_retry(self):
        for ack in (TimeoutError(), {"isError": True}, reply("ok"), None,
                    {"isError": True, "content": self.stale_refusal()["content"]},
                    self.stale_refusal(observation_id=OLD), self.stale_refusal(tool="press_key"),
                    self.stale_refusal(app="456"), self.stale_refusal(code="STATE_UNAVAILABLE"),
                    self.stale_refusal(delivery="uncertain"), self.stale_refusal(extra=True),
                    {**self.stale_refusal(), "isError": False},
                    {**self.stale_refusal(), "content": reply("input may have been sent")["content"]},
                    reply("Targeted drag queued; application effect unverified.")):
            with self.subTest(ack=ack):
                self.calls.clear()
                self.answers = [state(), refreshed(), ack]
                client = ControlledWindow(self.call, 123, compositor_pid=456, view_id=7)
                with self.assertRaises(DeliveryUnknown):
                    client.step(self.slow_model)
                with self.assertRaises(DeliveryUnknown):
                    client.step(self.slow_model)
                with self.assertRaises(DeliveryUnknown):
                    client.observe()
                self.assertEqual(len(self.calls), 3)
                self.assertEqual(len(client.operation_ms), 3)

    def test_scroll_wrong_or_lost_ack_ends_client_without_retry(self):
        for ack in (TimeoutError(), {"isError": True}, reply("ok"),
                    reply("Targeted click queued; application effect unverified."),
                    reply("Targeted drag queued; application effect unverified."),
                    reply("Targeted key queued; application effect unverified."),
                    reply("Targeted scroll queued; application effect unverified"),
                    reply("Targeted scroll queued; application effect unverified. "),
                    reply("Targeted scroll queued; application effect unverified.\n"),
                    self.stale_refusal(tool="click"),
                    self.stale_refusal(tool="scroll", delivery="uncertain"),
                    self.stale_refusal(tool="scroll", observation_id=OLD),
                    self.stale_refusal(tool="scroll", app="456"),
                    {**self.stale_refusal(tool="scroll"), "isError": False}):
            with self.subTest(ack=ack):
                self.calls.clear()
                self.answers = [state(), refreshed(), ack]
                client = ControlledWindow(self.call, 123, compositor_pid=456, view_id=7)
                with self.assertRaises(DeliveryUnknown):
                    client.step(self.slow_scroll)
                with self.assertRaises(DeliveryUnknown):
                    client.step(self.slow_scroll)
                with self.assertRaises(DeliveryUnknown):
                    client.observe()
                self.assertEqual(len(self.calls), 3)
                self.assertEqual(len(client.operation_ms), 3)

    def test_pid_is_not_an_app_query(self):
        for pid in (0, -1, "Editor", True):
            with self.assertRaises(ValueError):
                ControlledWindow(self.call, pid, compositor_pid=456, view_id=7)

    def test_pin_required_even_if_legacy_observation_available(self):
        for invalid in (-1, True, None, "7", 2**64):
            with self.assertRaises(ValueError):
                ControlledWindow(self.call, 123, compositor_pid=456, view_id=invalid)
            with self.assertRaises(ValueError):
                ControlledWindow(self.call, 123, compositor_pid=invalid, view_id=7)
        self.answers = [{"isError": True}]
        with self.assertRaises(NewDecisionRequired):
            self.client.step(lambda _: self.fail("legacy capture fallback"))
        self.assertEqual([c[0] for c in self.calls], ["observe_window"])

    def test_zero_is_a_window_id_not_a_pid(self):
        with self.assertRaises(ValueError):
            ControlledWindow(self.call, 123, compositor_pid=0, view_id=0)
        client = ControlledWindow(self.call, 123, compositor_pid=456, view_id=0)
        self.assertEqual(client.step(self.slow_model), "queued")
        self.assertEqual(self.calls[0][1]["view_id"], "0")


if __name__ == "__main__":
    unittest.main()
