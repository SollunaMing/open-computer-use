#!/usr/bin/env python3
"""Run the remaining frozen copies trials on the designated K3 test board."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import time


BASE = Path('/var/lib/k3-ocu-trial')
SANDBOX = Path('/var/lib/k3-ocu-sandbox')
STATE = SANDBOX / 'state'
TEMPLATE = Path('/run/k3-ocu-live-35')
DROP_DIR = Path('/run/systemd/system/sddm.service.d')
DROP = DROP_DIR / '95-k3-ocu-trial.conf'
ARCHIVE = BASE / 'original-session/original.tar'
GUARD = BASE / 'recovery-rehearsal-23/rollback.py'
RUNNER = SANDBOX / 'tools/public-copies-33/k3_offline.py'
SELECTOR = SANDBOX / 'tools/linux-labwc-select-release.py'
OLD = 'k3-rv64-e007ab0d-4520a4f8'
NEW = 'k3-rv64-audit-5ae30db2-4520a4f8'
LAB = {OLD: 'e007ab0d7f2b70aa980c7afa416275cdac5228ef57745f6e39bee2060aefc522',
       NEW: '5ae30db2695069833cad409b1b836cb997982a5c32d1ee5f83d4799fcc3ec610'}
OCU = '4520a4f816a4168061423421cec0efc1d818aeb954072c4f7b53cfc85a961131'
PINS = {
    'linux-labwc-sddm-probe.py': 'd9403bf7dffa321ad2bb05c3ccc2758390c052c1db7f6cf02dc28df5486283e9',
    'k3-copies-relay.py': 'c761d3a2ab1a8ae563210837fa45998fdb5680ddf3099ab5e4139364fce2d0c0',
    'labwc_copies_fixture.py': 'c8d3b2f71ef3ea59c5bbf9a92e4a6aaf365c3e80047d33b9c2462d95e79be3d2',
    'labwc_local_choice.py': 'b4537b80867124fee5b654a95cbbfe09f4e7ab67253baa0c492bec893da8d5de',
    'linux-labwc-session.py': '7440f0af11dfc47aa363ae9f5152cd43b853485335b16a2e253d7e8f45a3348d',
    'linux-labwc-mcp-smoke.py': '5d2c7fff408d7868294505f13dc3e5e0786c70674a495bc5d64b570fe381e17f',
    'labwc_files_fixture.py': 'a9ef51d4a87a64678c0c80a3b563ea9dae07c49a1e62f93a2bca1868383c1e3b',
    'labwc_mcp_client.py': '8ff2e608f372c9cf003209fc25a558287efb4ac49d8bc0c7a6f7ce43a3611561',
    'k3_compositor_audit.py': '024d48954036e2ce358d3841041041173515bc5c83754a58a12eff1e29adc827',
}


def must(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pinned(path, digest):
    data = path.read_bytes()
    must(sha(data) == digest, f'pin mismatch: {path}')
    return data


def val(*args):
    return subprocess.check_output(args, text=True, timeout=10).strip()


def act(*args):
    subprocess.run(args, check=True, timeout=20)


def put(path, data, mode=0o644):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, 'wb') as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def who():
    seat = val('loginctl', 'show-seat', 'seat0', '-p', 'ActiveSession', '--value')
    if not seat:
        return ''
    result = subprocess.run(['loginctl', 'show-session', seat, '-p', 'Name', '--value'],
                            capture_output=True, text=True, timeout=6)
    return result.stdout.strip() if result.returncode == 0 else ''


def running():
    result = subprocess.run(['ps', '-u', '994', '-o', 'state='], capture_output=True, text=True, timeout=6)
    must(result.returncode in (0, 1), 'cannot query trial processes')
    return any(not line.startswith('Z') for line in result.stdout.split())


def baseline():
    must(not os.path.lexists(DROP) and who() == 'initer' and not running(), 'original session not restored')
    must(not val('systemctl', 'show', 'sddm.service', '-p', 'DropInPaths', '--value'), 'unexpected service override')
    act('tar', '-df', str(ARCHIVE), '-C', '/')
    act('systemctl', 'is-active', '--quiet', 'ssh.socket', 'NetworkManager.service', 'sddm.service')


def select(before, version):
    act('runuser', '-u', 'k3ocutest', '--', '/usr/bin/python3', '-I', '-B', str(SELECTOR), '--root', str(STATE),
        '--expect', before, '--release', version, '--labwc-sha256', LAB[version], '--ocu-sha256', OCU)


def read_record(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        must(stat.S_ISREG(info.st_mode) and info.st_uid == 994 and 0 < info.st_size <= 8192, 'invalid trial record')
        return json.loads(stream.read(8193))


def trial_paths(trial):
    return Path(f'/run/k3-ocu-copies-repeat-{trial}'), STATE / f'copies-formal-repeat-{trial}'


UNDO = '''if ! test -e "$1" && ! test -L "$1"; then exit 0; fi
/usr/bin/python3 -I -B "$2" --directory "$3" --sha256 "$4"
/usr/bin/systemctl daemon-reload
/usr/bin/systemctl restart --no-block sddm.service
for tick in $(seq 1 24); do
  sid=$(loginctl show-seat seat0 -p ActiveSession --value)
  if test -n "$sid" && test "$(loginctl show-session "$sid" -p Name --value)" = initer; then
    if loginctl show-user 994 -p State >/dev/null 2>&1; then loginctl terminate-user 994; fi
    printf 'Restored original seat; dedicated test user terminated\\n'
    exit 0
  fi
  sleep 1
done
exit 1
'''


def start(trial, port):
    baseline()
    must(os.readlink(STATE / 'current') == f'releases/{OLD}', 'test selector does not match baseline')
    root, result = trial_paths(trial)
    must(not any(os.path.lexists(path) for path in (root, result, DROP)), 'trial paths already exist')
    for directory in (TEMPLATE, DROP_DIR):
        info = directory.stat()
        must(directory.resolve(strict=True) == directory and info.st_uid == 0 and not info.st_mode & 0o022,
             'untrusted trial input directory')
    data = {name: pinned(TEMPLATE / name, pin) for name, pin in PINS.items()}
    ini = (TEMPLATE / 'sddm.conf').read_text()
    entry = (TEMPLATE / 'sessions/k3-ocu-trial.desktop').read_text()
    must(f'SessionDir={TEMPLATE}/sessions' in ini and NEW in entry and entry.count(' --copies-trial 1 ') == 1
         and entry.count(' --relay-port 47704') == 1 and str(STATE / 'attestation-35') in entry,
         'template does not match verified trial 1')
    entry = (entry.replace(str(TEMPLATE), str(root)).replace(str(STATE / 'attestation-35'), str(result))
             .replace(' --copies-trial 1 ', f' --copies-trial {trial} ')
             .replace(' --relay-port 47704', f' --relay-port {port}'))
    os.umask(0o022)
    root.mkdir(mode=0o755)
    (root / 'sessions').mkdir(mode=0o755)
    for name, content in data.items():
        put(root / name, content)
    put(root / 'sddm.conf', ini.replace(str(TEMPLATE), str(root)).encode(), 0o600)
    put(root / 'sessions/k3-ocu-trial.desktop', entry.encode())
    result.mkdir(mode=0o700)
    os.chown(result, 994, int(val('id', '-g', 'k3ocutest')))
    body = f'[Service]\nBindReadOnlyPaths={root}/sddm.conf:/etc/sddm.conf\n'.encode()
    unit = f'k3-ocu-copies-repeat-rollback-{trial}'
    select(OLD, NEW)
    try:
        act('systemd-run', '--quiet', '--on-active=90s', '--timer-property=AccuracySec=100ms', '--unit='+unit,
            '/bin/sh', '-eu', '-c', UNDO, 'sh', str(DROP), str(GUARD), str(DROP_DIR), sha(body))
        must(val('systemctl', 'is-active', unit + '.timer') == 'active', 'rollback timer not active')
        put(DROP, body)
    except BaseException:
        if not os.path.lexists(DROP):
            select(NEW, OLD)
        raise
    act('systemctl', 'daemon-reload')
    act('systemctl', 'restart', '--no-block', 'sddm.service')
    print(f'Formal copies trial {trial} started with recovery armed', flush=True)


def collect(trial):
    _, result = trial_paths(trial)
    end = time.monotonic() + 97
    while time.monotonic() < end:
        if not os.path.lexists(DROP) and who() == 'initer' and not running():
            break
        time.sleep(1)
    else:
        raise RuntimeError('original session or trial process cleanup not complete')
    baseline()
    select(NEW, OLD)
    print('PASS original session and files preserved; prior test selector restored', flush=True)
    copy = read_record(result / 'copy.json')
    print('File-manager result:', json.dumps(copy), flush=True)
    ready = read_record(result / 'ready.json')
    work = Path(copy['workspace_root'])
    info = work.lstat()
    must(work.parent == Path('/var/tmp') and work.name.startswith('k3-public-copies-')
         and work.resolve(strict=True) == work and stat.S_ISDIR(info.st_mode)
         and info.st_uid == 994 and stat.S_IMODE(info.st_mode) == 0o700, 'untrusted workspace')
    result_file = subprocess.run(['runuser', '-u', 'k3ocutest', '--', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin',
                                  f'HOME={work}/home', 'LC_ALL=C', f'TMPDIR={work}', f'TMP={work}', f'TEMP={work}',
                                  '/usr/bin/python3', '-B', str(RUNNER), 'score', 'copies', str(trial),
                                  str(work / f'home/copies-{trial}')], capture_output=True, text=True, timeout=18)
    score = json.loads(result_file.stdout)
    print('Independent file score:', json.dumps(score), flush=True)
    plan, audit, counts = copy['public_copies'], copy['audit'], copy['operation_counts']
    must(ready['uid'] == 994 and ready['keyboard_delegated'] is True and ready['release'] == NEW,
         'wrong ready identity')
    must(plan['suite'] == 'public-json-offline-v1' and plan['trial'] == trial and plan['model'] == 'qwen2.5:0.5b'
         and plan['source_id'] == '6f56bf42-85b8-4fbb-8e06-6c44960184ba' and plan['execution_complete'],
         'unexpected trial identity or execution state')
    must(result_file.returncode == 0 and score == {'passed': True, 'reason': ''} and score == plan['file_score'],
         'independent file check did not pass')
    must(audit['audit_complete'] and audit['wrong_inputs'] == 0 and audit['unrelated_captures'] == 0
         and audit['input_events'] == counts['press_key'] + counts['click'] - copy['confirmed_stale_refusals']
         and audit['capture_events'] == counts['observe_window'] + counts['reobserve_window']
         and all(k.startswith('reobserve_window:') for k in copy['refusals']), 'audit or refusal check failed')
    ms = sorted(plan['operation_ms'])
    must(len(ms) == sum(counts.values()) and plan['inference_ms'] and all(x > 2000 for x in plan['inference_ms']),
         'incomplete latency evidence')
    print('PASS formal copies:', json.dumps({'trial': trial, 'rollback': True, 'model_ms': plan['inference_ms'],
                                           'mcp_p50': ms[(len(ms)-1)//2], 'mcp_p95': ms[(95*len(ms)-1)//100],
                                           'mcp_max': ms[-1], 'audit': audit}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('start', 'collect'))
    parser.add_argument('trial', type=int, choices=(2, 3))
    parser.add_argument('--relay-port', type=int, default=47706)
    parser.add_argument('--machine-id-sha256', required=True)
    parser.add_argument('--boot-id-sha256', required=True)
    args = parser.parse_args()
    must(os.geteuid() == 0 and os.uname().machine == 'riscv64' and val('id', '-u', 'k3ocutest') == '994',
         'requires the dedicated board and trial account')
    must(sha(Path('/etc/machine-id').read_bytes()) == args.machine_id_sha256
         and sha(Path('/proc/sys/kernel/random/boot_id').read_bytes()) == args.boot_id_sha256,
         'board or boot identity does not match the frozen trial template')
    for path, pin in ((GUARD, '8c87f11f7c3a301f0126e57feb9603fb7eecf398f36a1b9170c7a26ee463633f'),
                      (ARCHIVE, '207ff67bbd1328e0a819ef5bf4859a3d68a9e697020a6a20e16ff9fbdcac3a11'),
                      (RUNNER, 'f92fec21f6e23961b7e8ddaee4bd4e07bf79716f34f0f2b67e3284a741d89aa2')):
        pinned(path, pin)
    for variant in (OLD, NEW):
        pinned(STATE / 'releases' / variant / 'labwc', LAB[variant])
        pinned(STATE / 'releases' / variant / 'open-computer-use', OCU)
    for path in (TEMPLATE, DROP_DIR):
        info = path.stat()
        must(path.resolve(strict=True) == path and info.st_uid == 0 and not info.st_mode & 0o022,
             'untrusted board parent directory')
    if args.mode == 'start':
        must(1024 <= args.relay_port <= 65535, 'invalid relay port')
        start(args.trial, args.relay_port)
    else:
        collect(args.trial)


if __name__ == '__main__':
    main()
