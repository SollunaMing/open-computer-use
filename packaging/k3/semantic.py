"""Read only the AT-SPI connection owned by the fixture recipient."""


class Reader:
    def __init__(self, address, proc):
        from gi.repository import Gio, GLib
        self.GLib = GLib
        flags = Gio.DBusConnectionFlags
        self.conn = Gio.DBusConnection.new_for_address_sync(address,
            flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        self.proc = proc
        matches = [n for n in self.bus('ListNames')[0] if n.startswith(':') and
                   self.bus('GetConnectionUnixProcessID', '(s)', (n,))[0] == proc.pid]
        if len(matches) != 1 or proc.poll() is not None:
            raise RuntimeError('recipient accessibility identity unavailable')
        self.owner, = matches
        self.events = set()
        def collect(conn, sender, path, interface, member, params):
            if sender == self.owner and len(self.events) < 160:
                self.events.add(path)
        self.subscription = self.conn.signal_subscribe(self.owner, 'org.a11y.atspi.Event.Object',
            None, None, None, Gio.DBusSignalFlags.NONE, collect)
        registry = ('org.a11y.atspi.Registry', '/org/a11y/atspi/registry')
        xml = self.call(*registry, 'org.freedesktop.DBus.Introspectable', 'Introspect')[0]
        iface = 'org.a11y.atspi.Registry'
        args = Gio.DBusNodeInfo.new_for_xml(xml).lookup_interface(iface).lookup_method('RegisterEvent').in_args
        sig = '(' + ''.join(arg.signature for arg in args) + ')'
        if sig != '(sass)':
            raise RuntimeError('scoped events unavailable')
        for event in ('object:state-changed', 'object:children-changed'):
            self.call(*registry, iface, 'RegisterEvent', sig, (event, [], self.owner)[:len(args)])

    def close(self):
        self.conn.signal_unsubscribe(self.subscription)
        self.conn.close_sync(None)

    def call(self, name, path, interface, method, signature=None, args=()):
        params = self.GLib.Variant(signature, args) if signature else None
        return self.conn.call_sync(name, path, interface, method, params, None, 0, 800, None).unpack()

    def bus(self, method, *args):
        return self.call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', method, *args)

    def get(self, path, method, *args):
        return self.call(self.owner, path, 'org.a11y.atspi.Accessible', method, *args)[0]

    def children(self, path):
        items = self.get(path, 'GetChildren')
        if len(items) > 128 or any(n != self.owner for n, _ in items):
            raise RuntimeError('unexpected accessible children')
        return [p for _, p in items]

    def describe(self, path):
        role = self.get(path, 'GetRoleName')
        label = self.call(self.owner, path, 'org.freedesktop.DBus.Properties', 'Get', '(ss)',
                          ('org.a11y.atspi.Accessible', 'Name'))[0]
        state = self.get(path, 'GetState')
        box = self.call(self.owner, path, 'org.a11y.atspi.Component', 'GetExtents', '(u)', (1,))[0]
        return role, label, state, box

    def menu(self):
        ctx = self.GLib.MainContext.default()
        for _ in range(500):
            if not ctx.iteration(False):
                break
        else:
            raise RuntimeError('event backlog')
        if self.proc.poll() is not None or len(self.events) >= 160:
            raise RuntimeError('recipient unavailable')
        menus = [p for p in self.events if self.get(p, 'GetRoleName') == 'popup menu']
        if len(menus) != 1:
            raise RuntimeError('ambiguous popup')
        path, = menus
        return path, self.describe(path), [(p, self.describe(p)) for p in self.children(path)]

    def dialog(self):
        roots = self.children('/org/a11y/atspi/accessible/root')
        active = [p for p in roots if self.get(p, 'GetState')[0] & 2]
        if len(active) != 1 or self.proc.poll() is not None:
            raise RuntimeError('no unique active recipient')
        root, = active
        parent = self.describe(root)
        if parent[0] != 'dialog':
            raise RuntimeError('not a dialog')
        queue = [(root, 0)]
        seen = set()
        buttons = []
        while queue:
            path, depth = queue.pop(0)
            if path in seen or depth > 12 or len(seen) >= 128:
                raise RuntimeError('ambiguous dialog tree')
            seen.add(path)
            role = self.get(path, 'GetRoleName')
            if role == 'push button':
                buttons.append((path, self.describe(path)))
            queue.extend((p, depth+1) for p in self.children(path))
        return root, parent, buttons


def cancel_point(snapshot, size):
    _, (role, _, state, rect), buttons = snapshot
    mask = (1 << 8) | (1 << 24) | (1 << 25) | (1 << 30)
    if (role != 'dialog' or rect != (0, 0, *size) or state[0] & (mask | 2) != (mask | 2)
            or not state[0] & (1 << 21) or len(buttons) != 4 or len({p for p, _ in buttons}) != 4):
        raise RuntimeError('conflict dialog not bound')
    names = [item[1] for _, item in buttons]
    if any(names.count(name) != 1 for name in ('Cancel', 'Overwrite', 'Rename')):
        raise RuntimeError('unexpected conflict actions')
    boxes = []
    for _, (kind, name, flags, (x, y, w, h)) in buttons:
        if (kind != 'push button' or min(x, y) < 0 or min(w, h) <= 0 or x+w > size[0] or y+h > size[1]
                or any(x < r and x+w > l and y < b and y+h > t for l, t, r, b in boxes)):
            raise RuntimeError('invalid conflict geometry')
        boxes.append((x, y, x+w, y+h))
        if name == 'Cancel':
            if flags[0] & mask != mask or flags[1] & 128:
                raise RuntimeError('unsafe cancel action')
            point = x+w//2, y+h//2
    return point


def copy_point(snapshot, size):
    _, parent, rows = snapshot
    role, _, state, box = parent
    mask = (1 << 8) | (1 << 24) | (1 << 25) | (1 << 30)
    if (role != 'popup menu' or box != (0, 0, *size) or state[0] & mask != mask
            or len(rows) != 3 or len({p for p, _ in rows}) != 3):
        raise RuntimeError('menu identity or size mismatch')
    expected = [('menu item', 'Copy here'), ('separator', ''), ('menu item', 'Cancel')]
    bottom = 0
    for (_, item), pair in zip(rows, expected):
        kind, label, flags, (x, y, w, h) = item
        if ((kind, label) != pair or min(x, y) < 0 or min(w, h) <= 0 or y < bottom
                or x+w > size[0] or y+h > size[1] or kind == 'menu item' and flags[0] & mask != mask):
            raise RuntimeError('unexpected menu semantics')
        bottom = y+h
    x, y, w, h = rows[0][1][3]
    return x+w//2, y+h//2
