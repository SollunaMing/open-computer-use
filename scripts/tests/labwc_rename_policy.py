"""Bound the public rename task to the observed entries and a single digit edit."""

import json
import re

from labwc_local_choice import RejectedChoice, _decode, _post

SOURCE = 'todo_list_Jan_1'
NEIGHBOR = 'keep.txt'
VISIBLE = (SOURCE, NEIGHBOR)
TARGETS = tuple(f'todo_list_Jan_{digit}' for digit in '023456789')


def rename_request(raw):
    item = _decode(raw)
    if (set(item) != {'task', 'entries'} or item['task'] != 'rename'
            or type(item['entries']) is not list or len(item['entries']) != 2
            or not all(isinstance(label, str) for label in item['entries'])
            or set(item['entries']) != set(VISIBLE)):
        raise RejectedChoice('unexpected rename observation')
    return item['entries']


def rename_plan(raw):
    plan = _decode(raw)
    if set(plan) != {'source', 'target'} or plan['source'] not in VISIBLE or plan['target'] not in TARGETS:
        raise RejectedChoice('rename plan outside the fixture scope')
    return plan


def is_fixture_name(value):
    return re.fullmatch(r'todo_list_Jan_[0-9]', value) is not None


def model_rename_plan(model, entries):
    entries = rename_request(json.dumps({'task': 'rename', 'entries': entries}))
    reply = _post('/api/chat', {
        'model': model, 'stream': False, 'keep_alive': '1m',
        'format': {'type': 'object', 'properties': {
            'source': {'type': 'string', 'enum': entries},
            'target': {'type': 'string', 'enum': list(TARGETS)},
        }, 'required': ['source', 'target'], 'additionalProperties': False},
        'messages': [
            {'role': 'system', 'content': 'Choose the exact visible source entry and requested new name.'},
            {'role': 'user', 'content': f'Rename todo_list_Jan_1 to todo_list_Jan_2 without changing its contents. Visible entries: {", ".join(entries)}.'},
        ],
        'options': {'num_ctx': 768, 'num_thread': 3, 'temperature': 0, 'num_predict': 72},
    })
    msg = reply.get('message')
    if (reply.get('model') != model or reply.get('done') is not True or reply.get('done_reason') != 'stop'
            or not isinstance(msg, dict) or msg.get('role') != 'assistant' or msg.get('tool_calls')
            or not isinstance(msg.get('content'), str) or len(msg['content']) > 128):
        raise RejectedChoice('incomplete rename model response')
    return rename_plan(msg['content'])
