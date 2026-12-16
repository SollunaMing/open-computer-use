#!/usr/bin/python3 -I
"""Isolated two-window HTML5 text/plain drop test. No screenshot leaves memory."""

import contextlib
import io
import json
import runpy
import secrets
import signal
import sys
import time
from pathlib import Path

from PIL import Image

sys.path.insert(0, '/usr/lib/k3-ocu')
from labwc_mcp_client import NewDecisionRequired, drag_between

doc = Path('/usr/share/doc/k3-ocu-lxqt')
api = runpy.run_path(str(doc / 'window-client.py'))
start = api['start']
Window = api['Window']
host = api['host']

SECRET = 'K3-' + secrets.token_hex(8)
TARGET_TITLE = 'K3 drop target received ' + SECRET
BLUE = (44, 74, 122)
GREEN = (31, 138, 76)
ORANGE = (217, 130, 43)


def page_source():
    return ('<style>html,body{margin:0;height:100%;overflow:hidden;background:#d9822b}'
            '#drag{position:fixed;inset:0;background:#d9822b;user-select:none}</style>'
            '<div id="drag" draggable="true"></div><script>'
            'const SECRET = ' + json.dumps(SECRET) + ';'
            'document.getElementById("drag").addEventListener("dragstart", function (e) {'
            'e.dataTransfer.clearData();'
            'e.dataTransfer.setData("text/plain", SECRET);'
            'e.dataTransfer.effectAllowed = "copy";});</script>')


def page_target():
    return ('<style>html,body{margin:0;height:100%;overflow:hidden;background:#2c4a7a}</style>'
            '<script>const EXPECTED = ' + json.dumps(SECRET) + ';'
            'function allow(e) {e.preventDefault(); if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";}'
            'window.addEventListener("dragenter", allow);'
            'window.addEventListener("dragover", allow);'
            'window.addEventListener("drop", function (e) {'
            'e.preventDefault();'
            'const value = e.dataTransfer ? e.dataTransfer.getData("text/plain") : "";'
            'if (value === EXPECTED) {'
            'document.body.style.backgroundColor = "#1f8a4c";'
            'document.title = "K3 drop target received " + value;'
            '} else {'
            'document.body.style.backgroundColor = "#a02020";'
            'document.title = "K3 drop target mismatch";'
            '}});</script>')


def title(window):
    return window.current()['title'].split(' - ', 1)[0]


def dominant(png, color):
    with Image.open(io.BytesIO(png)) as image:
        rgb = image.convert('RGB')
        colors = rgb.getcolors(maxcolors=rgb.width * rgb.height) or []
        count = {tuple(value): number for number, value in colors}.get(color, 0)
        return count >= max(500, rgb.width * rgb.height // 5)


def observe(window):
    for _ in range(5):
        try:
            return window.client.observe()
        except NewDecisionRequired:
            time.sleep(0.1)
    raise RuntimeError('window observation unavailable')


def decide(source_png, target_png):
    time.sleep(2.1)
    with Image.open(io.BytesIO(source_png)) as source, Image.open(io.BytesIO(target_png)) as target:
        return source.width // 2, source.height // 2, target.width // 2, target.height // 2


def main():
    start({'observe_window', 'reobserve_window', 'place_window', 'prepare_drop', 'drag_between'})
    with contextlib.ExitStack() as stack:
        target = Window(stack, 'K3 drop target', page_target())
        target.place(590, 120, 480, 360)
        source = Window(stack, 'K3 drag source', page_source())
        source.place(64, 120, 480, 360)
        if not source.current()['activated'] or target.current()['activated']:
            raise RuntimeError('drag source is not the focused window')
        if (title(target) != 'K3 drop target' or not dominant(observe(target), BLUE)
                or title(source) != 'K3 drag source' or not dominant(observe(source), ORANGE)):
            raise RuntimeError('fixture pages are not in their initial state')
        result = drag_between(source.client, target.client, decide)
        if result != 'queued':
            raise RuntimeError('unexpected drag acknowledgement')
        deadline = time.monotonic() + 10
        confirmed = False
        while time.monotonic() < deadline:
            current = title(target)
            if current == 'K3 drop target mismatch':
                raise RuntimeError('target rejected the dropped value')
            if current == TARGET_TITLE:
                try:
                    image = target.client.observe()
                except NewDecisionRequired:
                    image = None
                if image is not None and dominant(image, GREEN):
                    confirmed = True
                    break
            time.sleep(0.1)
        if not confirmed:
            raise RuntimeError('target did not confirm the random drop by title and color')
        if (source.current()['content'] != source.box
                or target.current()['content'] != target.box):
            raise RuntimeError('window geometry changed during the drop')
        print('PASS: focused source and placed target used text/plain copy only', flush=True)
        print('PASS: target title and color confirmed the random dropped value', flush=True)
        print('PASS: drop client completed', flush=True)


if __name__ == '__main__':
    signal.alarm(120)
    with Path(__file__).with_name('result.log').open('x') as log, contextlib.redirect_stdout(log):
        try:
            main()
        except Exception as error:
            print('FAIL:', type(error).__name__, str(error)[:150] if type(error) is RuntimeError else '')
            raise SystemExit(1)
