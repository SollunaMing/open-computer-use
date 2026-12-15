#!/usr/bin/env python3
"""Render, but do not install, the K3 candidate boot rehearsal units."""

import argparse
import hashlib
import json
import re


TRIAL_BASE = '/var/lib/k3-ocu-trial'
RELEASE_ROOT = '/var/lib/k3-ocu-sandbox/state'
SELECTOR = '/var/lib/k3-ocu-sandbox/tools/linux-labwc-select-release.py'
OVERRIDE_DIR = '/etc/systemd/system/sddm.service.d'
OVERRIDE_NAME = '95-k3-ocu-trial.conf'


def render(trial, old_release, new_release, old_labwc, old_ocu, seconds):
    if re.fullmatch(r'boot-trial-[a-z0-9][a-z0-9-]{0,31}', trial) is None:
        raise ValueError('invalid boot rehearsal name')
    for release in (old_release, new_release):
        if release == 'none' or re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}', release) is None:
            raise ValueError('invalid release name')
    if old_release == new_release:
        raise ValueError('rollback and candidate must be distinct releases')
    if not all(re.fullmatch(r'[0-9a-f]{64}', digest) for digest in (old_labwc, old_ocu)):
        raise ValueError('invalid original release digest')
    if type(seconds) is not int or not 60 <= seconds <= 300:
        raise ValueError('rollback interval must be 60 to 300 seconds')
    root = f'{TRIAL_BASE}/{trial}'
    unit = f'k3-ocu-{trial}-rollback'
    override = f'[Service]\nBindReadOnlyPaths={root}/sddm.conf:/etc/sddm.conf\n'
    override_digest = hashlib.sha256(override.encode('ascii')).hexdigest()
    # All arguments are constants or validated single tokens; systemd does
    # not perform shell expansion when executing this command line.
    argv = (
        '/bin/sh', '-eu', f'{root}/rollback.sh', f'{OVERRIDE_DIR}/{OVERRIDE_NAME}',
        f'{root}/linux-labwc-rollback-dropin.py', OVERRIDE_DIR, override_digest,
        f'{RELEASE_ROOT}/current', new_release, '/usr/sbin/runuser', '-u', 'k3ocutest', '--',
        '/usr/bin/python3', '-I', '-B', SELECTOR, '--root', RELEASE_ROOT,
        '--expect', new_release, '--release', old_release,
        '--labwc-sha256', old_labwc, '--ocu-sha256', old_ocu,
    )
    return {
        OVERRIDE_NAME: override,
        f'{unit}.service': f'''[Unit]
Description=Restore the original K3 Wayland login after a candidate rehearsal
ConditionPathExists={root}/armed
RequiresMountsFor={root} {RELEASE_ROOT}

[Service]
Type=oneshot
TimeoutStartSec=90s
ExecStart={' '.join(argv)}
''',
        f'{unit}.timer': f'''[Unit]
Description=Bound the K3 candidate rehearsal independently of the desktop

[Timer]
OnActiveSec={seconds}s
AccuracySec=1s
Unit={unit}.service

[Install]
WantedBy=timers.target
''',
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trial', required=True)
    parser.add_argument('--old-release', required=True)
    parser.add_argument('--new-release', required=True)
    parser.add_argument('--old-labwc', required=True)
    parser.add_argument('--old-ocu', required=True)
    parser.add_argument('--seconds', type=int, default=180)
    args = parser.parse_args()
    try:
        units = render(**vars(args))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(units, indent=2))


if __name__ == '__main__':
    main()
