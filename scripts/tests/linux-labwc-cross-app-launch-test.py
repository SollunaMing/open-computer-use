"""Validate launch order and clipboard-owner lifetime without a desktop."""

from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch


PROBE = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'linux-labwc-sddm-probe.py'))
AUTHORIZE = PROBE['authorize_calc_launch']


class CrossAppLaunchTest(unittest.TestCase):
    root = Path('/var/tmp/isolated-order')
    browser = ['/usr/bin/chromium', '--app=file:///var/tmp/isolated-order/quantity.html']
    calc = [PROBE['CALC'], '--calc', '/var/tmp/isolated-order/orders.ods']

    def test_wait_for_properties_binds_only_a_verified_child(self):
        wait = PROBE['wait_rename_properties']
        parent = dict(pid=42, id=0, visible=True, activated=True, type='xdg_shell', title='workspace')
        waiting = dict(pid=99, views=[parent])
        child = dict(parent, id=1, parent_view_id=0, title='File Properties')
        ready = dict(pid=99, views=[dict(parent, activated=False), child])
        with patch('time.sleep'):
            snapshot = Mock(side_effect=[waiting, waiting, ready])
            self.assertEqual(wait(snapshot, 99, 42, 0), 1)
            self.assertEqual(snapshot.call_count, 3)
            snapshot = Mock(return_value=waiting)
            with self.assertRaisesRegex(ValueError, 'no properties child appeared'):
                wait(snapshot, 99, 42, 0)
            self.assertEqual(snapshot.call_count, 20)
            snapshot = Mock(return_value=dict(ready, views=[dict(parent, activated=False), dict(child, title='Unrelated')]))
            with self.assertRaisesRegex(ValueError, 'not a recognized properties window'):
                wait(snapshot, 99, 42, 0)
            snapshot.assert_called_once()

    def test_only_browser_stays_live_when_calc_opens(self):
        live = Mock(**{'poll.return_value': None})
        closed = Mock(**{'poll.return_value': 0})
        AUTHORIZE(self.root, True, [], self.browser)
        AUTHORIZE(self.root, True, [live], self.calc)
        AUTHORIZE(self.root, True, [closed, closed], self.calc)
        for children in ([closed], [live, closed], [closed, live]):
            with self.assertRaisesRegex(ValueError, 'unexpected live application'):
                AUTHORIZE(self.root, True, children, self.calc)

    def test_scope_rejects_wrong_file_binary_and_order(self):
        live = Mock(**{'poll.return_value': None})
        closed = Mock(**{'poll.return_value': 0})
        for cross, children, argv in (
            (False, [], self.browser),
            (True, [], self.calc),
            (True, [], [self.browser[0], '--app=file:///var/tmp/other/quantity.html']),
            (True, [live], [self.calc[0], '--calc', '/var/tmp/other/orders.ods']),
            (True, [closed, closed, closed], self.calc),
        ):
            with self.subTest(argv=argv), self.assertRaisesRegex(ValueError, 'outside the planned Calc trial'):
                AUTHORIZE(self.root, cross, children, argv)

    def test_invoice_pins_page_workbook_profiles_and_live_clipboard_owner(self):
        authorize = PROBE['authorize_invoice_launch']
        live = Mock(**{'poll.return_value': None})
        dead = Mock(**{'poll.return_value': 0})
        work = self.root / 'invoice-2'
        browser = ['/usr/bin/chromium', f'--user-data-dir={work}/profile',
                   '--app=' + (work / 'workspace/invoice.html').as_uri()]
        calc = [PROBE['CALC'], '-env:UserInstallation=' + (self.root / 'office').as_uri(),
                '--calc', work / 'workspace/orders.xlsx']
        authorize(self.root, 2, [], browser)
        authorize(self.root, 2, [live], calc)
        for trial, children, argv in ((1, [], browser), (2, [dead], calc), (2, [], calc),
                                      (2, [live], browser), (2, [live], [calc[0], '-env:UserInstallation=file:///other', *calc[2:]]),
                                      (2, [], [browser[0], '--user-data-dir=/other', *browser[1:]])):
            with self.subTest(trial=trial, argv=argv), self.assertRaises(ValueError):
                authorize(self.root, trial, children, argv)

    def test_export_pins_workbook_profile_and_dialog_ancestry(self):
        authorize = PROBE['authorize_export_launch']
        cmd = [PROBE['CALC'], '-env:UserInstallation=' + (self.root / 'office').as_uri(),
               '--norestore', '--nologo', '--nofirststartwizard', '--calc',
               self.root / 'export-2/workspace/orders.xlsx']
        authorize(self.root, 2, [], cmd)
        for trial, children, argv in ((1, [], cmd), (2, [Mock()], cmd), (2, [], [cmd[0], *cmd[2:]])):
            with self.assertRaisesRegex(ValueError, 'outside the export'):
                authorize(self.root, trial, children, argv)
        active = PROBE['active_calc_export']
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        child = dict(parent, id=8, parent_view_id=0, activated=True, title='Export')
        self.assertEqual(active(dict(pid=99, views=[parent, child]), 99, 42, 0), 8)
        for other in (dict(child, pid=43), dict(child, parent_view_id=None), dict(child, title='Save As')):
            with self.assertRaises(ValueError):
                active(dict(pid=99, views=[parent, other]), 99, 42, 0)


    def test_export_dialog_allows_only_the_pinned_observation_and_token(self):
        guard = PROBE['authorize_export_dialog_request']
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        child = dict(parent, id=8, parent_view_id=0, activated=True, title='Export')
        snapshot = Mock(return_value=dict(pid=99, views=[parent, child]))
        observe = dict(app='42', view_id='8', compositor_pid='99')
        inspect = dict(app='42', observation_id='new-observation')
        guard(snapshot, 99, 42, 0, 8, None, 'observe_window', observe)
        guard(snapshot, 99, 42, 0, 8, 'new-observation', 'inspect_export_dialog', inspect)
        for token, method, params in (
            ('new-observation', 'observe_window', observe),
            (None, 'observe_window', dict(observe, view_id='0')),
            (None, 'observe_window', dict(observe, compositor_pid='98')),
            (None, 'inspect_export_dialog', inspect),
            ('old-observation', 'inspect_export_dialog', inspect),
            ('new-observation', 'inspect_export_dialog', dict(inspect, app='43')),
            ('new-observation', 'press_key', dict(inspect, key='Return')),
            ('new-observation', 'reobserve_window', inspect),
        ):
            with self.subTest(method=method, params=params), self.assertRaises(ValueError):
                guard(snapshot, 99, 42, 0, 8, token, method, params)
        self.assertEqual(snapshot.call_count, 2)
        snapshot.return_value = dict(pid=99, views=[dict(parent, activated=True), dict(child, activated=False)])
        with self.assertRaises(ValueError):
            guard(snapshot, 99, 42, 0, 8, 'new-observation', 'inspect_export_dialog', inspect)


    def test_export_dropdown_gate_checks_order_target_and_coordinates(self):
        gate = PROBE['authorize_export_dropdown_request']
        point = PROBE['export_dropdown_point'](dict(x=93, y=392, width=576, height=35))
        self.assertEqual(point, (657, 409))
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        child = dict(parent, id=8, parent_view_id=0, activated=True, title='Export')
        snapshot = Mock(return_value=dict(pid=99, views=[parent, child]))
        obs = dict(app='42', view_id='8', compositor_pid='99')
        refreshed = dict(app='42', observation_id='ab'*16)
        click = dict(refreshed, x=point[0], y=point[1])
        for index, method, params in ((0, 'observe_window', obs), (1, 'reobserve_window', refreshed), (2, 'click', click)):
            gate(snapshot, 99, 42, 0, 8, index, point, method, params)
        for index, method, params in (
            (0, 'click', click), (0, 'observe_window', dict(obs, view_id='0')),
            (1, 'reobserve_window', dict(refreshed, observation_id='invalid')),
            (2, 'click', dict(click, x=1)), (2, 'press_key', dict(refreshed, key='Return')),
            (3, 'click', click),
        ):
            with self.subTest(index=index, method=method), self.assertRaises(ValueError):
                gate(snapshot, 99, 42, 0, 8, index, point, method, params)
        snapshot.return_value = dict(pid=99, views=[parent, dict(child, parent_view_id=14)])
        with self.assertRaises(ValueError):
            gate(snapshot, 99, 42, 0, 8, 2, point, 'click', click)

    def test_export_keyboard_open_requires_proven_format_focus(self):
        key = PROBE['export_format_key']
        state = dict(format_combo_candidates=1, format_combo_focused=0, format_combo_expanded=0)
        self.assertEqual(key(state, 9), 'Tab')
        self.assertEqual(key(dict(state, format_combo_focused=1), 10), 'Alt+Down')
        for refused, tabs in ((None, 0), (state, 10), (dict(state, format_combo_candidates=2), 0),
                              (dict(state, format_combo_expanded=1), 0)):
            with self.subTest(refused=refused, tabs=tabs), self.assertRaises(ValueError):
                key(refused, tabs)


    def test_post_click_state_is_redacted_and_bounded(self):
        check = PROBE['visible_export_format_state']
        hints = dict(format_combo_candidates='1', format_combo_focused='1', format_combo_expandable='1',
                     format_combo_expanded='0', html_calc_labels='1')
        self.assertEqual(check({'isError': False, 'structuredContent': dict(hints, irrelevant='do not export')}),
                         {k: int(v) for k, v in hints.items()})
        self.assertIsNone(check({'isError': True, 'structuredContent': hints}))
        for unexpected in ('161', 'HTML Document (Calc)', -1, '١', None):
            with self.subTest(unexpected=unexpected), self.assertRaises(ValueError):
                check({'isError': False, 'structuredContent': dict(hints, html_calc_labels=unexpected)})
        with self.assertRaises(ValueError):
            check({'isError': False, 'structuredContent': dict(hints, format_combo_expanded='2')})


    def test_export_navigation_refreshes_before_deciding_after_pre_input_refusal(self):
        class BeforeInput(RuntimeError):
            pass

        navigate = PROBE['navigate_export_format']
        state = dict(format_combo_candidates=1, format_combo_focused=0, format_combo_expanded=0)
        view = Mock(return_value=(b'fresh image', dict(state, format_combo_focused=1)))
        send = Mock(side_effect=[BeforeInput('visually changed'), None])
        metrics = {}
        self.assertEqual(navigate(b'first image', state, view, send, metrics, BeforeInput), b'fresh image')
        self.assertEqual([c.args for c in send.call_args_list], [('Tab', b'first image'), ('Alt+Down', b'fresh image')])
        view.assert_called_once()
        self.assertEqual(metrics['export_format_tab_count'], 0)
        self.assertEqual(metrics['export_format_refreshes'], 1)
        self.assertTrue(metrics['export_format_open_key_queued'])

    def test_export_navigation_limits_refreshes_and_does_not_retry_unknown_delivery(self):
        class BeforeInput(RuntimeError):
            pass

        navigate = PROBE['navigate_export_format']
        state = dict(format_combo_candidates=1, format_combo_focused=0, format_combo_expanded=0)
        view = Mock(return_value=(b'fresh image', state))
        send = Mock(side_effect=BeforeInput('visually changed'))
        metrics = {}
        with self.assertRaisesRegex(RuntimeError, 'refresh budget exhausted'):
            navigate(b'first image', state, view, send, metrics, BeforeInput)
        self.assertEqual(view.call_count, 8)
        self.assertEqual(send.call_count, 9)
        self.assertEqual(metrics['export_format_tab_count'], 0)
        view.reset_mock()
        send = Mock(side_effect=RuntimeError('input unconfirmed'))
        with self.assertRaisesRegex(RuntimeError, 'input unconfirmed'):
            navigate(b'first image', state, view, send, {}, BeforeInput)
        view.assert_not_called()
        send.assert_called_once_with('Tab', b'first image')


    def test_export_popup_hints_require_a_live_parented_export_view(self):
        read_hints = PROBE['read_export_popup_hints']
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        child = dict(parent, id=8, parent_view_id=0, activated=True, title='Export')
        self.assertIsNone(read_hints(dict(pid=99, views=[parent, child]), 99, 42, 0, 8))
        for present, focus, want in ((False, False, dict(present=False, keyboard_focus=False)),
                                     (True, True, dict(present=True, keyboard_focus=True)),
                                     (False, True, None), ('true', False, None)):
            popup = dict(child, xdg_popup_present=present, xdg_popup_keyboard_focus=focus)
            self.assertEqual(read_hints(dict(pid=99, views=[parent, popup]), 99, 42, 0, 8), want)
        for foreign in (dict(child, parent_view_id=None), dict(child, pid=43), dict(child, activated=False)):
            with self.assertRaises(ValueError):
                read_hints(dict(pid=99, views=[parent, foreign]), 99, 42, 0, 8)


    def test_popup_read_requires_explicit_scope_and_matching_observation(self):
        authorize = PROBE['authorize_export_dialog_request']
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        dialog = dict(parent, id=8, parent_view_id=0, activated=True, title='Export',
                      xdg_popup_present=True, xdg_popup_keyboard_focus=False)
        snapshot = Mock(return_value=dict(pid=99, views=[parent, dialog]))
        params = dict(app='42', observation_id='parent-token')
        authorize(snapshot, 99, 42, 0, 8, 'parent-token', 'observe_window_popup', params, popup=True)
        for label, action, arguments, allowed in (
            ('disabled', 'observe_window_popup', params, False),
            ('foreign', 'observe_window_popup', dict(params, app='43'), True),
            ('wrong token', 'observe_window_popup', dict(params, observation_id='old'), True),
            ('keypress', 'press_key', dict(params, key='Return'), True),
        ):
            with self.subTest(label=label), self.assertRaises(ValueError):
                authorize(snapshot, 99, 42, 0, 8, 'parent-token', action, arguments, popup=allowed)
        snapshot.return_value = dict(pid=99, views=[parent, dict(dialog, xdg_popup_present=False)])
        with self.assertRaises(ValueError):
            authorize(snapshot, 99, 42, 0, 8, 'parent-token', 'observe_window_popup', params, popup=True)


    def test_save_as_popup_scope_does_not_accept_export_or_unparented_dialogs(self):
        authorize = PROBE['authorize_export_dialog_request']
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        child = dict(parent, id=8, parent_view_id=0, activated=True, title='Save As',
                     xdg_popup_present=True, xdg_popup_keyboard_focus=False)
        doc = dict(pid=99, views=[parent, child])
        read = dict(app='42', observation_id='parent-token')
        authorize(lambda: doc, 99, 42, 0, 8, 'parent-token', 'observe_window_popup', read,
                  popup=True, save_as=True)
        with self.assertRaises(ValueError):
            authorize(lambda: doc, 99, 42, 0, 8, 'parent-token', 'observe_window_popup', read, popup=True)
        for wrong in (dict(child, title='Export'), dict(child, parent_view_id=None), dict(child, pid=43)):
            with self.subTest(dialog=wrong), self.assertRaises(ValueError):
                authorize(lambda: dict(doc, views=[parent, wrong]), 99, 42, 0, 8, 'parent-token',
                          'observe_window_popup', read, popup=True, save_as=True)
        with self.assertRaises(ValueError):
            authorize(lambda: doc, 99, 42, 0, 8, 'parent-token', 'press_key', dict(read, key='Return'),
                      popup=True, save_as=True)


    def test_closed_selection_accepts_only_down_without_a_popup(self):
        gate = PROBE['authorize_export_dropdown_request']
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        child = dict(parent, id=8, parent_view_id=0, activated=True, title='Save As',
                     xdg_popup_present=False, xdg_popup_keyboard_focus=False)
        doc = dict(pid=99, views=[parent, child])
        snapshot = Mock(return_value=doc)
        down = dict(app='42', observation_id='ab'*16, key='Down')
        gate(snapshot, 99, 42, 0, 8, 2, 'Down', 'press_key', down, save_as=True, closed_selection=True)
        with self.assertRaises(ValueError):
            gate(snapshot, 99, 42, 0, 8, 2, 'Down', 'press_key', down, save_as=True)
        with self.assertRaises(ValueError):
            gate(snapshot, 99, 42, 0, 8, 2, 'Return', 'press_key', dict(down, key='Return'),
                 save_as=True, closed_selection=True)
        snapshot.return_value = dict(doc, views=[parent, dict(child, xdg_popup_present=True)])
        with self.assertRaises(ValueError):
            gate(snapshot, 99, 42, 0, 8, 2, 'Down', 'press_key', down, save_as=True, closed_selection=True)


    def test_popup_selection_rejects_changed_point_modal_and_owner(self):
        authorize = PROBE['authorize_export_popup_selection']
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        dialog = dict(parent, id=8, parent_view_id=0, activated=True, title='Save As',
                      xdg_popup_present=True, xdg_popup_keyboard_focus=False)
        snapshot = Mock(return_value=dict(pid=99, views=[parent, dialog]))
        token = 'parent-observation'
        pending = dict(popup_observation_id='ab' * 16, x=100, y=280)
        request = dict(pending, app='42')
        authorize(snapshot, 99, 42, 0, 8, token, None, 'observe_window_popup_for_click',
                  dict(app='42', observation_id=token))
        authorize(snapshot, 99, 42, 0, 8, token, pending, 'click_window_popup', request)
        for action, args in (('click', request), ('press_key', request),
                             ('click_window_popup', dict(request, x=101)),
                             ('click_window_popup', dict(request, app='43'))):
            with self.subTest(action=action, args=args), self.assertRaises(ValueError):
                authorize(snapshot, 99, 42, 0, 8, token, pending, action, args)
        snapshot.return_value = dict(pid=99, views=[parent, dict(dialog, xdg_popup_present=False)])
        with self.assertRaises(ValueError):
            authorize(snapshot, 99, 42, 0, 8, token, pending, 'click_window_popup', request)


    def test_save_target_inspection_is_readonly_and_requires_closed_bound_dialog(self):
        authorize = PROBE['authorize_export_dialog_request']
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        child = dict(parent, id=8, parent_view_id=0, activated=True, title='Save As',
                     xdg_popup_present=False, xdg_popup_keyboard_focus=False)
        doc = dict(pid=99, views=[parent, child])
        target = '/var/tmp/fixture/workspace/orders.html'
        params = dict(app='42', observation_id='fresh', target=target)
        authorize(lambda: doc, 99, 42, 0, 8, 'fresh', 'inspect_export_target', params,
                  save_as=True, target=target)
        for action, args in (('inspect_export_target', dict(params, target='/var/tmp/other.html')),
                             ('inspect_export_target', dict(params, observation_id='stale')),
                             ('press_key', dict(app='42', observation_id='fresh', key='Return'))):
            with self.subTest(action=action, args=args), self.assertRaises(ValueError):
                authorize(lambda: doc, 99, 42, 0, 8, 'fresh', action, args, save_as=True, target=target)
        popup = dict(doc, views=[parent, dict(child, xdg_popup_present=True)])
        with self.assertRaises(ValueError):
            authorize(lambda: popup, 99, 42, 0, 8, 'fresh', 'inspect_export_target', params,
                      save_as=True, target=target)


    def test_filename_click_requires_same_image_bounds_and_closed_dialog(self):
        point_from = PROBE['export_filename_point']
        evidence = {'file_name_candidates': 1, 'file_name_bounds': '93,355,576,35,782,515'}
        point = point_from(evidence, 782, 515)
        self.assertEqual(point, (381, 372))
        with self.assertRaises(ValueError):
            point_from(evidence, 783, 515)
        with self.assertRaises(ValueError):
            point_from(dict(evidence, file_name_candidates=2), 782, 515)
        authorize = PROBE['authorize_export_dropdown_request']
        parent = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        child = dict(parent, id=8, parent_view_id=0, activated=True, title='Save As',
                     xdg_popup_present=False, xdg_popup_keyboard_focus=False)
        doc = dict(pid=99, views=[parent, child])
        click = dict(app='42', observation_id='ab'*16, x=381, y=372)
        authorize(lambda: doc, 99, 42, 0, 8, 2, point, 'click', click, save_as=True, filename_focus=True)
        with self.assertRaises(ValueError):
            authorize(lambda: doc, 99, 42, 0, 8, 2, point, 'click', dict(click, x=382),
                      save_as=True, filename_focus=True)
        with self.assertRaises(ValueError):
            authorize(lambda: dict(doc, views=[parent, dict(child, xdg_popup_present=True)]),
                      99, 42, 0, 8, 2, point, 'click', click, save_as=True, filename_focus=True)


    def test_path_keys_recheck_focus_and_never_repeat_uncertain_delivery(self):
        class BeforeInput(RuntimeError):
            pass

        enter = PROBE['enter_export_path']
        focused = (b'image', 100, 100, dict(file_name_candidates=1, file_name_focused=True))
        read = Mock(return_value=focused)
        send = Mock(side_effect=[None, BeforeInput('stale'), None, RuntimeError('unknown')])
        metrics = {}
        with self.assertRaisesRegex(RuntimeError, 'unknown'):
            enter(('Ctrl+a', '/', 'a', 'b'), read, send, metrics, BeforeInput)
        self.assertEqual([c.args[0] for c in send.call_args_list], ['Ctrl+a', '/', '/', 'a'])
        self.assertEqual(read.call_count, 4)
        self.assertEqual(metrics['export_target_keys_delivered'], 2)
        self.assertEqual(metrics['export_target_key_refreshes'], 1)
        with self.assertRaisesRegex(ValueError, 'lost verified focus'):
            enter(('a',), lambda: (*focused[:3], dict(file_name_candidates=1, file_name_focused=False)),
                  lambda *_: self.fail('must not input without focus'), {}, BeforeInput)
        for key in ('Return', 'Tab', 'Ctrl+v', 'Shift+a'):
            with self.assertRaisesRegex(ValueError, 'unexpected key'):
                enter((key,), lambda: self.fail('invalid key must stop before capture'), send, {}, BeforeInput)


    def test_absolute_path_maps_only_required_shifted_literals(self):
        keys = PROBE['export_literal_path_keys']('/Ab_9-k.html')
        self.assertEqual(keys, ('Ctrl+a', '/', 'Shift+A', 'b', 'Shift+_', '9', '-', 'k', '.', 'h', 't', 'm', 'l'))
        self.assertTrue(all(PROBE['is_export_path_key'](key) for key in keys))
        for key in ('_', 'A', 'Shift+-', 'Shift+a', 'Return', 'Ctrl+v'):
            self.assertFalse(PROBE['is_export_path_key'](key))
        for text in ('foo\nbar', 'a'*129, '中文.html'):
            with self.assertRaises(ValueError):
                PROBE['export_literal_path_keys'](text)

    def test_target_refresh_is_bounded_and_only_retries_changed_evidence(self):
        refresh = PROBE['refresh_export_target_readback']
        changed = PROBE['ExportEvidenceChanged']
        metrics = {}
        inspect = Mock(side_effect=[changed('changed'), 'new evidence'])
        self.assertEqual(refresh(inspect, metrics), 'new evidence')
        self.assertEqual(metrics['export_target_readback_refreshes'], 1)
        inspect = Mock(side_effect=changed('still changing'))
        with self.assertRaises(changed):
            refresh(inspect, {})
        self.assertEqual(inspect.call_count, 3)
        inspect = Mock(side_effect=ValueError('wrong target'))
        with self.assertRaisesRegex(ValueError, 'wrong target'):
            refresh(inspect, {})
        inspect.assert_called_once()


    def test_save_submission_requires_a_new_exact_target_and_never_retries(self):
        import tempfile

        submit = PROBE['submit_export_once']
        evidence = dict(target_input='absolute_match', file_name_candidates=1, file_name_focused=True,
                        auto_extension_candidates=1, auto_extension_checked=1, save_buttons=1)
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / 'orders.html'
            sender = Mock(side_effect=RuntimeError('delivery unknown'))
            with self.assertRaisesRegex(RuntimeError, 'delivery unknown'):
                submit(target, evidence, b'image', sender)
            sender.assert_called_once_with('Return', b'image')
            sender.reset_mock()
            with self.assertRaises(ValueError):
                submit(target, dict(evidence, target_input='stem_only'), b'image', sender)
            target.symlink_to(Path(root) / 'missing.html')
            with self.assertRaises(ValueError):
                submit(target, evidence, b'image', sender)
            sender.assert_not_called()

    def test_save_return_is_not_a_filename_key_and_is_denied_with_popup(self):
        gate = PROBE['authorize_export_dropdown_request']
        document = dict(pid=42, id=0, visible=True, activated=False, type='xdg_shell', title='orders.xlsx')
        dialog = dict(document, id=8, parent_view_id=0, activated=True, title='Save As',
                      xdg_popup_present=False, xdg_popup_keyboard_focus=False)
        snapshot = Mock(return_value=dict(pid=99, views=[document, dialog]))
        args = dict(app='42', observation_id='ab' * 16, key='Return')
        gate(snapshot, 99, 42, 0, 8, 2, 'Return', 'press_key', args, save_as=True, submit=True)
        with self.assertRaises(ValueError):
            gate(snapshot, 99, 42, 0, 8, 2, 'Return', 'press_key', args, save_as=True, filename_key=True)
        snapshot.return_value = dict(pid=99, views=[document, dict(dialog, xdg_popup_present=True)])
        with self.assertRaises(ValueError):
            gate(snapshot, 99, 42, 0, 8, 2, 'Return', 'press_key', args, save_as=True, submit=True)


    def test_saved_document_exit_is_pinned_and_allows_only_quit(self):
        gate = PROBE['authorize_export_close']
        view = dict(pid=42, id=0, type='xdg_shell', visible=True, activated=True,
                    xdg_popup_present=False, xdg_popup_keyboard_focus=False,
                    title='orders.html - LibreOffice Calc')
        doc = dict(pid=99, views=[view])
        token = 'ab' * 16
        args = dict(app='42', observation_id=token, key='Ctrl+q')
        scripts = Path(__file__).resolve().parents[1]
        with patch.object(sys, 'path', [str(scripts / 'tests'), str(scripts), *sys.path]):
            def checked(document, pid, owner, parent, step, name, params):
                gate(document, pid, owner, parent, step, name, params, expected_title=view['title'])

            checked(doc, 99, 42, 0, 0, 'observe_window', dict(app='42', view_id='0', compositor_pid='99'))
            checked(doc, 99, 42, 0, 1, 'reobserve_window', dict(app='42', observation_id=token))
            checked(doc, 99, 42, 0, 2, 'press_key', args)
            retained = dict(doc, views=[dict(view, title='orders.xlsx - LibreOffice Calc')])
            title = PROBE['saved_export_view_title'](retained, 99, 42, 0)
            gate(retained, 99, 42, 0, 2, 'press_key', args, expected_title=title)
            for candidate, request in (
                (doc, dict(args, key='Return')),
                (dict(doc, views=[dict(view, title='orders.xlsx - LibreOffice Calc')]), args),
                (dict(doc, views=[dict(view, xdg_popup_present=True)]), args),
                (dict(doc, views=[dict(view, activated=False), dict(view, id=8, pid=43)]), args),
                (dict(doc, views=[dict(view, id=7)]), args),
            ):
                with self.assertRaises(ValueError):
                    checked(candidate, 99, 42, 0, 2, 'press_key', request)
            with self.assertRaises(ValueError):
                checked(doc, 99, 42, 0, 3, 'press_key', args)


    def test_saved_title_settles_without_accepting_a_foreign_view(self):
        wait = PROBE['wait_saved_export_title']
        view = dict(pid=42, id=0, type='xdg_shell', visible=True, activated=True,
                    xdg_popup_present=False, xdg_popup_keyboard_focus=False)

        def doc(title, **changes):
            return dict(pid=99, views=[dict(view, title=title, **changes)])

        source = doc('orders.xlsx - LibreOffice Calc')
        output = doc('orders.html - LibreOffice Calc')
        ticks = [0.0]

        def pause(seconds):
            ticks[0] += seconds

        scripts = Path(__file__).resolve().parents[1]
        with patch.object(sys, 'path', [str(scripts / 'tests'), str(scripts), *sys.path]):
            sequence = iter([source, source, output])
            self.assertEqual(wait(lambda: next(sequence, output), 99, 42, 0,
                                  clock=lambda: ticks[0], pause=pause), output['views'][0]['title'])
            self.assertGreaterEqual(ticks[0], .8)
            foreign = dict(output, views=[dict(output['views'][0], pid=43)])
            with self.assertRaises(ValueError):
                wait(lambda: foreign, 99, 42, 0, clock=lambda: ticks[0], pause=pause)


    def test_export_preview_has_separate_input_scope(self):
        authorize = PROBE['authorize_export_browser_step']
        view = dict(id=8, pid=42, visible=True, activated=True, type='xdg_shell', xdg_popup_present=False)
        doc = dict(pid=99, views=[view])
        point = (91, 101)
        token = 'ab' * 16
        click = dict(app='42', observation_id=token, x=91, y=101)
        observe = dict(app='42', view_id='8', compositor_pid='99')
        close = dict(app='42', observation_id=token, key='Ctrl+w')
        authorize(doc, 99, 42, 8, 'start_read', None, 0, 'observe_window', observe)
        authorize(doc, 99, 42, 8, 'click', point, 2, 'click', click)
        authorize(doc, 99, 42, 8, 'close', None, 2, 'press_key', close)
        for mode, index, tool, params in (
            ('read', 1, 'press_key', close), ('click', 2, 'click', dict(click, x=90)),
            ('close', 2, 'press_key', dict(close, key='Return')),
            ('start_read', 0, 'observe_window', dict(observe, view_id='9')),
            ('close', 3, 'press_key', close),
        ):
            with self.subTest(mode=mode, index=index, tool=tool), self.assertRaises(ValueError):
                authorize(doc, 99, 42, 8, mode, point, index, tool, params)
        for changed in (dict(view, pid=43), dict(view, activated=False), dict(view, xdg_popup_present=True)):
            with self.assertRaises(ValueError):
                authorize(dict(doc, views=[changed]), 99, 42, 8, 'close', None, 2, 'press_key', close)


    def test_saved_calc_close_retries_only_confirmed_pre_input_refusals(self):
        class BeforeInput(RuntimeError):
            pass

        queue = PROBE['queue_saved_export_close']
        metrics = {}
        close = Mock(side_effect=[BeforeInput('stale'), None])
        queue(close, BeforeInput, metrics)
        self.assertEqual(close.call_count, 2)
        self.assertEqual(metrics, {'export_calc_quit_refreshes': 1, 'export_calc_quit_queued': True})
        close = Mock(side_effect=RuntimeError('delivery unknown'))
        with self.assertRaisesRegex(RuntimeError, 'delivery unknown'):
            queue(close, BeforeInput, {})
        close.assert_called_once_with()
        close = Mock(side_effect=BeforeInput('still stale'))
        with self.assertRaises(BeforeInput):
            queue(close, BeforeInput, {})
        self.assertEqual(close.call_count, 3)


if __name__ == '__main__':
    unittest.main()
