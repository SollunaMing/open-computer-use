"""Offline tests for the isolated rename entry path."""

import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_mcp_client import DeliveryUnknown, NewDecisionRequired
from labwc_rename_fixture import (caret_text_bounds, file_menu_point, locate_file_menu, match_caret_samples, menu_hints,
                                  observed_caret_off_frame, open_edit_menu,
                                  probe_name_from_tsv, read_probe_name, rename_escape_control,
                                  rename_frame_delta, rename_point, rename_status, rename_step)


HEADER = 'level\ttext\tleft\ttop\twidth\theight\tconf\n'
SOURCE = '5\ttodo_list_Jan_1\t30\t60\t120\t24\t96\n'
OTHER = '5\tkeep.txt\t200\t60\t55\t24\t92\n'
PROBE_HEADER = HEADER.rstrip('\n') + '\tpage_num\tblock_num\tpar_num\tline_num\n'


def probe_word(text, x=10, y=30, width=70, confidence=95, line=1):
    return f'5\t{text}\t{x}\t{y}\t{width}\t20\t{confidence}\t1\t1\t1\t{line}\n'


class RenameTest(unittest.TestCase):
    def test_matching_caret_samples_requires_repeat_and_unique_span(self):
        point = (30, 24)
        bounds = (10, 14, 80, 26)

        def locate(end, home, observed_point):
            self.assertEqual(observed_point, point)
            if (end, home) == (b'end on', b'home on'):
                return bounds
            raise ValueError('one or both caret positions are not visible')

        first = (b'end off', b'end on')
        home = (b'home off', b'home on')
        again = (b'end on', b'end off')
        with patch('labwc_rename_fixture.caret_text_bounds', side_effect=locate):
            self.assertEqual(match_caret_samples(first, home, again, point), (b'end on', b'home on', bounds))
            with self.assertRaisesRegex(ValueError, 'no identical End frame'):
                match_caret_samples(first, home, (b'unrelated',), point)
            with self.assertRaisesRegex(ValueError, 'did not identify one text span'):
                match_caret_samples(first, (b'home off',), again, point)
        with patch('labwc_rename_fixture.caret_text_bounds', side_effect=[bounds, (11, 14, 80, 26)]):
            with self.assertRaisesRegex(ValueError, 'did not identify one text span'):
                match_caret_samples((b'end on',), home, (b'end on',), point)

    def test_caret_text_bounds_requires_two_thin_local_columns(self):
        from PIL import Image, ImageDraw

        def png(image):
            stream = io.BytesIO()
            image.save(stream, format='PNG')
            return stream.getvalue()

        base = Image.new('RGB', (300, 160), 'white')
        end, home = base.copy(), base.copy()
        ImageDraw.Draw(end).line((150, 75, 150, 85), fill='black')
        ImageDraw.Draw(home).line((70, 75, 70, 85), fill='black')
        self.assertEqual(caret_text_bounds(png(end), png(home), (120, 80)), (66, 72, 155, 89))
        off, end_on, home_on = png(base), png(end), png(home)
        bounds = (66, 72, 155, 89)
        self.assertEqual(observed_caret_off_frame((off, end_on), (home_on, off), (end_on, off),
                                                   end_on, home_on, bounds), off)
        self.assertIsNone(observed_caret_off_frame((end_on,), (home_on, off), (end_on, off),
                                                   end_on, home_on, bounds))
        unrelated = base.copy()
        unrelated.putpixel((280, 140), (0, 0, 0))
        changed = png(unrelated)
        self.assertIsNone(observed_caret_off_frame((changed,), (changed,), (changed,), end_on, home_on, bounds))
        with self.assertRaisesRegex(ValueError, 'two distinct caret columns'):
            caret_text_bounds(png(end), png(base), (120, 80))
        with self.assertRaisesRegex(ValueError, 'does not bracket'):
            caret_text_bounds(png(end), png(home), (65, 80))
        home.putpixel((280, 140), (0, 0, 0))
        with self.assertRaisesRegex(ValueError, 'not confined'):
            caret_text_bounds(png(end), png(home), (120, 80))

    def test_probe_joins_only_confident_adjacent_words_on_one_line(self):
        first = probe_word('todo_list_')
        last = probe_word('Jan_1', x=83, width=52)
        checks = {}
        self.assertEqual(probe_name_from_tsv(PROBE_HEADER + last + first, 200, 100, checks), 'todo_list_Jan_1')
        self.assertTrue(checks['split_name_match'])
        for word in (probe_word('Jan_1', x=100), probe_word('Jan_1', x=83, line=2),
                     probe_word('Jan_1', x=83, confidence=50), probe_word('Jan_1', x=195)):
            with self.subTest(word=word):
                self.assertIsNone(probe_name_from_tsv(PROBE_HEADER + first + word, 200, 100, {}))

    def test_probe_refuses_competing_names_across_readings(self):
        from PIL import Image

        frame = io.BytesIO()
        Image.new('L', (230, 160), 'white').save(frame, format='PNG')
        readings = [Mock(stdout=(PROBE_HEADER + probe_word(name)).encode())
                    for name in ('todo_list_Jan_1', 'todo_list_Jan_2', 'private-text')]
        checks = []
        with patch('labwc_rename_fixture.ocr_process', return_value=('tesseract', {})), \
             patch('labwc_rename_fixture.subprocess.run', side_effect=readings):
            self.assertIsNone(read_probe_name(frame.getvalue(), (115, 80), None, checks=checks))
        self.assertEqual(len(checks), 3)
        self.assertNotIn('private-text', str(checks))

    def test_character_probe_reads_the_original_before_editing(self):
        for original, replacement, commit in (
            (None, 'todo_list_Jan_2', True),
            ('todo_list_Jan_1', 'todo_list_Jan_2', False),
            ('todo_list_Jan_1', None, True),
            ('todo_list_Jan_1', 'todo_list_Jan_2', True),
        ):
            with self.subTest(original=original, replacement=replacement, commit=commit):
                window = Mock()
                frames = iter((b'editing', b'end', b'home', b'end', b'marked', b'edited'))
                window.observe.side_effect = ([b'end'] * 4 + [b'home'] * 4 + [b'end'] * 4
                                              + [b'marked', b'edited', b'selected'])
                actions = []
                window.step.side_effect = lambda decide: actions.append(decide(next(frames))) or 'queued'
                view = dict(pid=42, id=0, visible=True, activated=True, type='xdg_shell')
                metrics = {}

                def delta(a, b, _point):
                    count = 0 if a == b else 22 if {a, b} == {b'home', b'end'} else 120
                    return {'label_changed_pixels': count, 'other_changed_pixels': 0}

                with patch('labwc_rename_fixture.rename_frame_delta', side_effect=delta), \
                     patch('labwc_rename_fixture.time.sleep'), \
                     patch('labwc_rename_fixture.caret_text_bounds', return_value=(10, 14, 80, 26)), \
                     patch('labwc_rename_fixture.read_probe_name', side_effect=[original, replacement]):
                    args = (window, lambda: {'pid': 99, 'views': [view]}, 42, (99, 0),
                            (30, 24), b'selected', b'editing', metrics)
                    if original is None:
                        with self.assertRaisesRegex(ValueError, 'source name'):
                            rename_escape_control(*args, caret=True, probe_character=True, commit_probe=commit)
                    elif replacement is None:
                        with self.assertRaisesRegex(ValueError, 'replacement or cancellation'):
                            rename_escape_control(*args, caret=True, probe_character=True, commit_probe=commit)
                    else:
                        rename_escape_control(*args, caret=True, probe_character=True, commit_probe=commit)
                committed = original is not None and replacement is not None and commit
                expected = ['End', 'Home', 'End'] + ([] if original is None else
                                                     ['Shift+Left', '2', 'Return' if committed else 'Escape'])
                self.assertEqual([action['key'] for action in actions], expected)
                self.assertEqual(metrics.get('rename_commit_queued', False), committed)
                self.assertEqual(metrics.get('rename_probe_cancel_verified', False),
                                 original is not None and replacement is not None and not commit)
                self.assertEqual(metrics['rename_probe_caret_sample_counts'], [4, 4, 4])

    def test_caret_comparison_uses_only_navigation_and_cancel(self):
        window = Mock()
        window.observe.side_effect = [b'end', b'home', b'end', b'selected', b'editing']
        frames = iter((b'editing', b'end', b'home', b'end', b'selected', b'editing'))
        actions = []
        window.step.side_effect = lambda decide: actions.append(decide(next(frames))) or 'queued'
        view = dict(pid=42, id=0, visible=True, activated=True, type='xdg_shell')
        metrics = {}

        def delta(a, b, _point):
            return {'label_changed_pixels': 0 if a == b else 1000, 'other_changed_pixels': 0}

        with patch('labwc_rename_fixture.rename_frame_delta', side_effect=delta), patch('labwc_rename_fixture.time.sleep'):
            rename_escape_control(window, lambda: {'pid': 99, 'views': [view]}, 42, (99, 0),
                                  (30, 24), b'selected', b'editing', metrics, caret=True)
        self.assertEqual([action['key'] for action in actions], ['End', 'Home', 'End', 'Escape', 'F2', 'Escape'])
        self.assertEqual(metrics['rename_caret_control']['end_to_end'], delta(b'end', b'end', None))

    def test_edit_menu_refreshes_baseline_after_a_pre_input_refusal(self):
        window, decide, metrics = Mock(), Mock(return_value={'tool': 'click', 'x': 17, 'y': 16}), {}
        shots = iter((b'changed', b'changed'))

        def step(callback):
            self.assertEqual(callback(next(shots)), decide.return_value)
            return 'queued'

        window.step.side_effect = step
        with patch('labwc_rename_fixture.time.sleep'), patch(
            'labwc_rename_fixture.observe_menu_ax',
            side_effect=[(b'original', {'showing_menu_items': 5}), (b'changed', {'showing_menu_items': 6})],
        ) as baseline:
            open_edit_menu(window, decide, metrics)
        self.assertEqual(baseline.call_count, 2)
        decide.assert_called_once_with(b'changed')
        self.assertEqual(metrics['rename_menu_ax_before'], {'showing_menu_items': 6})
        self.assertEqual(metrics['rename_menu_baseline_attempts'], 2)

    def test_edit_menu_aborts_on_baseline_refusal_or_unknown_delivery(self):
        for baseline_failure in (True, False):
            with self.subTest(baseline_failure=baseline_failure):
                window, metrics = Mock(), {}
                window.step.side_effect = DeliveryUnknown('uncertain')
                with patch('labwc_rename_fixture.observe_menu_ax') as baseline:
                    if baseline_failure:
                        baseline.side_effect = NewDecisionRequired('read-only inspection refused')
                    else:
                        baseline.return_value = (b'frame', {'showing_menu_items': 6})
                    with self.assertRaises(NewDecisionRequired if baseline_failure else DeliveryUnknown):
                        open_edit_menu(window, Mock(), metrics)
                baseline.assert_called_once_with(window)
                self.assertEqual(window.step.call_count, 0 if baseline_failure else 1)
                self.assertNotIn('rename_menu_ax_before', metrics)

    def test_menu_strip_fallback_uses_only_one_complete_observation(self):
        file = '5\tFile\t30\t36\t45\t24\t96\n'
        edit = '5\tEdit\t90\t36\t45\t24\t95\n'
        view = '5\tView\t150\t36\t54\t24\t97\n'
        frame = b'bound frame'
        metrics = {}
        with patch('labwc_rename_fixture.rename_ocr', side_effect=[(HEADER + file, 300, 200),
                                                                   (HEADER + file + edit + view, 300, 200)]) as ocr:
            self.assertEqual(locate_file_menu(frame, None, metrics), (17, 16))
        self.assertEqual([call.kwargs for call in ocr.call_args_list], [{'menu_strip': False}, {'menu_strip': True}])
        self.assertEqual([call.args[0] for call in ocr.call_args_list], [frame, frame])
        self.assertIn('rejection', metrics['rename_menu_ocr'][0])
        self.assertEqual(metrics['rename_menu_ocr'][1]['variant'], 'top_strip')
        with patch('labwc_rename_fixture.rename_ocr', side_effect=[(HEADER + file, 300, 200),
                                                                   (HEADER + edit + view, 300, 200)]):
            with self.assertRaisesRegex(NewDecisionRequired, 'missing or ambiguous'):
                locate_file_menu(frame, None, {})

    def test_file_menu_point_requires_aligned_unique_labels(self):
        file = '5\tFile\t30\t36\t45\t24\t96\n'
        edit = '5\tEdit\t90\t36\t45\t24\t95\n'
        view = '5\tView\t150\t36\t54\t24\t97\n'
        counts = {}
        self.assertEqual(file_menu_point(HEADER + view + file + edit, 300, 200, counts), (17, 16))
        self.assertEqual(counts, {'File': 1, 'Edit': 1, 'View': 1})
        for rows in (file + edit, file*2 + edit + view, file + edit + view.replace('97', '40'),
                     file + edit + view.replace('\t36\t', '\t80\t')):
            with self.subTest(rows=rows), self.assertRaises(NewDecisionRequired):
                file_menu_point(HEADER + rows, 300, 200, {})

    def test_menu_hints_keep_only_fixed_same_line_evidence(self):
        header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttext\n'
        text = ('5\t1\t1\t1\t1\t15\tFile\n5\t1\t1\t1\t1\t66\tProperties\n'
                '5\t1\t1\t1\t2\t18\tFolder\n5\t1\t1\t1\t3\t25\tProperties\n'
                '5\t1\t1\t1\t4\t19\tRename\n5\t1\t1\t1\t4\t65\tprivate-text\n')
        self.assertEqual(menu_hints(header + text),
                         {'file_properties_lines': 1, 'folder_properties_lines': 0, 'rename_lines': 1})

    def test_escape_control_reopens_only_after_observing_reversal(self):
        for restored in (True, False):
            with self.subTest(restored=restored):
                window = Mock()
                escaped = b'selected' if restored else b'unexpected'
                window.observe.side_effect = [escaped, b'editing']
                frames = iter((b'editing', escaped, b'editing'))
                window.step.side_effect = lambda decide: actions.append(decide(next(frames))) or 'queued'
                actions = []
                view = {'pid': 42, 'id': 0, 'visible': True, 'activated': True, 'type': 'xdg_shell'}
                metrics = {}

                def delta(a, b, _point):
                    return {'label_changed_pixels': 0 if a == b else 1000, 'other_changed_pixels': 0}

                with patch('labwc_rename_fixture.rename_frame_delta', side_effect=delta), patch('labwc_rename_fixture.time.sleep'):
                    rename_escape_control(window, lambda: {'pid': 99, 'views': [view]}, 42, (99, 0),
                                          (30, 24), b'selected', b'editing', metrics)
                self.assertEqual([a['key'] for a in actions], ['Escape', 'F2', 'Escape'] if restored else ['Escape'])
                self.assertEqual('editing_to_reopen' in metrics['rename_escape_control'], restored)

    def test_escape_control_refuses_if_the_pinned_window_loses_focus(self):
        window = Mock()
        window.step.side_effect = lambda decide: decide(b'editing')
        view = {'pid': 42, 'id': 0, 'visible': True, 'activated': False, 'type': 'xdg_shell'}
        with self.assertRaisesRegex(RuntimeError, 'lost its original active window'):
            rename_escape_control(window, lambda: {'pid': 99, 'views': [view]}, 42, (99, 0),
                                  (30, 24), b'selected', b'editing', {})
        window.step.assert_called_once()
        window.observe.assert_not_called()

    def test_frame_delta_separates_label_from_other_pixels(self):
        from PIL import Image

        def png(image):
            buf = io.BytesIO()
            image.save(buf, format='PNG')
            return buf.getvalue()

        before = Image.new('RGB', (300, 120), 'white')
        after = before.copy()
        after.putpixel((60, 48), (8, 8, 8))
        after.putpixel((260, 90), (0, 0, 0))
        self.assertEqual(rename_frame_delta(png(before), png(after), (60, 48)),
                         {'label_changed_pixels': 1, 'other_changed_pixels': 1})
        with self.assertRaises(ValueError):
            rename_frame_delta(png(before), png(after.resize((250, 100))), (60, 48))

    def test_retries_only_pre_input_refusals_with_new_decisions(self):
        window = Mock()
        window.step.side_effect = [NewDecisionRequired('changed'), 'queued']
        decide, refusals = Mock(), []
        with patch('labwc_rename_fixture.time.sleep'):
            rename_step(window, decide, refusals)
        self.assertEqual(window.step.call_count, 2)
        self.assertEqual(refusals, ['changed'])

    def test_unknown_delivery_and_unexpected_ack_are_not_retried(self):
        for result in (DeliveryUnknown('uncertain'), 'unexpected'):
            window = Mock()
            window.step.side_effect = [result]
            with self.assertRaises(RuntimeError):
                rename_step(window, Mock(), [])
            window.step.assert_called_once()

    def test_pre_input_retry_budget_is_bounded(self):
        window = Mock()
        window.step.side_effect = NewDecisionRequired('changed')
        refusals = []
        with patch('labwc_rename_fixture.time.sleep'), self.assertRaises(NewDecisionRequired):
            rename_step(window, Mock(), refusals)
        self.assertEqual(window.step.call_count, 4)
        self.assertEqual(refusals, ['changed'] * 4)

    def test_selects_only_unique_target_with_visible_neighbor(self):
        counts = {}
        self.assertEqual(rename_point(HEADER + OTHER + SOURCE, 100, 100, 3, counts), (30, 24))
        self.assertEqual(counts, {'source_matches': 1, 'neighbor_matches': 1})

    def test_rejects_missing_duplicate_weak_or_overlapping_labels(self):
        for rows in (SOURCE, SOURCE * 2 + OTHER, SOURCE.replace('96', '32') + OTHER,
                     SOURCE + OTHER.replace('200', '100'), SOURCE + OTHER.replace('200', '290')):
            with self.subTest(rows=rows), self.assertRaises(NewDecisionRequired):
                rename_point(HEADER + rows, 100, 100, 3, {})

    def test_redacted_status_does_not_confuse_a_peer_with_a_child(self):
        owner = {'pid': 42, 'visible': True, 'type': 'xdg_shell'}
        parent = dict(owner, id=0, activated=False, title='workspace')
        child = dict(owner, id=1, parent_view_id=0, activated=True, title='Rename')
        doc = {'pid': 99, 'views': [parent, child]}
        self.assertEqual(rename_status(doc, 42, (99, 0)), {
            'same_compositor': True, 'visible_owned_views': 2, 'original_active': False,
            'active_native_children': 1, 'rename_title_matches': 1})
        child['parent_view_id'] = False
        self.assertEqual(rename_status(doc, 42, (99, 0))['active_native_children'], 0)


if __name__ == '__main__':
    unittest.main()
