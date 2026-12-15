"""Native Calc smoke for the private labwc launcher, using only synthetic data."""

import contextlib
import csv
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from labwc_mcp_client import ControlledWindow, NewDecisionRequired


NS = {key: f"urn:oasis:names:tc:opendocument:xmlns:{key}:1.0"
      for key in ("office", "table", "text")}
ORDER = '''<?xml version="1.0" encoding="UTF-8"?>
<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
 xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2"
 office:mimetype="application/vnd.oasis.opendocument.spreadsheet" office:version="1.3">
 <office:body><office:spreadsheet><table:table table:name="Sheet1">
  <table:table-row>
   <table:table-cell office:value-type="float" office:value="1"><text:p>1</text:p></table:table-cell>
   <table:table-cell office:value-type="float" office:value="31"><text:p>31</text:p></table:table-cell>
   <table:table-cell table:formula="of:=[.A1]*[.B1]" office:value-type="float" office:value="31"><text:p>31</text:p></table:table-cell>
  </table:table-row>
 </table:table></office:spreadsheet></office:body>
</office:document>'''


def saved_order(path):
    with ZipFile(path) as archive:
        if archive.getinfo("content.xml").file_size > 1024 * 1024:
            raise RuntimeError("unexpected order size")
        doc = ET.fromstring(archive.read("content.xml"))
    sheets = doc.findall("office:body/office:spreadsheet/table:table", NS)
    if len(sheets) != 1 or sheets[0].get(f'{{{NS["table"]}}}name') != "Sheet1":
        raise RuntimeError("unexpected order sheet")
    cells = sheets[0].findall("table:table-row/table:table-cell", NS)
    if len(cells) < 3 or cells[2].get(f'{{{NS["table"]}}}formula') != "of:=[.A1]*[.B1]":
        raise RuntimeError("missing or changed order formula")
    return tuple(Decimal(cell.attrib[f'{{{NS["office"]}}}value']) for cell in cells[:3])


UNICODE_PROBE = '\u8ba2\u5355'


def calc_unicode_keys(text):
    if text != UNICODE_PROBE:
        raise ValueError('expected the fixed synthetic Chinese label')
    keys = ['Ctrl+Home', 'Right', 'Right', 'Right', 'F2']
    for index, char in enumerate(text):
        # Collapse any selection left by the previous conversion before typing.
        if index:
            keys.append('End')
        keys.extend(('Shift+U', 'Shift++', *f'{ord(char):x}', 'Alt+x'))
    return (*keys, 'Return', 'Ctrl+s')


def saved_unicode_label(path):
    with ZipFile(path) as archive:
        entry = archive.getinfo('content.xml')
        if entry.file_size > 1024 * 1024:
            raise RuntimeError('unexpected order size')
        doc = ET.fromstring(archive.read(entry))
    rows = doc.findall('office:body/office:spreadsheet/table:table/table:table-row', NS)
    if not rows:
        return False
    cells = rows[0].findall('table:table-cell', NS)
    if len(cells) < 4 or any(cell.get(f'{{{NS["table"]}}}number-columns-repeated', '1') != '1'
                             for cell in cells[:4]):
        return False
    target = cells[3]
    return (target.get(f'{{{NS["office"]}}}value-type') == 'string'
            and target.get(f'{{{NS["table"]}}}formula') is None
            and [''.join(p.itertext()) for p in target.findall('text:p', NS)] == [UNICODE_PROBE])


def _calc_title_hints(title, filename):
    document = Path(filename).stem.casefold()
    title = title.casefold()
    # These hints are only evidence for debugging the fixture, not an allowlist.
    return {
        'empty_title': not title.strip(),
        'mentions_document': document in title,
        'mentions_filename': filename.casefold() in title,
        'mentions_libreoffice': 'libreoffice' in title,
        'mentions_calc': 'calc' in title,
        'generic_office_title': title.strip() in ('libreoffice', 'libreoffice calc'),
    }


def _calc_title_pattern(filename):
    # Permit presentation differences, but not extra words or another document.
    names = '|'.join(map(re.escape, (filename, Path(filename).stem)))
    space = r'[ \u00a0\u202f]'
    return re.compile(rf'{space}*(?:{names}){space}*[-\u2013\u2014]{space}*'
                      rf'LibreOffice{space}+Calc{space}*')


def _ready(proc, snapshot, call, previous=None, *, filename='orders.ods', status=None):
    deadline = time.monotonic() + 25
    candidate = None
    startup_ms = []
    expected_title = _calc_title_pattern(filename)
    while time.monotonic() < deadline and proc.poll() is None:
        doc = snapshot()
        owned = [v for v in doc['views'] if v['pid'] == proc.pid]
        views = [v for v in owned if v['visible']]
        native = [v for v in views if v['type'] == 'xdg_shell']
        matching = [v for v in native if expected_title.fullmatch(v['title'])]
        active = [v for v in matching if v['activated']]
        if status is not None:
            status.update(owned_views=len(owned), visible_views=len(views), native_views=len(native),
                          matching_views=len(matching), active_matching_views=len(active),
                          active_native_views=sum(bool(v['activated']) for v in native),
                          native_title_hints=_calc_title_hints(native[0]['title'], filename)
                          if len(native) == 1 else None)
        if len(views) == len(active) == 1:
            identity = doc["pid"], views[0]["id"]
            if previous is not None and (identity[0] != previous[0] or identity[1] == previous[1]):
                raise RuntimeError("reopen did not yield a new view on the same compositor")
            if candidate != identity:
                candidate = identity
                time.sleep(1.2)
                continue
            window = ControlledWindow(call, proc.pid, compositor_pid=identity[0], view_id=identity[1])
            try:
                window.observe()
            except NewDecisionRequired:
                startup_ms.extend(window.operation_ms)
            else:
                window.operation_ms[:0] = startup_ms
                return window, identity
        time.sleep(0.2)
    raise RuntimeError(f"no unique visible pinned Calc order window; exit={proc.poll()}")


def _press(window, key):
    # Only pre-input refusals may start another observation. A missing input
    # acknowledgement propagates immediately and stops this fixture.
    for attempt in range(5):
        try:
            result = window.step(lambda _: {"tool": "press_key", "key": key})
        except NewDecisionRequired:
            if attempt == 4:
                raise
            time.sleep(0.2)
            continue
        if result != "queued":
            raise RuntimeError("unexpected Calc key acknowledgement")
        return


PROFIT_KEYS = ('Ctrl+Home', 'Right', 'Right', 'Right', 'Shift+p', 'r', 'o', 'f', 'i', 't', 'Return',
               'equal', 'b', '2', 'minus', 'c', '2', 'Return', 'Up',
               'Shift+Down', 'Shift+Down', 'Shift+Down', 'Ctrl+d', 'Ctrl+s')


def seed_profit_profile(root, *, add_sheet_shortcut=False, english_diagnostic=False, sort_shortcut=False,
                        export_shortcut=False):
    if sum((add_sheet_shortcut, sort_shortcut, export_shortcut)) > 1:
        raise ValueError('conflicting isolated Calc accelerators')
    info = root.lstat()
    if (root.resolve(strict=True) != root or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError('profit profile requires a private trial directory')
    profile = root / 'office'
    profile.mkdir(mode=0o700)
    user = profile / 'user'
    user.mkdir(mode=0o700)
    with (user / 'registrymodifications.xcu').open('x', encoding='utf-8') as stream:
        stream.write('''<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
 <item oor:path="/org.openoffice.Office.Calc/Input">
  <prop oor:name="AutoInput" oor:op="fuse"><value>false</value></prop>
 </item>
 <item oor:path="/org.openoffice.Office.Common/Save/Document">
  <prop oor:name="WarnAlienFormat" oor:op="fuse"><value>false</value></prop>
 </item>
''')
        if export_shortcut:
            stream.write(''' <item oor:path="/org.openoffice.Office.Common/Misc">
  <prop oor:name="UseSystemFileDialog" oor:op="fuse"><value>false</value></prop>
 </item>
''')
        if add_sheet_shortcut or sort_shortcut or export_shortcut:
            command = '.uno:ExportTo' if export_shortcut else '.uno:Add' if add_sheet_shortcut else '.uno:SortAscending'
            stream.write(f''' <item oor:path="/org.openoffice.Office.Accelerators/PrimaryKeys/Modules/org.openoffice.Office.Accelerators:Module['com.sun.star.sheet.SpreadsheetDocument']">
  <node oor:name="F12_SHIFT" oor:op="replace">
   <prop oor:name="Command"><value xml:lang="en-US">{command}</value></prop>
  </node>
''')
            if sort_shortcut:
                stream.write('''  <node oor:name="F11_SHIFT" oor:op="replace">
   <prop oor:name="Command"><value xml:lang="en-US">.uno:SortDescending</value></prop>
  </node>
''')
            stream.write(' </item>\n')
        if english_diagnostic:
            stream.write(''' <item oor:path="/org.openoffice.Setup/L10N">
  <prop oor:name="ooLocale" oor:op="fuse"><value>en-US</value></prop>
 </item>
''')
        stream.write('</oor:items>\n')
    return profile


def _profit_save_status(proc, snapshot, identity):
    doc = snapshot()
    owned = [v for v in doc['views'] if v['pid'] == proc.pid and v['visible']]
    return {
        'compositor_matched': doc['pid'] == identity[0],
        'visible_owned_views': len(owned),
        'active_document_view': any(v['id'] == identity[1] and v['activated'] for v in owned),
    }


def _totals_shortcut_status(proc, snapshot, identity):
    doc = snapshot()
    owned = [v for v in doc['views'] if v['pid'] == proc.pid and v['visible']]
    original = [v for v in owned if v['id'] == identity[1] and v['type'] == 'xdg_shell']
    active_others = [v for v in owned if v['id'] != identity[1] and v['activated'] and v['type'] == 'xdg_shell']
    return {
        'compositor_matched': doc['pid'] == identity[0],
        'visible_owned_views': len(owned),
        'active_owned_views': sum(bool(v['activated']) for v in owned),
        'original_view_active': len(original) == 1 and bool(original[0]['activated']),
        'active_other_native_views': len(active_others),
        'active_children_of_document': sum(
            type(v.get('parent_view_id')) is int and v['parent_view_id'] == identity[1]
            for v in active_others),
        'active_other_parent_metadata_present': sum('parent_view_id' in v for v in active_others),
    }


def _add_sheet_shortcut(window, proc, snapshot, identity, metrics, *, inspect_dialog=None, prepare=None):
    if prepare is None:
        _press(window, 'Shift+F12')
    elif window.step(prepare) != 'queued':
        raise RuntimeError('model-planned sheet creation was not acknowledged')
    metrics['add_sheet_shortcut_queued'] = True
    time.sleep(.2)
    status = metrics['totals_shortcut_window_status'] = _totals_shortcut_status(proc, snapshot, identity)
    if inspect_dialog is not None:
        metrics['calc_phase'] = 'inspect_sheet_dialog'
        metrics['totals_dialog_hints'] = inspect_dialog()
        return
    if (not status['compositor_matched'] or status['visible_owned_views'] != 1
            or not status['original_view_active']):
        raise RuntimeError('Calc document is not the sole active trial view after the add-sheet shortcut')


def _close_saved_profit(proc, window, target, original):
    deadline = time.monotonic() + 12
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            changed = sha256(target.read_bytes()).digest() != original
        except FileNotFoundError:
            changed = False
        if changed:
            # The frozen evaluator rejects extra files, including Calc's
            # normal live document lock. Close through MCP before scoring.
            _press(window, 'Ctrl+q')
            if proc.wait(timeout=10) != 0:
                raise RuntimeError('Calc did not close cleanly after saving profit')
            return
        time.sleep(.3)
    raise RuntimeError('profit save did not change the workbook before close')


def _begin_model_profit(window, policy, metrics):
    from labwc_profit_policy import profit_keys

    candidate = None

    def decide(png):
        nonlocal candidate
        plan = policy.decide(png)
        first, *rest = profit_keys(plan)
        candidate = (plan, rest)
        return {'tool': 'press_key', 'key': first}

    try:
        for attempt in range(3):
            candidate = None
            try:
                outcome = window.step(decide)
            except NewDecisionRequired:
                if attempt == 2:
                    raise
                time.sleep(.2)
                continue
            if outcome != 'queued' or candidate is None:
                raise RuntimeError('profit plan entry was not confirmed')
            metrics['profit_plan'], rest = candidate
            metrics['profit_keys_queued'] = 1
            return rest
    finally:
        metrics['profit_inference_ms'] = list(policy.inference_ms)
        metrics['profit_decision_ms'] = list(window.model_ms)
        checks = getattr(policy, 'ocr_checks', None)
        if isinstance(checks, list):
            metrics['profit_ocr_checks'] = list(checks)


def public_profit_smoke(executable, root, env, call, snapshot, spawn, *, runner, libs, metrics,
                        trial=1, policy=None, totals_ocr_root=None, totals_shortcut=False, inspect_dialog=None,
                        confirm_dialog=False, totals_policy=None, sort_diagnostic=False, sort_policy=None):
    if sort_diagnostic and (totals_ocr_root is not None or policy is not None):
        raise ValueError('sort cannot share a profit or totals trial')
    if sort_policy is not None and not sort_diagnostic:
        raise ValueError('sort model requires the audited sort trial')
    task = 'sort' if sort_diagnostic else 'totals' if totals_ocr_root is not None else 'profit'
    if totals_ocr_root is not None and policy is not None:
        raise ValueError('profit model policy cannot be used for the totals diagnostic')
    if totals_shortcut and totals_ocr_root is None:
        raise ValueError('add-sheet shortcut requires the isolated totals diagnostic')
    if inspect_dialog is not None and not totals_shortcut:
        raise ValueError('child inspection requires the isolated add-sheet shortcut')
    if confirm_dialog and inspect_dialog is None:
        raise ValueError('child confirmation requires a dialog inspection')
    if totals_policy is not None and (totals_ocr_root is None or not confirm_dialog):
        raise ValueError('model totals requires the audited sheet confirmation path')
    readonly = inspect_dialog is not None and not confirm_dialog
    if env.get('WLR_BACKENDS') != 'headless' or Path(env['HOME']).parent != root:
        raise ValueError('public Calc diagnostic requires a private headless fixture')
    for path, expected_name, directory in ((runner, 'k3_offline.py', False), (libs, 'dist-packages', True)):
        info = path.lstat()
        if (path.name != expected_name or path.resolve(strict=True) != path or info.st_uid != 0
                or info.st_mode & 0o022 or not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)):
            raise ValueError('public Calc diagnostic requires pinned, read-only scorer dependencies')
    work = root / f'{task}-{trial}'
    target = work / 'workspace/orders.xlsx'
    scoring_env = dict(env, PYTHONPATH=str(libs), OPENPYXL_LXML='False')

    def evaluate(mode):
        p = subprocess.run([sys.executable, '-s', '-B', runner, mode, task, str(trial), work],
                           env=scoring_env, capture_output=True, text=True, timeout=15)
        if p.returncode not in ((0, 1) if mode == 'score' else (0,)):
            raise RuntimeError('frozen Calc runner failed')
        result = json.loads(p.stdout)
        if mode == 'score' and result.get('passed') is not (p.returncode == 0):
            raise RuntimeError('inconsistent profit score')
        return result

    metrics['calc_phase'] = f'prepare_{task}'
    setup = evaluate('prepare')
    if (setup.get('suite'), setup.get('task'), setup.get('trial'), setup.get('open')) != (
            'public-json-offline-v1', task, trial, str(target)) or evaluate('score').get('passed') is not False:
        raise RuntimeError('unexpected public Calc baseline')
    profile = seed_profit_profile(root, add_sheet_shortcut=totals_shortcut,
                                  english_diagnostic=inspect_dialog is not None or sort_diagnostic,
                                  sort_shortcut=sort_diagnostic)
    metrics['profit_profile_auto_input'] = False
    metrics['profit_profile_warn_alien_format'] = False
    original_workbook = sha256(target.read_bytes()).digest()
    binary = Path(executable).resolve(strict=True)
    options = ['-env:UserInstallation=' + profile.as_uri(), '--norestore', '--nologo', '--nofirststartwizard']
    init = root / 'initialize.fods'
    init.write_text(ORDER, encoding='utf-8')
    subprocess.run([binary.with_name('soffice'), *options, '--headless', '--convert-to', 'ods',
                    '--outdir', root, init], env={**env, 'SAL_USE_VCLPLUGIN': 'svp'}, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    if not (root / 'initialize.ods').is_file():
        raise RuntimeError('Calc profile initialization did not complete')

    metrics['calc_phase'] = f'open_{task}'
    with contextlib.ExitStack() as stack:
        calc_env = {**env, 'SAL_USE_VCLPLUGIN': 'gtk3', 'SAL_ACCESSIBILITY_ENABLED': '1'}
        if inspect_dialog is not None:
            calc_env.update(LANG='C.UTF-8', LC_ALL='C.UTF-8', LANGUAGE='en_US:en')
        proc = spawn(stack, [binary, *options, '--calc', target],
                     calc_env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stop_timeout=8)
        status = metrics['profit_window_status'] = {}
        window, identity = _ready(proc, snapshot, call, filename='orders.xlsx', status=status)
        metrics['operation_ms'] = window.operation_ms
        metrics['calc_phase'] = f'edit_{task}'
        keys, offset = PROFIT_KEYS, 1
        if sort_diagnostic:
            sort_steps = ('Ctrl+Home', 'Right', 'Down', 'Shift+F12')
            if sort_policy is not None:
                from labwc_sort_policy import sort_keys

                def decide(png):
                    nonlocal sort_steps
                    plan = sort_policy.decide(png)
                    metrics['sort_plan'] = plan
                    sort_steps = sort_keys(plan)
                    return {'tool': 'press_key', 'key': sort_steps[0]}

                metrics['calc_phase'] = 'plan_sort'
                try:
                    if window.step(decide) != 'queued':
                        raise RuntimeError('first planned sort key was not acknowledged')
                    time.sleep(.16)
                finally:
                    metrics['sort_model'] = sort_policy.model
                    metrics['sort_inference_ms'] = list(sort_policy.inference_ms)
                    metrics['sort_decision_ms'] = list(window.model_ms)
                    metrics['sort_ocr_checks'] = list(sort_policy.ocr_checks)
                sort_steps = sort_steps[1:]
                metrics['calc_phase'] = 'edit_sort'
            for key in sort_steps[:-1]:
                _press(window, key)
                time.sleep(.16)
            # Never replay the sort as a recovery strategy if delivery is ambiguous.
            _press(window, sort_steps[-1])
            metrics['sort_shortcut_queued'] = True
            time.sleep(.35)
            check = metrics['sort_window_status'] = _profit_save_status(proc, snapshot, identity)
            if (not check['compositor_matched'] or check['visible_owned_views'] != 1
                    or not check['active_document_view']):
                raise RuntimeError('sort changed the active document view; no save')
            keys = ('Ctrl+s',)
        if totals_ocr_root is not None:
            metrics['calc_phase'] = 'create_sheet2'
            prepare = None
            planned_keys = None
            if totals_policy is not None:
                from labwc_totals_policy import totals_keys

                def prepare(png):
                    nonlocal planned_keys
                    metrics['calc_phase'] = 'plan_totals'
                    plan = totals_policy.decide(png)
                    planned_keys = totals_keys(plan)
                    metrics['totals_plan'] = plan
                    return {'tool': 'press_key', 'key': 'Shift+F12'}

            if totals_shortcut:
                try:
                    _add_sheet_shortcut(window, proc, snapshot, identity, metrics,
                                        inspect_dialog=inspect_dialog, prepare=prepare)
                finally:
                    if totals_policy is not None:
                        metrics['totals_model'] = totals_policy.model
                        metrics['totals_inference_ms'] = list(totals_policy.inference_ms)
                        metrics['totals_decision_ms'] = list(window.model_ms)
                        metrics['totals_ocr_checks'] = list(totals_policy.ocr_checks)
            else:
                from labwc_totals_fixture import create_sheet2

                checks = metrics['totals_tab_checks'] = []
                create_sheet2(window, totals_ocr_root, diagnostics=checks)
                metrics['sheet2_observed'] = True
            if readonly:
                keys = ()
            elif totals_policy is not None:
                if planned_keys is None or metrics.get('totals_document_focus_restored') is not True:
                    raise RuntimeError('totals plan or verified original document is unavailable')
                metrics['calc_phase'] = 'write_sheet2'
                keys = planned_keys
            else:
                metrics['calc_phase'] = 'save_sheet2'
                keys = ('Ctrl+s',)
        if policy is not None:
            metrics['profit_model'] = policy.model
            metrics['calc_phase'] = 'plan_profit'
            keys, offset = _begin_model_profit(window, policy, metrics), 2
            time.sleep(.16)
            metrics['calc_phase'] = 'edit_profit'
        for index, key in enumerate(keys, offset):
            _press(window, key)
            metrics[f'{task}_keys_queued'] = index
            time.sleep(.16)
        if not readonly:
            metrics['calc_phase'] = f'close_saved_{task}'
            metrics['profit_save_window'] = _profit_save_status(proc, snapshot, identity)
            _close_saved_profit(proc, window, target, original_workbook)
    if not readonly:
        metrics['calc_phase'] = f'score_{task}'
    score = evaluate('score')
    metrics['profit_workbook_changed'] = sha256(target.read_bytes()).digest() != original_workbook
    if score.get('passed') is True:
        metrics['calc_phase'] = f'complete_{task}'
    return {'task': task, 'trial': trial, 'file_score': score, 'operation_ms': window.operation_ms}


def _copy_quantity(stack, browser, root, env, call, snapshot, spawn, model, choice, metrics):
    # Only the fixture and the independent verifier know this value. No
    # direct clipboard API or numeric key is used to transfer it.
    profile = root / "order-browser"
    profile.mkdir(mode=0o700)
    page = root / "quantity.html"
    if model or choice is not None:
        from labwc_choice_fixture import LocalChoice, order_cases, order_page, select_order

        policy = LocalChoice(model) if choice is None else choice
        targets, layouts, catalog = order_cases()
        quantity = catalog["/".join(targets)]
        markup = order_page(layouts, catalog)
        metrics['browser_model'] = policy.model
        metrics['browser_order_route'] = targets
    else:
        quantity = 100 + secrets.randbelow(900)
        markup = '''<!doctype html><meta charset="utf-8">
<title>OCU quantity loading</title>
<h1>Order quantity</h1>
<input id="qty" readonly autofocus value="%d" style="font-size:32px">
<script>
const qty = document.getElementById('qty');
qty.onfocus = () => { document.title = 'OCU quantity ready'; };
let copies = 0;
qty.addEventListener('copy', event => {
    if (event.isTrusted && document.activeElement === qty &&
        qty.selectionStart === 0 && qty.selectionEnd === qty.value.length) {
        document.title = 'OCU quantity copied ' + (++copies);
    }
});
</script>''' % quantity
    page.write_text(markup, encoding="utf-8")
    proc = spawn(stack, browser(profile, page), env, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL, stop_timeout=8)

    def wait_title(expected):
        deadline = time.monotonic() + 15
        while proc.poll() is None and time.monotonic() < deadline:
            doc = snapshot()
            views = [v for v in doc["views"] if v["pid"] == proc.pid and v["visible"]]
            if (len(views) == 1 and views[0]["type"] == "xdg_shell" and views[0]["activated"]
                    and views[0]["title"].split(" - ", 1)[0] == expected):
                return doc["pid"], views[0]["id"]
            time.sleep(0.1)
        raise RuntimeError(f"browser did not confirm {expected}; exit={proc.poll()}")

    instance, view = wait_title("OCU order step 0" if model or choice is not None else "OCU quantity ready")
    window = ControlledWindow(call, proc.pid, compositor_pid=instance, view_id=view)
    if model or choice is not None:
        def verify_step(index):
            if wait_title(f"OCU order step {index}") != (instance, view):
                raise RuntimeError("browser identity changed during order selection")

        try:
            select_order(window, targets, policy.decide, verify_step)
        finally:
            metrics['inference_ms'] = list(policy.inference_ms)
            metrics['browser_decision_ms'] = list(window.model_ms)
    _press(window, "Ctrl+a")
    _press(window, "Ctrl+c")
    if wait_title("OCU quantity copied 1") != (instance, view):
        raise RuntimeError("browser identity changed while copying")
    print(f"PASS: browser confirmed one trusted copy of the full quantity; operation_ms={window.operation_ms}", flush=True)
    return quantity, proc, (instance, view), window.operation_ms


def begin_unicode_model_entry(window, policy, metrics):
    label, original = None, None
    metrics['unicode_probe_keys_queued'] = 0
    metrics['unicode_model'] = policy.model

    def decide(png):
        nonlocal label, original
        if label is None:
            original = png
            try:
                answer = policy.decide()
            finally:
                metrics['unicode_model_inference_ms'] = list(policy.inference_ms)
            label = answer['label']
            calc_unicode_keys(label)
            latencies = metrics['unicode_model_inference_ms']
            if len(latencies) != 1 or latencies[0] <= 2000:
                raise ValueError('Chinese input diagnostic needs real model latency above two seconds')
        if png != original:
            raise ValueError('Calc frame changed after the Chinese label decision')
        return {'tool': 'press_key', 'key': 'Ctrl+Home'}

    for attempt in range(4):
        try:
            window.step(decide)
        except NewDecisionRequired:
            if attempt == 3 or (original is not None and label is None):
                raise
            time.sleep(.15)
        else:
            metrics['unicode_probe_keys_queued'] = 1
            metrics['unicode_model_reobserved'] = True
            return calc_unicode_keys(label)[1:]


def calc_smoke(executable, root, env, call, snapshot, spawn, *, browser=None, model=None, choice=None,
               metrics=None, unicode_probe=False, unicode_policy=None):
    if env.get("WLR_BACKENDS") != "headless" or Path(env["HOME"]).parent != root:
        raise RuntimeError("Calc smoke requires a private headless fixture")
    if (model or choice is not None) and not browser:
        raise ValueError("order model requires a browser")
    if model and choice is not None:
        raise ValueError("only one order policy may be configured")
    if unicode_probe and browser is not None:
        raise ValueError('Chinese input preflight requires its own Calc window')
    if unicode_policy is not None and not unicode_probe:
        raise ValueError('Chinese label model requires the Unicode diagnostic')
    if metrics is None:
        metrics = {}
    metrics['calc_phase'] = 'prepare'
    profile = root / "office"
    target = root / "orders.ods"
    source = root / "orders.fods"
    source.write_text(ORDER, encoding="utf-8")
    # The packaged launcher handles first-run profile initialization (exit 81).
    # Only interactive runs need the direct binary's PID for the window pin.
    binary = Path(executable).resolve(strict=True)
    if binary.name != "soffice.bin":
        raise ValueError("--calc requires the direct soffice.bin path")
    launcher = binary.with_name("soffice").resolve(strict=True)
    options = ["-env:UserInstallation=" + profile.as_uri(), "--norestore",
               "--nologo", "--nofirststartwizard"]

    def convert(path, fmt, output):
        subprocess.run([launcher, *options, "--headless", "--convert-to", fmt, "--outdir", str(root), str(path)],
                       env={**env, "SAL_USE_VCLPLUGIN": "svp"}, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        if not output.is_file():
            raise RuntimeError("Calc did not produce the requested fixture file")

    convert(source, "ods", target)
    if saved_order(target) != (1, 31, 31):
        raise RuntimeError("order must begin with quantity 1 and total 31")

    def launch(stack):
        return spawn(stack, [binary, *options, "--calc", str(target)],
                     {**env, "SAL_USE_VCLPLUGIN": "gtk3", "SAL_ACCESSIBILITY_ENABLED": "1"},
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stop_timeout=8)

    with contextlib.ExitStack() as stack:
        quantity = 2
        browser_ms = []
        if browser is not None:
            metrics['calc_phase'] = 'copy_browser_quantity'
            quantity, owner, origin, browser_ms = _copy_quantity(stack, browser, root, env, call, snapshot,
                                                               spawn, model, choice, metrics)
            metrics['browser_copy_confirmed'] = True
        expected = (1, 31, 31) if unicode_probe else (quantity, 31, quantity * 31)
        metrics['calc_phase'] = 'open'
        proc = launch(stack)
        window, identity = _ready(proc, snapshot, call)
        if browser is not None and (owner.poll() is not None or proc.pid == owner.pid
                                    or origin[0] != identity[0] or origin[1] == identity[1]):
            raise RuntimeError("expected distinct live browser and Calc windows on one compositor")
        print("PASS: native Calc order window pinned", flush=True)
        metrics['calc_phase'] = 'edit_and_save'
        keys = ("Ctrl+Home", "Ctrl+v", "Ctrl+s") if browser is not None else ("Ctrl+Home", "2", "Return", "Ctrl+s")
        if unicode_probe:
            metrics['unicode_probe_keys_queued'] = 0
            metrics['operation_ms'] = window.operation_ms
            keys = (calc_unicode_keys(UNICODE_PROBE) if unicode_policy is None
                    else begin_unicode_model_entry(window, unicode_policy, metrics))
        for key in keys:
            _press(window, key)
            if unicode_probe:
                metrics['unicode_probe_keys_queued'] += 1
            time.sleep(0.25)
        deadline = time.monotonic() + 12
        while True:
            try:
                if saved_order(target) == expected and (not unicode_probe or saved_unicode_label(target)):
                    break
            except (FileNotFoundError, BadZipFile):
                pass
            if proc.poll() is not None or time.monotonic() >= deadline:
                if unicode_probe:
                    raise RuntimeError('MCP edits did not persist the exact Chinese label in D1 with the original formula')
                raise RuntimeError("MCP edits did not persist the expected quantity and total")
            time.sleep(0.1)
        _press(window, "Ctrl+q")
        if proc.wait(timeout=12) != 0:
            raise RuntimeError("Calc did not close cleanly after saving")
    if saved_order(target) != expected:
        raise RuntimeError("saved order changed on close")
    if unicode_probe:
        if not saved_unicode_label(target):
            raise RuntimeError('Chinese label changed on close')
        metrics['calc_phase'] = 'complete_unicode'
        return {'saved_chinese_label': True, 'original_formula_unchanged': True,
                'operation_ms': window.operation_ms}
    metrics['calc_phase'] = 'reopen'
    with contextlib.ExitStack() as stack:
        proc = launch(stack)
        reopened, _ = _ready(proc, snapshot, call, previous=identity)
        _press(reopened, "Ctrl+q")
        if proc.wait(timeout=12) != 0:
            raise RuntimeError("reopened Calc did not close cleanly")
    # The independent verifier runs only after both interactive processes exit.
    metrics['calc_phase'] = 'readback'
    export = root / "orders.csv"
    convert(target, "csv:Text - txt - csv (StarCalc):44,34,76,1", export)
    with export.open(encoding="utf-8-sig", newline="") as stream:
        if list(csv.reader(stream)) != [list(map(str, expected))]:
            raise RuntimeError("Calc read-back did not match the persisted order")
    mode = "browser to Calc paste" if browser is not None else "native Calc edit"
    operation_ms = browser_ms + window.operation_ms + reopened.operation_ms
    print(f"PASS: {mode} via MCP, saved, reopened and verified {quantity} * 31 = {expected[2]}; "
          f"operation_ms={operation_ms}", flush=True)
    metrics['calc_phase'] = 'complete'
    return {'saved': list(expected), 'reopened': True,
            'operation_ms': operation_ms}
