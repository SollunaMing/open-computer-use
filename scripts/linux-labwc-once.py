#!/usr/bin/env python3
"""Guard a single controlled-session attempt; never replace the system entry."""

import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import runpy
import stat
import sys
import time


HERE = Path(__file__).resolve().parent
launcher = runpy.run_path(str(HERE / 'linux-labwc-session.py'))
selector = runpy.run_path(str(HERE / 'linux-labwc-select-release.py'))
MAX_BYTES = 1024
MAX_AGE = 900


class Busy(RuntimeError):
    pass


@contextlib.contextmanager
def locked_state(root):
    launcher['private_directory'](root, strict=True)
    if root.resolve(strict=True) != root.absolute():
        raise ValueError('trial root cannot include symbolic links')
    directory = os.open(root, os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open('.labwc-once', flags, 0o600, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
                raise ValueError('untrusted trial state')
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Busy('another guarded operation is active') from exc
            yield fd, directory
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def store(fd, directory, data=b''):
    # Keep the locked inode stable. A partial record cannot start a trial.
    os.ftruncate(fd, 0)
    if data and os.pwrite(fd, data, 0) != len(data):
        raise OSError('incomplete trial record')
    os.fsync(fd)
    os.fsync(directory)


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate trial field')
    return obj


def verify(root, request):
    if (not isinstance(request, dict) or set(request) != {'release', 'labwc', 'ocu', 'issued', 'keyboard'}
            or type(request['issued']) is not int or type(request['keyboard']) is not bool
            or not all(isinstance(request[k], str) for k in ('release', 'labwc', 'ocu'))
            or not 0 <= int(time.time()) - request['issued'] < MAX_AGE):
        raise ValueError('invalid or expired trial record')
    release = selector['release_name'](request['release'])
    pair = launcher['release_pair'](root, release)
    for name, field in (('labwc', 'labwc'), ('open-computer-use', 'ocu')):
        selector['verify_binary'](pair / name, selector['checksum'](request[field]))
    return release


def original(argv):
    os.execv(argv[0], argv)


def execute(args):
    if args.action == 'launch':
        if (not args.original or not os.path.isabs(args.original[0])
                or not os.path.isfile(args.original[0]) or not os.access(args.original[0], os.X_OK)):
            raise ValueError('the trusted original entry must be an absolute executable path')
    with contextlib.ExitStack() as stack:
        try:
            fd, directory = stack.enter_context(locked_state(args.root))
        except (OSError, ValueError) as exc:
            if args.action != 'launch':
                raise
            print(f'Trial state unavailable; using original entry: {exc}', file=sys.stderr)
            return original(args.original)

        if args.action == 'cancel':
            store(fd, directory)
            return 0
        if args.action == 'arm':
            if os.fstat(fd).st_size:
                raise ValueError('pending trial exists; cancel it before arming another')
            request = dict(release=args.release, labwc=args.labwc_sha256, ocu=args.ocu_sha256,
                           issued=int(time.time()), keyboard=args.keyboard)
            verify(args.root, request)
            store(fd, directory, json.dumps(request, sort_keys=True).encode('ascii'))
            return 0

        raw = os.pread(fd, MAX_BYTES + 1, 0)
        if not raw:
            return original(args.original)
        # Consume durably even when validation or startup fails. Never run a
        # second compositor in the same invocation after attempting the pair.
        store(fd, directory)
        try:
            if len(raw) > MAX_BYTES:
                raise ValueError('oversized trial record')
            request = json.loads(raw, object_pairs_hook=unique_fields)
            release = verify(args.root, request)
            if request['keyboard'] and not getattr(args, 'keyboard', False):
                raise ValueError('host did not authorize the keyboard channel')
        except (OSError, ValueError, argparse.ArgumentTypeError, RecursionError) as exc:
            print(f'Trial refused; using original entry: {exc}', file=sys.stderr)
            return original(args.original)
        session = argparse.Namespace(root=args.root, expect_release=release,
                                     config_dir=args.config_dir, keyboard=request['keyboard'])
        return launcher['run'](session)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    actions = parser.add_subparsers(dest='action', required=True)
    arm = actions.add_parser('arm', help='verify and request one trial within 15 minutes')
    arm.add_argument('--release', type=selector['release_name'], required=True)
    arm.add_argument('--labwc-sha256', type=selector['checksum'], required=True)
    arm.add_argument('--ocu-sha256', type=selector['checksum'], required=True)
    arm.add_argument('--keyboard', action='store_true')
    actions.add_parser('cancel', help='disarm without changing the selected release')
    launch = actions.add_parser('launch', help='consume a trial or exec the original entry')
    launch.add_argument('--config-dir', type=Path, required=True)
    launch.add_argument('--keyboard', action='store_true')
    launch.add_argument('--original', nargs=argparse.REMAINDER, required=True)
    try:
        return execute(parser.parse_args())
    except (OSError, ValueError, argparse.ArgumentTypeError, Busy) as exc:
        parser.exit(1, f'Guarded session failed: {exc}.\n')


if __name__ == '__main__':
    sys.exit(main())
