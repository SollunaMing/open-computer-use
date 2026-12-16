"""No display, D-Bus or applications required."""
import os
from pathlib import Path
import runpy
import tempfile
import unittest

from unittest.mock import Mock, patch

host = runpy.run_path(str(Path(__file__).with_name('file-client.py')))
Fixture = host['Fixture']


class PopupConfirmation(unittest.TestCase):
    def setUp(self):
        self.window = Mock(box=(10, 20, 600, 420))
        self.window.current.return_value = {'content': self.window.box, 'activated': True}
        self.window.client._capture.return_value = ('parent', None)
        self.request = self.window.client._request
        self.request.side_effect = [dict(isError=False, content=[{}, {'data': 'YWJj'}],
                                         structuredContent={'popup_observation_id': 'once'}),
                                    dict(isError=True)]

    def test_unrecognized_image_no_click(self):
        self.assertRaisesRegex(RuntimeError, 'unrecognized', host['confirm_copy'], self.window, Mock())
        self.request.assert_called_once_with('observe_window_popup_for_click', observation_id='parent')

    def test_inactive_no_observation(self):
        self.window.current.return_value['activated'] = False
        self.assertRaises(RuntimeError, host['confirm_copy'], self.window, Mock())
        self.request.assert_not_called()

    def test_uncertain_click_not_replayed(self):
        with patch('hashlib.sha256') as digest:
            digest.return_value.hexdigest.return_value = 'a2a3402265b1db5e8d466dc692c754af754281cbef079006be9aa6e0ba6cfed8'
            self.assertRaisesRegex(RuntimeError, 'not acknowledged', host['confirm_copy'], self.window, Mock())
        self.assertEqual(self.request.call_count, 2)
        self.request.assert_called_with('click_window_popup', popup_observation_id='once', x=65, y=21)


class CopyEvidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Fixture(Path(tmp.name))
        self.src, self.dst = self.case.source, self.case.target
        self.case.verify(False)

    def test_independent_copy(self):
        self.dst.write_bytes(self.src.read_bytes())
        self.case.verify(True)
        self.assertRaises(RuntimeError, self.case.verify, False)

    def test_missing(self):
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_moved(self):
        self.src.rename(self.dst)
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_same_length_wrong_data(self):
        self.dst.write_bytes(bytes(self.src.stat().st_size))
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_hard_link(self):
        self.dst.hardlink_to(self.src)
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_symlink(self):
        self.dst.symlink_to(self.src)
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_fifo(self):
        os.mkfifo(self.dst)
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_replaced_source(self):
        self.src.rename(self.dst)
        self.src.write_bytes(self.dst.read_bytes())
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_extra_output(self):
        self.dst.write_bytes(self.src.read_bytes())
        (self.dst.parent / '.extra').touch()
        self.assertRaises(RuntimeError, self.case.verify, True)

    def test_replaced_directory(self):
        self.dst.parent.rename(self.dst.parent.with_name('old'))
        self.dst.parent.mkdir()
        self.assertRaises(RuntimeError, self.case.verify, False)


if __name__ == '__main__':
    unittest.main()
