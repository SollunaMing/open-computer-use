"""Bound the HTML export choice to the OCR-observed visible menu labels.

The fixture opens Calc's export dialog itself and sends only the labels it
actually read from the pinned screenshot.  The model chooses one exact
observed label; it never receives or returns a UI action outside that list.

Observation: {"task": "export", "labels": [...], "stage": "filter"|"route"}
  stage is optional and defaults to "filter"; it only selects the prompt wording.
Plan: {"label": "<one exact observed label>"}; "stop" is not a valid plan.
"""

import json

from labwc_local_choice import RejectedChoice, _decode, _post


TASK = (
    'Export the entire sheet as orders.html alongside orders.xlsx, without '
    'changing the source. Open the exported file in Chromium as the last page visited.'
)
STAGES = ('filter', 'route')
MAX_LABELS = 48
MAX_LABEL_LENGTH = 80


def _labels(labels):
    if (type(labels) is not list or not 1 <= len(labels) <= MAX_LABELS
            or not all(type(label) is str and 1 <= len(label) <= MAX_LABEL_LENGTH
                       and label == label.strip() and label.isprintable()
                       for label in labels)
            or len(set(labels)) != len(labels)):
        raise RejectedChoice('unexpected export labels')
    return list(labels)


def export_request(raw):
    """Validate an observation of visible labels; optional stage is filter or route."""
    item = _decode(raw)
    if (not {'task', 'labels'} <= set(item) or not set(item) <= {'task', 'labels', 'stage'}
            or item['task'] != 'export'):
        raise RejectedChoice('unexpected export observation')
    stage = item.get('stage', 'filter')
    if stage not in STAGES:
        raise RejectedChoice('unexpected export stage')
    seen = {'task': 'export', 'labels': _labels(item['labels'])}
    if 'stage' in item:
        seen['stage'] = stage
    return seen


def export_plan(raw, labels):
    """Accept only one exact label from the observed list; never repair it."""
    observed = _labels(labels)
    plan = _decode(raw)
    if set(plan) != {'label'}:
        raise RejectedChoice('unexpected export plan fields')
    if type(plan['label']) is not str or plan['label'] not in observed:
        raise RejectedChoice('export plan outside the observed labels')
    return plan


def _messages(stage, labels):
    observed = json.dumps(labels, ensure_ascii=False)
    if stage == 'route':
        return [
            {'role': 'system', 'content':
                'Choose the observed menu action that exports the current sheet as an HTML '
                'file. Return only {"label": "<exact observed label>"}. Copy one observed '
                'label exactly; never invent, shorten or reword a label. Choose the export '
                'action, not a save or print action.'},
            {'role': 'user', 'content':
                f'{TASK}\nObserved menu actions (choose exactly one): {observed}\n'
                'Which observed action exports the sheet as HTML?'},
        ]
    return [
        {'role': 'system', 'content':
            'Choose the observed file-type filter that exports the current sheet as an HTML '
            'file. Return only {"label": "<exact observed label>"}. Copy one observed label '
            'exactly; never invent, shorten or reword a label. Choose the HTML format, not '
            'another format.'},
        {'role': 'user', 'content':
            f'{TASK}\nObserved file-type filters (choose exactly one): {observed}\n'
            'Which observed filter exports the sheet as HTML?'},
    ]


def model_export_plan(model, observation):
    seen = export_request(json.dumps(observation))
    labels = seen['labels']
    schema = {'type': 'object', 'properties': {
        'label': {'type': 'string', 'enum': labels},
    }, 'required': ['label'], 'additionalProperties': False}
    reply = _post('/api/chat', {
        'model': model, 'stream': False, 'keep_alive': '1m', 'format': schema,
        'messages': _messages(seen.get('stage', 'filter'), labels),
        'options': {'num_ctx': 2048, 'num_thread': 3, 'temperature': 0, 'num_predict': 64},
    })
    msg = reply.get('message')
    if (reply.get('model') != model or reply.get('done') is not True or reply.get('done_reason') != 'stop'
            or not isinstance(msg, dict) or msg.get('role') != 'assistant' or msg.get('tool_calls')
            or not isinstance(msg.get('content'), str) or len(msg['content']) > 256):
        raise RejectedChoice('incomplete export model response')
    return export_plan(msg['content'], labels)
