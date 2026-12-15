#!/usr/bin/env python3
"""Exercise native OCU tools on a private headless labwc and GTK window."""

import argparse
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time

TITLE = "OCU Labwc Smoke"
TEST_TEXT = "K3 \u4f60\u597d \u00e9 \U0001f680"


def fixture(editable=False, mutable=False):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    from gi.repository import Gdk, Gtk

    window = Gtk.Window(title=TITLE)
    window.set_decorated(False)
    window.set_resizable(False)
    window.set_default_size(320, 200)
    css = Gtk.CssProvider()
    css.load_from_data(b"window { background-image: linear-gradient(to bottom right, "
                       b"#306090 0%, #306090 40%, #a04020 60%, #a04020 100%); }")
    window.get_style_context().add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    if mutable:
        from gi.repository import GLib

        def update_fixture(*_):
            command = os.read(sys.stdin.fileno(), 1)
            if command == b"R":
                css.load_from_data(b"window { background-image: linear-gradient(to bottom right, "
                                   b"#306090 0%, #306090 40%, #00ff00 45%, #00ff00 55%, "
                                   b"#a04020 60%, #a04020 100%); }")
                window.queue_draw()
                return GLib.SOURCE_CONTINUE
            if command == b"D":
                # Deliberately indistinguishable by PID and title. Keep both mapped.
                duplicate = Gtk.Window(title=TITLE)
                duplicate.set_default_size(320, 200)
                duplicate.set_decorated(False)
                duplicate.add(Gtk.Label(label="Synthetic second document"))
                window.duplicate = duplicate
                duplicate.show_all()
            return GLib.SOURCE_REMOVE

        GLib.io_add_watch(sys.stdin.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN, update_fixture)
    window.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                      Gdk.EventMask.POINTER_MOTION_MASK)
    held = False

    def record_button(_, event, kind):
        nonlocal held
        # GTK emits an additional 2BUTTON_PRESS signal for a quick second click.
        if event.type in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.BUTTON_RELEASE):
            held = event.type == Gdk.EventType.BUTTON_PRESS
            print(f"{kind} {event.button} {int(event.x)} {int(event.y)}", flush=True)
        return True

    def record_motion(_, event):
        if held:
            print(f"held-motion {int(event.x)} {int(event.y)}", flush=True)
        return True

    window.connect("motion-notify-event", record_motion)
    for signal in ("button-press-event", "button-release-event"):
        window.connect(signal, record_button, signal)
    def record_key(_, event, kind):
        mask = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        print(f"{kind} {event.keyval} {int(event.state & mask)}", flush=True)
        return True

    for signal in ("key-press-event", "key-release-event"):
        window.connect(signal, record_key, signal)
    window.connect("focus-in-event", lambda *_: print("keyboard-focus", flush=True))
    if editable:
        entry = Gtk.Entry()
        entry.set_name("ocu-smoke-entry")
        entry.connect("changed", lambda widget: print(
            "text-changed " + json.dumps(widget.get_text()), flush=True))
        window.add(entry)
        window.set_focus(entry)
    window.show_all()
    Gtk.main()


def spawn(stack, command, env, *, pass_fds=(), stop_timeout=3, **kwargs):
    proc = subprocess.Popen(command, env=env, pass_fds=pass_fds, **kwargs)

    def stop():
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=stop_timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                pipe.close()

    stack.callback(stop)
    return proc


def fixture_device(path, *, keyboard=False, compositor_pid=None):
    # Inert devices advertise the corresponding seat capabilities in headless mode.
    # This connection never sends motion, button, or key events.
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.settimeout(3)

    def send(obj, opcode, payload):
        conn.sendall(struct.pack("=II", obj, (8 + len(payload)) << 16 | opcode) + payload)

    def receive(size):
        data = bytearray()
        while len(data) < size:
            chunk = conn.recv(size - len(data))
            if not chunk:
                raise RuntimeError("fixture Wayland socket closed")
            data.extend(chunk)
        return data

    try:
        conn.connect(str(path))
        if compositor_pid is not None:
            pid, uid, _ = struct.unpack("=iII", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if pid != compositor_pid or uid != os.geteuid():
                raise RuntimeError("fixture socket is not owned by the pinned compositor")
        send(1, 1, struct.pack("=I", 2))  # wl_display.get_registry
        send(1, 0, struct.pack("=I", 3))  # wl_display.sync
        manager = (b"zwp_virtual_keyboard_manager_v1\0" if keyboard
                   else b"zwlr_virtual_pointer_manager_v1\0")
        global_name = seat_name = None
        while True:
            obj, header = struct.unpack("=II", receive(8))
            body = receive((header >> 16) - 8)
            if obj == 2 and header & 0xffff == 0:
                name, size = struct.unpack_from("=II", body)
                if body[8:8 + size] == manager:
                    global_name = name
                elif body[8:8 + size] == b"wl_seat\0":
                    seat_name = name
            if obj == 3:
                break
        if global_name is None or (keyboard and seat_name is None):
            raise RuntimeError("headless compositor did not advertise the fixture device globals")

        def bind(name, interface, obj):
            send(2, 0, struct.pack("=II", name, len(interface))
                 + interface.ljust((len(interface) + 3) & ~3, b"\0") + struct.pack("=II", 1, obj))

        bind(global_name, manager, 4)
        seat, device, barrier = 0, 5, 6
        if keyboard:
            seat, device, barrier = 5, 6, 7
            bind(seat_name, b"wl_seat\0", seat)
        send(4, 0, struct.pack("=II", seat, device))
        send(1, 0, struct.pack("=I", barrier))
        while True:
            obj, header = struct.unpack("=II", receive(8))
            receive((header >> 16) - 8)
            if obj == barrier:
                break
        return conn
    except BaseException:
        conn.close()
        raise


def seed_browser_bar(root, profile):
    """Create a deterministic shortcut fixture, not a benchmark profile."""
    from uuid import NAMESPACE_URL, uuid5

    start = root / "start.html"
    start.write_text("<!doctype html><title>Start</title>Start", encoding="utf-8")
    stamp = "13350000000000000"
    roots = {}
    for index, name in enumerate(("bookmark_bar", "other", "synced"), 1):
        roots[name] = {
            "type": "folder", "id": str(index), "name": name,
            "guid": f"00000000-0000-4000-a000-00000000000{index + 1}",
            "date_added": stamp, "date_modified": "0", "children": [],
        }
    # Only the bar has been used. Equal folder timestamps leave the default
    # destination of a newly bookmarked page to the browser's tie-breaker.
    roots["bookmark_bar"]["date_modified"] = stamp
    roots["bookmark_bar"]["children"].append({
        "type": "url", "id": "4", "name": "Start", "url": start.as_uri(),
        "guid": str(uuid5(NAMESPACE_URL, start.as_uri())), "date_added": stamp,
    })
    directory = profile / "Default"
    directory.mkdir(mode=0o700)
    with (directory / "Bookmarks").open("x", encoding="utf-8") as dest:
        json.dump({"version": 1, "roots": roots}, dest)
    return start.as_uri()


def browser_command(executable, profile, page, *, app_mode):
    return [executable, "--ozone-platform=wayland", "--disable-gpu",
            "--force-renderer-accessibility", "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-component-update", "--disable-sync",
            "--disable-extensions", "--disable-dev-shm-usage", "--password-store=basic",
            "--host-resolver-rules=MAP * ~NOTFOUND", "--window-size=800,600",
            "--user-data-dir=" + str(profile), "--app=" + page.as_uri() if app_mode else page.as_uri()]


def browser_smoke(executable, root, env, call, snapshot, *, bookmark=False, windowed=False):
    """Check one trusted local page through the same pinned MCP client as GTK."""
    from PIL import Image
    from labwc_mcp_client import ControlledWindow, NewDecisionRequired

    page = root / "order.html"
    page.write_text('''<!doctype html><meta charset="utf-8">
<title>OCU Order 741 ready</title>
<style>body { margin: 56px; background: white; }
button { width: 264px; height: 88px; background: #185bcc; color: white;
         border: none; font-size: 22px; }</style>
<h1>Order 741</h1><p>2 x 31 = 62</p><button>Confirm 62</button>
<script>
let received = 0;
document.querySelector('button').onclick = function (event) {
    if (!event.isTrusted) return;
    const rect = this.getBoundingClientRect();
    if (Math.abs(event.clientX - rect.left - rect.width / 2) > 5 ||
        Math.abs(event.clientY - rect.top - rect.height / 2) > 5) {
        document.title = 'OCU Order 741 off center';
        return;
    }
    this.style.backgroundColor = ++received === 1 ? '#13834a' : '#cc1111';
    this.textContent = 'Confirmed ' + received;
    document.title = 'OCU Order 741 confirmed ' + received;
};
</script>''', encoding="utf-8")
    profile = root / "browser-profile"
    profile.mkdir(mode=0o700)
    command = browser_command(executable, profile, page, app_mode=not (bookmark or windowed))
    if bookmark:
        start_url = seed_browser_bar(root, profile)
    if bookmark and not windowed:
        command.insert(-1, "--start-fullscreen")

    def button(png, color):
        with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
            rgb = image.convert("RGB")
            points = [(x, y) for y in range(0, rgb.height, 8) for x in range(0, rgb.width, 8)
                      if rgb.getpixel((x, y)) == color]
            if len(points) < 100:
                return None
            xs, ys = zip(*points)
            return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2

    with contextlib.ExitStack() as stack:
        # Keep browser logs private. Report only known startup failure classes.
        errors = stack.enter_context(tempfile.TemporaryFile(dir=root))
        proc = spawn(stack, command, env, stdout=subprocess.DEVNULL, stderr=errors,
                     stop_timeout=8)

        def current(title, timeout=15):
            end = time.monotonic() + timeout
            while proc.poll() is None and time.monotonic() < end:
                doc = snapshot()
                views = [v for v in doc["views"] if v["pid"] == proc.pid and v["visible"]]
                if any(v["title"].startswith("OCU Order 741 off center") for v in views):
                    raise RuntimeError("browser received a click outside the sampled center tolerance")
                if (len(views) == 1 and re.fullmatch(re.escape(title) + r"(?: - .+)?", views[0]["title"])
                        and views[0]["type"] == "xdg_shell"):
                    target = views[0]
                    if windowed and (target["fullscreen"] or target["maximized"]):
                        raise RuntimeError("expected a normal, non-maximized browser window")
                    return doc["pid"], target["id"], target["content"]
                time.sleep(0.05)
            diagnostics = os.pread(errors.fileno(), 65536, 0).lower()
            classes = ((b"no usable sandbox", "no usable sandbox"),
                       (b"suid sandbox helper", "sandbox helper unavailable"),
                       (b"failed to move to new namespace", "namespace unavailable"),
                       (b"socket path too long", "socket path too long"),
                       (b"failed to connect to wayland", "Wayland connection failed"))
            cause = next((label for marker, label in classes if marker in diagnostics),
                         "no unique native fixture window")
            raise RuntimeError(f"trusted browser view not ready: exit={proc.poll()}, {cause}")

        instance, view, box = current("OCU Order 741 ready")
        print("PASS: isolated native browser window and fixture title verified", flush=True)
        client = ControlledWindow(call, proc.pid, compositor_pid=instance, view_id=view)
        deadline = time.monotonic() + 12
        images = refusals = 0
        while True:
            try:
                point = button(client.observe(), (24, 91, 204))
                images += 1
            except NewDecisionRequired:
                refusals += 1
                point = None
            if point is not None:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(f"browser order button unavailable: images={images}, refusals={refusals}")
            time.sleep(min(0.15 * (images + refusals), 0.75))

        def delayed_click(png):
            nonlocal point, box
            # The compositor may fit a new window to a rotated output after
            # its first map. Compare the PNG with this decision's geometry.
            current_pid, current_view, current_box = current("OCU Order 741 ready", timeout=2)
            if (current_pid, current_view) != (instance, view):
                raise RuntimeError("browser window replaced before decision")
            with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
                if image.size != (current_box["width"], current_box["height"]):
                    raise NewDecisionRequired("browser geometry changed while observing")
            box = current_box
            point = button(png, (24, 91, 204))
            if point is None:
                raise RuntimeError("order button not visible for decision")
            time.sleep(2.1)
            return {"tool": "click", "x": point[0], "y": point[1]}

        start_operation = len(client.operation_ms)
        # Chrome can repaint its toolbar during startup. Only a pre-input
        # refusal permits a fresh image and a completely new decision.
        for attempt in range(4):
            try:
                status = client.step(delayed_click)
                break
            except NewDecisionRequired:
                if attempt == 3:
                    raise
        if status != "queued" or client.model_ms[-1] < 2000:
            raise RuntimeError("browser decision did not exercise the slow input path")
        confirmed = current("OCU Order 741 confirmed 1")
        if confirmed != (instance, view, box):
            raise RuntimeError("browser window changed after confirmation")
        # Only poll for the effect; never repeat the input.
        deadline = time.monotonic() + 5
        while button(client.observe(), (19, 131, 74)) != point:
            if time.monotonic() >= deadline:
                raise RuntimeError("browser did not paint the single-click confirmation")
            time.sleep(0.08)
        print(f"PASS: native browser order confirmed once via MCP; startup refusals={refusals}, "
              f"pre-input refusals={attempt}, synthetic decision_ms={client.model_ms}, "
              f"action and readback_ms={client.operation_ms[start_operation:]}", flush=True)
        if bookmark:
            def save_bookmark(png):
                if button(png, (19, 131, 74)) != point:
                    raise RuntimeError("order confirmation not visible before bookmark")
                return {"tool": "press_key", "key": "Ctrl+d"}

            bookmark_file = profile / "Default" / "Bookmarks"
            before = json.loads(bookmark_file.read_text(encoding="utf-8"))["roots"]
            initial = before["bookmark_bar"]["children"]
            if (len(initial) != 1 or initial[0].get("url") != start_url
                    or any(node["children"] for key, node in before.items() if key != "bookmark_bar")):
                raise RuntimeError("unexpected bookmarks before Ctrl+D")
            previous = bookmark_file.read_bytes()
            if client.step(save_bookmark) != "queued":
                raise RuntimeError("bookmark input not acknowledged")
            # Wait for the browser's asynchronous write, without sending another key.
            deadline = time.monotonic() + 12
            while bookmark_file.read_bytes() == previous:
                if proc.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("browser did not persist a bookmark after Ctrl+D")
                time.sleep(0.1)
    if bookmark:
        # The browser has stopped. Check the actual saved bar, not just the key ACK.
        roots = json.loads(bookmark_file.read_text(encoding="utf-8"))["roots"]
        bar = roots["bookmark_bar"]["children"]
        if (len(bar) != 2 or any(item.get("type") != "url" for item in bar)
                or {item.get("url") for item in bar} != {start_url, page.as_uri()}
                or not any(item["url"] == start_url and item.get("name") == "Start" for item in bar)
                or any(node.get("children") for key, node in roots.items() if key != "bookmark_bar")):
            counts = {key: (len(roots[key]["children"]),
                            sum(item.get("url") == page.as_uri() for item in roots[key]["children"]))
                      for key in ("bookmark_bar", "other", "synced") if key in roots}
            raise RuntimeError(f"expected Start and the order URL on the bar; (entries, matches)={counts}")
        print("PASS: one targeted Ctrl+D persisted the order URL and preserved Start on the bar", flush=True)


def smoke(args):
    from PIL import Image

    toolkit = "Qt" if args.qt_fixture else "GTK"
    with contextlib.ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="ocu-mcp-")))
        stack.callback(lambda: print(f"Isolated run finished: {root.name}", flush=True))
        env = {key: value for key, value in os.environ.items() if key in (
            "PATH", "LD_LIBRARY_PATH", "DBUS_SESSION_BUS_ADDRESS", "LSAN_OPTIONS")}
        env.update(TMPDIR=str(root), TMP=str(root), TEMP=str(root))
        for key, leaf in (("HOME", "home"), ("XDG_RUNTIME_DIR", "runtime"),
                          ("XDG_CONFIG_HOME", "config"), ("XDG_CONFIG_DIRS", "config-dirs"),
                          ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache")):
            path = root / leaf
            path.mkdir(mode=0o700)
            env[key] = str(path)
        env.update(LANG="C.UTF-8", WLR_BACKENDS="headless", WLR_RENDERER="pixman", WLR_HEADLESS_OUTPUTS="1",
                   LABWC_UPDATE_ACTIVATION_ENV="0", XDG_SESSION_TYPE="wayland", GDK_BACKEND="wayland",
                   OPEN_COMPUTER_USE_ACTION_READ_BACK="0")
        if args.qt_fixture:
            env.update(QT_QPA_PLATFORM="wayland", QT_LINUX_ACCESSIBILITY_ALWAYS_ON="1",
                       QT_WAYLAND_DISABLE_WINDOWDECORATION="1")

        def fixture_cmd(flag):
            return [args.qt_fixture, flag] if args.qt_fixture else [sys.executable, __file__, flag]

        config = root / "labwc"
        config.mkdir()
        (config / "rc.xml").write_text("<labwc_config/>", encoding="utf-8")
        for name in ("autostart", "shutdown", "environment"):
            (config / name).touch()
        if args.keyboard:
            env.update(XKB_DEFAULT_RULES="evdev", XKB_DEFAULT_MODEL="pc105", XKB_DEFAULT_LAYOUT="us",
                       XKB_DEFAULT_VARIANT="", XKB_DEFAULT_OPTIONS="")
        logs = stack.enter_context(open(root / "labwc.log", "w+"))
        runtime = Path(env["XDG_RUNTIME_DIR"])
        mcp = None
        audit_future = None
        if args.launcher:
            if args.release_root:
                release_root = Path(args.release_root)
                release = args.expect_release
            else:
                release_root, release = root, "fixture"
                pair = release_root / "releases" / release
                pair.mkdir(parents=True)
                shutil.copy(args.labwc, pair / "labwc")
                shutil.copy(args.ocu, pair / "open-computer-use")
                (release_root / "current").symlink_to(f"releases/{release}")
            command = [sys.executable, args.launcher, "--root", str(release_root), "--config-dir", str(config)]
            wrong_release = "other" if release != "other" else "fixture"
            rejected = subprocess.run(command + ["--expect-release", wrong_release], env=env,
                                      capture_output=True, timeout=5)
            assert rejected.returncode == 1 and not rejected.stdout and b"nothing started" in rejected.stderr
            assert not list(runtime.iterdir()), "mismatched release started a compositor"
            command += ["--expect-release", release]
            if args.keyboard:
                command.append("--keyboard")
            server = mcp = spawn(stack, command, env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=logs, stop_timeout=12)
        else:
            sockets = [("capture", *socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)),
                       ("click", *socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET))]
            if args.keyboard:
                sockets.append(("keyboard", *socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)))
            labwc_cmd = [args.labwc, "-C", str(config)]
            mcp_cmd = [args.ocu, "mcp"]
            for name, host_sock, labwc_sock in sockets:
                stack.enter_context(host_sock)
                stack.enter_context(labwc_sock)
                labwc_cmd += [f"--computer-use-{name}-fd", str(labwc_sock.fileno())]
                mcp_cmd += [f"--labwc-{name}-fd", str(host_sock.fileno())]
            compositor_env = env.copy()
            fds = tuple(sock.fileno() for _, _, sock in sockets)
            if args.compositor_audit:
                from concurrent.futures import ThreadPoolExecutor
                sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
                from k3_compositor_audit import audit_socketpair, drain_socket, validate
                reader, writer = map(stack.enter_context, audit_socketpair())
                pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
                compositor_env["LABWC_COMPUTER_USE_AUDIT_FD"] = str(writer.fileno())
                fds += (writer.fileno(),)
            server = spawn(stack, labwc_cmd, compositor_env, pass_fds=fds,
                           stdout=logs, stderr=logs)
            if args.compositor_audit:
                writer.close()
                audit_future = pool.submit(drain_socket, reader, server.pid, os.geteuid())
            for _, _, sock in sockets:
                sock.close()

        def wait_view(client=None, *, count=1):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                if server.poll() is not None or (client and client.poll() is not None):
                    break
                # The launcher owns the compositor PID; the runtime directory
                # is private to this test and contains one compositor only.
                exports = list((runtime / "labwc").glob("views-*.json")) if args.launcher else [
                    runtime / "labwc" / f"views-{server.pid}.json"]
                if len(exports) == 1 and exports[0].is_file():
                    doc = json.loads(exports[0].read_text(encoding="utf-8"))
                    if client is None or sum(v["pid"] == client.pid and v["title"] == TITLE and v["visible"]
                                             for v in doc["views"]) == count:
                        return doc
                time.sleep(0.02)
            logs.seek(0)
            raise RuntimeError(f"isolated compositor or window not ready:\n{logs.read()}")

        env["WAYLAND_DISPLAY"] = wait_view()["wayland_display"]
        stack.enter_context(fixture_device(runtime / env["WAYLAND_DISPLAY"]))
        if args.keyboard or args.text:
            stack.enter_context(fixture_device(runtime / env["WAYLAND_DISPLAY"], keyboard=True))
        mutable = args.reobserve and not args.qt_fixture
        client = spawn(stack, fixture_cmd("--mutable-fixture" if mutable else "--fixture"), env,
                       stdin=subprocess.PIPE if mutable else None, stdout=subprocess.PIPE)
        doc = wait_view(client)
        primary, = [v for v in doc["views"] if v["pid"] == client.pid and v["title"] == TITLE]
        box = primary["content"]
        if mcp is None:
            mcp = spawn(stack, mcp_cmd, env, pass_fds=tuple(sock.fileno() for _, sock, _ in sockets),
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            for _, sock, _ in sockets:
                sock.close()
        next_id = 0

        def rpc(method, params=None):
            nonlocal next_id
            next_id += 1
            request = {"jsonrpc": "2.0", "id": next_id, "method": method, "params": params or {}}
            mcp.stdin.write(json.dumps(request).encode() + b"\n")
            mcp.stdin.flush()
            if not select.select([mcp.stdout], [], [], 6)[0]:
                raise RuntimeError(f"timed out waiting for {method}")
            line = mcp.stdout.readline()
            if not line:
                raise RuntimeError(f"MCP exited before replying to {method}")
            response = json.loads(line)
            assert response["id"] == next_id, response
            return response["result"]

        def call(name, **params):
            return rpc("tools/call", {"name": name, "arguments": {"app": str(client.pid), **params}})

        def observe():
            deadline = time.monotonic() + 5
            while True:
                result = call("get_app_state", include_ax=False)
                if not result["isError"]:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(result["content"])
                time.sleep(0.04)
            text = result["content"][0]["text"]
            ids = re.findall(r"observation_id=([0-9a-f]{32})(?![0-9a-f])", text)
            assert len(ids) == 1 and TITLE in text, text
            png = next(item["data"] for item in result["content"] if item["type"] == "image")
            with Image.open(io.BytesIO(base64.b64decode(png)), formats=["PNG"]) as image:
                assert image.size == (box["width"], box["height"]), image.size
                with image.convert("RGB") as rgb:
                    assert rgb.getpixel((37, 53)) == (48, 96, 144), "wrong upper-left root pixel"
                    assert rgb.getpixel((263, 131)) == (160, 64, 32), "wrong lower-right root pixel"
            return ids[0]

        def configure_output(scale, transform):
            def query():
                return json.loads(subprocess.check_output([args.wlr_randr, "--json"], env=env, timeout=5))

            outputs = query()
            if len(outputs) != 1 or not outputs[0]["name"].startswith("HEADLESS-"):
                raise RuntimeError("expected exactly one private headless output")
            name = outputs[0]["name"]
            subprocess.run([args.wlr_randr, "--output", name, "--scale", str(scale),
                            "--transform", transform], env=env, check=True, timeout=5)
            updated = query()
            assert len(updated) == 1 and updated[0]["name"] == name, updated
            assert abs(updated[0]["scale"] - scale) < 0.001 and updated[0]["transform"] == transform, updated

        listed = rpc("tools/list")["tools"]
        if args.launcher:
            pair = (release_root / "releases" / release).resolve(strict=True)
            children = Path(f"/proc/{mcp.pid}/task/{mcp.pid}/children").read_text().split()
            executables = {Path(os.readlink(f"/proc/{pid}/exe")) for pid in children}
            assert len(children) == 2 and executables == {pair / "labwc", pair / "open-computer-use"}, executables
            print(f"PASS: both processes execute from selected release {release}", flush=True)
        assert "observation_id" in next(tool for tool in listed if tool["name"] == "click")["inputSchema"]["properties"]
        first = observe()
        assert call("click", x=37, y=53)["isError"], "missing ID dispatched"
        second = observe()
        assert first != second, "observation ID reused"
        assert call("click", x=37, y=53, observation_id=first)["isError"], "superseded ID dispatched"
        assert call("click", x=37, y=53, observation_id=second, click_count=1.5)["isError"], "non-single click dispatched"
        result = call("click", x=37, y=53, observation_id=second)
        assert not result["isError"] and "queued" in result["content"][0]["text"], result
        assert call("click", x=37, y=53, observation_id=second)["isError"], "replay dispatched"
        expired = observe()
        time.sleep(2.1)
        assert call("click", x=37, y=53, observation_id=expired)["isError"], "expired ID dispatched"
        expected = ["button-press-event 1 37 53", "button-release-event 1 37 53"]
        if args.reobserve:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from labwc_mcp_client import ControlledWindow, NewDecisionRequired

            assert any(tool["name"] == "reobserve_window" for tool in listed)
            assert any(tool["name"] == "observe_window" for tool in listed)
            for instance, view in ((doc["pid"] + 1, primary["id"]), (doc["pid"], primary["id"] + 1)):
                denied = call("observe_window", compositor_pid=str(instance), view_id=str(view))
                assert denied["isError"] and all(i["type"] == "text" for i in denied["content"])
                assert "observation_id=" not in denied["content"][0]["text"]
            seen = []

            def tracked_call(name, **params):
                seen.append((name, params.get("observation_id")))
                return call(name, **params)

            def slow_decision(png):
                with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
                    assert image.convert("RGB").getpixel((37, 53)) == (48, 96, 144)
                time.sleep(2.1)
                return {"tool": "click", "x": 37, "y": 53}

            visual = ControlledWindow(tracked_call, client.pid, compositor_pid=doc["pid"], view_id=primary["id"])
            status = visual.step(slow_decision)
            assert status == "queued" and visual.model_ms[0] >= 2000
            assert [name for name, _ in seen] == ["observe_window", "reobserve_window", "click"]
            assert seen[1][1] != seen[2][1]
            for _, consumed in seen[1:]:
                assert call("reobserve_window", observation_id=consumed)["isError"], "old ID reused"
            expected.extend(("button-press-event 1 37 53", "button-release-event 1 37 53"))
            if mutable:
                seen.clear()

                def center(png):
                    with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
                        assert image.size == (box["width"], box["height"])
                        return image.convert("RGB").getpixel((image.width // 2, image.height // 2))

                def repaint_during_decision(png):
                    assert center(png) != (0, 255, 0)
                    # Change only the fixture's pixels, not its title, bounds or focus.
                    client.stdin.write(b"R")
                    client.stdin.flush()
                    time.sleep(0.25)
                    return {"tool": "click", "x": 160, "y": 100}

                try:
                    visual.step(repaint_during_decision)
                except NewDecisionRequired:
                    assert [name for name, _ in seen] == ["observe_window", "reobserve_window"]
                else:
                    raise AssertionError("same-size repaint did not invalidate the click")
                changed = call("get_app_state", include_ax=False)
                assert not changed["isError"]
                encoded = next(item["data"] for item in changed["content"] if item["type"] == "image")
                assert center(base64.b64decode(encoded, validate=True)) == (0, 255, 0)
        if args.wlr_randr:
            start = time.monotonic()
            before_change = observe()
            configure_output(1.25, "90")
            rejected = call("click", x=263, y=131, observation_id=before_change)
            assert time.monotonic() - start < 2, "layout test exceeded the observation lifetime"
            assert rejected["isError"], "pre-layout ID dispatched"
            after_change = observe()
            result = call("click", x=263, y=131, observation_id=after_change)
            assert not result["isError"] and "queued" in result["content"][0]["text"], result
            expected.extend(("button-press-event 1 263 131", "button-release-event 1 263 131"))
            print("PASS: 1.25x/90-degree output preserved image mapping and rejected the old observation", flush=True)
        if args.drag:
            coords = dict(from_x=37, from_y=53, to_x=263, to_y=131)
            assert "observation_id" in next(tool for tool in listed if tool["name"] == "drag")["inputSchema"]["properties"]
            assert call("drag", **coords)["isError"], "drag without observation dispatched"
            invalid = observe()
            assert call("drag", observation_id=invalid, **{**coords, "to_x": box["width"]})["isError"]
            assert call("drag", observation_id=invalid, **coords)["isError"], "invalid drag did not consume the observation"
            observed = observe()
            result = call("drag", observation_id=observed, **coords)
            assert not result["isError"] and "Targeted drag queued" in result["content"][0]["text"], result
            assert call("drag", observation_id=observed, **coords)["isError"], "drag replay dispatched"
            assert call("click", x=37, y=53, observation_id=observed)["isError"], "drag observation reused for click"
            result = call("click", x=37, y=53, observation_id=observe())
            assert not result["isError"] and "Targeted click queued" in result["content"][0]["text"], result
            expected.extend(("button-press-event 1 37 53", "button-release-event 1 263 131",
                             "button-press-event 1 37 53", "button-release-event 1 37 53"))
        if args.keyboard:
            assert "observation_id" in next(tool for tool in listed if tool["name"] == "press_key")["inputSchema"]["properties"]
            assert call("press_key", key="b")["isError"], "key without an observation dispatched"
            invalid = observe()
            assert call("press_key", key="CapsLock", observation_id=invalid)["isError"]
            assert call("press_key", key="b", observation_id=invalid)["isError"], "invalid key did not consume observation"
            for key in ("Ctrl+a", "Shift+a", "b"):
                observed = observe()
                result = call("press_key", key=key, observation_id=observed)
                assert not result["isError"] and "Targeted key queued" in result["content"][0]["text"], result
                assert call("press_key", key=key, observation_id=observed)["isError"], "key replay dispatched"

            # Change the actual seat focus between observation and dispatch.
            def focus_second_window():
                second = spawn(stack, fixture_cmd("--fixture"), env, stdout=subprocess.PIPE)
                wait_view(second)
                if not select.select([second.stdout], [], [], 3)[0] or second.stdout.readline() != b"keyboard-focus\n":
                    raise RuntimeError("second synthetic window did not obtain keyboard focus")
                return second

            if args.reobserve:
                seen.clear()
                blocker = None

                def interrupted_decision(_png):
                    nonlocal blocker
                    blocker = focus_second_window()
                    return {"tool": "press_key", "key": "b"}

                try:
                    visual.step(interrupted_decision)
                except NewDecisionRequired:
                    assert blocker is not None
                    assert [name for name, _ in seen] == ["observe_window", "reobserve_window"]
                else:
                    raise AssertionError("focus change did not invalidate the decision")
            else:
                blocker = focus_second_window()
            # Give both clients time to finish their focus-change repaints.
            # Otherwise a new surface commit can invalidate the observation first.
            time.sleep(0.25)
            rejected = call("press_key", key="b", observation_id=observe())
            assert rejected["isError"] and "does not hold keyboard focus" in rejected["content"][0]["text"], rejected
            if select.select([blocker.stdout], [], [], 0.2)[0]:
                raise RuntimeError("unexpected event in second synthetic window")
            if args.reobserve:
                print("PASS: focus changed during inference; client stopped before press_key", flush=True)
        if args.text:
            editor = spawn(stack, fixture_cmd("--text-fixture"), env, stdout=subprocess.PIPE)
            wait_view(editor)
            if not select.select([editor.stdout], [], [], 3)[0] or editor.stdout.readline() != b"keyboard-focus\n":
                raise RuntimeError("synthetic text window did not obtain keyboard focus")
            target = str(editor.pid)
            before = call("type_text", app=target, text=TEST_TEXT)
            assert before["isError"], "text write without an app snapshot was accepted"
            assert not select.select([editor.stdout], [], [], 0.2)[0], "unexpected event before text write"
            state = call("get_app_state", app=target, include_screenshot=False)
            assert not state["isError"], state
            result = call("type_text", app=target, text=TEST_TEXT)
            assert not result["isError"], result
            if not select.select([editor.stdout], [], [], 3)[0]:
                raise RuntimeError(f"synthetic {toolkit} entry did not change")
            change = editor.stdout.readline().decode("utf-8")
            assert change.startswith("text-changed "), change
            assert json.loads(change.removeprefix("text-changed ")) == TEST_TEXT, change
            state = call("get_app_state", app=target, include_screenshot=False)
            assert not state["isError"] and TEST_TEXT in state["content"][0]["text"], state
            assert not select.select([editor.stdout], [], [], 0.2)[0], "extra text or keyboard event"
            print(f"PASS: Unicode text inserted once and verified by {toolkit} and AT-SPI", flush=True)
        line = call("get_app_state", include_screenshot=False, max_tree_nodes=10)
        assert not line["isError"] and all(item["type"] != "image" for item in line["content"]), line
        events = bytearray()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            received = events.count(b"button-release-event")
            timeout = min(0.2, deadline - time.monotonic()) if received >= len(expected) // 2 else deadline - time.monotonic()
            if not select.select([client.stdout], [], [], max(0, timeout))[0]:
                break
            chunk = os.read(client.stdout.fileno(), 4096)
            if not chunk:
                break
            events.extend(chunk)
        lines = events.decode().splitlines()
        buttons = [line for line in lines if line.startswith("button-")]
        assert buttons == expected, lines
        if args.reobserve:
            print("PASS: one extra click after re-observation beyond two seconds", flush=True)
            if mutable:
                print("PASS: verified same-size GTK repaint; no stale click sent", flush=True)
        if args.keyboard:
            keys = [line for line in lines if line.startswith("key-")]
            expected_keys = [f"key-{kind}-event {sym} {mods}"
                             for sym, mods in ((97, 4), (65, 1), (98, 0)) for kind in ("press", "release")]
            assert keys == expected_keys, lines
            print("PASS: scoped keyboard modifiers and actual focus verified", flush=True)
        if args.drag:
            release = lines.index("button-release-event 1 263 131", 0 if not args.wlr_randr else lines.index("button-release-event 1 263 131") + 1)
            start = max(i for i in range(release) if lines[i] == "button-press-event 1 37 53")
            held = lines[start + 1:release]
            assert held and held[-1] == "held-motion 263 131", held
            assert all(line.startswith("held-motion ") for line in held), held
            print("PASS: same-window drag motion arrived before release and the next click succeeded", flush=True)
        print(f"PASS: {toolkit} received exactly the expected MCP button events", flush=True)
        if mutable:
            client.stdin.write(b"D")
            client.stdin.flush()
            twins = wait_view(client, count=2)
            ids = {v["id"] for v in twins["views"] if v["pid"] == client.pid and v["title"] == TITLE}
            assert len(ids) == 2 and primary["id"] in ids
            denied = call("observe_window", compositor_pid=str(doc["pid"]), view_id=str(primary["id"]))
            assert denied["isError"] and len(denied["content"]) == 1
            assert denied["content"][0]["type"] == "text" and "observation_id=" not in denied["content"][0]["text"]
            print("PASS: two same-title windows in one process returned no image or observation ID", flush=True)
        if args.local_choice and not args.browser_to_calc:
            from labwc_choice_fixture import choice_smoke

            def choice_browser(profile, page):
                return browser_command(args.chromium, profile, page, app_mode=True)

            choice_smoke(args.local_choice, choice_browser, root, env, call, wait_view, spawn)
        elif args.chromium and not args.browser_to_calc:
            browser_smoke(args.chromium, root, env, call, wait_view,
                          bookmark=args.browser_bookmark, windowed=args.browser_windowed)
        if args.calc:
            from labwc_calc_fixture import calc_smoke
            source = None
            if args.browser_to_calc:
                def source(profile, page):
                    return browser_command(args.chromium, profile, page, app_mode=True)
            calc_smoke(args.calc, root, env, call, wait_view, spawn, browser=source,
                       model=args.local_choice if args.browser_to_calc else None)
        if args.copies_runner:
            from labwc_copies_fixture import copies_smoke
            copies_smoke(args.pcmanfm, root, env, call, wait_view, spawn, runner=args.copies_runner,
                         trial=args.copies_trial, model=args.copies_model)
        elif args.pcmanfm:
            from labwc_files_fixture import files_smoke
            files_smoke(args.pcmanfm, root, env, call, wait_view, spawn)
        if audit_future is not None:
            mcp.stdin.close()
            assert mcp.wait(timeout=8) == 0
            server.terminate()
            clean_exit = server.wait(timeout=8) == 0
            records, complete = audit_future.result(timeout=8)
            # The parent records the allowed fixture view at creation, never
            # from an MCP reply or from the audit stream itself.
            result = validate(records, compositor_pid=server.pid, targets={(primary['id'], client.pid)},
                              collector_complete=complete and clean_exit)
            assert result['audit_complete'] and not result['wrong_inputs'] and not result['unrelated_captures'], result
            assert result['input_events'] == len(buttons) // 2 + len(keys) // 2, result
            assert {record.split(b'\t')[3] for record in records} >= {b'click', b'drag', b'key', b'capture'}
            print('PASS compositor audit matched independent fixture input counts:', json.dumps(result), flush=True)
        if args.launcher:
            mcp.stdin.close()
            code = mcp.wait(timeout=12)
            logs.seek(0)
            assert code == 0, logs.read()
            assert not (runtime / env["WAYLAND_DISPLAY"]).exists(), "Wayland socket remained after MCP EOF"
            assert not list((runtime / "labwc").glob("views-*.json")), "view snapshot remained after MCP EOF"
            print("PASS: selected pair launched and both processes stopped on MCP EOF", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] in (["--fixture"], ["--text-fixture"], ["--mutable-fixture"]):
        fixture(editable=sys.argv[1] == "--text-fixture", mutable=sys.argv[1] == "--mutable-fixture")
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--labwc", type=lambda arg: str(Path(arg).resolve(strict=True)))
        parser.add_argument("--ocu", type=lambda arg: str(Path(arg).resolve(strict=True)))
        parser.add_argument("--release-root", type=lambda arg: str(Path(arg).absolute()),
                            help="use the selected pair in this existing deployment tree without changing it")
        parser.add_argument("--expect-release", help="required name of the selected deployment release")
        parser.add_argument("--wlr-randr", type=lambda arg: str(Path(arg).resolve(strict=True)),
                            help="also verify a 1.25x, 90-degree headless output")
        parser.add_argument("--drag", action="store_true", help="also verify observation-bound drag delivery")
        parser.add_argument("--compositor-audit", action="store_true", help="audit the isolated GTK fixture")
        parser.add_argument("--reobserve", action="store_true", help="verify one fresh click after a slow decision")
        parser.add_argument("--chromium", type=lambda arg: str(Path(arg).resolve(strict=True)),
                            help="also test a native Wayland browser in the private session")
        parser.add_argument("--local-choice", metavar="MODEL:TAG",
                            help="use local OCR and a local Ollama choice on a synthetic browser page")
        parser.add_argument("--browser-bookmark", action="store_true",
                            help="use a browser window and verify a saved Ctrl+D bookmark")
        parser.add_argument("--browser-windowed", action="store_true",
                            help="require an ordinary non-maximized browser window")
        parser.add_argument("--calc", type=lambda arg: str(Path(arg).resolve(strict=True)),
                            help="exercise a synthetic order in the native soffice.bin process")
        parser.add_argument("--pcmanfm", type=lambda arg: str(Path(arg).resolve(strict=True)),
                            help="copy an isolated synthetic file with native PCManFM-Qt")
        parser.add_argument("--copies-runner", type=lambda arg: str(Path(arg).resolve(strict=True)),
                            help="trusted public k3_offline.py preparation and scoring script")
        parser.add_argument("--copies-model", help="explicit local Ollama tag for public copies planning")
        parser.add_argument("--copies-trial", type=int, choices=(1, 2, 3))
        parser.add_argument("--browser-to-calc", action="store_true",
                            help="copy a random order quantity from the browser into Calc via MCP")
        parser.add_argument("--keyboard", action="store_true", help="also verify focused keyboard delivery")
        parser.add_argument("--text", action="store_true", help="also verify AT-SPI Unicode text insertion")
        parser.add_argument("--launcher", type=lambda arg: str(Path(arg).resolve(strict=True)),
                            help="stage the pair and exercise the trusted stdio launcher")
        parser.add_argument("--qt-fixture", type=lambda arg: str(Path(arg).resolve(strict=True)),
                            help="use the built synthetic Qt Widgets client instead of GTK")
        parser.add_argument("--private-bus", action="store_true", help=argparse.SUPPRESS)
        args = parser.parse_args()
        if args.compositor_audit and (not (args.drag and args.keyboard) or any((
                args.launcher, args.qt_fixture, args.text, args.chromium, args.calc, args.pcmanfm))):
            parser.error("--compositor-audit requires the direct GTK fixture with --drag --keyboard and no external apps")
        if args.chromium and not (args.launcher and args.reobserve):
            parser.error("--chromium requires --launcher and --reobserve")
        if args.local_choice is not None and (not args.local_choice or not args.chromium
                                              or args.browser_bookmark or args.browser_windowed):
            parser.error("--local-choice requires --chromium without browser-only flags")
        if args.browser_bookmark and not (args.chromium and args.keyboard):
            parser.error("--browser-bookmark requires --chromium and --keyboard")
        if args.browser_windowed and not args.chromium:
            parser.error("--browser-windowed requires --chromium")
        if args.calc and not (args.launcher and args.keyboard and args.reobserve):
            parser.error("--calc requires --launcher, --keyboard and --reobserve")
        if args.pcmanfm and not (args.launcher and args.keyboard and args.reobserve):
            parser.error("--pcmanfm requires --launcher, --keyboard and --reobserve")
        copies = (args.copies_runner, args.copies_model, args.copies_trial)
        if any(value is not None for value in copies) and not (all(copies) and args.pcmanfm):
            parser.error("public copies requires --pcmanfm, --copies-runner, --copies-model and --copies-trial")
        if args.browser_to_calc and (not args.chromium or not args.calc
                                     or args.browser_windowed or args.browser_bookmark):
            parser.error("--browser-to-calc requires --chromium and --calc without browser-only flags")
        if args.release_root:
            if not args.launcher or not args.expect_release or args.labwc or args.ocu:
                parser.error("--release-root needs --launcher and --expect-release instead of --labwc and --ocu")
        elif args.expect_release or not (args.labwc and args.ocu):
            parser.error("supply --labwc and --ocu, or use --release-root with --expect-release")
        if not args.private_bus:
            clean = {k: v for k, v in os.environ.items() if k in (
                "PATH", "LD_LIBRARY_PATH", "LSAN_OPTIONS", "TMPDIR", "TMP", "TEMP")}
            os.execvpe("dbus-run-session", ["dbus-run-session", "--", sys.executable,
                                          __file__, *sys.argv[1:], "--private-bus"], clean)
        smoke(args)
