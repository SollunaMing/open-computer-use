#!/usr/bin/env python3
"""Import a pinned RISC-V labwc/OCU archive without selecting or executing it."""

import argparse
import ctypes
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import runpy
import stat
import tarfile
import tempfile
import zlib


# Always load the operator's sibling selector, never a script from the archive.
selector = runpy.run_path(str(Path(__file__).resolve().with_name('linux-labwc-select-release.py')))
MAX_ARCHIVE = 32 * 1024 * 1024
MAX_UNPACKED = 64 * 1024 * 1024


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate metadata field')
    return obj


def read_archive(path, expected):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_ARCHIVE:
            raise ValueError('expected a bounded regular archive')
        raw = stream.read(MAX_ARCHIVE + 1)
    if len(raw) != info.st_size or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('archive size changed or SHA-256 mismatch')
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
        data = compressed.read(MAX_UNPACKED + 1)
    if len(data) > MAX_UNPACKED:
        raise ValueError('archive expansion exceeds limit')
    return io.BytesIO(data)


def read_pair(archive, release, pins):
    metadata = f'{release}/candidate.json'
    paths = {f'{release}/releases/{release}/{name}': name for name in pins}
    seen = set()
    payload = {}
    manifest = None
    # Never extract a member by its supplied pathname. Only the two fixed
    # binary names can become files in the managed tree.
    with tarfile.open(fileobj=archive, mode='r:') as bundle:
        for member in bundle:
            name = member.name
            parts = PurePosixPath(name).parts
            if (not member.isfile() or member.issparse() or member.mode & 0o6000
                    or not 0 <= member.size <= MAX_ARCHIVE or not parts
                    or parts[0] != release or '..' in parts or '/'.join(parts) != name
                    or '\\' in name or name in seen or len(seen) >= 128):
                raise ValueError('unsafe or duplicate archive member')
            seen.add(name)
            if name == metadata:
                if member.size > 65536:
                    raise ValueError('oversized metadata')
                with bundle.extractfile(member) as stream:
                    manifest = json.loads(stream.read(), object_pairs_hook=unique_fields)
            elif name in paths:
                with bundle.extractfile(member) as stream:
                    data = stream.read()
                binary = paths[name]
                if not data or hashlib.sha256(data).hexdigest() != pins[binary]:
                    raise ValueError(f'SHA-256 mismatch: {binary}')
                payload[binary] = data
            elif parts[1:2] == ('releases',):
                raise ValueError('unexpected release payload')
    if (not isinstance(manifest, dict) or manifest.get('release') != release
            or manifest.get('platform') != 'linux/riscv64 lp64d'
            or manifest.get('sha256') != pins or payload.keys() != pins.keys()):
        raise ValueError('incomplete pair or mismatched release metadata')
    return payload


def publish(root, release, payload, pins):
    root = root.absolute()
    selector['check_directory'](root)
    if root.resolve(strict=True) != root or root.stat().st_mode & 0o077:
        raise ValueError('use a private directory without symlink components')
    releases = root / 'releases'
    releases.mkdir(mode=0o700, exist_ok=True)
    selector['check_directory'](releases)
    # A check followed by os.rename can replace an empty directory created
    # concurrently. Linux RENAME_NOREPLACE makes publication one operation.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    with tempfile.TemporaryDirectory(prefix='.stage-', dir=releases) as tmp:
        pending = Path(tmp) / 'pair'
        pending.mkdir(mode=0o700)
        for name, data in payload.items():
            target = pending / name
            with target.open('xb') as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), 0o755)
                os.fsync(stream.fileno())
            selector['verify_binary'](target, pins[name])
        pair_fd = os.open(pending, flags)
        try:
            os.fsync(pair_fd)
        finally:
            os.close(pair_fd)
        parent = os.open(releases, flags)
        try:
            if rename(parent, os.fsencode(pending.relative_to(releases)), parent, os.fsencode(release), 1):
                code = ctypes.get_errno()
                raise OSError(code, os.strerror(code), release)
            os.fsync(parent)
        finally:
            os.close(parent)
    fd = os.open(root, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--release', type=selector['release_name'], required=True)
    for name in ('archive', 'labwc', 'ocu'):
        parser.add_argument(f'--{name}-sha256', type=selector['checksum'], required=True)
    args = parser.parse_args()
    pins = {'labwc': args.labwc_sha256, 'open-computer-use': args.ocu_sha256}
    try:
        archive = read_archive(args.archive, args.archive_sha256)
        payload = read_pair(archive, args.release, pins)
        publish(args.root, args.release, payload, pins)
    except (OSError, ValueError, EOFError, tarfile.TarError, zlib.error, RecursionError, AttributeError) as exc:
        parser.exit(1, f'Staging failed: {exc}. Inspect the release directory before retrying.\n')
    print(f'Staged {args.release}; current selection unchanged.')


if __name__ == '__main__':
    main()
