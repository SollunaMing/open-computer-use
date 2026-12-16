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


class Collision(Fixture):
    """Only for the private collision experiment. No replacement is allowed."""
    def __init__(self, root):
        super().__init__(root)
        super().verify(False)
        self.sentinel = secrets.token_bytes(48)
        with self.target.open('xb') as stream:
            stream.write(self.sentinel)
        self.target.chmod(0o400)
        self.saved = self.target.lstat()

    def verify(self, copied=False):
        if copied:
            raise RuntimeError('replacement forbidden')
        for path, (original, data) in ((self.source, self.files[self.source.name]),
                                       (self.target, (self.saved, self.sentinel))):
            if (not os.path.samestat(path.parent.lstat(), self.dirs[path.parent])
                    or set(path.parent.iterdir()) != {path}):
                raise RuntimeError('unexpected collision entries')
            info = path.lstat()
            if (not os.path.samestat(info, original) or info.st_ctime_ns != original.st_ctime_ns
                    or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != len(data)):
                raise RuntimeError('collision identity changed')
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
                if not os.path.samestat(info, os.fstat(stream.fileno())) or stream.read(len(data)+1) != data:
                    raise RuntimeError('collision bytes changed')


TREE = '目录 #1 + 50%'


class TreeFixture:
    def __init__(self, root):
        inbox = root / 'K3-Inbox'
        outbox = root / ('K3-Outbox-' + secrets.token_hex(4))
        self.source, self.target = inbox / TREE, outbox / TREE
        self.sources, self.targets = (self.source,), (self.target,)
        self.files = {'说明.txt': secrets.token_hex(64).encode(), '.hidden': secrets.token_bytes(32),
                      '子目录/data.bin': b'\x00\xff' + secrets.token_bytes(8192)}
        self.layout = {'': {'说明.txt', '.hidden', '空目录', '子目录'},
                       '空目录': set(), '子目录': {'data.bin'}}
        for directory in (inbox, outbox, *(self.source / name for name in self.layout)):
            directory.mkdir(mode=0o700)
        for name, data in self.files.items():
            with (self.source / name).open('xb') as stream:
                stream.write(data)
        self.original = {p: p.lstat() for p in (inbox, outbox, *(self.source / n for n in
                                                               (*self.layout, *self.files)))}

    def verify(self, copied):
        for path in (self.source, self.target):
            expected = {path} if copied or path == self.source else set()
            if (not os.path.samestat(path.parent.lstat(), self.original[path.parent])
                    or set(path.parent.iterdir()) != expected):
                raise RuntimeError('unexpected tree container')
        seen = set()
        for base in (self.source, self.target) if copied else (self.source,):
            for name in (*self.layout, *self.files):
                path = base / name
                info = path.lstat()
                key = (info.st_dev, info.st_ino)
                if key in seen or (base == self.source and not os.path.samestat(info, self.original[path])):
                    raise RuntimeError('tree identity changed')
                seen.add(key)
                if name in self.layout:
                    if not stat.S_ISDIR(info.st_mode) or set(os.listdir(path)) != self.layout[name]:
                        raise RuntimeError('tree shape changed')
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise RuntimeError('unexpected tree entry')
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
                    if (not os.path.samestat(info, os.fstat(f.fileno()))
                            or f.read(len(self.files[name])+1) != self.files[name]):
                        raise RuntimeError('tree content changed')


def check_conflict():
    with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-file-') as tmp:
        case = Fixture(Path(tmp))
        case.verify(False)
        sentinel = secrets.token_bytes(48)
        with case.target.open('xb') as stream:
            stream.write(sentinel)
        before = case.target.lstat()
        try:
            case.verify(False)
        except RuntimeError:
            if os.path.samestat(before, case.target.lstat()) and case.target.read_bytes() == sentinel:
                print('PASS: same-name preflight refused before input, sentinel intact', flush=True)
                return
        raise RuntimeError('collision guard failed')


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
    paths = [inbox / TREE] if count == 'tree' else [inbox / name for name in NAMES[:count]]
    valid_type = stat.S_ISDIR if count == 'tree' else stat.S_ISREG
    if (root.parent != Path('/var/tmp') or not root.name.startswith('k3-file-')
            or inbox.resolve(strict=True) != inbox or set(inbox.iterdir()) != set(paths)
            or any(not valid_type(p.lstat().st_mode) for p in paths)):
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


def confirm_copy(target, case, probe=False):
    import base64
    import hashlib
    view = target.current()
    if view['content'] != target.box or not view['activated']:
        raise RuntimeError('drop recipient not focused')
    parent = target.client._capture()[0]
    tool = 'observe_window_popup' if probe else 'observe_window_popup_for_click'
    result = target.client._request(tool, observation_id=parent)
    if result.get('isError') is not False:
        reason = (result.get('structuredContent') or {}).get('reason')
        if reason in ('parent_unverified', 'popup_capture_rejected', 'parent_changed'):
            print('menu observation:', reason, flush=True)
        raise RuntimeError('no unique bound menu')
    raw = base64.b64decode(result['content'][1]['data'], validate=True)
    # Reviewed English 180x83 Qt menu. Never infer the action from row order alone.
    recognized = hashlib.sha256(raw).hexdigest() == 'a2a3402265b1db5e8d466dc692c754af754281cbef079006be9aa6e0ba6cfed8'
    if probe:
        if recognized:
            raise RuntimeError('no menu style difference observed')
        print('PASS: different menu image, read only, no confirmation', flush=True)
        return
    if not recognized:
        raise RuntimeError('unrecognized copy menu')
    case.verify(False)
    token = result['structuredContent']['popup_observation_id']
    reply = target.client._request('click_window_popup', popup_observation_id=token, x=65, y=21)
    if reply.get('isError') is not False:
        raise RuntimeError('copy confirmation not acknowledged; stop')
    print('PASS: matched Copy here and queued one popup click', flush=True)


def semantic_copy(reader, target, case):
    import base64
    import io
    from PIL import Image
    point = runpy.run_path('/usr/share/doc/k3-ocu-lxqt/semantic.py')['copy_point']
    before = reader.menu()
    parent = target.client._capture()[0]
    result = target.client._request('observe_window_popup_for_click', observation_id=parent)
    if result.get('isError') is not False:
        raise RuntimeError('popup observation refused')
    with Image.open(io.BytesIO(base64.b64decode(result['content'][1]['data'], validate=True))) as image:
        print('menu extents', before[1][3], image.size, flush=True)
        x, y = point(before, image.size)
    view = target.current()
    if before != reader.menu() or not view['activated'] or view['content'] != target.box:
        raise RuntimeError('changed menu')
    case.verify(False)
    token = result['structuredContent']['popup_observation_id']
    reply = target.client._request('click_window_popup', popup_observation_id=token, x=x, y=y)
    if reply.get('isError') is not False:
        raise RuntimeError('semantic click not confirmed; stop')
    print('PASS: semantic Copy here', flush=True)


def cancel_conflict(api, reader, target, case):
    import io
    from PIL import Image
    from labwc_mcp_client import ControlledWindow
    cancel_point = runpy.run_path('/usr/share/doc/k3-ocu-lxqt/semantic.py')['cancel_point']

    def views():
        return api['api']['visible_views'](api['snapshot'](), target.pid)

    def active():
        current = views()
        focused = [v for v in current if v['activated']]
        if (len(focused) != 1 or len(current) != 3 or target.proc.poll() is not None
                or not any(v['id'] == target.view and v['content'] == target.box for v in current)
                or focused[0]['id'] == target.view or not api['api']['valid_view'](focused[0])):
            raise RuntimeError('conflict focus ambiguous')
        return focused[0]

    view = active()
    box = view['content']
    size = box['width'], box['height']
    before = reader.dialog()
    if not view['title'] or before[1][1] != view['title']:
        raise RuntimeError('conflict title mismatch')
    x, y = cancel_point(before, size)
    print('PASS: unique conflict Cancel located', flush=True)
    bound = ControlledWindow(api['host']['call'], target.pid, compositor_pid=api['instance'], view_id=view['id'])

    def decide(png):
        with Image.open(io.BytesIO(png)) as image:
            if image.size != size or reader.dialog() != before or active() != view:
                raise RuntimeError('conflict changed')
        case.verify()
        return dict(tool='click', x=x, y=y)

    if bound.step(decide) != 'queued':
        raise RuntimeError('cancel unconfirmed; stop')
    end = time.monotonic() + 5
    while len(views()) != 1 and time.monotonic() < end:
        time.sleep(.1)
    target.current()
    case.verify()
    print('PASS: conflict and progress dialogs closed', flush=True)


def main(api):
    check_conflict()
    api['start']({'observe_window', 'reobserve_window', 'place_window', 'prepare_drop', 'drag_between',
                  'click', 'observe_window_popup_for_click', 'click_window_popup'})
    with Path(__file__).with_name('events.log').open('x') as events:
        run_batch(api, 1, events, conflict=True)
        run_batch(api, 1, events, probe=True)
    print('PASS: semantic copy and cancellation completed', flush=True)


def run_batch(api, count, events, probe=False, conflict=False):
    from labwc_mcp_client import drag_between

    class NativeWindow(api['Window']):
        def __init__(self, stack, title, cmd, env, cwd, output=subprocess.DEVNULL):
            self.proc = subprocess.Popen(cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                         stdout=output, stderr=subprocess.DEVNULL)
            self.bind(stack, title)

    with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-file-') as tmp:
        root = Path(tmp)
        case = Collision(root) if conflict else Fixture(root, count)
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
            recipient_env = dict(env, QT_STYLE_OVERRIDE='Windows') if probe else env
            target = NativeWindow(stack, case.target.parent.name, ['/usr/bin/pcmanfm-qt', str(case.target.parent)], recipient_env, root)
            # Keep the previous menu's pointer location out of the next target.
            # Otherwise pointer leave may redraw it before native drag enter.
            if not probe:
                target.place(590, 120, 600, 420)
            else:
                target.place(590, 64, 600, 310)
            source = NativeWindow(stack, 'K3 URI source', ['/usr/bin/python3','-I',str(Path(__file__).absolute()),
                                                         '--offer', str(count)], env, root, events)
            source.place(64, 120, 480, 360)
            reader = runpy.run_path('/usr/share/doc/k3-ocu-lxqt/semantic.py')['Reader'](address, target.proc)
            stack.callback(reader.close)

            def decide(src, dst):
                time.sleep(2.1)
                case.verify(False)
                for win in (source, target):
                    view = win.current()
                    if view['content'] != win.box or view['activated'] != (win is source):
                        raise RuntimeError('focus or geometry changed')
                return 240, 180, 435, 210 if probe else 270

            if drag_between(source.client, target.client, decide, focus_destination=True) != 'queued':
                raise RuntimeError('unconfirmed drag')
            print('PASS: native copy drag acknowledged', flush=True)
            time.sleep(1.5)
            source.current()
            if not target.current()['activated']:
                raise RuntimeError('recipient focus not confirmed')
            case.verify(False)
            semantic_copy(reader, target, case)
            if conflict:
                # Let the progress and conflict surfaces settle before binding.
                time.sleep(2.2)
                case.verify()
                try:
                    cancel_conflict(api, reader, target, case)
                finally:
                    case.verify()
                    print('PASS: collision identities and bytes intact', flush=True)
            else:
                end = time.monotonic() + 10
                while time.monotonic() < end:
                    try:
                        case.verify(True)
                        break
                    except (FileNotFoundError, RuntimeError):
                        time.sleep(.1)
            time.sleep(.4)
            print('Post-drop: source=%d target=%d incoming=%d outgoing=%d' % (
                case.source.exists(), case.target.exists(), len(list(case.source.parent.iterdir())),
                len(list(case.target.parent.iterdir()))), flush=True)
            target.current()
            case.verify(not conflict)
        case.verify(not conflict)
        print('PASS: conflict cancelled, both originals intact' if conflict else
              'PASS: independent copy, alternate style', flush=True)


if __name__ == '__main__':
    signal.alarm(85)
    if sys.argv[1:] == ['--offer', 'tree']:
        offer_file('tree')
    elif sys.argv[1:] in (['--offer', '1'], ['--offer', '3']):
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
