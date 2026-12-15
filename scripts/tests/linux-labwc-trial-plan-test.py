"""Check all 30 rendered argument sets against the actual SDDM probe parser."""

import hashlib
import json
import os
from pathlib import Path
import runpy
from unittest.mock import Mock, patch
import shlex
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
api = runpy.run_path(str(ROOT / 'scripts/linux-labwc-trial-plan.py'))
probe = runpy.run_path(str(ROOT / 'scripts/linux-labwc-sddm-probe.py'))['main']
params = dict(payload=Path('/var/lib/k3-ocu-sandbox/tools/replay'),
              result=Path('/var/lib/k3-ocu-sandbox/state/replay'),
              state=Path('/var/lib/k3-ocu-sandbox/state'), config=Path('/var/lib/k3-ocu-sandbox/config'),
              ocr=Path('/var/lib/k3-ocu-sandbox/tools/ocr'), calc_libs=Path('/usr/lib/python3/dist-packages'),
              host='192.168.56.165', peer='192.168.56.52', port=47800)


class TrialPlanTest(unittest.TestCase):
    def test_every_slot_is_accepted_by_the_production_parser(self):
        for task in api['TASKS']:
            for slot in (1, 2, 3):
                with self.subTest(task=task, slot=slot):
                    plan = api['plan'](task, slot, **params)
                    run = Mock(return_value=0)
                    with (patch.dict(probe.__globals__, probe=run), patch.object(sys, 'argv', ['probe', *plan['probe_args']]),
                          patch.dict(os.environ, plan['environment']), patch.object(os, 'geteuid', return_value=994),
                          patch('signal.signal')):
                        self.assertEqual(probe(), 0)
                    args = run.call_args.args[2]
                    task_flag = {'sort': 'calc_profit', 'profit': 'calc_profit', 'totals': 'calc_profit',
                                 'invoice': 'calc_invoice', 'export': 'calc_export', 'folder': 'bookmark'}.get(task, task)
                    self.assertEqual(getattr(args, task_flag + '_trial'), slot)
                    self.assertTrue(args.compositor_audit and args.headless_keyboard_fixture and args.pcmanfm_copy)
                    self.assertEqual(args.result, params['result'] / 'ready.json')
                    self.assertNotIn('--no-sandbox', plan['launch_argv'])

    def test_prepares_a_flat_sibling_payload_and_refuses_reuse(self):
        world = ROOT / 'OSWorld-V2'
        if not world.is_dir():
            world = ROOT.parent / 'OSWorld-V2'
        with tempfile.TemporaryDirectory(dir='/var/tmp') as tmp:
            total = Path(tmp)
            dest = total / 'new-payload'
            desc = api['plan']('export', 2, **dict(params, payload=dest, result=total / 'new-result'))
            api['prepare'](dest, desc, world)
            on_disk = json.loads((dest / 'trial-plan.json').read_bytes())
            self.assertEqual(on_disk, desc)
            for name, digest in on_disk['payload_sha256'].items():
                self.assertEqual(hashlib.sha256((dest / name).read_bytes()).hexdigest(), digest)
            self.assertTrue((dest / 'linux-labwc-session.py').is_file())
            self.assertTrue((dest / 'labwc_export_fixture.py').is_file())
            self.assertEqual(shlex.split((dest / 'launch.sh').read_text().splitlines()[-1]),
                             ['exec', *desc['launch_argv']])
            self.assertFalse((total / 'new-result').exists())
            with self.assertRaisesRegex(ValueError, 'must be new'):
                api['prepare'](dest, desc, world)

    def test_rejects_unscoped_paths_and_relay_endpoints(self):
        for overrides in (dict(result=params['payload'] / 'result'), dict(ocr=Path('/ok/../elsewhere')),
                          dict(port=True), dict(host='8.8.8.8'), dict(host=params['peer']),
                          dict(release='candidate\n-bad')):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                api['plan']('copies', 1, **dict(params, **overrides))


if __name__ == '__main__':
    unittest.main()
