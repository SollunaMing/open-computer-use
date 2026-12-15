"""Validate an extracted host toolkit without starting a desktop or contacting a model."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    root = Path(__file__).resolve().parents[2]
    world = root / 'OSWorld-V2'
    metadata = json.loads((root / 'manifest.json').read_bytes())
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'TMPDIR', 'TMP', 'TEMP') if k in os.environ}
    env.update(PYTHONDONTWRITEBYTECODE='1', LC_ALL='C.UTF-8')
    subprocess.run(['sha256sum', '--check', '--quiet', 'SHA256SUMS'], cwd=root, env=env, check=True)
    for suite in ('abi', 'choice', 'client', 'copies', 'files', 'once', 'record', 'session', 'stage'):
        subprocess.run([sys.executable, '-B', f'scripts/tests/linux-labwc-{suite}-test.py'],
                       cwd=root, env=env, check=True, timeout=45)
    sys.path.insert(0, str(world / 'scripts/python'))
    from k3_offline import TASKS, SUITE, prepare, score
    if SUITE != metadata['suite'] or len(TASKS) != 10 or set(TASKS) != set(metadata['sources']):
        raise ValueError('unexpected suite manifest')
    with tempfile.TemporaryDirectory(prefix='k3-public-') as scratch:
        for name, task in TASKS.items():
            origin = metadata['sources'][name]
            if (origin['id'], origin['domain']) != (task.source, task.domain):
                raise ValueError('source identity mismatch')
            for trial in (1, 2, 3):
                path = Path(scratch) / f'{name}-{trial}'
                prepare(path, name, trial)
                initial = score(path, name, trial)
                if initial['passed'] or initial['reason'] not in (
                    'workspace_mismatch', 'workbook_mismatch', 'bookmark_mismatch'
                ):
                    raise ValueError(f'unexpected initial state: {name} trial {trial}')
    print('PASS: checked 10 public origins and 30 distinct, initially incomplete workspaces')
    # The source checkout alone contains the upstream public example files.
    # Its origin test was already checked against Git when packaging.
    subprocess.run([sys.executable, '-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
                    '-k', 'not test_sources_exist_and_match_public_examples',
                    'tests/test_k3_offline.py', 'tests/test_k3_calc.py', 'tests/test_k3_mcp_report.py'],
                   cwd=world, env=env, check=True, timeout=60)


if __name__ == '__main__':
    main()
