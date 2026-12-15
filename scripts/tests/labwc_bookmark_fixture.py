"""Diagnose Chromium bookmark placement on the unchanged public fixture."""

import contextlib
import csv
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

from labwc_files_fixture import _press, _wait_closed
from labwc_mcp_client import ControlledWindow, NewDecisionRequired


def locations(document, url):
    roots = document['roots']
    if set(roots) != {'bookmark_bar', 'other', 'synced'}:
        raise ValueError('unexpected bookmark roots')
    return {name: sum(item.get('type') == 'url' and item.get('url') == url
                      for item in root['children']) for name, root in roots.items()}


def read_profile(path):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        limit = 1024 * 1024
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or not 0 < info.st_size <= limit):
            raise ValueError('unexpected bookmark file')
        raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError('oversized bookmark file')
        return json.loads(raw)


def wait_chromium(proc, snapshot, *, title='Orders', seconds=14, status=None):
    titles = (title,) if isinstance(title, str) else title
    pattern = None if titles is None else r'(?:' + '|'.join(map(re.escape, titles)) + r')(?: - .+)?'
    deadline = time.monotonic() + seconds
    while proc.poll() is None and time.monotonic() < deadline:
        doc = snapshot()
        owned = [v for v in doc['views'] if v['pid'] == proc.pid]
        views = [v for v in owned if v['visible']]
        matching = [v for v in views if v['type'] == 'xdg_shell'
                    and (pattern is None or re.fullmatch(pattern, v['title']))]
        active = [v for v in matching if v['activated']]
        if status is not None:
            status.update(owned_views=len(owned), visible_views=len(views), matching_views=len(matching),
                          active_matching_views=len(active))
        if len(views) == len(active) == 1:
            return doc['pid'], views[0]['id']
        time.sleep(0.1)
    raise RuntimeError(f'no unique active Chromium fixture page; exit={proc.poll()}')


def enable_private_a11y(env):
    if (env.get('GSETTINGS_BACKEND') != 'memory' or env.get('WLR_BACKENDS') != 'headless'
            or not env.get('DBUS_SESSION_BUS_ADDRESS', '').startswith('unix:')):
        raise RuntimeError('bookmark fixture requires a private memory-backed accessibility bus')
    call = ['/usr/bin/gdbus', 'call', '--session', '--dest', 'org.a11y.Bus',
            '--object-path', '/org/a11y/bus', '--method']
    status = ['org.a11y.Status', 'IsEnabled']
    subprocess.run([*call, 'org.freedesktop.DBus.Properties.Set', *status, '<true>'],
                   env=env, check=True, capture_output=True, timeout=5)
    current = subprocess.check_output([*call, 'org.freedesktop.DBus.Properties.Get', *status],
                                      env=env, timeout=5, text=True).strip()
    if current != '(<true>,)':
        raise RuntimeError('private accessibility bus did not enable accessibility')


def destination_probe_steps(placement):
    if placement == {'bookmark_bar': 0, 'other': 1, 'synced': 0}:
        return ('Tab', 'Home', 'Return')
    if placement == {'bookmark_bar': 1, 'other': 0, 'synced': 0}:
        return ()
    raise RuntimeError('unexpected bookmark placement before directory navigation')


def english_chromium_environment(argv, env):
    # The manager's label checks use the English translation. Limit the
    # locale change to this one browser process, not the session or profile.
    return [*argv[:-1], '--lang=en-US', argv[-1]], dict(env, LANG='C.UTF-8',
                                                       LC_ALL='C.UTF-8', LANGUAGE='en_US:en')


def manager_label(tsv, label, width, height, *, sidebar=False, status=None, weak_boxes=None):
    words = label.casefold().split()
    if not words:
        raise ValueError('expected a nonempty bookmark manager label')
    lines = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        if row['level'] == '5' and row['text'].strip():
            key = tuple(row[k] for k in ('page_num', 'block_num', 'par_num', 'line_num'))
            lines.setdefault(key, []).append(row)
    matches = []
    counts = dict(exact=0, low_confidence=0, invalid_geometry=0, outside_pane=0, accepted=0)
    for rows in lines.values():
        for i in range(len(rows) - len(words) + 1):
            chunk = rows[i:i + len(words)]
            if [row['text'].casefold() for row in chunk] != words:
                continue
            counts['exact'] += 1
            boxes = [tuple(int(row[k]) for k in ('left', 'top', 'width', 'height')) for row in chunk]
            if any(x < 0 or y < 0 or w < 1 or h < 1 or x+w > width*3 or y+h > height*3
                   for x, y, w, h in boxes):
                counts['invalid_geometry'] += 1
                continue
            in_pane = (all(x + w < width for x, _, w, _ in boxes) if sidebar
                       else all(x >= width for x, _, _, _ in boxes))
            if any(not 65 <= float(row['conf']) <= 100 for row in chunk):
                counts['low_confidence'] += 1
                if weak_boxes is not None and in_pane and len(boxes) == 1:
                    weak_boxes.extend(boxes)
                continue
            x, y, w, h = boxes[0]
            point = ((2*x+w)//6, (2*y+h)//6)
            if in_pane:
                matches.append(point)
            else:
                counts['outside_pane'] += 1
    counts['accepted'] = len(matches)
    if status is not None:
        status[label] = counts
    if len(matches) != 1:
        raise NewDecisionRequired('bookmark manager label unavailable or ambiguous: ' + label)
    return matches[0]


def manager_destination(tsv, width, height, label, *, sidebar=False, status=None):
    # Chromium's native title can differ by build and locale. Require both
    # manager controls in its sidebar before using any picture for an action.
    locations = {}
    required = {'Bookmarks bar': True, 'Other bookmarks': True}
    if label in required and not sidebar:
        raise ValueError('bookmark manager sidebar control requires a sidebar match')
    required[label] = sidebar
    first_failure = None
    for text, in_sidebar in required.items():
        try:
            locations[text] = manager_label(tsv, text, width, height, sidebar=in_sidebar, status=status)
        except NewDecisionRequired as error:
            if first_failure is None:
                first_failure = error
    if first_failure is not None:
        raise first_failure
    bar, other = locations['Bookmarks bar'], locations['Other bookmarks']
    if not bar[1] < other[1]:
        raise NewDecisionRequired('bookmark manager sidebar order is ambiguous')
    return locations[label]


def manager_folder_heading(tsv, heading, width, height, *, status=None):
    # A matching sidebar label alone does not identify the open folder.
    # Keep the two counts separate when a later check reads the sidebar.
    counts = {}
    try:
        return manager_label(tsv, heading, width, height, status=counts)
    finally:
        if status is not None and heading in counts:
            status['content_heading:' + heading] = counts[heading]


def manager_screen_hints(tsv):
    """Report fixed hints, not OCR text. Never use hints to authorize input."""
    expected = {
        'manager_search': ('search bookmarks',),
        'restore_prompt': ('restore pages', 'restore tabs', 'did not shut down correctly'),
        'new_tab': ('new tab',),
        'load_error': ('this site can’t be reached', "this site can't be reached", 'err_',),
    }
    lines = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        if row['level'] == '5' and row['text'].strip():
            key = tuple(row[k] for k in ('page_num', 'block_num', 'par_num', 'line_num'))
            lines.setdefault(key, []).append(row['text'].casefold())
    text = [' '.join(words) for words in lines.values()]
    return {'recognized_words': sum(map(len, lines.values())),
            **{name: any(phrase in line for phrase in phrases for line in text)
               for name, phrases in expected.items()}}


def manager_drag_action(tsv, width, height, *, status=None):
    source = manager_destination(tsv, width, height, 'Orders', status=status)
    target = manager_label(tsv, 'Bookmarks bar', width, height, sidebar=True)
    return dict(tool='drag', from_x=source[0], from_y=source[1], to_x=target[0], to_y=target[1])


def manager_step(window, label, ocr_root, *, sidebar=False, key=None, status=None,
                 require_heading=None, drag=False):
    from PIL import Image, ImageOps
    from labwc_copies_fixture import ocr_process

    def decide(png):
        labels = {}
        with Image.open(io.BytesIO(png), formats=['PNG']) as img:
            width, height = img.size
            if not 0 < width * height <= 2 * 1024 * 1024:
                raise ValueError('unexpected bookmark manager screenshot size')
            scaled = img.convert('RGB').resize((width*3, height*3))
        executable, env = ocr_process(ocr_root)

        def recognize(mode, image=scaled):
            stream = io.BytesIO()
            image.save(stream, format='PNG')
            result = subprocess.run([executable, 'stdin', 'stdout', '-l', 'eng', '--psm', mode, 'tsv'],
                                    input=stream.getvalue(), capture_output=True, timeout=6, check=True, env=env)
            return result.stdout.decode()

        tsv = recognize('11')
        retry_labels = {}
        crop_confirmed = False
        try:
            if drag:
                return manager_drag_action(tsv, width, height, status=labels)
            if require_heading is not None:
                manager_folder_heading(tsv, require_heading, width, height, status=labels)
            try:
                x, y = manager_destination(tsv, width, height, label, sidebar=sidebar, status=labels)
            except NewDecisionRequired:
                if not retry_short_label(labels, label):
                    raise
                # Re-run the recognition of the same pinned image, with a
                # different segmentation but the same acceptance thresholds.
                alternate = recognize('3')
                try:
                    x, y = manager_destination(alternate, width, height, label, sidebar=sidebar,
                                               status=retry_labels)
                except NewDecisionRequired:
                    if key != 'Ctrl+v' or label != 'Start' or sidebar:
                        raise
                    region = weak_start_region(tsv, width, height) or weak_start_region(alternate, width, height)
                    if region is None:
                        raise
                    crop = ImageOps.autocontrast(scaled.crop(region).convert('L'))
                    crop = ImageOps.expand(crop, border=18, fill=255)
                    crop_confirmed = exact_start_word(recognize('8', crop), *crop.size)
                    if not crop_confirmed:
                        raise
        finally:
            if status is not None:
                status.append({'width': width, 'height': height, 'labels': labels,
                               'screen_hints': manager_screen_hints(tsv), 'retry_labels': retry_labels,
                               'crop_confirmed': crop_confirmed})
        if key is not None:
            return {'tool': 'press_key', 'key': key}
        return {'tool': 'click', 'x': x, 'y': y}

    for attempt in range(4):
        try:
            if window.step(decide) != 'queued':
                raise RuntimeError('bookmark manager action was not queued')
            return
        except NewDecisionRequired:
            if attempt == 3:
                raise
            time.sleep(.25)


def retry_short_label(labels, label):
    if label != 'Start':
        return False
    return (all(labels.get(control, {}).get('accepted') == 1
                for control in ('Bookmarks bar', 'Other bookmarks'))
            and labels.get(label, {}).get('accepted') == 0
            and labels.get(label, {}).get('exact', 2) <= 1)


def weak_start_region(tsv, width, height):
    # The crop may refine a unique word reading, but cannot establish the
    # page identity or substitute for manager layout verification.
    try:
        manager_destination(tsv, width, height, 'Bookmarks bar', sidebar=True)
    except NewDecisionRequired:
        return None
    labels, candidates = {}, []
    try:
        manager_label(tsv, 'Start', width, height, status=labels, weak_boxes=candidates)
    except NewDecisionRequired:
        if (not retry_short_label({**labels, 'Bookmarks bar': {'accepted': 1},
                                   'Other bookmarks': {'accepted': 1}}, 'Start')
                or len(candidates) != 1):
            return None
        x, y, w, h = candidates[0]
        if not 10 <= w <= 180 or not 10 <= h <= 90:
            return None
        return max(width, x-9), max(0, y-9), min(width*3, x+w+9), min(height*3, y+h+9)
    return None


def exact_start_word(tsv, width, height):
    words = [row for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE)
             if row['level'] == '5' and row['text'].strip()]
    if len(words) != 1 or words[0]['text'].casefold() != 'start':
        return False
    row = words[0]
    x, y, w, h = (int(row[k]) for k in ('left', 'top', 'width', 'height'))
    return 65 <= float(row['conf']) <= 100 and 0 <= x < x+w <= width and 0 <= y < y+h <= height


def move_saved_bookmark(perform, await_placement, *, drag=False):
    source_only = {'bookmark_bar': 0, 'other': 1, 'synced': 0}
    both = {'bookmark_bar': 1, 'other': 1, 'synced': 0}
    destination_only = {'bookmark_bar': 1, 'other': 0, 'synced': 0}
    await_placement(source_only)
    perform('choose_other_bookmarks', 'Other bookmarks', sidebar=True)
    if drag:
        perform('drag_saved_page', 'Orders', drag=True)
        await_placement(destination_only)
        return
    perform('select_saved_page', 'Orders')
    perform('copy_saved_page', 'Orders', key='Ctrl+c')
    perform('choose_bookmark_bar', 'Bookmarks bar', sidebar=True)
    perform('paste_saved_page', 'Bookmarks bar', sidebar=True, key='Ctrl+v',
            require_heading='Bookmarks bar')
    await_placement(both)
    perform('return_to_other_bookmarks', 'Other bookmarks', sidebar=True)
    perform('select_original_page', 'Orders', require_heading='Other bookmarks')
    await_placement(both)
    perform('remove_original_page', 'Orders', key='Delete', require_heading='Other bookmarks')
    await_placement(destination_only)


def inspect_manager_controls(window, metrics):
    reply = window._request('inspect_bookmark_manager', **window._pin)
    if reply.get('isError') is not False:
        raise NewDecisionRequired('bookmark manager inspection refused')
    evidence = reply.get('structuredContent')
    controls = ('organize', 'add_bookmark', 'add_folder')
    statuses = {'matched', 'no_document', 'document_ambiguous', 'document_interface_unavailable',
                'document_attributes_unavailable', 'document_url_missing', 'document_url_mismatch',
                'document_changed', 'checked', 'ax_timeout', 'ax_budget', 'ax_identity', 'ax_parent',
                'ax_node_state', 'ax_nested_window', 'ax_children'}
    safe = {'document_status', 'controls_status', 'bookmark_bar_selected'}
    for control in controls:
        safe.update((control + '_count', control + '_bounds', control + '_focused'))
    if not isinstance(evidence, dict) or not set(evidence) <= safe or 'document_status' not in evidence:
        raise ValueError('unexpected bookmark manager evidence')
    for key, value in evidence.items():
        if type(value) is not str or (key.endswith('_status') and value not in statuses):
            raise ValueError('unexpected bookmark manager status')
        if (key.endswith(('_count', '_focused')) or key == 'bookmark_bar_selected') and (
                not re.fullmatch(r'[0-9]{1,3}', value) or int(value) > 128):
            raise ValueError('unexpected bookmark manager count')
        if key.endswith('_bounds') and not re.fullmatch(r'[0-9]{1,4}(?:,[0-9]{1,4}){5}', value):
            raise ValueError('unexpected bookmark manager bounds')
    for control in controls:
        if int(evidence.get(control + '_focused', '0')) > int(evidence.get(control + '_count', '0')):
            raise ValueError('bookmark manager focus count exceeds its control count')
    metrics.setdefault('bookmark_manager_controls', []).append(evidence)
    return evidence


def manager_control_point(evidence, control, width, height):
    if (evidence.get('document_status') != 'matched' or evidence.get('controls_status') != 'checked'
            or evidence.get(control + '_count') != '1' or control + '_bounds' not in evidence):
        raise NewDecisionRequired('bookmark manager control was not uniquely located')
    x, y, w, h, vw, vh = map(int, evidence[control + '_bounds'].split(','))
    if (vw, vh) != (width, height) or not (0 <= x < x+w <= width and 0 <= y < y+h <= height):
        raise NewDecisionRequired('bookmark manager bounds do not match the observed image')
    return x + w // 2, y + h // 2


def wait_manager_destination(inspect, *, selected=False, pause=time.sleep):
    """Wait through manager startup or selection repaint without sending input."""
    for attempt in range(8):
        try:
            evidence = inspect()
        except NewDecisionRequired:
            pass
        else:
            if (evidence.get('document_status') == 'matched' and evidence.get('controls_status') == 'checked'
                    and evidence.get('bookmark_bar_selected') in ('0', '1')
                    and (not selected or evidence['bookmark_bar_selected'] == '1')):
                return evidence
        if attempt < 7:
            pause(.25)
    raise NewDecisionRequired('bookmark manager destination could not be verified in the same window')


def manager_organize_key(evidence):
    if (evidence.get('document_status') != 'matched' or evidence.get('controls_status') != 'checked'
            or evidence.get('organize_count') != '1' or evidence.get('organize_focused') not in ('0', '1')
            or evidence.get('add_bookmark_count') != '0' or evidence.get('add_folder_count') != '0'):
        raise NewDecisionRequired('bookmark manager is not ready for Organize navigation')
    return 'Return' if evidence['organize_focused'] == '1' else 'Tab'


def manager_add_key(evidence, target):
    if target not in ('add_bookmark', 'add_folder'):
        raise ValueError('unrecognized bookmark add action')
    other = 'add_folder' if target == 'add_bookmark' else 'add_bookmark'
    if (evidence.get('document_status') != 'matched' or evidence.get('controls_status') != 'checked'
            or any(evidence.get(control + '_count') != '1' for control in (target, other))
            or (evidence.get(target + '_focused'), evidence.get(other + '_focused')) not in (('1', '0'), ('0', '1'))):
        raise NewDecisionRequired('one verified add action must own focus')
    if evidence[target + '_focused'] == '1':
        return 'Return'
    return 'Down' if target == 'add_folder' else 'Up'


def queue_manager_add(window, target, metrics, *, model_image=None, pause=time.sleep):
    """Exercise an observed menu item, but never fill or submit the editor."""
    moved = False
    for attempt in range(6):
        try:
            observed = window.observe()
            if not moved and model_image is not None and observed != model_image:
                raise ValueError('bookmark action menu changed after model decision')
            key = manager_add_key(inspect_manager_controls(window, metrics), target)
            if moved and key != 'Return':
                raise ValueError('arrow key did not focus the expected manager action')

            def decide(fresh):
                if fresh != observed:
                    raise NewDecisionRequired('bookmark manager image changed after menu inspection')
                return {'tool': 'press_key', 'key': key}

            window.step(decide)
        except NewDecisionRequired:
            if attempt == 5:
                raise
        else:
            if key == 'Return':
                metrics['bookmark_add_action_queued'] = target
                return
            moved = True
        pause(.2)
    raise RuntimeError('bookmark add action not queued within retry budget')


def inspect_manager_editor(image, ocr_root):
    # Record only fixed words from the same bound browser window.
    from labwc_export_fixture import export_browser_rows

    labels = {' '.join(row[0].casefold().strip().rstrip(':').split()) for row in export_browser_rows(image, ocr_root)}
    return {name: name in labels for name in ('add folder', 'add bookmark', 'name', 'url', 'cancel', 'save')}


def inspect_manager_editor_focus(window, expected_url=None):
    extra_args = {} if expected_url is None else {'expected_url': expected_url}
    reply = window._request('inspect_bookmark_editor', **window._pin, **extra_args)
    if reply.get('isError') is not False:
        raise NewDecisionRequired('bookmark editor inspection refused')
    evidence = reply.get('structuredContent')
    counts = {f'{field}_{measure}' for field in ('name', 'url', 'save', 'cancel')
              for measure in ('count', 'enabled', 'focused')}
    statuses = {'matched', 'no_document', 'document_ambiguous', 'document_interface_unavailable',
                'document_attributes_unavailable', 'document_url_missing', 'document_url_mismatch',
                'document_changed', 'checked', 'dialog_not_unique', 'unrecognized_dialog', 'ax_timeout',
                'ax_budget', 'ax_identity', 'ax_parent', 'ax_node_state', 'ax_nested_window', 'ax_children'}
    extra = {'bookmark_bar_selected', 'folder_name_matches'}
    match_flags = {'folder_name_matches'}
    if expected_url is not None:
        match_flags.update(('page_name_matches', 'page_url_matches'))
        extra.update(match_flags)
    allowed = counts | {'document_status', 'editor_status', 'editor_kind', 'visible_dialogs'} | extra
    if not isinstance(evidence, dict) or not set(evidence) <= allowed or 'document_status' not in evidence:
        raise ValueError('unexpected bookmark editor evidence')
    for key, value in evidence.items():
        if type(value) is not str:
            raise ValueError('unexpected bookmark editor value')
        if key.endswith('_status') and value not in statuses:
            raise ValueError('unexpected bookmark editor status')
        if key in counts | {'visible_dialogs', 'bookmark_bar_selected'} and (not re.fullmatch(r'[0-9]{1,3}', value) or int(value) > 128):
            raise ValueError('unexpected bookmark editor count')
        if key == 'editor_kind' and value not in ('folder', 'bookmark'):
            raise ValueError('unexpected bookmark editor kind')
        if key in match_flags and value not in ('true', 'false'):
            raise ValueError('unexpected bookmark editor match flag')
    if evidence.get('editor_status') == 'checked':
        if (set(evidence) != allowed or evidence['document_status'] != 'matched'
                or evidence['visible_dialogs'] != '1'):
            raise ValueError('incomplete bookmark editor focus evidence')
        for field in ('name', 'url', 'save', 'cancel'):
            if not int(evidence[field+'_focused']) <= int(evidence[field+'_enabled']) <= int(evidence[field+'_count']):
                raise ValueError('inconsistent bookmark editor focus evidence')
    elif set(evidence) & (counts | {'editor_kind'} | extra):
        raise ValueError('unexpected partial bookmark editor focus evidence')
    return evidence


def folder_editor_key(evidence, key, *, destination_verified=False):
    required = dict(document_status='matched', editor_status='checked', editor_kind='folder',
                    visible_dialogs='1', name_count='1', name_enabled='1', url_count='0')
    if (destination_verified is not True or evidence.get('bookmark_bar_selected') not in ('0', '1')
            or any(evidence.get(k) != v for k, v in required.items())):
        raise ValueError('folder editor or its target Bookmarks bar is not verified')
    if key == 'Return':
        if any(evidence.get(k) != v for k, v in dict(folder_name_matches='true', save_count='1',
                                                     save_enabled='1', save_focused='1').items()):
            raise ValueError('Save focus or exact folder name is not verified')
    elif key == 'Tab':
        if evidence.get('folder_name_matches') != 'true' or evidence.get('save_enabled') != '1' or not (
                evidence.get('name_focused') == '1' or evidence.get('cancel_focused') == '1'):
            raise ValueError('folder editor is not ready for bounded Save navigation')
    elif key in ('Ctrl+a', 'Shift+F', *'avorites'):
        if evidence.get('name_focused') != '1':
            raise ValueError('folder name field is not focused')
    else:
        raise ValueError('unexpected folder editor key')
    return key


def submit_manager_folder(observed_editor, send, metrics):
    metrics['bookmark_phase'] = 'submit_folder_editor'
    tabs, refreshes = 0, 0
    while True:
        try:
            image, evidence = observed_editor()
            metrics['bookmark_folder_submission_evidence'] = evidence
            key = 'Return' if evidence.get('save_focused') == '1' else 'Tab'
            if key == 'Tab' and tabs == 3:
                raise ValueError('folder editor did not reach the Save button')
            send(key, image, evidence)
        except NewDecisionRequired:
            if refreshes == 6:
                raise
            refreshes += 1
            metrics['bookmark_folder_submit_refreshes'] = refreshes
            time.sleep(.15)
        else:
            if key == 'Return':
                metrics['bookmark_folder_save_queued'] = True
                return
            tabs += 1


def fill_manager_folder(observed_editor, send, metrics, *, pause=time.sleep):
    metrics['bookmark_phase'] = 'fill_folder_editor'
    refreshes = 0
    metrics['bookmark_folder_fill_refreshes'] = refreshes
    metrics['bookmark_folder_fill_keys_queued'] = 0
    for key in ('Ctrl+a', 'Shift+F', *'avorites'):
        for attempt in range(6):
            try:
                send(key, *observed_editor())
            except NewDecisionRequired:
                if attempt == 5 or refreshes >= 16:
                    raise
                refreshes += 1
                metrics['bookmark_folder_fill_refreshes'] = refreshes
                # Avoid repeatedly sampling a repaint at the same phase.
                pause(.06 + .04 * attempt)
            else:
                metrics['bookmark_folder_fill_keys_queued'] += 1
                break


def step_matching_editor_frame(window, observed, key, *, clock=time.monotonic, pause=time.sleep):
    """Find the same complete frame again; never mask a blinking editor."""
    class FrameChanged(NewDecisionRequired):
        pass

    deadline = clock() + .7

    def decide(fresh):
        if fresh != observed:
            raise FrameChanged('folder editor image changed after focus verification')
        if clock() >= deadline:
            raise NewDecisionRequired('folder editor focus evidence expired')
        return {'tool': 'press_key', 'key': key}

    for attempt in range(8):
        try:
            # step itself compares this capture with another unmodified image
            # and obtains a one-use token before emitting the key.
            return window.step(decide)
        except FrameChanged:
            if attempt == 7 or clock() >= deadline:
                raise
            pause(.035)


def enter_manager_folder(window, metrics, *, destination_pin):
    if (destination_pin != manager_window_identity(window)
            or metrics.get('bookmark_add_action_queued') != 'add_folder'):
        raise ValueError('folder editor did not follow a verified Bookmarks bar selection')

    def send(key, observed, evidence):
        folder_editor_key(evidence, key, destination_verified=True)
        step_matching_editor_frame(window, observed, key)

    def observed_editor():
        return window.observe(), inspect_manager_editor_focus(window)

    fill_manager_folder(observed_editor, send, metrics)
    submit_manager_folder(observed_editor, send, metrics)


def manager_window_identity(window):
    return window._pid, window._pin['compositor_pid'], window._pin['view_id']


def bookmark_page_keys(url):
    if re.fullmatch(r'file:///var/tmp/k3-bookmark-diagnostic-[a-zA-Z0-9_]{1,24}/fixture/workspace/page-[123]\.html', url) is None:
        raise ValueError('expected an isolated bookmark fixture URL')
    return ('Ctrl+a', *('Shift+' + c if c.isupper() or c in ':_' else c for c in url))


def bookmark_page_editor_key(evidence, key, field, *, destination_verified=False):
    required = dict(document_status='matched', editor_status='checked', editor_kind='bookmark',
                    visible_dialogs='1', name_count='1', name_enabled='1', url_count='1', url_enabled='1')
    if (destination_verified is not True or evidence.get('bookmark_bar_selected') not in ('0', '1')
            or any(evidence.get(k) != v for k, v in required.items())):
        raise ValueError('bookmark editor or its destination is not verified')
    if field in ('name', 'url'):
        if evidence.get(field + '_focused') != '1':
            raise ValueError('bookmark editor field lost verified focus')
        if key == 'Tab' and (field != 'name' or evidence.get('page_name_matches') != 'true'):
            raise ValueError('bookmark name must match before focusing the URL')
    elif field == 'save':
        if any(evidence.get(k) != v for k, v in dict(page_name_matches='true', page_url_matches='true',
                                                     save_count='1', save_enabled='1').items()):
            raise ValueError('bookmark name, URL or Save button is not verified')
        if key == 'Return' and evidence.get('save_focused') == '1':
            return
        if key != 'Tab' or not any(evidence.get(k) == '1' for k in ('url_focused', 'cancel_focused')):
            raise ValueError('bookmark editor is not ready for bounded Save navigation')
    else:
        raise ValueError('unexpected bookmark editor field')


def enter_manager_bookmark(window, metrics, *, destination_pin, expected_url):
    if destination_pin != manager_window_identity(window) or metrics.get('bookmark_add_action_queued') != 'add_bookmark':
        raise ValueError('bookmark editor did not follow a verified Bookmarks bar selection')
    url_keys = bookmark_page_keys(expected_url)

    def send(key, field):
        for attempt in range(6):
            try:
                image = window.observe()
                evidence = inspect_manager_editor_focus(window, expected_url)
                # When navigating to Save, derive the key from this fresh focus state.
                actual = ('Return' if evidence.get('save_focused') == '1' else 'Tab') if field == 'save' else key
                bookmark_page_editor_key(evidence, actual, field, destination_verified=True)
                step_matching_editor_frame(window, image, actual)
            except NewDecisionRequired:
                if attempt == 5 or metrics['bookmark_page_refreshes'] >= 24:
                    raise
                metrics['bookmark_page_refreshes'] += 1
                time.sleep(.06 + .04 * attempt)
            else:
                metrics['bookmark_page_keys_queued'] += 1
                return actual

    metrics['bookmark_phase'] = 'fill_bookmark_editor'
    metrics['bookmark_page_refreshes'] = metrics['bookmark_page_keys_queued'] = 0
    for key in ('Ctrl+a', 'Shift+O', *'rders', 'Tab'):
        send(key, 'name')
    for key in url_keys:
        send(key, 'url')
    metrics['bookmark_phase'] = 'submit_bookmark_editor'
    for _ in range(3):
        if send(None, 'save') == 'Return':
            metrics['bookmark_page_save_queued'] = True
            return
    raise ValueError('bookmark editor did not reach the Save button')


def verify_bookmark_source(window, expected_url):
    bookmark_page_keys(expected_url)
    for attempt in range(8):
        try:
            window.observe()
            reply = window._request('inspect_window_document', **window._pin, expected_url=expected_url)
        except NewDecisionRequired:
            pass
        else:
            if reply.get('isError') is False and reply.get('structuredContent') == {
                    'visible_documents': '1', 'expected_url_matches': 'true', 'document_status': 'matched'}:
                return
        if attempt < 7:
            time.sleep(.2)
    raise NewDecisionRequired('current bookmark source page could not be verified')


def choose_manager_add(window, policy, task, expected, metrics):
    from labwc_bookmark_policy import ACTIONS

    if task not in ('bookmark', 'folder') or expected != {'bookmark': 'add_bookmark', 'folder': 'add_folder'}[task]:
        raise ValueError('bookmark model task does not match its allowed editor')
    menu_image = window.observe()
    evidence = inspect_manager_controls(window, metrics)
    # This also verifies the active manager document and an unambiguous menu.
    manager_add_key(evidence, expected)
    metrics['bookmark_model'] = policy.model
    metrics['bookmark_model_candidate_count'] = len(ACTIONS)
    start = time.monotonic_ns()
    try:
        plan = policy.decide(task, list(ACTIONS))
    finally:
        metrics['bookmark_model_inference_ms'] = list(policy.inference_ms)
        metrics['bookmark_model_decision_ms'] = (time.monotonic_ns() - start) // 1_000_000
    expected_label = ACTIONS[0 if expected == 'add_bookmark' else 1]
    metrics['bookmark_model_selected_expected'] = plan['label'] == expected_label
    if not metrics['bookmark_model_selected_expected']:
        raise ValueError('model chose the wrong observed bookmark action; no selection sent')
    return expected, menu_image


def diagnose_manager_add(window, metrics, *, editor=None, ocr_root=None, require_bar=False, policy=None, task=None):
    if require_bar and editor not in ('add_folder', 'add_bookmark'):
        raise ValueError('destination proof requires a known bookmark editor')
    destination_pin = None
    metrics['bookmark_organize_tabs'] = 0
    metrics['bookmark_organize_refreshes'] = 0
    deadline = time.monotonic() + 18
    while time.monotonic() < deadline:
        try:
            observed = window.observe()
            evidence = inspect_manager_controls(window, metrics)
            key = manager_organize_key(evidence)
            if require_bar and evidence.get('bookmark_bar_selected') != '1':
                raise ValueError('Bookmarks bar selection changed before opening Organize')
            if key == 'Tab' and metrics['bookmark_organize_tabs'] >= 10:
                raise ValueError('bookmark manager focus did not reach Organize')

            def decide(fresh):
                if fresh != observed:
                    raise NewDecisionRequired('bookmark manager image changed after focus inspection')
                return {'tool': 'press_key', 'key': key}

            window.step(decide)
        except NewDecisionRequired:
            if metrics['bookmark_organize_refreshes'] >= 8:
                raise
            metrics['bookmark_organize_refreshes'] += 1
            time.sleep(.15)
        else:
            if key == 'Return':
                if require_bar:
                    destination_pin = manager_window_identity(window)
                    metrics['bookmark_bar_verified_at_organize'] = True
                break
            metrics['bookmark_organize_tabs'] += 1
            time.sleep(.1)
    else:
        raise ValueError('bookmark manager focus navigation deadline expired')
    metrics['bookmark_organize_queued'] = True
    time.sleep(.3)
    metrics['bookmark_phase'] = 'read_add_menu'
    inspect_manager_controls(window, metrics)
    if editor is not None:
        metrics['bookmark_phase'] = 'select_add_action'
        if policy is None:
            queue_manager_add(window, editor, metrics)
        else:
            selected, model_image = choose_manager_add(window, policy, task, editor, metrics)
            queue_manager_add(window, selected, metrics, model_image=model_image)
        metrics['bookmark_phase'] = 'read_add_editor'
        time.sleep(.3)
        for attempt in range(4):
            try:
                image = window.observe()
            except NewDecisionRequired:
                if attempt == 3:
                    raise
                time.sleep(.2)
            else:
                metrics['bookmark_manager_editor_hints'] = inspect_manager_editor(image, ocr_root)
                metrics['bookmark_manager_editor_focus'] = inspect_manager_editor_focus(window)
                return destination_pin


def bookmark_diagnostic(root, env, call, snapshot, spawn, runner, command, *, folder_probe=False,
                        manager_ocr_root=None, manager_drag=False, manager_add=False, metrics=None,
                        manager_editor=None, editor_ocr_root=None, create_folder=False, create_bookmark=False,
                        trial=1, policy=None):
    if env.get('WLR_BACKENDS') != 'headless' or Path(env['HOME']).parent != root:
        raise RuntimeError('expected private headless Chromium diagnostic')
    run = root / 'fixture'
    task = 'folder' if create_folder else 'bookmark'
    creating = create_folder or create_bookmark
    source_id = ('2ad9387a-65d8-4e33-ad5b-7580065a27ca' if create_folder
                 else '7a5a7856-f1b6-42a4-ade9-1ca81ca0f263')

    def evaluate(action):
        result = subprocess.run([sys.executable, '-s', '-B', runner, action, task, str(trial), str(run)],
                                env={**env, 'PATH': '/usr/bin:/bin'}, capture_output=True, text=True,
                                timeout=15)
        if result.returncode not in ((0, 1) if action == 'score' else (0,)):
            raise RuntimeError('public bookmark fixture process failed')
        payload = json.loads(result.stdout)
        if action == 'score' and payload.get('passed') is not (result.returncode == 0):
            raise RuntimeError('inconsistent bookmark score')
        return payload

    setup = evaluate('prepare')
    profile = run / 'profile'
    page = run / f'workspace/page-{trial}.html'
    if (setup.get('suite') != 'public-json-offline-v1' or setup.get('task') != task
            or setup.get('source_id') != source_id
            or setup.get('profile') != str(profile) or setup.get('open') != page.as_uri()
            or evaluate('score') != {'passed': False, 'reason': 'bookmark_mismatch'}):
        raise RuntimeError('unexpected bookmark fixture baseline')
    bookmarks = profile / 'Default/Bookmarks'
    if any(locations(read_profile(bookmarks), page.as_uri()).values()):
        raise RuntimeError('current page is already bookmarked')

    enable_private_a11y(env)
    if metrics is None:
        metrics = {}
    metrics['bookmark_phase'] = 'save_current_page'
    if manager_add:
        with contextlib.ExitStack() as stack:
            argv, manager_env = english_chromium_environment(command('/usr/bin/chromium', profile, page, app_mode=False), env)
            proc = spawn(stack, argv, manager_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=root, stop_timeout=8)
            identity = wait_chromium(proc, snapshot)
            window = ControlledWindow(call, proc.pid, compositor_pid=identity[0], view_id=identity[1])
            metrics['operation_ms'] = window.operation_ms
            if create_bookmark:
                metrics['bookmark_phase'] = 'verify_bookmark_source'
                verify_bookmark_source(window, page.as_uri())
                metrics['bookmark_source_verified'] = True
            metrics['bookmark_phase'] = 'open_manager_for_add'
            _press(window, 'Ctrl+Shift+o')
            if creating:
                metrics['bookmark_phase'] = 'verify_bookmarks_bar'
                def inspect_destination():
                    return inspect_manager_controls(window, metrics)

                evidence = wait_manager_destination(inspect_destination)
                if evidence.get('bookmark_bar_selected') != '1':
                    manager_step(window, 'Bookmarks bar', editor_ocr_root, sidebar=True)
                    wait_manager_destination(inspect_destination, selected=True)
            metrics['bookmark_phase'] = 'open_organize_menu'
            destination_pin = diagnose_manager_add(window, metrics, editor=manager_editor,
                                                   ocr_root=editor_ocr_root, require_bar=creating,
                                                   policy=policy, task=task)
            if create_folder:
                enter_manager_folder(window, metrics, destination_pin=destination_pin)
            elif create_bookmark:
                enter_manager_bookmark(window, metrics, destination_pin=destination_pin, expected_url=page.as_uri())
            if creating:
                time.sleep(.35)
                metrics['bookmark_phase'] = 'close_folder_manager' if create_folder else 'close_bookmark_manager'
                evidence = inspect_manager_editor_focus(window)
                if evidence.get('document_status') != 'matched' or evidence.get('visible_dialogs') != '0':
                    raise ValueError('bookmark editor did not close after Save')
                _press(window, 'Ctrl+Shift+w')
                if proc.wait(timeout=10) != 0:
                    raise RuntimeError('Chromium did not exit cleanly')
                metrics['bookmark_chromium_graceful_exit'] = True
        _wait_closed(proc, snapshot, identity, managed_exit=True)
        score = evaluate('score')
        if not creating and score != {'passed': False, 'reason': 'bookmark_mismatch'}:
            raise RuntimeError('read-only bookmark menu diagnostic changed the frozen result')
        return {'file_score': score, 'operation_ms': window.operation_ms, 'manager_add': True}
    with contextlib.ExitStack() as stack:
        proc = spawn(stack, command('/usr/bin/chromium', profile, page, app_mode=False), env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=root, stop_timeout=8)
        identity = wait_chromium(proc, snapshot)
        window = ControlledWindow(call, proc.pid, compositor_pid=identity[0], view_id=identity[1])
        _press(window, 'Ctrl+d')
        deadline = time.monotonic() + 10
        while proc.poll() is None and time.monotonic() < deadline:
            if any(locations(read_profile(bookmarks), page.as_uri()).values()):
                break
            time.sleep(0.1)
        initial_location = locations(read_profile(bookmarks), page.as_uri())
        if folder_probe:
            keys = destination_probe_steps(initial_location)
            for key in keys:
                if wait_chromium(proc, snapshot, seconds=2) != identity:
                    raise RuntimeError('bookmark destination window identity changed')
                _press(window, key)
            if keys:
                deadline = time.monotonic() + 10
                while proc.poll() is None and time.monotonic() < deadline:
                    if locations(read_profile(bookmarks), page.as_uri()) != initial_location:
                        break
                    time.sleep(0.1)
    _wait_closed(proc, snapshot, identity, managed_exit=True)
    operation_ms = window.operation_ms
    if manager_ocr_root is not None and initial_location != {'bookmark_bar': 1, 'other': 0, 'synced': 0}:
        destination_probe_steps(initial_location)  # Require exactly one copy in Other bookmarks.
        metrics['bookmark_phase'] = 'open_manager'
        with contextlib.ExitStack() as stack:
            argv = command('/usr/bin/chromium', profile, page, app_mode=False)
            argv, manager_env = english_chromium_environment(argv, env)
            manager = spawn(stack, argv, manager_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            cwd=root, stop_timeout=8)
            status = metrics['manager_window_status'] = {}
            # Wait for the known local page before opening the manager from
            # browser UI. The platform launcher may ignore chrome:// arguments.
            manager_id = wait_chromium(manager, snapshot, title='Orders', status=status)
            if manager.pid == proc.pid or manager_id == identity:
                raise RuntimeError('bookmark manager did not acquire a new window identity')
            manager_window = ControlledWindow(call, manager.pid, compositor_pid=manager_id[0], view_id=manager_id[1])
            metrics['bookmark_phase'] = 'open_manager_shortcut'
            _press(manager_window, 'Ctrl+Shift+o')

            def manager_action(phase, label, *, sidebar=False, key=None, require_heading=None, drag=False):
                metrics['bookmark_phase'] = phase
                observations = metrics.setdefault('manager_ocr', {})
                manager_step(manager_window, label, manager_ocr_root, sidebar=sidebar, key=key,
                             status=observations.setdefault(phase, []), require_heading=require_heading,
                             drag=drag)

            def await_placement(expected):
                deadline = time.monotonic() + 7
                while manager.poll() is None and time.monotonic() < deadline:
                    if locations(read_profile(bookmarks), page.as_uri()) == expected:
                        return
                    time.sleep(.1)
                raise RuntimeError('bookmark placement did not match the expected checkpoint')

            move_saved_bookmark(manager_action, await_placement, drag=manager_drag)
        _wait_closed(manager, snapshot, manager_id, managed_exit=True)
        operation_ms = operation_ms + manager_window.operation_ms
    metrics['bookmark_phase'] = 'score'
    return {'locations': locations(read_profile(bookmarks), page.as_uri()),
            'file_score': evaluate('score'), 'operation_ms': operation_ms,
            'folder_probe': folder_probe, 'initial_location': initial_location}
