#!/usr/bin/python3 -I
"""Opt-in isolated Chromium and Calc text-input test host, never autostart."""

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

wire = sys.stdout
TEXT = '中文 K3。'
TEXT_ACK = 'Targeted text queued; application effect unverified.'
READY_TITLE = 'OCU Text ready'
WAITING_TITLE = 'OCU Text waiting'
MATCHED_TITLE = f'OCU Text matched {TEXT}'
MISMATCH_TITLE = 'OCU Text mismatch'
READY_COLOR = (44, 74, 122)
MATCH_COLOR = (31, 138, 76)
OBSERVATION_WAIT_SECONDS = 2.1
ALARM_SECONDS = 180
CHROMIUM = '/usr/bin/chromium'
HOST_SCRIPT = Path('/usr/share/doc/k3-ocu-lxqt/scroll-client.py')
INPUT_TOOLS = ('commit_text', 'press_key', 'click')
ALLOWED_TOOLS = {'observe_window', 'reobserve_window', 'commit_text', 'press_key', 'click'}
CALC_CANDIDATES = ('/usr/lib/libreoffice/program/soffice.bin',
                   '/usr/lib64/libreoffice/program/soffice.bin',
                   '/opt/libreoffice/program/soffice.bin')
KNOWN_REFUSALS = frozenset((
    'seat or editor busy; no text sent',
    'no eligible active text-input-v3 editor; no text sent',
    'Focused window observation required; no text sent.',
    'Controlled text channel unavailable; no text sent.',
    'Keyboard identity not confirmed; no text sent.',
    'Expected app, observation_id and 1\u20131024 bytes of text.',
    'Expected printable UTF-8 text.',
    'seat not available; no key sent',
    'target window does not hold keyboard focus; no key sent',
    'window or observation changed; no key sent',
    'no private labwc keyboard channel; no key sent',
    'key is not available in the current labwc keymap; no key sent',
    'the key is not supported by the private labwc keyboard channel; no key sent',
    'use explicit Ctrl or Win in the private labwc keyboard channel; no key sent',
    'unsupported modifier; no key sent',
    'keyboard channel did not identify the Wayland compositor; no key sent',
    'a current observation_id from the target screenshot is required; no input sent',
    'window or observation changed; no input sent',
))
NS = {'office': 'urn:oasis:names:tc:opendocument:xmlns:office:1.0',
      'table': 'urn:oasis:names:tc:opendocument:xmlns:table:1.0',
      'text': 'urn:oasis:names:tc:opendocument:xmlns:text:1.0'}

_PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>OCU Text loading</title>
<style>
html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; }
body { background: #2c4a7a; display: flex; align-items: center; justify-content: center;
       font-family: sans-serif; }
#probe { width: 70vw; height: 120px; font-size: 32px; padding: 0 18px; box-sizing: border-box;
         border: 4px solid #d8cba8; background: #f5f0e0; color: #101418; outline: none; }
</style></head>
<body><input id="probe" autofocus autocomplete="off" spellcheck="false" type="text">
<script>
const EXPECTED = __EXPECTED__;
const input = document.getElementById('probe');
function sync() {
  const value = input.value;
  if (value === EXPECTED) {
    document.body.style.backgroundColor = '#1f8a4c';
    document.title = 'OCU Text matched ' + value;
  } else if (value !== '') {
    document.body.style.backgroundColor = '#a02020';
    document.title = 'OCU Text mismatch';
  } else {
    document.body.style.backgroundColor = '#2c4a7a';
    document.title = document.activeElement === input ? 'OCU Text ready' : 'OCU Text waiting';
  }
}
input.addEventListener('input', sync);
input.addEventListener('focus', sync);
input.addEventListener('blur', sync);
window.addEventListener('load', sync);
sync();
</script></body></html>
"""

_FODS = """<?xml version="1.0" encoding="UTF-8"?>
<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
 xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"
 xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
 xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2"
 office:mimetype="application/vnd.oasis.opendocument.spreadsheet" office:version="1.3">
 <office:automatic-styles>
  <style:style style:name="wide" style:family="table-column"><style:table-column-properties style:column-width="5cm"/></style:style>
  <style:style style:name="tall" style:family="table-row"><style:table-row-properties style:row-height="1cm"/></style:style>
  <style:style style:name="finish" style:family="table-cell"><style:table-cell-properties fo:background-color="#cd429b"/></style:style>
  <style:style style:name="signal" style:family="table-cell"><style:text-properties fo:color="#19ae73" fo:font-size="15pt"/></style:style>
 </office:automatic-styles>
 <office:body><office:spreadsheet><table:table table:name="Sheet1">
  <table:table-column table:style-name="wide" table:number-columns-repeated="2"/>
  <table:table-row table:style-name="tall"><table:table-cell/><table:table-cell table:style-name="finish"/></table:table-row>
  <table:table-row table:style-name="tall"><table:table-cell table:style-name="signal"
   table:formula='of:=IF(EXACT([.A1];"中文 K3。");"████████";"")' office:value-type="string"/></table:table-row>
 </table:table></office:spreadsheet></office:body>
</office:document>
"""


def page_html():
    return _PAGE.replace('__EXPECTED__', json.dumps(TEXT, ensure_ascii=False))


def page_title(raw):
    return raw.split(' - ', 1)[0] if isinstance(raw, str) else None


def client_api():
    from labwc_mcp_client import ControlledWindow, DeliveryUnknown, NewDecisionRequired
    return ControlledWindow, DeliveryUnknown, NewDecisionRequired


def host_script():
    installed = HOST_SCRIPT
    if installed.is_file():
        return installed
    local = Path(__file__).with_name('scroll-client.py')
    if local.is_file():
        return local
    raise RuntimeError('scroll-client host unavailable')


def load_host():
    # The reused module captures its own wire at execution time, so run it
    # while stdout is still the original MCP transport.
    with contextlib.redirect_stdout(wire):
        host = runpy.run_path(str(host_script()))
    if not callable(host.get('rpc')) or not callable(host.get('call')):
        raise RuntimeError('scroll-client host lacks rpc/call')
    return host


def visible_views(doc, pid):
    views = doc.get('views') if isinstance(doc, dict) else None
    if not isinstance(views, list):
        raise RuntimeError('invalid labwc snapshot')
    return [v for v in views if isinstance(v, dict) and v.get('pid') == pid
            and v.get('visible') is True]


def valid_view(view):
    if (not isinstance(view, dict) or view.get('type') != 'xdg_shell'
            or type(view.get('id')) is not int):
        return False
    content = view.get('content')
    return (isinstance(content, dict)
            and all(type(content.get(key)) is int for key in ('x', 'y', 'width', 'height'))
            and content['width'] > 0 and content['height'] > 0)


def mcp_content_text(result):
    if not isinstance(result, dict):
        return None
    content = result.get('content')
    if (not isinstance(content, list) or not content or not isinstance(content[0], dict)
            or content[0].get('type') != 'text' or not isinstance(content[0].get('text'), str)):
        return None
    return content[0]['text']


def known_refusal(calls):
    for name, _, result in reversed(calls):
        if name in INPUT_TOOLS:
            if isinstance(result, dict) and result.get('isError') is True:
                text = mcp_content_text(result)
                return text if text in KNOWN_REFUSALS else None
            return None
    return None


def tracked_call(host_call, history):
    seen = set()
    def call_tool(name, **arguments):
        result = host_call(name, **arguments)
        if name == 'observe_window' and result.get('isError'):
            reason = (result.get('structuredContent') or {}).get('reason')
            if reason not in ('app_resolution_failed', 'target_unverified', 'pixels_unavailable',
                              'geometry_unavailable', 'capture_channel_rejected', 'capture_postcondition_failed'):
                reason = 'unknown'
            if reason not in seen:
                seen.add(reason)
                print('Observation refused:', reason, flush=True)
        # Do not retain full screenshots in the invocation history.
        if name in INPUT_TOOLS:
            history.append((name, dict(arguments), result))
        else:
            history.append((name, {}, None))
        return result
    return call_tool


def step_action(client, history, decision, label):
    _, DeliveryUnknown, NewDecisionRequired = client_api()
    def decide(_):
        if decision['tool'] == 'commit_text':
            time.sleep(OBSERVATION_WAIT_SECONDS)
        return dict(decision)

    for attempt in range(3):
        start = len(history)
        try:
            status = client.step(decide)
        except NewDecisionRequired:
            if attempt == 2:
                raise RuntimeError(f'{label} did not obtain a fresh observation') from None
            time.sleep(0.2)
            continue
        except DeliveryUnknown as error:
            reason = known_refusal(history[start:])
            if reason:
                raise RuntimeError(f'{label} refused: {reason}') from None
            raise RuntimeError(f'{label} failed: {type(error).__name__}') from None
        if status != 'queued':
            raise RuntimeError(f'{label} was not queued')
        return


def check_history(history, pid, label):
    unexpected = sorted({name for name, _, _ in history} - ALLOWED_TOOLS)
    if unexpected:
        raise RuntimeError(f'{label} used unexpected MCP tools: ' + ', '.join(unexpected))
    commits = [(args, result) for name, args, result in history if name == 'commit_text']
    queued = [result for _, result in commits
              if isinstance(result, dict) and result.get('isError') is False]
    if len(queued) != 1:
        raise RuntimeError(f'{label} did not acknowledge exactly one commit_text')
    for args, _ in commits:
        if (args.get('app') != str(pid) or args.get('text') != TEXT
                or re.fullmatch(r'[0-9a-f]{32}', str(args.get('observation_id'))) is None):
            raise RuntimeError(f'{label} used unexpected commit_text arguments')
    if mcp_content_text(queued[0]) != TEXT_ACK:
        raise RuntimeError(f'{label} received an unexpected commit_text acknowledgement')


def dominant_color(image, color):
    colors = image.getcolors(maxcolors=image.width * image.height)
    if colors is None:
        return False
    count = {tuple(value): count for count, value in colors}.get(color, 0)
    return count >= max(500, image.width * image.height // 5)


def pinned_window(snapshot, pid, instance, view, box, label):
    doc = snapshot()
    if not isinstance(doc, dict) or doc.get('pid') != instance:
        raise RuntimeError('compositor changed')
    views = visible_views(doc, pid)
    if len(views) != 1 or not valid_view(views[0]):
        raise RuntimeError(f'{label} window count changed')
    target = views[0]
    if target.get('id') != view or target.get('content') != box:
        raise RuntimeError(f'{label} window changed')
    if target.get('activated') is not True:
        raise RuntimeError(f'{label} window lost activation')
    return target


def wait_window(snapshot, proc, title_ok, label, timeout=25):
    deadline = time.monotonic() + timeout
    stable = None
    since = 0.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f'{label} window not ready: exit={proc.poll()}')
        try:
            doc = snapshot()
        except (OSError, ValueError):
            doc = None
        if isinstance(doc, dict) and type(doc.get('pid')) is int:
            views = visible_views(doc, proc.pid)
            if (len(views) == 1 and valid_view(views[0])
                    and views[0].get('activated') is True
                    and title_ok(views[0].get('title'))):
                signature = views[0]['id'], views[0]['content']
                if signature == stable:
                    if time.monotonic() - since >= 0.5:
                        return doc['pid'], views[0]['id'], dict(views[0]['content'])
                else:
                    stable = signature
                    since = time.monotonic()
            else:
                stable = None
        else:
            stable = None
        time.sleep(0.05)
    raise RuntimeError(f'{label} window not ready')


def observe_image(client, box):
    from PIL import Image

    _, _, NewDecisionRequired = client_api()
    try:
        png = client.observe()
    except NewDecisionRequired:
        return None
    with Image.open(io.BytesIO(png), formats=['PNG']) as image:
        if image.size != (box['width'], box['height']):
            return None
        rgb = image.convert('RGB')
        rgb.load()
        return rgb


def wait_observe(snapshot, client, proc, pid, instance, view, box, label, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f'{label} exited before observation')
        pinned_window(snapshot, pid, instance, view, box, label)
        image = observe_image(client, box)
        if image is not None:
            return image
        time.sleep(0.08)
    raise RuntimeError(f'{label} observation unavailable')


def wait_title(snapshot, proc, pid, instance, view, box, predicate, label, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f'{label} exited before the title changed')
        title = page_title(pinned_window(snapshot, pid, instance, view, box, label).get('title'))
        if title is not None and predicate(title):
            return title
        time.sleep(0.08)
    raise RuntimeError(f'{label} title did not reach the expected state')


def wait_render(snapshot, client, proc, pid, instance, view, box, predicate, label, timeout=10):
    deadline = time.monotonic() + timeout
    since = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f'{label} exited before the expected state')
        title = page_title(pinned_window(snapshot, pid, instance, view, box, label).get('title'))
        image = observe_image(client, box)
        if image is not None and title is not None and predicate(title, image):
            if since is None:
                since = time.monotonic()
            elif time.monotonic() - since >= 0.2:
                return title, image
        else:
            since = None
        time.sleep(0.08)
    raise RuntimeError(f'{label} did not reach the expected state')


def find_calc(explicit=None):
    if explicit:
        path = Path(explicit)
        if path.is_file() and os.access(path, os.X_OK):
            return path
        raise RuntimeError('Calc soffice.bin unavailable')
    for candidate in CALC_CANDIDATES:
        path = Path(candidate)
        if path.is_file() and os.access(path, os.X_OK):
            return path
    raise RuntimeError('Calc soffice.bin unavailable')


def calc_launcher(binary):
    for candidate in (binary.with_name('soffice'), Path('/usr/bin/soffice'),
                      Path('/usr/lib/libreoffice/program/soffice')):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise RuntimeError('Calc launcher unavailable')


def spreadsheet_matches(path, expected):
    with ZipFile(path) as archive:
        entry = archive.getinfo('content.xml')
        if entry.file_size > 1024 * 1024:
            raise RuntimeError('oversized spreadsheet content')
        doc = ET.fromstring(archive.read(entry))
    sheets = doc.findall('office:body/office:spreadsheet/table:table', NS)
    if len(sheets) != 1:
        return False
    rows = sheets[0].findall('table:table-row', NS)
    if not rows:
        return False
    cells = rows[0].findall('table:table-cell', NS)
    if not cells:
        return False
    cell = cells[0]
    if cell.get(f'{{{NS["table"]}}}number-columns-repeated', '1') != '1':
        return False
    if (cell.get(f'{{{NS["office"]}}}value-type') != 'string'
            or cell.get(f'{{{NS["table"]}}}formula') is not None):
        return False
    return [''.join(p.itertext()) for p in cell.findall('text:p', NS)] == [expected]


def private_env(root):
    env = os.environ.copy()
    for key, leaf in (('HOME', 'home'), ('XDG_CONFIG_HOME', 'config'),
                      ('XDG_DATA_HOME', 'data'), ('XDG_CACHE_HOME', 'cache')):
        path = root / leaf
        path.mkdir(mode=0o700)
        env[key] = str(path)
    scratch = root / 'tmp'
    scratch.mkdir(mode=0o700)
    env.update(TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch))
    return env


def run_browser(host_call, snapshot, *, chromium=CHROMIUM):
    ControlledWindow, _, _ = client_api()
    if not Path(chromium).is_file() or not os.access(chromium, os.X_OK):
        raise RuntimeError('Chromium unavailable')
    with contextlib.ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-text-chromium-')))
        page = root / 'text.html'
        page.write_text(page_html(), encoding='utf-8')
        profile = root / 'profile'
        profile.mkdir(mode=0o700)
        env = private_env(root)
        command = [chromium, '--ozone-platform=wayland', '--disable-gpu',
                   '--force-renderer-accessibility', '--enable-wayland-ime',
                   '--wayland-text-input-version=3', '--no-first-run',
                   '--no-default-browser-check', '--disable-background-networking',
                   '--disable-component-update', '--disable-sync', '--disable-extensions',
                   '--disable-dev-shm-usage', '--password-store=basic',
                   '--host-resolver-rules=MAP * ~NOTFOUND', '--window-size=800,600',
                   '--user-data-dir=' + str(profile), '--app=' + page.as_uri()]
        browser = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop_browser():
            if browser.poll() is None:
                browser.terminate()
            try:
                browser.wait(timeout=8)
            except subprocess.TimeoutExpired:
                browser.kill()
                browser.wait(timeout=3)

        stack.callback(stop_browser)
        instance, view, box = wait_window(
            snapshot, browser, lambda title: (page_title(title) or '').startswith('OCU Text '),
            'Chromium')
        history = []
        client = ControlledWindow(tracked_call(host_call, history), browser.pid,
                                  compositor_pid=instance, view_id=view)
        deadline = time.monotonic() + 8
        ready = False
        while time.monotonic() < deadline:
            if browser.poll() is not None:
                raise RuntimeError('Chromium exited before the input became ready')
            title = page_title(pinned_window(snapshot, browser.pid, instance, view, box,
                                             'Chromium').get('title'))
            if title == READY_TITLE:
                ready = True
                break
            if title in (MATCHED_TITLE, MISMATCH_TITLE):
                raise RuntimeError('Chromium page had unexpected text before input')
            time.sleep(0.08)
        if not ready:
            print('Chromium autofocus fallback: one focused click', flush=True)
            step_action(client, history,
                        {'tool': 'click', 'x': box['width'] // 2, 'y': box['height'] // 2},
                        'Chromium autofocus click')
            wait_title(snapshot, browser, browser.pid, instance, view, box,
                       lambda title: title == READY_TITLE, 'Chromium ready input', timeout=12)
        ready_state = (lambda title, image: title == READY_TITLE
                       and dominant_color(image, READY_COLOR))
        wait_render(snapshot, client, browser, browser.pid, instance, view, box,
                    ready_state, 'Chromium ready input', timeout=8)
        time.sleep(OBSERVATION_WAIT_SECONDS)
        wait_render(snapshot, client, browser, browser.pid, instance, view, box,
                    ready_state, 'Chromium settled input', timeout=6)
        step_action(client, history, {'tool': 'commit_text', 'text': TEXT}, 'Chromium commit_text')
        time.sleep(OBSERVATION_WAIT_SECONDS)
        matched_state = (lambda title, image: title == MATCHED_TITLE
                         and dominant_color(image, MATCH_COLOR))
        wait_render(snapshot, client, browser, browser.pid, instance, view, box,
                    matched_state, 'Chromium committed text', timeout=10)
        check_history(history, browser.pid, 'Chromium')
        print('PASS: Chromium Wayland IME text committed and verified by title and color',
              flush=True)


def run_calc(host_call, snapshot, *, binary=None):
    ControlledWindow, _, _ = client_api()
    binary = find_calc(binary)
    launcher = calc_launcher(binary)
    with contextlib.ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-text-calc-')))
        env = private_env(root)
        profile = root / 'office'
        profile.mkdir(mode=0o700)
        stem = 'text-' + secrets.token_hex(4)
        source = root / (stem + '.fods')
        source.write_text(_FODS, encoding='utf-8')
        target = root / (stem + '.ods')
        options = ['-env:UserInstallation=' + profile.as_uri(), '--norestore',
                   '--nologo', '--nofirststartwizard']
        try:
            subprocess.run([str(launcher), *options, '--headless', '--convert-to', 'ods',
                            '--outdir', str(root), str(source)],
                           env={**env, 'SAL_USE_VCLPLUGIN': 'svp'}, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40)
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError('Calc fixture conversion failed') from None
        if not target.is_file() or spreadsheet_matches(target, TEXT):
            raise RuntimeError('Calc fixture conversion failed')
        calc_env = {**env, 'SAL_USE_VCLPLUGIN': 'gtk3', 'SAL_ACCESSIBILITY_ENABLED': '1',
                    'GTK_MODULES': 'atk-bridge',
                    'GTK_IM_MODULE': 'wayland', 'GDK_BACKEND': 'wayland'}
        # Use the same session's existing accessibility bus for this process
        # only. Do not toggle accessibility or change desktop preferences.
        calc_env.pop('NO_AT_BRIDGE', None)
        address = subprocess.check_output([
            '/usr/bin/gdbus', 'call', '--session', '--dest', 'org.a11y.Bus',
            '--object-path', '/org/a11y/bus', '--method', 'org.a11y.Bus.GetAddress'],
            text=True, timeout=5).strip()
        match = re.fullmatch(r"\('(unix:[^'\r\n]+)',\)", address)
        if not match:
            raise RuntimeError('local accessibility bus unavailable')
        calc_env['AT_SPI_BUS_ADDRESS'] = match[1]
        calc = subprocess.Popen([str(binary), *options, '--calc', str(target)], env=calc_env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop_calc():
            if calc.poll() is None:
                calc.terminate()
            try:
                calc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                calc.kill()
                calc.wait(timeout=3)

        stack.callback(stop_calc)
        instance, view, box = wait_window(
            snapshot, calc, lambda title: isinstance(title, str)
            and (stem in title or target.name in title), 'Calc', timeout=30)
        history = []
        client = ControlledWindow(tracked_call(host_call, history), calc.pid,
                                  compositor_pid=instance, view_id=view)
        # A new sheet starts on A1. The unique magenta B1 ends editing;
        # A2's formula paints a green signal only for an exact A1 match.
        from PIL import Image
        before = wait_observe(snapshot, client, calc, calc.pid, instance, view, box, 'Calc', timeout=15)
        def marker(image):
            counts = dict((rgb, count) for count, rgb in image.getcolors(image.width * image.height))
            if counts.get((25, 174, 115), 0) > 100:
                raise RuntimeError('Calc signal present before edit completion')
            bounds = load_host()['bbox_of_color'](image, (205, 66, 155))
            if not bounds:
                raise RuntimeError('Calc finish cell absent')
            x, y, r, b = bounds
            if not (80 < r-x < 450 and 15 < b-y < 100 and
                    counts[(205, 66, 155)] > .75 * (r-x) * (b-y) and x >= r-x):
                raise RuntimeError('Calc finish cell ambiguous')
            return x, y, r, b
        initial = marker(before)
        finish_bounds = []
        step_action(client, history, {'tool': 'commit_text', 'text': TEXT}, 'Calc commit_text')
        def finish(png):
            with Image.open(io.BytesIO(png)) as frame:
                x, y, r, b = marker(frame.convert('RGB'))
            # Editing can change the cell outline. Decide from this frame,
            # then let step() recheck the exact image before the click.
            if abs(r-initial[2]) > 6 or abs((b-y)-(initial[3]-initial[1])) > 6:
                raise RuntimeError('Calc finish cell shape changed')
            finish_bounds[:] = [x, y, r, b]
            return {'tool': 'click', 'x': (x+r)//2, 'y': (y+b)//2}
        time.sleep(.4)
        for attempt in range(4):
            try:
                client.step(finish)
                break
            except client_api()[2]:
                if attempt == 3:
                    raise RuntimeError('Calc finish could not reobserve') from None
        x, y, r, b = finish_bounds
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            image = wait_observe(snapshot, client, calc, calc.pid, instance, view, box, 'Calc result')
            region = image.crop((x-(r-x), b, x, b+(b-y)+4))
            if sum(pixel == (25, 174, 115) for pixel in region.getdata()) > 250:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('Calc exact text formula did not confirm A1')
        pinned_window(snapshot, calc.pid, instance, view, box, 'Calc')
        check_history(history, calc.pid, 'Calc')
        print('PASS: Calc GTK3 Wayland IME text verified by EXACT formula in A2', flush=True)


def parse_options(argv=None, environ=None):
    env = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--targets', choices=('both', 'chromium', 'calc'))
    parser.add_argument('--chromium')
    parser.add_argument('--calc')
    args = parser.parse_args(argv)
    alias = args.targets or env.get('OCU_TEXT_TARGETS', 'both').strip().lower()
    if alias in ('both', ''):
        targets = ('chromium', 'calc')
    elif alias in ('chromium', 'calc'):
        targets = (alias,)
    else:
        raise ValueError('OCU_TEXT_TARGETS must be both, chromium or calc')
    return SimpleNamespace(targets=targets,
                           chromium=args.chromium or env.get('OCU_TEXT_CHROMIUM'),
                           calc=args.calc or env.get('OCU_TEXT_CALC'))


def main():
    signal.alarm(ALARM_SECONDS)
    options = parse_options(sys.argv[1:])
    host = load_host()
    rpc, host_call = host['rpc'], host['call']
    pid = int(os.environ['OCU_COMPOSITOR_PID'])
    views_path = Path(os.environ['XDG_RUNTIME_DIR']) / 'labwc' / f'views-{pid}.json'

    def snapshot():
        data = json.loads(views_path.read_bytes())
        if not isinstance(data, dict) or data.get('pid') != pid:
            raise RuntimeError('compositor changed')
        return data

    rpc('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
                       'clientInfo': {'name': 'k3-text-host', 'version': '1'}})
    print('{"jsonrpc":"2.0","method":"notifications/initialized"}', file=wire, flush=True)
    listed = rpc('tools/list', {}).get('tools')
    tools = {item['name']: item for item in listed
             if isinstance(item, dict) and isinstance(item.get('name'), str)} if isinstance(listed, list) else {}
    needed = {'observe_window', 'reobserve_window', 'commit_text'}
    if 'chromium' in options.targets:
        needed.add('click')
    if 'calc' in options.targets:
        needed.add('click')
    if not needed <= set(tools):
        raise RuntimeError('controlled text tools unavailable')
    schema = tools['commit_text'].get('inputSchema')
    properties = schema.get('properties') if isinstance(schema, dict) else None
    if not isinstance(properties, dict) or not {'app', 'observation_id', 'text'} <= set(properties):
        raise RuntimeError('unexpected commit_text tool schema')
    print('MCP ready', flush=True)
    time.sleep(7)
    if 'chromium' in options.targets:
        run_browser(host_call, snapshot, chromium=options.chromium or CHROMIUM)
    if 'calc' in options.targets:
        run_calc(host_call, snapshot, binary=options.calc)
    print('PASS: text client completed', flush=True)


if __name__ == '__main__':
    with Path(__file__).with_name('result.log').open('x') as log, contextlib.redirect_stdout(log):
        try:
            main()
        except Exception as error:
            print('FAIL:', type(error).__name__, str(error)[:240] if isinstance(error, RuntimeError) else '')
            raise SystemExit(1)
