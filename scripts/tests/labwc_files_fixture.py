"""One native PCManFM-Qt file transfer in a private Wayland test session."""

import contextlib
from pathlib import Path
import secrets
import signal
import stat
import subprocess
import time

from labwc_mcp_client import ControlledWindow, NewDecisionRequired


def _wait_directory(proc, snapshot, directory, previous=None):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and proc.poll() is None:
        doc = snapshot()
        views = [v for v in doc["views"] if v["pid"] == proc.pid and v["visible"]]
        if len(views) == 1:
            view = views[0]
            title = view["title"].split(" - ", 1)[0]
            if (view["type"] == "xdg_shell" and view["activated"]
                    and title in (directory.name, str(directory))):
                identity = doc["pid"], view["id"]
                if previous is not None and identity != previous:
                    raise RuntimeError("file manager window changed during navigation")
                return identity
        time.sleep(0.1)
    raise RuntimeError(f"no unique active PCManFM-Qt fixture directory; exit={proc.poll()}")


def _press(window, key):
    for attempt in range(5):
        try:
            result = window.step(lambda _: {"tool": "press_key", "key": key})
        except NewDecisionRequired:
            if attempt == 4:
                raise
            time.sleep(0.2)
            continue
        if result != "queued":
            raise RuntimeError("file manager key not acknowledged")
        return


def _verify(source, target, expected, original):
    if not stat.S_ISDIR(source.parent.lstat().st_mode):
        raise RuntimeError("source directory replaced")
    if set(source.parent.iterdir()) != {source} or set(target.parent.iterdir()) != {source.parent, target}:
        raise RuntimeError("unexpected directory contents after copy")
    before = (original.st_dev, original.st_ino)
    for path in (source, target):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size != len(expected) or path.read_bytes() != expected):
            raise RuntimeError("copy is not an independent matching regular file")
        if ((info.st_dev, info.st_ino) == before) != (path == source):
            raise RuntimeError("source identity lost or reused")


def _wait_closed(proc, snapshot, identity, *, timeout=6, managed_exit=False):
    end = time.monotonic() + timeout
    allowed = (0, -signal.SIGTERM) if managed_exit else (0, None)
    while time.monotonic() < end:
        status = proc.poll()
        if status not in allowed:
            raise RuntimeError(f'unexpected file manager process status {status}')
        doc = snapshot()
        if doc['pid'] != identity[0]:
            raise RuntimeError('different compositor while checking window close')
        visible = {v['id'] for v in doc['views'] if v['pid'] == proc.pid and v['visible']}
        if not visible:
            return
        if visible != {identity[1]}:
            raise RuntimeError('file manager window replaced while checking close')
        time.sleep(0.1)
    raise RuntimeError('file manager window did not close')


def files_smoke(executable, root, env, call, snapshot, spawn, *, managed_teardown=False):
    if env.get("WLR_BACKENDS") != "headless" or Path(env["HOME"]).parent != root:
        raise RuntimeError("file manager smoke requires a private headless fixture")
    parent = Path(env["HOME"]) / "OCU-Outbox"
    incoming = parent / "OCU-Inbox"
    incoming.mkdir(mode=0o700, parents=True)
    source = incoming / "order.txt"
    target = parent / source.name
    expected = ("Synthetic order " + secrets.token_hex(24) + "\n").encode()
    with source.open("xb") as stream:
        stream.write(expected)
    original = source.lstat()
    qt_env = dict(env, QT_QPA_PLATFORM="wayland", QT_LINUX_ACCESSIBILITY_ALWAYS_ON="1",
                  QT_WAYLAND_DISABLE_WINDOWDECORATION="1", GIO_USE_VFS="local")
    with contextlib.ExitStack() as stack:
        proc = spawn(stack, [executable, str(incoming)], qt_env, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, cwd=root, stop_timeout=6)
        identity = _wait_directory(proc, snapshot, incoming)
        window = ControlledWindow(call, proc.pid, compositor_pid=identity[0], view_id=identity[1])
        print("PASS: native PCManFM-Qt inbox window identified", flush=True)
        for key in ("Ctrl+a", "Ctrl+c", "Alt+Up"):
            _press(window, key)
            time.sleep(0.25)
        _wait_directory(proc, snapshot, parent, previous=identity)
        if target.exists() or target.is_symlink():
            raise RuntimeError("destination already present before paste")
        _press(window, "Ctrl+v")
        deadline = time.monotonic() + 12
        while not target.exists():
            if proc.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("file manager did not create a copy after paste")
            time.sleep(0.1)
        _wait_directory(proc, snapshot, parent, previous=identity)
        _verify(source, target, expected, original)
        if not managed_teardown:
            _press(window, "Ctrl+w")
            if proc.wait(timeout=10) != 0:
                raise RuntimeError("file manager did not close cleanly")
    if managed_teardown:
        _wait_closed(proc, snapshot, identity, managed_exit=True)
    _verify(source, target, expected, original)
    print(f"PASS: PCManFM-Qt preserved source and copied exact bytes via MCP; operation_ms={window.operation_ms}", flush=True)
    return window.operation_ms
