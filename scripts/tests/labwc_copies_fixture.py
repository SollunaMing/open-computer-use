"""Model-selected copy plan on the public JSON file-manager adaptation only."""

import contextlib
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from labwc_files_fixture import _press, _wait_closed, _wait_directory
from labwc_local_choice import LocalChoice, RejectedChoice, _decode, _post
from labwc_mcp_client import ControlledWindow, NewDecisionRequired


SOURCE_ID = '6f56bf42-85b8-4fbb-8e06-6c44960184ba'
ALLOWED = frozenset(('file1', 'dir1', 'dir2', 'dir3'))


def entries(tsv, width, height, scale=3, *, destination=None):
    # A selected item may be unreadable on its highlight. Require the complete
    # set for planning, but only the requested folder for a later navigation.
    if destination is not None and destination not in ALLOWED - {'file1'}:
        raise RejectedChoice('destination is not an allowed folder')
    required = ALLOWED if destination is None else {destination}
    points = {}
    boxes = []
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        name = row['text']
        if row['level'] != '5' or name not in ALLOWED:
            continue
        x, y, w, h = (int(row[key]) for key in ('left', 'top', 'width', 'height'))
        boxes.append((name, x, y, x + w, y + h))
        if name not in required:
            continue
        if (name in points or not 70 <= float(row['conf']) <= 100 or min(w, h) <= 0
                or x < 0 or y < 0 or x + w > width * scale or y + h > height * scale):
            raise RejectedChoice('ambiguous file name or invalid coordinates')
        points[name] = ((2 * x + w) // (2 * scale), (2 * y + h) // (2 * scale))
    if points.keys() != required or len(set(points.values())) != len(points):
        raise RejectedChoice('missing or overlapping file-manager candidates')
    for name, (x, y) in points.items():
        if any(other != name and left <= x * scale < right and top <= y * scale < bottom
               for other, left, top, right, bottom in boxes):
            raise RejectedChoice('file-manager target overlaps another label')
    return points


def ocr_process(root=None):
    env = {**os.environ, 'OMP_THREAD_LIMIT': '1'}
    if root is None:
        return 'tesseract', env
    root = Path(root)
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise RejectedChoice('expected canonical isolated OCR root')
    bin_path = root / 'usr/bin/tesseract'
    lib = root / 'usr/lib/riscv64-linux-gnu'
    data = root / 'usr/share/tesseract-ocr/5/tessdata'
    for path in (bin_path, lib, data, data / 'eng.traineddata'):
        if path.resolve(strict=True) != path or path.stat().st_uid != 0 or path.stat().st_mode & 0o022:
            raise RejectedChoice('isolated OCR path is not trusted')
    if not bin_path.is_file() or not os.access(bin_path, os.X_OK):
        raise RejectedChoice('isolated OCR executable unavailable')
    env.update(LD_LIBRARY_PATH=str(lib), TESSDATA_PREFIX=str(data))
    return str(bin_path), env


def locate(png, *, destination=None, ocr_root=None):
    from PIL import Image
    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        width, height = image.size
        if width * height > 2 * 1024 * 1024:
            raise RejectedChoice('unexpected fixture size')
        stream = io.BytesIO()
        image.convert('RGB').resize((3 * width, 3 * height)).save(stream, format='PNG')
    command, env = ocr_process(ocr_root)
    result = subprocess.run([command, 'stdin', 'stdout', '-l', 'eng', '--psm', '11', 'tsv'],
                            input=stream.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env=env, timeout=12, check=True)
    return entries(result.stdout.decode('utf-8'), width, height, destination=destination)


def parse_plan(text, names):
    plan = _decode(text)
    if set(plan) != {'source', 'destinations'}:
        raise RejectedChoice('unexpected plan fields')
    source, destinations = plan['source'], plan['destinations']
    if (type(source) is not str or source not in names or not source.startswith('file')
            or type(destinations) is not list or not 1 <= len(destinations) <= 3
            or any(type(name) is not str or name not in names or not name.startswith('dir')
                   for name in destinations) or len(set(destinations)) != len(destinations)):
        raise RejectedChoice('invalid or repeated copy target')
    # An incomplete but safe plan is not fixed here. The independent scorer
    # decides whether the model met the instruction after the application exits.
    return source, destinations


def plan_copy(policy, instruction, names):
    options = {'type': 'string', 'enum': list(names)}
    request = {
        'model': policy.model, 'stream': False, 'keep_alive': '1m',
        'messages': [
            {'role': 'system', 'content': 'Plan a file-manager copy. Reply with JSON only. Use exact visible names. '
             'source is a file name, destinations is a list of folder names requested by the user.'},
            {'role': 'user', 'content': instruction + '\nVisible entries: ' + ', '.join(names)},
        ],
        'format': {'type': 'object', 'properties': {
            'source': options, 'destinations': {'type': 'array', 'items': options, 'minItems': 1, 'maxItems': 3}},
            'required': ['source', 'destinations'], 'additionalProperties': False},
        'options': {'num_ctx': 1024, 'num_thread': 3, 'temperature': 0, 'num_predict': 80},
    }
    start = time.monotonic_ns()
    try:
        reply = _post('/api/chat', request)
    finally:
        policy.inference_ms.append((time.monotonic_ns() - start) // 1_000_000)
    message = reply.get('message')
    if (reply.get('model') != policy.model or reply.get('done') is not True
            or reply.get('done_reason') != 'stop' or not isinstance(message, dict)
            or message.get('role') != 'assistant' or message.get('tool_calls')
            or not isinstance(message.get('content'), str) or len(message['content']) > 512):
        raise RejectedChoice('unexpected local model response')
    return parse_plan(message['content'], names)


def select(window, decide):
    for attempt in range(3):
        try:
            status = window.step(decide)
        except NewDecisionRequired:
            if attempt == 2:
                raise
            time.sleep(0.2)
            continue
        if status != 'queued':
            raise RuntimeError('file selection not acknowledged')
        return


def label_state(png, point):
    from PIL import Image
    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        x, y = point
        if not (12 <= x <= image.width - 12 and 6 <= y <= image.height - 6):
            raise RejectedChoice('source label is outside the visible area')
        pixels = image.crop((x - 12, y - 6, x + 12, y + 6)).convert('RGB')
        return image.size, pixels.tobytes()


def copy_after_selection(window, point, before):
    # A queued pointer event does not mean Qt has updated the selection. Check
    # the label in fresh pinned frames, including the one used for Ctrl+C.
    deadline = time.monotonic() + 5
    stable_since = None
    previous = None

    def when_ready(png):
        nonlocal previous, stable_since
        current = label_state(png, point)
        if current[0] != before[0]:
            raise RejectedChoice('window resized during selection')
        now = time.monotonic()
        if current == before or current != previous:
            previous = current
            stable_since = now
        if current == before or now - stable_since < 0.65:
            raise NewDecisionRequired('waiting for selected source to settle')
        return {'tool': 'press_key', 'key': 'Ctrl+c'}

    while time.monotonic() < deadline:
        try:
            result = window.step(when_ready)
        except NewDecisionRequired:
            time.sleep(0.12)
            continue
        if result != 'queued':
            raise RuntimeError('file copy not acknowledged')
        return
    raise RejectedChoice('source selection did not settle')


def copies_smoke(executable, root, env, call, snapshot, spawn, *, runner, trial, model,
                 ocr_root=None, managed_teardown=False, choice=None):
    if (env.get('WLR_BACKENDS') != 'headless' or Path(env['HOME']).parent != root
            or Path(runner).name != 'k3_offline.py' or trial not in (1, 2, 3)):
        raise RuntimeError('expected private public-sample trial')
    policy = LocalChoice(model) if choice is None else choice
    if policy.model != model:
        raise RejectedChoice('model identity does not match the trial')
    run = Path(env['HOME']) / f'copies-{trial}'

    def evaluate(action):
        result = subprocess.run([sys.executable, '-B', runner, action, 'copies', str(trial), str(run)],
                                env={'PATH': '/usr/bin:/bin', 'HOME': env['HOME'], 'TMPDIR': str(root),
                                     'TMP': str(root), 'TEMP': str(root)}, timeout=15,
                                capture_output=True, text=True)
        if result.returncode not in ((0, 1) if action == 'score' else (0,)):
            raise RuntimeError('public fixture process failed')
        data = _decode(result.stdout)
        if action == 'score' and data.get('passed') is not (result.returncode == 0):
            raise RuntimeError('inconsistent public score')
        return data

    setup = evaluate('prepare')
    workspace = run / 'workspace'
    if (setup.get('suite') != 'public-json-offline-v1' or setup.get('source_id') != SOURCE_ID
            or setup.get('open') != str(workspace) or setup.get('trial') != trial
            or evaluate('score') != {'passed': False, 'reason': 'workspace_mismatch'}):
        raise RuntimeError('unexpected public sample baseline')
    qt_env = dict(env, QT_QPA_PLATFORM='wayland', QT_LINUX_ACCESSIBILITY_ALWAYS_ON='1',
                  QT_WAYLAND_DISABLE_WINDOWDECORATION='1', GIO_USE_VFS='local')
    window = None
    plan = None
    source_point = before = None
    phase = 'startup'
    try:
        with contextlib.ExitStack() as stack:
            proc = spawn(stack, [executable, str(workspace)], qt_env, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, cwd=root, stop_timeout=6)
            identity = _wait_directory(proc, snapshot, workspace)
            window = ControlledWindow(call, proc.pid, compositor_pid=identity[0], view_id=identity[1])

            def choose_source(png):
                nonlocal plan, source_point, before
                points = locate(png, ocr_root=ocr_root)
                if choice is None:
                    plan = plan_copy(policy, setup['instruction'], tuple(points))
                else:
                    plan = choice.plan(setup['instruction'], tuple(points))
                source_point = points[plan[0]]
                before = label_state(png, source_point)
                x, y = source_point
                return {'tool': 'click', 'x': x, 'y': y}

            phase = 'plan_and_select'
            select(window, choose_source)
            phase = 'copy_selection'
            copy_after_selection(window, source_point, before)
            for directory in plan[1]:
                phase = 'navigate_' + directory
                _wait_directory(proc, snapshot, workspace, previous=identity)

                def choose_destination(png, name=directory):
                    x, y = locate(png, destination=name, ocr_root=ocr_root)[name]
                    return {'tool': 'click', 'x': x, 'y': y}

                select(window, choose_destination)
                _press(window, 'Return')
                _wait_directory(proc, snapshot, workspace / directory, previous=identity)
                phase = 'paste_' + directory
                _press(window, 'Ctrl+v')
                time.sleep(0.4)
                _press(window, 'Alt+Up')
            phase = 'close'
            _wait_directory(proc, snapshot, workspace, previous=identity)
            if not managed_teardown:
                _press(window, 'Ctrl+w')
                if proc.wait(timeout=10) != 0:
                    raise RuntimeError('file manager did not close cleanly')
        if managed_teardown:
            _wait_closed(proc, snapshot, identity, managed_exit=True)
        phase = 'score'
    finally:
        final = evaluate('score')
        report = {
            'suite': setup['suite'], 'source_id': SOURCE_ID, 'trial': trial, 'model': model,
            'phase': phase, 'execution_complete': phase == 'score',
            'inference_ms': policy.inference_ms, 'operation_ms': window.operation_ms if window else [],
            'destinations': plan[1] if plan else [], 'file_score': final,
        }
        print('PUBLIC_COPIES ' + json.dumps(report, sort_keys=True), flush=True)
    if final != {'passed': True, 'reason': ''}:
        raise RuntimeError('public copies final state did not pass')
    print('PASS: independent public copies scorer verified all three directories', flush=True)
    return report
