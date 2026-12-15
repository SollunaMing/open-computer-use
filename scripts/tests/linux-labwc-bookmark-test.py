"""Keep the permitted Chromium window and bookmark destination distinct."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from labwc_bookmark_fixture import (destination_probe_steps, enable_private_a11y, locations,
                                   english_chromium_environment, manager_destination, manager_label,
                                   manager_screen_hints, move_saved_bookmark, retry_short_label,
                                   wait_chromium)
from labwc_bookmark_fixture import exact_start_word, manager_drag_action, manager_folder_heading, weak_start_region
from labwc_bookmark_fixture import (inspect_manager_controls, manager_add_key, manager_control_point,
                                    manager_organize_key, queue_manager_add)
from labwc_mcp_client import NewDecisionRequired


class BookmarkTest(unittest.TestCase):
    def test_page_bookmark_requires_exact_fixture_url_and_save_focus(self):
        from labwc_bookmark_fixture import bookmark_page_editor_key, bookmark_page_keys

        url = 'file:///var/tmp/k3-bookmark-diagnostic-aB_c1234/fixture/workspace/page-2.html'
        keys = bookmark_page_keys(url)
        self.assertEqual(keys[0], 'Ctrl+a')
        self.assertEqual(''.join(key.removeprefix('Shift+') for key in keys[1:]), url)
        for key in ('Shift+:', 'Shift+B', 'Shift+_'):
            self.assertIn(key, keys)
        for invalid in (url.replace('page-2', 'page-4'), url + '?query=1', url.replace('workspace', '..'),
                        url.replace('file:///', 'file://remote/'), url.replace('aB_c', 'a%2fc')):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                bookmark_page_keys(invalid)

        editor = dict(document_status='matched', editor_status='checked', editor_kind='bookmark',
                      visible_dialogs='1', bookmark_bar_selected='0', name_count='1', name_enabled='1',
                      url_count='1', url_enabled='1', page_name_matches='true', page_url_matches='true',
                      save_count='1', save_enabled='1', save_focused='1')
        bookmark_page_editor_key(editor, 'Return', 'save', destination_verified=True)
        for bad in (dict(editor, page_url_matches='false'), dict(editor, page_name_matches='false'),
                    dict(editor, url_count='2'), dict(editor, save_focused='0'), dict(editor, save_enabled='0')):
            with self.subTest(state=bad), self.assertRaises(ValueError):
                bookmark_page_editor_key(bad, 'Return', 'save', destination_verified=True)
        with self.assertRaises(ValueError):
            bookmark_page_editor_key(editor, 'Return', 'save')
        with self.assertRaises(ValueError):
            bookmark_page_editor_key(dict(editor, url_focused='0'), 'f', 'url', destination_verified=True)

    def test_bookmark_source_verification_is_bound_and_read_only(self):
        from labwc_bookmark_fixture import verify_bookmark_source

        url = 'file:///var/tmp/k3-bookmark-diagnostic-x/fixture/workspace/page-1.html'
        window = Mock(_pin=dict(compositor_pid='42', view_id='0'))
        matched = dict(visible_documents='1', expected_url_matches='true', document_status='matched')
        window._request.side_effect = [dict(isError=True), dict(isError=False, structuredContent=matched)]
        with patch('labwc_bookmark_fixture.time.sleep'):
            verify_bookmark_source(window, url)
        self.assertEqual(window.observe.call_count, 2)
        self.assertEqual(window._request.call_count, 2)
        window._request.assert_called_with('inspect_window_document', compositor_pid='42', view_id='0', expected_url=url)
        window.step.assert_not_called()

    def test_editor_waits_for_exact_frame_and_stops_on_delivery_unknown(self):
        from labwc_bookmark_fixture import step_matching_editor_frame
        from labwc_mcp_client import DeliveryUnknown

        frames = iter((b'different', b'different again', b'original'))
        window = Mock()
        sent = []

        def step(decide):
            sent.append(decide(next(frames)))
            return 'queued'

        window.step.side_effect = step
        pause = Mock()
        self.assertEqual(step_matching_editor_frame(window, b'original', 'Ctrl+a',
                                                   clock=lambda: 0, pause=pause), 'queued')
        self.assertEqual(sent, [{'tool': 'press_key', 'key': 'Ctrl+a'}])
        self.assertEqual(pause.call_count, 2)
        self.assertEqual(window.step.call_count, 3)

        for refusal in (DeliveryUnknown('unknown'), NewDecisionRequired('reobservation refused')):
            window.reset_mock()
            window.step.side_effect = refusal
            with self.assertRaises(type(refusal)):
                step_matching_editor_frame(window, b'original', 'Return', clock=lambda: 0, pause=Mock())
            window.step.assert_called_once()

    def test_editor_rejects_disappearing_frame_and_expired_focus_evidence(self):
        from labwc_bookmark_fixture import step_matching_editor_frame

        window = Mock()
        window.step.side_effect = lambda decide: decide(b'different')
        with self.assertRaisesRegex(NewDecisionRequired, 'image changed'):
            step_matching_editor_frame(window, b'original', 'Return', clock=lambda: 0, pause=Mock())
        self.assertEqual(window.step.call_count, 8)

        window.reset_mock()
        window.step.side_effect = lambda decide: decide(b'original')
        with self.assertRaisesRegex(NewDecisionRequired, 'focus evidence expired'):
            step_matching_editor_frame(window, b'original', 'Return', clock=Mock(side_effect=[0, .71]), pause=Mock())
        window.step.assert_called_once()

    def test_folder_fill_reobserves_known_refusals_without_resending_queued_keys(self):
        from labwc_bookmark_fixture import fill_manager_folder

        observed = Mock(side_effect=[(str(i).encode(), {}) for i in range(12)])
        send = Mock(side_effect=[NewDecisionRequired('image changed'),
                                 NewDecisionRequired('input not delivered'), *([None] * 10)])
        pause = Mock()
        metrics = {}
        fill_manager_folder(observed, send, metrics, pause=pause)
        self.assertEqual([call.args[0] for call in send.call_args_list],
                         ['Ctrl+a', 'Ctrl+a', 'Ctrl+a', 'Shift+F', *'avorites'])
        self.assertEqual([call.args[1] for call in send.call_args_list],
                         [str(i).encode() for i in range(12)])
        self.assertEqual([call.args[0] for call in pause.call_args_list], [.06, .1])
        self.assertEqual(metrics['bookmark_folder_fill_refreshes'], 2)
        self.assertEqual(metrics['bookmark_folder_fill_keys_queued'], 10)

    def test_folder_fill_stops_on_unknown_delivery_and_respects_both_retry_limits(self):
        from labwc_bookmark_fixture import fill_manager_folder
        from labwc_mcp_client import DeliveryUnknown

        observed = Mock(return_value=(b'frame', {}))
        pause = Mock()
        send = Mock(side_effect=DeliveryUnknown('unknown delivery'))
        metrics = {}
        with self.assertRaises(DeliveryUnknown):
            fill_manager_folder(observed, send, metrics, pause=pause)
        send.assert_called_once_with('Ctrl+a', b'frame', {})
        pause.assert_not_called()
        self.assertEqual(metrics['bookmark_folder_fill_keys_queued'], 0)

        send = Mock(side_effect=NewDecisionRequired('stale'))
        metrics = {}
        with self.assertRaises(NewDecisionRequired):
            fill_manager_folder(observed, send, metrics, pause=pause)
        self.assertEqual(send.call_count, 6)
        self.assertEqual(metrics['bookmark_folder_fill_refreshes'], 5)

        send = Mock(side_effect=([NewDecisionRequired('stale')] * 4 + [None]) * 5)
        metrics = {}
        with self.assertRaises(NewDecisionRequired):
            fill_manager_folder(observed, send, metrics, pause=pause)
        self.assertEqual(metrics['bookmark_folder_fill_refreshes'], 16)
        self.assertEqual(metrics['bookmark_folder_fill_keys_queued'], 4)

    def test_model_choice_cannot_override_observed_menu_or_target(self):
        from labwc_bookmark_fixture import choose_manager_add

        menu = dict(document_status='matched', controls_status='checked', add_bookmark_count='1',
                    add_folder_count='1', add_bookmark_focused='1', add_folder_focused='0')
        window = Mock(_pin={}, observe=Mock(return_value=b'original-menu'))
        window._request.return_value = dict(isError=False, structuredContent=menu)
        policy = Mock(model='test-model', inference_ms=[2100])
        policy.decide.return_value = {'label': 'Add new folder'}
        metrics = {}
        target, image = choose_manager_add(window, policy, 'folder', 'add_folder', metrics)
        policy.decide.assert_called_once_with('folder', ['Add new bookmark', 'Add new folder'])
        self.assertEqual(metrics['bookmark_model_inference_ms'], [2100])
        window.observe.return_value = b'changed-menu'
        with self.assertRaisesRegex(ValueError, 'changed after model decision'):
            queue_manager_add(window, target, metrics, model_image=image, pause=Mock())
        policy.decide.return_value = {'label': 'Add new bookmark'}
        with self.assertRaisesRegex(ValueError, 'wrong observed bookmark action'):
            choose_manager_add(window, policy, 'folder', 'add_folder', metrics)
        window.step.assert_not_called()

    def test_folder_submit_refreshes_before_input_but_never_replays_unknown_delivery(self):
        from labwc_bookmark_fixture import submit_manager_folder
        from labwc_mcp_client import DeliveryUnknown

        editor = dict(save_focused='0')
        save = dict(save_focused='1')
        observe = Mock(side_effect=[(b'old', editor), (b'current', editor), (b'save', save)])
        send = Mock(side_effect=[NewDecisionRequired('view changed before input'), None, None])
        metrics = {}
        with patch('labwc_bookmark_fixture.time.sleep'):
            submit_manager_folder(observe, send, metrics)
        self.assertEqual([c.args for c in send.call_args_list], [
            ('Tab', b'old', editor), ('Tab', b'current', editor), ('Return', b'save', save)])
        self.assertEqual(metrics['bookmark_folder_submit_refreshes'], 1)
        self.assertTrue(metrics['bookmark_folder_save_queued'])

        observe = Mock(return_value=(b'save', save))
        send = Mock(side_effect=DeliveryUnknown('delivery unknown'))
        metrics = {}
        with self.assertRaises(DeliveryUnknown):
            submit_manager_folder(observe, send, metrics)
        send.assert_called_once_with('Return', b'save', save)
        self.assertNotIn('bookmark_folder_save_queued', metrics)

    def test_folder_submit_navigation_and_refresh_have_separate_limits(self):
        from labwc_bookmark_fixture import submit_manager_folder

        observe = Mock(return_value=(b'image', dict(save_focused='0')))
        send = Mock()
        with self.assertRaisesRegex(ValueError, 'did not reach the Save button'):
            submit_manager_folder(observe, send, {})
        self.assertEqual(send.call_count, 3)
        send = Mock(side_effect=NewDecisionRequired('image changing'))
        with patch('labwc_bookmark_fixture.time.sleep'):
            with self.assertRaises(NewDecisionRequired):
                submit_manager_folder(observe, send, {})
        self.assertEqual(send.call_count, 7)

    def test_manager_destination_waits_for_matching_document_and_selected_bar(self):
        from labwc_bookmark_fixture import wait_manager_destination

        ready = dict(document_status='matched', controls_status='checked', bookmark_bar_selected='0')
        selected = dict(ready, bookmark_bar_selected='1')
        inspect = Mock(side_effect=[NewDecisionRequired('window not ready'),
                                    dict(selected, document_status='document_changed'), ready, selected])
        sleep = Mock()
        self.assertEqual(wait_manager_destination(inspect, selected=True, pause=sleep), selected)
        self.assertEqual(inspect.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(wait_manager_destination(Mock(return_value=ready), pause=Mock()), ready)

    def test_manager_destination_wait_is_bounded_and_propagates_scope_errors(self):
        from labwc_bookmark_fixture import wait_manager_destination

        inspect = Mock(return_value=dict(document_status='matched', controls_status='checked',
                                         bookmark_bar_selected='0'))
        with self.assertRaisesRegex(NewDecisionRequired, 'destination could not be verified'):
            wait_manager_destination(inspect, selected=True, pause=Mock())
        self.assertEqual(inspect.call_count, 8)
        inspect = Mock(side_effect=ValueError('registered Chromium view changed'))
        with self.assertRaisesRegex(ValueError, 'registered Chromium view changed'):
            wait_manager_destination(inspect, pause=Mock())
        inspect.assert_called_once_with()

    def test_folder_keys_require_exact_target_focus_and_readback(self):
        from labwc_bookmark_fixture import folder_editor_key

        evidence = dict(document_status='matched', editor_status='checked', editor_kind='folder',
                        visible_dialogs='1', bookmark_bar_selected='1', name_count='1', name_enabled='1',
                        name_focused='1', url_count='0', folder_name_matches='false', save_count='1',
                        save_enabled='1', save_focused='0', cancel_focused='0')
        self.assertEqual(folder_editor_key(evidence, 'Shift+F', destination_verified=True), 'Shift+F')
        ready = dict(evidence, folder_name_matches='true', save_focused='1', name_focused='0')
        self.assertEqual(folder_editor_key(ready, 'Return', destination_verified=True), 'Return')
        # The modal can hide the selected tree item, so only an earlier proof
        # permits the key in that case. Neither state alone can authorize it.
        modal = dict(ready, bookmark_bar_selected='0')
        self.assertEqual(folder_editor_key(modal, 'Return', destination_verified=True), 'Return')
        with self.assertRaisesRegex(ValueError, 'target Bookmarks bar'):
            folder_editor_key(modal, 'Return')
        for changed, key in ((dict(ready, bookmark_bar_selected='2'), 'Return'),
                             (dict(ready, folder_name_matches='false'), 'Return'),
                             (dict(ready, save_focused='0'), 'Return'),
                             (dict(evidence, name_focused='0'), 'Ctrl+a'), (evidence, 'Ctrl+v')):
            with self.assertRaises(ValueError):
                folder_editor_key(changed, key, destination_verified=True)

    def test_folder_entry_rejects_wrong_pin_and_missing_menu_action_before_input(self):
        from labwc_bookmark_fixture import enter_manager_folder

        window = Mock(_pid=42, _pin=dict(compositor_pid='99', view_id='8'))
        for pin, metrics in (((42, '99', '9'), {'bookmark_add_action_queued': 'add_folder'}),
                             ((42, '99', '8'), {'bookmark_add_action_queued': 'add_bookmark'}),
                             (None, {'bookmark_add_action_queued': 'add_folder'})):
            with self.assertRaises(ValueError):
                enter_manager_folder(window, metrics, destination_pin=pin)
        window.observe.assert_not_called()
        window.step.assert_not_called()

    def test_add_selection_requires_verified_focus_and_never_submits_editor(self):
        menu = dict(document_status='matched', controls_status='checked', add_bookmark_count='1',
                    add_folder_count='1', add_bookmark_focused='1', add_folder_focused='0')
        folder_focused = dict(menu, add_bookmark_focused='0', add_folder_focused='1')
        self.assertEqual(manager_add_key(menu, 'add_bookmark'), 'Return')
        self.assertEqual(manager_add_key(menu, 'add_folder'), 'Down')
        self.assertEqual(manager_add_key(folder_focused, 'add_bookmark'), 'Up')
        for changed in (dict(menu, add_folder_count='2'), dict(menu, document_status='document_changed'),
                        dict(menu, add_folder_focused='1')):
            with self.assertRaises(NewDecisionRequired):
                manager_add_key(changed, 'add_bookmark')
        sent = []
        window = Mock(_pin={}, observe=Mock(return_value=b'image'))
        window.step.side_effect = lambda decide: sent.append(decide(b'image')['key'])
        window._request.side_effect = [dict(isError=False, structuredContent=item) for item in (menu, folder_focused)]
        metrics = {}
        queue_manager_add(window, 'add_folder', metrics, pause=Mock())
        self.assertEqual(sent, ['Down', 'Return'])
        self.assertEqual(metrics['bookmark_add_action_queued'], 'add_folder')

    def test_manager_enter_requires_unique_focused_organize_and_closed_menu(self):
        evidence = dict(document_status='matched', controls_status='checked', organize_count='1',
                        organize_focused='0', add_bookmark_count='0', add_folder_count='0')
        self.assertEqual(manager_organize_key(evidence), 'Tab')
        self.assertEqual(manager_organize_key(dict(evidence, organize_focused='1')), 'Return')
        for change in (dict(organize_count='2'), dict(add_folder_count='1'),
                       dict(controls_status='ax_budget'), dict(document_status='document_url_mismatch')):
            with self.assertRaises(NewDecisionRequired):
                manager_organize_key(dict(evidence, **change))

    def test_manager_controls_are_pinned_redacted_and_geometry_bound(self):
        window = Mock(_pin=dict(compositor_pid='99', view_id='0'))
        evidence = dict(document_status='matched', controls_status='checked',
                        organize_count='1', organize_bounds='743,79,20,22,800,600')
        window._request.return_value = dict(isError=False, structuredContent=evidence)
        metrics = {}
        self.assertEqual(inspect_manager_controls(window, metrics), evidence)
        window._request.assert_called_once_with('inspect_bookmark_manager', compositor_pid='99', view_id='0')
        self.assertEqual(manager_control_point(evidence, 'organize', 800, 600), (753, 90))
        for invalid in (dict(evidence, organize_count='2'), dict(evidence, document_status='document_url_mismatch'),
                        dict(evidence, organize_bounds='743,79,20,22,801,600')):
            with self.assertRaises(NewDecisionRequired):
                manager_control_point(invalid, 'organize', 800, 600)
        window._request.return_value = dict(isError=False, structuredContent=dict(evidence, raw_url='private'))
        with self.assertRaises(ValueError):
            inspect_manager_controls(window, metrics)
        self.assertEqual(metrics, {'bookmark_manager_controls': [evidence]})

    def test_drag_requires_unique_source_and_destination_in_separate_panes(self):
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n'
        bar = ('5\t1\t1\t1\t1\t90\t225\t150\t36\t95\tBookmarks\n'
               '5\t1\t1\t1\t1\t252\t225\t55\t36\t95\tbar\n')
        other = ('5\t1\t1\t1\t2\t90\t300\t80\t36\t95\tOther\n'
                 '5\t1\t1\t1\t2\t188\t300\t150\t36\t95\tbookmarks\n')
        orders = '5\t1\t2\t1\t1\t1020\t480\t90\t36\t95\tOrders\n'
        self.assertEqual(manager_drag_action(header + bar + other + orders, 800, 600),
                         dict(tool='drag', from_x=355, from_y=166, to_x=55, to_y=81))
        for rows in (bar + orders, bar + other + orders * 2,
                     bar + bar + other + orders, bar + other + orders.replace('1020', '90')):
            with self.assertRaises(NewDecisionRequired):
                manager_drag_action(header + rows, 800, 600)

    def test_drag_checks_persisted_result_without_clipboard_or_delete_fallback(self):
        perform, await_placement = Mock(), Mock(side_effect=[None, RuntimeError('not moved')])
        with self.assertRaisesRegex(RuntimeError, 'not moved'):
            move_saved_bookmark(perform, await_placement, drag=True)
        self.assertEqual([call.args[0] for call in perform.call_args_list],
                         ['choose_other_bookmarks', 'drag_saved_page'])
        self.assertEqual(perform.call_args.kwargs, {'drag': True})
        self.assertEqual(await_placement.call_args.args[0], {'bookmark_bar': 1, 'other': 0, 'synced': 0})

    def test_paste_verifies_open_folder_not_only_sidebar(self):
        perform = Mock()
        move_saved_bookmark(perform, Mock())
        paste = next(call for call in perform.call_args_list if call.args[0] == 'paste_saved_page')
        self.assertEqual(paste.args[1], 'Bookmarks bar')
        self.assertEqual(paste.kwargs, {'sidebar': True, 'key': 'Ctrl+v', 'require_heading': 'Bookmarks bar'})

    def test_folder_heading_rejects_sidebar_only_and_duplicate_content_labels(self):
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n'
        side = ('5\t1\t1\t1\t1\t90\t225\t150\t36\t95\tBookmarks\n'
                '5\t1\t1\t1\t1\t252\t225\t55\t36\t95\tbar\n')
        content = ('5\t1\t2\t1\t1\t900\t225\t150\t36\t95\tBookmarks\n'
                   '5\t1\t2\t1\t1\t1062\t225\t55\t36\t95\tbar\n')
        status = {}
        with self.assertRaises(NewDecisionRequired):
            manager_folder_heading(header + side, 'Bookmarks bar', 800, 600, status=status)
        self.assertEqual(status['content_heading:Bookmarks bar']['outside_pane'], 1)
        self.assertEqual(manager_folder_heading(header + side + content, 'Bookmarks bar', 800, 600), (325, 81))
        with self.assertRaises(NewDecisionRequired):
            manager_folder_heading(header + side + content * 2, 'Bookmarks bar', 800, 600)

    def test_crop_requires_valid_unique_weak_word_and_both_sidebar_controls(self):
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n'
        sidebar = ('5\t1\t1\t1\t1\t90\t225\t150\t36\t95\tBookmarks\n'
                   '5\t1\t1\t1\t1\t252\t225\t55\t36\t95\tbar\n'
                   '5\t1\t1\t1\t2\t90\t300\t80\t36\t95\tOther\n'
                   '5\t1\t1\t1\t2\t188\t300\t150\t36\t95\tbookmarks\n')
        word = '5\t1\t2\t1\t1\t1020\t480\t90\t36\t42\tStart\n'
        self.assertEqual(weak_start_region(header + sidebar + word, 800, 600), (1011, 471, 1119, 525))
        for rows in (word, sidebar + word * 2, sidebar + word.replace('1020', '100'),
                     sidebar + word.replace('1020', '2390'), sidebar + word.replace('\t42\t', '\t95\t')):
            self.assertIsNone(weak_start_region(header + rows, 800, 600))

    def test_cropped_verification_keeps_confidence_and_pixel_bounds(self):
        header = 'level\tleft\ttop\twidth\theight\tconf\ttext\n'
        word = '5\t12\t12\t90\t36\t95\tStart\n'
        self.assertTrue(exact_start_word(header + word, 140, 80))
        for rows in (word * 2, word.replace('Start', 'Stats'), word.replace('\t95\t', '\t64\t'),
                     word.replace('\t90\t', '\t200\t')):
            self.assertFalse(exact_start_word(header + rows, 140, 80))

    def test_bookmark_move_never_deletes_if_copy_did_not_persist(self):
        perform = Mock()
        await_placement = Mock(side_effect=[None, RuntimeError('not persisted')])
        with self.assertRaisesRegex(RuntimeError, 'not persisted'):
            move_saved_bookmark(perform, await_placement)
        keys = [call.kwargs['key'] for call in perform.call_args_list if 'key' in call.kwargs]
        self.assertEqual(keys, ['Ctrl+c', 'Ctrl+v'])

    def test_bookmark_move_requires_source_pane_evidence_before_deleting(self):
        perform, await_placement = Mock(), Mock()
        move_saved_bookmark(perform, await_placement)
        keys = [call.kwargs['key'] for call in perform.call_args_list if 'key' in call.kwargs]
        self.assertEqual(keys, ['Ctrl+c', 'Ctrl+v', 'Delete'])
        self.assertEqual(perform.call_args.kwargs['require_heading'], 'Other bookmarks')
        self.assertEqual([call.args[0] for call in await_placement.call_args_list], [
            {'bookmark_bar': 0, 'other': 1, 'synced': 0},
            {'bookmark_bar': 1, 'other': 1, 'synced': 0},
            {'bookmark_bar': 1, 'other': 1, 'synced': 0},
            {'bookmark_bar': 1, 'other': 0, 'synced': 0},
        ])

    def test_alternate_short_label_ocr_requires_unambiguous_manager(self):
        labels = {'Bookmarks bar': {'accepted': 1}, 'Other bookmarks': {'accepted': 1},
                  'Start': {'accepted': 0, 'exact': 1}}
        self.assertTrue(retry_short_label(labels, 'Start'))
        self.assertFalse(retry_short_label(labels, 'Orders'))
        self.assertFalse(retry_short_label({**labels, 'Start': {'accepted': 0, 'exact': 2}}, 'Start'))
        self.assertFalse(retry_short_label({**labels, 'Other bookmarks': {'accepted': 2}}, 'Start'))

    def test_manager_screen_hints_do_not_return_arbitrary_ocr_text(self):
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\ttext\n'
        prose = ('5\t1\t1\t1\t1\tRestore\n5\t1\t1\t1\t1\tpages\n'
                 '5\t1\t1\t1\t2\tsynthetic-unrelated\n')
        self.assertEqual(manager_screen_hints(header + prose), {
            'recognized_words': 3, 'manager_search': False, 'restore_prompt': True,
            'new_tab': False, 'load_error': False,
        })
        self.assertEqual(manager_screen_hints(header)['recognized_words'], 0)

    def test_manager_locale_is_scoped_to_browser_child(self):
        env = {'LANG': 'zh_CN.UTF-8', 'LANGUAGE': 'zh_CN:zh', 'WAYLAND_DISPLAY': 'wayland-test'}
        argv = ['/usr/bin/chromium', '--user-data-dir=/isolated/profile', 'chrome://bookmarks/']
        launch, child_env = english_chromium_environment(argv, env)
        self.assertEqual(launch, [*argv[:-1], '--lang=en-US', argv[-1]])
        self.assertEqual((child_env['LANG'], child_env['LC_ALL'], child_env['LANGUAGE']),
                         ('C.UTF-8', 'C.UTF-8', 'en_US:en'))
        self.assertEqual(child_env['WAYLAND_DISPLAY'], env['WAYLAND_DISPLAY'])
        self.assertEqual(env['LANG'], 'zh_CN.UTF-8')
        self.assertNotIn('LC_ALL', env)

    def test_manager_ocr_diagnostics_count_rejections_without_retaining_raw_text(self):
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n'
        rows = (
            ('5\t1\t1\t1\t1\t90\t225\t150\t36\t42\tBookmarks\n'
             '5\t1\t1\t1\t1\t252\t225\t55\t36\t95\tbar\n')
            + ('5\t1\t1\t1\t2\t900\t270\t150\t36\t95\tBookmarks\n'
               '5\t1\t1\t1\t2\t1062\t270\t55\t36\t95\tbar\n')
            + ('5\t1\t1\t1\t3\t90\t300\t80\t36\t95\tOther\n'
               '5\t1\t1\t1\t3\t188\t300\t150\t36\t95\tbookmarks\n')
            + '5\t1\t2\t1\t1\t1020\t480\t90\t36\t95\tUnrelated\n'
        )
        status = {}
        with self.assertRaises(NewDecisionRequired):
            manager_destination(header + rows, 800, 600, 'Other bookmarks', sidebar=True, status=status)
        self.assertEqual(status, {
            'Bookmarks bar': dict(exact=2, low_confidence=1, invalid_geometry=0, outside_pane=1, accepted=0),
            'Other bookmarks': dict(exact=1, low_confidence=0, invalid_geometry=0, outside_pane=0, accepted=1),
        })

    def test_manager_destination_requires_both_sidebar_controls(self):
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n'
        bar = ('5\t1\t1\t1\t1\t90\t225\t150\t36\t95\tBookmarks\n'
               '5\t1\t1\t1\t1\t252\t225\t55\t36\t95\tbar\n')
        other = ('5\t1\t1\t1\t2\t90\t300\t80\t36\t95\tOther\n'
                 '5\t1\t1\t1\t2\t188\t300\t150\t36\t95\tbookmarks\n')
        orders = '5\t1\t2\t1\t1\t1020\t480\t90\t36\t95\tOrders\n'
        self.assertEqual(manager_destination(header + bar + other + orders, 800, 600, 'Orders'), (355, 166))
        for text in (header + bar + orders, header + other + orders, header + bar + other + orders * 2):
            with self.assertRaises(NewDecisionRequired):
                manager_destination(text, 800, 600, 'Orders')

    def test_provisional_view_requires_unique_active_view_owned_by_spawned_pid(self):
        proc = Mock(pid=30, **{'poll.return_value': None})
        view = {'pid': 30, 'visible': True, 'activated': True, 'type': 'xdg_shell',
                'title': 'Unexpected locale title', 'id': 2}
        self.assertEqual(wait_chromium(proc, lambda: {'pid': 10, 'views': [view]}, title=None), (10, 2))
        for views in ([dict(view, pid=40)], [dict(view, activated=False)], [view, dict(view, id=3)]):
            with self.assertRaisesRegex(RuntimeError, 'no unique active Chromium'):
                wait_chromium(proc, lambda: {'pid': 10, 'views': views}, title=None, seconds=.01)

    def test_manager_ocr_requires_an_exact_unique_label_in_the_expected_pane(self):
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n'
        other = '5\t1\t1\t1\t1\t90\t300\t80\t36\t95\tOther\n'
        bookmarks = '5\t1\t1\t1\t1\t188\t300\t150\t36\t95\tbookmarks\n'
        orders = '5\t1\t2\t1\t1\t1020\t480\t90\t36\t95\tOrders\n'
        self.assertEqual(manager_label(header+other+bookmarks+orders, 'Other bookmarks', 800, 600,
                                       sidebar=True), (43, 106))
        self.assertEqual(manager_label(header+orders, 'Orders', 800, 600), (355, 166))
        with self.assertRaises(NewDecisionRequired):
            manager_label(header+orders+orders, 'Orders', 800, 600)
        with self.assertRaises(NewDecisionRequired):
            manager_label(header+other+bookmarks, 'Other bookmarks', 800, 600)
        with self.assertRaises(NewDecisionRequired):
            manager_label(header+other+bookmarks.replace('\t95\t', '\t10\t'), 'Other bookmarks', 800, 600,
                          sidebar=True)

    def test_folder_navigation_requires_the_new_bookmark_to_exist_once(self):
        self.assertEqual(destination_probe_steps({'bookmark_bar': 0, 'other': 1, 'synced': 0}),
                         ('Tab', 'Home', 'Return'))
        self.assertEqual(destination_probe_steps({'bookmark_bar': 1, 'other': 0, 'synced': 0}), ())
        for placement in ({'bookmark_bar': 0, 'other': 0, 'synced': 0},
                          {'bookmark_bar': 1, 'other': 1, 'synced': 0}):
            with self.assertRaisesRegex(RuntimeError, 'unexpected bookmark placement'):
                destination_probe_steps(placement)

    def test_accessibility_setting_requires_an_in_memory_headless_bus(self):
        with patch('labwc_bookmark_fixture.subprocess.run') as write:
            with self.assertRaisesRegex(RuntimeError, 'private memory-backed'):
                enable_private_a11y({'WLR_BACKENDS': 'headless', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/fake'})
            write.assert_not_called()

    def test_accessibility_setting_is_verified_on_the_same_bus(self):
        env = {'WLR_BACKENDS': 'headless', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/fake',
               'GSETTINGS_BACKEND': 'memory'}
        with patch('labwc_bookmark_fixture.subprocess.run') as write, \
                patch('labwc_bookmark_fixture.subprocess.check_output', return_value='(<true>,)\n') as check:
            enable_private_a11y(env)
            self.assertEqual(write.call_args.args[0][-4:],
                             ['org.freedesktop.DBus.Properties.Set', 'org.a11y.Status', 'IsEnabled', '<true>'])
            self.assertIs(write.call_args.kwargs['env'], check.call_args.kwargs['env'])

    def test_existing_start_does_not_count_as_added_page(self):
        roots = {'bookmark_bar': {'children': [{'type': 'url', 'url': 'file:///start.html'}]},
                 'other': {'children': [{'type': 'url', 'url': 'file:///page.html'}]},
                 'synced': {'children': []}}
        self.assertEqual(locations({'roots': roots}, 'file:///page.html'),
                         {'bookmark_bar': 0, 'other': 1, 'synced': 0})

    def test_duplicate_entries_are_not_hidden(self):
        entry = {'type': 'url', 'url': 'file:///page.html'}
        roots = {'bookmark_bar': {'children': [entry, entry]}, 'other': {'children': []}, 'synced': {'children': []}}
        self.assertEqual(locations({'roots': roots}, entry['url'])['bookmark_bar'], 2)

    def test_foreign_matching_title_cannot_replace_chromium_window(self):
        proc = Mock(pid=30, **{'poll.return_value': None})
        view = {'pid': 40, 'visible': True, 'activated': True, 'type': 'xdg_shell', 'title': 'Orders - Chromium', 'id': 2}
        with self.assertRaisesRegex(RuntimeError, 'no unique active Chromium'):
            wait_chromium(proc, lambda: {'pid': 10, 'views': [view]}, seconds=.01)
        matching = dict(view, pid=30, id=3)
        self.assertEqual(wait_chromium(proc, lambda: {'pid': 10, 'views': [view, matching]}), (10, 3))

    def test_manager_readiness_keeps_counts_without_exposing_window_titles(self):
        proc = Mock(pid=30, **{'poll.return_value': None})
        status = {}
        view = {'pid': 30, 'visible': True, 'activated': False, 'type': 'xdg_shell',
                'title': 'Bookmark Manager - Chromium', 'id': 2}
        snapshot = lambda: {'pid': 10, 'views': [view]}
        with self.assertRaisesRegex(RuntimeError, 'no unique active Chromium'):
            wait_chromium(proc, snapshot, title=('Bookmarks', 'Bookmark Manager'), seconds=.01, status=status)
        self.assertEqual(status, {'owned_views': 1, 'visible_views': 1, 'matching_views': 1,
                                  'active_matching_views': 0})
        view['activated'] = True
        self.assertEqual(wait_chromium(proc, snapshot, title=('Bookmarks', 'Bookmark Manager'), status=status),
                         (10, 2))
        self.assertEqual(status['active_matching_views'], 1)


if __name__ == '__main__':
    unittest.main()
