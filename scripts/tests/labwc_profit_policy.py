"""Bounded model plan for the isolated public Calc profit fixture."""

import csv
import io
from itertools import product
import re
import subprocess

from labwc_local_choice import RejectedChoice, _decode, _post


HEADERS = ('Week', 'Sales', 'COGS')
INSTRUCTION = 'Add Profit in column D. For each week calculate Sales minus COGS. Save orders.xlsx.'
FORMULAS = tuple(f'={left}2{op}{right}2' for left in 'BC' for op in '+-' for right in 'BC')
PLAN_SCHEMA = {
    'type': 'object',
    'properties': {
        'header': {'type': 'string', 'pattern': '^[A-Za-z]{1,16}$'},
        'formula': {'type': 'string', 'enum': list(FORMULAS)},
        'last_row': {'type': 'integer', 'enum': [2, 3, 4, 5]},
    },
    'required': ['header', 'formula', 'last_row'],
    'additionalProperties': False,
}


def profit_request(data):
    value = _decode(data)
    if (set(value) != {'task', 'headers'} or value['task'] != 'profit'
            or not isinstance(value['headers'], list) or tuple(value['headers']) != HEADERS):
        raise RejectedChoice('unexpected profit sheet headers')
    return value['headers']


def profit_plan(data):
    value = _decode(data)
    if set(value) != {'header', 'formula', 'last_row'}:
        raise RejectedChoice('unexpected profit plan fields')
    header, formula, end = (value[name] for name in ('header', 'formula', 'last_row'))
    if (type(header) is not str or not re.fullmatch(r'[A-Za-z]{1,16}', header)
            or type(formula) is not str or formula not in FORMULAS
            or type(end) is not int or not 2 <= end <= 5):
        raise RejectedChoice('profit plan exceeds the isolated edit scope')
    return value


def model_profit_plan(model, headers):
    if tuple(headers) != HEADERS:
        raise RejectedChoice('unexpected profit sheet headers')
    reply = _post('/api/chat', {
        'model': model, 'stream': False, 'keep_alive': '1m', 'format': PLAN_SCHEMA,
        'messages': [
            {'role': 'system', 'content': 'Plan a spreadsheet edit. In JSON, header is the requested text for D1, formula is the calculation for D2, and last_row is the final row to fill, inclusive. The header must be the display label from the task, not a column letter.'},
            {'role': 'user', 'content': f'{INSTRUCTION}\nColumns: A={headers[0]}, B={headers[1]}, C={headers[2]}.\nData rows: 2, 3, 4, 5.'},
        ],
        'options': {'num_ctx': 1024, 'num_thread': 3, 'temperature': 0, 'num_predict': 96},
    })
    message = reply.get('message')
    if (reply.get('model') != model or reply.get('done') is not True or reply.get('done_reason') != 'stop'
            or not isinstance(message, dict) or message.get('role') != 'assistant' or message.get('tool_calls')
            or not isinstance(message.get('content'), str) or len(message['content']) > 256):
        raise RejectedChoice('incomplete profit model response')
    return profit_plan(message['content'])


def sheet_headers(tsv, width, height, *, status=None):
    counts = {label: {'exact': 0, 'low_confidence': 0, 'invalid_bounds': 0, 'accepted': 0} for label in HEADERS}
    matches = {label: [] for label in HEADERS}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        label = row['text']
        if row['level'] != '5' or label not in HEADERS:
            continue
        counts[label]['exact'] += 1
        x, y, w, h = (int(row[key]) for key in ('left', 'top', 'width', 'height'))
        if min(w, h) < 1 or x < 0 or y < 0 or x+w > width or y+h > height:
            counts[label]['invalid_bounds'] += 1
            continue
        confident = 70 <= float(row['conf']) <= 100
        if not confident:
            counts[label]['low_confidence'] += 1
        else:
            counts[label]['accepted'] += 1
        if len(matches[label]) < 16:
            matches[label].append((x, x+w, y, y+h, confident))
    if status is not None:
        status.update(counts)
    if any(not 1 <= counts[label]['exact'] <= 16 or counts[label]['invalid_bounds']
           for label in HEADERS):
        raise RejectedChoice('missing or ambiguous profit sheet header')
    selected = None
    for week, sales, cogs in product(*(matches[label] for label in HEADERS)):
        if (not week[1] <= sales[0] or not sales[1] <= cogs[0]
                or max(week[2], sales[2], cogs[2]) >= min(week[3], sales[3], cogs[3])):
            continue
        # Low-confidence words on the same row can still make it ambiguous.
        if selected is not None:
            raise RejectedChoice('ambiguous profit header row')
        selected = week, sales, cogs
    if selected is None or not all(word[4] for word in selected):
        raise RejectedChoice('expected a confident profit header row')
    return list(HEADERS)


def observe_headers(png, ocr_root, *, diagnostics=None):
    from PIL import Image, ImageOps
    from labwc_copies_fixture import ocr_process

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        w, h = image.size
        if not 0 < w*h <= 2 * 1024 * 1024:
            raise RejectedChoice('unexpected Calc screenshot size')
        scaled = image.convert('RGB').resize((3*w, 3*h))
    cmd, env = ocr_process(ocr_root)
    for variant, mode in (('sparse', '11'), ('contrast', '3')):
        frame = scaled if mode == '11' else ImageOps.autocontrast(scaled.convert('L'))
        stream = io.BytesIO()
        frame.save(stream, format='PNG')
        result = subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', mode, 'tsv'],
                                input=stream.getvalue(), capture_output=True, env=env, check=True, timeout=10)
        counts = {}
        try:
            return sheet_headers(result.stdout.decode(), 3*w, 3*h, status=counts)
        except RejectedChoice:
            if mode == '3':
                raise
        finally:
            if diagnostics is not None:
                diagnostics.append({'variant': variant, 'labels': counts})


def profit_keys(plan):
    # Validate again before translating the typed plan into window-local input.
    import json

    plan = profit_plan(json.dumps(plan))
    named = {'=': 'equal', '+': 'Shift+plus', '-': 'minus'}

    def keys(text):
        return tuple(named.get(ch, 'Shift+' + ch.lower() if ch.isupper() else ch) for ch in text)

    fill = () if plan['last_row'] == 2 else ('Up',) + ('Shift+Down',) * (plan['last_row']-2) + ('Ctrl+d',)
    return ('Ctrl+Home', 'Right', 'Right', 'Right', *keys(plan['header']), 'Return',
            *keys(plan['formula'].lower()), 'Return', *fill, 'Ctrl+s')
