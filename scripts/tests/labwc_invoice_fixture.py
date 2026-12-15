"""Copy the frozen invoice table using only pinned MCP window operations."""

import csv
from contextlib import ExitStack
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

from labwc_calc_fixture import ORDER, _close_saved_profit, _press, _ready, seed_profit_profile
from labwc_mcp_client import ControlledWindow, NewDecisionRequired


ORDER_LABEL = re.compile(r'[A-D][-‐‑–][0-9]{3}')
AMOUNT = re.compile(r'[0-9]{1,4}')


def invoice_drag(tsv, width, height, *, scale=3, status=None):
    if type(scale) is not int or scale not in (2, 3) or width % scale or height % scale:
        raise ValueError('invalid invoice OCR scale')
    words = []
    recognized = 0
    invoice_heading = False
    for item in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        if item.get('level') != '5':
            continue
        label = item['text']
        recognized += bool(label.strip())
        invoice_heading |= label == 'Invoice'
        if label not in ('Order', 'Amount') and not (ORDER_LABEL.fullmatch(label) or AMOUNT.fullmatch(label)):
            continue
        x, y, w, h = (int(item[k]) for k in ('left', 'top', 'width', 'height'))
        if not (0 <= x < x+w <= width and 0 <= y < y+h <= height) or len(words) >= 32:
            raise NewDecisionRequired('invalid invoice text geometry')
        words.append((label, x, y, x+w, y+h, 70 <= float(item['conf']) <= 100))

    def pair(left, right):
        return left[3] < right[1] and max(left[2], right[2]) < min(left[4], right[4])

    headings = [(a, b) for a in words for b in words if a[0] == 'Order' and b[0] == 'Amount' and pair(a, b)]
    rows = sorted((w for w in words if ORDER_LABEL.fullmatch(w[0])), key=lambda w: w[2])
    if status is not None:
        status.update(recognized_words=recognized, invoice_heading=invoice_heading,
                      order_words=sum(w[0] == 'Order' for w in words),
                      amount_words=sum(w[0] == 'Amount' for w in words),
                      header_pairs=len(headings), order_labels=len(rows),
                      numeric_words=sum(bool(AMOUNT.fullmatch(w[0])) for w in words))
    if len(headings) != 1:
        raise NewDecisionRequired('invoice headers missing or ambiguous')
    left, right = headings[0]
    if len(rows) != 4 or [w[0][0] for w in rows] != list('ABCD'):
        raise NewDecisionRequired('invoice row labels missing or ambiguous')
    used = [left, right]
    bottom = max(left[4], right[4])
    last = None
    for row in rows:
        amounts = [w for w in words if AMOUNT.fullmatch(w[0]) and pair(row, w)
                   and w[1] > left[3] and w[3] >= right[1] and w[1] <= right[3]]
        if (len(amounts) != 1 or row[2] < bottom or row[1] >= left[3] or row[3] >= right[1]):
            raise NewDecisionRequired('invoice table rows do not align')
        last, = amounts
        used.extend((row, last))
        bottom = max(row[4], last[4])
    pad = 2 * scale + 1
    if not all(w[5] for w in used) or left[1] < pad or last[3] + pad >= width:
        raise NewDecisionRequired('invoice table cannot be selected confidently')
    return {'tool': 'drag', 'from_x': (left[1]-pad)//scale, 'from_y': (left[2]+left[4])//(2*scale),
            'to_x': (last[3]+pad)//scale, 'to_y': (last[2]+last[4])//(2*scale)}


def _without_grid(gray):
    """Remove long straight dark rules from an OCR copy, at source resolution."""
    from PIL import Image

    width, height = gray.size
    source = gray.tobytes()
    result = bytearray(source)
    counts = {'horizontal_rules': 0, 'vertical_rules': 0}

    def mask_runs(start, stride, length, threshold, key):
        line = source[start:start + stride * length:stride]
        for match in re.finditer(rb'[\x00-\x78]{%d,}' % threshold, line):
            first, last = match.span()
            result[start + first*stride:start + last*stride:stride] = b'\xff' * (last-first)
            counts[key] += 1

    for y in range(height):
        mask_runs(y * width, 1, width, 44, 'horizontal_rules')
    for x in range(width):
        mask_runs(x, width, height, 30, 'vertical_rules')
    return Image.frombytes('L', (width, height), bytes(result)), counts


def _select_invoice(png, ocr_root, check, deadline):
    from PIL import Image, ImageOps
    from labwc_copies_fixture import ocr_process

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        w, h = image.size
        if not 0 < w*h <= 2*1024*1024:
            raise NewDecisionRequired('unexpected invoice image size')
        rgb = image.convert('RGB')
        gray = rgb.convert('L')
        histogram = gray.histogram()
        check.update(width=w, height=h, darkest=gray.getextrema()[0], brightest=gray.getextrema()[1],
                     dark_per_mille=1000 * sum(histogram[:96]) // (w*h), ocr=[])
        if check['darkest'] == check['brightest']:
            raise NewDecisionRequired('invoice frame is uniform')
        scaled = rgb.resize((3*w, 3*h))
    ocr, env = ocr_process(ocr_root)
    for variant, mode, scale in (('sparse', '11', 3), ('unruled', '11', 2)):
        status = {'variant': variant, 'psm': mode, 'scale': scale}
        if variant == 'unruled':
            unruled, counts = _without_grid(gray)
            status.update(counts)
            frame = ImageOps.autocontrast(unruled).resize((scale*w, scale*h))
        else:
            frame = scaled
        stream = io.BytesIO()
        frame.save(stream, format='PNG')
        check['ocr'].append(status)
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise NewDecisionRequired('invoice readiness deadline elapsed')
            result = subprocess.run([ocr, 'stdin', 'stdout', '-l', 'eng', '--psm', mode, 'tsv'],
                                    input=stream.getvalue(), capture_output=True, env=env, check=True,
                                    timeout=min(remaining, 6))
            return invoice_drag(result.stdout.decode(), *frame.size, scale=scale, status=status)
        except subprocess.TimeoutExpired as error:
            status['rejection'] = 'invoice OCR timed out'
            raise NewDecisionRequired(status['rejection']) from error
        except NewDecisionRequired as error:
            status['rejection'] = str(error)
            if variant == 'unruled':
                raise


def _drag_when_ready(window, ocr_root, checks, *, decide=None):
    deadline = time.monotonic() + 18
    model_started = False
    for attempt in range(1, 5):
        check = {'attempt': attempt}
        checks.append(check)

        def select(png):
            nonlocal model_started
            action = _select_invoice(png, ocr_root, check, deadline)
            if decide is not None:
                model_started = True
                # The visual validator has established these labels and row count.
                decide({'task': 'invoice', 'headers': ['Order', 'Amount'], 'data_rows': 4})
            return action

        try:
            if window.step(select) != 'queued':
                raise RuntimeError('invoice selection not acknowledged')
            return
        except NewDecisionRequired as error:
            check['rejection'] = str(error)
            if model_started or attempt == 4 or time.monotonic() + .4 >= deadline:
                raise
            time.sleep(.4)


def _browser_window(proc, snapshot, call, durations):
    deadline = time.monotonic() + 15
    while proc.poll() is None and time.monotonic() < deadline:
        doc = snapshot()
        owned = [v for v in doc['views'] if v['pid'] == proc.pid and v['visible']]
        if (len(owned) == 1 and owned[0]['type'] == 'xdg_shell' and owned[0]['activated']
                and owned[0]['title'] in ('Offline invoice', 'Offline invoice - Chromium')):
            window = ControlledWindow(call, proc.pid, compositor_pid=doc['pid'], view_id=owned[0]['id'])
            window.operation_ms = durations
            return window, (doc['pid'], owned[0]['id'])
        time.sleep(.2)
    raise RuntimeError('no unique active Chromium invoice view')


def invoice_diagnostic(executable, browser, root, env, call, snapshot, spawn, *, runner, libs,
                       metrics, ocr_root, trial, policy=None):
    if env.get('WLR_BACKENDS') != 'headless' or Path(env['HOME']).parent != root:
        raise ValueError('invoice requires a private headless fixture')
    for path, kind, name in ((runner, stat.S_ISREG, 'k3_offline.py'), (libs, stat.S_ISDIR, 'dist-packages')):
        meta = path.lstat()
        if path.name != name or path.resolve(strict=True) != path or meta.st_uid != 0 or meta.st_mode & 0o022 or not kind(meta.st_mode):
            raise ValueError('invoice requires trusted scorer dependencies')
    work = root / f'invoice-{trial}'
    page, book = work / 'workspace/invoice.html', work / 'workspace/orders.xlsx'

    def evaluate(mode):
        out = subprocess.run([sys.executable, '-s', '-B', runner, mode, 'invoice', str(trial), work],
                             env=dict(env, PYTHONPATH=str(libs), OPENPYXL_LXML='False'),
                             capture_output=True, text=True, timeout=15)
        if out.returncode not in ((0, 1) if mode == 'score' else (0,)):
            raise RuntimeError('frozen invoice runner failed')
        result = json.loads(out.stdout)
        if mode == 'score' and result.get('passed') is not (out.returncode == 0):
            raise RuntimeError('inconsistent frozen invoice score')
        return result

    metrics['invoice_phase'] = 'prepare'
    setup = evaluate('prepare')
    if (setup.get('suite'), setup.get('task'), setup.get('trial'), setup.get('open'), setup.get('calc'), setup.get('profile')) != (
            'public-json-offline-v1', 'invoice', trial, page.as_uri(), str(book), str(work/'profile')) or evaluate('score')['passed']:
        raise RuntimeError('unexpected frozen invoice baseline')
    original = sha256(book.read_bytes()).digest()
    profile = seed_profit_profile(root, english_diagnostic=True)
    binary = Path(executable).resolve(strict=True)
    opts = ['-env:UserInstallation=' + profile.as_uri(), '--norestore', '--nologo', '--nofirststartwizard']
    init = root / 'initialize.fods'
    init.write_text(ORDER, encoding='utf-8')
    subprocess.run([binary.with_name('soffice'), *opts, '--headless', '--convert-to', 'ods', '--outdir', root, init],
                   env=dict(env, SAL_USE_VCLPLUGIN='svp'), check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=30)
    if not (root/'initialize.ods').is_file():
        raise RuntimeError('Calc profile initialization did not complete')

    durations = metrics['operation_ms'] = []
    with ExitStack() as stack:
        metrics['invoice_phase'] = 'select_table'
        chromium = spawn(stack, browser(work/'profile', page), env, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, stop_timeout=8)
        window, browser_pin = _browser_window(chromium, snapshot, call, durations)
        checks = metrics['invoice_ocr_checks'] = []
        total_keys = ()

        def decide(observation):
            nonlocal total_keys
            from labwc_invoice_policy import invoice_total_keys

            plan = policy.decide(observation)
            total_keys = invoice_total_keys(plan)
            metrics['invoice_plan'] = plan

        try:
            _drag_when_ready(window, ocr_root, checks, decide=decide if policy is not None else None)
        finally:
            if policy is not None:
                metrics['invoice_model'] = policy.model
                metrics['invoice_inference_ms'] = list(policy.inference_ms)
                metrics['invoice_decision_ms'] = list(window.model_ms)
        _press(window, 'Ctrl+c')
        metrics['invoice_copy_queued'] = True
        metrics['invoice_phase'] = 'open_calc'
        calc = spawn(stack, [binary, *opts, '--calc', book],
                     dict(env, SAL_USE_VCLPLUGIN='gtk3', SAL_ACCESSIBILITY_ENABLED='1'), stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, stop_timeout=8)
        window, calc_pin = _ready(calc, snapshot, call, filename='orders.xlsx',
                                 status=metrics.setdefault('invoice_calc_status', {}))
        durations.extend(window.operation_ms)
        window.operation_ms = durations
        if chromium.poll() is not None or calc.pid == chromium.pid or calc_pin[0] != browser_pin[0] or calc_pin[1] == browser_pin[1]:
            raise RuntimeError('invoice clipboard owner/window identity changed')
        metrics['invoice_phase'] = 'paste'
        _press(window, 'Ctrl+Home')
        _press(window, 'Ctrl+v')
        metrics['invoice_paste_queued'] = True
        time.sleep(.5)
        doc = snapshot()
        owned = [v for v in doc['views'] if v['pid'] == calc.pid and v['visible']]
        metrics['invoice_after_paste'] = {'visible_calc_views': len(owned),
                                         'active_workbook': any(v['id'] == calc_pin[1] and v['activated'] for v in owned)}
        if doc['pid'] != calc_pin[0] or chromium.poll() is not None or len(owned) != 1 or not metrics['invoice_after_paste']['active_workbook']:
            raise RuntimeError('invoice paste opened another view or changed focus; no save')
        if policy is not None:
            if not total_keys:
                raise RuntimeError('invoice model plan did not produce any keys')
            metrics['invoice_phase'] = 'append_total'
            for count, key in enumerate(total_keys, 1):
                _press(window, key)
                metrics['invoice_total_keys_queued'] = count
                time.sleep(.16)
        metrics['invoice_phase'] = 'save'
        _press(window, 'Ctrl+s')
        _close_saved_profit(calc, window, book, original)
    metrics['invoice_phase'] = 'score'
    return {'task': 'invoice', 'trial': trial, 'file_score': evaluate('score'), 'operation_ms': durations}
