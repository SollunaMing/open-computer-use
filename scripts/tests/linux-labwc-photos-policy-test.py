"""Offline checks for the bounded photos policy and fail-closed decision boundary."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_local_choice import RejectedChoice
from labwc_photos_policy import (ALLOWLIST, DIRECTORIES, FILES, MAX_ENTRIES, model_photos_plan,
                                 photos_plan, photos_request)


TOP = ['cover.jpg', 'trip', 'notes.jpg.txt', 'ignore.jpeg']
TRIP = ['first.jpg', 'day2']
LEAF = ['last.jpg']
FULL_FILES = ['cover.jpg', 'first.jpg', 'last.jpg', 'notes.jpg.txt', 'ignore.jpeg']
PLAN = {'copy': ['cover.jpg'], 'enter': ['trip']}
REPLY = {'model': 'test:model', 'done': True, 'done_reason': 'stop',
         'message': {'role': 'assistant', 'content': json.dumps(PLAN)}}


class PhotosPolicyTest(unittest.TestCase):
    def test_observation_accepts_only_distinct_allowlisted_names_up_to_five(self):
        self.assertEqual(set(ALLOWLIST), set(FILES) | set(DIRECTORIES))
        self.assertEqual(MAX_ENTRIES, 5)
        for entries in (TOP, TRIP, LEAF, FULL_FILES):
            with self.subTest(entries=entries):
                self.assertEqual(photos_request(json.dumps({'task': 'photos', 'entries': entries})),
                                 {'task': 'photos', 'entries': entries})
        invalid = (
            '{',
            '["trip"]',
            '{"task":"photos","task":"photos","entries":["trip"]}',
            json.dumps({'task': 'rename', 'entries': TOP}),
            json.dumps({'task': 'photos', 'entries': TOP, 'path': '/x'}),
            json.dumps({'task': 'photos'}),
            json.dumps({'task': 'photos', 'entries': 'cover.jpg'}),
            json.dumps({'task': 'photos', 'entries': []}),
            json.dumps({'task': 'photos', 'entries': list(ALLOWLIST)}),
            json.dumps({'task': 'photos', 'entries': [*FULL_FILES, 'trip']}),
            json.dumps({'task': 'photos', 'entries': ['trip', 'trip']}),
            json.dumps({'task': 'photos', 'entries': ['trip', 'other.jpg']}),
            json.dumps({'task': 'photos', 'entries': [1]}),
            json.dumps({'task': 'photos', 'entries': [True]}),
            json.dumps({'task': 'photos', 'entries': [None]}),
        )
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(RejectedChoice):
                photos_request(raw)

    def test_plan_allows_wrong_file_copies_but_not_directory_copies_or_file_enters(self):
        for entries, plan in (
            (FULL_FILES, {'copy': ['cover.jpg', 'first.jpg', 'last.jpg'], 'enter': []}),
            (FULL_FILES, {'copy': ['ignore.jpeg', 'notes.jpg.txt'], 'enter': []}),
            (TOP, {'copy': ['cover.jpg', 'ignore.jpeg', 'notes.jpg.txt'], 'enter': ['trip']}),
            (TOP, {'copy': [], 'enter': []}),
            (LEAF, {'copy': ['last.jpg'], 'enter': []}),
            (['trip', 'day2', 'cover.jpg'], {'copy': ['cover.jpg'], 'enter': ['trip', 'day2']}),
        ):
            with self.subTest(entries=entries, plan=plan):
                self.assertEqual(photos_plan(json.dumps(plan), entries), plan)
        invalid = (
            (TOP, {'copy': ['trip'], 'enter': []}),
            (TOP, {'copy': [], 'enter': ['cover.jpg']}),
            (TOP, {'copy': ['first.jpg'], 'enter': []}),
            (TOP, {'copy': [], 'enter': ['day2']}),
            (TOP, {'copy': ['cover.jpg', 'cover.jpg'], 'enter': []}),
            (TOP, {'copy': [], 'enter': ['trip', 'trip']}),
            (TOP, {'copy': ['cover.jpg'], 'enter': ['trip'], 'extra': []}),
            (TOP, {'copy': ['cover.jpg']}),
            (TOP, {'copy': 'cover.jpg', 'enter': []}),
            (TOP, {'copy': [None], 'enter': []}),
            (TOP, {'copy': [], 'enter': ['cover.jpg']}),
        )
        for entries, plan in invalid:
            with self.subTest(entries=entries, plan=plan), self.assertRaises(RejectedChoice):
                photos_plan(json.dumps(plan), entries)
        for raw in ('{', '[]', '{"copy":[],"copy":[],"enter":[]}'):
            with self.subTest(raw=raw), self.assertRaises(RejectedChoice):
                photos_plan(raw, TOP)
        for entries in (['trip', 'trip'], [], list(ALLOWLIST), ['other.jpg'], 'trip'):
            with self.subTest(entries=entries), self.assertRaises(RejectedChoice):
                photos_plan(json.dumps(PLAN), entries)

    def test_model_sees_only_observed_entries_and_its_plan_is_not_corrected(self):
        with patch('labwc_photos_policy._post', return_value=REPLY) as post:
            self.assertEqual(model_photos_plan('test:model', {'task': 'photos', 'entries': TOP}), PLAN)
        post.assert_called_once()
        path, body = post.call_args.args
        self.assertEqual(path, '/api/chat')
        self.assertEqual(body['model'], 'test:model')
        self.assertFalse(body['stream'])
        self.assertIs(body['think'], False)
        self.assertEqual(post.call_args.kwargs, {'timeout': 100})
        self.assertEqual(body['options']['temperature'], 0)
        self.assertEqual(body['options']['num_thread'], 12)
        self.assertIn('Recursively go through the folders', body['messages'][1]['content'])
        self.assertIn(', '.join(TOP), body['messages'][1]['content'])
        self.assertIn('current directory', body['messages'][1]['content'])
        self.assertIn('copy into cpjpg', body['messages'][0]['content'])
        self.assertIn('after its LAST dot', body['messages'][0]['content'])
        for unobserved in ('first.jpg', 'last.jpg', 'day2'):
            self.assertNotIn(unobserved, json.dumps(body))
        schema = body['format']
        self.assertEqual(schema['properties']['copy']['items']['enum'],
                         ['cover.jpg', 'notes.jpg.txt', 'ignore.jpeg'])
        self.assertEqual(schema['properties']['enter']['items']['enum'], ['trip'])
        self.assertEqual(schema['properties']['copy']['maxItems'], 3)
        self.assertEqual(schema['properties']['enter']['maxItems'], 1)
        self.assertIs(schema['properties']['copy']['uniqueItems'], True)
        self.assertIs(schema['properties']['enter']['uniqueItems'], True)
        self.assertEqual(schema['required'], ['copy', 'enter'])
        self.assertIs(schema['additionalProperties'], False)
        wrong = {'copy': ['ignore.jpeg', 'notes.jpg.txt'], 'enter': ['trip']}
        reply = dict(REPLY, message={'role': 'assistant', 'content': json.dumps(wrong)})
        with patch('labwc_photos_policy._post', return_value=reply):
            self.assertEqual(model_photos_plan('test:model', {'task': 'photos', 'entries': TOP}), wrong)

    def test_model_action_space_follows_the_observed_file_and_folder_split(self):
        for entries, files, directories in (
            (FULL_FILES, FULL_FILES, []),
            (TRIP, ['first.jpg'], ['day2']),
            (LEAF, ['last.jpg'], []),
        ):
            plan = {'copy': [], 'enter': []}
            reply = dict(REPLY, message={'role': 'assistant', 'content': json.dumps(plan)})
            with self.subTest(entries=entries), patch('labwc_photos_policy._post', return_value=reply) as post:
                self.assertEqual(model_photos_plan('test:model', {'task': 'photos', 'entries': entries}), plan)
            body = post.call_args.args[1]
            self.assertEqual(body['format']['properties']['copy']['items']['enum'], files)
            self.assertEqual(body['format']['properties']['enter']['items']['enum'], directories)
            self.assertIn(', '.join(entries), body['messages'][1]['content'])

    def test_bad_replies_are_rejected_without_repair_or_retry(self):
        failures = (
            dict(REPLY, done_reason='length'),
            dict(REPLY, done=False),
            dict(REPLY, model='other:model'),
            {'model': 'test:model', 'done': True, 'done_reason': 'stop'},
            dict(REPLY, message={'role': 'user', 'content': json.dumps(PLAN)}),
            dict(REPLY, message={'role': 'assistant', 'content': json.dumps(PLAN), 'tool_calls': [{}]}),
            dict(REPLY, message={'role': 'assistant', 'content': None}),
            dict(REPLY, message={'role': 'assistant', 'content': ' ' * 300}),
            dict(REPLY, message={'role': 'assistant', 'content': '{"copy":[],"copy":[],"enter":[]}'}),
            dict(REPLY, message={'role': 'assistant', 'content': json.dumps({'copy': ['trip'], 'enter': []})}),
            dict(REPLY, message={'role': 'assistant', 'content': json.dumps({'copy': [], 'enter': ['cover.jpg']})}),
            dict(REPLY, message={'role': 'assistant', 'content': json.dumps({'copy': ['first.jpg'], 'enter': []})}),
        )
        for reply in failures:
            with self.subTest(reply=reply), patch('labwc_photos_policy._post', return_value=reply) as post:
                with self.assertRaises(RejectedChoice):
                    model_photos_plan('test:model', {'task': 'photos', 'entries': TOP})
                post.assert_called_once()

    def test_invalid_observation_is_rejected_before_any_model_request(self):
        observations = (
            {'task': 'photos', 'entries': ['trip', 'trip']},
            {'task': 'photos', 'entries': ['other.jpg']},
            {'task': 'rename', 'entries': TOP},
            {'task': 'photos', 'entries': TOP, 'path': '/x'},
        )
        with patch('labwc_photos_policy._post') as post:
            for observation in observations:
                with self.subTest(observation=observation), self.assertRaises(RejectedChoice):
                    model_photos_plan('test:model', observation)
            post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
