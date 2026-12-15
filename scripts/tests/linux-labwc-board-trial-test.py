"""Exercise SDDM scope and acceptance of collected receipts without using a board."""

import json
from pathlib import Path
import runpy
import subprocess
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[2]
API = runpy.run_path(str(ROOT / 'scripts/linux-labwc-board-trial.py'))
TEMPLATE = '''[Theme]
Current=demo-theme
[General]
DisplayServer=wayland
GreeterEnvironment=QT_WAYLAND_SHELL_INTEGRATION=xdg-shell
[Wayland]
CompositorCommand=labwc
SessionDir=/run/a/sessions
[Autologin]
Session=k3-ocu-trial.desktop
User=k3ocutest
Relogin=false
[Users]
HideUsers=initer
'''


class BoardTrialTest(unittest.TestCase):
    def test_configuration_only_redirects_dedicated_trial(self):
        sessions = Path('/run/k3-replay-check/sessions')
        self.assertIn(b'SessionDir=/run/k3-replay-check/sessions\n', API['config_for'](TEMPLATE, sessions))
        for raw in (TEMPLATE.replace('k3ocutest', 'initer'), TEMPLATE.replace('Relogin=false', 'Relogin=true'),
                    TEMPLATE.replace('CompositorCommand=labwc', 'CompositorCommand=other'),
                    TEMPLATE.replace('Current=demo-theme', 'Current=a/b'), TEMPLATE + '\n[X11]\nEnable=true\n'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                API['config_for'](raw, sessions)

    def test_run_id_cannot_address_an_unrelated_service_or_path(self):
        for value in ('../unrelated', 'sshd.service', 'k3-replay-../other', 'k3-replay-;true', 'k3-replay-%i'):
            with self.assertRaises(ValueError):
                API['locations'](value)
        self.assertEqual(API['locations']('k3-replay-check')[2], 'k3-replay-check-rollback')
        subprocess.run(['/bin/sh', '-n'], input=API['ROLLBACK'], check=True, timeout=5)

    def test_receipt_requires_valid_audit_and_pid1_rollback_this_run(self):
        collect = API['collect']
        run_id = 'k3-replay-check'
        runtime, out, unit = API['locations'](run_id)
        receipts = {
            runtime / 'payload/trial-plan.json': {'task': 'export', 'trial': 1, 'result_directory': str(out)},
            out / 'ready.json': {'uid': 994, 'release': API['NEW'], 'keyboard_delegated': True},
            out / 'copy.json': {'file_check_passed': False,
                                'export_diagnostic_score': {'passed': True, 'reason': ''},
                                'audit': {'audit_complete': True, 'input_events': 1, 'capture_events': 2,
                                          'last_sequence': 5, 'wrong_inputs': 0, 'unrelated_captures': 0},
                                'operation_counts': {'press_key': 1}, 'operation_ms': [56]},
        }
        done = {'_PID': '1', 'UNIT': unit + '.service', 'JOB_RESULT': 'done', 'JOB_TYPE': 'start'}
        baseline = Mock()
        command = Mock(return_value=json.dumps(done))
        options = dict(check_baseline=baseline, cmd=command, trusted=Mock(), read=lambda p, *a, **k: json.dumps(receipts[p]).encode())
        with patch.dict(collect.__globals__, **options):
            self.assertTrue(collect(run_id)['passed'])
            baseline.assert_called_once_with()
            command.return_value = json.dumps(dict(done, UNIT='other.service'))
            with self.assertRaisesRegex(ValueError, 'rollback job'):
                collect(run_id)
            command.return_value = json.dumps(done)
            receipts[out / 'copy.json']['audit']['wrong_inputs'] = 1
            with self.assertRaisesRegex(ValueError, 'audit'):
                collect(run_id)
            receipts[out / 'copy.json']['audit']['wrong_inputs'] = 0
            del receipts[out / 'copy.json']['export_diagnostic_score']
            self.assertFalse(collect(run_id)['passed'])


if __name__ == '__main__':
    unittest.main()
