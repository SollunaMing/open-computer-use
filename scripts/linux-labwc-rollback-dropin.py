#!/usr/bin/env python3
"""Remove only an externally pinned, dedicated trial override."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import sys


NAME = '95-k3-ocu-trial.conf'
MAX_BYTES = 65536


def remove_override(directory, digest):
    if not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('invalid expected SHA-256')
    if not directory.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError('expected a canonical absolute directory without symlinks')
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    parent = os.open(directory, flags | os.O_DIRECTORY)
    try:
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError('untrusted override directory')
        try:
            fd = os.open(NAME, flags | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            return False
        with os.fdopen(fd, 'rb') as f:
            pinned = os.fstat(f.fileno())
            if (not stat.S_ISREG(pinned.st_mode) or pinned.st_uid != os.geteuid()
                    or pinned.st_nlink != 1 or pinned.st_mode & 0o022
                    or not 0 < pinned.st_size <= MAX_BYTES):
                raise ValueError('untrusted trial override')
            if hashlib.sha256(f.read(MAX_BYTES + 1)).hexdigest() != digest:
                raise ValueError('trial override digest no longer matches')
            current = os.stat(NAME, dir_fd=parent, follow_symlinks=False)
            if identity(current) != identity(pinned):
                raise ValueError('trial override changed during verification')
            # Only the trusted operator may write this directory during rollback.
            os.unlink(NAME, dir_fd=parent)
        os.fsync(parent)
        return True
    finally:
        os.close(parent)


def identity(info):
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size, info.st_mode, info.st_nlink


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--sha256', required=True)
    args = parser.parse_args()
    try:
        removed = remove_override(args.directory, args.sha256)
    except (OSError, ValueError) as exc:
        print(f'Rollback refused: {exc}', file=sys.stderr)
        return 1
    print('Trial override removed' if removed else 'Trial override already absent')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
