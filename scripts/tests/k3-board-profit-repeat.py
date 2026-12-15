#!/usr/bin/env python3
"""Run or verify a frozen profit repeat on the designated K3 test board."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import subprocess as sp
import time


BASE = Path('/var/lib/k3-ocu-trial')
SANDBOX = Path('/var/lib/k3-ocu-sandbox')
STATE = SANDBOX / 'state'
TEMPLATE = Path('/run/k3-ocu-profit-model-61')
DROP = Path('/run/systemd/system/sddm.service.d/95-k3-ocu-trial.conf')
ARCHIVE = BASE / 'original-session/original.tar'
GUARD = BASE / 'recovery-rehearsal-23/rollback.py'
RUNNER = SANDBOX / 'tools/public-copies-33/k3_offline.py'
LIBS = SANDBOX / 'tools/calc-score-55/sysroot/usr/lib/python3/dist-packages'
SELECTOR = SANDBOX / 'tools/linux-labwc-select-release.py'
OLD, NEW = 'k3-rv64-e007ab0d-4520a4f8', 'k3-rv64-native-2e1bd9d9-2f2388ee'
PAIRS = {
    OLD: ('e007ab0d7f2b70aa980c7afa416275cdac5228ef57745f6e39bee2060aefc522',
          '4520a4f816a4168061423421cec0efc1d818aeb954072c4f7b53cfc85a961131'),
    NEW: ('2e1bd9d9234364f32aab74842a125afb7454f2990ea2af11f4378062fa42f3cb',
          '2f2388eea5b780033e914008087ffd8d512863d396ffe1e981e5260c24c02faf'),
}
PINS = {
    'labwc_profit_policy.py': '7b850f980b8a72148344bcda63293a70eb15254af3349c66d9dfaed68c07dfbb',
    'linux-labwc-sddm-probe.py': '9d385d31df4df643a0ace434d2537204d03b8dc92d3fc809d2a340852ac6b555',
    'labwc_calc_fixture.py': '89e5c1e8eb32c4e11746df25fad16f40714857f9cfd0b2e869087f3a45718ed8',
    'k3-copies-relay.py': '1a48b00259330255c8ad6666f5697c652141f66c278e13d9c4ccd355c770da62',
    'labwc_copies_fixture.py': 'c8d3b2f71ef3ea59c5bbf9a92e4a6aaf365c3e80047d33b9c2462d95e79be3d2',
    'labwc_local_choice.py': '5353323b3ec24787f23d3b2a97d06f46ec9df85a35b6b9727d0f7695b9b2d822',
    'labwc_bookmark_fixture.py': 'ddb6108c6c53de1a81c9102d4d62ef62cb3c86f3ea4020cc276ced8863120f36',
    'linux-labwc-session.py': '7440f0af11dfc47aa363ae9f5152cd43b853485335b16a2e253d7e8f45a3348d',
    'linux-labwc-mcp-smoke.py': '5d2c7fff408d7868294505f13dc3e5e0786c70674a495bc5d64b570fe381e17f',
    'labwc_files_fixture.py': 'a9ef51d4a87a64678c0c80a3b563ea9dae07c49a1e62f93a2bca1868383c1e3b',
    'labwc_mcp_client.py': '8ff2e608f372c9cf003209fc25a558287efb4ac49d8bc0c7a6f7ce43a3611561',
    'k3_compositor_audit.py': '024d48954036e2ce358d3841041041173515bc5c83754a58a12eff1e29adc827',
}
UNDO = '''removed=0
if test -e "$1" || test -L "$1"; then
 /usr/bin/python3 -I -B "$2" --directory "$3" --sha256 "$4"
 removed=1
 /usr/bin/systemctl daemon-reload
 /usr/bin/systemctl restart --no-block sddm.service
fi
shift 4
if test "$(readlink "$1")" = "releases/$2"; then shift 2; "$@"; fi
if test "$removed" = 0; then exit 0; fi
for tick in $(seq 1 30); do
 sid=$(loginctl show-seat seat0 -p ActiveSession --value)
 if test -n "$sid" && test "$(loginctl show-session "$sid" -p Name --value)" = initer; then
  if loginctl show-user 994 -p State >/dev/null 2>&1; then loginctl terminate-user 994; fi
  exit 0
 fi
 sleep 1
done
exit 1
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pin(path, expected):
    data = path.read_bytes()
    if sha(data) != expected:
        raise RuntimeError(f'digest mismatch: {path}')
    return data


def val(*args):
    return sp.check_output(args, text=True, timeout=8).strip()


def act(*args):
    sp.run(args, check=True, timeout=15)


def put(path, data, mode=0o644):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode), 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def selector(before, after):
    lab, ocu = PAIRS[after]
    return ['/usr/sbin/runuser', '-u', 'k3ocutest', '--', '/usr/bin/python3', '-I', '-B', str(SELECTOR),
            '--root', str(STATE), '--expect', before, '--release', after, '--labwc-sha256', lab, '--ocu-sha256', ocu]


def baseline():
    if os.path.lexists(DROP) or os.readlink(STATE / 'current') != f'releases/{OLD}':
        return False
    sid = val('loginctl', 'show-seat', 'seat0', '-p', 'ActiveSession', '--value')
    if not sid:
        return False
    login = sp.run(['loginctl', 'show-session', sid, '-p', 'Name', '-p', 'Active'],
                   capture_output=True, text=True, timeout=5)
    if login.returncode or not {'Name=initer', 'Active=yes'} <= set(login.stdout.splitlines()):
        return False
    rows = sp.run(['ps', '-u', '994', '-o', 'state='], capture_output=True, text=True, timeout=5)
    return (rows.returncode in (0, 1) and all(x.startswith('Z') for x in rows.stdout.split())
            and not val('systemctl', 'show', 'sddm.service', '-p', 'DropInPaths', '--value'))


def verify_baseline():
    assert baseline(), 'original login or process cleanup is not verified'
    act('tar', '-df', str(ARCHIVE), '-C', '/')
    act('systemctl', 'is-active', '--quiet', 'ssh.socket', 'NetworkManager.service', 'sddm.service')


def paths(trial):
    return Path(f'/run/k3-ocu-profit-repeat-{trial}'), STATE / f'profit-model-repeat-{trial}'


def start(trial, port):
    verify_baseline()
    root, result = paths(trial)
    assert not any(os.path.lexists(p) for p in (root, result, DROP))
    blobs = {name: pin(TEMPLATE / name, digest) for name, digest in PINS.items()}
    ini = (TEMPLATE / 'sddm.conf').read_text()
    entry = (TEMPLATE / 'sessions/k3-ocu-trial.desktop').read_text()
    previous = str(STATE / 'profit-model-61')
    assert f'SessionDir={TEMPLATE}/sessions' in ini and str(TEMPLATE) in entry and previous in entry
    assert NEW in entry and 'GSETTINGS_BACKEND=memory' in entry
    assert entry.count(' --calc-profit-trial 1 ') == entry.count(' --profit-relay-port 47744 ') == 1
    entry = (entry.replace(str(TEMPLATE), str(root)).replace(previous, str(result))
             .replace(' --calc-profit-trial 1 ', f' --calc-profit-trial {trial} ')
             .replace(' --profit-relay-port 47744 ', f' --profit-relay-port {port} '))
    os.umask(0o022)
    root.mkdir()
    (root / 'sessions').mkdir()
    result.mkdir(mode=0o700)
    os.chown(result, 994, int(val('id', '-g', 'k3ocutest')))
    for name, content in blobs.items():
        put(root / name, content)
    put(root / 'sddm.conf', ini.replace(str(TEMPLATE), str(root)).encode(), 0o600)
    put(root / 'sessions/k3-ocu-trial.desktop', entry.encode())
    body = f'[Service]\nBindReadOnlyPaths={root}/sddm.conf:/etc/sddm.conf\n'.encode()
    unit = f'k3-ocu-live-rollback-profit-repeat-{trial}'
    act('systemd-run', '--quiet', '--on-active=93s', '--timer-property=AccuracySec=100ms', '--unit='+unit,
        '/bin/sh', '-eu', '-c', UNDO, 'sh', str(DROP), str(GUARD), str(DROP.parent), sha(body),
        str(STATE / 'current'), NEW, *selector(NEW, OLD))
    assert val('systemctl', 'is-active', unit+'.timer') == 'active'
    act(*selector(OLD, NEW))
    put(DROP, body)
    act('systemctl', 'daemon-reload')
    act('systemctl', 'restart', '--no-block', 'sddm.service')
    print(f'Profit trial {trial} started; independent rollback armed', flush=True)


def load(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        assert stat.S_ISREG(info.st_mode) and info.st_uid == 994 and info.st_nlink == 1 and 0 < info.st_size <= 32768
        return json.loads(stream.read(32769))


def collect(trial):
    _, result = paths(trial)
    deadline = time.monotonic() + 103
    report = None
    while time.monotonic() < deadline:
        if report is None:
            try:
                report = load(result / 'copy.json')
            except (FileNotFoundError, json.JSONDecodeError):
                pass
            if report is not None:
                print('Trial:', json.dumps({k: v for k, v in report.items() if k != 'public_profit'}), flush=True)
        if baseline():
            break
        time.sleep(1)
    verify_baseline()
    print('PASS original login, selector, original files and no live trial processes', flush=True)
    assert report is not None, 'no completed trial'
    ready = load(result / 'ready.json')
    assert ready['uid'] == 994 and ready['keyboard_delegated'] is True and ready['release'] == NEW
    work = Path(report['workspace_root'])
    info = work.stat()
    assert work.parent == Path('/var/tmp') and work.name.startswith('k3-calc-diagnostic-')
    assert work.resolve(strict=True) == work and stat.S_ISDIR(info.st_mode) and info.st_uid == 994
    assert stat.S_IMODE(info.st_mode) == 0o700
    cmd = ['runuser', '-u', 'k3ocutest', '--', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin',
           f'HOME={work}/home', f'TMPDIR={work}', 'LANG=C.UTF-8', 'OPENPYXL_LXML=False',
           f'PYTHONPATH={LIBS}', '/usr/bin/python3', '-s', '-B', str(RUNNER), 'score', 'profit',
           str(trial), str(work / f'profit-{trial}')]
    checked = sp.run(cmd, capture_output=True, text=True, timeout=14)
    score = json.loads(checked.stdout)
    assert checked.returncode in (0, 1) and score['passed'] is (checked.returncode == 0)
    print('Independent frozen score:', json.dumps(score), flush=True)
    if not report.get('file_check_passed'):
        return False
    assert score == report['public_profit']['file_score'] == {'passed': True, 'reason': ''}
    assert report['public_profit']['trial'] == trial and report['profit_model'] == 'qwen2.5:0.5b'
    assert report['profit_inference_ms'] and report['profit_plan'] and report['calc_phase'] == 'complete_profit'
    audit, counts = report['audit'], report['operation_counts']
    assert audit['audit_complete'] and audit['registered_targets'] == 1
    assert audit['wrong_inputs'] == audit['unrelated_captures'] == 0
    assert audit['input_events'] == counts['press_key'] - report['confirmed_stale_refusals']
    assert audit['capture_events'] + audit['input_events'] + 2 == audit['last_sequence']
    ms = sorted(report['operation_ms'])
    assert len(ms) == sum(counts.values())
    print('PASS formal profit:', json.dumps({'trial': trial, 'model_ms': report['profit_inference_ms'],
          'mcp_p50': ms[math.ceil(.50*len(ms))-1], 'mcp_p95': ms[math.ceil(.95*len(ms))-1], 'mcp_max': ms[-1]}), flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('start', 'collect'))
    parser.add_argument('trial', type=int, choices=(2, 3))
    parser.add_argument('--relay-port', type=int, default=47745)
    parser.add_argument('--machine-id-sha256', required=True)
    parser.add_argument('--boot-id-sha256', required=True)
    args = parser.parse_args()
    assert os.geteuid() == 0 and os.uname().machine == 'riscv64' and val('id', '-u', 'k3ocutest') == '994'
    assert sha(Path('/etc/machine-id').read_bytes()) == args.machine_id_sha256
    assert sha(Path('/proc/sys/kernel/random/boot_id').read_bytes()) == args.boot_id_sha256
    for path in (TEMPLATE, TEMPLATE / 'sessions', DROP.parent):
        assert path.resolve(strict=True) == path and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022
    for path, digest in ((ARCHIVE, '207ff67bbd1328e0a819ef5bf4859a3d68a9e697020a6a20e16ff9fbdcac3a11'),
                         (GUARD, '8c87f11f7c3a301f0126e57feb9603fb7eecf398f36a1b9170c7a26ee463633f'),
                         (RUNNER, 'f92fec21f6e23961b7e8ddaee4bd4e07bf79716f34f0f2b67e3284a741d89aa2'),
                         (RUNNER.with_name('k3_calc.py'), 'ecd183950a159ae78f53a56e9eef8936fffbb2aa05e3c5c28f32ecb9a6dc6f9a')):
        pin(path, digest)
    for release, (lab, ocu) in PAIRS.items():
        pin(STATE / 'releases' / release / 'labwc', lab)
        pin(STATE / 'releases' / release / 'open-computer-use', ocu)
    assert 1024 <= args.relay_port <= 65535
    if args.mode == 'start':
        start(args.trial, args.relay_port)
        return 0
    return 0 if collect(args.trial) else 1


if __name__ == '__main__':
    raise SystemExit(main())
