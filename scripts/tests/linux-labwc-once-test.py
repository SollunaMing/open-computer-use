"""Test a one-use session selection with inert executables and a private root."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOL = Path(__file__).resolve().parents[1] / 'linux-labwc-once.py'


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class OnceTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(TOOL.is_file(), 'missing one-use session guard')
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='once-')))
        self.pair = self.root / 'releases' / 'test'
        self.pair.mkdir(parents=True, mode=0o700)
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir(mode=0o700)
        self.current = self.root / 'current'
        self.current.symlink_to('releases/test')
        self.labwc = self.pair / 'labwc'
        self.ocu = self.pair / 'open-computer-use'
        shutil.copy('/usr/bin/false', self.labwc)
        shutil.copy('/usr/bin/true', self.ocu)
        self.cmd = [sys.executable, '-B', str(TOOL), '--root', str(self.root)]
        self.arm = ['arm', '--release', 'test', '--labwc-sha256', digest(self.labwc),
                    '--ocu-sha256', digest(self.ocu)]
        self.launch = ['launch', '--config-dir', str(self.root), '--original',
                       '/usr/bin/printf', '%s', 'SYSTEM']
        self.env = dict(PATH='/usr/bin:/bin', HOME=str(self.root), XDG_RUNTIME_DIR=str(self.runtime),
                        DBUS_SESSION_BUS_ADDRESS=f'unix:path={self.runtime}/no-session',
                        TMPDIR=str(self.root), TMP=str(self.root), TEMP=str(self.root))
        self.state = self.root / '.labwc-once'

    def invoke(self, args, expected=0):
        result = subprocess.run(self.cmd + args, env=self.env, input='', capture_output=True,
                                text=True, timeout=8)
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        return result

    def original(self):
        self.assertEqual(self.invoke(self.launch).stdout, 'SYSTEM')

    def test_failure_consumed_before_start_and_next_launch_is_original(self):
        self.original()
        self.invoke(self.arm)
        result = self.invoke(self.launch, 1)
        self.assertIn('before readiness', result.stderr)
        self.assertNotIn('SYSTEM', result.stdout)
        self.assertEqual(self.state.stat().st_size, 0)
        self.original()
        self.assertEqual(os.readlink(self.current), 'releases/test')
        self.invoke(self.arm)
        self.invoke(self.launch, 1)
        self.original()

    def test_cancel_and_double_arm(self):
        self.invoke(self.arm)
        before = digest(self.state)
        self.invoke(self.arm, 1)
        self.assertEqual(digest(self.state), before)
        self.invoke(['cancel'])
        self.invoke(['cancel'])
        self.original()

    def test_unusable_original_does_not_consume_or_start(self):
        self.invoke(self.arm)
        before = digest(self.state)
        file = self.root / 'not-executable'
        file.touch(mode=0o600)
        for entry in ('relative', str(self.root / 'missing'), str(self.root), str(file)):
            with self.subTest(entry=entry):
                result = self.invoke(self.launch[:4] + [entry], 1)
                self.assertIn('original entry', result.stderr)
                self.assertEqual(digest(self.state), before)

    def test_keyboard_requires_opt_in_on_both_sides(self):
        self.invoke(self.arm + ['--keyboard'])
        self.original()
        self.assertEqual(self.state.stat().st_size, 0)
        self.invoke(self.arm)
        module = runpy.run_path(str(TOOL))
        args = argparse.Namespace(root=self.root, config_dir=self.root, original=['/usr/bin/false'],
                                  action='launch', keyboard=True)
        with patch.dict(module['execute'].__globals__['launcher'], run=lambda s: s.keyboard):
            self.assertIs(module['execute'](args), False)
            self.invoke(self.arm + ['--keyboard'])
            self.assertIs(module['execute'](args), True)
        self.original()

    def test_no_candidate_when_durable_consume_fails(self):
        self.invoke(self.arm)
        module = runpy.run_path(str(TOOL))
        args = argparse.Namespace(root=self.root, config_dir=self.root, original=['/usr/bin/false'],
                                  action='launch', keyboard=False)
        with patch.dict(module['execute'].__globals__['launcher'], run=lambda _: self.fail('unexpected launch')):
            with patch.object(os, 'fsync', side_effect=OSError('simulated flush failure')):
                with self.assertRaisesRegex(OSError, 'flush failure'):
                    module['execute'](args)
        self.original()

    @unittest.skipUnless(os.getenv('K3_TEST_LABWC') and os.getenv('K3_TEST_OCU'),
                         'requires explicit native test binaries')
    def test_real_pair_private_session_then_original(self):
        for target, name in ((self.labwc, 'K3_TEST_LABWC'), (self.ocu, 'K3_TEST_OCU')):
            source = Path(os.environ[name]).resolve(strict=True)
            self.assertTrue(source.is_file() and os.access(source, os.X_OK))
            self.assertEqual(target.resolve(strict=True).parent, self.pair)
            shutil.copyfile(source, target)
            target.chmod(0o700)
        config = self.root / 'config'
        config.mkdir(mode=0o700)
        (config / 'rc.xml').write_text('<labwc_config/>', encoding='utf-8')
        for name in ('autostart', 'shutdown', 'environment'):
            (config / name).touch()
        env = dict(self.env, WLR_BACKENDS='headless', WLR_RENDERER='pixman', WLR_HEADLESS_OUTPUTS='1',
                   XDG_CONFIG_HOME=str(config), XDG_CONFIG_DIRS=str(config), XDG_CACHE_HOME=str(self.root / 'cache'),
                   XDG_DATA_HOME=str(self.root / 'data'), OPEN_COMPUTER_USE_ACTION_READ_BACK='0',
                   LABWC_UPDATE_ACTIVATION_ENV='0', LANG='C.UTF-8')
        env.pop('DBUS_SESSION_BUS_ADDRESS')
        self.invoke(['arm', '--release', 'test', '--labwc-sha256', digest(self.labwc),
                     '--ocu-sha256', digest(self.ocu), '--keyboard'])
        launch = ['launch', '--config-dir', str(config), '--keyboard', *self.launch[3:]]
        cmd = ['dbus-run-session', '--', *self.cmd, *launch]
        with subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, start_new_session=True) as child:
            try:
                child.stdin.write(b'{"jsonrpc":"2.0","id":7,"method":"tools/list"}\n')
                child.stdin.flush()
                self.assertTrue(select.select([child.stdout], [], [], 15)[0], 'no MCP readiness response')
                response = json.loads(child.stdout.readline())
                self.assertEqual(response['id'], 7)
                tools = {tool['name']: tool for tool in response['result']['tools']}
                self.assertIn('observe_window', tools)
                self.assertIn('observation_id', tools['press_key']['inputSchema']['properties'])
                self.assertEqual(self.state.stat().st_size, 0)
                self.assertIn('active', self.invoke(self.launch, 1).stderr)
                self.assertIn('active', self.invoke(['cancel'], 1).stderr)
            finally:
                try:
                    child.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    if child.poll() is None:
                        os.killpg(child.pid, signal.SIGKILL)
                    child.wait(timeout=5)
                    raise
            self.assertEqual(child.returncode, 0)
        self.assertFalse(list((self.runtime / 'labwc').glob('views-*.json')))
        self.assertFalse(any(p.is_socket() for p in self.runtime.iterdir() if p.name.startswith('wayland-')))
        self.original()
        self.assertEqual(os.readlink(self.current), 'releases/test')

    def test_changed_pair_is_consumed_but_never_executed(self):
        self.invoke(self.arm)
        shutil.copy('/usr/bin/false', self.ocu)
        self.original()
        self.assertEqual(self.state.stat().st_size, 0)
        self.invoke(self.arm, 1)
        self.original()

    def test_changed_selector_not_retargeted(self):
        self.invoke(self.arm)
        alternate = self.root / 'releases' / 'other'
        shutil.copytree(self.pair, alternate)
        new = self.root / 'next'
        new.symlink_to('releases/other')
        self.assertEqual(self.current.parent.resolve(strict=True), self.root)
        self.assertEqual(os.readlink(self.current), 'releases/test')
        new.replace(self.current)
        self.original()
        self.assertEqual(self.state.stat().st_size, 0)
        self.assertEqual(os.readlink(self.current), 'releases/other')

    def test_damaged_expired_or_future_request_defaults_to_original(self):
        for kind in ('truncated', 'expired', 'future', 'command', 'duplicate'):
            with self.subTest(kind=kind):
                self.invoke(self.arm)
                data = json.loads(self.state.read_bytes())
                if kind == 'expired':
                    data['issued'] = 1
                elif kind == 'future':
                    data['issued'] += 5000
                elif kind == 'command':
                    data['original'] = '/usr/bin/false'
                raw = json.dumps(data)
                if kind == 'duplicate':
                    raw = '{"release":"other",' + raw[1:]
                if kind == 'truncated':
                    raw = raw[:15]
                self.state.write_text(raw, encoding='utf-8')
                self.original()
                self.assertEqual(self.state.stat().st_size, 0)

    def test_overlapping_launch_does_not_start_anything_or_consume(self):
        self.invoke(self.arm)
        before = digest(self.state)
        with self.state.open('rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.invoke(self.launch, 1).stdout, '')
            self.invoke(['cancel'], 1)
            self.assertEqual(digest(self.state), before)
        self.invoke(['cancel'])
        self.original()

    def test_unsafe_state_never_truncates_other_file(self):
        self.state.symlink_to(self.ocu)
        self.invoke(self.arm, 1)
        self.invoke(['cancel'], 1)
        self.original()
        self.assertEqual(digest(self.ocu), self.arm[-1])

    def test_crash_after_claim_leaves_no_second_attempt(self):
        self.invoke(self.arm)
        module = runpy.run_path(str(TOOL))
        args = argparse.Namespace(root=self.root, config_dir=self.root, original=['/usr/bin/false'], action='launch')

        def crash(session):
            self.assertEqual(self.state.stat().st_size, 0)
            self.assertEqual(session.expect_release, 'test')
            self.assertFalse(session.keyboard)
            raise SystemExit(71)

        with patch.dict(module['execute'].__globals__['launcher'], run=crash):
            with self.assertRaises(SystemExit) as caught:
                module['execute'](args)
            self.assertEqual(caught.exception.code, 71)
        self.original()


if __name__ == '__main__':
    unittest.main()
