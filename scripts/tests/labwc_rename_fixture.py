"""Observe PCManFM-Qt's rename entry path on the frozen public fixture."""

import csv
import io
import json
import os
from contextlib import ExitStack
from pathlib import Path
import stat
import subprocess
import sys
import time

from labwc_copies_fixture import label_state, ocr_process
from labwc_files_fixture import _wait_directory
from labwc_mcp_client import ControlledWindow, NewDecisionRequired
from labwc_rename_policy import NEIGHBOR, SOURCE, TARGETS, VISIBLE, is_fixture_name, rename_plan


PROBE_NAME = 'todo_list_Jan_2'


def rename_point(tsv, width, height, scale, counts):
    """Require both fixture labels, each unique and independently readable."""
    choices = {name: [] for name in (SOURCE, NEIGHBOR)}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        name = row.get('text')
        if row.get('level') != '5' or name not in choices:
            continue
        x, y, w, h = (int(row[field]) for field in ('left', 'top', 'width', 'height'))
        choices[name].append((x, y, w, h, float(row['conf'])))
    counts.update(source_matches=len(choices[SOURCE]), neighbor_matches=len(choices[NEIGHBOR]))
    if any(len(boxes) != 1 for boxes in choices.values()):
        raise NewDecisionRequired('rename fixture labels missing or ambiguous')
    source, neighbor = (choices[name][0] for name in (SOURCE, NEIGHBOR))
    for x, y, w, h, confidence in (source, neighbor):
        if not (0 <= x < x+w <= width*scale and 0 <= y < y+h <= height*scale and 70 <= confidence <= 100):
            raise NewDecisionRequired('rename fixture label bounds or confidence invalid')
    x, y, w, h, _ = source
    a, b, c, d, _ = neighbor
    if max(x, a) < min(x+w, a+c) and max(y, b) < min(y+h, b+d):
        raise NewDecisionRequired('rename fixture labels overlap')
    return (2*x+w)//(2*scale), (2*y+h)//(2*scale)


def locate_rename(png, ocr_root, counts):
    tsv, w, h = rename_ocr(png, ocr_root)
    return rename_point(tsv, w, h, 3, counts)


def rename_ocr(png, ocr_root, *, menu_strip=False):
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        w, h = image.size
        if not 0 < w*h <= 2*1024*1024:
            raise NewDecisionRequired('unexpected file manager frame size')
        image = image.convert('RGB')
        if menu_strip:
            # Keep the crop origin at (0, 0) so OCR coordinates remain window-local.
            image = ImageOps.autocontrast(image.crop((0, 0, w, min(h, 90))).convert('L'))
        stream = io.BytesIO()
        image.resize((3*w, 3*image.height)).save(stream, format='PNG')
    command, env = ocr_process(ocr_root)
    result = subprocess.run([command, 'stdin', 'stdout', '-l', 'eng', '--psm', '6' if menu_strip else '11', 'tsv'],
                            input=stream.getvalue(), capture_output=True, env=env, timeout=10, check=True)
    return result.stdout.decode('utf-8'), w, h


def file_menu_point(tsv, width, height, counts, *, menu='File'):
    labels = {name: [] for name in ('File', 'Edit', 'View')}
    if menu not in ('File', 'Edit'):
        raise ValueError('unsupported rename menu')
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        if row['level'] != '5' or row['text'] not in labels:
            continue
        x, y, w, h = (int(row[key]) for key in ('left', 'top', 'width', 'height'))
        if y >= 3 * min(height, 90):
            continue
        if not (0 <= x < x+w <= 3*width and 0 <= y < y+h <= 3*height):
            raise NewDecisionRequired('invalid file menu label bounds')
        labels[row['text']].append((x, y, x+w, y+h, float(row['conf'])))
    counts.update({name: len(matches) for name, matches in labels.items()})
    if any(len(matches) != 1 for matches in labels.values()):
        raise NewDecisionRequired('file menu bar labels missing or ambiguous')
    ordered = [labels[name][0] for name in labels]
    if (not all(70 <= b[4] <= 100 for b in ordered)
            or not ordered[0][2] <= ordered[1][0] < ordered[1][2] <= ordered[2][0]
            or max(b[1] for b in ordered) >= min(b[3] for b in ordered)):
        raise NewDecisionRequired('file menu bar labels do not align')
    x1, y1, x2, y2, _ = labels[menu][0]
    return (x1+x2)//6, (y1+y2)//6


def menu_hints(tsv):
    # Group words from the same OCR line; no arbitrary text leaves the trial.
    groups = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        if row['level'] == '5' and row['text'].strip():
            key = tuple(row.get(name) for name in ('page_num', 'block_num', 'par_num', 'line_num'))
            groups.setdefault(key, []).append((int(row['left']), row['text'].casefold()))
    lines = [' '.join(text for _, text in sorted(words)) for words in groups.values()]
    return {'file_properties_lines': sum('file properties' in line for line in lines),
            'folder_properties_lines': sum('folder properties' in line for line in lines),
            'rename_lines': sum('rename' in line.split() for line in lines)}


def menu_ax_counts(response):
    if response.get('isError') is not False:
        return None
    data = response.get('structuredContent')
    keys = {'showing_menu_items', 'rename_items', 'enabled_rename_items',
            'properties_items', 'enabled_properties_items'}
    if (not isinstance(data, dict) or set(data) != keys
            or any(type(v) is not str or len(v) > 3 or not v.isascii() or not v.isdecimal()
                   or not 0 <= int(v) <= 160 for v in data.values())):
        raise ValueError('unexpected rename menu inspection result')
    counts = {key: int(value) for key, value in data.items()}
    if not (counts['enabled_rename_items'] <= counts['rename_items']
            and counts['enabled_properties_items'] <= counts['properties_items']
            and counts['rename_items'] + counts['properties_items'] <= counts['showing_menu_items']):
        raise ValueError('inconsistent rename menu inspection counts')
    return counts


def locate_file_menu(png, ocr_root, metrics, *, menu='File'):
    checks = metrics.setdefault('rename_menu_ocr', [])
    for strip in (False, True):
        tsv, width, height = rename_ocr(png, ocr_root, menu_strip=strip)
        counts = {'variant': 'top_strip' if strip else 'full_window'}
        checks.append(counts)
        try:
            point = file_menu_point(tsv, width, min(height, 90) if strip else height, counts, menu=menu)
        except NewDecisionRequired as error:
            counts['rejection'] = str(error)
            if strip:
                raise
        else:
            metrics['rename_menu_before'] = menu_hints(tsv)
            return point


def observe_menu_ax(window):
    observation, frame, _, _ = window._capture()
    reply = window._request('inspect_rename_menu', observation_id=observation)
    counts = menu_ax_counts(reply)
    if counts is None:
        raise NewDecisionRequired('read-only rename menu inspection was refused')
    return frame, counts


def rename_status(doc, owner, identity):
    own = [v for v in doc['views'] if v['pid'] == owner and v['visible']]
    active = [v for v in own if v['activated'] and v['type'] == 'xdg_shell']
    return {'same_compositor': doc['pid'] == identity[0], 'visible_owned_views': len(own),
            'original_active': any(v['id'] == identity[1] for v in active),
            'active_native_children': sum(v['id'] != identity[1] and type(v.get('parent_view_id')) is int
                                          and v['parent_view_id'] == identity[1] for v in active),
            'rename_title_matches': sum(v['title'].strip().casefold() in ('rename', 'rename file', 'rename folder')
                                        for v in active if v['id'] != identity[1])}


def rename_frame_delta(before, after, point):
    """Count changed pixels without exposing the observed image or label location."""
    from PIL import Image, ImageChops

    with Image.open(io.BytesIO(before), formats=['PNG']) as a, Image.open(io.BytesIO(after), formats=['PNG']) as b:
        w, h = a.size
        x, y = point
        if a.size != b.size or not (0 < w*h <= 2*1024*1024 and 0 <= x < w and 0 <= y < h):
            raise ValueError('incompatible rename diagnostic frames')
        changes = ImageChops.difference(a.convert('RGB'), b.convert('RGB'))
    mask = changes.convert('L').point(lambda v: 255 if v > 8 else 0)
    nearby = mask.crop((max(0, x-90), max(0, y-24), min(w, x+91), min(h, y+25)))
    changed = mask.histogram()[255]
    local = nearby.histogram()[255]
    return {'label_changed_pixels': local, 'other_changed_pixels': changed-local}


def probe_name_from_tsv(tsv, width, height, counts):
    words = []
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        if row['level'] != '5' or not row['text'].strip():
            continue
        x, y, w, h = (int(row[key]) for key in ('left', 'top', 'width', 'height'))
        line = tuple(row[key] for key in ('page_num', 'block_num', 'par_num', 'line_num'))
        words.append((x, y, w, h, row['text'], float(row['conf']), line))
    counts['words'] = len(words)
    counts['low_confidence_words'] = sum(not 70 <= word[5] <= 100 for word in words)
    counts['invalid_bounds'] = sum(
        not (0 <= x < x+w <= width and 0 <= y < y+h <= height) for x, y, w, h, *_ in words
    )
    counts['source_matches'] = sum(word[4] == SOURCE for word in words)
    counts['replacement_matches'] = sum(word[4] == PROBE_NAME for word in words)
    counts['split_name_match'] = False
    if not 1 <= len(words) <= 4 or counts['invalid_bounds']:
        return None
    words.sort(key=lambda word: word[0])
    if len(words) > 1:
        if (len({word[6] for word in words}) != 1
                or max(word[1] for word in words) >= min(word[1]+word[3] for word in words)
                or any(not 0 <= right[0]-left[0]-left[2] <= min(left[3], right[3])//2
                       for left, right in zip(words, words[1:]))):
            return None
    name = ''.join(word[4] for word in words)
    counts['split_name_match'] = len(words) > 1 and is_fixture_name(name)
    if counts['low_confidence_words'] or not is_fixture_name(name):
        return None
    return name


def caret_text_bounds(end, home, point):
    """Locate the inline text span from the two observed caret columns."""
    from PIL import Image, ImageChops

    with Image.open(io.BytesIO(end), formats=['PNG']) as a, Image.open(io.BytesIO(home), formats=['PNG']) as b:
        w, h = a.size
        x, y = point
        if a.size != b.size or not (0 < w*h <= 2*1024*1024 and 0 <= x < w and 0 <= y < h):
            raise ValueError('incompatible caret frames')
        diff = ImageChops.difference(a.convert('RGB'), b.convert('RGB')).convert('L')
    mask = diff.point(lambda v: 255 if v > 8 else 0)
    nearby = (max(0, x-90), max(0, y-24), min(w, x+91), min(h, y+25))
    local = mask.crop(nearby)
    changed = local.histogram()[255]
    if not 2 <= changed <= 96 or mask.histogram()[255] != changed:
        raise ValueError('caret changes are not confined to the fixture label')
    runs = []
    for column in range(local.width):
        if local.crop((column, 0, column+1, local.height)).getbbox() is not None:
            if runs and runs[-1][-1] == column-1:
                runs[-1].append(column)
            else:
                runs.append([column])
    if len(runs) != 2 or any(len(run) > 3 for run in runs):
        raise ValueError('two distinct caret columns were not observed')
    box = local.getbbox()
    left, top, right, bottom = (box[0]+nearby[0], box[1]+nearby[1], box[2]+nearby[0], box[3]+nearby[1])
    if not (32 <= right-left <= 160 and 6 <= bottom-top <= 28 and left < x < right):
        raise ValueError('caret span does not bracket the fixture label')
    bounds = (left-4, top-3, right+4, bottom+3)
    if not (0 <= bounds[0] < bounds[2] <= w and 0 <= bounds[1] < bounds[3] <= h):
        raise ValueError('caret crop touches the window boundary')
    return bounds


def read_probe_name(png, point, ocr_root, *, checks=None, caret_bounds=None):
    from PIL import Image, ImageOps

    command, env = ocr_process(ocr_root)
    accepted = set()
    deadline = time.monotonic() + 8
    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        w, h = image.size
        x, y = point
        if not (0 < w*h <= 2*1024*1024 and 0 <= x < w and 0 <= y < h):
            raise ValueError('invalid inline editor observation')
        variants = []
        if caret_bounds is not None:
            left, top, right, bottom = caret_bounds
            if not (0 <= left < x < right <= w and 0 <= top < bottom <= h
                    and right-left <= 168 and bottom-top <= 34 and y-24 <= top < bottom <= y+25):
                raise ValueError('caret crop is outside the fixture label scope')
            variants.extend((('caret_span', caret_bounds, '7', False), ('caret_word', caret_bounds, '8', False)))
        for name, half_height, psm in (('label_area', 22, '7'), ('label_strip', 11, '7'),
                                       ('sparse_label_strip', 11, '11')):
            bounds = (max(0, x-90), max(0, y-half_height), min(w, x+91), min(h, y+half_height+1))
            clipped = (bounds[2]-bounds[0], bounds[3]-bounds[1]) != (181, 2*half_height+1)
            variants.append((name, bounds, psm, clipped))
        for variant, bounds, psm, clipped in variants:
            crop = image.crop(bounds).convert('L')
            gray = ImageOps.autocontrast(crop)
            if variant.startswith('caret_'):
                # A narrow OCR crop needs a quiet border; do not change input geometry.
                gray = ImageOps.expand(gray, border=5, fill=255)
            scaled = gray.resize((gray.width*4, gray.height*4))
            stream = io.BytesIO()
            scaled.save(stream, format='PNG')
            status = {'variant': variant, 'crop_clipped': clipped}
            if checks is not None:
                checks.append(status)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, 8)
            result = subprocess.run([command, 'stdin', 'stdout', '-l', 'eng', '--psm', psm, 'tsv'],
                                    input=stream.getvalue(), capture_output=True, env=env, timeout=remaining, check=True)
            match = probe_name_from_tsv(result.stdout.decode('utf-8'), *scaled.size, status)
            if match is not None:
                accepted.add(match)
    return next(iter(accepted)) if len(accepted) == 1 else None


def verify_probe_caret(control):
    for name in ('end_to_home', 'home_to_end'):
        delta = control[name]
        if delta['other_changed_pixels'] != 0 or not 1 <= delta['label_changed_pixels'] <= 96:
            raise ValueError('caret transition was not confined to the fixture label')
    if control['end_to_end'] != {'label_changed_pixels': 0, 'other_changed_pixels': 0}:
        raise ValueError('ending caret position did not repeat')


def match_caret_samples(first_end, home, second_end, point):
    """Match the same End blink phase across both observed End states."""
    repeated = set(first_end) & set(second_end)
    if not repeated:
        raise ValueError('no identical End frame recurred in the caret samples')
    matches = {}
    for end_frame in dict.fromkeys(reversed(second_end)):
        if end_frame not in repeated:
            continue
        for home_frame in dict.fromkeys(home):
            try:
                bounds = caret_text_bounds(end_frame, home_frame, point)
            except ValueError:
                continue
            matches.setdefault(bounds, (end_frame, home_frame))
    if len(matches) != 1:
        raise ValueError('caret samples did not identify one text span')
    bounds, (end_frame, home_frame) = next(iter(matches.items()))
    return end_frame, home_frame, bounds


def observed_caret_off_frame(first_end, home, second_end, end_on, home_on, bounds):
    """Use a real shared frame for OCR only, never as input authorization."""
    from PIL import Image, ImageChops

    common = set(first_end) & set(home) & set(second_end)
    candidates = []
    left, top, right, bottom = bounds
    for frame in common:
        with Image.open(io.BytesIO(frame), formats=['PNG']) as image:
            observed = image.convert('RGB')
        for active, edge in ((end_on, (right-7, right-4)), (home_on, (left+4, left+7))):
            with Image.open(io.BytesIO(active), formats=['PNG']) as image:
                if image.size != observed.size:
                    break
                diff = ImageChops.difference(observed, image.convert('RGB')).convert('L')
            box = diff.point(lambda value: 255 if value > 8 else 0).getbbox()
            if box is None or not (edge[0] <= box[0] < box[2] <= edge[1]
                                   and top+3 <= box[1] < box[3] <= bottom-3
                                   and 6 <= box[3]-box[1] <= 28):
                break
        else:
            candidates.append(frame)
    return candidates[0] if len(candidates) == 1 else None


def rename_step(window, decide, refusals, *, attempts=4, prepare=None):
    for attempt in range(1, attempts + 1):
        decision = decide if prepare is None else prepare(decide)
        try:
            result = window.step(decision)
        except NewDecisionRequired as error:
            refusals.append(str(error))
            if attempt == attempts:
                raise
            time.sleep(.25)
            continue
        if result != 'queued':
            raise RuntimeError('rename input not confirmed')
        return


def open_edit_menu(window, decide, metrics):
    baseline_counts = None

    def prepare(open_menu):
        nonlocal baseline_counts
        frame, baseline_counts = observe_menu_ax(window)
        metrics['rename_menu_baseline_attempts'] = metrics.get('rename_menu_baseline_attempts', 0) + 1
        metrics['rename_menu_ax_last_baseline'] = baseline_counts

        def same_frame(png):
            if png != frame:
                raise NewDecisionRequired('file manager image changed after menu baseline inspection')
            return open_menu(png)

        return same_frame

    # A baseline refusal aborts. A pre-input refusal refreshes the baseline
    # before retrying; ambiguous delivery never reaches the retry handler.
    rename_step(window, decide, metrics.setdefault('rename_begin_refusals', []), prepare=prepare)
    metrics['rename_menu_ax_before'] = baseline_counts


def rename_escape_control(window, snapshot, owner, identity, point, selected, editing, metrics, *,
                          caret=False, probe_character=False, ocr_root=None, commit_probe=False,
                          target_name=PROBE_NAME):
    """Compare reversible editing states, optionally testing one uncommitted character."""
    if probe_character and not caret:
        raise ValueError('character probe requires a caret comparison')
    if commit_probe and not probe_character:
        raise ValueError('commit requires the character probe')
    if target_name not in TARGETS:
        raise ValueError('replacement name outside the fixture scope')
    def check_window():
        state = rename_status(snapshot(), owner, identity)
        if not (state['same_compositor'] and state['original_active'] and state['visible_owned_views'] == 1):
            raise RuntimeError('rename comparison lost its original active window')

    def guarded_key(reference, key, *, exact=False):
        def decide(png):
            check_window()
            if ((exact and png != reference)
                    or (not exact and rename_frame_delta(reference, png, point)['label_changed_pixels'] > 24)):
                raise NewDecisionRequired('rename label changed before comparison key')
            return {'tool': 'press_key', 'key': key}
        rename_step(window, decide, metrics.setdefault('rename_comparison_refusals', []))

    reference = editing
    if caret:
        frames = []
        samples = []
        for key in ('End', 'Home', 'End'):
            guarded_key(reference, key)
            time.sleep(.15)
            check_window()
            reference = window.observe()
            frames.append(reference)
            if probe_character:
                reads = [reference]
                # Collect both blink phases without replaying the key.
                for _ in range(3):
                    time.sleep(.18)
                    check_window()
                    reads.append(window.observe())
                samples.append(reads)
                # The last read is the reference for the next navigation key.
                reference = reads[-1]
        end, home, end_again = frames
        metrics['rename_caret_control'] = {
            'editing_to_end': rename_frame_delta(editing, end, point),
            'end_to_home': rename_frame_delta(end, home, point),
            'home_to_end': rename_frame_delta(home, end_again, point),
            'end_to_end': rename_frame_delta(end, end_again, point),
        }
    probe_error = None
    if probe_character:
        metrics['rename_probe_caret_sample_counts'] = [len(reads) for reads in samples]
        end, home, bounds = match_caret_samples(*samples, point)
        reference = end
        delta = rename_frame_delta(end, home, point)
        metrics['rename_probe_matched_caret_control'] = {
            'end_to_home': delta,
            'home_to_end': rename_frame_delta(home, end, point),
            'end_to_end': rename_frame_delta(end, end, point),
        }
        verify_probe_caret(metrics['rename_probe_matched_caret_control'])
        metrics['rename_probe_caret_crop'] = {'width': bounds[2]-bounds[0], 'height': bounds[3]-bounds[1]}
        off = observed_caret_off_frame(*samples, end, home, bounds)
        metrics['rename_probe_original_caret_off'] = off is not None
        metrics['rename_probe_original_ocr'] = []
        metrics['rename_probe_original_seen'] = read_probe_name(
            off if off is not None else reference, point, ocr_root,
            checks=metrics['rename_probe_original_ocr'], caret_bounds=bounds) == SOURCE
        if not metrics['rename_probe_original_seen']:
            raise ValueError('inline editor source name was not independently readable')
        guarded_key(reference, 'Shift+Left', exact=True)
        time.sleep(.15)
        check_window()
        marked = window.observe()
        delta = rename_frame_delta(reference, marked, point)
        metrics['rename_probe_selection_delta'] = delta
        if delta['label_changed_pixels'] < 30 or delta['other_changed_pixels'] != 0:
            raise ValueError('observed selection did not change only within the fixture label')
        guarded_key(marked, target_name[-1], exact=True)
        metrics['rename_probe_character_queued'] = True
        time.sleep(.15)
        check_window()
        reference = window.observe()
        try:
            metrics['rename_probe_replacement_ocr'] = []
            metrics['rename_probe_replacement_seen'] = read_probe_name(
                reference, point, ocr_root, checks=metrics['rename_probe_replacement_ocr'], caret_bounds=bounds) == target_name
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            probe_error = error
        if commit_probe and metrics.get('rename_probe_replacement_seen') is True:
            metrics['rename_phase'] = 'commit'
            guarded_key(reference, 'Return', exact=True)
            metrics['rename_commit_queued'] = True
            return
    guarded_key(reference, 'Escape')
    time.sleep(.35)
    check_window()
    escaped = window.observe()
    compare = metrics['rename_escape_control'] = {
        'editing_to_escape': rename_frame_delta(editing, escaped, point),
        'selected_to_escape': rename_frame_delta(selected, escaped, point),
    }
    started = rename_frame_delta(selected, editing, point)['label_changed_pixels']
    restored = compare['selected_to_escape']['label_changed_pixels']
    if probe_character:
        if probe_error is not None:
            raise RuntimeError('replacement readback failed after cancellation') from probe_error
        if not metrics.get('rename_probe_replacement_seen') or restored != 0 or compare['selected_to_escape']['other_changed_pixels'] != 0:
            raise ValueError('replacement or cancellation readback not verified')
        metrics['rename_probe_cancel_verified'] = True
        return
    if started < 100 or restored * 4 > started:
        return
    guarded_key(escaped, 'F2')
    time.sleep(.35)
    check_window()
    reopened = window.observe()
    compare['editing_to_reopen'] = rename_frame_delta(editing, reopened, point)
    compare['escape_to_reopen'] = rename_frame_delta(escaped, reopened, point)
    guarded_key(reopened, 'Escape')


def rename_field_counts(response):
    if response.get('isError') is not False:
        return None
    hints = response.get('structuredContent')
    expected = {'focused_nodes', 'focused_text_interfaces', 'focused_text_roles',
                'focused_editable_roles', 'editable_text_roles',
                'focused_editable_fields', 'source_name_matches'}
    if (not isinstance(hints, dict) or set(hints) != expected
            or any(type(v) is not str or len(v) > 3 or not v.isascii() or not v.isdecimal()
                   or not 0 <= int(v) <= 160 for v in hints.values())):
        raise ValueError('unexpected rename field inspection result')
    counts = {key: int(value) for key, value in hints.items()}
    if not (counts['source_name_matches'] <= counts['focused_editable_fields'] <= counts['focused_editable_roles']
            <= min(counts['editable_text_roles'], counts['focused_text_roles'])
            and max(counts['focused_text_roles'], counts['focused_text_interfaces']) <= counts['focused_nodes']):
        raise ValueError('inconsistent rename field inspection counts')
    return counts


def rename_diagnostic(root, env, call, snapshot, spawn, *, runner, ocr_root, trial, metrics,
                      inspect_field=False, inspect_properties=None, inspect_menu=False, probe_character=False,
                      commit_probe=False, policy=None):
    if policy is not None and not commit_probe:
        raise ValueError('rename model requires the audited commit path')
    if commit_probe and not probe_character:
        raise ValueError('commit requires the character probe')
    if probe_character and not inspect_field:
        raise ValueError('character probe requires the rename field diagnostic')
    if sum((inspect_field, inspect_properties is not None, inspect_menu)) > 1:
        raise ValueError('rename diagnostic paths must be isolated')
    if env.get('WLR_BACKENDS') != 'headless' or Path(env['HOME']).parent != root:
        raise ValueError('rename requires a private headless session')
    info = runner.lstat()
    if (runner.name != 'k3_offline.py' or runner.resolve(strict=True) != runner or info.st_uid != 0
            or info.st_mode & 0o022 or not stat.S_ISREG(info.st_mode)):
        raise ValueError('rename requires a trusted frozen runner')
    run = root / f'rename-{trial}'
    workspace = run / 'workspace'

    def evaluate(action):
        # The frozen runner imports its sibling k3_calc; isolated mode would
        # remove the runner directory from sys.path. Ignore Python env instead.
        result = subprocess.run([sys.executable, '-E', '-s', '-B', runner, action, 'rename', str(trial), run],
                                env={'PATH': '/usr/bin:/bin', 'HOME': env['HOME'], 'TMPDIR': str(root)},
                                capture_output=True, text=True, timeout=15)
        if result.returncode not in ((0, 1) if action == 'score' else (0,)):
            raise RuntimeError('frozen rename fixture failed')
        result_json = json.loads(result.stdout)
        if action == 'score' and result_json.get('passed') is not (result.returncode == 0):
            raise RuntimeError('inconsistent frozen rename score')
        return result_json

    metrics['rename_phase'] = 'prepare'
    setup = evaluate('prepare')
    if (tuple(setup.get(k) for k in ('suite', 'task', 'trial', 'app', 'open')) !=
            ('public-json-offline-v1', 'rename', trial, 'pcmanfm-qt', str(workspace))
            or evaluate('score') != {'passed': False, 'reason': 'workspace_mismatch'}):
        raise RuntimeError('unexpected frozen rename baseline')
    qt = dict(env, QT_QPA_PLATFORM='wayland', QT_LINUX_ACCESSIBILITY_ALWAYS_ON='1',
              QT_WAYLAND_DISABLE_WINDOWDECORATION='1', GIO_USE_VFS='local')
    if inspect_menu:
        qt.update(LANG='C.UTF-8', LC_ALL='C.UTF-8', LANGUAGE='en_US:en')
    with ExitStack() as stack:
        metrics['rename_phase'] = 'open'
        proc = spawn(stack, ['/usr/bin/pcmanfm-qt', str(workspace)], qt, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, stop_timeout=6)
        identity = _wait_directory(proc, snapshot, workspace)
        window = ControlledWindow(call, proc.pid, compositor_pid=identity[0], view_id=identity[1])
        metrics['operation_ms'] = window.operation_ms
        metrics['rename_phase'] = 'select'
        point = before = None
        model_plan = None
        target_name = PROBE_NAME

        def choose(png):
            nonlocal before, point, model_plan, target_name
            point = locate_rename(png, ocr_root, metrics.setdefault('rename_ocr', {}))
            if policy is not None:
                if model_plan is None:
                    # locate_rename verifies both exact labels on this bound frame.
                    model_plan = rename_plan(json.dumps(policy.decide(list(VISIBLE))))
                    metrics['rename_plan'] = model_plan
                # A pre-input retry must re-identify both labels, but the
                # model decision depends only on this unchanged label set.
                if model_plan['source'] != SOURCE:
                    raise ValueError('model selected a non-directory fixture entry')
                target_name = model_plan['target']
            before = label_state(png, point)
            return {'tool': 'click', 'x': point[0], 'y': point[1]}

        try:
            rename_step(window, choose, metrics.setdefault('rename_select_refusals', []))
        finally:
            if policy is not None:
                metrics['rename_model'] = policy.model
                metrics['rename_inference_ms'] = list(policy.inference_ms)
                metrics['rename_decision_ms'] = list(window.model_ms)
        time.sleep(.35)
        selected = None
        pre_f2 = None
        if inspect_menu:
            metrics['rename_phase'] = 'inspect_menu'
            metrics['rename_menu_target'] = 'Edit'

        def begin(png):
            nonlocal selected, pre_f2
            current = label_state(png, point)
            if current[0] != before[0]:
                raise RuntimeError('file manager resized before F2')
            if current == before:
                selected = None
                raise NewDecisionRequired('rename item selection did not visibly change')
            if current != selected:
                selected = current
                raise NewDecisionRequired('waiting for selected label to settle')
            pre_f2 = png
            if inspect_menu:
                x, y = locate_file_menu(png, ocr_root, metrics, menu='Edit')
                return {'tool': 'click', 'x': x, 'y': y}
            return {'tool': 'press_key', 'key': 'Alt+Return' if inspect_properties is not None else 'F2'}

        if inspect_menu:
            open_edit_menu(window, begin, metrics)
        else:
            rename_step(window, begin, metrics.setdefault('rename_begin_refusals', []))
        metrics['rename_phase'] = 'inspect'
        time.sleep(.35)
        metrics['rename_window_status'] = rename_status(snapshot(), proc.pid, identity)
        if inspect_menu:
            metrics['rename_phase'] = 'inspect_menu'
            # No other view or fallback capture is requested for a popup.
            frame, counts = observe_menu_ax(window)
            metrics['rename_menu_ax'] = counts
            metrics['rename_menu_ax_delta'] = {
                key: value - metrics['rename_menu_ax_before'][key] for key, value in counts.items()
            }
            tsv, _, _ = rename_ocr(frame, ocr_root)
            metrics['rename_menu_after'] = menu_hints(tsv)
        elif inspect_properties is not None:
            metrics['rename_phase'] = 'inspect_properties'
            metrics['rename_properties_hints'] = rename_field_counts(inspect_properties())
        elif inspect_field:
            status = metrics['rename_window_status']
            if not status['same_compositor'] or not status['original_active'] or status['visible_owned_views'] != 1:
                raise RuntimeError('original file manager view was not uniquely active; no inspection')
            observation, post_f2, _, _ = window._capture()
            metrics['rename_frame_delta'] = rename_frame_delta(pre_f2, post_f2, point)
            response = window._request('inspect_rename_field', observation_id=observation)
            counts = rename_field_counts(response)
            if counts is None:
                metrics['rename_field_inspection_refused'] = True
            else:
                metrics['rename_field_hints'] = counts
            metrics['rename_phase'] = 'escape_control'
            rename_escape_control(window, snapshot, proc.pid, identity, point, pre_f2, post_f2, metrics,
                                  caret=True, probe_character=probe_character, ocr_root=ocr_root,
                                  commit_probe=commit_probe, target_name=target_name)
            if commit_probe:
                if metrics.get('rename_commit_queued') is not True:
                    raise RuntimeError('rename commit was not acknowledged')
                deadline = time.monotonic() + 4
                while time.monotonic() < deadline:
                    status = rename_status(snapshot(), proc.pid, identity)
                    if not (status['same_compositor'] and status['original_active'] and status['visible_owned_views'] == 1):
                        raise RuntimeError('original file manager did not stay active after commit')
                    if ((workspace / target_name).is_dir() and not os.path.lexists(workspace / SOURCE)):
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError('rename commit effect was not observed; no retry')
    metrics['rename_phase'] = 'score'
    return {'task': 'rename', 'trial': trial, 'file_score': evaluate('score'), 'operation_ms': window.operation_ms}
