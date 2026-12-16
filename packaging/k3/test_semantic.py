"""Offline copy_point menu semantics checks; no display, D-Bus or board."""
import runpy
import unittest
from pathlib import Path

copy_point = runpy.run_path(str(Path(__file__).with_name('semantic.py')))['copy_point']

SIZE = (200, 140)
ALL = 0xFFFFFFFF
ENABLED = 1 << 8
MENU_MISMATCH = 'menu identity or size mismatch'
ITEM_MISMATCH = 'unexpected menu semantics'


def state(word=ALL):
    return [word, 0]


def item(kind, label, rect, flags=ALL):
    return kind, label, state(flags), rect


def snapshot(parent_state=ALL, box=None, rows=None):
    parent = ('popup menu', '', state(parent_state), box or (0, 0, *SIZE))
    if rows is None:
        rows = [('/copy', item('menu item', 'Copy here', (10, 10, 160, 30))),
                ('/sep', item('separator', '', (10, 40, 160, 4))),
                ('/cancel', item('menu item', 'Cancel', (10, 50, 160, 30)))]
    return 'root', parent, rows


class CopyPoint(unittest.TestCase):
    def test_accepts_expected_menu(self):
        self.assertEqual(copy_point(snapshot(), SIZE), (90, 25))

    def test_rejects_bad_menu(self):
        rows = list(snapshot()[2])
        rows[2] = rows[0][0], rows[2][1]
        cases = {
            'ambiguous': snapshot(rows=rows),
            'wrong-size': snapshot(box=(0, 0, SIZE[0], SIZE[1] + 1)),
            'disabled': snapshot(parent_state=ALL ^ ENABLED),
        }
        for name, snap in cases.items():
            with self.subTest(case=name), self.assertRaisesRegex(RuntimeError, MENU_MISMATCH):
                copy_point(snap, SIZE)

    def test_rejects_bad_items(self):
        cases = {
            'overlap': (2, item('menu item', 'Cancel', (10, 40, 160, 30))),
            'out-of-bounds': (0, item('menu item', 'Copy here', (100, 10, 160, 30))),
            'negative-origin': (0, item('menu item', 'Copy here', (-1, 10, 160, 30))),
            'zero-size': (0, item('menu item', 'Copy here', (10, 10, 0, 30))),
            'wrong-label': (0, item('menu item', 'Copy', (10, 10, 160, 30))),
            'disabled': (0, item('menu item', 'Copy here', (10, 10, 160, 30), ALL ^ ENABLED)),
        }
        for name, (index, bad) in cases.items():
            rows = list(snapshot()[2])
            rows[index] = rows[index][0], bad
            with self.subTest(case=name), self.assertRaisesRegex(RuntimeError, ITEM_MISMATCH):
                copy_point(snapshot(rows=rows), SIZE)


class Conflict(unittest.TestCase):
    def test_cancel_only(self):
        cancel = runpy.run_path(str(Path(__file__).with_name('semantic.py')))['cancel_point']
        parent = item('dialog', '', (0, 0, 400, 300))
        buttons = [(str(i), item('push button', name, (i*100, 250, 90, 30)))
                   for i, name in enumerate(('Overwrite', 'Skip', 'Rename', 'Cancel'))]
        self.assertEqual(cancel(('root', parent, buttons), (400, 300)), (345, 265))
        for name, bad in [('duplicate', item('push button', 'Cancel', (100, 250, 90, 30))),
                          ('overlap', item('push button', 'Skip', (300, 250, 90, 30))),
                          ('bounds', item('push button', 'Skip', (380, 250, 90, 30)))]:
            altered = list(buttons)
            altered[1] = ('1', bad)
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                cancel(('root', parent, altered), (400, 300))
        for flags in (ALL ^ 2, ALL ^ (1 << 21), ALL ^ ENABLED):
            with self.assertRaises(RuntimeError):
                cancel(('root', item('dialog', '', (0, 0, 400, 300), flags), buttons), (400, 300))
        with self.assertRaises(RuntimeError):
            cancel(('root', parent, buttons[-1:]), (400, 300))


if __name__ == '__main__':
    unittest.main()
