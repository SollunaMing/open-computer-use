#!/usr/bin/env python3
"""Start one audited K3DEB1-1 rerun with an independent rollback timer."""

import argparse
import configparser
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess


HERE = Path(__file__).resolve().parent
TRIAL = runpy.run_path(str(HERE / 'linux-labwc-trial-plan.py'))
SANDBOX = Path('/var/lib/k3-ocu-sandbox')
STATE = SANDBOX / 'state'
CONFIG = SANDBOX / 'config'
ADMIN = Path('/var/lib/k3-ocu-trial')
ARCHIVE = ADMIN / 'original-session/original.tar'
TEMPLATE = ADMIN / 'boot-trial-177/sddm.conf'
RUNTIME = Path('/run/systemd/system')
DROP = RUNTIME / 'sddm.service.d/95-k3-ocu-trial.conf'
ARCHIVE_SHA = '207ff67bbd1328e0a819ef5bf4859a3d68a9e697020a6a20e16ff9fbdcac3a11'
OLD = 'k3-rv64-e007ab0d-4520a4f8'
NEW = TRIAL['RELEASE']
PAIRS = {
    OLD: ('e007ab0d7f2b70aa980c7afa416275cdac5228ef57745f6e39bee2060aefc522',
          '4520a4f816a4168061423421cec0efc1d818aeb954072c4f7b53cfc85a961131'),
    NEW: ('f69254599b652004eb17b6bfc263332b94c0c3ae2aee6127f301a05a17105b0b',
          '4d2398a80c9b062835fe1bf535bb59dbf667744a22501d4b1b7179dff5d56004'),
}
USER, UID = 'k3ocutest', 994
ROLLBACK = b'''#!/bin/sh
set -eu
if test -e "$1" || test -L "$1"; then
    /usr/bin/python3 -I -B "$2" --directory "$3" --sha256 "$4"
    /usr/bin/systemctl daemon-reload
    /usr/bin/systemctl restart --no-block sddm.service
fi
case "$(/usr/bin/readlink "$5")" in
    "releases/$6") shift 7; "$@" ;;
    "releases/$7") ;;
    *) exit 1 ;;
esac
for tick in $(/usr/bin/seq 1 30); do
    sid=$(/usr/bin/loginctl show-seat seat0 -p ActiveSession --value)
    if test -n "$sid" && test "$(/usr/bin/loginctl show-session "$sid" -p Name --value)" = initer; then
        if /usr/bin/loginctl show-user 994 -p State >/dev/null 2>&1; then
            /usr/bin/loginctl terminate-user 994
        fi
        exit 0
    fi
    /usr/bin/sleep 1
done
exit 1
'''


def cmd(*args, capture=False, timeout=12):
    p = subprocess.run(args, check=True, text=True, timeout=timeout, capture_output=capture)
    return p.stdout.strip() if capture else None


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def trusted(path, uid=0, directory=False):
    st = path.lstat()
    mode = stat.S_ISDIR if directory else stat.S_ISREG
    if path.resolve(strict=True) != path or not mode(st.st_mode) or st.st_uid != uid or st.st_mode & 0o022:
        raise ValueError(f'untrusted path: {path}')
    return st


def read(path, uid=0, *, size=1024 * 1024):
    st = trusted(path, uid)
    if st.st_nlink != 1 or not 0 < st.st_size <= size:
        raise ValueError(f'invalid rehearsal file size or link count: {path.name}')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        current = os.fstat(f.fileno())
        if (current.st_dev, current.st_ino, current.st_ctime_ns) != (st.st_dev, st.st_ino, st.st_ctime_ns):
            raise ValueError(f'rehearsal file changed: {path.name}')
        data = f.read(size + 1)
    if len(data) != st.st_size:
        raise ValueError(f'rehearsal file changed: {path.name}')
    return data


def create(path, blob, mode=0o644):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())


def check_target(expected_machine_sha256):
    if (not re.fullmatch(r'[0-9a-f]{64}', expected_machine_sha256)
            or os.geteuid() != 0 or os.uname().machine != 'riscv64'
            or sha(Path('/etc/machine-id').read_bytes()) != expected_machine_sha256
            or cmd('/usr/bin/id', '-u', USER, capture=True) != str(UID)):
        raise ValueError('this rehearsal is pinned to K3DEB1-1 and its dedicated test UID')


def check_baseline():
    if (os.path.lexists(DROP) or cmd('/usr/bin/systemctl', 'show', 'sddm.service', '-p', 'DropInPaths', '--value', capture=True)
            or os.readlink(STATE / 'current') != 'releases/' + OLD):
        raise ValueError('original SDDM configuration or selector not in place')
    sid = cmd('/usr/bin/loginctl', 'show-seat', 'seat0', '-p', 'ActiveSession', '--value', capture=True)
    if not sid or set(cmd('/usr/bin/loginctl', 'show-session', sid, '-p', 'Name', '-p', 'Type', '-p', 'Active', capture=True).splitlines()) != {
            'Name=initer', 'Type=wayland', 'Active=yes'}:
        raise ValueError('original Wayland session is not active')
    ps = subprocess.run(['/usr/bin/ps', '-u', str(UID), '-o', 'state='], text=True, capture_output=True, timeout=5)
    if ps.returncode not in (0, 1) or any(not p.startswith('Z') for p in ps.stdout.split()):
        raise ValueError('trial UID has running processes')
    if sha(read(ARCHIVE, size=32 * 1024 * 1024)) != ARCHIVE_SHA:
        raise ValueError('original desktop archive digest does not match')
    cmd('/usr/bin/tar', '-df', str(ARCHIVE), '-C', '/')
    cmd('/usr/bin/systemctl', 'is-active', '--quiet', 'ssh.socket', 'NetworkManager.service', 'sddm.service')


def locations(run_id):
    if re.fullmatch(r'k3-replay-[a-z0-9][a-z0-9-]{0,29}', run_id) is None:
        raise ValueError('run ID must start with k3-replay- and have a new lowercase suffix')
    return Path('/run') / run_id, STATE / run_id, run_id + '-rollback'


def config_for(template, sessions):
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.optionxform = str
    cfg.read_string(template)
    if set(cfg.sections()) - {'Theme', 'General', 'Wayland', 'Autologin', 'Users'} or cfg.defaults():
        raise ValueError('invalid standalone SDDM trial template')
    known = {
        'General': {'DisplayServer': 'wayland', 'GreeterEnvironment': 'QT_WAYLAND_SHELL_INTEGRATION=xdg-shell'},
        'Wayland': {'CompositorCommand': 'labwc'},
        'Autologin': {'Session': 'k3-ocu-trial.desktop', 'User': USER, 'Relogin': 'false'},
        'Users': {'HideUsers': 'initer'},
    }
    for name, keys in known.items():
        actual = dict(cfg[name])
        if name == 'Wayland':
            prior = actual.pop('SessionDir', '')
            TRIAL['clean_path'](Path(prior))
        if actual != keys:
            raise ValueError(f'unexpected SDDM trial section: {name}')
    if 'Theme' in cfg and (set(cfg['Theme']) != {'Current'} or not re.fullmatch(r'[a-zA-Z0-9_.-]+', cfg['Theme']['Current'])):
        raise ValueError('unexpected SDDM theme name')
    cfg['Wayland']['SessionDir'] = TRIAL['clean_path'](sessions)
    out = io.StringIO()
    cfg.write(out, space_around_delimiters=False)
    return out.getvalue().encode()


def selector_command(helper, expect, target):
    labwc, ocu = PAIRS[target]
    return ['/usr/sbin/runuser', '-u', USER, '--', '/usr/bin/python3', '-I', '-B', str(helper),
            '--root', str(STATE), '--expect', expect, '--release', target,
            '--labwc-sha256', labwc, '--ocu-sha256', ocu]


def start(args):
    runtime, out, unit = locations(args.run_id)
    check_baseline()
    for path in (runtime, out):
        if os.path.lexists(path):
            raise ValueError('run ID already used')
    for root, uid in ((ADMIN, 0), (SANDBOX, 0), (STATE, UID), (CONFIG, UID), (RUNTIME, 0)):
        trusted(root, uid, directory=True)
    if os.path.lexists(DROP.parent):
        trusted(DROP.parent, directory=True)
    for rel, digests in PAIRS.items():
        for name, expected in zip(('labwc', 'open-computer-use'), digests, strict=True):
            if sha(read(STATE / 'releases' / rel / name, UID, size=32 * 1024 * 1024)) != expected:
                raise ValueError(f'candidate binary digest mismatch: {rel}/{name}')
    payload = runtime / 'payload'
    plan = TRIAL['plan'](args.task, args.slot, payload=payload, result=out, state=STATE, config=CONFIG,
                         ocr=args.ocr, calc_libs=args.calc_libs, host=args.host, peer=args.peer, port=args.port)
    for dependency in (args.ocr, args.calc_libs):
        if not dependency.is_dir() or dependency.resolve(strict=True) != dependency:
            raise ValueError(f'unavailable or noncanonical dependency: {dependency}')
    config = config_for(read(TEMPLATE).decode(), runtime / 'sessions')
    guard = TRIAL['read_file'](HERE / 'linux-labwc-rollback-dropin.py')
    runtime.mkdir(mode=0o755)
    (runtime / 'sessions').mkdir(mode=0o755)
    TRIAL['prepare'](payload, plan, args.world.resolve(strict=True))
    out.mkdir(mode=0o700)
    os.chown(out, UID, int(cmd('/usr/bin/id', '-g', USER, capture=True)))
    create(runtime / 'sddm.conf', config, 0o600)
    create(runtime / 'sessions/k3-ocu-trial.desktop', (
        '[Desktop Entry]\nType=Application\nName=K3 isolated trial\nExec=/bin/sh ' + str(payload / 'launch.sh') + '\n').encode())
    create(runtime / 'restore.sh', ROLLBACK, 0o600)
    create(runtime / 'linux-labwc-rollback-dropin.py', guard, 0o644)
    if not os.path.lexists(DROP.parent):
        DROP.parent.mkdir(mode=0o755)
    trusted(DROP.parent, directory=True)
    body = f'[Service]\nBindReadOnlyPaths={runtime}/sddm.conf:/etc/sddm.conf\n'.encode()
    helper = payload / 'linux-labwc-select-release.py'
    cmd('/usr/bin/systemd-run', '--quiet', f'--on-active={args.seconds}s', '--timer-property=AccuracySec=100ms',
        '--unit=' + unit, '/bin/sh', '-eu', str(runtime / 'restore.sh'), str(DROP),
        str(runtime / 'linux-labwc-rollback-dropin.py'), str(DROP.parent), sha(body), str(STATE / 'current'),
        NEW, OLD, *selector_command(helper, NEW, OLD))
    cmd('/usr/bin/systemctl', 'is-active', '--quiet', unit + '.timer')
    cmd(*selector_command(helper, OLD, NEW))
    create(DROP, body)
    cmd('/usr/bin/systemctl', 'daemon-reload')
    cmd('/usr/bin/systemctl', 'restart', '--no-block', 'sddm.service')
    return {'run_id': args.run_id, 'result_directory': str(out), 'rollback_unit': unit,
            'automatic_rollback_after_seconds': args.seconds, 'relay_args': plan['relay_args']}


def collect(run_id):
    runtime, out, unit = locations(run_id)
    check_baseline()
    trusted(runtime, directory=True)
    plan = json.loads(read(runtime / 'payload/trial-plan.json', size=65536))
    result = json.loads(read(out / 'copy.json', UID, size=262144))
    ready = json.loads(read(out / 'ready.json', UID, size=65536))
    if (plan['result_directory'] != str(out) or ready.get('release') != NEW or ready.get('uid') != UID
            or ready.get('keyboard_delegated') is not True):
        raise ValueError('receipt does not belong to the intended rehearsal')
    log = cmd('/usr/bin/journalctl', '-b', '-u', unit + '.service', '-n', '30', '-o', 'json', '--no-pager', capture=True)
    items = (json.loads(line) for line in log.splitlines())
    if not any(e.get('_PID') == '1' and e.get('UNIT') == unit + '.service' and e.get('JOB_RESULT') == 'done'
               and e.get('JOB_TYPE') == 'start' for e in items):
        raise ValueError('no successful independent rollback job for this run ID')
    a = result.get('audit', {})
    inputs, captures = a.get('input_events'), a.get('capture_events')
    if (a.get('audit_complete') is not True or type(inputs) is not int or type(captures) is not int
            or a.get('last_sequence') != inputs + captures + 2 or a.get('wrong_inputs') != 0
            or a.get('unrelated_captures') != 0):
        raise ValueError('invalid or incomplete compositor audit; retain raw result as a failure')
    counts, durations = result.get('operation_counts', {}), result.get('operation_ms', [])
    if (not isinstance(counts, dict) or not isinstance(durations, list)
            or any(type(n) is not int or n < 0 for n in [*counts.values(), *durations])
            or sum(counts.values()) != len(durations)):
        raise ValueError('inconsistent operation timings')
    score = result.get('export_diagnostic_score') if plan['task'] == 'export' else None
    passed = score == {'passed': True, 'reason': ''} if plan['task'] == 'export' else result.get('file_check_passed') is True
    return {'run_id': run_id, 'task': plan['task'], 'trial': plan['trial'], 'release': NEW,
            'rollback_verified': True, 'mcp_only': True, 'audit': a,
            'passed': passed, 'reason': '' if passed else (result.get('reason') or (score or {}).get('reason') or 'fixture failed'),
            'operation_counts': counts, 'operation_ms': durations}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('action', choices=('start', 'collect'))
    cli.add_argument('--run-id', required=True)
    cli.add_argument('--machine-id-sha256', required=True, help='SHA-256 recorded separately for the authorized board')
    cli.add_argument('--task', choices=TRIAL['TASKS'])
    cli.add_argument('--slot', type=int, choices=(1, 2, 3))
    cli.add_argument('--ocr', type=Path)
    cli.add_argument('--calc-libs', type=Path)
    cli.add_argument('--world', type=Path, default=HERE.parent / 'OSWorld-V2')
    for key in ('host', 'peer'):
        cli.add_argument('--' + key)
    cli.add_argument('--port', type=int)
    cli.add_argument('--seconds', type=int, choices=range(75, 421), metavar='75..420', default=240)
    args = cli.parse_args()
    os.umask(0o022)
    try:
        check_target(args.machine_id_sha256)
        trusted(ADMIN, directory=True)
        lock = os.open(ADMIN / '.board-trial.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock, 'rb+') as fd:
            info = os.fstat(fd.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o077:
                raise ValueError('untrusted rehearsal lock')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.action == 'start' and not all((args.task, args.slot, args.ocr, args.calc_libs, args.host, args.peer, args.port)):
                raise ValueError('start requires a complete one-trial plan')
            response = start(args) if args.action == 'start' else collect(args.run_id)
    except (OSError, ValueError, KeyError, configparser.Error, subprocess.SubprocessError) as exc:
        cli.exit(1, f'Board trial refused or incomplete: {exc}\n')
    print(json.dumps(response, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
