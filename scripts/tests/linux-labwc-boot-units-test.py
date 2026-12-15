"""Validate the rendered reboot guard without installing or enabling it."""

import hashlib
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
RENDER = runpy.run_path(str(ROOT / 'linux-labwc-boot-units.py'))['render']
ARGS = dict(trial='boot-trial-177', old_release='baseline', new_release='candidate',
            old_labwc='a' * 64, old_ocu='b' * 64, seconds=180)


class BootUnitsTest(unittest.TestCase):
    def test_timer_restarts_its_bound_when_activated_after_boot(self):
        units = RENDER(**ARGS)
        timer = units['k3-ocu-boot-trial-177-rollback.timer']
        self.assertIn('OnActiveSec=180s\n', timer)
        self.assertIn('WantedBy=timers.target\n', timer)
        self.assertIn('Unit=k3-ocu-boot-trial-177-rollback.service\n', timer)
        self.assertNotIn('sddm.service', timer)

    def test_guard_uses_exact_override_digest_and_compare_and_swap(self):
        units = RENDER(**ARGS)
        body = units['95-k3-ocu-trial.conf']
        self.assertEqual(body, '[Service]\nBindReadOnlyPaths=/var/lib/k3-ocu-trial/boot-trial-177/sddm.conf:/etc/sddm.conf\n')
        guard = units['k3-ocu-boot-trial-177-rollback.service']
        self.assertIn('ConditionPathExists=/var/lib/k3-ocu-trial/boot-trial-177/armed\n', guard)
        self.assertIn('/etc/systemd/system/sddm.service.d/95-k3-ocu-trial.conf ', guard)
        self.assertIn(hashlib.sha256(body.encode()).hexdigest(), guard)
        self.assertIn('--expect candidate --release baseline', guard)
        self.assertIn('--labwc-sha256 ' + 'a' * 64 + ' --ocu-sha256 ' + 'b' * 64, guard)
        self.assertNotIn('[Install]', guard)

    def test_rejects_injected_directives_and_unbounded_timer(self):
        for key, value in (
            ('trial', 'boot-trial-../outside'), ('trial', 'boot-trial-%i'),
            ('old_release', 'none'), ('old_release', 'candidate'),
            ('new_release', 'middle path'), ('new_release', 'a\nExecStart=/bin/true'),
            ('old_ocu', 'a' * 63), ('seconds', True), ('seconds', 59), ('seconds', 301),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                RENDER(**dict(ARGS, **{key: value}))

    @unittest.skipUnless(shutil.which('systemd-analyze'), 'systemd-analyze required')
    def test_systemd_accepts_generated_unit_pair(self):
        with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='k3-boot-units-') as tmp:
            files = []
            for name, content in RENDER(**ARGS).items():
                if name.endswith(('.timer', '.service')):
                    target = Path(tmp) / name
                    target.write_text(content, encoding='ascii')
                    files.append(target)
            subprocess.run(['systemd-analyze', 'verify', *files], check=True, timeout=20)


if __name__ == '__main__':
    unittest.main()
