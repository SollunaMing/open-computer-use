#!/usr/bin/env python3
"""Build the offline companion for a separately pinned RISC-V pair."""

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
RELEASE = 'k3-rv64-e007ab0d-4520a4f8'
ARCHIVE = 'dbd012876d0d39e688c0085ca1a9069c02f48f1cf96327f9a56ebf53543d2ab9'
LABWC = 'e007ab0d7f2b70aa980c7afa416275cdac5228ef57745f6e39bee2060aefc522'
OCU = '4520a4f816a4168061423421cec0efc1d818aeb954072c4f7b53cfc85a961131'
PUBLIC_REV = '3f7bee39938c7fc707b6ce81a682066f9ff813cc'
PREFIX = 'k3-host-tools'
TESTS = ('abi', 'choice', 'client', 'copies', 'files', 'once', 'record', 'session', 'stage')
DOCS = ('docs/linux-labwc-release.md', 'docs/verification/k3-rv64-exports-20261214.txt',
        'docs/verification/k3-copies-host-20261214.json',
        'docs/verification/k3-copies-recorder-check-20261214.json',
        'docs/histories/2026-12/20261214-1500-labwc-reobserve.md')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source(root, name):
    path = root / name
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError(f'not a bounded plain source file: {name}')
    return path.read_bytes()


def collect(world):
    files = ['LICENSE', 'THIRD_PARTY_NOTICES.md', *DOCS,
             'scripts/labwc_mcp_client.py', 'scripts/labwc_local_choice.py',
             'scripts/tests/linux-labwc-mcp-smoke.py', 'scripts/tests/linux-labwc-qt-fixture.cpp',
             'scripts/tests/labwc_copies_record.py', 'scripts/tests/k3-host-selftest.py']
    files.extend(f'scripts/linux-labwc-{n}.py' for n in ('abi', 'once', 'select-release', 'session', 'stage'))
    files.extend(f'scripts/tests/labwc_{n}_fixture.py' for n in ('calc', 'choice', 'copies', 'files'))
    files.extend(f'scripts/tests/linux-labwc-{n}-test.py' for n in TESTS)
    payload = {name: source(ROOT, name) for name in files}
    public = ['LICENSE', 'docs/plans/2026-12-14-k3-mcp-acceptance.md']
    public.extend(f'scripts/python/k3_{n}.py' for n in ('calc', 'offline', 'mcp_report'))
    public.extend(f'tests/test_k3_{n}.py' for n in ('calc', 'calc_headless', 'offline', 'mcp_report'))
    payload.update({'OSWorld-V2/' + name: source(world, name) for name in public})
    # Query only the ten public UUIDs in the adaptation. Do not execute or
    # redistribute upstream setup commands, download locations or answers.
    import ast
    import uuid
    tree = ast.parse(payload['OSWorld-V2/scripts/python/k3_offline.py'])
    assignments = [n for n in tree.body if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == 'TASKS' for t in n.targets)]
    table, = assignments
    if not isinstance(table.value, ast.Dict) or len(table.value.keys) != 10:
        raise ValueError('expected ten public adaptations')
    origins = {}
    for key, value in zip(table.value.keys, table.value.values, strict=True):
        if not isinstance(value, ast.Call) or not isinstance(value.func, ast.Name) or value.func.id != 'Task':
            raise ValueError('unexpected task declaration')
        alias, domain, identifier = (ast.literal_eval(t) for t in (key, *value.args[:2]))
        if domain not in ('chrome', 'os', 'multi_apps', 'libreoffice_calc') or str(uuid.UUID(identifier)) != identifier:
            raise ValueError('unexpected origin')
        relative = f'evaluation_examples/examples/{domain}/{identifier}.json'
        raw = subprocess.check_output(['git', '-C', str(world), 'show', PUBLIC_REV + ':' + relative])
        if json.loads(raw)['id'] != identifier or source(world, relative) != raw:
            raise ValueError(f'public example is not the pinned original: {identifier}')
        origins[alias] = {'id': identifier, 'domain': domain, 'sha256': digest(raw)}
    if len(origins) != 10 or len({v['id'] for v in origins.values()}) != 10:
        raise ValueError('duplicate public sample')
    metadata = {'suite': 'public-json-offline-v1', 'source_revision': PUBLIC_REV, 'sources': origins,
                'release': RELEASE, 'archive_sha256': ARCHIVE, 'labwc_sha256': LABWC, 'ocu_sha256': OCU}
    payload['manifest.json'] = (json.dumps(metadata, sort_keys=True, indent=2) + '\n').encode()
    payload['README.md'] = source(ROOT, 'docs/k3-host-tools.md')
    payload['SHA256SUMS'] = ''.join(f'{digest(payload[n])}  {n}\n' for n in sorted(payload)).encode()
    return payload


def pack(files):
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode='wb', mtime=0, filename='') as compressed:
        with tarfile.open(fileobj=compressed, mode='w', format=tarfile.USTAR_FORMAT) as archive:
            for name, data in sorted(files.items()):
                info = tarfile.TarInfo(f'{PREFIX}/{name}')
                info.size, info.mode, info.mtime = len(data), 0o644, 0
                archive.addfile(info, io.BytesIO(data))
    return output.getvalue()


def verify(data, files, candidate):
    with tempfile.TemporaryDirectory(prefix='k3-verify-') as scratch:
        dest = Path(scratch)
        root = dest / PREFIX
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
            if archive.getnames() != [f'{PREFIX}/{n}' for n in sorted(files)]:
                raise ValueError('archive manifest mismatch')
            archive.extractall(dest, filter='data')
        env = {k: os.environ[k] for k in ('PATH', 'TMPDIR', 'TMP', 'TEMP') if k in os.environ}
        env.update(HOME=scratch, PYTHONDONTWRITEBYTECODE='1', LC_ALL='C.UTF-8')
        subprocess.run(['sha256sum', '--check', '--quiet', 'SHA256SUMS'], cwd=root, env=env, check=True)
        managed = dest / 'managed'
        managed.mkdir(mode=0o700)
        subprocess.run([sys.executable, '-B', 'scripts/linux-labwc-stage.py', '--root', managed,
                        '--release', RELEASE, '--archive', candidate, '--archive-sha256', ARCHIVE,
                        '--labwc-sha256', LABWC, '--ocu-sha256', OCU], cwd=root, env=env, check=True)
        if os.path.lexists(managed / 'current'):
            raise ValueError('import unexpectedly changed the selection')
        subprocess.run([sys.executable, '-B', 'scripts/tests/k3-host-selftest.py'], cwd=root, env=env, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--world', type=Path, required=True, help='trusted OSWorld-V2 checkout')
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    files = collect(args.world.resolve(strict=True))
    data = pack(files)
    verify(data, files, args.candidate.absolute())
    path = args.output_dir.resolve(strict=True) / f'{PREFIX}-{digest(data)[:12]}.tar.gz'
    if not path.exists():
        with path.open('xb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
    if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
        raise ValueError('existing artifact differs')
    print(f'{len(files)} files, {len(data)} bytes, SHA-256 {digest(data)}  {path.name}')


if __name__ == '__main__':
    main()
