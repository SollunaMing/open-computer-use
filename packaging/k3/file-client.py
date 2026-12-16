#!/usr/bin/python3 -I
"""Synthetic URI batches. Only the destination application creates copies."""
import contextlib
import os
from pathlib import Path
import runpy
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time


NAMES = ('K3 sample 中文.txt', 'K3 #2 50%.bin', '第三份 + data.txt')


class Fixture:
    def __init__(self, root, count=1):
        if type(count) is not int or count not in (1, len(NAMES)):
            raise ValueError('unsupported batch size')
        inbox = root / 'K3-Inbox'
        outbox = root / ('K3-Outbox-' + secrets.token_hex(4))
        inbox.mkdir(mode=0o700)
        outbox.mkdir(mode=0o700)
        self.dirs = {p: p.lstat() for p in (inbox, outbox)}
        self.sources = tuple(inbox / name for name in NAMES[:count])
        self.targets = tuple(outbox / name for name in NAMES[:count])
        self.source, self.target = self.sources[0], self.targets[0]
        self.files = {}
        for index, path in enumerate(self.sources):
            data = (b'\x00\xff' + secrets.token_bytes(8192) if index == 1 else
                    ('K3 synthetic copy ' + secrets.token_hex(64) + '\n').encode())
            with path.open('xb') as stream:
                stream.write(data)
            self.files[path.name] = path.lstat(), data

    def verify(self, copied):
        for paths in (self.sources, self.targets):
            directory = paths[0].parent
            if (not os.path.samestat(self.dirs[directory], directory.lstat()) or
                    set(directory.iterdir()) != (set(paths) if copied or paths is self.sources else set())):
                raise RuntimeError('unexpected directory identity or contents')
        for path in self.sources + (self.targets if copied else ()):
            original, expected = self.files[path.name]
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != len(expected)
                    or os.path.samestat(original, info) != (path in self.sources)):
                raise RuntimeError('file is not the original or an independent copy')
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
                if not os.path.samestat(info, os.fstat(f.fileno())) or f.read(len(expected)+1) != expected:
                    raise RuntimeError('file identity or bytes changed')


def offer_file(count):
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, Gtk
    win = Gtk.Window(title='K3 URI source')
    win.set_default_size(520, 400)
    area = Gtk.EventBox()
    area.add(Gtk.Label(label=f'K3 synthetic batch · {count} · COPY'))
    area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                    Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.BUTTON1_MOTION_MASK)
    targets = Gtk.TargetList.new([Gtk.TargetEntry.new('libfm/files', 0, 1),
                                  Gtk.TargetEntry.new('text/uri-list', 0, 0)])
    origin = None

    def press(widget, event):
        nonlocal origin
        if event.button == 1:
            origin = int(event.x), int(event.y)
            print('source press', flush=True)
        return True

    def motion(widget, event):
        nonlocal origin
        if origin and event.state & Gdk.ModifierType.BUTTON1_MASK:
            if max(abs(event.x-origin[0]), abs(event.y-origin[1])) >= 12:
                x, y = origin
                origin = None
                print('source threshold', flush=True)
                widget.drag_begin_with_coordinates(targets, Gdk.DragAction.COPY, 1, event, x, y)
        return True

    def release(widget, event):
        nonlocal origin
        origin = None
        return True

    area.connect('button-press-event', press)
    area.connect('motion-notify-event', motion)
    area.connect('button-release-event', release)
    area.connect('drag-begin', lambda *_: print('source drag begin', flush=True))
    root = Path.cwd()
    inbox = root / 'K3-Inbox'
    paths = [inbox / name for name in NAMES[:count]]
    if (root.parent != Path('/var/tmp') or not root.name.startswith('k3-file-')
            or inbox.resolve(strict=True) != inbox or set(inbox.iterdir()) != set(paths)
            or any(not stat.S_ISREG(p.lstat().st_mode) for p in paths)):
        raise RuntimeError('invalid synthetic batch')
    uris = [p.as_uri() for p in paths]
    def provide(widget, context, data, info, when):
        if info == 1:
            data.set(data.get_target(), 8, ''.join(uri + '\r\n' for uri in uris).encode('ascii'))
            print('libfm URI provided', flush=True)
            return
        print('URI provided' if data.set_uris(uris) else 'URI refused', flush=True)

    area.connect('drag-data-get', provide)
    area.connect('drag-end', lambda *_: print('source drag end', flush=True))
    win.add(area)
    win.connect('destroy', Gtk.main_quit)
    win.show_all()
    area.get_window().set_event_compression(False)
    Gtk.main()


def confirm_copy(target, case):
    import base64
    import hashlib
    view = target.current()
    if view['content'] != target.box or not view['activated']:
        raise RuntimeError('drop recipient not focused')
    parent = target.client._capture()[0]
    result = target.client._request('observe_window_popup_for_click', observation_id=parent)
    if result.get('isError') is not False:
        reason = (result.get('structuredContent') or {}).get('reason')
        if reason in ('parent_unverified', 'popup_capture_rejected', 'parent_changed'):
            print('menu observation:', reason, flush=True)
        raise RuntimeError('no unique bound menu')
    raw = base64.b64decode(result['content'][1]['data'], validate=True)
    # Reviewed English 180x83 Qt menu. Never infer the action from row order alone.
    if hashlib.sha256(raw).hexdigest() != 'a2a3402265b1db5e8d466dc692c754af754281cbef079006be9aa6e0ba6cfed8':
        raise RuntimeError('unrecognized copy menu')
    case.verify(False)
    token = result['structuredContent']['popup_observation_id']
    reply = target.client._request('click_window_popup', popup_observation_id=token, x=65, y=21)
    if reply.get('isError') is not False:
        raise RuntimeError('copy confirmation not acknowledged; stop')
    print('PASS: matched Copy here and queued one popup click', flush=True)


def main(api):
    api['start']({'observe_window', 'reobserve_window', 'place_window', 'prepare_drop', 'drag_between',
                  'observe_window_popup_for_click', 'click_window_popup'})
    with Path(__file__).with_name('events.log').open('x') as events:
        for count in (1, 3):
            print('BEGIN: files', count, flush=True)
            run_batch(api, count, events)
    print('PASS: both batches completed', flush=True)


def run_batch(api, count, events):
    from labwc_mcp_client import drag_between

    class NativeWindow(api['Window']):
        def __init__(self, stack, title, cmd, env, cwd, output=subprocess.DEVNULL):
            self.proc = subprocess.Popen(cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                         stdout=output, stderr=subprocess.DEVNULL)
            self.bind(stack, title)

    with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-file-') as tmp:
        root = Path(tmp)
        case = Fixture(root, count)
        env = api['api']['private_env'](root)
        env.update(LC_ALL='C.UTF-8', LANGUAGE='en', QT_QPA_PLATFORM='wayland', QT_LINUX_ACCESSIBILITY_ALWAYS_ON='1', GDK_BACKEND='wayland',
                   QT_WAYLAND_DISABLE_WINDOWDECORATION='1', GIO_USE_VFS='local', GSETTINGS_BACKEND='memory')
        env.pop('NO_AT_BRIDGE', None)
        with contextlib.ExitStack() as stack:
            # A private session bus prevents forwarding the folder to LXQt's desktop process.
            import ast
            address, = ast.literal_eval(subprocess.check_output(['/usr/bin/gdbus','call','--session',
                '--dest','org.a11y.Bus','--object-path','/org/a11y/bus','--method','org.a11y.Bus.GetAddress'],
                text=True, timeout=5))
            if not address.startswith('unix:'):
                raise RuntimeError('local accessibility bus unavailable')
            env['AT_SPI_BUS_ADDRESS'] = address
            bus = subprocess.Popen(['/usr/bin/dbus-daemon','--session','--nofork','--print-address=1'],
                                   env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
            stack.callback(bus.wait, timeout=4)
            stack.callback(bus.terminate)
            env['DBUS_SESSION_BUS_ADDRESS'] = bus.stdout.readline().strip()
            if not env['DBUS_SESSION_BUS_ADDRESS'].startswith('unix:'):
                raise RuntimeError('private bus unavailable')
            target = NativeWindow(stack, case.target.parent.name, ['/usr/bin/pcmanfm-qt', str(case.target.parent)], env, root)
            # Keep the previous menu's pointer location out of the next target.
            # Otherwise pointer leave may redraw it before native drag enter.
            if count == 1:
                target.place(590, 120, 600, 420)
            else:
                target.place(590, 64, 600, 310)
            source = NativeWindow(stack, 'K3 URI source', ['/usr/bin/python3','-I',str(Path(__file__).absolute()),
                                                         '--offer', str(count)], env, root, events)
            source.place(64, 120, 480, 360)

            def decide(src, dst):
                time.sleep(2.1)
                case.verify(False)
                for win in (source, target):
                    view = win.current()
                    if view['content'] != win.box or view['activated'] != (win is source):
                        raise RuntimeError('focus or geometry changed')
                return 240, 180, 435, 270 if count == 1 else 210

            if drag_between(source.client, target.client, decide, focus_destination=True) != 'queued':
                raise RuntimeError('unconfirmed drag')
            print('PASS: native copy drag acknowledged', flush=True)
            time.sleep(1.5)
            source.current()
            if not target.current()['activated']:
                raise RuntimeError('recipient focus not confirmed')
            if not any(p.exists() for p in case.targets):
                confirm_copy(target, case)
            end = time.monotonic() + 10
            while (not all(p.exists() for p in case.targets) and all(p.exists() for p in case.sources)
                   and time.monotonic() < end):
                time.sleep(.1)
            time.sleep(.4)
            print('Post-drop: source=%d target=%d incoming=%d outgoing=%d' % (
                case.source.exists(), case.target.exists(), len(list(case.source.parent.iterdir())),
                len(list(case.target.parent.iterdir()))), flush=True)
            target.current()
            case.verify(True)
        case.verify(True)
        print('PASS: independent exact copies, sources intact, no extra output; files', count, flush=True)


if __name__ == '__main__':
    signal.alarm(85)
    if sys.argv[1:] in (['--offer', '1'], ['--offer', '3']):
        offer_file(int(sys.argv[2]))
    elif sys.argv[1:]:
        raise SystemExit(2)
    else:
        api = runpy.run_path('/usr/share/doc/k3-ocu-lxqt/window-client.py')
        with Path(__file__).with_name('result.log').open('x') as log, contextlib.redirect_stdout(log):
            try:
                main(api)
            except Exception as error:
                print('FAIL:', type(error).__name__, str(error)[:100] if isinstance(error, RuntimeError) else '')
                raise SystemExit(1)
