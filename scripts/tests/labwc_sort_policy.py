"""Bound the sort model to two visually verified columns and two directions."""

import csv
import io
import json
import subprocess

from labwc_local_choice import RejectedChoice, _decode, _post


LABELS = ('Order', 'Amount')
DIRECTIONS = ('ascending', 'descending')


def sort_request(data):
    obj = _decode(data)
    labels = obj.get('headers')
    if (set(obj) != {'task', 'headers'} or obj['task'] != 'sort' or type(labels) is not list
            or len(labels) != 2 or not all(type(label) is str for label in labels)
            or set(labels) != set(LABELS)):
        raise RejectedChoice('unexpected sort observation')
    return labels


def sort_plan(data):
    obj = _decode(data)
    if set(obj) != {'column', 'direction'} or obj['column'] not in ('A', 'B') or obj['direction'] not in DIRECTIONS:
        raise RejectedChoice('invalid sort plan')
    return obj


def model_sort_plan(model, labels):
    labels = sort_request(json.dumps({'task': 'sort', 'headers': labels}))
    res = _post('/api/chat', {
        'model': model, 'stream': False, 'keep_alive': '1m',
        'format': {'type': 'object', 'properties': {
            'column': {'type': 'string', 'enum': ['A', 'B']},
            'direction': {'type': 'string', 'enum': list(DIRECTIONS)},
        }, 'required': ['column', 'direction'], 'additionalProperties': False},
        'messages': [
            {'role': 'system', 'content': 'Use the observed header to choose the source column letter and requested direction.'},
            {'role': 'user', 'content': f'Observed columns: A={labels[0]}, B={labels[1]}. Sort complete rows by Amount ascending, keeping the header. Save orders.xlsx.'},
        ],
        'options': {'num_ctx': 768, 'num_thread': 3, 'temperature': 0, 'num_predict': 60},
    })
    msg = res.get('message')
    if (res.get('model') != model or res.get('done') is not True or res.get('done_reason') != 'stop'
            or not isinstance(msg, dict) or msg.get('role') != 'assistant' or msg.get('tool_calls')
            or not isinstance(msg.get('content'), str) or len(msg['content']) > 128):
        raise RejectedChoice('incomplete sort model response')
    return sort_plan(msg['content'])


def sort_headers(tsv, width, height, status):
    boxes = {label: [] for label in LABELS}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        word = row['text']
        if row['level'] != '5' or word not in boxes:
            continue
        x, y, w, h = (int(row[k]) for k in ('left', 'top', 'width', 'height'))
        if not (0 <= x < x+w <= width and 0 <= y < y+h <= height) or len(boxes[word]) >= 16:
            raise RejectedChoice('invalid sort header geometry')
        boxes[word].append((x, x+w, y, y+h, 70 <= float(row['conf']) <= 100))
    status.update({label: len(boxes[label]) for label in LABELS})
    found = []
    for a in boxes['Order']:
        for b in boxes['Amount']:
            if max(a[2], b[2]) >= min(a[3], b[3]):
                continue
            if a[1] <= b[0]:
                found.append((list(LABELS), a[4] and b[4]))
            elif b[1] <= a[0]:
                found.append((list(reversed(LABELS)), a[4] and b[4]))
    if len(found) != 1 or not found[0][1]:
        raise RejectedChoice('no unique confident sort header row')
    return found[0][0]


def observe_sort_headers(png, ocr_root, diagnostics):
    from PIL import Image, ImageOps
    from labwc_copies_fixture import ocr_process

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        w, h = image.size
        if not 0 < w*h <= 2 * 1024 * 1024:
            raise RejectedChoice('unexpected Calc screenshot size')
        color = image.convert('RGB').resize((3*w, 3*h))
    cmd, env = ocr_process(ocr_root)
    for tag, frame in (('sparse', color), ('contrast', ImageOps.autocontrast(color.convert('L')))):
        stream = io.BytesIO()
        frame.save(stream, format='PNG')
        result = subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', '11', 'tsv'],
                                input=stream.getvalue(), capture_output=True, env=env, check=True, timeout=10)
        check = {'variant': tag}
        diagnostics.append(check)
        try:
            return sort_headers(result.stdout.decode(), 3*w, 3*h, check)
        except RejectedChoice:
            if tag == 'contrast':
                raise


def sort_keys(plan):
    plan = sort_plan(json.dumps(plan))
    shift = ('Right',) if plan['column'] == 'B' else ()
    trigger = 'Shift+F12' if plan['direction'] == 'ascending' else 'Shift+F11'
    return ('Ctrl+Home', *shift, 'Down', trigger)
