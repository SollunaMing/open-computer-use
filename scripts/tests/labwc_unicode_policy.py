"""Bound the Chinese input diagnostic to a synthetic Calc label."""

import json

from labwc_local_choice import RejectedChoice, _decode, _post


LABELS = ('\u53d1\u7968', '\u8ba2\u5355')


def unicode_request(raw):
    value = _decode(raw)
    if value != {'task': 'unicode', 'labels': list(LABELS)}:
        raise RejectedChoice('expected the two synthetic Chinese labels')
    return value


def unicode_plan(raw):
    value = _decode(raw)
    if set(value) != {'label'} or value['label'] not in LABELS:
        raise RejectedChoice('expected one exact Chinese label')
    return value


def model_unicode_plan(model, observation):
    labels = unicode_request(json.dumps(observation))['labels']
    schema = {'type': 'object', 'properties': {'label': {'type': 'string', 'enum': labels}},
              'required': ['label'], 'additionalProperties': False}
    reply = _post('/api/chat', {
        'model': model, 'stream': False, 'keep_alive': '1m', 'format': schema,
        'messages': [
            {'role': 'system', 'content': 'Choose exactly one of the synthetic label options. Return only JSON.'},
            {'role': 'user', 'content': '\u4e3a\u8d2d\u4e70\u8bb0\u5f55\u9009\u62e9\u4e2d\u6587\u6807\u7b7e\uff0c\u4e0d\u662f\u53d1\u7968\u3002' +
             json.dumps(labels, ensure_ascii=False)},
        ],
        'options': {'num_ctx': 2048, 'num_thread': 3, 'temperature': 0, 'num_predict': 64},
    })
    message = reply.get('message')
    if (reply.get('model') != model or reply.get('done') is not True or reply.get('done_reason') != 'stop'
            or not isinstance(message, dict) or message.get('role') != 'assistant' or message.get('tool_calls')
            or type(message.get('content')) is not str or len(message['content']) > 256):
        raise RejectedChoice('incomplete Chinese label model response')
    return unicode_plan(message['content'])
