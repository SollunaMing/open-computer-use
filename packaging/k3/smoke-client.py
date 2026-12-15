#!/usr/bin/python3 -I
"""Opt-in test host for an isolated account, never a default autostart."""
import contextlib
import json
import os
from pathlib import Path
import runpy
import signal
import sys
import tempfile
import time

sys.path.insert(0, '/usr/lib/k3-ocu')
wire = sys.stdout
sequence = 0


def rpc(method, params):
    global sequence
    sequence += 1
    print(json.dumps(dict(jsonrpc='2.0', id=sequence, method=method, params=params)), file=wire, flush=True)
    msg = json.loads(sys.stdin.buffer.readline(96 * 1024 * 1024))
    if msg.get('id') != sequence or 'result' not in msg:
        raise RuntimeError('invalid reply')
    return msg['result']


def call(name, **arguments):
    return rpc('tools/call', {'name': name, 'arguments': arguments})


def main():
    signal.alarm(65)
    pid = int(os.environ['OCU_COMPOSITOR_PID'])
    path = Path(os.environ['XDG_RUNTIME_DIR']) / 'labwc' / f'views-{pid}.json'

    def snapshot():
        data = json.loads(path.read_bytes())
        if data['pid'] != pid:
            raise RuntimeError('compositor changed')
        return data

    rpc('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {},
                       'clientInfo': {'name': 'k3-lxqt-smoke', 'version': '1'}})
    print('{"jsonrpc":"2.0","method":"notifications/initialized"}', file=wire, flush=True)
    tools = {item['name'] for item in rpc('tools/list', {})['tools']}
    if not {'observe_window', 'reobserve_window', 'click'} <= tools:
        raise RuntimeError('controlled tools unavailable')
    print('MCP ready', flush=True)
    fixture = runpy.run_path(str(Path(__file__).with_name('linux-labwc-mcp-smoke.py')))
    time.sleep(7)
    with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-lxqt-') as work:
        fixture['browser_smoke']('/usr/bin/chromium', Path(work), os.environ.copy(), call, snapshot)
    print('PASS: session client completed', flush=True)


if __name__ == '__main__':
    with Path(__file__).with_name('result.log').open('x') as log, contextlib.redirect_stdout(log):
        try:
            main()
        except Exception as error:
            print('FAIL:', type(error).__name__, str(error)[:160] if isinstance(error, RuntimeError) else '')
            raise SystemExit(1)
