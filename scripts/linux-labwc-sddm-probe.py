#!/usr/bin/env python3
"""Hold one SDDM trial session open and attest to the private MCP handshake."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import itertools
import json
import os
from pathlib import Path
import re
import runpy
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time


CALC = Path('/usr/lib/libreoffice/program/soffice.bin')


def active_calc_child(doc, compositor_pid, owner, parent_view_id):
    if doc['pid'] != compositor_pid or type(parent_view_id) is not int:
        raise ValueError('missing pinned Calc document identity')
    owned = [view for view in doc['views'] if view['pid'] == owner and view['visible']]
    parents = [view for view in owned if type(view['id']) is int and view['id'] == parent_view_id
               and view['type'] == 'xdg_shell' and not view['activated']]
    children = [view for view in owned if type(view['id']) is int and 0 <= view['id'] < 2**64
                and view['id'] != parent_view_id and view['type'] == 'xdg_shell' and view['activated']
                and type(view.get('parent_view_id')) is int and view['parent_view_id'] == parent_view_id]
    if len(owned) != 2 or len(parents) != 1 or len(children) != 1:
        raise ValueError('no unique active native child of the pinned Calc document')
    return children[0]['id']


def active_rename_properties(doc, compositor_pid, owner, parent):
    try:
        child = active_calc_child(doc, compositor_pid, owner, parent)
    except ValueError as error:
        raise ValueError('no unique active native properties child of the pinned file manager') from error
    matches = [v for v in doc['views'] if v['id'] == child]
    titles = {'properties', 'file properties', 'folder properties',
              'todo_list_jan_1 - properties', 'properties - todo_list_jan_1',
              'file properties - todo_list_jan_1', 'folder properties - todo_list_jan_1'}
    if len(matches) != 1 or matches[0]['title'].strip().casefold() not in titles:
        raise ValueError('native rename fixture child is not a recognized properties window')
    return child


def active_calc_export(doc, compositor_pid, owner, parent, *, save_as=False):
    child = active_calc_child(doc, compositor_pid, owner, parent)
    matches = [view for view in doc['views'] if view['id'] == child]
    expected_title = 'save as' if save_as else 'export'
    if len(matches) != 1 or matches[0]['title'].strip().casefold() != expected_title:
        raise ValueError('unexpected title on the Calc export child')
    return child


def authorize_export_dialog_request(snapshot, pid, owner, parent, view, token, name, params, *, popup=False,
                                    save_as=False, target=None, name_anchor=None):
    app = str(owner)
    observing = (token is None and name == 'observe_window'
                 and params == {'app': app, 'view_id': str(view), 'compositor_pid': str(pid)})
    inspecting = (bool(token) and name == 'inspect_export_dialog'
                  and params == {'app': app, 'observation_id': token})
    reading_popup = (popup and bool(token) and name == 'observe_window_popup'
                     and params == {'app': app, 'observation_id': token})
    expected_target = {'app': app, 'observation_id': token, 'target': target}
    if name_anchor is not None:
        expected_target['file_name_label'] = name_anchor
    checking_target = (save_as and target is not None and bool(token) and name == 'inspect_export_target'
                       and params == expected_target)
    if not (observing or inspecting or reading_popup or checking_target):
        raise ValueError('export dialog inspection prohibits input and target changes')
    doc = snapshot()
    if active_calc_export(doc, pid, owner, parent, save_as=save_as) != view:
        raise ValueError('export dialog inspection prohibits input and target changes')
    if reading_popup:
        hints = read_export_popup_hints(doc, pid, owner, parent, view, save_as=save_as)
        if hints is None or not hints['present']:
            raise ValueError('no directly owned export popup to observe')
    if checking_target and read_export_popup_hints(doc, pid, owner, parent, view, save_as=True) != {
            'present': False, 'keyboard_focus': False}:
        raise ValueError('save target inspection requires the closed format menu')


def export_target_evidence(reply):
    hints = reply.get('structuredContent')
    numbers = ('file_name_candidates', 'auto_extension_candidates', 'auto_extension_checked', 'save_buttons')
    if (reply.get('isError') is not False or not isinstance(hints, dict)
            or set(hints) - {'file_name_bounds'} != {*numbers, 'file_name_focused', 'target_input'}
            or any(type(hints[k]) is not str or re.fullmatch(r'[0-9]{1,3}', hints[k]) is None
                   or int(hints[k]) > 160 for k in numbers)
            or hints['file_name_focused'] not in ('true', 'false')
            or hints['target_input'] not in ('absolute_match', 'basename_only', 'stem_only', 'source_basename',
                                              'unavailable', 'other')
            or int(hints['auto_extension_checked']) > int(hints['auto_extension_candidates'])
            or (int(hints['file_name_candidates']) != 1 and (hints['target_input'] != 'unavailable'
                                                           or hints['file_name_focused'] != 'false'))):
        raise ValueError('save target readback refused or malformed')
    evidence = {**{k: int(hints[k]) for k in numbers}, 'file_name_focused': hints['file_name_focused'] == 'true',
                'target_input': hints['target_input']}
    if 'file_name_bounds' in hints:
        bounds = hints['file_name_bounds']
        if (evidence['file_name_candidates'] != 1 or type(bounds) is not str
                or re.fullmatch(r'[0-9]{1,4}(?:,[0-9]{1,4}){5}', bounds) is None):
            raise ValueError('invalid filename field bounds')
        evidence['file_name_bounds'] = bounds
    return evidence


class ExportEvidenceChanged(ValueError):
    pass


def refresh_export_target_readback(inspect, metrics):
    for attempt in range(3):
        try:
            return inspect()
        except ExportEvidenceChanged:
            if attempt == 2:
                raise
            metrics['export_target_readback_refreshes'] = metrics.get('export_target_readback_refreshes', 0) + 1


def export_filename_point(evidence, width, height):
    if 'file_name_bounds' not in evidence or evidence['file_name_candidates'] != 1:
        raise ValueError('no uniquely located filename field')
    x, y, w, h, vw, vh = map(int, evidence['file_name_bounds'].split(','))
    if (vw, vh) != (width, height) or not (0 <= x < x + w <= vw and 0 <= y < y + h <= vh):
        raise ValueError('filename bounds do not match the bound image')
    return x + w // 2, y + h // 2


def read_export_popup_hints(doc, pid, owner, parent, view, *, save_as=False):
    if active_calc_export(doc, pid, owner, parent, save_as=save_as) != view:
        raise ValueError('export popup evidence no longer belongs to the original dialog')
    entry, = (v for v in doc['views'] if v['id'] == view)
    present = entry.get('xdg_popup_present')
    focus = entry.get('xdg_popup_keyboard_focus')
    if type(present) is bool and type(focus) is bool and (present or not focus):
        return {'present': present, 'keyboard_focus': focus}
    return None


def authorize_export_popup_selection(snapshot, pid, owner, parent, view, token, pending, name, params):
    app = str(owner)
    if pending is None:
        valid = (bool(token) and name == 'observe_window_popup_for_click'
                 and params == {'app': app, 'observation_id': token})
    else:
        valid = name == 'click_window_popup' and params == {'app': app, **pending}
    if not valid:
        raise ValueError('request outside the verified popup click scope')
    hints = read_export_popup_hints(snapshot(), pid, owner, parent, view, save_as=True)
    if hints is None or not hints['present']:
        raise ValueError('popup no longer belongs to the target Save As dialog')


def export_dropdown_point(location):
    if not isinstance(location, dict) or set(location) != {'x', 'y', 'width', 'height'}:
        raise ValueError('no verified export format location')
    x, y, w, h = (location[key] for key in ('x', 'y', 'width', 'height'))
    if any(type(value) is not int for value in (x, y, w, h)) or min(x, y) < 0 or w < 24 or h < 12:
        raise ValueError('export format location cannot contain a dropdown button')
    return x + w - min(12, w // 4), y + h // 2


def authorize_export_dropdown_request(snapshot, pid, owner, parent, view, step, point, name, params, *, save_as=False,
                                      closed_selection=False, filename_focus=False, filename_key=False,
                                      submit=False):
    app = str(owner)
    if step == 0:
        valid = name == 'observe_window' and params == {'app': app, 'view_id': str(view), 'compositor_pid': str(pid)}
    elif step in (1, 2):
        token = params.get('observation_id')
        valid = isinstance(token, str) and re.fullmatch(r'[0-9a-f]{32}', token) is not None
        expected = {'app': app, 'observation_id': token}
        method = 'reobserve_window'
        if step == 2:
            if submit:
                valid = valid and save_as and point == 'Return' and not filename_key
                method = 'press_key'
                expected['key'] = 'Return'
            elif filename_key and save_as and is_export_path_key(point):
                method = 'press_key'
                expected['key'] = point
            elif filename_key:
                valid = False
            elif point in ('Tab', 'Alt+Down') or (closed_selection and save_as and point == 'Down'):
                method = 'press_key'
                expected['key'] = point
            elif isinstance(point, tuple) and len(point) == 2:
                method = 'click'
                expected.update(x=point[0], y=point[1])
            else:
                valid = False
        valid = valid and name == method and params == expected
    else:
        valid = False
    if not valid:
        raise ValueError('request outside the single export dropdown input sequence')
    doc = snapshot()
    if active_calc_export(doc, pid, owner, parent, save_as=save_as) != view:
        raise ValueError('request outside the single export dropdown input sequence')
    if (point == 'Down' or filename_focus or filename_key or submit) and read_export_popup_hints(doc, pid, owner, parent, view, save_as=True) != {
            'present': False, 'keyboard_focus': False}:
        raise ValueError('closed dialog input requires a verified absence of a popup')


def submit_export_once(target, evidence, image, send_input):
    if (evidence['target_input'] != 'absolute_match' or evidence['file_name_candidates'] != 1
            or not evidence['file_name_focused'] or evidence['auto_extension_candidates'] != 1
            or evidence['auto_extension_checked'] != 1 or evidence['save_buttons'] != 1):
        raise ValueError('save submission requires a verified absolute target and enabled Save button')
    if target.parent.resolve(strict=True) != target.parent or os.path.lexists(target):
        raise ValueError('save submission would not create a new isolated file')
    # Do not retry this call, including on uncertain delivery.
    send_input('Return', image)


def export_after_submit(doc, pid, owner, parent, original_dialog):
    if doc['pid'] != pid:
        return 'compositor_changed'
    views = [v for v in doc['views'] if v['visible']]
    active = [v for v in views if v['activated']]
    if not active:
        return 'no_active_view'
    if len(active) != 1 or active[0]['pid'] != owner or active[0]['type'] != 'xdg_shell':
        return 'unverified_active_view'
    view = active[0]
    if view['id'] == parent:
        return 'document_active'
    if view['id'] == original_dialog:
        return 'save_dialog_active'
    if type(view.get('parent_view_id')) is int and view['parent_view_id'] in (parent, original_dialog):
        return 'new_parented_dialog'
    return 'unverified_active_view'


def saved_export_view_title(doc, pid, owner, parent):
    visible = [v for v in doc['views'] if v['visible']]
    owned = [v for v in visible if v['pid'] == owner]
    active = [v for v in visible if v['activated']]
    if (doc['pid'] != pid or len(owned) != 1 or active != owned
            or owned[0]['id'] != parent or owned[0]['type'] != 'xdg_shell'
            or owned[0].get('xdg_popup_present') is not False
            or owned[0].get('xdg_popup_keyboard_focus') is not False):
        raise ValueError('cannot verify the saved Calc document before exit')
    from labwc_calc_fixture import _calc_title_pattern

    # Save As can retain the source name or suppress the file extension.
    # This does not identify a file: the original view is pinned separately.
    title = owned[0]['title']
    for filename in ('orders.html', 'orders.xlsx'):
        if _calc_title_pattern(filename).fullmatch(title):
            return title
    raise ValueError('active Calc title is not a recognized fixture document')


def wait_saved_export_title(snapshot, pid, owner, parent, *, timeout=4, stable_for=.6,
                            clock=time.monotonic, pause=time.sleep):
    """Let Save As finish renaming the same view before pinning it for exit."""
    deadline = clock() + timeout
    prior, since = None, None
    while clock() < deadline:
        title = saved_export_view_title(snapshot(), pid, owner, parent)
        now = clock()
        if title != prior:
            prior, since = title, now
        elif now - since >= stable_for:
            return title
        pause(.1)
    raise ValueError('saved Calc title did not settle before exit')


def queue_saved_export_close(close, reassess, metrics):
    for attempt in range(3):
        try:
            close()
        except reassess:
            if attempt == 2:
                raise
            metrics['export_calc_quit_refreshes'] = metrics.get('export_calc_quit_refreshes', 0) + 1
        else:
            metrics['export_calc_quit_queued'] = True
            return


def authorize_export_close(doc, pid, owner, parent, step, name, params, *, expected_title):
    if saved_export_view_title(doc, pid, owner, parent) != expected_title:
        raise ValueError('saved Calc title changed during exit verification')
    app = str(owner)
    if step == 0:
        valid = name == 'observe_window' and params == {'app': app, 'view_id': str(parent), 'compositor_pid': str(pid)}
    elif step in (1, 2):
        token = params.get('observation_id')
        expected = {'app': app, 'observation_id': token}
        if step == 2:
            expected['key'] = 'Ctrl+q'
        valid = (type(token) is str and re.fullmatch(r'[0-9a-f]{32}', token) is not None
                 and name == ('reobserve_window' if step == 1 else 'press_key') and params == expected)
    else:
        valid = False
    if not valid:
        raise ValueError('request outside the single saved-document exit sequence')


def is_export_path_key(key):
    return type(key) is str and (key == 'Ctrl+a' or re.fullmatch(r'(?:[a-z0-9./-]|Shift\+[A-Z_])', key) is not None)


def export_literal_path_keys(text):
    if re.fullmatch(r'[a-zA-Z0-9_./-]{1,128}', text) is None:
        raise ValueError('export target contains unsupported path characters')
    # The private channel resolves the requested keysym in the explicitly
    # scoped keymap state; Shift+- requests the wrong keysym for an underscore.
    return ('Ctrl+a', *('Shift+' + char if char == '_' or char.isupper() else char for char in text))


def export_path_keys(root, trial):
    target = root / f'export-{trial}' / 'workspace' / 'orders.html'
    text = str(target)
    if (type(trial) is not int or trial not in (1, 2, 3) or root.parent != Path('/var/tmp')
            or re.fullmatch(r'k3-calc-diagnostic-[a-zA-Z0-9_]+', root.name) is None
            or target.parent.resolve(strict=True) != target.parent or os.path.lexists(target)):
        raise ValueError('expected a fresh absolute HTML path in the isolated workspace')
    return target, export_literal_path_keys(text)


def enter_export_path(keys, inspect_target, send_key, metrics, reassess):
    """Queue each literal key once. Only a proven pre-input refusal may retry."""
    metrics['export_target_keys_delivered'] = 0
    metrics['export_target_key_refreshes'] = 0
    for key in keys:
        if not is_export_path_key(key):
            raise ValueError('unexpected key in export path')
        for attempt in range(5):
            checked, _, _, evidence = inspect_target()
            if evidence['file_name_candidates'] != 1 or not evidence['file_name_focused']:
                raise ValueError('filename lost verified focus before entering the path')
            try:
                send_key(key, checked)
            except reassess:
                if attempt == 4 or metrics['export_target_key_refreshes'] >= 16:
                    raise
                metrics['export_target_key_refreshes'] += 1
            else:
                metrics['export_target_keys_delivered'] += 1
                break


EXPORT_FORMAT_COUNTS = ('format_combo_candidates', 'format_combo_focused',
                        'format_combo_expandable', 'format_combo_expanded')


def visible_export_format_state(inspection):
    if inspection.get('isError') is True:
        return None
    hints = inspection.get('structuredContent')
    keys = (*EXPORT_FORMAT_COUNTS, 'html_calc_labels')
    if inspection.get('isError') is not False or not isinstance(hints, dict):
        raise ValueError('unexpected export format inspection')
    counts = {}
    for key in keys:
        count = hints.get(key)
        if (type(count) is not str or len(count) > 3 or not count.isascii()
                or not count.isdecimal() or int(count) > 160):
            raise ValueError('unexpected visible export format count')
        counts[key] = int(count)
    if any(counts[k] > counts['format_combo_candidates'] for k in EXPORT_FORMAT_COUNTS[1:]):
        raise ValueError('format state count exceeds the checked candidates')
    return counts


def export_format_key(state, tabs):
    if state is None or state['format_combo_candidates'] != 1 or state['format_combo_expanded'] != 0:
        raise ValueError('cannot verify a single closed export format control')
    if state['format_combo_focused'] == 1:
        return 'Alt+Down'
    if tabs >= 10:
        raise ValueError('focus did not reach the export format control within ten Tab steps')
    return 'Tab'


def navigate_export_format(image, state, inspect_fresh, send_step, metrics, pre_input_refusal, *, focus_only=False):
    metrics['export_format_tab_count'] = 0
    metrics['export_format_refreshes'] = 0
    trail = metrics['export_format_focus_trail'] = [state]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        key = export_format_key(state, metrics['export_format_tab_count'])
        if focus_only and key == 'Alt+Down':
            return image
        try:
            send_step(key, image)
        except pre_input_refusal:
            if metrics['export_format_refreshes'] >= 8:
                raise RuntimeError('export focus refresh budget exhausted before input') from None
            metrics['export_format_refreshes'] += 1
        else:
            if key == 'Alt+Down':
                metrics['export_format_open_key_queued'] = True
                return image
            metrics['export_format_tab_count'] += 1
        # A retry is a new bound inspection and decision, never a replay.
        image, state = inspect_fresh()
        trail.append(state)
    raise RuntimeError('export focus navigation deadline expired')


def wait_rename_properties(snapshot, compositor_pid, owner, parent):
    # Only a still-active original window is a valid intermediate state.
    # Fail immediately for a foreign, unrecognized or ambiguous child.
    for attempt in range(20):
        doc = snapshot()
        visible = [v for v in doc['views'] if v['pid'] == owner and v['visible']]
        if (doc['pid'] != compositor_pid or len(visible) != 1 or visible[0]['id'] != parent
                or visible[0]['type'] != 'xdg_shell' or visible[0]['activated'] is not True):
            return active_rename_properties(doc, compositor_pid, owner, parent)
        if attempt < 19:
            time.sleep(.1)
    raise ValueError('no properties child appeared while the original file manager stayed active')


def original_calc_restored(doc, compositor_pid, owner, parent, child):
    visible = [v for v in doc['views'] if v['pid'] == owner and v['visible']]
    return (doc['pid'] == compositor_pid and len(visible) == 1
            and visible[0]['id'] == parent and visible[0]['type'] == 'xdg_shell'
            and visible[0]['activated'] is True
            and not any(v['id'] == child for v in doc['views']))


def confirm_sheet2(reader, before, checked, hints, arm):
    expected = {'editable_entries': 1, 'focused_sheet2_fields': 1, 'ok_buttons': 1, 'cancel_buttons': 1}
    if (not checked or any(type(checked.get(key)) is not int or checked[key] != value
                           for key, value in expected.items())
            or not all(hints.get(key) is True for key in ('name', 'ok', 'cancel'))
            or any(hints.get(key) for key in ('error', 'invalid_name', 'already_exists', 'read_only'))):
        raise ValueError('Sheet2 confirmation clues did not match')
    fresh_id, current, _, _ = reader._capture()
    if current != before:
        raise ValueError('Calc dialog changed after inspection')
    arm(fresh_id)
    response = reader._request('press_key', key='Return', observation_id=fresh_id)
    if response.get('isError') is not False or response.get('content') != [
            {'type': 'text', 'text': 'Targeted key queued; application effect unverified.'}]:
        raise RuntimeError('Calc child Return was not confirmed; no retry')


def calc_launches(root, cross_app):
    calc = (str(CALC), str(root / 'orders.ods'))
    if not cross_app:
        return (calc, calc)
    browser = ('/usr/bin/chromium', '--app=' + (root / 'quantity.html').as_uri())
    return (browser, calc, calc)


def authorize_calc_launch(root, cross_app, children, cmd):
    schedule = calc_launches(root, cross_app)
    index = len(children)
    if (index >= len(schedule) or len(cmd) < 2
            or tuple(map(os.fspath, (cmd[0], cmd[-1]))) != schedule[index]):
        raise ValueError('application or file is outside the planned Calc trial')
    live = tuple(i for i, child in enumerate(children) if child.poll() is None)
    required = (0,) if cross_app and index == 1 else ()
    if live != required:
        raise ValueError('unexpected live application while opening the next trial window')


def authorize_invoice_launch(root, trial, children, cmd):
    work = root / f'invoice-{trial}'
    argv = tuple(map(os.fspath, cmd))
    live = tuple(i for i, child in enumerate(children) if child.poll() is None)
    if (not children and len(argv) >= 3 and argv[0] == '/usr/bin/chromium'
            and argv[-1] == '--app=' + (work / 'workspace/invoice.html').as_uri()
            and [a for a in argv if a.startswith('--user-data-dir=')] == [f'--user-data-dir={work}/profile']):
        return
    if (len(children) == 1 and live == (0,) and len(argv) >= 4 and argv[0] == str(CALC)
            and argv[-2:] == ('--calc', str(work / 'workspace/orders.xlsx'))
            and argv[1] == '-env:UserInstallation=' + (root / 'office').as_uri()):
        return
    raise ValueError('application, file or clipboard owner is outside the invoice trial')


def authorize_export_launch(root, trial, children, cmd):
    target = str(root / f'export-{trial}/workspace/orders.xlsx')
    expected = (str(CALC), '-env:UserInstallation=' + (root / 'office').as_uri(),
                '--norestore', '--nologo', '--nofirststartwizard', '--calc', target)
    if children or tuple(map(os.fspath, cmd)) != expected:
        raise ValueError('application or file is outside the export dialog diagnostic')


def authorize_export_browser_launch(root, trial, children, cmd, expected, calc_exited):
    work = root / f'export-{trial}'
    start = work / 'preview-start.html'
    output = work / 'workspace/orders.html'
    if (not calc_exited or len(children) != 1 or children[0].poll() != 0
            or tuple(map(os.fspath, cmd)) != expected or not expected or expected[0] != '/usr/bin/chromium'
            or expected[-1] != start.as_uri()
            or [x for x in expected if x.startswith('--user-data-dir=')] != [f'--user-data-dir={work}/profile']
            or start.resolve(strict=True) != start or output.resolve(strict=True) != output):
        raise ValueError('preview launch is outside the verified HTML export sequence')
    for path in (start, output):
        st = path.lstat()
        if not (stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1
                and 0 < st.st_size <= 1024 * 1024):
            raise ValueError('preview requires bounded privately owned local files')


def authorize_export_browser_step(doc, pid, owner, view, mode, point, index, name, params, *, expected_url=None):
    active = [v for v in doc['views'] if v['visible'] and v['activated']]
    owned = [v for v in doc['views'] if v['visible'] and v['pid'] == owner]
    if (doc['pid'] != pid or len(active) != 1 or active != owned or active[0]['id'] != view
            or active[0]['type'] != 'xdg_shell' or active[0].get('xdg_popup_present') is not False):
        raise ValueError('Chromium preview no longer owns the verified active view')
    app = str(owner)
    if mode == 'document':
        valid = (index == 0 and name == 'inspect_window_document' and expected_url is not None
                 and params == {'app': app, 'compositor_pid': str(pid), 'view_id': str(view),
                                'expected_url': expected_url})
    elif index == 0:
        valid = mode in ('start_read', 'click', 'close') and name == 'observe_window' and params == {
            'app': app, 'view_id': str(view), 'compositor_pid': str(pid)}
    elif mode in ('click', 'close') and index in (1, 2):
        token = params.get('observation_id')
        valid = type(token) is str and re.fullmatch(r'[0-9a-f]{32}', token) is not None
        expected = {'app': app, 'observation_id': token}
        tool = 'reobserve_window'
        if index == 2:
            if mode == 'click':
                tool = 'click'
                expected.update(x=point[0], y=point[1])
            else:
                tool = 'press_key'
                expected['key'] = 'Ctrl+w'
        valid = valid and name == tool and params == expected
    else:
        valid = False
    if not valid:
        raise ValueError('request outside the bounded Chromium preview operation')


def wait_reply(pipe, identifier, seconds=12, limit=65536):
    deadline = time.monotonic() + seconds
    data = bytearray()
    while len(data) < limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([pipe], [], [], remaining)[0]:
            raise TimeoutError('no MCP reply')
        chunk = os.read(pipe.fileno(), min(65536, limit - len(data)))
        if not chunk:
            raise ValueError('MCP stream closed before reply')
        data.extend(chunk)
        if b'\n' in data:
            line, extra = data.split(b'\n', 1)
            reply = json.loads(line)
            if (extra or not isinstance(reply, dict) or reply.get('jsonrpc') != '2.0'
                    or reply.get('id') != identifier or not isinstance(reply.get('result'), dict)):
                raise ValueError('unexpected MCP reply')
            return reply['result']
    raise ValueError('oversized MCP reply')


def send(pipe, method, identifier=None, params=None):
    message = {'jsonrpc': '2.0', 'method': method}
    if identifier is not None:
        message['id'] = identifier
    if params is not None:
        message['params'] = params
    pipe.write(json.dumps(message).encode() + b'\n')
    pipe.flush()


def handshake(proc, keyboard=False):
    send(proc.stdin, 'initialize', 1, {'protocolVersion': '2024-11-05', 'capabilities': {},
                                        'clientInfo': {'name': 'k3-sddm-probe', 'version': '1'}})
    init = wait_reply(proc.stdout, 1)
    send(proc.stdin, 'notifications/initialized')
    send(proc.stdin, 'tools/list', 2)
    names = {t['name']: t for t in wait_reply(proc.stdout, 2)['tools']}
    required = {'observe_window', 'reobserve_window', 'click', 'drag'}
    if not required <= names.keys():
        raise ValueError('controlled MCP tools missing')
    delegated = 'observation_id' in names['press_key']['inputSchema']['properties']
    if delegated != keyboard:
        raise ValueError('keyboard channel does not match the trial scope')
    return {'protocol': init['protocolVersion'], 'controlled_tools': sorted(required),
            'keyboard_delegated': delegated}


def refusal_category(reply):
    if reply.get('isError') is not True:
        return None
    structured = reply.get('structuredContent')
    if isinstance(structured, dict) and structured.get('code') == 'PINNED_CAPTURE_UNAVAILABLE':
        reason = structured.get('reason')
        if reason in ('target_unverified', 'pixels_unavailable', 'geometry_unavailable',
                      'capture_channel_rejected', 'verification_failed', 'app_resolution_failed',
                      'capture_postcondition_failed'):
            return reason
    known = {
        'seat not available; no key sent': 'seat_unavailable',
        'target window does not hold keyboard focus; no key sent': 'target_not_focused',
        'key is not available in the current labwc keymap; no key sent': 'keymap_unavailable',
        'window or observation changed; no key sent': 'stale_observation',
        'keyboard reply missing or invalid; observe before trying again': 'keyboard_reply_invalid',
    }
    for item in reply.get('content', []):
        if isinstance(item, dict) and isinstance(item.get('text'), str):
            if item['text'] in known:
                return known[item['text']]
    return 'unclassified'


def copy_smoke(proc, launcher, args, environment, metrics, audit):
    helpers = runpy.run_path(str(launcher))
    pinned = helpers['release_pair'](args.root, args.expect_release) / 'labwc'
    children = Path(f'/proc/{proc.pid}/task/{proc.pid}/children').read_text().split()
    matches = [int(p) for p in children if Path(f'/proc/{p}/exe').resolve(strict=True) == pinned]
    if len(matches) != 1:
        raise ValueError('could not bind file-manager trial to one compositor')
    pid = matches[0]
    runtime = Path(environment['XDG_RUNTIME_DIR'])
    display = helpers['display_for'](runtime, pid)
    metadata = runtime / 'labwc' / f'views-{pid}.json'
    if args.copies_runner or args.bookmark_runner or args.calc_smoke or args.rename_runner or args.photos_runner:
        # The pinned public scorer opens each parent directory read-only.
        # Keep artifacts in a private disk-backed tree under a readable parent.
        label = ('calc-diagnostic' if args.calc_smoke else
                 'bookmark-diagnostic' if args.bookmark_runner else
                 'rename-diagnostic' if args.rename_runner else
                 'photos-diagnostic' if args.photos_runner else 'public-copies')
        root = Path(tempfile.mkdtemp(prefix=f'k3-{label}-', dir='/var/tmp'))
        metrics['workspace_root'] = str(root)
    else:
        root = args.result.parent / 'file-copy'
        root.mkdir(mode=0o700)
    home = root / 'home'
    home.mkdir(mode=0o700)
    file_env = dict(environment, HOME=str(home), WAYLAND_DISPLAY=display,
                    XDG_CONFIG_HOME=str(root / 'config'), XDG_DATA_HOME=str(root / 'data'),
                    XDG_CACHE_HOME=str(root / 'cache'), TMPDIR=str(root), TMP=str(root), TEMP=str(root))
    calls = itertools.count(3)
    application = None
    manager_mode = args.bookmark_manager_ocr_root is not None or args.bookmark_manager_add
    two_launches = manager_mode or args.calc_smoke
    model_order = args.order_relay_host is not None
    totals = args.calc_totals_ocr_root is not None
    sort = args.calc_sort_diagnostic
    public_calc_task = 'sort' if sort else 'totals' if totals else 'profit'
    invoice = args.calc_invoice_runner is not None
    export = args.calc_export_runner is not None
    children = []
    operation_counts = metrics['operation_counts']
    allowed_tools = {'observe_window', 'reobserve_window', 'press_key'}
    if args.rename_inspect_field or args.rename_inspect_properties:
        allowed_tools.add('inspect_rename_field')
    if args.rename_inspect_menu:
        allowed_tools.add('inspect_rename_menu')
    totals_click = totals and not args.calc_totals_shortcut
    if args.copies_runner or manager_mode or totals_click or args.rename_runner or args.photos_runner:
        allowed_tools.add('click')
    if model_order:
        allowed_tools.add('click')
    if args.bookmark_manager_drag or invoice:
        allowed_tools.add('drag')
    sys.path.insert(0, str(launcher.parent))
    from labwc_files_fixture import files_smoke
    from labwc_mcp_client import ControlledWindow, NewDecisionRequired, confirmed_stale_refusal
    if audit is not None:
        from k3_compositor_audit import drain_socket
        audit['compositor_pid'] = pid
        audit_timeout = 120 if args.copies_runner or args.photos_runner or two_launches else 35
        if (args.photos_relay_host is not None or args.calc_export_relay_host is not None
                or args.bookmark_relay_host is not None or args.calc_unicode_relay_host is not None):
            audit_timeout = 400
        audit['future'] = audit['pool'].submit(drain_socket, audit['reader'], pid, os.geteuid(),
                                                timeout=audit_timeout)

    def snapshot():
        with metadata.open('rb') as stream:
            data = stream.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            raise ValueError('oversized view metadata')
        doc = json.loads(data)
        if doc.get('pid') != pid or doc.get('wayland_display') != display:
            raise ValueError('unexpected view metadata identity')
        return doc

    inspection_view = None
    inspection_token = None
    confirmation_capture = False
    confirmation_token = None
    confirmation_attempted = False
    properties_view = None
    properties_token = None
    export_view = None
    export_token = None
    export_open_point = None
    export_open_step = 0
    export_popup_read = False
    export_target_check = None
    export_target_name_anchor = None
    export_popup_select = False
    export_popup_click_args = None
    export_filename_key = False
    export_quit_step = None
    export_quit_title = None
    export_browser_command = None
    export_browser_pin = None
    export_browser_step = None

    def call(name, **params):
        nonlocal confirmation_attempted, export_open_step, export_popup_click_args, export_quit_step
        if ((name not in allowed_tools
             and not (args.calc_totals_inspect_dialog and name == 'inspect_sheet_dialog' and inspection_view is not None)
             and not (name == 'inspect_export_dialog' and export_view is not None)
             and not (name == 'observe_window_popup' and export_popup_read)
             and not (name == 'inspect_export_target' and export_target_check is not None)
             and not (name == 'inspect_window_document' and export_browser_pin is not None)
             and not (name == 'inspect_window_document' and args.bookmark_create_page
                      and metrics.get('bookmark_phase') == 'verify_bookmark_source')
             and not (name == 'inspect_bookmark_manager' and args.bookmark_manager_add)
             and not (name == 'inspect_bookmark_editor' and args.bookmark_manager_editor
                       and metrics.get('bookmark_phase') in ('read_add_editor', 'fill_folder_editor',
                                                            'submit_folder_editor', 'close_folder_manager',
                                                            'fill_bookmark_editor', 'submit_bookmark_editor',
                                                            'close_bookmark_manager'))
             and not (export_popup_select and name in ('observe_window_popup_for_click', 'click_window_popup'))
             and not (name == 'click' and (export_open_point is not None or export_browser_step is not None)))
                or application is None or application.poll() is not None
                or params.get('app') != str(application.pid)):
            raise ValueError('request outside the current trial window scope')
        if (name in ('inspect_bookmark_manager', 'inspect_bookmark_editor')
                or (name == 'inspect_window_document' and args.bookmark_create_page)):
            pin = audit.get('target') if audit else None
            if pin is None or pin[1] != application.pid:
                raise ValueError('bookmark manager inspection requires the registered Chromium view')
            expected = {'app': str(application.pid), 'compositor_pid': str(pid), 'view_id': str(pin[0])}
            if args.bookmark_create_page and (name == 'inspect_window_document' or (
                    name == 'inspect_bookmark_editor' and metrics.get('bookmark_phase') in (
                        'fill_bookmark_editor', 'submit_bookmark_editor'))):
                expected['expected_url'] = (root / f'fixture/workspace/page-{args.bookmark_trial}.html').as_uri()
            if params != expected:
                raise ValueError('bookmark inspection does not match the registered Chromium view and fixture')
        if export_browser_pin is not None:
            if export_browser_step is None or application.pid != export_browser_pin[0]:
                raise ValueError('Chromium preview request outside an active step')
            owner, view = export_browser_pin
            mode, point, index = export_browser_step
            preview_url = (root / f'export-{args.calc_export_trial}/workspace/orders.html').as_uri()
            authorize_export_browser_step(snapshot(), pid, owner, view, mode, point, index, name, params,
                                          expected_url=preview_url)
            export_browser_step[2] += 1
            audit['targets'].add((view, owner))
        elif export_quit_step is not None:
            parent, owner = audit['target']
            if owner != application.pid:
                raise ValueError('export document owner changed before exit')
            authorize_export_close(snapshot(), pid, owner, parent, export_quit_step, name, params,
                                   expected_title=export_quit_title)
            export_quit_step += 1
        elif export_view is not None:
            parent, owner = audit['target']
            if owner != application.pid:
                raise ValueError('export dialog owner changed')
            if export_popup_select:
                authorize_export_popup_selection(snapshot, pid, owner, parent, export_view, export_token,
                                                 export_popup_click_args, name, params)
                if name == 'click_window_popup':
                    export_popup_click_args = None
            elif export_open_point is None:
                authorize_export_dialog_request(snapshot, pid, owner, parent, export_view, export_token,
                                                name, params, popup=export_popup_read, save_as=args.calc_export_save_as,
                                                target=export_target_check, name_anchor=export_target_name_anchor)
            else:
                authorize_export_dropdown_request(snapshot, pid, owner, parent, export_view,
                                                  export_open_step, export_open_point, name, params,
                                                  save_as=args.calc_export_save_as,
                                                  closed_selection=args.calc_export_select_closed,
                                                   filename_focus=metrics.get('export_phase') == 'focus_save_filename',
                                                   filename_key=export_filename_key,
                                                   submit=metrics.get('export_phase') == 'submit_save_once')
                export_open_step += 1
            audit['targets'].add((export_view, owner))
        elif properties_view is not None:
            parent, owner = audit['target']
            observing = (name == 'observe_window' and properties_token is None
                         and params.get('compositor_pid') == str(pid)
                         and params.get('view_id') == str(properties_view))
            inspecting = (name == 'inspect_rename_field' and properties_token is not None
                          and params.get('observation_id') == properties_token)
            if (not (observing or inspecting) or owner != application.pid
                    or active_rename_properties(snapshot(), pid, owner, parent) != properties_view):
                raise ValueError('properties inspection prohibits input and target changes')
            audit['targets'].add((properties_view, owner))
        elif name in ('inspect_rename_field', 'inspect_rename_menu'):
            target = audit.get('target') if audit else None
            views = [v for v in snapshot()['views'] if v['pid'] == application.pid and v['visible']]
            phase = 'inspect_menu' if name == 'inspect_rename_menu' else 'inspect'
            if (metrics.get('rename_phase') != phase or len(views) != 1 or not views[0]['activated']
                    or views[0]['type'] != 'xdg_shell' or target != (views[0]['id'], application.pid)):
                raise ValueError('rename inspection requires the original active file manager window')
        if name == 'drag' and (len(children) != (1 if invoice else 2) or audit is None
                               or audit.get('target', (None, None))[1] != application.pid):
            raise ValueError('drag requires the independently registered browser window')
        if model_order and name == 'click' and (len(children) != 1 or audit.get('target') is None):
            raise ValueError('order selection is restricted to the registered browser window')
        if totals and name == 'click' and (len(children) != 1 or audit is None or audit.get('target') is None):
            raise ValueError('sheet creation is restricted to the registered Calc window')
        if inspection_view is not None:
            capturing = (name == 'observe_window' and (inspection_token is None or confirmation_capture)
                         and params.get('view_id') == str(inspection_view)
                         and params.get('compositor_pid') == str(pid))
            inspecting = (name == 'inspect_sheet_dialog' and inspection_token is not None
                          and params.get('observation_id') == inspection_token)
            confirming = (args.calc_totals_confirm_dialog and not confirmation_attempted
                          and name == 'press_key' and params.get('key') == 'Return'
                          and confirmation_token is not None and params.get('observation_id') == confirmation_token)
            if not (capturing or inspecting or confirming):
                raise ValueError('Calc child inspection prohibits input and target changes')
            original_view, owner = audit['target']
            if (owner != application.pid or active_calc_child(snapshot(), pid, owner, original_view) != inspection_view):
                raise ValueError('Calc child identity changed before observation')
            audit['targets'].add((inspection_view, owner))
            if confirming:
                confirmation_attempted = True
        elif export_browser_pin is None and export_view is None and properties_view is None and audit is not None and name == 'observe_window':
            views = [view for view in snapshot()['views'] if view['pid'] == application.pid
                     and view['visible'] and view['type'] == 'xdg_shell']
            if (len(views) != 1 or params.get('view_id') != str(views[0]['id'])
                    or params.get('compositor_pid') != str(pid)):
                raise ValueError('capture does not name the independently verified test window')
            target = (views[0]['id'], application.pid)
            if audit.get('target', target) != target:
                raise ValueError('audited trial target changed')
            audit['target'] = target
            audit.setdefault('targets', set()).add(target)
        identifier = next(calls)
        send(proc.stdin, 'tools/call', identifier, {'name': name, 'arguments': params})
        reply = wait_reply(proc.stdout, identifier, limit=12 * 1024 * 1024)
        operation_counts[name] = operation_counts.get(name, 0) + 1
        if confirmed_stale_refusal(reply, name, params.get('app'), params.get('observation_id')):
            metrics['confirmed_stale_refusals'] += 1
        else:
            category = refusal_category(reply)
            if category is not None:
                key = f'{name}:{category}'
                metrics['refusals'][key] = metrics['refusals'].get(key, 0) + 1
        return reply

    def inspect_calc_child():
        nonlocal inspection_view, inspection_token, confirmation_capture, confirmation_token
        from labwc_totals_fixture import calc_dialog_hints

        if audit is None or application is None or len(children) != 1 or inspection_view is not None:
            raise ValueError('unavailable Calc child inspection scope')
        parent, owner = audit['target']
        if owner != application.pid:
            raise ValueError('Calc document owner changed')
        inspection_view = active_calc_child(snapshot(), pid, owner, parent)
        reader = ControlledWindow(call, owner, compositor_pid=pid, view_id=inspection_view)
        try:
            inspection_token, png, _, _ = reader._capture()
            ax = reader._request('inspect_sheet_dialog', observation_id=inspection_token)
            if ax.get('isError') is False:
                hints = ax.get('structuredContent')
                keys = {'editable_entries', 'focused_sheet2_fields', 'ok_buttons', 'cancel_buttons'}
                if (not isinstance(hints, dict) or set(hints) != keys | {'name_title'}
                        or hints['name_title'] not in ('true', 'false')
                        or any(not isinstance(hints[key], str) or not hints[key].isascii()
                               or not hints[key].isdecimal() or len(hints[key]) > 2 or int(hints[key]) > 48
                               for key in keys)):
                    raise ValueError('unexpected structured dialog hints')
                metrics['totals_dialog_ax'] = {**{key: int(hints[key]) for key in keys},
                                               'name_title': hints['name_title'] == 'true'}
            else:
                metrics['totals_dialog_ax_refused'] = True
            visual = calc_dialog_hints(png, args.calc_totals_ocr_root)
            metrics['totals_dialog_hints'] = visual
            if args.calc_totals_confirm_dialog:
                def arm(token):
                    nonlocal confirmation_token
                    if token == inspection_token or confirmation_token is not None:
                        raise ValueError('confirmation needs a different observation')
                    confirmation_token = token

                confirmation_capture = True
                try:
                    confirm_sheet2(reader, png, metrics.get('totals_dialog_ax'), visual, arm)
                finally:
                    confirmation_capture = False
                metrics['totals_dialog_return_queued'] = True
                deadline = time.monotonic() + 4
                while time.monotonic() < deadline:
                    if original_calc_restored(snapshot(), pid, owner, parent, inspection_view):
                        metrics['totals_document_focus_restored'] = True
                        inspection_view = None
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError('original Calc document did not regain focus; no save')
            return visual
        finally:
            metrics['operation_ms'].extend(reader.operation_ms)

    def inspect_rename_properties():
        nonlocal properties_view, properties_token
        if (audit is None or application is None or len(children) != 1 or properties_view is not None
                or metrics.get('rename_phase') != 'inspect_properties'):
            raise ValueError('unavailable rename properties scope')
        parent, owner = audit['target']
        if owner != application.pid:
            raise ValueError('rename properties owner changed')
        properties_view = wait_rename_properties(snapshot, pid, owner, parent)
        reader = ControlledWindow(call, owner, compositor_pid=pid, view_id=properties_view)
        try:
            properties_token, _, _, _ = reader._capture()
            return reader._request('inspect_rename_field', observation_id=properties_token)
        finally:
            metrics['operation_ms'].extend(reader.operation_ms)

    def observe_export_child():
        nonlocal export_view, export_token, export_open_point, export_open_step, export_popup_read
        nonlocal export_popup_select, export_popup_click_args
        nonlocal export_target_check, export_target_name_anchor
        nonlocal export_filename_key
        nonlocal export_quit_step, export_quit_title
        parent, owner = audit['target']
        expected_title = 'save as' if args.calc_export_save_as else 'export'
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            doc = snapshot()
            visible = [v for v in doc['views'] if v['pid'] == owner and v['visible']]
            metrics['export_views'] = {
                'visible': len(visible), 'active': sum(bool(v['activated']) for v in visible),
                'native_children': sum(v.get('parent_view_id') == parent for v in visible),
                'matching_dialog_title': sum(v['title'].strip().casefold() == expected_title for v in visible),
            }
            if len(visible) != 1 or visible[0]['id'] != parent or not visible[0]['activated']:
                export_view = active_calc_export(doc, pid, owner, parent, save_as=args.calc_export_save_as)
                reader = ControlledWindow(call, owner, compositor_pid=pid, view_id=export_view)
                try:
                    export_token, image, image_width, image_height = reader._capture()
                    inspection = reader._request('inspect_export_dialog', observation_id=export_token)
                    if inspection.get('isError') is not False:
                        detail = inspection.get('structuredContent')
                        allowed = ('inspection_unavailable', 'observation_mismatch', 'observation_inactive_or_expired',
                                   'atspi_unavailable', 'binding_before', 'binding_after', 'expired_after',
                                   'window_role', 'ax_timeout', 'ax_budget', 'ax_identity', 'ax_parent',
                                   'ax_parent_missing', 'ax_parent_identity', 'ax_parent_chain_limit',
                                   'ax_parent_state', 'ax_parent_role', 'ax_parent_nested_window',
                                   'ax_node_state', 'ax_nested_window', 'ax_children', 'ax_visitor_refused',
                                   'no_hints', 'no_visible_controls')
                        if isinstance(detail, dict) and set(detail) <= {'inspection_refusal', 'refused_parent_role_id'}:
                            reason = detail.get('inspection_refusal')
                            if reason in allowed:
                                metrics['export_ax_refusal'] = reason
                            role = detail.get('refused_parent_role_id')
                            if (reason in ('ax_parent_role', 'ax_parent_nested_window') and type(role) is str
                                    and role.isascii() and role.isdecimal() and len(role) <= 3 and 0 < int(role) <= 256):
                                metrics['export_ax_refused_parent_role_id'] = int(role)
                        raise RuntimeError('export dialog inspection was refused')
                    hints = inspection.get('structuredContent')
                    keys = {'visible_controls', 'combo_boxes', 'editable_entries', 'html_calc_labels',
                            'export_buttons', 'cancel_buttons', 'skipped_directory_lists', 'verified_layout_links',
                            'skipped_hidden_menu_links', *EXPORT_FORMAT_COUNTS}
                    if (not isinstance(hints, dict) or set(hints) - {'format_combo_bounds'} != keys
                            or any(type(value) is not str or not value.isascii() or not value.isdecimal()
                                   or len(value) > 3 or int(value) > 160 for value in (hints[key] for key in keys))):
                        raise ValueError('unexpected export dialog hints')
                    metrics['export_ax_hints'] = {key: int(hints[key]) for key in keys}
                    state = visible_export_format_state(inspection)
                    if 'format_combo_bounds' in hints:
                        bounds = hints['format_combo_bounds']
                        fields = bounds.split(',') if type(bounds) is str and len(bounds) <= 29 else []
                        if (len(fields) != 6 or hints['format_combo_candidates'] != '1'
                                or not all(v.isascii() and v.isdecimal() and len(v) <= 4 for v in fields)):
                            raise ValueError('unexpected export format coordinates')
                        x, y, w, h, view_w, view_h = map(int, fields)
                        if (view_w, view_h) == (image_width, image_height) and 0 <= x < x+w <= view_w and 0 <= y < y+h <= view_h:
                            metrics['export_format_location'] = {'x': x, 'y': y, 'width': w, 'height': h}
                        else:
                            metrics['export_format_geometry_mismatch'] = True
                    if not (args.calc_export_open_format or args.calc_export_open_format_keyboard):
                        return image
                    metrics['export_popup_before'] = read_export_popup_hints(snapshot(), pid, owner, parent, export_view,
                                                                          save_as=args.calc_export_save_as)
                    metrics['export_phase'] = 'open_format'

                    def send_format_input(action, checked_image):
                        nonlocal export_open_point, export_open_step

                        def choose(fresh):
                            if fresh != checked_image:
                                raise NewDecisionRequired('export dialog changed since the format control was checked')
                            if isinstance(action, str):
                                return {'tool': 'press_key', 'key': action}
                            return {'tool': 'click', 'x': action[0], 'y': action[1]}

                        export_open_point, export_open_step = action, 0
                        try:
                            if reader.step(choose) != 'queued':
                                raise RuntimeError('export dropdown input was not acknowledged')
                        finally:
                            export_open_point = None

                    if args.calc_export_open_format_keyboard:
                        metrics['export_phase'] = 'focus_format'

                        def inspect_format_focus():
                            nonlocal export_token
                            time.sleep(.1)
                            export_token = None
                            export_token, fresh, _, _ = reader._capture()
                            inspection = reader._request('inspect_export_dialog', observation_id=export_token)
                            return fresh, visible_export_format_state(inspection)

                        image = navigate_export_format(image, state, inspect_format_focus, send_format_input,
                                                       metrics, NewDecisionRequired,
                                                       focus_only=args.calc_export_select_closed)
                    else:
                        send_format_input(export_dropdown_point(metrics.get('export_format_location')), image)
                        metrics['export_format_click_queued'] = True
                    if args.calc_export_select_closed:
                        from labwc_export_fixture import export_filter_bounds, selected_calc_html

                        metrics['export_phase'] = 'select_format'
                        metrics['export_format_down_count'] = 0
                        metrics['export_format_selection_refreshes'] = 0
                        deadline = time.monotonic() + 32
                        seen = set()
                        while time.monotonic() < deadline:
                            if read_export_popup_hints(snapshot(), pid, owner, parent, export_view, save_as=True) != {
                                    'present': False, 'keyboard_focus': False}:
                                raise ValueError('format navigation opened a popup; stop without saving')
                            export_token = None
                            export_token, fresh, width, height = reader._capture()
                            reply = reader._request('inspect_export_dialog', observation_id=export_token)
                            state = visible_export_format_state(reply)
                            if export_format_key(state, 0) != 'Alt+Down':
                                raise ValueError('format selector lost verified keyboard focus')
                            bounds = export_filter_bounds(reply, width, height)
                            if selected_calc_html(fresh, bounds, args.calc_export_ocr_root):
                                metrics['export_html_filter_selected'] = True
                                return fresh
                            if metrics['export_format_down_count'] >= 24 or fresh in seen:
                                raise ValueError('HTML filter not reached within the verified selection path')
                            try:
                                send_format_input('Down', fresh)
                            except NewDecisionRequired:
                                if metrics['export_format_selection_refreshes'] >= 6:
                                    raise
                                metrics['export_format_selection_refreshes'] += 1
                            else:
                                seen.add(fresh)
                                metrics['export_format_down_count'] += 1
                        raise RuntimeError('format selection deadline expired before saving')
                    metrics['export_phase'] = 'observe_format'
                    time.sleep(.2)
                    export_token = None
                    export_token, changed, _, _ = reader._capture()
                    metrics['export_format_image_changed'] = changed != image
                    metrics['export_popup_after'] = read_export_popup_hints(snapshot(), pid, owner, parent, export_view,
                                                                         save_as=args.calc_export_save_as)
                    if args.calc_export_observe_popup:
                        from labwc_export_fixture import decode_readonly_export_popup

                        export_popup_read = True
                        try:
                            reply = reader._request('observe_window_popup', observation_id=export_token)
                        finally:
                            export_popup_read = False
                        popup = decode_readonly_export_popup(reply)
                        if args.calc_export_select_popup:
                            from labwc_export_fixture import (choose_export_popup_bounds, confirm_selected_format,
                                                              export_filter_bounds, export_frame_observation,
                                                              html_row_point, popup_click_target)

                            metrics['export_phase'] = 'select_popup_format'
                            hints, rows = export_frame_observation(popup, args.calc_export_ocr_root, popup=True)
                            metrics['export_popup_ocr_hints'] = hints
                            if args.calc_export_relay_host is None:
                                bounds = hints['html_locator'].get('bounds')
                            else:
                                relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                                policy = relay['ExportRelay'](args.calc_export_relay_host, args.calc_export_relay_port,
                                                              args.calc_export_model)
                                bounds = choose_export_popup_bounds(rows, policy, metrics)
                            html_row_point(bounds)
                            export_token = None
                            export_token, _, _, _ = reader._capture()
                            export_popup_select = True
                            try:
                                recapture = reader._request('observe_window_popup_for_click', observation_id=export_token)
                                export_popup_click_args = popup_click_target(recapture, popup, bounds)
                                delivery = reader._request('click_window_popup', **export_popup_click_args)
                                if delivery.get('isError') is not False or delivery.get('content') != [{
                                        'type': 'text', 'text': 'Targeted popup click queued; application effect unverified.'}]:
                                    raise RuntimeError('popup click not acknowledged; stop without replay')
                            finally:
                                export_popup_select = False
                                export_popup_click_args = None
                            metrics['export_popup_click_queued'] = True
                            time.sleep(.2)
                            if read_export_popup_hints(snapshot(), pid, owner, parent, export_view, save_as=True) != {
                                    'present': False, 'keyboard_focus': False}:
                                raise ValueError('popup still present after click')
                            export_token = None
                            export_token, fresh, width, height = reader._capture()
                            inspection = reader._request('inspect_export_dialog', observation_id=export_token)
                            if inspection.get('isError') is not False:
                                raise ValueError('selected format readback was refused')
                            filter_bounds = export_filter_bounds(inspection, width, height)
                            evidence = confirm_selected_format(fresh, filter_bounds,
                                                               args.calc_export_ocr_root)
                            metrics['export_selected_format_readback'] = evidence
                            if not evidence['calc_html']:
                                raise ValueError('selected format did not match Calc HTML')
                            metrics['export_html_filter_selected'] = True
                            if args.calc_export_inspect_target:
                                from labwc_export_fixture import observe_filename_label, same_export_target_evidence

                                metrics['export_phase'] = 'inspect_save_target'
                                target = root / f'export-{args.calc_export_trial}' / 'workspace' / 'orders.html'
                                if target.parent.resolve(strict=True) != target.parent or os.path.lexists(target):
                                    raise ValueError('save target must be a new path in the isolated workspace')
                                def inspect_target(reference, bounds, *, name_anchor=None):
                                    nonlocal export_token, export_target_check, export_target_name_anchor
                                    if name_anchor is None:
                                        name_anchor = observe_filename_label(reference, args.calc_export_ocr_root, bounds)
                                    export_token = None
                                    export_token, checked, w, h = reader._capture()
                                    if not same_export_target_evidence(reference, checked, bounds):
                                        raise ExportEvidenceChanged('save dialog label or format changed before read-only inspection')
                                    export_target_check, export_target_name_anchor = str(target), name_anchor
                                    try:
                                        reply = reader._request('inspect_export_target', observation_id=export_token,
                                                                target=export_target_check, file_name_label=name_anchor)
                                    finally:
                                        export_target_check = None
                                        export_target_name_anchor = None
                                    return checked, w, h, export_target_evidence(reply)

                                def observe_selected_target():
                                    nonlocal export_token
                                    # A click may change layout or styling. Derive the label and
                                    # selector geometry again from a fresh, independently pinned view.
                                    export_token = None
                                    export_token, focused_image, w, h = reader._capture()
                                    focused_inspection = reader._request('inspect_export_dialog', observation_id=export_token)
                                    if focused_inspection.get('isError') is not False:
                                        raise ValueError('refreshed format readback was refused')
                                    focused_bounds = export_filter_bounds(focused_inspection, w, h)
                                    confirmed = confirm_selected_format(focused_image, focused_bounds, args.calc_export_ocr_root)
                                    if not confirmed['calc_html']:
                                        raise ValueError('refreshed dialog did not verify Calc HTML')
                                    return focused_image, focused_bounds, confirmed, inspect_target(focused_image, focused_bounds)

                                reference, reference_bounds = fresh, filter_bounds
                                try:
                                    checked, w, h, target_evidence = inspect_target(reference, reference_bounds)
                                except ExportEvidenceChanged:
                                    metrics['export_target_readback_refreshes'] = 1
                                    reference, reference_bounds, _, readback = refresh_export_target_readback(
                                        observe_selected_target, metrics)
                                    checked, w, h, target_evidence = readback
                                metrics['export_target_evidence'] = target_evidence
                                if args.calc_export_focus_filename:
                                    metrics['export_phase'] = 'focus_save_filename'
                                    for attempt in range(4):
                                        if target_evidence['file_name_focused']:
                                            break
                                        try:
                                            send_format_input(export_filename_point(target_evidence, w, h), checked)
                                        except NewDecisionRequired:
                                            if attempt == 3:
                                                raise
                                            reference, reference_bounds, _, readback = refresh_export_target_readback(
                                                observe_selected_target, metrics)
                                            checked, w, h, target_evidence = readback
                                        else:
                                            metrics['export_filename_click_queued'] = True
                                            time.sleep(.15)
                                            reference, reference_bounds, confirmed, readback = refresh_export_target_readback(
                                                observe_selected_target, metrics)
                                            metrics['export_format_after_filename_click'] = confirmed
                                            checked, w, h, target_evidence = readback
                                            break
                                    metrics['export_target_evidence_after_focus'] = target_evidence
                                    if not target_evidence['file_name_focused']:
                                        raise ValueError('the verified filename field did not report focus')
                                    metrics['export_filename_focus_verified'] = True
                                    if args.calc_export_enter_target:
                                        metrics['export_phase'] = 'enter_save_target'
                                        verified_target, keys = export_path_keys(root, args.calc_export_trial)
                                        if verified_target != target:
                                            raise ValueError('export path changed after focus verification')
                                        anchor = observe_filename_label(reference, args.calc_export_ocr_root, reference_bounds)

                                        def inspect_filename_for_key():
                                            return inspect_target(reference, reference_bounds, name_anchor=anchor)

                                        def send_filename_key(key, image):
                                            nonlocal export_filename_key
                                            export_filename_key = True
                                            try:
                                                send_format_input(key, image)
                                            finally:
                                                export_filename_key = False

                                        enter_export_path(keys, inspect_filename_for_key, send_filename_key,
                                                          metrics, NewDecisionRequired)
                                        entered_image, _, _, entered = inspect_filename_for_key()
                                        metrics['export_target_evidence_after_entry'] = entered
                                        if entered['target_input'] != 'absolute_match' or not entered['file_name_focused']:
                                            raise ValueError('explicit HTML target did not read back exactly')
                                        metrics['export_absolute_target_verified'] = True
                                        if args.calc_export_submit_once:
                                            metrics['export_phase'] = 'submit_save_once'
                                            submit_export_once(target, entered, entered_image, send_format_input)
                                            metrics['export_save_submission_queued'] = True
                                            metrics['export_phase'] = 'observe_save_outcome'
                                            deadline = time.monotonic() + 8
                                            while True:
                                                outcome = export_after_submit(snapshot(), pid, owner, parent, export_view)
                                                metrics['export_save_ui_outcome'] = outcome
                                                if (outcome not in ('document_active', 'save_dialog_active', 'no_active_view')
                                                        or (outcome == 'document_active' and target.is_file())
                                                        or time.monotonic() >= deadline):
                                                    break
                                                time.sleep(.15)
                                            if args.calc_export_close_saved and outcome == 'document_active' and target.is_file():
                                                artifact = target.lstat()
                                                if not (stat.S_ISREG(artifact.st_mode) and artifact.st_uid == os.geteuid()
                                                        and artifact.st_nlink == 1 and 0 < artifact.st_size <= 1024 * 1024):
                                                    raise ValueError('unexpected file at the HTML target')
                                                metrics['export_phase'] = 'close_saved_document'
                                                saved = ControlledWindow(call, owner, compositor_pid=pid, view_id=parent)

                                                def close_saved_document():
                                                    nonlocal export_quit_step, export_quit_title
                                                    export_quit_title = wait_saved_export_title(snapshot, pid, owner, parent)
                                                    metrics['export_quit_title_kind'] = (
                                                        'html' if 'orders.html' in export_quit_title else
                                                        'xlsx' if 'orders.xlsx' in export_quit_title else 'stem')
                                                    export_quit_step = 0
                                                    try:
                                                        saved.step(lambda _: {'tool': 'press_key', 'key': 'Ctrl+q'})
                                                    finally:
                                                        export_quit_step = None
                                                        export_quit_title = None

                                                try:
                                                    queue_saved_export_close(close_saved_document, NewDecisionRequired, metrics)
                                                finally:
                                                    reader.operation_ms.extend(saved.operation_ms)
                                                try:
                                                    exit_code = application.wait(timeout=8)
                                                except subprocess.TimeoutExpired:
                                                    raise RuntimeError('saved Calc document did not close without further input') from None
                                                metrics['export_calc_graceful_exit'] = exit_code == 0
                                                if exit_code != 0:
                                                    raise RuntimeError('saved Calc process did not exit successfully')
                                            return entered_image
                            return fresh
                        metrics['export_popup_observed'] = True
                        return popup
                    inspection = reader._request('inspect_export_dialog', observation_id=export_token)
                    state = visible_export_format_state(inspection)
                    if state is None:
                        metrics['export_menu_ax_inspection_refused'] = True
                    else:
                        metrics['export_menu_ax_state'] = state
                    return changed
                finally:
                    metrics['operation_ms'].extend(reader.operation_ms)
            time.sleep(.15)
        raise RuntimeError('no active export child appeared')

    def spawn(stack, cmd, env, *, stop_timeout, **kwargs):
        nonlocal application
        if args.calc_smoke:
            if export:
                if export_browser_command is None:
                    authorize_export_launch(root, args.calc_export_trial, children, cmd)
                else:
                    authorize_export_browser_launch(root, args.calc_export_trial, children, cmd, export_browser_command,
                                                    metrics.get('export_calc_graceful_exit') is True)
            elif invoice:
                authorize_invoice_launch(root, args.calc_invoice_trial, children, cmd)
            elif args.calc_profit_runner is not None:
                if (children or len(cmd) < 2 or Path(cmd[0]) != CALC
                        or Path(cmd[-1]) != root / f'{public_calc_task}-{args.calc_profit_trial}/workspace/orders.xlsx'):
                    raise ValueError('application or file is outside the public Calc diagnostic')
            else:
                authorize_calc_launch(root, args.browser_to_calc_smoke, children, cmd)
        else:
            allowed = '/usr/bin/chromium' if args.bookmark_runner else '/usr/bin/pcmanfm-qt'
            if (os.fspath(cmd[0]) != allowed or len(children) >= (2 if two_launches else 1)
                    or (application is not None and application.poll() is None)):
                raise ValueError('only the designated test application may start in this fixture')
            if manager_mode and cmd[-1] != (root / f'fixture/workspace/page-{args.bookmark_trial}.html').as_uri():
                raise ValueError('Chromium launches must open the isolated bookmark fixture')
            if args.rename_runner and list(map(os.fspath, cmd)) != [allowed, str(root / f'rename-{args.rename_trial}/workspace')]:
                raise ValueError('PCManFM-Qt must open the isolated rename workspace')
            if args.photos_runner and list(map(os.fspath, cmd)) != [allowed, str(root / f'photos-{args.photos_trial}/workspace')]:
                raise ValueError('PCManFM-Qt must open the isolated photos workspace')
        child = application = subprocess.Popen(cmd, env=env, **kwargs)
        children.append(child)
        if audit is not None:
            audit.pop('target', None)

        def stop_application():
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=stop_timeout)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        stack.callback(stop_application)
        return child

    @contextmanager
    def export_preview_scope(browser, compositor, view):
        nonlocal export_browser_pin, export_browser_step
        if (compositor != pid or browser is not application or audit is None
                or type(view) is not int or any(registered == view for registered, _ in audit['targets'])):
            raise ValueError('unexpected Chromium preview process or compositor')
        export_browser_pin = (browser.pid, view)

        @contextmanager
        def step(mode, point):
            nonlocal export_browser_step
            if export_browser_step is not None:
                raise ValueError('overlapping Chromium preview action')
            export_browser_step = [mode, point, 0]
            try:
                yield
            finally:
                export_browser_step = None

        try:
            yield call, step
        finally:
            export_browser_pin = None

    def exercise():
        nonlocal export_browser_command
        if args.calc_smoke:
            from labwc_bookmark_fixture import enable_private_a11y
            from labwc_calc_fixture import calc_smoke, public_profit_smoke
            enable_private_a11y(file_env)
            if export:
                from labwc_export_fixture import export_browser_visit, export_diagnostic

                def preview(work):
                    nonlocal export_browser_command
                    command = runpy.run_path(str(launcher.with_name('linux-labwc-mcp-smoke.py')))['browser_command']

                    def browser(profile, page):
                        nonlocal export_browser_command
                        export_browser_command = tuple(command('/usr/bin/chromium', profile, page, app_mode=False))
                        return export_browser_command

                    export_browser_visit(work, file_env, snapshot, spawn, browser, export_preview_scope,
                                         args.calc_export_ocr_root, metrics)

                return export_diagnostic(CALC, root, file_env, call, snapshot, spawn, observe_export_child,
                                         runner=args.calc_export_runner, libs=args.calc_score_libs,
                                         ocr_root=args.calc_export_ocr_root, trial=args.calc_export_trial,
                                         metrics=metrics, save_as=args.calc_export_save_as,
                                         submit_once=args.calc_export_submit_once,
                                         browser_visit=preview if args.calc_export_preview else None)
            if invoice:
                from labwc_invoice_fixture import invoice_diagnostic

                command = runpy.run_path(str(launcher.with_name('linux-labwc-mcp-smoke.py')))['browser_command']
                browser = lambda profile, page: command('/usr/bin/chromium', profile, page, app_mode=True)
                policy = None
                if args.invoice_relay_host is not None:
                    relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                    policy = relay['InvoiceRelay'](args.invoice_relay_host, args.invoice_relay_port,
                                                   args.calc_invoice_ocr_root)
                report = invoice_diagnostic(CALC, browser, root, file_env, call, snapshot, spawn,
                                            runner=args.calc_invoice_runner, libs=args.calc_score_libs,
                                            metrics=metrics, ocr_root=args.calc_invoice_ocr_root,
                                            trial=args.calc_invoice_trial, policy=policy)
                metrics['public_invoice'] = report
                return report['operation_ms']
            if args.calc_profit_runner is not None:
                policy = None
                totals_policy = None
                sort_policy = None
                if args.profit_relay_host is not None:
                    relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                    policy = relay['ProfitRelay'](args.profit_relay_host, args.profit_relay_port, args.profit_ocr_root)
                if args.totals_relay_host is not None:
                    relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                    totals_policy = relay['TotalsRelay'](args.totals_relay_host, args.totals_relay_port,
                                                         args.calc_totals_ocr_root)
                if args.sort_relay_host is not None:
                    relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                    sort_policy = relay['SortRelay'](args.sort_relay_host, args.sort_relay_port,
                                                     args.calc_sort_ocr_root)
                report = public_profit_smoke(CALC, root, file_env, call, snapshot, spawn,
                                             runner=args.calc_profit_runner, libs=args.calc_score_libs,
                                             metrics=metrics, trial=args.calc_profit_trial, policy=policy,
                                             totals_ocr_root=args.calc_totals_ocr_root,
                                             totals_shortcut=args.calc_totals_shortcut,
                                             inspect_dialog=inspect_calc_child if args.calc_totals_inspect_dialog else None,
                                             confirm_dialog=args.calc_totals_confirm_dialog, totals_policy=totals_policy,
                                             sort_diagnostic=sort, sort_policy=sort_policy)
                metrics[f'public_{public_calc_task}'] = report
                return report['operation_ms']
            browser = None
            choice = None
            if args.browser_to_calc_smoke:
                command = runpy.run_path(str(launcher.with_name('linux-labwc-mcp-smoke.py')))['browser_command']
                browser = lambda profile, page: command('/usr/bin/chromium', profile, page, app_mode=True)
            if model_order:
                relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                choice = relay['OrderRelay'](args.order_relay_host, args.order_relay_port, args.order_ocr_root)
            unicode_policy = None
            if args.calc_unicode_relay_host is not None:
                relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                unicode_policy = relay['UnicodeRelay'](args.calc_unicode_relay_host, args.calc_unicode_relay_port, None)
            report = calc_smoke(CALC, root, file_env, call, snapshot, spawn, metrics=metrics,
                                browser=browser, choice=choice, unicode_probe=args.calc_unicode_probe,
                                unicode_policy=unicode_policy)
            metrics['calc_diagnostic'] = report
            return report['operation_ms']
        if args.bookmark_runner:
            from labwc_bookmark_fixture import bookmark_diagnostic
            helpers = runpy.run_path(str(launcher.with_name('linux-labwc-mcp-smoke.py')))
            policy = None
            if args.bookmark_relay_host is not None:
                relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                policy = relay['BookmarkRelay'](args.bookmark_relay_host, args.bookmark_relay_port, None)
            report = bookmark_diagnostic(root, file_env, call, snapshot, spawn, str(args.bookmark_runner),
                                         helpers['browser_command'], folder_probe=args.bookmark_folder_probe,
                                         manager_ocr_root=args.bookmark_manager_ocr_root,
                                         manager_drag=args.bookmark_manager_drag,
                                         manager_add=args.bookmark_manager_add, metrics=metrics,
                                         manager_editor=args.bookmark_manager_editor,
                                         editor_ocr_root=args.bookmark_editor_ocr_root,
                                         create_folder=args.bookmark_create_folder,
                                         create_bookmark=args.bookmark_create_page,
                                         trial=args.bookmark_trial, policy=policy)
            metrics['bookmark_diagnostic'] = report
            return report['operation_ms']
        if args.copies_runner:
            from labwc_copies_fixture import copies_smoke
            relay_api = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
            relay = relay_api['CopiesRelay'](args.relay_host, args.relay_port)
            report = copies_smoke('/usr/bin/pcmanfm-qt', root, file_env, call, snapshot, spawn,
                                  runner=str(args.copies_runner), trial=args.copies_trial, model=relay.model,
                                  ocr_root=args.ocr_root, managed_teardown=True, choice=relay)
            metrics['public_copies'] = report
            return report['operation_ms']
        if args.photos_runner:
            from labwc_bookmark_fixture import enable_private_a11y
            from labwc_photos_fixture import photos_diagnostic

            enable_private_a11y(file_env)
            policy = None
            if args.photos_relay_host is not None:
                relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                policy = relay['PhotosRelay'](args.photos_relay_host, args.photos_relay_port,
                                              args.photos_ocr_root, model=args.photos_model)
            report = photos_diagnostic(root, file_env, call, snapshot, spawn, runner=args.photos_runner,
                                       ocr_root=args.photos_ocr_root, trial=args.photos_trial, metrics=metrics,
                                       policy=policy)
            metrics['public_photos'] = report
            return report['operation_ms']
        if args.rename_runner:
            from labwc_bookmark_fixture import enable_private_a11y
            from labwc_rename_fixture import rename_diagnostic

            enable_private_a11y(file_env)
            policy = None
            if args.rename_relay_host is not None:
                relay = runpy.run_path(str(launcher.with_name('k3-copies-relay.py')))
                policy = relay['RenameRelay'](args.rename_relay_host, args.rename_relay_port, args.rename_ocr_root)
            report = rename_diagnostic(root, file_env, call, snapshot, spawn, runner=args.rename_runner,
                                       ocr_root=args.rename_ocr_root, trial=args.rename_trial, metrics=metrics,
                                       inspect_field=args.rename_inspect_field,
                                       inspect_properties=inspect_rename_properties if args.rename_inspect_properties else None,
                                       inspect_menu=args.rename_inspect_menu,
                                        probe_character=args.rename_probe_character, commit_probe=args.rename_commit_probe,
                                        policy=policy)
            metrics['public_rename'] = report
            return report['operation_ms']
        return files_smoke('/usr/bin/pcmanfm-qt', root, file_env, call, snapshot, spawn, managed_teardown=True)

    if args.headless_keyboard_fixture:
        fixtures = runpy.run_path(str(launcher.with_name('linux-labwc-mcp-smoke.py')))
        # Register capability on the pinned private seat only. All input still
        # goes through the observed, focus-checked MCP keyboard channel.
        with ExitStack() as devices:
            devices.enter_context(fixtures['fixture_device'](runtime / display, keyboard=True,
                                                             compositor_pid=pid))
            if (args.copies_runner or manager_mode or model_order or totals_click or invoice or args.rename_runner
                    or args.photos_runner or args.calc_export_open_format or args.calc_export_select_popup):
                devices.enter_context(fixtures['fixture_device'](runtime / display, compositor_pid=pid))
            durations = exercise()
    else:
        durations = exercise()
    file_passed = metrics['bookmark_diagnostic']['file_score']['passed'] if args.bookmark_runner else True
    if args.calc_profit_runner is not None:
        file_passed = metrics[f'public_{public_calc_task}']['file_score']['passed']
    if invoice:
        file_passed = metrics['public_invoice']['file_score']['passed']
    if args.rename_runner:
        file_passed = metrics['public_rename']['file_score']['passed']
    if args.photos_runner:
        file_passed = metrics['public_photos']['file_score']['passed']
    if export:
        file_passed = False
    return dict(metrics, operation_ms=durations, file_check_passed=file_passed)


def publish(path, payload):
    parent = path.parent
    info = parent.lstat()
    if (not path.is_absolute() or parent.resolve(strict=True) != parent or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError('probe result requires a private directory owned by the session account')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(payload, stream)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('root', 'config-dir', 'result'):
        parser.add_argument('--' + key, required=True, type=Path)
    parser.add_argument('--expect-release', required=True)
    parser.add_argument('--pcmanfm-copy', action='store_true', help='run the dedicated file-manager fixture')
    parser.add_argument('--headless-keyboard-fixture', action='store_true',
                        help='register an inert keyboard on the pinned private test seat')
    parser.add_argument('--compositor-audit', action='store_true', help='request a separate compositor witness')
    parser.add_argument('--copies-runner', type=Path, help='run the frozen public copies fixture')
    parser.add_argument('--photos-runner', type=Path, help='diagnose copying the frozen JPEG fixture')
    parser.add_argument('--photos-ocr-root', type=Path)
    parser.add_argument('--photos-relay-host')
    parser.add_argument('--photos-relay-port', type=int)
    parser.add_argument('--photos-model', default='qwen2.5:0.5b')
    parser.add_argument('--photos-trial', type=int, choices=(1, 2, 3), default=1)
    parser.add_argument('--rename-runner', type=Path, help='inspect F2 in the frozen public rename fixture')
    parser.add_argument('--rename-ocr-root', type=Path)
    parser.add_argument('--rename-relay-host')
    parser.add_argument('--rename-relay-port', type=int)
    parser.add_argument('--rename-inspect-field', action='store_true', help='read fixed focused-field clues after F2')
    parser.add_argument('--rename-probe-character', action='store_true', help='validate and cancel a single inline edit')
    parser.add_argument('--rename-commit-probe', action='store_true', help='commit the verified inline edit instead of cancelling')
    parser.add_argument('--rename-inspect-properties', action='store_true', help='observe the pinned rename fixture properties child')
    parser.add_argument('--rename-inspect-menu', action='store_true', help='inspect the file menu on the pinned rename fixture')
    parser.add_argument('--rename-trial', type=int, choices=(1, 2, 3), default=1)
    parser.add_argument('--calc-smoke', action='store_true', help='diagnose saving and reopening an isolated Calc workbook')
    parser.add_argument('--calc-unicode-probe', action='store_true', help='check isolated native Unicode entry into Calc')
    parser.add_argument('--calc-unicode-relay-host')
    parser.add_argument('--calc-unicode-relay-port', type=int)
    parser.add_argument('--calc-profit-runner', type=Path, help='diagnose the frozen public profit fixture')
    parser.add_argument('--calc-profit-trial', type=int, choices=(1, 2, 3), default=1)
    parser.add_argument('--calc-sort-diagnostic', action='store_true', help='diagnose sorting the frozen Calc amount table')
    parser.add_argument('--calc-sort-ocr-root', type=Path)
    parser.add_argument('--sort-relay-host')
    parser.add_argument('--sort-relay-port', type=int)
    parser.add_argument('--calc-invoice-runner', type=Path, help='diagnose transfer of the frozen Chromium invoice')
    parser.add_argument('--calc-export-runner', type=Path, help='inspect the frozen Calc export dialog')
    parser.add_argument('--calc-export-ocr-root', type=Path)
    parser.add_argument('--calc-export-open-format', action='store_true', help='open only the verified export format dropdown')
    parser.add_argument('--calc-export-open-format-keyboard', action='store_true', help='focus and open only the verified export format dropdown')
    parser.add_argument('--calc-export-observe-popup', action='store_true', help='inspect the owned format popup without authorizing input')
    parser.add_argument('--calc-export-save-as', action='store_true', help='read the Save As format list instead of Export')
    parser.add_argument('--calc-export-select-closed', action='store_true', help='diagnose format selection without saving')
    parser.add_argument('--calc-export-select-popup', action='store_true', help='click the checked HTML menu item without saving')
    parser.add_argument('--calc-export-inspect-target', action='store_true', help='inspect the target after selecting HTML, without saving')
    parser.add_argument('--calc-export-focus-filename', action='store_true', help='focus the uniquely identified filename field without editing or saving')
    parser.add_argument('--calc-export-enter-target', action='store_true', help='enter and verify the exact new HTML path without saving')
    parser.add_argument('--calc-export-submit-once', action='store_true', help='submit the verified new HTML target once; never confirm another dialog')
    parser.add_argument('--calc-export-close-saved', action='store_true', help='exit the verified saved Calc document via MCP before scoring')
    parser.add_argument('--calc-export-preview', action='store_true', help='open and close exported HTML via bound Chromium MCP')
    parser.add_argument('--calc-export-relay-host')
    parser.add_argument('--calc-export-relay-port', type=int)
    parser.add_argument('--calc-export-model', default='qwen2.5:0.5b')
    parser.add_argument('--calc-export-trial', type=int, choices=(1, 2, 3), default=1)
    parser.add_argument('--calc-invoice-trial', type=int, choices=(1, 2, 3), default=1)
    parser.add_argument('--calc-invoice-ocr-root', type=Path)
    parser.add_argument('--invoice-relay-host')
    parser.add_argument('--invoice-relay-port', type=int)
    parser.add_argument('--calc-totals-ocr-root', type=Path, help='diagnose creation of a second Calc sheet')
    parser.add_argument('--calc-totals-shortcut', action='store_true', help='test an isolated Calc add-sheet accelerator')
    parser.add_argument('--calc-totals-inspect-dialog', action='store_true', help='read only the pinned native Calc child')
    parser.add_argument('--calc-totals-confirm-dialog', action='store_true', help='confirm a verified Sheet2 naming dialog once')
    parser.add_argument('--profit-relay-host')
    parser.add_argument('--profit-relay-port', type=int)
    parser.add_argument('--profit-ocr-root', type=Path)
    parser.add_argument('--totals-relay-host')
    parser.add_argument('--totals-relay-port', type=int)
    parser.add_argument('--calc-score-libs', type=Path, help='isolated packages for the frozen Calc scorer')
    parser.add_argument('--browser-to-calc-smoke', action='store_true', help='transfer a synthetic Chromium quantity into Calc')
    parser.add_argument('--order-relay-host')
    parser.add_argument('--order-relay-port', type=int)
    parser.add_argument('--order-ocr-root', type=Path)
    parser.add_argument('--bookmark-runner', type=Path, help='diagnose Ctrl+D on the frozen public bookmark fixture')
    parser.add_argument('--bookmark-folder-probe', action='store_true', help='diagnose the Chromium folder keyboard path')
    parser.add_argument('--bookmark-manager-ocr-root', type=Path, help='diagnose the Chromium bookmark manager')
    parser.add_argument('--bookmark-manager-drag', action='store_true', help='diagnose a direct bookmark move')
    parser.add_argument('--bookmark-manager-add', action='store_true', help='diagnose fixed Bookmark Manager add controls without creating a bookmark')
    parser.add_argument('--bookmark-manager-editor', choices=('add_bookmark', 'add_folder'),
                        help='observe one Bookmark Manager editor without entering or submitting any fields')
    parser.add_argument('--bookmark-editor-ocr-root', type=Path)
    parser.add_argument('--bookmark-create-folder', action='store_true', help='run the isolated folder-creation diagnostic')
    parser.add_argument('--bookmark-create-page', action='store_true', help='run the isolated page-bookmark diagnostic')
    parser.add_argument('--bookmark-trial', type=int, choices=(1, 2, 3), default=1)
    parser.add_argument('--bookmark-relay-host')
    parser.add_argument('--bookmark-relay-port', type=int)
    parser.add_argument('--copies-trial', type=int, choices=(1, 2, 3))
    parser.add_argument('--ocr-root', type=Path)
    parser.add_argument('--relay-host')
    parser.add_argument('--relay-port', type=int)
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('run only from the dedicated non-root session')
    if args.headless_keyboard_fixture and (not args.pcmanfm_copy or os.environ.get('WLR_BACKENDS') != 'headless'):
        parser.error('the inert fixture requires an explicitly headless file-manager trial')
    if args.compositor_audit and not args.pcmanfm_copy:
        parser.error('audit requires the dedicated file-manager fixture')
    photos = (args.photos_runner, args.photos_ocr_root)
    photos_relay = (args.photos_relay_host, args.photos_relay_port)
    if any(value is not None for value in photos_relay) and (
            not all(photos_relay) or not all(photos) or not 1024 <= args.photos_relay_port <= 65535):
        parser.error('photos model requires the audited photos fixture and its own relay')
    if any(photos) and (not all(photos) or not all(path.is_absolute() for path in photos)
                        or args.copies_runner or args.bookmark_runner or args.calc_smoke or args.rename_runner
                        or not (args.pcmanfm_copy and args.compositor_audit and args.headless_keyboard_fixture)):
        parser.error('photos requires a separate audited headless file-manager fixture and absolute dependencies')
    rename = (args.rename_runner, args.rename_ocr_root)
    if args.rename_inspect_field and not all(rename):
        parser.error('rename field inspection requires the audited rename fixture')
    if args.rename_probe_character and not args.rename_inspect_field:
        parser.error('rename character probe requires the audited field diagnostic')
    if args.rename_commit_probe and not args.rename_probe_character:
        parser.error('rename commit requires the audited character probe')
    rename_relay = (args.rename_relay_host, args.rename_relay_port)
    if any(value is not None for value in rename_relay) and (
            not all(rename_relay) or not all(rename) or not args.rename_commit_probe
            or not 1024 <= args.rename_relay_port <= 65535):
        parser.error('rename model requires the audited commit path and its own relay')
    if args.rename_inspect_properties and (not all(rename) or args.rename_inspect_field):
        parser.error('rename properties inspection requires its own audited rename fixture')
    if args.rename_inspect_menu and (not all(rename) or args.rename_inspect_field or args.rename_inspect_properties):
        parser.error('rename menu inspection requires its own audited rename fixture')
    if any(rename) and (not all(rename) or not all(p.is_absolute() for p in rename)
                        or args.copies_runner or args.bookmark_runner or args.calc_smoke
                        or not (args.pcmanfm_copy and args.compositor_audit and args.headless_keyboard_fixture)):
        parser.error('rename needs a separate audited headless file-manager fixture and absolute dependencies')
    copies = (args.copies_runner, args.copies_trial, args.ocr_root, args.relay_host, args.relay_port)
    if any(value is not None for value in copies):
        if (not all(copies) or not args.pcmanfm_copy or not args.compositor_audit
                or not args.headless_keyboard_fixture or args.copies_runner.name != 'k3_offline.py'):
            parser.error('public copies requires the runner, trial, OCR root, relay, and audited headless fixture')
        if not args.copies_runner.is_absolute() or not args.ocr_root.is_absolute():
            parser.error('public copies requires absolute trusted paths')
    if args.bookmark_runner and (args.copies_runner or not args.bookmark_runner.is_absolute()
                                 or args.bookmark_runner.name != 'k3_offline.py'
                                 or not (args.pcmanfm_copy and args.compositor_audit and args.headless_keyboard_fixture)):
        parser.error('bookmark diagnostic requires the trusted runner and audited, keyboard-enabled private fixture')
    if args.bookmark_folder_probe and not args.bookmark_runner:
        parser.error('folder probe requires the public bookmark diagnostic')
    if args.bookmark_manager_ocr_root and (not args.bookmark_runner or args.bookmark_folder_probe
                                          or not args.bookmark_manager_ocr_root.is_absolute()):
        parser.error('bookmark manager requires the separate bookmark diagnostic and an absolute OCR root')
    if args.bookmark_manager_drag and not args.bookmark_manager_ocr_root:
        parser.error('bookmark drag requires the audited bookmark manager diagnostic')
    if args.bookmark_manager_add and (not args.bookmark_runner or args.bookmark_folder_probe or args.bookmark_manager_ocr_root):
        parser.error('add menu inspection requires its own audited bookmark diagnostic')
    if (args.bookmark_manager_editor or args.bookmark_editor_ocr_root) and not (
            args.bookmark_manager_add and args.bookmark_manager_editor and args.bookmark_editor_ocr_root
            and args.bookmark_editor_ocr_root.is_absolute()):
        parser.error('bookmark editor observation requires the add-menu fixture and an absolute OCR root')
    if args.bookmark_create_folder and args.bookmark_manager_editor != 'add_folder':
        parser.error('folder creation requires the audited Add folder editor')
    if args.bookmark_create_page and args.bookmark_manager_editor != 'add_bookmark':
        parser.error('page bookmark creation requires the audited Add bookmark editor')
    bookmark_relay = (args.bookmark_relay_host, args.bookmark_relay_port)
    if any(value is not None for value in bookmark_relay) and (
            not all(bookmark_relay) or not 1024 <= args.bookmark_relay_port <= 65535
            or not (args.bookmark_create_folder or args.bookmark_create_page)):
        parser.error('bookmark model relay requires host, port and an audited creation workflow')
    if args.calc_smoke and (args.bookmark_runner or args.copies_runner or not (
            args.pcmanfm_copy and args.compositor_audit and args.headless_keyboard_fixture
            and os.environ.get('GSETTINGS_BACKEND') == 'memory')):
        parser.error('Calc diagnostic requires its own audited headless fixture and memory-backed settings')
    if args.browser_to_calc_smoke and not args.calc_smoke:
        parser.error('browser transfer requires the audited Calc fixture')
    invoice = (args.calc_invoice_runner, args.calc_invoice_ocr_root)
    export = (args.calc_export_runner, args.calc_export_ocr_root)
    if args.calc_unicode_probe and (not args.calc_smoke or args.browser_to_calc_smoke or any(invoice)
                                    or any(export) or args.calc_profit_runner or args.calc_score_libs):
        parser.error('Chinese input preflight requires its own audited Calc fixture')
    unicode_relay = (args.calc_unicode_relay_host, args.calc_unicode_relay_port)
    if any(value is not None for value in unicode_relay) and (
            not args.calc_unicode_probe or not all(unicode_relay) or not 1024 <= args.calc_unicode_relay_port <= 65535):
        parser.error('Chinese input model requires the audited Unicode fixture, host and port')
    export_relay = (args.calc_export_relay_host, args.calc_export_relay_port)
    if any(value is not None for value in export_relay) and (
            not all(export_relay) or not 1 <= args.calc_export_relay_port <= 65535 or not args.calc_export_preview):
        parser.error('export model relay requires host, port, and the audited export preview')
    if args.calc_export_model not in ('qwen2.5:0.5b', 'qwen3:4b'):
        parser.error('unexpected local export model')
    if args.calc_export_inspect_target and not args.calc_export_select_popup:
        parser.error('save target inspection requires the verified Save As format selection')
    if args.calc_export_focus_filename and not args.calc_export_inspect_target:
        parser.error('filename focus requires the audited save target inspection')
    if args.calc_export_enter_target and not args.calc_export_focus_filename:
        parser.error('entering the export target requires verified filename focus')
    if args.calc_export_submit_once and not args.calc_export_enter_target:
        parser.error('save submission requires exact target readback')
    if args.calc_export_close_saved and not args.calc_export_submit_once:
        parser.error('saved document exit requires one-save diagnostics')
    if args.calc_export_preview and not args.calc_export_close_saved:
        parser.error('Chromium preview requires the verified Calc close diagnostic')
    if args.calc_export_select_popup and not (args.calc_export_save_as and args.calc_export_observe_popup):
        parser.error('popup selection requires the audited Save As popup fixture')
    if args.calc_export_select_closed and not (args.calc_export_save_as and args.calc_export_open_format_keyboard
                                               and not args.calc_export_observe_popup):
        parser.error('closed selector diagnostic requires Save As keyboard navigation without popup observation')
    if args.calc_export_save_as and not (all(export) and (args.calc_export_observe_popup or args.calc_export_select_closed)):
        parser.error('Save As requires the audited format fixture')
    if args.calc_export_observe_popup and not args.calc_export_open_format_keyboard:
        parser.error('export popup read requires the audited keyboard diagnostic')
    if args.calc_export_open_format and args.calc_export_open_format_keyboard:
        parser.error('choose exactly one export dropdown diagnostic input route')
    if (args.calc_export_open_format or args.calc_export_open_format_keyboard) and not all(export):
        parser.error('export dropdown requires the audited export fixture')
    if any(export) and (not all(export) or not args.calc_smoke or args.browser_to_calc_smoke
                        or any(invoice) or args.calc_profit_runner or args.calc_score_libs is None
                        or not all(path.is_absolute() for path in (*export, args.calc_score_libs))):
        parser.error('export requires the audited Calc fixture and absolute scorer and OCR paths')
    if any(invoice) and (not all(invoice) or not args.calc_smoke or args.browser_to_calc_smoke
                         or args.calc_profit_runner or args.calc_score_libs is None
                         or not all(path.is_absolute() for path in (*invoice, args.calc_score_libs))):
        parser.error('invoice requires its own audited Calc fixture and absolute runner, OCR and scorer paths')
    invoice_relay = (args.invoice_relay_host, args.invoice_relay_port)
    if any(value is not None for value in invoice_relay) and (
            not all(invoice_relay) or not all(invoice) or not 1024 <= args.invoice_relay_port <= 65535):
        parser.error('invoice model requires the audited invoice fixture and its own relay')
    profit = (args.calc_profit_runner, args.calc_score_libs if not (any(invoice) or any(export)) else None)
    if any(profit) and (not all(profit) or not args.calc_smoke or args.browser_to_calc_smoke
                        or not all(path.is_absolute() for path in profit)):
        parser.error('public profit diagnostic requires the audited Calc fixture and absolute scorer paths')
    profit_model = (args.profit_relay_host, args.profit_relay_port, args.profit_ocr_root)
    if any(value is not None for value in profit_model) and (
            not all(profit_model) or not all(profit) or not args.profit_ocr_root.is_absolute()):
        parser.error('model profit trial requires audited Calc, relay, and absolute OCR root')
    if args.calc_sort_diagnostic and (not all(profit) or any(profit_model) or args.calc_totals_ocr_root):
        parser.error('sort diagnostic requires separate audited Calc scoring paths')
    sort_model = (args.sort_relay_host, args.sort_relay_port, args.calc_sort_ocr_root)
    if any(value is not None for value in sort_model) and (
            not all(sort_model) or not args.calc_sort_diagnostic or not args.calc_sort_ocr_root.is_absolute()
            or not 1024 <= args.sort_relay_port <= 65535):
        parser.error('sort model requires the audited sorting fixture, relay and absolute OCR root')
    if args.calc_totals_ocr_root is not None and (
            not all(profit) or any(profit_model) or not args.calc_totals_ocr_root.is_absolute()):
        parser.error('totals diagnostic requires audited Calc scoring paths and absolute OCR root, without a profit relay')
    if args.calc_totals_shortcut and args.calc_totals_ocr_root is None:
        parser.error('add-sheet shortcut requires the audited totals diagnostic')
    if args.calc_totals_inspect_dialog and not args.calc_totals_shortcut:
        parser.error('child inspection requires the audited add-sheet shortcut diagnostic')
    if args.calc_totals_confirm_dialog and not args.calc_totals_inspect_dialog:
        parser.error('child confirmation requires the audited sheet dialog inspection')
    totals_relay = (args.totals_relay_host, args.totals_relay_port)
    if any(value is not None for value in totals_relay) and (
            not all(totals_relay) or not args.calc_totals_confirm_dialog or any(profit_model)):
        parser.error('model totals requires the audited sheet confirmation path and its own relay')
    order = (args.order_relay_host, args.order_relay_port, args.order_ocr_root)
    if any(value is not None for value in order) and (
            not all(order) or not args.browser_to_calc_smoke or not args.order_ocr_root.is_absolute()):
        parser.error('model order selection requires the audited browser-to-Calc fixture, relay, and absolute OCR root')
    launcher = Path(__file__).resolve().with_name('linux-labwc-session.py')
    environment = dict(os.environ, OPEN_COMPUTER_USE_ACTION_READ_BACK='0')
    cmd = [sys.executable, '-I', '-B', str(launcher), '--root', str(args.root),
           '--expect-release', args.expect_release, '--config-dir', str(args.config_dir), '--lxqt-session']
    if args.pcmanfm_copy:
        cmd.append('--keyboard')
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    for value in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(value, stop)
    lifecycle = ExitStack()
    with lifecycle:
        return probe(cmd, launcher, args, environment, lifecycle, lambda: stopping)


def finish_audit(proc, audit, validate):
    proc.stdin.close()
    try:
        exit_code = proc.wait(timeout=12)
    except subprocess.TimeoutExpired:
        return {'audit_complete': False, 'reason': 'launcher shutdown timed out'}
    future = audit.get('future')
    if future is None:
        return {'audit_complete': False, 'reason': 'audit collector did not start'}
    try:
        packets, complete = future.result(timeout=5)
    except TimeoutError:
        return {'audit_complete': False, 'reason': 'audit collector timed out'}
    targets = audit.get('targets', set())
    out = validate(packets, compositor_pid=audit['compositor_pid'], targets=targets,
                   collector_complete=complete and exit_code == 0 and bool(targets))
    out['registered_targets'] = len(targets)
    return out


def probe(cmd, launcher, args, environment, lifecycle, stopping):
    audit = None
    fds = ()
    if args.compositor_audit:
        sys.path.insert(0, str(launcher.parent))
        from k3_compositor_audit import audit_socketpair, validate
        reader, writer = map(lifecycle.enter_context, audit_socketpair())
        pool = lifecycle.enter_context(ThreadPoolExecutor(max_workers=1))
        audit = {'reader': reader, 'pool': pool}
        fds = (writer.fileno(),)
        cmd += ['--audit-fd', str(fds[0])]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment, pass_fds=fds) as proc:
        if audit is not None:
            writer.close()
        try:
            evidence = handshake(proc, keyboard=args.pcmanfm_copy)
            publish(args.result, dict(evidence, release=args.expect_release, probe_pid=os.getpid(),
                                      launcher_pid=proc.pid, uid=os.geteuid()))
            if args.pcmanfm_copy:
                result = args.result.with_name('copy.json')
                metrics = {'operation_counts': {}, 'refusals': {}, 'confirmed_stale_refusals': 0,
                           'headless_keyboard_fixture': args.headless_keyboard_fixture}
                try:
                    details = copy_smoke(proc, launcher, args, environment, metrics, audit)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                    details = dict(metrics, file_check_passed=False, reason=str(error)[:300])
                    if audit is not None:
                        details['audit'] = finish_audit(proc, audit, validate)
                    publish(result, details)
                    raise
                if audit is not None:
                    details['audit'] = finish_audit(proc, audit, validate)
                    publish(result, details)
                    return proc.returncode if details['audit']['audit_complete'] else 1
                publish(result, details)
            end = time.monotonic() + 65
            while not stopping() and proc.poll() is None and time.monotonic() < end:
                time.sleep(0.1)
        finally:
            if not proc.stdin.closed:
                proc.stdin.close()
            try:
                proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=8)
        return proc.returncode


if __name__ == '__main__':
    raise SystemExit(main())
