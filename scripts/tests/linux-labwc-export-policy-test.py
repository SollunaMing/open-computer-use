"""Offline checks for the bounded HTML export choice and fail-closed decision boundary."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_export_policy import (MAX_LABEL_LENGTH, MAX_LABELS, STAGES, TASK, export_plan,
                                 export_request, model_export_plan)
from labwc_local_choice import RejectedChoice


FILTERS = ['ODF Spreadsheet (*.ods)', 'Excel 2010–365 Spreadsheet (*.xlsx)',
           'Text CSV (*.csv)', 'HTML Document (Calc) (*.html)']
ROUTES = ['Save', 'Save As...', 'Export As...', 'Properties...', 'Exit']
TARGET = 'HTML Document (Calc) (*.html)'
PLAN = {'label': TARGET}
REPLY = {'model': 'test:model', 'done': True, 'done_reason': 'stop',
         'message': {'role': 'assistant', 'content': json.dumps(PLAN)}}


def observed(labels=FILTERS, **extra):
    return {'task': 'export', 'labels': labels, **extra}


class ExportPolicyTest(unittest.TestCase):
    def test_observation_accepts_only_distinct_bounded_visible_labels(self):
        self.assertEqual(set(STAGES), {'filter', 'route'})
        valid = (
            observed(),
            observed(ROUTES),
            observed(FILTERS, stage='filter'),
            observed(ROUTES, stage='route'),
            observed(['Only (*.x)']),
            observed(['B.* / C (x)', 'A (*.a)']),
            observed(['x' * MAX_LABEL_LENGTH]),
            observed([f'Label {i}' for i in range(MAX_LABELS)]),
        )
        for item in valid:
            with self.subTest(item=item):
                self.assertEqual(export_request(json.dumps(item)), item)
        self.assertIn('–', export_request(json.dumps(observed()))['labels'][1])
        invalid = (
            '{',
            '[]',
            '{"task":"export","task":"export","labels":["A"]}',
            json.dumps({'task': 'rename', 'labels': FILTERS}),
            json.dumps({'task': 'export'}),
            json.dumps({'task': 'export', 'labels': FILTERS, 'path': '/x'}),
            json.dumps({'task': 'export', 'labels': FILTERS, 'stage': 'menu'}),
            json.dumps({'task': 'export', 'labels': FILTERS, 'stage': None}),
            json.dumps({'task': 'export', 'labels': TARGET}),
            json.dumps({'task': 'export', 'labels': []}),
            json.dumps({'task': 'export', 'labels': [f'Label {i}' for i in range(MAX_LABELS + 1)]}),
            json.dumps({'task': 'export', 'labels': ['A (*.a)', 'A (*.a)']}),
            json.dumps({'task': 'export', 'labels': [1]}),
            json.dumps({'task': 'export', 'labels': [True]}),
            json.dumps({'task': 'export', 'labels': [None]}),
            json.dumps({'task': 'export', 'labels': ['']}),
            json.dumps({'task': 'export', 'labels': [' ']}),
            json.dumps({'task': 'export', 'labels': [' ' + TARGET]}),
            json.dumps({'task': 'export', 'labels': [TARGET + ' ']}),
            json.dumps({'task': 'export', 'labels': ['HTML\nDocument (Calc)']}),
            json.dumps({'task': 'export', 'labels': ['HTML\tDocument (Calc)']}),
            json.dumps({'task': 'export', 'labels': ['x' * (MAX_LABEL_LENGTH + 1)]}),
        )
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(RejectedChoice):
                export_request(raw)

    def test_plan_is_one_exact_observed_label_and_never_corrected(self):
        for label in (*FILTERS, *ROUTES):
            labels = ROUTES if label in ROUTES else FILTERS
            with self.subTest(label=label):
                self.assertEqual(export_plan(json.dumps({'label': label}), labels),
                                 {'label': label})
        invalid = (
            ('{', FILTERS),
            ('[]', FILTERS),
            ('{"label":%s,"label":%s}' % (json.dumps(TARGET), json.dumps(TARGET)), FILTERS),
            (json.dumps({}), FILTERS),
            (json.dumps({'choice': TARGET}), FILTERS),
            (json.dumps({'label': TARGET, 'action': 'click'}), FILTERS),
            (json.dumps({'label': 'HTML'}), FILTERS),
            (json.dumps({'label': 'HTML Document (Calc)'}), FILTERS),
            (json.dumps({'label': TARGET.lower()}), FILTERS),
            (json.dumps({'label': TARGET + ' '}), FILTERS),
            (json.dumps({'label': 'HTML (StarCalc)'}), FILTERS),
            (json.dumps({'label': 'Export As...'}), FILTERS),
            (json.dumps({'label': 'Save'}), FILTERS),
            (json.dumps({'label': 'stop'}), FILTERS),
            (json.dumps({'label': None}), FILTERS),
            (json.dumps({'label': 1}), FILTERS),
            (json.dumps({'label': [TARGET]}), FILTERS),
            (json.dumps({'label': {'text': TARGET}}), FILTERS),
        )
        for raw, labels in invalid:
            with self.subTest(raw=raw), self.assertRaises(RejectedChoice):
                export_plan(raw, labels)
        # A valid choice that is not HTML is returned unchanged; only the scorer judges it.
        wrong = {'label': 'ODF Spreadsheet (*.ods)'}
        self.assertEqual(export_plan(json.dumps(wrong), FILTERS), wrong)
        # The observed list passed for plan validation is held to the same bounds.
        for labels in ([], ['A', 'A'], [1], TARGET, ['A\nB'], ['x' * (MAX_LABEL_LENGTH + 1)],
                       [f'Label {i}' for i in range(MAX_LABELS + 1)]):
            with self.subTest(labels=labels), self.assertRaises(RejectedChoice):
                export_plan(json.dumps(PLAN), labels)

    def test_model_sees_only_observed_labels_and_its_plan_is_not_corrected(self):
        with patch('labwc_export_policy._post', return_value=REPLY) as post:
            self.assertEqual(model_export_plan('test:model', observed()), PLAN)
        post.assert_called_once()
        path, body = post.call_args.args
        self.assertEqual(path, '/api/chat')
        self.assertEqual(post.call_args.kwargs, {})
        self.assertEqual(body['model'], 'test:model')
        self.assertFalse(body['stream'])
        self.assertEqual(body['keep_alive'], '1m')
        self.assertNotIn('think', body)
        self.assertEqual(body['options'], {'num_ctx': 2048, 'num_thread': 3,
                                           'temperature': 0, 'num_predict': 64})
        self.assertEqual(body['format'], {
            'type': 'object',
            'properties': {'label': {'type': 'string', 'enum': FILTERS}},
            'required': ['label'],
            'additionalProperties': False,
        })
        system, user = body['messages']
        self.assertEqual((system['role'], user['role']), ('system', 'user'))
        self.assertEqual(set(system), {'role', 'content'})
        self.assertEqual(set(user), {'role', 'content'})
        self.assertIn(TASK, user['content'])
        self.assertIn(json.dumps(FILTERS, ensure_ascii=False), user['content'])
        self.assertIn('HTML', system['content'])
        self.assertIn('file-type filter', system['content'])
        self.assertIn('never invent', system['content'])
        # No label other than the observed ones may enter the model payload.
        prompt = system['content'] + user['content']
        for unobserved in ('HTML (StarCalc)', 'HTML Document (Calc) (*.html;*.htm)',
                           'Export As...', 'Save As...', 'PDF', 'Excel 97'):
            self.assertNotIn(unobserved, prompt)
        wrong = {'label': 'ODF Spreadsheet (*.ods)'}
        reply = dict(REPLY, message={'role': 'assistant', 'content': json.dumps(wrong)})
        with patch('labwc_export_policy._post', return_value=reply) as post:
            self.assertEqual(model_export_plan('test:model', observed()), wrong)
        post.assert_called_once()

    def test_model_action_space_follows_the_observed_labels(self):
        lists = (FILTERS, ROUTES, ['Only (*.x)'], ['Excel 2010–365 Spreadsheet (*.xlsx)'],
                 [f'Label {i}' for i in range(MAX_LABELS)])
        for labels in lists:
            chosen = labels[-1]
            stage = 'route' if labels is ROUTES else 'filter'
            reply = dict(REPLY, message={'role': 'assistant',
                                          'content': json.dumps({'label': chosen})})
            with self.subTest(labels=labels), patch('labwc_export_policy._post',
                                                     return_value=reply) as post:
                self.assertEqual(model_export_plan('test:model', observed(labels, stage=stage)),
                                 {'label': chosen})
            body = post.call_args.args[1]
            self.assertEqual(body['format']['properties']['label']['enum'], labels)
            self.assertIn(json.dumps(labels, ensure_ascii=False), body['messages'][1]['content'])
        # Missing HTML among the observed labels is still a valid observation; no label is invented.
        labels = ['Alpha (*.a)', 'Beta (*.b)']
        reply = dict(REPLY, message={'role': 'assistant',
                                      'content': json.dumps({'label': 'Beta (*.b)'})})
        with patch('labwc_export_policy._post', return_value=reply) as post:
            self.assertEqual(model_export_plan('test:model', observed(labels)),
                             {'label': 'Beta (*.b)'})
        payload = json.dumps(post.call_args.args[1], ensure_ascii=False)
        for invented in ('HTML Document', '*.html', 'HTML (StarCalc)', 'Export As', 'Save As'):
            self.assertNotIn(invented, payload)

    def test_stage_only_switches_the_route_or_filter_guidance(self):
        reply = dict(REPLY, message={'role': 'assistant',
                                      'content': json.dumps({'label': ROUTES[2]})})
        with patch('labwc_export_policy._post', return_value=reply) as post:
            self.assertEqual(model_export_plan('test:model', observed(ROUTES, stage='route')),
                             {'label': 'Export As...'})
        route = post.call_args.args[1]
        self.assertEqual(route['format']['properties']['label']['enum'], ROUTES)
        self.assertIn('menu action', route['messages'][0]['content'])
        self.assertIn('export action', route['messages'][0]['content'])
        self.assertIn('Observed menu actions', route['messages'][1]['content'])
        self.assertNotIn('HTML Document', json.dumps(route, ensure_ascii=False))
        self.assertNotIn('*.html', json.dumps(route, ensure_ascii=False))
        # The stage switches the guidance only; it never expands the observed label set.
        with patch('labwc_export_policy._post', return_value=REPLY) as post:
            with self.assertRaises(RejectedChoice):
                model_export_plan('test:model', observed(ROUTES, stage='route'))
            post.assert_called_once()
        with patch('labwc_export_policy._post', return_value=REPLY) as post:
            model_export_plan('test:model', observed())
        implicit = post.call_args.args[1]
        with patch('labwc_export_policy._post', return_value=REPLY) as post:
            model_export_plan('test:model', observed(FILTERS, stage='filter'))
        explicit = post.call_args.args[1]
        self.assertEqual(implicit, explicit)
        self.assertNotEqual(route['messages'], implicit['messages'])
        self.assertIn('file-type filter', implicit['messages'][0]['content'])
        self.assertIn('Observed file-type filters', implicit['messages'][1]['content'])

    def test_bad_replies_are_rejected_without_repair_or_retry(self):
        duplicate = '{"label":%s,"label":%s}' % (json.dumps(TARGET), json.dumps(TARGET))
        failures = (
            dict(REPLY, done_reason='length'),
            dict(REPLY, done=False),
            dict(REPLY, model='other:model'),
            {'model': 'test:model', 'done': True, 'done_reason': 'stop'},
            dict(REPLY, message={'role': 'user', 'content': json.dumps(PLAN)}),
            dict(REPLY, message={'role': 'assistant', 'content': json.dumps(PLAN),
                                 'tool_calls': [{}]}),
            dict(REPLY, message={'role': 'assistant', 'content': None}),
            dict(REPLY, message={'role': 'assistant', 'content': ' ' * 300}),
            dict(REPLY, message={'role': 'assistant', 'content': '{'}),
            dict(REPLY, message={'role': 'assistant', 'content': '[]'}),
            dict(REPLY, message={'role': 'assistant', 'content': duplicate}),
            dict(REPLY, message={'role': 'assistant',
                                 'content': json.dumps({'label': 'HTML'})}),
            dict(REPLY, message={'role': 'assistant',
                                 'content': json.dumps({'label': 'HTML Document (Calc)'})}),
            dict(REPLY, message={'role': 'assistant',
                                 'content': json.dumps({'label': 'Export As...'})}),
            dict(REPLY, message={'role': 'assistant', 'content': json.dumps({'label': 'stop'})}),
            dict(REPLY, message={'role': 'assistant',
                                 'content': json.dumps({'choice': TARGET})}),
            dict(REPLY, message={'role': 'assistant',
                                 'content': json.dumps({'label': TARGET, 'extra': 1})}),
            dict(REPLY, message={'role': 'assistant',
                                 'content': json.dumps({'label': [TARGET]})}),
            dict(REPLY, message={'role': 'assistant',
                                 'content': json.dumps({'label': TARGET.upper()})}),
        )
        for reply in failures:
            with self.subTest(reply=reply), patch('labwc_export_policy._post',
                                                   return_value=reply) as post:
                with self.assertRaises(RejectedChoice):
                    model_export_plan('test:model', observed())
                post.assert_called_once()

    def test_invalid_observation_is_rejected_before_any_model_request(self):
        observations = (
            {'task': 'export', 'labels': []},
            {'task': 'export', 'labels': ['A', 'A']},
            {'task': 'export', 'labels': ['A'], 'stage': 'menu'},
            {'task': 'export', 'labels': FILTERS, 'stage': None},
            {'task': 'export', 'labels': FILTERS, 'path': '/x'},
            {'task': 'rename', 'labels': FILTERS},
            {'task': 'export', 'labels': ['x' * (MAX_LABEL_LENGTH + 1)]},
            {'task': 'export', 'labels': [f'Label {i}' for i in range(MAX_LABELS + 1)]},
            {'task': 'export', 'labels': ['A\nB']},
            {'task': 'export', 'labels': TARGET},
        )
        with patch('labwc_export_policy._post') as post:
            for observation in observations:
                with self.subTest(observation=observation), self.assertRaises(RejectedChoice):
                    model_export_plan('test:model', observation)
            post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
