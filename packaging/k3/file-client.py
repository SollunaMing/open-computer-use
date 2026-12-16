#!/usr/bin/python3 -I
"""Single synthetic URI transfer. Only the destination application creates the copy."""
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


class Fixture:
    def __init__(self, root):
        inbox = root / 'K3-Inbox'
        outbox = root / ('K3-Outbox-' + secrets.token_hex(4))
        inbox.mkdir(mode=0o700)
        outbox.mkdir(mode=0o700)
        self.dirs = {p: p.lstat() for p in (inbox, outbox)}
        self.source = inbox / 'K3 sample 中文.txt'
        self.target = outbox / self.source.name
        self.expected = ('K3 synthetic copy ' + secrets.token_hex(64) + '\n').encode()
        with self.source.open('xb') as stream:
            stream.write(self.expected)
        self.original = self.source.lstat()

    def verify(self, copied):
        for path in (self.source, self.target):
            directory = path.parent
            required = copied or path == self.source
            if (not os.path.samestat(self.dirs[directory], directory.lstat()) or
                    set(directory.iterdir()) != ({path} if required else set())):
                raise RuntimeError('unexpected directory identity or contents')
            if not required:
                continue
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != len(self.expected)
                    or os.path.samestat(self.original, info) != (path == self.source)):
                raise RuntimeError('file is not the original or an independent copy')
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
                if not os.path.samestat(info, os.fstat(f.fileno())) or f.read(len(self.expected)+1) != self.expected:
                    raise RuntimeError('file identity or bytes changed')


def offer_file():
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, Gtk
    win = Gtk.Window(title='K3 URI source')
    win.set_default_size(520, 400)
    area = Gtk.EventBox()
    area.add(Gtk.Label(label='K3 synthetic file · COPY'))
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
    uri = Path('K3-Inbox/K3 sample 中文.txt').resolve(strict=True).as_uri()
    def provide(widget, context, data, info, when):
        if info == 1:
            data.set(data.get_target(), 8, (uri + '\r\n').encode('ascii'))
            print('libfm URI provided', flush=True)
            return
        print('URI provided' if data.set_uris([uri]) else 'URI refused', flush=True)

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
    from labwc_mcp_client import drag_between

    class NativeWindow(api['Window']):
        def __init__(self, stack, title, cmd, env, cwd, output=subprocess.DEVNULL):
            self.proc = subprocess.Popen(cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                         stdout=output, stderr=subprocess.DEVNULL)
            self.bind(stack, title)

    api['start']({'observe_window', 'reobserve_window', 'place_window', 'prepare_drop', 'drag_between',
                  'observe_window_popup_for_click', 'click_window_popup'})
    with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-file-') as tmp:
        root = Path(tmp)
        case = Fixture(root)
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
            target.place(590, 120, 600, 420)
            events = stack.enter_context(Path(__file__).with_name('events.log').open('x'))
            source = NativeWindow(stack, 'K3 URI source', ['/usr/bin/python3','-I',str(Path(__file__).absolute()),'--offer'], env, root, events)
            source.place(64, 120, 480, 360)

            def decide(src, dst):
                time.sleep(2.1)
                case.verify(False)
                for win in (source, target):
                    view = win.current()
                    if view['content'] != win.box or view['activated'] != (win is source):
                        raise RuntimeError('focus or geometry changed')
                return 240, 180, 435, 270

            if drag_between(source.client, target.client, decide, focus_destination=True) != 'queued':
                raise RuntimeError('unconfirmed drag')
            print('PASS: native copy drag acknowledged', flush=True)
            time.sleep(1.5)
            source.current()
            if not target.current()['activated']:
                raise RuntimeError('recipient focus not confirmed')
            if not case.target.exists():
                confirm_copy(target, case)
            end = time.monotonic() + 10
            while not case.target.exists() and case.source.exists() and time.monotonic() < end:
                time.sleep(.1)
            time.sleep(.4)
            print('Post-drop: source=%d target=%d incoming=%d outgoing=%d' % (
                case.source.exists(), case.target.exists(), len(list(case.source.parent.iterdir())),
                len(list(case.target.parent.iterdir()))), flush=True)
            target.current()
            case.verify(True)
        case.verify(True)
        print('PASS: independent exact file copy, source intact, no extra output', flush=True)


if __name__ == '__main__':
    signal.alarm(85)
    if sys.argv[1:] == ['--offer']:
        offer_file()
    else:
        api = runpy.run_path('/usr/share/doc/k3-ocu-lxqt/window-client.py')
        with Path(__file__).with_name('result.log').open('x') as log, contextlib.redirect_stdout(log):
            try:
                main(api)
            except Exception as error:
                print('FAIL:', type(error).__name__, str(error)[:100] if isinstance(error, RuntimeError) else '')
                raise SystemExit(1)
