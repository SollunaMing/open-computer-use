"""Private release-tree tests. No desktop, installed program or network is used."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1]
STAGE = SCRIPTS / 'linux-labwc-stage.py'
SELECT = SCRIPTS / 'linux-labwc-select-release.py'
NAMES = ('labwc', 'open-computer-use')


def sha(data):
    return hashlib.sha256(data).hexdigest()


class StageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='pair-test-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'private'
        self.root.mkdir(mode=0o700)
        self.archive = self.base / 'pair.tar.gz'
        self.current = self.root / 'current'

    def bundle(self, version, fault=''):
        payload = {name: f'{version}:{name}'.encode() for name in NAMES}
        hashes = {name: sha(data) for name, data in payload.items()}
        meta = {'release': version, 'platform': 'linux/riscv64 lp64d', 'sha256': hashes}
        if fault == 'metadata':
            meta['release'] = 'unrelated'
        with tarfile.open(self.archive, 'w:gz') as archive:
            def add(name, data, link=False):
                entry = tarfile.TarInfo(f'{version}/{name}')
                if link:
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = '../../outside'
                else:
                    entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))

            add('candidate.json', json.dumps(meta).encode())
            add('scripts/untrusted.py', b'raise SystemExit(42)')
            for name, data in payload.items():
                path = f'releases/{version}/{name}'
                if name == 'open-computer-use':
                    if fault == 'missing':
                        continue
                    if fault == 'duplicate':
                        add(path, data)
                    if fault == 'corrupt':
                        data += b'!'
                add(path, data, name == 'labwc' and fault == 'link')
            if fault == 'traversal':
                add('../../outside', b'not allowed')
        return hashes

    def stage(self, version, hashes, *, digest=None, ok=True):
        args = [sys.executable, '-B', str(STAGE), '--root', str(self.root),
                '--archive', str(self.archive), '--release', version,
                '--archive-sha256', digest or sha(self.archive.read_bytes()),
                '--labwc-sha256', hashes['labwc'], '--ocu-sha256', hashes['open-computer-use']]
        p = subprocess.run(args, text=True, capture_output=True, timeout=8)
        self.assertEqual(p.returncode, 0 if ok else 1, p.stderr)
        if not ok:
            self.assertNotIn('Traceback', p.stderr)
        return self.root / 'releases' / version

    def select(self, previous, version, hashes):
        subprocess.run([sys.executable, '-B', str(SELECT), '--root', str(self.root),
                        '--expect', previous, '--release', version,
                        '--labwc-sha256', hashes['labwc'], '--ocu-sha256', hashes['open-computer-use']],
                       capture_output=True, check=True, timeout=8)
        self.assertEqual(self.current.readlink(), Path('releases') / version)

    def test_distinct_pairs_rollback_and_reselect(self):
        first = self.bundle('baseline')
        a = self.stage('baseline', first)
        self.assertFalse(self.current.is_symlink())
        self.select('none', 'baseline', first)
        second = self.bundle('candidate')
        b = self.stage('candidate', second)
        self.assertEqual(self.current.resolve(), a)
        self.assertEqual(set(b.iterdir()), {b / name for name in NAMES})
        self.assertFalse((self.root / 'scripts').exists())
        self.select('baseline', 'candidate', second)
        self.select('candidate', 'baseline', first)
        self.select('baseline', 'candidate', second)
        for directory, hashes in ((a, first), (b, second)):
            for name in NAMES:
                self.assertEqual(sha((directory / name).read_bytes()), hashes[name])
                self.assertEqual((directory / name).stat().st_mode & 0o7777, 0o755)

    def test_bad_bundle_never_publishes(self):
        first = self.bundle('baseline')
        a = self.stage('baseline', first)
        self.select('none', 'baseline', first)
        for fault in ('missing', 'duplicate', 'corrupt', 'metadata', 'link', 'traversal', 'archive', 'wrong-pin'):
            with self.subTest(fault=fault):
                pins = self.bundle('candidate', fault)
                if fault == 'wrong-pin':
                    pins['labwc'] = '0' * 64
                self.stage('candidate', pins, digest='0' * 64 if fault == 'archive' else None, ok=False)
                self.assertEqual(self.current.resolve(), a)
                self.assertEqual(list(a.parent.iterdir()), [a])
                self.assertFalse((self.base / 'outside').exists())

    def test_no_overwrite_even_if_existing_directory_is_empty(self):
        hashes = self.bundle('candidate')
        dest = self.root / 'releases' / 'candidate'
        dest.mkdir(parents=True)
        self.stage('candidate', hashes, ok=False)
        self.assertEqual(list(dest.iterdir()), [])

    def test_refuse_unsafe_releases_directory(self):
        hashes = self.bundle('candidate')
        (self.root / 'releases').symlink_to(self.base, target_is_directory=True)
        self.stage('candidate', hashes, ok=False)
        self.assertFalse((self.base / 'candidate').exists())

    def test_refuse_archive_symlink_and_nonprivate_root(self):
        hashes = self.bundle('candidate')
        alias = self.base / 'linked.tar.gz'
        alias.symlink_to(self.archive)
        original, self.archive = self.archive, alias
        self.stage('candidate', hashes, ok=False)
        self.archive = original
        self.root.chmod(0o777)
        self.stage('candidate', hashes, ok=False)
        self.assertFalse((self.root / 'releases' / 'candidate').exists())


if __name__ == '__main__':
    unittest.main()
