#!/usr/bin/env python3
"""Start one selected labwc/OCU pair for a trusted stdio MCP host."""

import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import struct
import subprocess
import sys
import time

STARTUP_TIMEOUT = 8
SHUTDOWN_TIMEOUT = 5
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024


def private_directory(path, *, strict=False):
    info = path.lstat()
    forbidden = 0o077 if strict else 0o022
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & forbidden:
        raise ValueError(f"not a trusted directory owned by this user: {path}")


def release_pair(root, release):
    private_directory(root)
    root = root.resolve(strict=True)
    releases = root / "releases"
    private_directory(releases)
    # Pin one selection for the entire session, even if an operator rolls back
    # current while these processes are running.
    if os.readlink(root / "current") != f"releases/{release}":
        raise ValueError("current does not match the requested release; nothing started")
    pair = releases / release
    private_directory(pair)
    for name in ("labwc", "open-computer-use"):
        info = (pair / name).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & (0o022 | stat.S_ISUID | stat.S_ISGID)
                or not info.st_mode & stat.S_IXUSR):
            raise ValueError(f"not a trusted executable: {pair / name}")
    return pair


def display_for(runtime, pid):
    directory = runtime / "labwc"
    private_directory(directory)
    path = directory / f"views-{pid}.json"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o022 or info.st_size > MAX_SNAPSHOT_BYTES):
            raise ValueError("untrusted labwc readiness snapshot")
        data = source.read(MAX_SNAPSHOT_BYTES + 1)
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise ValueError("oversized labwc readiness snapshot")
    doc = json.loads(data)
    display = doc.get("wayland_display") if isinstance(doc, dict) else None
    if (not isinstance(display, str) or not re.fullmatch(r"wayland-[0-9]+", display)
            or doc.get("pid") != pid or doc.get("version") != 1):
        raise ValueError("labwc readiness snapshot does not name the launched compositor")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(0.25)
        conn.connect(str(runtime / display))
        peer_pid, uid, _ = struct.unpack("=iII", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if peer_pid != pid or uid != os.geteuid():
        raise ValueError("Wayland socket peer is not the launched compositor")
    return display


def stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=SHUTDOWN_TIMEOUT)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def exit_status(code):
    return 128 - code if code < 0 else code


def run(args):
    env = os.environ.copy()
    overrides = ("WAYLAND_DISPLAY", "WAYLAND_SOCKET", "DISPLAY", "LABWC_COMPUTER_USE_VIEWS_PATH", "AT_SPI_BUS_ADDRESS")
    if any(env.get(key) for key in overrides):
        raise ValueError("requires a fresh session without display, snapshot, or accessibility-bus overrides")
    if not env.get("XDG_RUNTIME_DIR") or not env.get("DBUS_SESSION_BUS_ADDRESS"):
        raise ValueError("XDG_RUNTIME_DIR and an explicit session D-Bus address are required")
    runtime = Path(env["XDG_RUNTIME_DIR"])
    if not runtime.is_absolute():
        raise ValueError("XDG_RUNTIME_DIR must be absolute")
    private_directory(runtime, strict=True)
    desktop = getattr(args, 'desktop', False)
    if desktop:
        pair = Path('/usr/lib/k3-ocu')
        env.update(XDG_SESSION_TYPE='wayland')
    else:
        pair = release_pair(args.root, args.expect_release)
        private_directory(args.config_dir)
        config = args.config_dir.resolve(strict=True)
        env.update(XDG_SESSION_TYPE="wayland", LABWC_UPDATE_ACTIVATION_ENV="0")
    signal_number = 0

    def request_stop(signum, _frame):
        nonlocal signal_number
        signal_number = signum

    with contextlib.ExitStack() as stack:
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            stack.callback(signal.signal, sig, signal.signal(sig, request_stop))
        labwc_cmd = [str(pair / "labwc")]
        if not desktop:
            labwc_cmd.extend(("-C", str(config)))
        if getattr(args, "lxqt_session", False):
            labwc_cmd.extend(("-S", "/usr/bin/lxqt-session"))
        mcp_cmd = [str(pair / "open-computer-use"), "mcp"]
        channels = []
        for name in ("capture", "click", "keyboard") if args.keyboard else ("capture", "click"):
            mcp_end, labwc_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            stack.enter_context(mcp_end)
            stack.enter_context(labwc_end)
            channels.append((mcp_end, labwc_end))
            labwc_cmd.extend((f"--computer-use-{name}-fd", str(labwc_end.fileno())))
            mcp_cmd.extend((f"--labwc-{name}-fd", str(mcp_end.fileno())))
        audit_fd = getattr(args, "audit_fd", None)
        env.pop("LABWC_COMPUTER_USE_AUDIT_FD", None)
        compositor_env = env.copy()
        fds = tuple(end.fileno() for _, end in channels)
        if audit_fd is not None:
            if audit_fd < 3 or any(audit_fd in (a.fileno(), b.fileno()) for a, b in channels):
                raise ValueError("audit requires a separate inherited descriptor")
            compositor_env["LABWC_COMPUTER_USE_AUDIT_FD"] = str(audit_fd)
            fds += (audit_fd,)
        try:
            labwc = subprocess.Popen(labwc_cmd, env=compositor_env, stdin=subprocess.DEVNULL,
                                     stdout=sys.stderr, pass_fds=fds)
        finally:
            if audit_fd is not None:
                os.close(audit_fd)
        stack.callback(stop, labwc)
        for _, end in channels:
            end.close()
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while not signal_number:
            if labwc.poll() is not None:
                raise ValueError(f"labwc exited before readiness (status {labwc.returncode})")
            try:
                env["WAYLAND_DISPLAY"] = display_for(runtime, labwc.pid)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() >= deadline:
                    raise ValueError("timed out waiting for the launched labwc") from None
                time.sleep(0.05)
        if signal_number:
            return 128 + signal_number
        pipes = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE) if desktop else {}
        mcp = subprocess.Popen(mcp_cmd, env=env, pass_fds=tuple(end.fileno() for end, _ in channels), **pipes)
        stack.callback(stop, mcp)
        for end, _ in channels:
            end.close()
        if desktop:
            env['OCU_COMPOSITOR_PID'] = str(labwc.pid)
            host = subprocess.Popen([str(args.client)], env=env, stdin=mcp.stdout, stdout=mcp.stdin)
            stack.callback(stop, host)
            mcp.stdin.close()
            mcp.stdout.close()
            while not signal_number and labwc.poll() is None:
                if host.poll() is not None or mcp.poll() is not None:
                    stop(mcp)
                    stop(host)
                    break
                time.sleep(0.25)
            while not signal_number and labwc.poll() is None:
                time.sleep(0.25)
            return 128 + signal_number if signal_number else exit_status(labwc.returncode)
        while not signal_number:
            if mcp.poll() is not None:
                return exit_status(mcp.returncode)
            if labwc.poll() is not None:
                raise ValueError(f"labwc exited during the MCP session (status {labwc.returncode})")
            time.sleep(0.05)
        return 128 + signal_number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--expect-release", required=True)
    parser.add_argument("--config-dir", required=True, type=Path)
    parser.add_argument("--keyboard", action="store_true", help="also grant the private keyboard capability")
    parser.add_argument("--lxqt-session", action="store_true", help="run the installed LXQt session as a compositor child")
    parser.add_argument("--audit-fd", type=int, help="pass a trusted private audit descriptor to labwc only")
    args = parser.parse_args()
    if args.expect_release == "none" or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", args.expect_release):
        parser.error("invalid release name")
    try:
        return run(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Controlled labwc launch failed: {error}.\n")


if __name__ == "__main__":
    sys.exit(main())
