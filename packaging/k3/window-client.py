#!/usr/bin/python3 -I
"""Isolated two-window test. No screenshot leaves memory."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time

from PIL import Image

sys.path.insert(0, '/usr/lib/k3-ocu')
from labwc_mcp_client import ControlledWindow, NewDecisionRequired

doc = Path('/usr/share/doc/k3-ocu-lxqt')
api = runpy.run_path(str(doc / 'text-client.py'))
host = api['load_host']()
wire = sys.stdout
instance = int(os.environ['OCU_COMPOSITOR_PID'])
path = Path(os.environ['XDG_RUNTIME_DIR']) / 'labwc' / f'views-{instance}.json'


def snapshot():
    data = json.loads(path.read_bytes())
    if data['pid'] != instance:
        raise RuntimeError('compositor changed')
    return data


def start(tools):
    rpc = host['rpc']
    rpc('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
                       'clientInfo': {'name': 'k3-window-host', 'version': '1'}})
    print('{"jsonrpc":"2.0","method":"notifications/initialized"}', file=wire, flush=True)
    if not tools <= {t['name'] for t in rpc('tools/list', {})['tools']}:
        raise RuntimeError('required window tools missing')
    print('MCP ready', flush=True)
    time.sleep(7)


class Window:
    def __init__(self, stack, title, html):
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-win-')))
        page = root / 'index.html'
        page.write_text('<meta charset="utf-8"><title>' + title + '</title>' + html, encoding='utf-8')
        self.proc = subprocess.Popen(['/usr/bin/chromium', '--ozone-platform=wayland', '--disable-gpu',
            '--no-first-run', '--no-default-browser-check', '--disable-background-networking',
            '--disable-sync', '--disable-extensions', '--disable-component-update', '--password-store=basic',
            '--force-renderer-accessibility', '--host-resolver-rules=MAP * ~NOTFOUND', '--window-size=560,400',
            '--user-data-dir=' + str(root / 'profile'), '--app=' + page.as_uri()],
            env=api['private_env'](root), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        self.bind(stack, title)

    def bind(self, stack, title):
        stack.callback(self.stop)
        self.pid = self.proc.pid
        self.title = title
        _, self.view, self.box = api['wait_window'](snapshot, self.proc,
            lambda value: value and value.startswith(title), title)
        self.client = ControlledWindow(host['call'], self.pid, compositor_pid=instance, view_id=self.view)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)

    def current(self):
        views = api['visible_views'](snapshot(), self.pid)
        if (self.proc.poll() is not None or len(views) != 1 or not api['valid_view'](views[0])
                or views[0]['id'] != self.view or not views[0]['title'].startswith(self.title)):
            raise RuntimeError('fixture identity changed')
        return views[0]

    def place(self, x, y, width, height):
        expected = dict(x=x, y=y, width=width, height=height)
        def decide(png):
            if self.current()['content'] != self.box:
                raise RuntimeError('starting geometry changed')
            time.sleep(2.1)
            return dict(tool='place_window', **expected)
        for attempt in range(4):
            try:
                self.client.step(decide)
                break
            except NewDecisionRequired:
                if attempt == 3:
                    raise
                time.sleep(.25)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            view = self.current()
            if view['content'] == expected and view.get('activated') is True:
                try:
                    with Image.open(io.BytesIO(self.client.observe())) as image:
                        if image.size == (width, height) and self.current()['content'] == expected:
                            self.box = expected
                            print('PASS: geometry and image', x, y, width, height, flush=True)
                            return
                except NewDecisionRequired:
                    pass
            time.sleep(.12)
        raise RuntimeError('requested window bounds not confirmed')


def main():
    start({'observe_window', 'reobserve_window', 'place_window', 'scroll'})
    with contextlib.ExitStack() as stack:
        a = Window(stack, 'K3 sample A', '<body style="background:#4477aa;height:2000px">')
        a.place(64, 120, 480, 360)
        b = Window(stack, 'K3 sample B', '<body style="background:#aa7744">')
        b.place(590, 120, 480, 360)
        if a.current()['activated'] or not b.current()['activated']:
            raise RuntimeError('unexpected keyboard focus')
        for tool, args in [('place_window', dict(x=80, y=140, width=500, height=340)),
                           ('scroll', dict(x=100, y=160, direction='down', steps=1))]:
            token = a.client._capture()[0]
            result = host['call'](tool, app=str(a.pid), observation_id=token, **args)
            if result.get('isError') is not True or a.current()['content'] != a.box or not b.current()['activated']:
                raise RuntimeError('inactive window not protected')
            print('PASS: inactive window refused', tool, flush=True)
        b.place(600, 140, 460, 320)
        if a.current()['content'] != a.box:
            raise RuntimeError('unrelated window moved')
        print('PASS: window client completed', flush=True)


if __name__ == '__main__':
    signal.alarm(90)
    with Path(__file__).with_name('result.log').open('x') as log, contextlib.redirect_stdout(log):
        try:
            main()
        except Exception as error:
            print('FAIL:', type(error).__name__, str(error)[:150] if type(error) is RuntimeError else '')
            raise SystemExit(1)
