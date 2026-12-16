"""A missing or misattributed packet must not produce clean audit evidence."""

import os
import runpy
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from k3_compositor_audit import audit_socketpair, drain_socket, validate

finish_audit = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'linux-labwc-sddm-probe.py'))['finish_audit']


def packet(seq, kind, view=0, client=0, sender=20):
    return f'K3AUDIT1\t{seq}\t{sender}\t{kind}\t{view}\t{client}'.encode()


class AuditTest(unittest.TestCase):
    def check(self, records, complete=True):
        return validate(records, compositor_pid=20, targets={(0, 42)}, collector_complete=complete)

    def test_zero_view_id_is_a_valid_target(self):
        out = self.check([packet(1, 'begin'), packet(2, 'capture', 0, 42),
                          packet(3, 'key', 0, 42), packet(4, 'end')])
        self.assertTrue(out['audit_complete'])
        self.assertEqual((out['wrong_inputs'], out['unrelated_captures']), (0, 0))

    def test_scroll_counts_as_targeted_input(self):
        out = self.check([packet(1, 'begin'), packet(2, 'capture', 0, 42),
                          packet(3, 'scroll', 0, 42), packet(4, 'scroll', 1, 42), packet(5, 'end')])
        self.assertTrue(out['audit_complete'])
        self.assertEqual((out['input_events'], out['wrong_inputs']), (2, 1))

    def test_text_is_attributed_without_recording_content(self):
        records = [packet(1, 'begin'), packet(2, 'capture', 0, 42),
                   packet(3, 'text', 0, 42), packet(4, 'end')]
        out = self.check(records)
        self.assertTrue(out['audit_complete'])
        self.assertEqual((out['input_events'], out['wrong_inputs']), (1, 0))
        records[2] += b'\tcontent'
        self.assertFalse(self.check(records)['audit_complete'])

    def test_other_view_pid_or_unknown_recipient_counts_as_violation(self):
        out = self.check([packet(1, 'begin'), packet(2, 'capture', 9, 42),
                          packet(3, 'click', 0, 43), packet(4, 'drag', 0, 0), packet(5, 'end')])
        self.assertTrue(out['audit_complete'])
        self.assertEqual((out['wrong_inputs'], out['unrelated_captures']), (2, 1))

    def test_dropped_or_misattributed_packet_is_incomplete(self):
        for middle in (packet(4, 'capture', 0, 42), packet(2, 'capture', 0, 42, sender=21),
                       packet(2, 'capture', 0, 42) + b'\n', packet(2, 'begin')):
            self.assertFalse(self.check([packet(1, 'begin'), middle, packet(3, 'end')])['audit_complete'])

    def test_begin_end_without_operation_not_sufficient(self):
        self.assertFalse(self.check([packet(1, 'begin'), packet(2, 'end')])['audit_complete'])

    def test_partial_collector_never_upgrades_audit(self):
        records = [packet(1, 'begin'), packet(2, 'capture', 0, 42),
                   packet(3, 'key', 0, 42)]
        self.assertFalse(self.check(records)['audit_complete'])
        self.assertFalse(self.check(records + [packet(4, 'end')], complete=False)['audit_complete'])

    def test_probe_retains_audit_of_operations_before_fixture_failure(self):
        records = [packet(1, 'begin'), packet(2, 'capture', 0, 42),
                   packet(3, 'key', 0, 42), packet(4, 'end')]
        for code, target, expected in ((0, (0, 42), True), (1, (0, 42), False), (0, None, False)):
            with self.subTest(code=code, target=target):
                proc = Mock(**{'wait.return_value': code})
                future = Mock(**{'result.return_value': (records, True)})
                audit = finish_audit(proc, {'future': future, 'compositor_pid': 20,
                                            'targets': {target} if target is not None else set()}, validate)
                proc.stdin.close.assert_called_once()
                self.assertIs(audit['audit_complete'], expected)
                self.assertEqual((audit['capture_events'], audit['input_events']), (1, 1))

    def test_probe_audits_two_sequential_independently_registered_windows(self):
        records = [packet(1, 'begin'), packet(2, 'capture', 0, 42), packet(3, 'key', 0, 42),
                   packet(4, 'capture', 1, 43), packet(5, 'click', 1, 43), packet(6, 'end')]
        proc = Mock(**{'wait.return_value': 0})
        future = Mock(**{'result.return_value': (records, True)})
        audit = finish_audit(proc, {'future': future, 'compositor_pid': 20,
                                    'targets': {(0, 42), (1, 43)}}, validate)
        self.assertTrue(audit['audit_complete'])
        self.assertEqual((audit['registered_targets'], audit['wrong_inputs'], audit['unrelated_captures']), (2, 0, 0))

    def test_shutdown_timeout_does_not_claim_complete_audit(self):
        proc = Mock(**{'wait.side_effect': subprocess.TimeoutExpired('labwc', 12)})
        audit = finish_audit(proc, {}, validate)
        self.assertFalse(audit['audit_complete'])

    def test_kernel_credentials_and_eof(self):
        reader, writer = audit_socketpair()
        with reader, writer:
            fd = writer.fileno()
            code = ('import os,socket,sys; '
                    's=socket.socket(fileno=int(sys.argv[1])); s.send(str(os.getpid()).encode()); s.close()')
            with subprocess.Popen([sys.executable, '-I', '-B', '-c', code, str(fd)], pass_fds=(fd,)) as child:
                writer.close()
                packets, complete = drain_socket(reader, child.pid, os.geteuid(), timeout=5)
                self.assertEqual(child.wait(timeout=5), 0)
                self.assertTrue(complete)
                self.assertEqual(packets, [str(child.pid).encode()])

    def test_inherited_socket_does_not_authorize_other_sender(self):
        reader, writer = audit_socketpair()
        with reader, writer:
            writer.send(packet(1, 'begin', sender=os.getpid()+1))
            writer.close()
            self.assertEqual(drain_socket(reader, os.getpid()+1, os.geteuid(), timeout=2), ([], False))

    def test_truncation_or_collector_overflow_invalidates_collection(self):
        for payload, limit in ((b'x' * 129, 4), (b'x', 0)):
            with self.subTest(limit=limit):
                reader, writer = audit_socketpair()
                with reader, writer:
                    writer.send(payload)
                    writer.close()
                    self.assertEqual(drain_socket(reader, os.getpid(), os.geteuid(), timeout=2, limit=limit),
                                     ([], False))


if __name__ == '__main__':
    unittest.main()
