"""Check that Calc readiness retries remain in the reported MCP timings."""

import sys
from hashlib import sha256
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_calc_fixture import (
    _add_sheet_shortcut, _calc_title_hints, _calc_title_pattern, _close_saved_profit, _profit_save_status, _ready,
    ORDER, UNICODE_PROBE, calc_unicode_keys, saved_order, saved_unicode_label, seed_profit_profile,
)
from labwc_mcp_client import NewDecisionRequired


probe = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'linux-labwc-sddm-probe.py'))
active_calc_child = probe['active_calc_child']
confirm_sheet2 = probe['confirm_sheet2']
original_calc_restored = probe['original_calc_restored']


class CalcReadinessTest(unittest.TestCase):
    def test_chinese_probe_key_sequence_has_fixed_scope(self):
        keys = calc_unicode_keys(UNICODE_PROBE)
        self.assertEqual(keys, ('Ctrl+Home', 'Right', 'Right', 'Right', 'F2',
                                'Shift+U', 'Shift++', '8', 'b', 'a', '2', 'Alt+x',
                                'End', 'Shift+U', 'Shift++', '5', '3', '5', '5', 'Alt+x', 'Return', 'Ctrl+s'))
        with self.assertRaises(ValueError):
            calc_unicode_keys('arbitrary input')

    def test_chinese_probe_requires_exact_d1_string_without_formula(self):
        def cell(value, extra=''):
            return f'<table:table-cell office:value-type="string" {extra}><text:p>{value}</text:p></table:table-cell>'

        with tempfile.TemporaryDirectory(dir='/var/tmp') as dirname:
            path = Path(dirname) / 'orders.ods'
            variants = [(cell(UNICODE_PROBE), True), (cell(UNICODE_PROBE[::-1]), False),
                        (cell(UNICODE_PROBE, 'table:formula="of:=1"'), False),
                        ('<table:table-cell/>' + cell(UNICODE_PROBE), False),
                        (cell(UNICODE_PROBE, 'table:number-columns-repeated="2"'), False)]
            for markup, matches in variants:
                with self.subTest(markup=markup):
                    with ZipFile(path, 'w') as archive:
                        archive.writestr('content.xml', ORDER.replace('</table:table-row>', markup+'\n</table:table-row>'))
                    self.assertIs(saved_unicode_label(path), matches)
                    self.assertEqual(saved_order(path), (1, 31, 31))

    def test_sort_accelerator_isolated_from_sheet_creation(self):
        ns = '{http://openoffice.org/2001/registry}'
        with tempfile.TemporaryDirectory(dir='/var/tmp') as temp:
            root = Path(temp)
            with self.assertRaisesRegex(ValueError, 'conflicting'):
                seed_profit_profile(root, sort_shortcut=True, add_sheet_shortcut=True)
            self.assertFalse((root / 'office').exists())
            profile = seed_profit_profile(root, sort_shortcut=True)
            items = ElementTree.parse(profile / 'user/registrymodifications.xcu').getroot()
            accelerators = [item for item in items if item.get(ns + 'path', '').startswith(
                '/org.openoffice.Office.Accelerators/')]
            item, = accelerators
            self.assertTrue(item.get(ns + 'path').endswith("['com.sun.star.sheet.SpreadsheetDocument']"))
            self.assertEqual({key.get(ns + 'name'): key.findtext('prop/value') for key in item.findall('node')},
                             {'F12_SHIFT': '.uno:SortAscending', 'F11_SHIFT': '.uno:SortDescending'})

    def test_confirmation_needs_matching_ax_and_unchanged_pixels(self):
        good = dict(editable_entries=1, focused_sheet2_fields=1, ok_buttons=1, cancel_buttons=1)
        visual = dict(name=True, ok=True, cancel=True)
        reader, arm = Mock(), Mock()
        for evidence, clues in ((dict(good, focused_sheet2_fields=0), visual),
                                (dict(good, editable_entries=True), visual),
                                (good, dict(visual, error=True))):
            with self.assertRaisesRegex(ValueError, 'clues did not match'):
                confirm_sheet2(reader, b'before', evidence, clues, arm)
        reader._capture.assert_not_called()
        reader._capture.return_value = ('fresh', b'changed', 10, 10)
        with self.assertRaisesRegex(ValueError, 'changed after inspection'):
            confirm_sheet2(reader, b'before', good, visual, arm)
        arm.assert_not_called()
        reader._request.assert_not_called()

    def test_confirmation_refusal_does_not_retry(self):
        good = dict(editable_entries=1, focused_sheet2_fields=1, ok_buttons=1, cancel_buttons=1)
        reader, arm = Mock(), Mock()
        reader._capture.return_value = ('fresh', b'before', 10, 10)
        reader._request.return_value = {'isError': True}
        with self.assertRaisesRegex(RuntimeError, 'no retry'):
            confirm_sheet2(reader, b'before', good, dict(name=True, ok=True, cancel=True), arm)
        arm.assert_called_once_with('fresh')
        reader._request.assert_called_once_with('press_key', key='Return', observation_id='fresh')

    def test_document_restore_requires_original_active_and_child_unmapped(self):
        parent = dict(pid=42, id=0, type='xdg_shell', visible=True, activated=True)
        child = dict(parent, id=1, visible=False, activated=False)
        self.assertTrue(original_calc_restored({'pid': 20, 'views': [parent]}, 20, 42, 0, 1))
        for views in ([parent, child], [dict(parent, activated=False)], [dict(parent, id=2)]):
            self.assertFalse(original_calc_restored({'pid': 20, 'views': views}, 20, 42, 0, 1))

    def test_english_diagnostic_locale_only_in_fresh_profile(self):
        with tempfile.TemporaryDirectory(dir='/var/tmp') as temp:
            profile = seed_profit_profile(Path(temp), add_sheet_shortcut=True, english_diagnostic=True)
            ns = '{http://openoffice.org/2001/registry}'
            roles = list(ElementTree.parse(profile / 'user/registrymodifications.xcu').getroot())
            locale, = [item for item in roles if item.get(ns + 'path') == '/org.openoffice.Setup/L10N']
            self.assertEqual(locale.find('prop').get(ns + 'name'), 'ooLocale')
            self.assertEqual(locale.findtext('prop/value'), 'en-US')

    def test_readonly_child_requires_unique_pid_parent_and_focus(self):
        parent = {'pid': 42, 'id': 0, 'type': 'xdg_shell', 'visible': True, 'activated': False}
        child = dict(parent, id=1, activated=True, parent_view_id=0)
        self.assertEqual(active_calc_child({'pid': 20, 'views': [parent, child]}, 20, 42, 0), 1)
        for views in ([parent, dict(child, parent_view_id=False)], [parent, dict(child, pid=43)],
                      [parent, dict(child, parent_view_id=None)], [parent, dict(child, activated=False)],
                      [dict(parent, activated=True), child], [parent, child, dict(child, id=2)]):
            with self.subTest(views=views), self.assertRaises(ValueError):
                active_calc_child({'pid': 20, 'views': views}, 20, 42, 0)
        with self.assertRaises(ValueError):
            active_calc_child({'pid': 21, 'views': [parent, child]}, 20, 42, 0)

    def test_shortcut_inspection_returns_only_readonly_result(self):
        proc, window, metrics = Mock(pid=42), Mock(), {}
        parent = {'pid': 42, 'visible': True, 'activated': False, 'id': 0, 'type': 'xdg_shell'}
        child = dict(parent, id=1, activated=True, parent_view_id=0)
        inspect = Mock(return_value={'insert_sheet': True})
        with patch('labwc_calc_fixture.time.sleep'), patch('labwc_calc_fixture._press') as press:
            _add_sheet_shortcut(window, proc, lambda: {'pid': 20, 'views': [parent, child]},
                                (20, 0), metrics, inspect_dialog=inspect)
        press.assert_called_once_with(window, 'Shift+F12')
        inspect.assert_called_once_with()
        self.assertEqual(metrics['calc_phase'], 'inspect_sheet_dialog')
        self.assertEqual(metrics['totals_dialog_hints'], {'insert_sheet': True})

    def test_add_sheet_shortcut_stops_if_another_view_takes_focus(self):
        proc, window, metrics = Mock(pid=42), Mock(), {}
        view = {'pid': 42, 'visible': True, 'activated': False, 'id': 0, 'type': 'xdg_shell'}
        other = dict(view, id=2, activated=True, title='Not exported', parent_view_id=0)
        snapshot = lambda: {'pid': 20, 'views': [view, other]}
        with patch('labwc_calc_fixture.time.sleep'), patch('labwc_calc_fixture._press') as press:
            with self.assertRaisesRegex(RuntimeError, 'not the sole active trial view'):
                _add_sheet_shortcut(window, proc, snapshot, (20, 0), metrics)
        press.assert_called_once_with(window, 'Shift+F12')
        self.assertEqual(metrics, {'add_sheet_shortcut_queued': True, 'totals_shortcut_window_status': {
            'compositor_matched': True, 'visible_owned_views': 2, 'active_owned_views': 1,
            'original_view_active': False, 'active_other_native_views': 1,
            'active_children_of_document': 1, 'active_other_parent_metadata_present': 1,
        }})

    def test_clean_close_waits_for_save_not_frozen_workdir_score(self):
        proc = Mock(**{'poll.return_value': None, 'wait.return_value': 0})
        target = Mock(**{'read_bytes.side_effect': [b'before', FileNotFoundError(), b'after']})
        window = Mock()
        with patch('labwc_calc_fixture.time.sleep'), patch('labwc_calc_fixture._press') as press:
            _close_saved_profit(proc, window, target, sha256(b'before').digest())
        self.assertEqual(target.read_bytes.call_count, 3)
        press.assert_called_once_with(window, 'Ctrl+q')
        proc.wait.assert_called_once_with(timeout=10)

    def test_failed_save_does_not_send_quit_to_unsaved_document(self):
        proc = Mock(**{'poll.return_value': None})
        target = Mock(**{'read_bytes.return_value': b'before'})
        with patch('labwc_calc_fixture.time.monotonic', side_effect=[0, 1, 13]), \
                patch('labwc_calc_fixture.time.sleep'), patch('labwc_calc_fixture._press') as press:
            with self.assertRaisesRegex(RuntimeError, 'save did not change'):
                _close_saved_profit(proc, Mock(), target, sha256(b'before').digest())
        press.assert_not_called()

    def test_profit_profile_only_sets_trial_options_and_cannot_overwrite_an_existing_profile(self):
        with tempfile.TemporaryDirectory(dir='/var/tmp') as temp:
            root = Path(temp)
            profile = seed_profit_profile(root)
            self.assertEqual(profile, root / 'office')
            config = profile / 'user/registrymodifications.xcu'
            ns = '{http://openoffice.org/2001/registry}'
            items = list(ElementTree.parse(config).getroot())
            options = {}
            for item in items:
                prop, = list(item)
                options[(item.get(ns + 'path'), prop.get(ns + 'name'))] = prop.findtext('value')
            self.assertEqual(len(items), 2)
            self.assertEqual(options, {
                ('/org.openoffice.Office.Calc/Input', 'AutoInput'): 'false',
                ('/org.openoffice.Office.Common/Save/Document', 'WarnAlienFormat'): 'false',
            })
            before = config.read_bytes()
            with self.assertRaises(FileExistsError):
                seed_profit_profile(root)
            self.assertEqual(config.read_bytes(), before)

    def test_save_status_reports_focus_change_without_exporting_window_titles(self):
        proc = Mock(pid=42)
        snapshot = lambda: {'pid': 20, 'views': [
            {'pid': 42, 'visible': True, 'activated': False, 'id': 1, 'title': 'Document'},
            {'pid': 42, 'visible': True, 'activated': True, 'id': 2, 'title': 'Dialog'},
            {'pid': 43, 'visible': True, 'activated': False, 'id': 3, 'title': 'Other application'},
        ]}
        self.assertEqual(_profit_save_status(proc, snapshot, (20, 1)), {
            'compositor_matched': True, 'visible_owned_views': 2, 'active_document_view': False,
        })

    def test_optional_accelerator_applies_only_to_the_isolated_calc_module(self):
        with tempfile.TemporaryDirectory(dir='/var/tmp') as temp:
            profile = seed_profit_profile(Path(temp), add_sheet_shortcut=True)
            ns = '{http://openoffice.org/2001/registry}'
            *_, item = ElementTree.parse(profile / 'user/registrymodifications.xcu').getroot()
            self.assertTrue(item.get(ns + 'path').endswith(
                "/PrimaryKeys/Modules/org.openoffice.Office.Accelerators:Module['com.sun.star.sheet.SpreadsheetDocument']"))
            node, = item.findall('node')
            self.assertEqual(node.get(ns + 'name'), 'F12_SHIFT')
            self.assertEqual(node.findtext('prop/value'), '.uno:Add')

    def test_refused_observations_count_before_successful_pin(self):
        proc = Mock(pid=42, **{'poll.return_value': None})
        snapshot = Mock(return_value={'pid': 20, 'views': [
            {'pid': 42, 'visible': True, 'activated': True, 'type': 'xdg_shell',
             'title': 'orders.ods - LibreOffice Calc', 'id': 1},
        ]})
        first = Mock(operation_ms=[720], **{'observe.side_effect': NewDecisionRequired('app unavailable')})
        second = Mock(operation_ms=[53])
        with patch('labwc_calc_fixture.time.sleep'), \
                patch('labwc_calc_fixture.ControlledWindow', side_effect=[first, second]):
            window, identity = _ready(proc, snapshot, Mock(), previous=(20, 0))
        self.assertIs(window, second)
        self.assertEqual(identity, (20, 1))
        self.assertEqual(window.operation_ms, [720, 53])

    def test_mismatched_window_title_is_counted_but_never_observed(self):
        proc = Mock(pid=42, **{'poll.return_value': None})
        snapshot = Mock(return_value={'pid': 20, 'views': [
            {'pid': 42, 'visible': True, 'activated': True, 'type': 'xdg_shell',
             'title': 'Unrelated - LibreOffice Calc', 'id': 1},
        ]})
        status = {}
        with patch('labwc_calc_fixture.time.monotonic', side_effect=[0, 1, 30]), \
                patch('labwc_calc_fixture.time.sleep'), \
                patch('labwc_calc_fixture.ControlledWindow') as bind:
            with self.assertRaisesRegex(RuntimeError, 'no unique visible pinned Calc'):
                _ready(proc, snapshot, Mock(), filename='orders.xlsx', status=status)
        bind.assert_not_called()
        self.assertEqual(status, {'owned_views': 1, 'visible_views': 1, 'native_views': 1,
                                  'matching_views': 0, 'active_matching_views': 0,
                                  'active_native_views': 1, 'native_title_hints': {
                                      'empty_title': False, 'mentions_document': False,
                                      'mentions_filename': False, 'mentions_libreoffice': True,
                                      'mentions_calc': True, 'generic_office_title': False,
                                  }})

    def test_hidden_title_details_are_not_exported(self):
        hints = _calc_title_hints('orders.xlsx - LibreOffice - synthetic-extra-text', 'orders.xlsx')
        self.assertTrue(hints['mentions_document'])
        self.assertTrue(hints['mentions_filename'])
        self.assertTrue(hints['mentions_libreoffice'])
        self.assertFalse(hints['mentions_calc'])
        self.assertTrue(all(type(value) is bool for value in hints.values()))
        self.assertTrue(_calc_title_hints('LibreOffice', 'orders.xlsx')['generic_office_title'])

    def test_calc_may_display_the_exact_name_without_extension(self):
        proc = Mock(pid=42, **{'poll.return_value': None})
        view = {'pid': 42, 'visible': True, 'activated': True, 'type': 'xdg_shell',
                'title': 'orders - LibreOffice Calc', 'id': 1}
        with patch('labwc_calc_fixture.time.sleep'), patch('labwc_calc_fixture.ControlledWindow') as bind:
            _, identity = _ready(proc, lambda: {'pid': 20, 'views': [view]}, Mock(), filename='orders.xlsx')
        self.assertEqual(identity, (20, 1))
        bind.assert_called_once()

    def test_only_presentation_variants_of_the_exact_title_are_allowed(self):
        matches = _calc_title_pattern('orders.xlsx').fullmatch
        for title in ('orders.xlsx - LibreOffice Calc', 'orders.xlsx\u00a0\u2013\u00a0LibreOffice Calc',
                      'orders\u2014LibreOffice Calc', 'orders.xlsx - LibreOffice\u202fCalc '):
            with self.subTest(title=title):
                self.assertIsNotNone(matches(title))
        for title in ('orders2.xlsx - LibreOffice Calc', 'orders.ods - LibreOffice Calc',
                      'orders.xlsx - LibreOffice Calc [Read-Only]',
                      'Open orders.xlsx - LibreOffice Calc', 'orders.xlsx\n- LibreOffice Calc'):
            with self.subTest(title=title):
                self.assertIsNone(matches(title))


if __name__ == '__main__':
    unittest.main()
