"""Offline tests for the release preflight. No binary under test is executed."""

import hashlib
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


abi = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'linux-labwc-abi.py'))


class StaticPreflightTest(unittest.TestCase):
    def test_bad_pin_rejected_before_readelf(self):
        preflight = abi['preflight']
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / 'candidate'
            program.write_bytes(b'candidate')
            def unexpected(*args):
                self.fail('readelf called before digest verification')
            with patch.dict(preflight.__globals__, inspect=unexpected):
                for invalid in (None, '', '0' * 64, 'A' * 64):
                    with self.subTest(pin=invalid), self.assertRaises(ValueError):
                        preflight(program, Path(tmp), {}, invalid)

    def test_program_change_during_inspection_rejected(self):
        preflight = abi['preflight']
        reference = {'liba.so': abi['fingerprint']({'plain'})}
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / 'candidate'
            program.write_bytes(b'initial')
            digest = hashlib.sha256(b'initial').hexdigest()

            def changed(path):
                path.write_bytes(b'changed')
                return {('plain', None)}

            with patch.dict(preflight.__globals__, inspect=lambda *_: {'liba.so': {'plain'}},
                            requirements=changed):
                with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
                    preflight(program, Path(tmp), reference, digest)

    def test_shared_version_label_does_not_override_provider_index(self):
        versions = '''
Version needs section '.gnu.version_r' contains 2 entries:
  000000: Version: 1  File: liba.so  Cnt: 1
  0x0010:   Name: ABI_1  Flags: none  Version: 2
  0x0020: Version: 1  File: libb.so  Cnt: 1
  0x0030:   Name: ABI_1  Flags: none  Version: 8
'''
        rows = '''
  1: 0000000 0 FUNC GLOBAL DEFAULT UND draw@ABI_1 (8)
  2: 0000000 0 FUNC GLOBAL DEFAULT UND fill@ABI_1 (2)
  3: 0000000 0 FUNC GLOBAL DEFAULT UND plain
'''
        read = abi['requirements']
        with patch.dict(read.__globals__, elf=lambda _, opt: versions if opt == '--version-info' else rows):
            required = read('sample')
        self.assertEqual(required, {('draw@ABI_1', 'libb.so'), ('fill@ABI_1', 'liba.so'), ('plain', None)})
        libs = {'liba.so': {'draw@@ABI_1', 'fill@@ABI_1'}, 'libb.so': {'plain'}}
        reference = {name: abi['fingerprint'](entries) for name, entries in libs.items()}
        result = abi['compare'](required, libs, reference)
        self.assertEqual(result['missing_from_local_libraries'], ['libb.so:draw@ABI_1'])
        self.assertEqual(result['not_confirmed_by_matching_sets'], ['libb.so:draw@ABI_1'])
        libs['libb.so'].add('draw@@ABI_1')
        result = abi['compare'](required, libs, reference)
        self.assertEqual(result['missing_from_local_libraries'], [])
        self.assertIn('libb.so:draw@ABI_1', result['not_confirmed_by_matching_sets'])

    def test_reject_ambiguous_or_unresolved_version_indices(self):
        header = '  000000: Version: 1  File: liba.so  Cnt: 1\n'
        entry = '  0x0010:   Name: ABI_1  Flags: none  Version: 2\n'
        read = abi['requirements']
        for symbol, versions in [('draw@ABI_1 (2)', ''), ('draw@ABI_1 (2)', entry),
                                 ('draw@ABI_1 (2)', header + entry + entry),
                                 ('draw@ABI_1 (8)', header + entry),
                                 ('draw@ABI_2 (2)', header + entry),
                                 ('draw@ABI_1', header + entry)]:
            rows = '  1: 0000000 0 FUNC GLOBAL DEFAULT UND ' + symbol
            with self.subTest(symbol=symbol, versions=versions), patch.dict(
                    read.__globals__, elf=lambda _, opt: versions if opt == '--version-info' else rows):
                with self.assertRaises(ValueError):
                    read('sample')

    def test_version_binding(self):
        exported = abi['provided']({'draw@@DRAW_2', 'draw@DRAW_1', 'plain'})
        self.assertEqual(exported, {'draw', 'draw@DRAW_2', 'draw@DRAW_1', 'plain'})
        self.assertNotIn('draw', abi['provided']({'draw@DRAW_1'}))
        self.assertNotIn('draw@DRAW_3', exported)

    def test_changed_exports_are_not_evidence(self):
        libs = {'liba.so': {'draw@@DRAW_2'}, 'libb.so': {'plain'}}
        reference = {key: abi['fingerprint'](names) for key, names in libs.items()}
        needed = {('draw@DRAW_2', 'liba.so'), ('plain', None)}
        report = abi['compare'](needed, libs, reference)
        self.assertEqual(report['not_confirmed_by_matching_sets'], [])
        self.assertEqual(report['versioned_globals'], 1)
        libs['liba.so'].add('extra')
        report = abi['compare'](needed, libs, reference)
        self.assertEqual(report['changed_export_sets'], ['liba.so'])
        self.assertEqual(report['missing_from_local_libraries'], [])
        self.assertEqual(report['not_confirmed_by_matching_sets'], ['liba.so:draw@DRAW_2'])

    def test_wrong_version_is_missing_even_with_matching_inventory(self):
        exports = {'liba.so': {'draw@@DRAW_2'}}
        reference = {'liba.so': abi['fingerprint'](exports['liba.so'])}
        report = abi['compare']({('draw@DRAW_3', 'liba.so')}, exports, reference)
        self.assertEqual(report['missing_from_local_libraries'], ['liba.so:draw@DRAW_3'])
        self.assertEqual(report['not_confirmed_by_matching_sets'], ['liba.so:draw@DRAW_3'])

    def test_incomplete_or_duplicate_inventory(self):
        line = 'liba.so 2 ' + 'a' * 64
        for rows in ([line, line], [line[:-1]], ['liba.so 0 ' + 'a' * 64], ['bad row']):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                abi['read_inventory'](rows)
        with self.assertRaises(ValueError):
            abi['compare']({('fn', None)}, {'liba.so': {'fn'}}, {})

    def test_only_required_imports_and_visible_exports(self):
        rows = '''
  1: 0000010 8 FUNC GLOBAL DEFAULT UND draw@DRAW_2 (3)
  2: 0000010 8 FUNC WEAK DEFAULT UND optional
  3: 0000010 8 FUNC GLOBAL DEFAULT 4 draw@@DRAW_2
  4: 0000010 8 FUNC GLOBAL HIDDEN 4 private
  5: 0000010 8 FUNC WEAK PROTECTED 4 plain
  6: 0000010 8 FUNC LOCAL DEFAULT 4 internal
'''
        symbols = abi['symbols']
        versions = 'File: liba.so  Cnt: 1\nName: DRAW_2  Flags: none  Version: 3'
        with patch.dict(symbols.__globals__, elf=lambda _, opt: versions if opt == '--version-info' else rows):
            self.assertEqual(abi['requirements']('sample'), {('draw@DRAW_2', 'liba.so')})
            self.assertEqual(symbols('sample'), {'draw@@DRAW_2', 'plain'})

    def test_no_embedded_runtime_search_path(self):
        inspect = abi['inspect']
        for key in ('RPATH', 'RUNPATH'):
            with self.subTest(key=key), patch.dict(inspect.__globals__, check_arch=lambda _: None,
                                                   elf=lambda *_: f'({key}) [/tmp]'):
                with self.assertRaisesRegex(ValueError, 'search path'):
                    inspect(Path('candidate'), Path('libraries'))


if __name__ == '__main__':
    unittest.main()
