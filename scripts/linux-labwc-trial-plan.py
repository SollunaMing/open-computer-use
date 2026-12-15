#!/usr/bin/env python3
"""Prepare one reproducible K3 trial; never start SDDM or alter the selector."""

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat


ROOT = Path(__file__).resolve().parents[1]
TASKS = ('sort', 'profit', 'totals', 'invoice', 'export', 'rename', 'copies', 'photos', 'folder', 'bookmark')
RELEASE = 'k3-rv64-native-bookmark-page-4d2398a8'
PROBE = 'linux-labwc-sddm-probe.py'
RUNNER_DIGESTS = {
    'k3_offline.py': 'f92fec21f6e23961b7e8ddaee4bd4e07bf79716f34f0f2b67e3284a741d89aa2',
    'k3_calc.py': 'ecd183950a159ae78f53a56e9eef8936fffbb2aa05e3c5c28f32ecb9a6dc6f9a',
}
ENV = {
    'WLR_BACKENDS': 'headless', 'WLR_HEADLESS_OUTPUTS': '1', 'WLR_RENDERER': 'pixman',
    'LIBGL_ALWAYS_SOFTWARE': '1', 'QT_QPA_PLATFORM': 'wayland', 'XDG_CURRENT_DESKTOP': 'LXQt:labwc:wlroots',
    'XDG_SESSION_DESKTOP': 'LXQt', 'GSETTINGS_BACKEND': 'memory',
}
UNSET = ('DISPLAY', 'WAYLAND_DISPLAY', 'WAYLAND_SOCKET', 'AT_SPI_BUS_ADDRESS', 'LABWC_COMPUTER_USE_VIEWS_PATH')
COMMON = ('--pcmanfm-copy', '--headless-keyboard-fixture', '--compositor-audit')
EXPORT = ('open-format-keyboard', 'observe-popup', 'save-as', 'select-popup', 'inspect-target',
          'focus-filename', 'enter-target', 'submit-once', 'close-saved', 'preview')


def private_ip(value):
    addr = ipaddress.IPv4Address(value)
    if not addr.is_private or addr.is_unspecified or addr.is_multicast or addr.is_loopback or addr.is_reserved:
        raise ValueError('relay must use a private IPv4 interface reachable from the test board')
    return str(addr)


def clean_path(value):
    if not isinstance(value, Path) or not value.is_absolute() or '..' in value.parts:
        raise ValueError('expected an absolute path without parent traversal')
    if re.fullmatch(r'/[A-Za-z0-9_./-]+', str(value)) is None:
        raise ValueError('trial paths must use the supported ASCII filename set')
    return str(value)


def plan(task, slot, *, payload, result, state, config, ocr, calc_libs, host, peer, port, release=RELEASE):
    if task not in TASKS or type(slot) is not int or slot not in (1, 2, 3):
        raise ValueError('expected a declared task and slot 1, 2 or 3')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', release) or release == 'none':
        raise ValueError('invalid release name')
    host, peer = private_ip(host), private_ip(peer)
    if host == peer or type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('invalid relay endpoints')
    payload, result, state, config, ocr, calc_libs = map(clean_path, (payload, result, state, config, ocr, calc_libs))
    if result in (payload, state, config, ocr, calc_libs) or result.startswith(payload + '/'):
        raise ValueError('use an independent directory for trial results')
    runner = payload + '/k3_offline.py'
    argv = ['--root', state, '--config-dir', config, '--expect-release', release,
            '--result', result + '/ready.json', *COMMON]

    def relay(prefix):
        base = f'--{prefix}-relay' if prefix else '--relay'
        return [base + '-host', host, base + '-port', str(port)]

    if task == 'copies':
        argv += ['--copies-runner', runner, '--copies-trial', str(slot), '--ocr-root', ocr, *relay('')]
    elif task in ('rename', 'photos'):
        argv += [f'--{task}-runner', runner, f'--{task}-trial', str(slot), f'--{task}-ocr-root', ocr, *relay(task)]
        if task == 'rename':
            argv += ['--rename-inspect-field', '--rename-probe-character', '--rename-commit-probe']
        else:
            argv += ['--photos-model', 'qwen3:4b']
    elif task in ('folder', 'bookmark'):
        editor = 'add_folder' if task == 'folder' else 'add_bookmark'
        create = '--bookmark-create-folder' if task == 'folder' else '--bookmark-create-page'
        argv += ['--bookmark-runner', runner, '--bookmark-trial', str(slot), '--bookmark-manager-add',
                 '--bookmark-manager-editor', editor, '--bookmark-editor-ocr-root', ocr, create, *relay('bookmark')]
    else:
        argv += ['--calc-smoke', '--calc-score-libs', calc_libs]
        if task in ('invoice', 'export'):
            prefix = f'--calc-{task}'
            argv += [prefix + '-runner', runner, prefix + '-trial', str(slot), prefix + '-ocr-root', ocr,
                     *relay('calc-export' if task == 'export' else 'invoice')]
            if task == 'export':
                argv += ['--calc-export-' + flag for flag in EXPORT]
        else:
            ocr_flag = '--profit-ocr-root' if task == 'profit' else f'--calc-{task}-ocr-root'
            argv += ['--calc-profit-runner', runner, '--calc-profit-trial', str(slot),
                     ocr_flag, ocr, *relay(task)]
            if task == 'totals':
                argv += ['--calc-totals-shortcut', '--calc-totals-inspect-dialog', '--calc-totals-confirm-dialog']
            elif task == 'sort':
                argv += ['--calc-sort-diagnostic']

    env = dict(ENV, XDG_CONFIG_HOME=config, XDG_CONFIG_DIRS=config)
    launcher = ['/usr/bin/env', *(a for name in UNSET for a in ('-u', name)),
                *(f'{k}={v}' for k, v in env.items()), '/usr/bin/dbus-run-session', '--',
                '/usr/bin/python3', '-I', '-B', payload + '/' + PROBE, *argv]
    model = 'qwen3:4b' if task == 'photos' else 'qwen2.5:0.5b'
    return {'task': task, 'trial': slot, 'candidate': release, 'environment': env,
            'result_directory': result, 'probe_args': argv, 'launch_argv': launcher,
            'relay_args': ['--task', 'bookmark' if task == 'folder' else task,
                           '--model', model, '--host', host, '--peer', peer, '--port', str(port),
                           '--requests', '3' if task == 'photos' else '1', '--seconds', '480']}


def read_file(path):
    if path.resolve(strict=True) != path:
        raise ValueError(f'symlinked trial source: {path.name}')
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= 1024 * 1024:
            raise ValueError(f'invalid trial source: {path.name}')
        blob = f.read(1024 * 1024 + 1)
    if len(blob) != st.st_size:
        raise ValueError(f'trial source changed: {path.name}')
    return blob


def prepare(path, description, world):
    if path.parent.resolve(strict=True) != path.parent or os.path.lexists(path):
        raise ValueError('payload directory must be new and have a canonical parent')
    if os.path.lexists(description['result_directory']):
        raise ValueError('result directory already exists; use a new trial ID')
    files = {}
    for base, names in (
        (ROOT / 'scripts', ('linux-labwc-sddm-probe.py', 'linux-labwc-session.py', 'linux-labwc-select-release.py',
                             'labwc_mcp_client.py', 'labwc_local_choice.py', 'k3_compositor_audit.py')),
        (ROOT / 'scripts/tests', ('linux-labwc-mcp-smoke.py', 'k3-copies-relay.py',
                                  *(f'labwc_{n}_fixture.py' for n in ('bookmark', 'calc', 'choice', 'copies', 'export',
                                                                    'files', 'invoice', 'photos', 'rename', 'totals')),
                                  *(f'labwc_{n}_policy.py' for n in ('bookmark', 'export', 'invoice', 'photos', 'profit',
                                                                   'rename', 'sort', 'totals', 'unicode')))),
    ):
        for name in names:
            files[name] = read_file(base / name)
    for name, expected in RUNNER_DIGESTS.items():
        blob = read_file(world / 'scripts/python' / name)
        if hashlib.sha256(blob).hexdigest() != expected:
            raise ValueError(f'frozen scorer digest mismatch: {name}')
        files[name] = blob
    # The SDDM session itself receives only the previously rendered argv. No
    # command construction uses the model response or the result directory contents.
    launch = '#!/bin/sh\nset -eu\numask 077\nexec ' + shlex.join(description['launch_argv']) + '\n'
    files['launch.sh'] = launch.encode()
    description['payload_sha256'] = {name: hashlib.sha256(blob).hexdigest() for name, blob in files.items()}
    files['trial-plan.json'] = (json.dumps(description, sort_keys=True, indent=2) + '\n').encode()
    path.mkdir(mode=0o755)
    for name, blob in files.items():
        dest = path / name
        with dest.open('xb') as f:
            f.write(blob)
        dest.chmod(0o755 if name == 'launch.sh' else 0o644)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('task', choices=TASKS)
    cli.add_argument('slot', type=int, choices=(1, 2, 3))
    for path in ('payload', 'result', 'state', 'config', 'ocr', 'calc-libs'):
        cli.add_argument('--' + path, type=Path, required=True)
    for end in ('host', 'peer'):
        cli.add_argument('--' + end, required=True)
    cli.add_argument('--port', type=int, required=True)
    cli.add_argument('--release', default=RELEASE)
    cli.add_argument('--world', type=Path, default=ROOT / 'OSWorld-V2')
    cli.add_argument('--prepare', action='store_true', help='create the new payload directory; default only prints the plan')
    args = vars(cli.parse_args())
    copy = args.pop('prepare')
    world = args.pop('world')
    try:
        description = plan(**args)
        if copy:
            prepare(args['payload'], description, world.resolve(strict=True))
    except (OSError, ValueError) as exc:
        cli.error(str(exc))
    print(json.dumps(description, indent=2))


if __name__ == '__main__':
    main()
