"""Bound a model decision to the two verified Chromium add-menu actions."""

import json

from labwc_local_choice import RejectedChoice, _decode, _post


ACTIONS = ('Add new bookmark', 'Add new folder')
TASKS = {
    'bookmark': 'Save the current page as a bookmark on the bookmarks bar.',
    'folder': 'Create an empty folder named Favorites directly on the bookmarks bar.',
}


def bookmark_request(raw):
    item = _decode(raw)
    if (set(item) != {'task', 'labels'} or type(item['task']) is not str
            or item['task'] not in TASKS or type(item['labels']) is not list
            or tuple(item['labels']) != ACTIONS):
        raise RejectedChoice('expected the two observed Chromium add actions')
    return item


def bookmark_plan(raw, labels):
    plan = _decode(raw)
    if set(plan) != {'label'} or type(plan['label']) is not str or plan['label'] not in labels:
        raise RejectedChoice('bookmark plan must choose one exact observed action')
    return plan


def model_bookmark_plan(model, observation):
    request = bookmark_request(json.dumps(observation))
    labels = request['labels']
    schema = {'type': 'object', 'properties': {'label': {'type': 'string', 'enum': labels}},
              'required': ['label'], 'additionalProperties': False}
    reply = _post('/api/chat', {
        'model': model, 'stream': False, 'keep_alive': '1m', 'format': schema,
        'messages': [
            {'role': 'system', 'content': 'Choose the menu action for the task. Return only JSON with one exact observed label.'},
            {'role': 'user', 'content': f"{TASKS[request['task']]}\nObserved actions: {json.dumps(labels)}"},
        ],
        'options': {'num_ctx': 2048, 'num_thread': 3, 'temperature': 0, 'num_predict': 64},
    })
    msg = reply.get('message')
    if (reply.get('model') != model or reply.get('done') is not True or reply.get('done_reason') != 'stop'
            or not isinstance(msg, dict) or msg.get('role') != 'assistant' or msg.get('tool_calls')
            or type(msg.get('content')) is not str or len(msg['content']) > 256):
        raise RejectedChoice('incomplete bookmark model response')
    return bookmark_plan(msg['content'], labels)
