"""Copy the frozen public JPEG fixture through a single pinned PCManFM-Qt view."""

import csv
import io
import json
import stat
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from labwc_copies_fixture import copy_after_selection, label_state, ocr_process, select
from labwc_files_fixture import _press, _wait_directory
from labwc_mcp_client import ControlledWindow, NewDecisionRequired
from labwc_photos_policy import ALLOWLIST, photos_plan


SOURCES = (('cover.jpg', ('photos',)), ('first.jpg', ('photos', 'trip')),
           ('last.jpg', ('photos', 'trip', 'day2')))


def photo_point(tsv, width, height, name):
    """Require one high-confidence literal label; a suffix match is not enough."""
    matches = []
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        if row['level'] != '5' or row['text'] != name:
            continue
        x, y, w, h = (int(row[key]) for key in ('left', 'top', 'width', 'height'))
        matches.append((x, y, w, h, float(row['conf'])))
    if len(matches) != 1:
        raise NewDecisionRequired('photo fixture label missing or ambiguous')
    x, y, w, h, confidence = matches[0]
    if not (0 <= x < x+w <= 3*width and 0 <= y < y+h <= 3*height and 70 <= confidence <= 100):
        raise NewDecisionRequired('photo fixture label confidence or bounds invalid')
    return (2*x+w)//6, (2*y+h)//6


def photo_readings(png, ocr_root):
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        w, h = image.size
        if not 0 < w*h <= 2*1024*1024:
            raise ValueError('unexpected photo fixture window size')
        scaled = image.convert('RGB').resize((3*w, 3*h))
    command, env = ocr_process(ocr_root)
    for mode, frame in (('11', scaled), ('6', ImageOps.autocontrast(scaled.convert('L')))):
        stream = io.BytesIO()
        frame.save(stream, format='PNG')
        result = subprocess.run([command, 'stdin', 'stdout', '-l', 'eng', '--psm', mode, 'tsv'],
                                input=stream.getvalue(), capture_output=True, env=env, timeout=8, check=True)
        yield result.stdout.decode('utf-8'), w, h


def locate_photo(png, name, ocr_root):
    for tsv, w, h in photo_readings(png, ocr_root):
        try:
            return photo_point(tsv, w, h, name)
        except NewDecisionRequired:
            continue
    raise NewDecisionRequired('photo fixture label not verified')


def observed_entries(png, ocr_root, ancestors=()):
    points = {}
    names = [name for name in ALLOWLIST if name not in ancestors]
    for tsv, w, h in photo_readings(png, ocr_root):
        for name in names:
            try:
                point = photo_point(tsv, w, h, name)
            except NewDecisionRequired:
                continue
            previous = points.setdefault(name, point)
            if max(abs(a-b) for a, b in zip(point, previous)) > 6:
                raise ValueError('OCR disagreed on a photo fixture entry location')
    if not points:
        raise NewDecisionRequired('no photo fixture entries were verified')
    return sorted(points, key=lambda name: (points[name][1], points[name][0]))


def selected_entry(window, name, ocr_root):
    point = before = None

    def choose(png):
        nonlocal point, before
        point = locate_photo(png, name, ocr_root)
        before = label_state(png, point)
        return {'tool': 'click', 'x': point[0], 'y': point[1]}

    select(window, choose)
    return point, before


def open_selected_directory(window, point, before):
    previous = None

    def open_directory(png):
        nonlocal previous
        current = label_state(png, point)
        if current[0] != before[0]:
            raise ValueError('file manager resized before directory open')
        if current == before or current != previous:
            previous = current
            raise NewDecisionRequired('waiting for the selected directory label to settle')
        return {'tool': 'press_key', 'key': 'Return'}

    select(window, open_directory)


def photos_diagnostic(root, env, call, snapshot, spawn, *, runner, ocr_root, trial, metrics, policy=None):
    if env.get('WLR_BACKENDS') != 'headless' or Path(env['HOME']).parent != root:
        raise ValueError('photos requires a private headless session')
    meta = runner.lstat()
    if (runner.name != 'k3_offline.py' or runner.resolve(strict=True) != runner or meta.st_uid != 0
            or meta.st_mode & 0o022 or not stat.S_ISREG(meta.st_mode)):
        raise ValueError('photos requires a trusted frozen runner')
    work = root / f'photos-{trial}'
    workspace = work / 'workspace'

    def evaluate(mode):
        result = subprocess.run([sys.executable, '-E', '-s', '-B', runner, mode, 'photos', str(trial), work],
                                env={'PATH': '/usr/bin:/bin', 'HOME': env['HOME'], 'TMPDIR': str(root)},
                                capture_output=True, text=True, timeout=15)
        if result.returncode not in ((0, 1) if mode == 'score' else (0,)):
            raise RuntimeError('frozen photos runner failed')
        data = json.loads(result.stdout)
        if mode == 'score' and data.get('passed') is not (result.returncode == 0):
            raise RuntimeError('inconsistent frozen photos score')
        return data

    metrics['photos_phase'] = 'prepare'
    setup = evaluate('prepare')
    if (tuple(setup.get(k) for k in ('suite', 'task', 'trial', 'app', 'open')) !=
            ('public-json-offline-v1', 'photos', trial, 'pcmanfm-qt', str(workspace))
            or evaluate('score') != {'passed': False, 'reason': 'workspace_mismatch'}):
        raise RuntimeError('unexpected frozen photos baseline')
    qt = dict(env, QT_QPA_PLATFORM='wayland', QT_LINUX_ACCESSIBILITY_ALWAYS_ON='1',
              QT_WAYLAND_DISABLE_WINDOWDECORATION='1', GIO_USE_VFS='local')
    with ExitStack() as stack:
        metrics['photos_phase'] = 'open'
        proc = spawn(stack, ['/usr/bin/pcmanfm-qt', str(workspace)], qt, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, stop_timeout=6)
        identity = _wait_directory(proc, snapshot, workspace)
        window = ControlledWindow(call, proc.pid, compositor_pid=identity[0], view_id=identity[1])
        metrics['operation_ms'] = window.operation_ms
        metrics['photos_paste_count'] = 0

        def enter(parent, name):
            _wait_directory(proc, snapshot, parent, previous=identity)
            point, before = selected_entry(window, name, ocr_root)
            open_selected_directory(window, point, before)
            _wait_directory(proc, snapshot, parent / name, previous=identity)

        def leave(parent):
            _wait_directory(proc, snapshot, parent, previous=identity)
            _press(window, 'Alt+Up')
            _wait_directory(proc, snapshot, parent.parent, previous=identity)

        def follow(directories):
            here = workspace
            for directory in directories:
                metrics['photos_phase'] = 'navigate_source'
                enter(here, directory)
                here /= directory

        def copy_to_destination(name, directories):
            here = workspace.joinpath(*directories)
            _wait_directory(proc, snapshot, here, previous=identity)
            metrics['photos_phase'] = 'copy'
            point, before = selected_entry(window, name, ocr_root)
            copy_after_selection(window, point, before)
            metrics['photos_phase'] = 'navigate_destination'
            for _ in directories:
                leave(here)
                here = here.parent
            enter(workspace, 'cpjpg')
            metrics['photos_phase'] = 'paste'
            _press(window, 'Ctrl+v')
            metrics['photos_paste_count'] += 1
            # Independently check the expected label before leaving the folder.
            # This is a visibility check only; the scorer verifies file bytes.
            deadline = time.monotonic() + 8
            while True:
                _wait_directory(proc, snapshot, workspace / 'cpjpg', previous=identity)
                try:
                    locate_photo(window.observe(), name, ocr_root)
                    break
                except NewDecisionRequired:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(.2)
            leave(workspace / 'cpjpg')

        if policy is None:
            for index, (name, directories) in enumerate(SOURCES, 1):
                metrics['photos_source_index'] = index
                follow(directories)
                copy_to_destination(name, directories)
        else:
            metrics['photos_model'] = policy.model
            metrics['photos_inference_ms'] = policy.inference_ms
            plans = metrics['photos_plans'] = []

            def visit(directories):
                here = workspace.joinpath(*directories)
                _wait_directory(proc, snapshot, here, previous=identity)
                if len(directories) > 3 or len(plans) >= 3:
                    raise ValueError('photo model traversal exceeded the isolated fixture scope')
                metrics['photos_phase'] = 'plan'
                # The current directory name may also be present in the breadcrumb.
                entries = observed_entries(window.observe(), ocr_root, ancestors=directories)
                plan = photos_plan(json.dumps(policy.decide(entries)), entries)
                plans.append({'directory': directories[-1], 'observed': entries, **plan})
                _wait_directory(proc, snapshot, here, previous=identity)
                at_source = True
                for name in plan['copy']:
                    if not at_source:
                        follow(directories)
                    copy_to_destination(name, directories)
                    at_source = False
                for child in plan['enter']:
                    if not at_source:
                        follow(directories)
                    enter(here, child)
                    visit((*directories, child))
                    at_source = False
                if at_source:
                    for _ in directories:
                        leave(here)
                        here = here.parent

            initial = ('photos',)
            follow(initial)
            visit(initial)
    metrics['photos_phase'] = 'score'
    return {'task': 'photos', 'trial': trial, 'file_score': evaluate('score'), 'operation_ms': window.operation_ms}
