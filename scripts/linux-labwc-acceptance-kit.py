#!/usr/bin/env python3
"""Assemble the exact board-validated pair and offline acceptance records."""

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PREFIX = 'k3-acceptance-rv64'
RELEASE = 'k3-rv64-native-bookmark-page-4d2398a8'
PAIR = {
    'labwc': 'f69254599b652004eb17b6bfc263332b94c0c3ae2aee6127f301a05a17105b0b',
    'open-computer-use': '4d2398a80c9b062835fe1bf535bb59dbf667744a22501d4b1b7179dff5d56004',
}
SCORERS = {
    'k3_offline.py': 'f92fec21f6e23961b7e8ddaee4bd4e07bf79716f34f0f2b67e3284a741d89aa2',
    'k3_calc.py': 'ecd183950a159ae78f53a56e9eef8936fffbb2aa05e3c5c28f32ecb9a6dc6f9a',
    'k3_mcp_report.py': '0c1a3638f94ba9fa2c27f83b81f89194f2de19be70e7b85368d40b6bc012f330',
}
LABWC_BASE = '8f80cffb2071f27863c84f41d9730e4be6d046e6'
LABWC_PATCH_PATHS = ('include/computer-use.h', 'src/computer-use-capture.c', 'src/computer-use-click.c',
                     'src/computer-use-keyboard.c', 'src/computer-use.c', 'src/main.c', 'src/workspaces.c', 'src/xdg-popup.c')
EVIDENCE = (
    'k3-board-mcp-formal-tasks-20261215.json',
    'k3-board-mcp-formal-runs-20261215.jsonl',
    'k3-board-mcp-formal-report-20261215.json',
    'k3-board-candidate-boot-20261215.md',
    'k3-board-candidate-boot-plan-20261215.md',
    'k3-board-calc-unicode-preflight-20261215.md',
    'k3-board-invoice-formal-series-20261215.md',
    'k3-board-export-preflight-20261215.md',
    'k3-board-bookmark-controls-preflight-20261215.md',
    'k3-board-bookmark-formal-plan-20261215.md',
    'k3-board-folder-formal-plan-20261215.md',
    'k3-board-kit-replay-20261215.md',
)
CORE = ('abi', 'board-trial', 'boot-units', 'once', 'rollback-dropin', 'sddm-probe', 'select-release', 'session', 'stage', 'trial-plan')
FIXTURES = ('bookmark', 'calc', 'choice', 'copies', 'export', 'files', 'invoice', 'photos', 'rename', 'totals')
POLICIES = ('bookmark', 'export', 'invoice', 'photos', 'profit', 'rename', 'sort', 'totals', 'unicode')
TESTS = ('board-trial', 'boot-units', 'bookmark', 'calc-readiness', 'client', 'copies-relay', 'cross-app-launch',
         'export-fixture', 'export-policy', 'export-relay', 'stage', 'trial-plan')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source(path, expected=None, *, limit=1024 * 1024):
    path = path.absolute()
    if path.resolve(strict=True) != path:
        raise ValueError(f'symlinked input: {path.name}')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= limit:
            raise ValueError(f'invalid input size or type: {path.name}')
        data = stream.read(limit + 1)
    if len(data) != st.st_size or (expected and digest(data) != expected):
        raise ValueError(f'changed or mismatched input: {path.name}')
    return data


def pack(files, prefix, executables=()):
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode='wb', filename='', mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode='w', format=tarfile.USTAR_FORMAT) as archive:
            for name, data in sorted(files.items()):
                relative = PurePosixPath(name)
                if relative.is_absolute() or '..' in relative.parts or relative.as_posix() != name:
                    raise ValueError('unsafe package member name')
                entry = tarfile.TarInfo(f'{prefix}/{name}')
                entry.size = len(data)
                entry.mode = 0o755 if name in executables else 0o644
                archive.addfile(entry, io.BytesIO(data))
    return output.getvalue()


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()


def compositor_source(checkout):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(checkout), *args], timeout=25)

    candidate = '5734ec62d0f7fce0f2dc3fb320c0026f3821cfe7'
    git('merge-base', '--is-ancestor', candidate, 'HEAD')
    changed = git('diff', '--name-only', '-z', LABWC_BASE, candidate, '--', *LABWC_PATCH_PATHS).decode().strip('\0').split('\0')
    if sorted(changed) != sorted(LABWC_PATCH_PATHS):
        raise ValueError('labwc candidate source patch is incomplete')
    base = git('archive', '--format=tar', '--prefix=labwc-source/', LABWC_BASE)
    patch = git('diff', '--no-ext-diff', '--no-textconv', '--binary', LABWC_BASE, candidate, '--', *LABWC_PATCH_PATHS)
    if not 0 < len(base) <= 16 * 1024 * 1024 or not 0 < len(patch) <= 1024 * 1024:
        raise ValueError('unexpected labwc source archive or patch size')
    return GZIP(base), patch


def GZIP(data):
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode='wb', filename='', mtime=0) as stream:
        stream.write(data)
    return output.getvalue()


def collect(world, compositor, labwc, ocu):
    binaries = {
        f'releases/{RELEASE}/{name}': source(path, PAIR[name], limit=32 * 1024 * 1024)
        for name, path in zip(PAIR, (labwc, ocu), strict=True)
    }
    candidate = pack({**binaries, 'candidate.json': encode({
        'release': RELEASE, 'platform': 'linux/riscv64 lp64d', 'sha256': PAIR,
    })}, RELEASE, binaries)
    candidate_name = f'{RELEASE}.tar.gz'
    names = ['LICENSE', 'THIRD_PARTY_NOTICES.md', 'docs/linux-labwc-release.md',
             'scripts/labwc_local_choice.py', 'scripts/labwc_mcp_client.py',
             'scripts/tests/k3-compositor-audit-test.py', 'scripts/tests/k3-copies-relay.py',
             'scripts/tests/linux-labwc-mcp-smoke.py', 'scripts/tests/linux-labwc-qt-fixture.cpp',
             'scripts/k3_compositor_audit.py']
    names.extend(f'scripts/linux-labwc-{n}.py' for n in CORE)
    names.extend(f'scripts/tests/labwc_{n}_fixture.py' for n in FIXTURES)
    names.extend(f'scripts/tests/labwc_{n}_policy.py' for n in POLICIES)
    names.extend(f'scripts/tests/linux-labwc-{n}-test.py' for n in TESTS)
    names.extend(f'docs/verification/{n}' for n in EVIDENCE)
    # Include the redacted, separately archived original task records and series notes.
    verification = ROOT / 'docs/verification'
    for pattern in ('k3-board-*-formal-trial-1-*.json', 'k3-board-*-formal-trials-2-3-*.jsonl',
                    'k3-board-*-formal-series-*.md', 'k3-board-*-formal-plan-*.md',
                    'k3-board-*-formal-trial-1-*.md'):
        names.extend(p.relative_to(ROOT).as_posix() for p in sorted(verification.glob(pattern)))
    files = {name: source(ROOT / name) for name in names}
    files.update({f'OSWorld-V2/scripts/python/{n}': source(world / 'scripts/python' / n, d)
                  for n, d in SCORERS.items()})
    for name in ('LICENSE', 'docs/plans/2026-12-14-k3-mcp-acceptance.md'):
        files['OSWorld-V2/' + name] = source(world / name)
    files['computer-usable-labwc/LICENSE'] = source(compositor / 'LICENSE')
    base, changes = compositor_source(compositor)
    files['computer-usable-labwc/source-base.tar.gz'] = base
    files['computer-usable-labwc/controlled-mcp.patch'] = changes
    files['README.md'] = source(ROOT / 'docs/k3-acceptance-kit.md')
    files['candidate/' + candidate_name] = candidate
    files['manifest.json'] = encode({
        'release': RELEASE, 'candidate_archive': 'candidate/' + candidate_name,
        'archive_sha256': digest(candidate), 'sha256': PAIR,
        'campaign': 'k3-public-json-offline-v1-20261214', 'scorer_sha256': SCORERS,
        'labwc_source_base': LABWC_BASE,
    })
    files['SHA256SUMS'] = ''.join(f'{digest(data)}  {name}\n' for name, data in sorted(files.items())).encode()
    return files, candidate_name


def verify(data, files, candidate_name):
    with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-kit-') as work:
        dest = Path(work)
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
            if archive.getnames() != [f'{PREFIX}/{name}' for name in sorted(files)]:
                raise ValueError('archive member list changed')
            archive.extractall(dest, filter='data')
        root = dest / PREFIX
        env = dict(os.environ, TMPDIR=work, TMP=work, TEMP=work, LC_ALL='C.UTF-8',
                   PYTHONPATH=os.pathsep.join((str(root / 'scripts/tests'), str(root / 'scripts'))))

        def run(*args):
            return subprocess.run(args, cwd=root, env=env, check=True, timeout=30, stdout=subprocess.PIPE).stdout

        run('sha256sum', '--check', '--quiet', 'SHA256SUMS')
        base_tree = dest / 'compositor'
        base_tree.mkdir()
        with tarfile.open(root / 'computer-usable-labwc/source-base.tar.gz', mode='r:gz') as archive:
            archive.extractall(base_tree, filter='data')
        run('git', '-C', base_tree / 'labwc-source', 'apply', '--check', root / 'computer-usable-labwc/controlled-mcp.patch')
        candidate = root / 'candidate' / candidate_name
        managed = dest / 'managed'
        managed.mkdir(mode=0o700)
        run(sys.executable, '-I', '-B', 'scripts/linux-labwc-stage.py', '--root', managed,
            '--archive', candidate, '--release', RELEASE,
            '--archive-sha256', digest(candidate.read_bytes()),
            '--labwc-sha256', PAIR['labwc'], '--ocu-sha256', PAIR['open-computer-use'])
        if os.path.lexists(managed / 'current'):
            raise ValueError('staging unexpectedly switched current')
        for name, expected in PAIR.items():
            source(managed / 'releases' / RELEASE / name, expected, limit=32 * 1024 * 1024)
        tasks, records, expected_report = (root / 'docs/verification' / name for name in EVIDENCE[:3])
        report = run(sys.executable, '-I', '-B', 'OSWorld-V2/scripts/python/k3_mcp_report.py', tasks, records)
        if report != expected_report.read_bytes():
            raise ValueError('recorded report does not reproduce byte for byte')
        result = json.loads(report)
        if result['successes'] != 30 or set(result['by_task'].values()) != {3}:
            raise ValueError('incomplete acceptance campaign')
        run(sys.executable, '-I', '-B', 'scripts/tests/linux-labwc-boot-units-test.py')
        run(sys.executable, '-B', 'scripts/tests/linux-labwc-client-test.py')
        run(sys.executable, '-I', '-B', 'scripts/tests/linux-labwc-trial-plan-test.py')
        run(sys.executable, '-I', '-B', 'scripts/tests/linux-labwc-board-trial-test.py')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('world', 'compositor', 'labwc', 'ocu', 'output-dir'):
        parser.add_argument('--' + arg, type=Path, required=True)
    args = parser.parse_args()
    files, candidate = collect(args.world.resolve(strict=True), args.compositor.resolve(strict=True), args.labwc, args.ocu)
    blob = pack(files, PREFIX)
    verify(blob, files, candidate)
    name = f'{PREFIX}-{digest(blob)[:12]}.tar.gz'
    output = args.output_dir.resolve(strict=True) / name
    if not output.exists():
        with output.open('xb') as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
    if output.is_symlink() or output.read_bytes() != blob:
        raise ValueError('existing package differs')
    print(f'{len(files)} bounded files, {len(blob)} bytes, SHA-256 {digest(blob)}  {output}')


if __name__ == '__main__':
    main()
