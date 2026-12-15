"""Observe the export dialog for one frozen workbook via a pinned Calc session."""

import base64
import csv
import io
import json
import re
import stat
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path

from labwc_calc_fixture import ORDER, _press, _ready, seed_profit_profile
from labwc_copies_fixture import ocr_process
from labwc_mcp_client import ControlledWindow, NewDecisionRequired


LABELS = ('file name', 'file type', 'save as type', 'automatic file name extension',
          'orders', 'export', 'cancel', 'html document (calc)', 'pdf', 'xhtml',
          'all sheets', 'current sheet', 'selection')
EXPORT_START_TITLE = 'Export preview start'
EXPORT_LINK = 'Open exported table'
EXPORT_START_PAGE = ('<!doctype html><meta charset="utf-8"><title>Export preview start</title>'
                     '<style>body { margin:64px; font:24px sans-serif }</style>'
                     '<a href="workspace/orders.html">Open exported table</a>')
POPUP_SCALE = 3
POPUP_TSV_FIELDS = ('level', 'page_num', 'block_num', 'par_num', 'line_num', 'word_num',
                    'left', 'top', 'width', 'height', 'conf', 'text')
HTML_FILTER = re.compile(r'html document \(calc\)(?: \(\*?\.html?\))?', re.IGNORECASE | re.ASCII)


def export_label_hints(text):
    words = ' '.join(text.casefold().split())
    return {label: bool(re.search(r'(?<!\w)' + re.escape(label) + r'(?!\w)', words)) for label in LABELS}


def decode_readonly_export_popup(reply):
    if not isinstance(reply, dict) or reply.get('isError') is not False or reply.get('structuredContent') is not None:
        raise ValueError('owned export popup observation was refused')
    contents = reply.get('content')
    if not isinstance(contents, list) or len(contents) != 2 or contents[0] != {
            'type': 'text', 'text': 'Read-only owned popup image. No input credential issued.'}:
        raise ValueError('unexpected read-only export popup response')
    image = contents[1]
    if (not isinstance(image, dict) or set(image) != {'type', 'mimeType', 'data'}
            or image['type'] != 'image' or image['mimeType'] != 'image/png'
            or not isinstance(image['data'], str) or len(image['data']) > 12 * 1024 * 1024):
        raise ValueError('unexpected export popup image')
    raw = base64.b64decode(image['data'], validate=True)
    if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('invalid export popup PNG')
    return raw


def popup_format_rows(tsv, width, height):
    """Read bounded OCR rows in popup coordinates, with no input capability."""
    if min(width, height) < 1 or width * height > 2 * 1024 * 1024 or len(tsv) > 128 * 1024:
        raise ValueError('export popup OCR exceeded its budget')
    reader = csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE)
    if tuple(reader.fieldnames or ()) != POPUP_TSV_FIELDS:
        raise ValueError('unexpected export popup OCR header')
    groups = {}
    for n, item in enumerate(reader):
        if n >= 1024 or None in item or None in item.values():
            raise ValueError('unexpected export popup OCR rows')
        if item['level'] != '5':
            continue
        word = item['text'].strip()
        if not word:
            continue
        fields = ('page_num', 'block_num', 'par_num', 'line_num', 'word_num', 'left', 'top', 'width', 'height')
        if not all(re.fullmatch(r'[0-9]{1,6}', item[k]) for k in fields):
            raise ValueError('invalid export popup OCR word bounds')
        page, block, paragraph, line, number, x, y, w, h = (int(item[k]) for k in fields)
        if (page != 1 or min(block, paragraph, line, number, w, h) < 1
                or x + w > width * POPUP_SCALE or y + h > height * POPUP_SCALE
                or not word.isprintable()):
            raise ValueError('invalid export popup OCR word')
        groups.setdefault((block, paragraph, line), []).append((number, x, y, x + w, y + h, word))
    rows = []
    for words in groups.values():
        words.sort()
        if [w[0] for w in words] != list(range(1, len(words) + 1)):
            raise ValueError('ambiguous export popup word ordering')
        if max(w[2] for w in words) >= min(w[4] for w in words):
            continue
        label = ' '.join(w[5] for w in words)
        x = min(w[1] for w in words) // POPUP_SCALE
        y = min(w[2] for w in words) // POPUP_SCALE
        right = (max(w[3] for w in words) + POPUP_SCALE - 1) // POPUP_SCALE
        bottom = (max(w[4] for w in words) + POPUP_SCALE - 1) // POPUP_SCALE
        rows.append((label, x, y, right, bottom))
    return sorted(rows, key=lambda row: (row[2], row[1], row[0]))


def popup_html_locator(rows):
    matches = [row for row in rows if HTML_FILTER.fullmatch(row[0])]
    result = {'visible_rows': len(rows), 'html_matches': len(matches)}
    if len(matches) == 1:
        _, x, y, right, bottom = matches[0]
        if not any(other != matches[0] and other[2] < bottom and y < other[4] for other in rows):
            result['bounds'] = {'x': x, 'y': y, 'width': right - x, 'height': bottom - y}
    return result


def choose_export_popup_bounds(rows, policy, metrics):
    """Use the real model's exact label, never a fixed fallback choice."""
    from labwc_export_policy import export_plan, export_request

    # Only full, distinct visible rows are candidates; overlapping OCR lines
    # cannot supply unambiguous coordinates. Retain genuine non-HTML options.
    labels = []
    bounds = {}
    for i, (label, x, y, right, bottom) in enumerate(rows):
        if (not 1 <= len(label) <= 80 or not label.isprintable() or label != label.strip()
                or not (0 <= x < right and 0 <= y < bottom)
                or sum(other[0] == label for other in rows) != 1
                or any(j != i and other[2] < bottom and y < other[4] for j, other in enumerate(rows))):
            continue
        labels.append(label)
        bounds[label] = {'x': x, 'y': y, 'width': right - x, 'height': bottom - y}
    metrics['export_model'] = policy.model
    metrics['export_model_candidate_count'] = len(labels)
    html = [label for label in labels if HTML_FILTER.fullmatch(label)]
    if len(html) != 1 or len(labels) < 2:
        raise ValueError('no unambiguous Calc HTML choice with visible alternatives')
    started = time.monotonic_ns()
    try:
        request = export_request(json.dumps({'task': 'export', 'labels': labels}))
        plan = export_plan(json.dumps(policy.decide(request['labels'])), labels)
    finally:
        metrics['export_model_inference_ms'] = list(policy.inference_ms)
        metrics['export_model_decision_ms'] = (time.monotonic_ns() - started) // 1_000_000
    label = plan['label']
    metrics['export_model_selected_html'] = label == html[0]
    if not metrics['export_model_selected_html']:
        raise ValueError('model selected a visible non-HTML format; no click sent')
    return bounds[label]


def filename_label_anchor(rows, width, height):
    matches = [row for row in rows if re.fullmatch(r'file name\s*[:：]?', row[0], re.I)]
    if len(matches) != 1:
        raise ValueError('no unique visible File name label')
    _, x, y, right, bottom = matches[0]
    if not (0 <= x < right <= width and 0 <= y < bottom <= height
            and 12 <= right - x <= 180 and 5 <= bottom - y <= 40
            and max(width, height) <= 8192):
        raise ValueError('invalid File name label bounds')
    return ','.join(map(str, (x, y, right - x, bottom - y, width, height)))


def filename_label_region(width, height, format_bounds):
    left, top, right, bottom = format_bounds
    if not (32 <= left < right <= width and 16 <= top < bottom <= height):
        raise ValueError('format selector leaves no verified filename label area')
    # Calc puts the filename row immediately above the format selector. OCR
    # only the label column so the entry's current value cannot join the line.
    return 0, max(0, top - 100), left, top


def same_export_target_evidence(before, after, format_bounds):
    """For read-only target inspection, compare the two regions used by OCR."""
    from PIL import Image

    with (Image.open(io.BytesIO(before), formats=['PNG']) as first,
          Image.open(io.BytesIO(after), formats=['PNG']) as current):
        if first.size != current.size or not 0 < first.width * first.height <= 2 * 1024 * 1024:
            return False
        label_bounds = filename_label_region(first.width, first.height, format_bounds)
        return all(first.crop(box).convert('RGB').tobytes() == current.crop(box).convert('RGB').tobytes()
                   for box in (label_bounds, format_bounds))


def observe_filename_label(png, ocr_root, format_bounds):
    from PIL import Image

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        width, height = image.size
        if not 0 < width * height <= 2 * 1024 * 1024:
            raise ValueError('unexpected Save As dialog size')
        left, top, right, bottom = filename_label_region(width, height, format_bounds)
        crop = image.crop((left, top, right, bottom)).convert('RGB')
        stream = io.BytesIO()
        crop.resize((POPUP_SCALE * crop.width, POPUP_SCALE * crop.height)).save(stream, format='PNG')
    cmd, env = ocr_process(ocr_root)
    tsv = subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', '11', 'tsv'],
                         input=stream.getvalue(), capture_output=True, env=env, check=True, timeout=12)
    rows = popup_format_rows(tsv.stdout.decode('utf-8'), right - left, bottom - top)
    translated = [(label, x + left, y + top, end_x + left, end_y + top)
                  for label, x, y, end_x, end_y in rows]
    return filename_label_anchor(translated, width, height)


def export_filter_bounds(inspection, width, height):
    """Bind AX selector bounds to the dimensions of the same observation."""
    hints = inspection['structuredContent']
    raw = hints.get('format_combo_bounds')
    if (hints.get('format_combo_candidates') != '1' or type(raw) is not str
            or not re.fullmatch(r'[0-9]{1,4}(?:,[0-9]{1,4}){5}', raw)):
        raise ValueError('format selector has no unique verified bounds')
    x, y, w, h, vw, vh = map(int, raw.split(','))
    if (vw, vh) != (width, height) or not (x < x+w <= vw and y < y+h <= vh):
        raise ValueError('format selector bounds do not match the current screenshot')
    return x, y, x+w, y+h


def classify_selected_filter(text):
    label = ' '.join(text.split())
    if HTML_FILTER.fullmatch(label):
        return 'calc_html'
    if re.fullmatch(r'xhtml(?: document(?: \(calc\))?)?(?: \(\*?\.xhtml\))?', label, re.I | re.ASCII):
        return 'xhtml'
    if re.fullmatch(r'(?:excel|microsoft excel)[\w .–-]*(?: \(\*?\.xlsx?\))?', label, re.I | re.ASCII):
        return 'excel'
    if re.fullmatch(r'odf spreadsheet(?: \(\*?\.ods\))?', label, re.I | re.ASCII):
        return 'ods'
    return 'other' if label else 'empty'


def read_selected_filter(png, bounds, ocr_root, *, omit_arrow=False):
    """Return a fixed classification, not the raw OCR of the selector."""
    from PIL import Image

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        x, y, right, bottom = bounds
        if not (0 <= x < right <= image.width and 0 <= y < bottom <= image.height):
            raise ValueError('format selector crop is outside the observation')
        if omit_arrow:
            # Some Calc themes expose the arrow as part of the combo bounds.
            # Keep the complete left text area, and omit only the trailing button.
            right -= min(24, (right - x) // 8)
        crop = image.crop((x, y, right, bottom)).convert('RGB')
        stream = io.BytesIO()
        crop.resize((POPUP_SCALE * crop.width, POPUP_SCALE * crop.height)).save(stream, format='PNG')
    cmd, env = ocr_process(ocr_root)
    result = subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', '7'],
                            input=stream.getvalue(), capture_output=True, env=env, check=True, timeout=6)
    if len(result.stdout) > 4096:
        raise ValueError('unexpected selected format OCR length')
    return classify_selected_filter(result.stdout.decode('utf-8'))


def selected_calc_html(png, bounds, ocr_root):
    return read_selected_filter(png, bounds, ocr_root) == 'calc_html'


def confirm_selected_format(png, bounds, ocr_root):
    full = read_selected_filter(png, bounds, ocr_root)
    if full not in {'other', 'empty'}:
        return {'full': full, 'text_area': None, 'calc_html': full == 'calc_html'}
    text_area = read_selected_filter(png, bounds, ocr_root, omit_arrow=True)
    return {'full': full, 'text_area': text_area, 'calc_html': text_area == 'calc_html'}


@contextmanager
def unchanged_export_workspace(book, output, digest, metrics, *, submit_once=False):
    try:
        yield
    finally:
        metrics['export_source_unchanged'] = (book.is_file() and not book.is_symlink()
                                              and sha256(book.read_bytes()).digest() == digest)
        metrics['export_html_absent'] = not output.exists() and not output.is_symlink()
        if (not metrics['export_source_unchanged']
                or (not metrics['export_html_absent'] and not submit_once)):
            raise RuntimeError('export diagnostic unexpectedly changed the workspace')
        if submit_once and not metrics['export_html_absent']:
            st = output.lstat()
            if not (stat.S_ISREG(st.st_mode) and st.st_uid == book.stat().st_uid
                    and st.st_nlink == 1 and 0 < st.st_size <= 1024 * 1024):
                raise ValueError('HTML output is not a bounded, privately owned regular file')
            metrics['export_html_bytes'] = st.st_size


def popup_click_target(reply, earlier, bounds):
    """Require the click-bound popup to match the earlier read-only image."""
    detail = reply.get('structuredContent')
    if not isinstance(detail, dict) or set(detail) != {'popup_observation_id'}:
        raise ValueError('popup click capability unavailable')
    token = detail['popup_observation_id']
    if not isinstance(token, str) or re.fullmatch(r'[0-9a-f]{32}', token) is None:
        raise ValueError('invalid popup click observation ID')
    content = reply.get('content')
    if (reply.get('isError') is not False or not isinstance(content, list) or len(content) != 2
            or content[0] != {'type': 'text', 'text': 'Bound popup image. One click only; no input sent.'}):
        raise ValueError('unexpected popup click observation')
    confirmed = decode_readonly_export_popup({'isError': False, 'content': [
        {'type': 'text', 'text': 'Read-only owned popup image. No input credential issued.'}, content[1]]})
    if confirmed != earlier:
        raise ValueError('format popup changed before click')
    return {'popup_observation_id': token, **html_row_point(bounds)}


def html_row_point(bounds):
    if (not isinstance(bounds, dict) or set(bounds) != {'x', 'y', 'width', 'height'}
            or any(type(v) is not int or v < 0 for v in bounds.values())
            or min(bounds['width'], bounds['height']) < 1):
        raise ValueError('no unique HTML row to click')
    return {'x': bounds['x'] + bounds['width'] // 2, 'y': bounds['y'] + bounds['height'] // 2}


def export_frame_observation(png, ocr_root, *, popup=False):
    from PIL import Image

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        width, height = image.size
        if not 0 < width * height <= 2 * 1024 * 1024:
            raise ValueError('unexpected Calc export dialog size')
        stream = io.BytesIO()
        image.convert('RGB').resize((POPUP_SCALE * width, POPUP_SCALE * height)).save(stream, format='PNG')
    cmd, env = ocr_process(ocr_root)
    output = subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', '11'],
                            input=stream.getvalue(), capture_output=True, env=env, check=True, timeout=12)
    hints = {'width': width, 'height': height, 'labels': export_label_hints(output.stdout.decode('utf-8'))}
    rows = []
    if popup:
        tsv = subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', '6', 'tsv'],
                             input=stream.getvalue(), capture_output=True, env=env, check=True, timeout=12)
        rows = popup_format_rows(tsv.stdout.decode('utf-8'), width, height)
        hints['html_locator'] = popup_html_locator(rows)
    return hints, rows


def export_frame_hints(png, ocr_root, *, popup=False):
    return export_frame_observation(png, ocr_root, popup=popup)[0]


def locate_export_link(rows):
    matches = [row for row in rows if row[0] == EXPORT_LINK]
    if len(matches) != 1:
        raise ValueError('no unique visible export preview link')
    _, left, top, right, bottom = matches[0]
    return (left + right) // 2, (top + bottom) // 2


def export_browser_rows(png, ocr_root):
    from PIL import Image

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        width, height = image.size
        if not 0 < width * height <= 2 * 1024 * 1024:
            raise ValueError('unexpected export browser image size')
        stream = io.BytesIO()
        image.convert('RGB').resize((POPUP_SCALE * width, POPUP_SCALE * height)).save(stream, format='PNG')
    cmd, env = ocr_process(ocr_root)
    tsv = subprocess.run([cmd, 'stdin', 'stdout', '-l', 'eng', '--psm', '11', 'tsv'],
                         input=stream.getvalue(), capture_output=True, env=env, check=True, timeout=12)
    return popup_format_rows(tsv.stdout.decode('utf-8'), width, height)


def export_preview_seen(rows):
    words = set(re.findall(r'[a-z]+', ' '.join(r[0] for r in rows).casefold()))
    return {'order', 'amount'} <= words and not {'open', 'exported', 'table'} <= words


def wait_export_preview(observe, rows_for, metrics, *, pause=time.sleep):
    """Wait for the already requested navigation, without issuing another input."""
    metrics['export_browser_read_attempts'] = 0
    metrics['export_browser_read_refusals'] = 0
    for attempt in range(8):
        metrics['export_browser_read_attempts'] += 1
        try:
            image = observe()
        except NewDecisionRequired:
            metrics['export_browser_read_refusals'] += 1
        else:
            if export_preview_seen(rows_for(image)):
                return image
        if attempt < 7:
            pause(.35)
    raise ValueError('exported table headers were not observed in the bound Chromium view')


def wait_export_document(inspect, metrics, *, pause=time.sleep):
    metrics.setdefault('export_browser_document_checks', 0)
    counts = metrics.setdefault('export_browser_document_status_counts', {})
    statuses = {'matched', 'no_document', 'document_ambiguous', 'document_interface_unavailable',
                'document_attributes_unavailable', 'document_url_missing', 'document_url_mismatch',
                'ax_timeout', 'ax_budget', 'ax_identity', 'ax_parent', 'ax_node_state',
                'ax_nested_window', 'ax_children'}
    for attempt in range(8):
        metrics['export_browser_document_checks'] += 1
        reply = inspect()
        if not isinstance(reply, dict) or type(reply.get('isError')) is not bool:
            raise ValueError('malformed pinned Chromium document reply')
        if reply['isError']:
            counts['request_refused'] = counts.get('request_refused', 0) + 1
        else:
            evidence = reply.get('structuredContent')
            if (not isinstance(evidence, dict) or set(evidence) != {'visible_documents', 'expected_url_matches', 'document_status'}
                    or evidence['visible_documents'] not in ('0', '1')
                    or evidence['expected_url_matches'] not in ('true', 'false')
                    or type(evidence['document_status']) is not str or evidence['document_status'] not in statuses
                    or (evidence['document_status'] == 'matched') != (evidence['expected_url_matches'] == 'true')
                    or (evidence['visible_documents'] != '1' and evidence['expected_url_matches'] == 'true')):
                raise ValueError('malformed pinned Chromium document evidence')
            status = evidence['document_status']
            counts[status] = counts.get(status, 0) + 1
            if evidence['expected_url_matches'] == 'true':
                metrics['export_browser_document_verified'] = True
                return
        if attempt < 7:
            pause(.35)
    raise ValueError('exact local HTML document was not verified in the bound Chromium view')


def export_browser_visit(work, env, snapshot, spawn, browser, authorize_step, ocr_root, metrics):
    from labwc_bookmark_fixture import wait_chromium

    start = work / 'preview-start.html'
    with start.open('x', encoding='utf-8') as stream:
        stream.write(EXPORT_START_PAGE)
    with ExitStack() as stack:
        metrics['export_phase'] = 'start_preview_browser'
        proc = spawn(stack, browser(work / 'profile', start), env, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, stop_timeout=8)
        pid, view = wait_chromium(proc, snapshot, title=EXPORT_START_TITLE, seconds=22,
                                 status=metrics.setdefault('export_browser_start_status', {}))
        with authorize_step(proc, pid, view) as (call, step):
            window = ControlledWindow(call, proc.pid, compositor_pid=pid, view_id=view)
            window.operation_ms = metrics['operation_ms']
            metrics['export_phase'] = 'open_exported_table'
            for attempt in range(4):
                try:
                    with step('start_read', None):
                        image = window.observe()
                    point = locate_export_link(export_browser_rows(image, ocr_root))

                    def select_link(fresh):
                        if fresh != image:
                            raise NewDecisionRequired('preview start image changed before clicking')
                        return {'tool': 'click', 'x': point[0], 'y': point[1]}

                    with step('click', point):
                        window.step(select_link)
                except NewDecisionRequired:
                    if attempt == 3:
                        raise
                else:
                    break
            metrics['export_browser_link_queued'] = True
            metrics['export_phase'] = 'verify_exported_document'

            def inspect_document():
                with step('document', None):
                    return window._request('inspect_window_document', compositor_pid=str(pid), view_id=str(view),
                                           expected_url=(work / 'workspace/orders.html').as_uri())

            wait_export_document(inspect_document, metrics)
            metrics['export_phase'] = 'close_preview_browser'
            for attempt in range(4):
                try:
                    # This step still requires a fresh root image and identical
                    # re-observation. The URL check never yields a key token.
                    with step('close', None):
                        window.step(lambda _: {'tool': 'press_key', 'key': 'Ctrl+w'})
                except NewDecisionRequired:
                    if attempt == 3:
                        raise
                    wait_export_document(inspect_document, metrics)
                else:
                    break
            metrics['export_browser_close_queued'] = True
        if proc.wait(timeout=10) != 0:
            raise RuntimeError('Chromium did not exit cleanly after closing its only window')
        metrics['export_browser_graceful_exit'] = True


def export_diagnostic(executable, root, env, call, snapshot, spawn, observe_child, *, runner, libs,
                      ocr_root, trial, metrics, save_as=False, submit_once=False, browser_visit=None):
    if env.get('WLR_BACKENDS') != 'headless' or Path(env['HOME']).parent != root:
        raise ValueError('export requires a private headless session')
    for path, file_type, name in ((runner, stat.S_ISREG, 'k3_offline.py'), (libs, stat.S_ISDIR, 'dist-packages')):
        meta = path.lstat()
        if (path.name != name or path.resolve(strict=True) != path or meta.st_uid != 0
                or meta.st_mode & 0o022 or not file_type(meta.st_mode)):
            raise ValueError('export requires trusted scorer dependencies')
    work = root / f'export-{trial}'
    book = work / 'workspace/orders.xlsx'
    output = book.with_suffix('.html')

    def evaluate(mode):
        result = subprocess.run([sys.executable, '-s', '-B', runner, mode, 'export', str(trial), work],
                                env=dict(env, PYTHONPATH=str(libs), OPENPYXL_LXML='False'),
                                capture_output=True, text=True, timeout=15)
        if result.returncode not in ((0, 1) if mode == 'score' else (0,)):
            raise RuntimeError('frozen export runner failed')
        data = json.loads(result.stdout)
        if mode == 'score' and data.get('passed') is not (result.returncode == 0):
            raise RuntimeError('inconsistent frozen export score')
        return data

    metrics['export_phase'] = 'prepare'
    metrics['export_dialog_route'] = 'save_as' if save_as else 'export'
    setup = evaluate('prepare')
    if (tuple(setup.get(key) for key in ('suite', 'task', 'trial', 'open', 'profile')) !=
            ('public-json-offline-v1', 'export', trial, str(book), str(work / 'profile'))
            or evaluate('score') != {'passed': False, 'reason': 'workspace_mismatch'}):
        raise RuntimeError('unexpected frozen export baseline')
    digest = sha256(book.read_bytes()).digest()
    profile = seed_profit_profile(root, english_diagnostic=True, export_shortcut=True)
    binary = Path(executable).resolve(strict=True)
    options = ['-env:UserInstallation=' + profile.as_uri(), '--norestore', '--nologo', '--nofirststartwizard']
    init = root / 'initialize.fods'
    with init.open('x', encoding='utf-8') as stream:
        stream.write(ORDER)
    # Initialize the isolated profile with an unrelated synthetic workbook.
    subprocess.run([binary.with_name('soffice'), *options, '--headless', '--convert-to', 'ods',
                    '--outdir', root, init], env=dict(env, SAL_USE_VCLPLUGIN='svp'), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    if not (root / 'initialize.ods').is_file():
        raise RuntimeError('Calc profile initialization did not complete')

    with unchanged_export_workspace(book, output, digest, metrics, submit_once=submit_once), ExitStack() as stack:
        metrics['export_phase'] = 'open_workbook'
        calc_env = dict(env, SAL_USE_VCLPLUGIN='gtk3', SAL_ACCESSIBILITY_ENABLED='1',
                        LANG='C.UTF-8', LC_ALL='C.UTF-8', LANGUAGE='en_US:en')
        proc = spawn(stack, [binary, *options, '--calc', book], calc_env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stop_timeout=8)
        status = metrics['export_calc_view_status'] = {}
        window, _ = _ready(proc, snapshot, call, filename='orders.xlsx', status=status)
        metrics['operation_ms'] = window.operation_ms
        metrics['export_phase'] = 'open_dialog'
        _press(window, 'Ctrl+Shift+s' if save_as else 'Shift+F12')
        metrics['export_phase'] = 'observe_dialog'
        observed = observe_child()
        if submit_once:
            observed = None
        if observed is not None:
            key = 'export_popup_ocr_hints' if metrics.get('export_popup_observed') else 'export_dialog_hints'
            metrics[key] = (export_frame_hints(observed, ocr_root, popup=True) if metrics.get('export_popup_observed')
                            else export_frame_hints(observed, ocr_root))
    if submit_once:
        score = metrics['export_diagnostic_score'] = evaluate('score')
        if browser_visit is not None:
            if not metrics.get('export_calc_graceful_exit') or score != {'passed': False, 'reason': 'browser_visit_missing'}:
                raise ValueError('saved artifacts or Calc exit did not pass the browser launch preflight')
            html_digest = sha256(output.read_bytes()).digest()
            browser_visit(work)
            if sha256(output.read_bytes()).digest() != html_digest or sha256(book.read_bytes()).digest() != digest:
                raise ValueError('preview changed a persisted artifact')
            metrics['export_phase'] = 'score_browser_visit'
            metrics['export_diagnostic_score'] = evaluate('score')
        return window.operation_ms
    opened = metrics.get('export_format_click_queued') or metrics.get('export_format_open_key_queued')
    metrics['export_phase'] = ('verified_absolute_target' if metrics.get('export_absolute_target_verified') else
                               'focused_save_filename' if metrics.get('export_filename_focus_verified') else
                               'inspected_save_target' if 'export_target_evidence' in metrics else
                               'selected_format' if metrics.get('export_html_filter_selected') else
                               'observed_format' if opened else 'observed_dialog')
    return window.operation_ms
