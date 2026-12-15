"""Record one private host copies run without changing the frozen smoke runner."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


HERE = Path(__file__).resolve().parent
SMOKE = HERE / 'linux-labwc-mcp-smoke.py'
LAUNCHER = HERE.parent / 'linux-labwc-session.py'
PREFIX = 'PUBLIC_COPIES '
EOF_MARK = 'PASS: selected pair launched and both processes stopped on MCP EOF'
SOURCE = '6f56bf42-85b8-4fbb-8e06-6c44960184ba'


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate field')
    return result


def latency(values):
    if type(values) is not list or any(type(v) is not int or v < 0 for v in values):
        raise ValueError('invalid latency samples')
    ordered = sorted(values)
    n = len(ordered)
    return {'count': n, 'p50': ordered[(n - 1) // 2] if n else None,
            'p95': ordered[(95 * n - 1) // 100] if n else None}


def summarize(stdout, exit_code, trial, model):
    lines = stdout.splitlines()
    rows = [s[len(PREFIX):] for s in lines if s.startswith(PREFIX)]
    if len(rows) != 1:
        raise ValueError('expected one trial record')
    row = json.loads(rows[0], object_pairs_hook=unique)
    if (type(row) is not dict or row.get('suite') != 'public-json-offline-v1'
            or row.get('source_id') != SOURCE or type(row.get('trial')) is not int
            or row['trial'] != trial or row.get('model') != model):
        raise ValueError('wrong trial identity')
    completed = row.get('execution_complete')
    score = row.get('file_score')
    if (type(completed) is not bool or completed != (row.get('phase') == 'score')
            or type(score) is not dict or type(score.get('passed')) is not bool
            or not isinstance(score.get('reason'), str)
            or score['passed'] == bool(score['reason'].strip())):
        raise ValueError('inconsistent execution or score')
    # Copy only numeric timings and fixed status codes. Never persist stderr,
    # screenshots, OCR, model responses or arbitrary fields from a worker.
    record = {'exit_code': exit_code, 'execution_complete': completed,
              'file_passed': score['passed'], 'clean_shutdown': lines.count(EOF_MARK) == 1}
    for key in ('inference_ms', 'operation_ms'):
        values = row.get(key)
        record[key + '_stats'] = latency(values)
        record[key] = values
    if exit_code != 0:
        reason = 'worker_failed'
    elif not completed or not record['clean_shutdown']:
        reason = 'incomplete_execution'
    elif not score['passed']:
        reason = 'file_score_failed'
    elif not record['inference_ms'] or not record['operation_ms']:
        reason = 'missing_timings'
    else:
        reason = ''
    record.update(passed=not reason, reason=reason)
    return record


def fingerprint(paths):
    hashes = {}
    for path in paths:
        with path.open('rb') as stream:
            hashes[path.name] = hashlib.file_digest(stream, 'sha256').hexdigest()
    if len(hashes) != len(paths):
        raise ValueError('duplicate input basename')
    return hashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('labwc', 'ocu', 'pcmanfm', 'runner'):
        parser.add_argument('--' + name, type=lambda value: Path(value).resolve(strict=True), required=True)
    parser.add_argument('--trial', type=int, choices=(1, 2, 3), required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not args.model or args.runner.name != 'k3_offline.py':
        parser.error('supply a local model tag and the trusted k3_offline.py runner')
    paths = [args.labwc, args.ocu, args.pcmanfm, args.runner, args.runner.with_name('k3_calc.py'),
             SMOKE, LAUNCHER, HERE / 'labwc_copies_fixture.py', HERE / 'labwc_files_fixture.py',
             HERE.parent / 'labwc_local_choice.py', HERE.parent / 'labwc_mcp_client.py']
    cmd = [sys.executable, '-B', SMOKE, '--launcher', LAUNCHER, '--labwc', args.labwc,
           '--ocu', args.ocu, '--pcmanfm', args.pcmanfm, '--keyboard', '--reobserve',
           '--copies-runner', args.runner, '--copies-model', args.model, '--copies-trial', str(args.trial)]
    # Reserve the destination before launching; a failed or interrupted run
    # cannot be silently overwritten by repeating the same command.
    try:
        fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC, 0o600)
    except OSError as error:
        parser.error(str(error))
    with os.fdopen(fd, 'w', encoding='utf-8') as dest:
        record = {'scope': 'host-headless-only', 'suite': 'public-json-offline-v1',
                  'source_id': SOURCE, 'trial': args.trial, 'model': args.model,
                  'start_utc': datetime.now(timezone.utc).isoformat()}
        try:
            record['sha256'] = fingerprint(paths)
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
            record['exit_code'] = result.returncode
            record.update(summarize(result.stdout, result.returncode, args.trial, args.model))
            if fingerprint(paths) != record['sha256']:
                record.update(passed=False, reason='input_changed')
        except subprocess.TimeoutExpired:
            record.update(passed=False, reason='worker_timeout')
        except (ValueError, OSError, RecursionError):
            record.update(passed=False, reason='invalid_or_missing_evidence')
        json.dump(record, dest, sort_keys=True, indent=2)
        dest.write('\n')
        dest.flush()
        os.fsync(dest.fileno())
    print(json.dumps({k: record[k] for k in ('trial', 'passed', 'reason', 'operation_ms_stats',
                                             'inference_ms_stats') if k in record}, sort_keys=True))
    return int(not record['passed'])


if __name__ == '__main__':
    raise SystemExit(main())
