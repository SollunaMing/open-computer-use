"""Bounded model plan for the invoice total; no workbook or amounts on the wire."""

import json

from labwc_local_choice import RejectedChoice, _decode, _post


def invoice_request(raw):
    request = _decode(raw)
    if (request != {'task': 'invoice', 'headers': ['Order', 'Amount'], 'data_rows': 4}
            or type(request.get('data_rows')) is not int):
        raise RejectedChoice('unexpected invoice observation')
    return request


def invoice_plan(raw):
    plan = _decode(raw)
    if set(plan) != {'first_row', 'last_row'}:
        raise RejectedChoice('unexpected invoice plan fields')
    first, last = plan['first_row'], plan['last_row']
    if type(first) is not int or type(last) is not int or not 2 <= first <= last <= 5:
        raise RejectedChoice('invoice range outside the pasted table')
    return plan


def model_invoice_plan(model, observation):
    seen = invoice_request(json.dumps(observation))
    rows = list(range(2, seen['data_rows'] + 2))
    res = _post('/api/chat', {
        'model': model, 'stream': False, 'keep_alive': '1m',
        'format': {'type': 'object', 'properties': {
            name: {'type': 'integer', 'enum': rows} for name in ('first_row', 'last_row')
        }, 'required': ['first_row', 'last_row'], 'additionalProperties': False},
        'messages': [
            {'role': 'system', 'content': 'Choose the inclusive first and last data row for the sum. Exclude the header.'},
            {'role': 'user', 'content': f'Append a Total row with the sum in column B. Row 1 contains {seen["headers"][0]} and {seen["headers"][1]}. The pasted table has data in rows {", ".join(map(str, rows))}. Which first and last row should the formula include?'},
        ],
        'options': {'num_ctx': 1024, 'num_thread': 3, 'temperature': 0, 'num_predict': 60},
    })
    msg = res.get('message')
    if (res.get('model') != model or res.get('done') is not True or res.get('done_reason') != 'stop'
            or not isinstance(msg, dict) or msg.get('role') != 'assistant' or msg.get('tool_calls')
            or not isinstance(msg.get('content'), str) or len(msg['content']) > 128):
        raise RejectedChoice('incomplete invoice model response')
    return invoice_plan(msg['content'])


def invoice_total_keys(plan):
    plan = invoice_plan(json.dumps(plan))
    named = {'=': 'equal', '+': 'Shift+plus'}
    formula = '=' + '+'.join(f'b{row}' for row in range(plan['first_row'], plan['last_row'] + 1))
    return ('Ctrl+Home', *('Down',) * 5, 'Shift+t', 'o', 't', 'a', 'l', 'Return',
            'Up', 'Right', *(named.get(c, c) for c in formula), 'Return')
