"""Bounded visual input and model plan for the frozen Calc totals task."""

import csv
import io
from itertools import product
import json
import subprocess

from labwc_local_choice import RejectedChoice, _decode, _post


LABELS = ('Week', 'Revenue', 'Total Expenses')
FIELDS = ('revenue', 'expenses')


def totals_request(data):
    req = _decode(data)
    if set(req) != {'task', 'headers'} or req['task'] != 'totals':
        raise RejectedChoice('unexpected totals request')
    headers = req['headers']
    if (type(headers) is not list or len(headers) != len(LABELS)
            or any(type(label) is not str for label in headers)
            or headers[0] != LABELS[0] or set(headers) != set(LABELS)):
        raise RejectedChoice('unexpected totals source columns')
    return headers


def _integer(value, lower, upper):
    return type(value) is int and lower <= value <= upper


def totals_plan(data):
    plan = _decode(data)
    if set(plan) != {'revenue', 'expenses', 'first_row', 'last_row'}:
        raise RejectedChoice('unexpected totals plan fields')
    if (any(plan[field] not in ('B', 'C') for field in FIELDS)
            or not _integer(plan['first_row'], 2, 5) or not _integer(plan['last_row'], plan['first_row'], 5)):
        raise RejectedChoice('totals plan exceeds the isolated edit scope')
    return plan


def model_totals_plan(model, headers):
    headers = totals_request(json.dumps({'task': 'totals', 'headers': headers}))
    schema = {'type': 'object', 'properties': {
        **{key: {'type': 'string', 'enum': ['B', 'C']} for key in FIELDS},
        **{key: {'type': 'integer', 'enum': [2, 3, 4, 5]} for key in ('first_row', 'last_row')},
    }, 'required': ['revenue', 'expenses', 'first_row', 'last_row'], 'additionalProperties': False}
    res = _post('/api/chat', {
        'model': model, 'stream': False, 'keep_alive': '1m', 'format': schema,
        'messages': [
            {'role': 'system', 'content': 'Plan a spreadsheet summary. In JSON, revenue and expenses are source column letters, not amounts. first_row and last_row are the inclusive data row numbers, excluding the header.'},
            {'role': 'user', 'content': f'Keep Sheet1. On a new Sheet2 put Total Revenue and Total Expenses in A1:B1, then the respective sums in A2:B2. Save orders.xlsx. Observed source headers: A={headers[0]}, B={headers[1]}, C={headers[2]}. Data occupies rows 2, 3, 4, and 5.'},
        ],
        'options': {'num_ctx': 1024, 'num_thread': 3, 'temperature': 0, 'num_predict': 96},
    })
    msg = res.get('message')
    if (res.get('model') != model or res.get('done') is not True or res.get('done_reason') != 'stop'
            or not isinstance(msg, dict) or msg.get('role') != 'assistant' or msg.get('tool_calls')
            or not isinstance(msg.get('content'), str) or len(msg['content']) > 256):
        raise RejectedChoice('incomplete totals model response')
    return totals_plan(msg['content'])


def _same_row(boxes):
    return max(b[2] for b in boxes) < min(b[3] for b in boxes)


def totals_headers(tsv, width, height, *, status=None):
    found = {word: [] for word in ('Week', 'Revenue', 'Total', 'Expenses')}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        word = row['text']
        if row['level'] != '5' or word not in found:
            continue
        x, y, w, h = (int(row[k]) for k in ('left', 'top', 'width', 'height'))
        if not (0 <= x < x+w <= width and 0 <= y < y+h <= height) or len(found[word]) >= 16:
            raise RejectedChoice('invalid totals header geometry')
        found[word].append((x, x+w, y, y+h, 70 <= float(row['conf']) <= 100))
    if status is not None:
        status.update({word: len(boxes) for word, boxes in found.items()})
    possible = []
    for week, rev, total, exp in product(*(found[word] for word in found)):
        if (not _same_row((week, rev, total, exp)) or not 0 <= exp[0]-total[1] <= 2*(total[3]-total[2])):
            continue
        if week[1] <= rev[0] and rev[1] <= total[0]:
            order = list(LABELS)
        elif week[1] <= total[0] and exp[1] <= rev[0]:
            order = [LABELS[0], LABELS[2], LABELS[1]]
        else:
            continue
        possible.append((order, all(box[4] for box in (week, rev, total, exp))))
        if len(possible) > 1:
            raise RejectedChoice('ambiguous totals header row')
    if len(possible) != 1 or not possible[0][1]:
        raise RejectedChoice('no confident totals header row')
    return possible[0][0]


def observe_totals_headers(png, ocr_root, diagnostics):
    from PIL import Image, ImageOps
    from labwc_copies_fixture import ocr_process

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        w, h = image.size
        if not 0 < w*h <= 2 * 1024 * 1024:
            raise RejectedChoice('unexpected Calc screenshot size')
        scaled = image.convert('RGB').resize((3*w, 3*h))
    cmd, env = ocr_process(ocr_root)
    for variant, frame in (('sparse', scaled), ('contrast', ImageOps.autocontrast(scaled.convert('L')))):
        stream = io.BytesIO()
        frame.save(stream, format='PNG')
        response = subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', '11', 'tsv'],
                                  input=stream.getvalue(), capture_output=True, env=env, check=True, timeout=10)
        counts = {}
        try:
            return totals_headers(response.stdout.decode(), *frame.size, status=counts)
        except RejectedChoice:
            if variant == 'contrast':
                raise
        finally:
            diagnostics.append({'variant': variant, 'labels': counts})


def totals_keys(plan):
    plan = totals_plan(json.dumps(plan))
    named = {' ': 'Space', '=': 'equal', '.': 'period', '+': 'Shift+plus'}

    def keys(text):
        return tuple(named.get(ch, 'Shift+' + ch.lower() if ch.isupper() else ch) for ch in text)

    def sum_range(col):
        # Addition of four local references avoids Calc's function-name completion popup.
        return '=' + '+'.join(f'sheet1.{col.lower()}{row}' for row in range(plan['first_row'], plan['last_row']+1))

    return ('Ctrl+Home', *keys('Total Revenue'), 'Return', *keys(sum_range(plan['revenue'])), 'Return',
            'Ctrl+Home', 'Right', *keys('Total Expenses'), 'Return', *keys(sum_range(plan['expenses'])),
            'Return', 'Ctrl+s')
