"""Login entry point. No host configuration means no control channels."""
import os
from pathlib import Path
import runpy
import stat
from types import SimpleNamespace


def trusted_client(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    parent = path.parent.lstat()
    if (not path.is_absolute() or path.resolve(strict=True) != path
            or not stat.S_ISREG(info.st_mode) or not stat.S_ISDIR(parent.st_mode)
            or info.st_uid != os.geteuid() or parent.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700 or parent.st_mode & 0o077):
        raise ValueError('expected a private, user-owned client and directory (0700)')
    return path


def main():
    if os.geteuid() == 0:
        raise ValueError('requires an unprivileged desktop login')
    env = os.environ
    env.update(XDG_CURRENT_DESKTOP='LXQt:labwc:wlroots', QT_QPA_PLATFORM='wayland',
               QT_QPA_PLATFORMTHEME='lxqt', QT_ACCESSIBILITY='1', XDG_MENU_PREFIX='lxqt-')
    env.setdefault('DBUS_SESSION_BUS_ADDRESS', 'unix:path=' + env['XDG_RUNTIME_DIR'] + '/bus')
    root = Path(env.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    client = trusted_client(root / 'k3-ocu' / 'client')
    if client is None:
        os.execv('/usr/lib/k3-ocu/labwc', ['labwc', '-S', '/usr/bin/lxqt-session'])
    env['OPEN_COMPUTER_USE_ACTION_READ_BACK'] = '0'
    launcher = runpy.run_path('/usr/lib/k3-ocu/linux-labwc-session.py')
    return launcher['run'](SimpleNamespace(desktop=True, client=client, keyboard=True, lxqt_session=True))


if __name__ == '__main__':
    raise SystemExit(main())
