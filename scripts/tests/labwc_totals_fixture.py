"""Bounded visual checks and inputs for the public Calc totals diagnostic."""

import csv
import io
import re
import subprocess
import time

from labwc_mcp_client import NewDecisionRequired


def dialog_text_hints(output):
    words = ' '.join(output.casefold().split())
    labels = {
        'insert_sheet': 'insert sheet', 'after_current_sheet': 'after current sheet',
        'before_current_sheet': 'before current sheet', 'new_sheet': 'new sheet',
        'from_file': 'from file', 'sheet2': 'sheet2', 'cancel': 'cancel', 'ok': 'ok',
        'options': 'options', 'save': 'save', 'sheet_name': 'sheet name',
        'name': 'name', 'number_of_sheets': 'no. of sheets',
        'error': 'error', 'invalid_name': 'invalid name', 'already_exists': 'already exists',
        'read_only': 'read only', 'help': 'help',
    }
    return {'recognized_words': len(words.split()),
            **{name: re.search(r'(?<!\w)' + re.escape(label) + r'(?!\w)', words) is not None
               for name, label in labels.items()}}


def calc_dialog_hints(png, ocr_root):
    from PIL import Image
    from labwc_copies_fixture import ocr_process

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        width, height = image.size
        if not 0 < width*height <= 2*1024*1024:
            raise ValueError('unexpected Calc child view size')
        scaled = image.convert('RGB').resize((3*width, 3*height))
        stream = io.BytesIO()
        scaled.save(stream, format='PNG')
    cmd, env = ocr_process(ocr_root)
    output = subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', '11'], input=stream.getvalue(),
                            capture_output=True, env=env, check=True, timeout=12).stdout.decode()
    # Only fixed hints leave the fixture; they never authorize input.
    return {'width': width, 'height': height, **dialog_text_hints(output)}


def sheet_tabs(tsv, width, height, expected, *, origin_y=0, status=None, verify_weak=None):
    """Require exactly the expected tabs in the bottom strip of the pinned image."""
    found = {}
    weak = {}
    counts = {name: {'exact': 0, 'outside_strip': 0, 'low_confidence': 0,
                     'invalid_bounds': 0, 'duplicates': 0, 'accepted': 0}
              for name in ('sheet1', 'sheet2')}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        name = row.get('text', '').casefold()
        if row.get('level') != '5' or name not in ('sheet1', 'sheet2'):
            continue
        x, y, w, h = (int(row[key]) for key in ('left', 'top', 'width', 'height'))
        counts[name]['exact'] += 1
        if min(w, h) <= 0 or x < 0 or y < 0 or x+w > width or y+h+origin_y > height:
            counts[name]['invalid_bounds'] += 1
            continue
        y += origin_y
        if y < height * .82:
            counts[name]['outside_strip'] += 1
            continue
        if not 70 <= float(row['conf']) <= 100:
            counts[name]['low_confidence'] += 1
            weak[name] = (x, y, x+w, y+h)
            continue
        if name in found:
            counts[name]['duplicates'] += 1
            continue
        found[name] = (x, y, x+w, y+h)
        counts[name]['accepted'] += 1
    if status is not None:
        status.update(counts)
    if any(c['invalid_bounds'] or c['duplicates'] or c['accepted']+c['low_confidence'] > 1
           for c in counts.values()):
        raise NewDecisionRequired('ambiguous or invalid Calc sheet tab')
    if set(found) | set(weak) != set(expected):
        raise NewDecisionRequired('expected Calc sheet tabs not visible')
    for name, box in weak.items():
        if verify_weak is None or not verify_weak(name, box):
            raise NewDecisionRequired('Calc sheet tab confidence was insufficient')
        counts[name]['accepted'] += 1
        found[name] = box
    if 'sheet2' in found:
        a, b = found['sheet1'], found['sheet2']
        if a[2] > b[0] or max(a[1], b[1]) >= min(a[3], b[3]):
            raise NewDecisionRequired('Calc sheet tabs are not in the same ordered strip')
    return found


def verified_tab_word(tsv, name, width, height):
    words = [r for r in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE)
             if r.get('level') == '5' and r.get('text', '').strip()]
    if len(words) != 1 or words[0]['text'].casefold() != name:
        return False
    row = words[0]
    x, y, w, h = (int(row[key]) for key in ('left', 'top', 'width', 'height'))
    return 70 <= float(row['conf']) <= 100 and 0 <= x < x+w <= width and 0 <= y < y+h <= height


def plus_point(image, sheet1):
    """Find one compact dark cross just before the observed Sheet1 label."""
    pixels = image.convert('L')
    width, height = pixels.size
    left, top, right, bottom = sheet1
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        raise NewDecisionRequired('sheet tab outside the observed image')
    center_y = (top + bottom) // 2
    xs = range(max(4, left-60), min(width-4, left-4))
    ys = range(max(4, center_y-5), min(height-4, center_y+6))
    points = set()
    for y in ys:
        for x in xs:
            dark = lambda px, py: pixels.getpixel((px, py)) < 115
            if (all(dark(x+i, y) and dark(x, y+i) for i in range(-3, 4))
                    and not any(dark(x+dx, y+dy) for dx in (-3, 3) for dy in (-3, 3))):
                points.add((x, y))
    if not points:
        raise NewDecisionRequired('add-sheet icon was not confirmed')
    min_x, max_x = min(x for x, _ in points), max(x for x, _ in points)
    min_y, max_y = min(y for _, y in points), max(y for _, y in points)
    if max_x-min_x > 2 or max_y-min_y > 2:
        raise NewDecisionRequired('add-sheet icon is ambiguous')
    return (min_x+max_x)//2, (min_y+max_y)//2


def _image_and_tabs(png, ocr_root, expected, *, diagnostics=None):
    from PIL import Image, ImageOps
    from labwc_copies_fixture import ocr_process

    with Image.open(io.BytesIO(png), formats=['PNG']) as source:
        w, h = source.size
        if not 0 < w*h <= 2 * 1024 * 1024:
            raise NewDecisionRequired('unexpected Calc frame size')
        image = source.convert('RGB')
    cmd, env = ocr_process(ocr_root)
    strip_top = int(.82*h)
    variants = [('full', image, 0),
                ('bottom', ImageOps.autocontrast(image.crop((0, strip_top, w, h)).convert('L')), strip_top)]

    def recognize(frame, mode):
        stream = io.BytesIO()
        frame.save(stream, format='PNG')
        return subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', mode, 'tsv'],
                              input=stream.getvalue(), capture_output=True, env=env,
                              check=True, timeout=12).stdout.decode('utf-8')

    for variant, frame, origin in variants:
        scaled = frame.resize((3*w, 3*frame.height))
        tsv = recognize(scaled, '11')
        counts = {}
        word_checks = {}

        def verify_weak(name, box):
            x1, y1, x2, y2 = box
            if not (9 <= x2-x1 <= 240 and 9 <= y2-y1 <= 84):
                return False
            y1, y2 = y1-3*origin, y2-3*origin
            word = scaled.crop((x1, y1, x2, y2))
            light = 255 if sum(word.getdata()) >= 128*word.width*word.height else 0
            padded = ImageOps.expand(word, border=15, fill=light)
            good = verified_tab_word(recognize(padded, '8'), name, *padded.size)
            word_checks[name] = good
            return good

        try:
            tabs = sheet_tabs(tsv, 3*w, 3*h, expected, origin_y=3*origin, status=counts,
                              verify_weak=verify_weak if variant == 'bottom' else None)
        except NewDecisionRequired:
            if variant == 'bottom':
                raise
        else:
            return image, {name: tuple(coord//3 for coord in box) for name, box in tabs.items()}
        finally:
            if diagnostics is not None:
                diagnostics.append({'variant': variant, 'expected': list(expected),
                                    'tabs': counts, 'word_checks': word_checks})


def create_sheet2(window, ocr_root, *, diagnostics=None):
    def add(png):
        image, tabs = _image_and_tabs(png, ocr_root, ('sheet1',), diagnostics=diagnostics)
        x, y = plus_point(image, tabs['sheet1'])
        return {'tool': 'click', 'x': x, 'y': y}

    for attempt in range(5):
        try:
            if window.step(add) != 'queued':
                raise RuntimeError('add-sheet input acknowledgement was not confirmed')
            break
        except NewDecisionRequired:
            if attempt == 4:
                raise
            time.sleep(.2)
    # Once the click is acknowledged, never issue a second add-sheet click.
    for attempt in range(4):
        try:
            _image_and_tabs(window.observe(), ocr_root, ('sheet1', 'sheet2'), diagnostics=diagnostics)
            return
        except NewDecisionRequired:
            if attempt == 3:
                raise
            time.sleep(.2)
