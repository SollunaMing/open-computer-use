#!/usr/bin/python3 -I
"""Opt-in isolated Chromium scroll test host, never a default autostart."""

import contextlib
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, '/usr/lib/k3-ocu')

TITLE = re.compile(r'OCU Scroll ([0-9]+),([0-9]+)(?: - .+)?')
TILE = 32
COLUMNS = 160
ROWS = 96
STEPS = 2
OBSERVATION_WAIT_SECONDS = 2.1
ALARM_SECONDS = 120
CHROMIUM = '/usr/bin/chromium'
ALLOWED_TOOLS = ('observe_window', 'reobserve_window', 'scroll')
wire = sys.stdout
sequence = 0

_PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>OCU Scroll loading</title>
<style>
html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; background: #000; }
#scroller { position: fixed; inset: 0; overflow: auto; scrollbar-width: none; }
#scroller::-webkit-scrollbar { display: none; }
#content { position: relative; width: __WIDTH__px; height: __HEIGHT__px; }
.cell { position: absolute; width: __TILE__px; height: __TILE__px; }
</style></head>
<body><div id="scroller"><div id="content"></div></div>
<script>
const TILE = __TILE__, COLUMNS = __COLS__, ROWS = __ROWS__;
const content = document.getElementById('content');
const fragment = document.createDocumentFragment();
for (let y = 0; y < ROWS; y++) {
  for (let x = 0; x < COLUMNS; x++) {
    const index = y * COLUMNS + x;
    const cell = document.createElement('div');
    cell.className = 'cell';
    cell.style.left = (x * TILE) + 'px';
    cell.style.top = (y * TILE) + 'px';
    cell.style.backgroundColor = 'rgb(' + (4 + 8 * (index & 31)) + ','
      + (4 + 8 * ((index >> 5) & 31)) + ',' + (4 + 8 * ((index >> 10) & 31)) + ')';
    fragment.appendChild(cell);
  }
}
content.appendChild(fragment);
const scroller = document.getElementById('scroller');
function syncTitle() {
  document.title = 'OCU Scroll ' + Math.round(scroller.scrollLeft) + ',' + Math.round(scroller.scrollTop);
}
scroller.addEventListener('scroll', syncTitle, {passive: true});
syncTitle();
</script></body></html>
"""


def page_html():
    """Build one local page whose tiles have unique colors over both axes."""
    return (_PAGE.replace('__WIDTH__', str(COLUMNS * TILE))
            .replace('__HEIGHT__', str(ROWS * TILE))
            .replace('__TILE__', str(TILE))
            .replace('__COLS__', str(COLUMNS))
            .replace('__ROWS__', str(ROWS)))


def parse_title(title):
    if not isinstance(title, str):
        return None
    match = TITLE.fullmatch(title)
    return (int(match[1]), int(match[2])) if match else None


def browser_views(doc, browser_pid):
    views = doc.get('views') if isinstance(doc, dict) else None
    if not isinstance(views, list):
        raise RuntimeError('invalid labwc snapshot')
    return [v for v in views if isinstance(v, dict) and v.get('pid') == browser_pid]


def valid_view(view):
    if (not isinstance(view, dict) or view.get('type') != 'xdg_shell'
            or view.get('visible') is not True or view.get('minimized') or view.get('shaded')
            or type(view.get('id')) is not int):
        return False
    content = view.get('content')
    return (isinstance(content, dict)
            and all(type(content.get(key)) is int for key in ('x', 'y', 'width', 'height'))
            and content['width'] > 0 and content['height'] > 0)


def bbox_of_color(image, color):
    from PIL import ImageChops

    mask = None
    for channel, target in zip(image.split(), color):
        part = channel.point([255 if value == target else 0 for value in range(256)])
        mask = part if mask is None else ImageChops.multiply(mask, part)
    return mask.getbbox()


def tile_colors(image):
    """Colors that can be one solid tile interior, with their pixel counts."""
    colors = image.getcolors(maxcolors=image.width * image.height)
    if colors is None:
        return {}
    return {tuple(color): count for count, color in colors if 64 <= count <= TILE * TILE + 8}


def full_box(image, color):
    """Return a fully visible tile's center, or None for clipped or non-tile color regions."""
    box = bbox_of_color(image, color)
    if box is None:
        return None
    left, top, right, bottom = box
    if not (TILE - 6 <= right - left <= TILE + 1 and TILE - 6 <= bottom - top <= TILE + 1):
        return None
    if left <= 0 or top <= 0 or right >= image.width or bottom >= image.height:
        return None
    return (left + right) / 2.0, (top + bottom) / 2.0


def full_tile_count(image, limit=8):
    colors = tile_colors(image)
    count = 0
    for color in sorted(colors, key=colors.get, reverse=True)[:32]:
        if full_box(image, color) is not None:
            count += 1
            if count >= limit:
                break
    return count


def estimate_shift(before, after):
    """Measure how far rendered tile interiors moved between two observations.

    Each tile has a unique color. Tiles fully visible in both frames shift by
    the same amount, opposite to the scroll direction; the median rejects any
    static browser chrome that happens to share a color with a tile.
    """
    if before.size != after.size:
        return None
    before_colors = tile_colors(before)
    after_colors = tile_colors(after)
    shared = sorted(set(before_colors) & set(after_colors),
                    key=lambda color: min(before_colors[color], after_colors[color]), reverse=True)
    shifts = []
    for color in shared[:24]:
        old = full_box(before, color)
        new = full_box(after, color)
        if old is not None and new is not None:
            shifts.append((new[0] - old[0], new[1] - old[1]))
    if len(shifts) < 4:
        return None
    xs = sorted(shift[0] for shift in shifts)
    ys = sorted(shift[1] for shift in shifts)
    dx, dy = xs[len(xs) // 2], ys[len(ys) // 2]
    agreed = [shift for shift in shifts if abs(shift[0] - dx) <= 2 and abs(shift[1] - dy) <= 2]
    if len(agreed) < 4 or len(agreed) * 2 < len(shifts):
        return None
    xs = sorted(shift[0] for shift in agreed)
    ys = sorted(shift[1] for shift in agreed)
    return xs[len(xs) // 2], ys[len(ys) // 2], len(agreed)


def rpc(method, params):
    global sequence
    sequence += 1
    print(json.dumps(dict(jsonrpc='2.0', id=sequence, method=method, params=params)), file=wire, flush=True)
    line = sys.stdin.buffer.readline(96 * 1024 * 1024)
    if not line:
        raise RuntimeError('MCP transport closed')
    msg = json.loads(line)
    if msg.get('id') != sequence or 'result' not in msg:
        raise RuntimeError('invalid MCP reply')
    return msg['result']


def call(name, **arguments):
    return rpc('tools/call', {'name': name, 'arguments': arguments})


def scroll_smoke(compositor_pid, snapshot, call, *, chromium=CHROMIUM):
    from PIL import Image, ImageChops
    from labwc_mcp_client import ControlledWindow, NewDecisionRequired

    def startup_failure(browser, errors):
        diagnostics = os.pread(errors.fileno(), 65536, 0).lower()
        classes = ((b'no usable sandbox', 'no usable sandbox'),
                   (b'suid sandbox helper', 'sandbox helper unavailable'),
                   (b'failed to move to new namespace', 'namespace unavailable'),
                   (b'socket path too long', 'socket path too long'),
                   (b'failed to connect to wayland', 'Wayland connection failed'))
        cause = next((label for marker, label in classes if marker in diagnostics),
                     'no unique native Chromium window')
        return f'trusted browser view not ready: exit={browser.poll()}, {cause}'

    def visible_views(doc):
        return [view for view in browser_views(doc, browser.pid) if view.get('visible') is True]

    def observe_image(client, box):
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

    with contextlib.ExitStack() as stack:
        # Frames stay in memory for pixel checks; only the local page and the
        # throwaway browser profile are written under this private directory.
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-scroll-')))
        page = root / 'scroll.html'
        page.write_text(page_html(), encoding='utf-8')
        profile = root / 'profile'
        profile.mkdir(mode=0o700)
        env = os.environ.copy()
        for key, leaf in (('HOME', 'home'), ('XDG_CONFIG_HOME', 'config'),
                          ('XDG_DATA_HOME', 'data'), ('XDG_CACHE_HOME', 'cache')):
            path = root / leaf
            path.mkdir(mode=0o700)
            env[key] = str(path)
        scratch = root / 'tmp'
        scratch.mkdir(mode=0o700)
        env.update(TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch))
        errors = stack.enter_context(tempfile.TemporaryFile(dir=root))
        command = [chromium, '--ozone-platform=wayland', '--disable-gpu',
                   '--force-renderer-accessibility', '--no-first-run', '--no-default-browser-check',
                   '--disable-background-networking', '--disable-component-update', '--disable-sync',
                   '--disable-extensions', '--disable-dev-shm-usage', '--password-store=basic',
                   '--host-resolver-rules=MAP * ~NOTFOUND', '--window-size=800,600',
                   '--user-data-dir=' + str(profile), '--app=' + page.as_uri()]
        browser = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=errors)

        def stop_browser():
            if browser.poll() is None:
                browser.terminate()
            try:
                browser.wait(timeout=8)
            except subprocess.TimeoutExpired:
                browser.kill()
                browser.wait(timeout=3)

        stack.callback(stop_browser)

        def wait_window(timeout=25):
            deadline = time.monotonic() + timeout
            stable = None
            since = 0.0
            while time.monotonic() < deadline:
                if browser.poll() is not None:
                    raise RuntimeError(startup_failure(browser, errors))
                try:
                    doc = snapshot()
                except (OSError, ValueError):
                    doc = None
                if isinstance(doc, dict) and doc.get('pid') == compositor_pid:
                    views = visible_views(doc)
                    if (len(views) == 1 and valid_view(views[0])
                            and views[0].get('activated') is True
                            and parse_title(views[0].get('title')) == (0, 0)):
                        signature = (doc['pid'], views[0]['id'], views[0]['content'])
                        if signature == stable:
                            if time.monotonic() - since >= 0.4:
                                return doc['pid'], views[0]['id'], dict(views[0]['content'])
                        else:
                            stable = signature
                            since = time.monotonic()
                    else:
                        stable = None
                else:
                    stable = None
                time.sleep(0.05)
            raise RuntimeError(startup_failure(browser, errors))

        instance, view, box = wait_window()

        def pinned_window():
            doc = snapshot()
            if not isinstance(doc, dict) or doc.get('pid') != instance:
                raise RuntimeError('compositor changed')
            views = visible_views(doc)
            if len(views) != 1 or not valid_view(views[0]):
                raise RuntimeError('Chromium window count changed')
            target = views[0]
            if target.get('id') != view or target.get('content') != box:
                raise RuntimeError('pinned Chromium window changed')
            if target.get('activated') is not True:
                raise RuntimeError('Chromium window lost activation')
            return target

        def wait_page(timeout=20):
            deadline = time.monotonic() + timeout
            previous = None
            since = 0.0
            while time.monotonic() < deadline:
                if browser.poll() is not None:
                    raise RuntimeError(startup_failure(browser, errors))
                target = pinned_window()
                if parse_title(target.get('title')) != (0, 0):
                    previous = None
                    time.sleep(0.05)
                    continue
                image = observe_image(client, box)
                if image is None or full_tile_count(image) < 8:
                    previous = None
                elif previous is None:
                    previous = image
                    since = time.monotonic()
                else:
                    if ImageChops.difference(previous, image).getbbox() is None:
                        if time.monotonic() - since >= 0.2:
                            return image
                    else:
                        since = time.monotonic()
                    previous = image
                time.sleep(0.08)
            raise RuntimeError('synthetic scroll page did not render verifiable tiles')

        def slow_decision(action):
            def decide(png):
                with Image.open(io.BytesIO(png), formats=['PNG']) as image:
                    if image.size != (box['width'], box['height']):
                        raise NewDecisionRequired('browser geometry changed while observing')
                time.sleep(OBSERVATION_WAIT_SECONDS)
                return {'tool': 'scroll', **action}
            return decide

        def wait_effect(before_image, title_ok, shift_ok, label):
            deadline = time.monotonic() + 12
            candidate = None
            since = 0.0
            last_title = None
            while time.monotonic() < deadline:
                if browser.poll() is not None:
                    raise RuntimeError(startup_failure(browser, errors))
                target = pinned_window()
                title = parse_title(target.get('title'))
                last_title = title
                if title is not None and title_ok(title):
                    image = observe_image(client, box)
                    if image is not None:
                        shift = estimate_shift(before_image, image)
                        if shift is not None and shift_ok(shift[0], shift[1]):
                            signature = (title, round(shift[0]), round(shift[1]))
                            if signature == candidate:
                                if time.monotonic() - since >= 0.3:
                                    return title, image, shift
                            else:
                                candidate = signature
                                since = time.monotonic()
                        else:
                            candidate = None
                else:
                    candidate = None
                time.sleep(0.08)
            raise RuntimeError(f'no verified {label} in title and pixels; last title={last_title}')

        history = []

        def invoke(name, **arguments):
            history.append((name, arguments))
            return call(name, **arguments)

        client = ControlledWindow(invoke, browser.pid, compositor_pid=instance, view_id=view)

        def perform(action, before_image, title_ok, shift_ok, label):
            for attempt in range(3):
                start = len(history)
                try:
                    status = client.step(slow_decision(action))
                    break
                except NewDecisionRequired:
                    if attempt == 2:
                        raise
            calls = history[start:]
            names = [name for name, _ in calls]
            scrolls = [params for name, params in calls if name == 'scroll']
            if (status != 'queued' or len(scrolls) != 1
                    or names[-3:] != ['observe_window', 'reobserve_window', 'scroll']):
                raise RuntimeError(f'{label} did not use one re-observed scroll')
            arguments = scrolls[0]
            old = calls[-2][1].get('observation_id')
            fresh = arguments.get('observation_id')
            if (not isinstance(old, str) or not isinstance(fresh, str)
                    or re.fullmatch(r'[0-9a-f]{32}', fresh) is None or old == fresh
                    or arguments.get('app') != str(browser.pid)
                    or (arguments.get('x'), arguments.get('y'),
                        arguments.get('direction'), arguments.get('steps'))
                       != (action['x'], action['y'], action['direction'], action['steps'])):
                raise RuntimeError(f'{label} used unexpected arguments or credentials')
            if client.model_ms[-1] < 2000:
                raise RuntimeError(f'{label} did not exercise a slow re-observation')
            title, image, shift = wait_effect(before_image, title_ok, shift_ok, label)
            return title, image, shift, fresh

        def verify_unchanged(title, image, label):
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                target = pinned_window()
                current = parse_title(target.get('title'))
                after = observe_image(client, box)
                if after is not None:
                    shift = estimate_shift(image, after)
                    if (current == title and shift is not None
                            and abs(shift[0]) <= 1 and abs(shift[1]) <= 1):
                        return
                time.sleep(0.08)
            raise RuntimeError(f'{label} changed the title or pixels')

        def reject_reuse(title, image, fresh, action):
            reused = invoke('scroll', app=str(browser.pid), observation_id=fresh, x=action['x'],
                            y=action['y'], direction=action['direction'], steps=action['steps'])
            if not isinstance(reused, dict) or reused.get('isError') is not True:
                raise RuntimeError('consumed observation credential was accepted by scroll')
            replay_observe = invoke('reobserve_window', app=str(browser.pid), observation_id=fresh)
            if not isinstance(replay_observe, dict) or replay_observe.get('isError') is not True:
                raise RuntimeError('consumed observation credential was accepted by reobserve_window')
            verify_unchanged(title, image, 'rejected credential reuse')

        def reject_missing(title, image, action):
            missing = invoke('scroll', app=str(browser.pid), x=action['x'], y=action['y'],
                             direction=action['direction'], steps=action['steps'])
            if not isinstance(missing, dict) or missing.get('isError') is not True:
                raise RuntimeError('scroll without an observation credential was accepted')
            verify_unchanged(title, image, 'scroll without a credential')

        def reject_expired(title, image, action):
            result = invoke('observe_window', app=str(browser.pid), compositor_pid=str(instance),
                            view_id=str(view))
            content = result.get('content') if isinstance(result, dict) else None
            text = (content[0].get('text') if isinstance(content, list) and content
                    and isinstance(content[0], dict) else None)
            ids = re.findall(r'observation_id=([0-9a-f]{32})', text) if isinstance(text, str) else []
            if not isinstance(result, dict) or result.get('isError') is not False or len(ids) != 1:
                raise RuntimeError('observe_window did not return one observation credential')
            time.sleep(OBSERVATION_WAIT_SECONDS)
            expired = invoke('scroll', app=str(browser.pid), observation_id=ids[0], x=action['x'],
                             y=action['y'], direction=action['direction'], steps=action['steps'])
            if not isinstance(expired, dict) or expired.get('isError') is not True:
                raise RuntimeError('expired observation credential was accepted')
            verify_unchanged(title, image, 'expired observation credential')

        before = wait_page()
        point = box['width'] // 2, box['height'] // 2
        actions = {direction: {'x': point[0], 'y': point[1], 'direction': direction, 'steps': STEPS}
                   for direction in ('down', 'up', 'right', 'left')}
        print('PASS: single pinned Chromium window and synthetic scroll page verified', flush=True)

        down_title, down_image, down_shift, down_id = perform(
            actions['down'], before,
            lambda title: title[0] == 0 and title[1] > 0,
            lambda dx, dy: dy < 0 and abs(dx) <= 2,
            'scroll down')
        reject_missing(down_title, down_image, actions['down'])
        reject_reuse(down_title, down_image, down_id, actions['down'])

        up_title, up_image, up_shift, up_id = perform(
            actions['up'], down_image,
            lambda title: title[0] == 0 and title[1] < down_title[1],
            lambda dx, dy: dy > 0 and abs(dx) <= 2,
            'scroll up')
        reject_reuse(up_title, up_image, up_id, actions['up'])

        right_title, right_image, right_shift, right_id = perform(
            actions['right'], up_image,
            lambda title: title[0] > up_title[0] and title[1] == up_title[1],
            lambda dx, dy: dx < 0 and abs(dy) <= 2,
            'scroll right')
        reject_reuse(right_title, right_image, right_id, actions['right'])

        left_title, left_image, left_shift, left_id = perform(
            actions['left'], right_image,
            lambda title: title[0] < right_title[0] and title[1] == right_title[1],
            lambda dx, dy: dx > 0 and abs(dy) <= 2,
            'scroll left')
        reject_reuse(left_title, left_image, left_id, actions['left'])
        reject_expired(left_title, left_image, actions['down'])

        unexpected = sorted({name for name, _ in history} - set(ALLOWED_TOOLS))
        if unexpected:
            raise RuntimeError('unexpected non-scroll input tools: ' + ', '.join(unexpected))
        print('PASS: slow re-observed scroll down, up, right and left verified in title and pixels',
              flush=True)
        print(f'pixel shifts down={down_shift[:2]} up={up_shift[:2]} '
              f'right={right_shift[:2]} left={left_shift[:2]}', flush=True)
        print('PASS: reused, missing and expired observation credentials refused', flush=True)
        print(f'synthetic decision_ms={client.model_ms}', flush=True)


def main():
    signal.alarm(ALARM_SECONDS)
    pid = int(os.environ['OCU_COMPOSITOR_PID'])
    runtime = Path(os.environ['XDG_RUNTIME_DIR'])
    path = runtime / 'labwc' / f'views-{pid}.json'

    def snapshot():
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or data.get('pid') != pid:
            raise RuntimeError('compositor changed')
        return data

    rpc('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
                       'clientInfo': {'name': 'k3-scroll-host', 'version': '1'}})
    print('{"jsonrpc":"2.0","method":"notifications/initialized"}', file=wire, flush=True)
    listed = rpc('tools/list', {}).get('tools')
    tools = {item['name']: item for item in listed
             if isinstance(item, dict) and isinstance(item.get('name'), str)} if isinstance(listed, list) else {}
    if not set(ALLOWED_TOOLS) <= set(tools):
        raise RuntimeError('controlled scroll tools unavailable')
    schema = tools['scroll'].get('inputSchema')
    properties = schema.get('properties') if isinstance(schema, dict) else None
    needed = {'app', 'observation_id', 'x', 'y', 'direction', 'steps'}
    if not isinstance(properties, dict) or not needed <= set(properties):
        raise RuntimeError('unexpected scroll tool schema')
    print('MCP ready', flush=True)
    time.sleep(7)
    scroll_smoke(pid, snapshot, call)
    print('PASS: scroll client completed', flush=True)


if __name__ == '__main__':
    with Path(__file__).with_name('result.log').open('x') as log, contextlib.redirect_stdout(log):
        try:
            main()
        except Exception as error:
            print('FAIL:', type(error).__name__, str(error)[:240] if isinstance(error, RuntimeError) else '')
            raise SystemExit(1)
