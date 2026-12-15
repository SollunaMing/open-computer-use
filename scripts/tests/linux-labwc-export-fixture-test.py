"""Offline checks for bounded, redacted export dialog OCR."""

import base64
import io
from pathlib import Path
import sys
import tempfile
import unittest
from hashlib import sha256
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from labwc_export_fixture import (POPUP_TSV_FIELDS, classify_selected_filter, confirm_selected_format,
                                  export_filter_bounds, export_frame_hints, filename_label_anchor,
                                  observe_filename_label, same_export_target_evidence,
                                  export_label_hints, popup_click_target, popup_format_rows, popup_html_locator,
                                  selected_calc_html, unchanged_export_workspace)


class ExportFixtureTest(unittest.TestCase):
    def test_fixed_labels_are_boolean_only_and_case_insensitive(self):
        text = 'File name\nFile type\nHTML Document (Calc)\nExport\nCancel\nUnrelated path.xlsx'
        hints = export_label_hints(text)
        self.assertEqual(hints['file name'], True)
        self.assertEqual(hints['file type'], True)
        self.assertEqual(hints['html document (calc)'], True)
        self.assertEqual(hints['export'], True)
        self.assertEqual(hints['cancel'], True)
        self.assertNotIn('Unrelated path.xlsx', hints)
        self.assertTrue(all(type(value) is bool for value in hints.values()))

    def test_tesseract_output_is_reduced_to_fixed_labels_and_dimensions(self):
        from PIL import Image

        image = Image.new('RGB', (120, 80), 'white')
        stream = io.BytesIO()
        image.save(stream, format='PNG')
        tsv = ('level\ttext\tleft\ttop\twidth\theight\tconf\n'
               '5\tFile name\t3\t4\t30\t8\t92\n'
               '5\tHTML Document (Calc)\t4\t24\t45\t9\t90\n'
               '5\tExport\t6\t44\t23\t8\t93\n'
               '5\tCancel\t54\t44\t23\t8\t91\n')
        mock = Mock(stdout=tsv.encode())
        with patch('labwc_copies_fixture.ocr_process', return_value=('tesseract', {})), \
             patch('labwc_export_fixture.subprocess.run', return_value=mock) as run:
            result = export_frame_hints(stream.getvalue(), None)
        self.assertEqual((result['width'], result['height']), (120, 80))
        self.assertTrue(result['labels']['html document (calc)'])
        self.assertTrue(result['labels']['export'])
        self.assertTrue(result['labels']['cancel'])
        self.assertNotIn('File name', str(result))
        run.assert_called_once()

    def test_oversized_or_bad_image_is_refused(self):
        from PIL import Image

        stream = io.BytesIO()
        Image.new('RGB', (2_000_000, 2), 'white').save(stream, format='PNG')
        with self.assertRaisesRegex(ValueError, 'unexpected'):
            export_frame_hints(stream.getvalue(), None)
        with self.assertRaises(Exception):
            export_frame_hints(b'not a png', None)

    def test_html_locator_requires_one_exact_geometrically_separate_row(self):
        html = ('HTML Document (Calc) (.html)', 8, 11, 110, 22)
        xhtml = ('XHTML Document (Calc)', 8, 26, 110, 35)
        self.assertEqual(popup_html_locator([xhtml, html]), {
            'visible_rows': 2, 'html_matches': 1,
            'bounds': {'x': 8, 'y': 11, 'width': 102, 'height': 11},
        })
        for rows in ([xhtml], [html, html], [html, ('Other format', 120, 12, 190, 21)]):
            self.assertNotIn('bounds', popup_html_locator(rows))

    def test_popup_tsv_scales_bounds_and_rejects_outside_words(self):
        header = '\t'.join(POPUP_TSV_FIELDS) + '\n'
        first = '5\t1\t1\t1\t1\t1\t7\t14\t45\t15\t95\tHTML\n'
        second = '5\t1\t1\t1\t1\t2\t60\t15\t70\t15\t95\tDocument\n'
        third = '5\t1\t1\t1\t1\t3\t137\t12\t40\t20\t95\t(Calc)\n'
        self.assertEqual(popup_format_rows(header + first + second + third, 90, 60),
                         [('HTML Document (Calc)', 2, 4, 59, 11)])
        with self.assertRaisesRegex(ValueError, 'invalid export popup OCR word'):
            popup_format_rows(header + first + second + third, 58, 60)
        with self.assertRaisesRegex(ValueError, 'ambiguous export popup word ordering'):
            popup_format_rows(header + first + first, 90, 60)

    def test_filter_readback_requires_exact_value_inside_bound_rectangle(self):
        from PIL import Image

        inspection = {'structuredContent': {'format_combo_candidates': '1',
                                            'format_combo_bounds': '10,20,100,30,120,80'}}
        bounds = export_filter_bounds(inspection, 120, 80)
        self.assertEqual(bounds, (10, 20, 110, 50))
        with self.assertRaises(ValueError):
            export_filter_bounds(inspection, 119, 80)
        stream = io.BytesIO()
        Image.new('RGB', (120, 80)).save(stream, format='PNG')
        for value, expected in ((b'HTML Document (Calc) (.html)\n', True),
                                (b'XHTML Document (Calc)', False),
                                (b'Save as HTML Document (Calc)', False)):
            with (self.subTest(value=value),
                  patch('labwc_export_fixture.ocr_process', return_value=('tesseract', {})),
                  patch('labwc_export_fixture.subprocess.run', return_value=Mock(stdout=value)) as run):
                self.assertIs(selected_calc_html(stream.getvalue(), bounds, None), expected)
                with Image.open(io.BytesIO(run.call_args.kwargs['input'])) as crop:
                    self.assertEqual(crop.size, (300, 90))


    def test_popup_click_requires_identical_new_image_and_dedicated_observation(self):
        image = b'\x89PNG\r\n\x1a\nobserved popup'
        token = 'ab' * 16
        reply = {'isError': False, 'structuredContent': {'popup_observation_id': token}, 'content': [
            {'type': 'text', 'text': 'Bound popup image. One click only; no input sent.'},
            {'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(image).decode()},
        ]}
        bounds = dict(x=6, y=279, width=203, height=14)
        self.assertEqual(popup_click_target(reply, image, bounds),
                         dict(popup_observation_id=token, x=107, y=286))
        with self.assertRaisesRegex(ValueError, 'popup changed'):
            popup_click_target(reply, image + b'changed', bounds)
        with self.assertRaisesRegex(ValueError, 'capability unavailable'):
            popup_click_target(dict(reply, structuredContent={'observation_id': token}), image, bounds)


    def test_format_readback_uses_bounded_classes_and_does_not_override_known_value(self):
        for text, expected in (('Excel 2007–365 (.xlsx)', 'excel'), ('ODF Spreadsheet (.ods)', 'ods'),
                               ('XHTML Document (Calc)', 'xhtml'), ('HTML Document (Calc) (.html)', 'calc_html'),
                               ('arbitrary user text', 'other'), ('    ', 'empty')):
            with self.subTest(text=text):
                self.assertEqual(classify_selected_filter(text), expected)
        with patch('labwc_export_fixture.read_selected_filter', side_effect=['excel', 'calc_html']) as read:
            self.assertFalse(confirm_selected_format(None, None, None)['calc_html'])
            read.assert_called_once()
        with patch('labwc_export_fixture.read_selected_filter', side_effect=['other', 'calc_html']) as read:
            self.assertEqual(confirm_selected_format(None, None, None),
                             dict(full='other', text_area='calc_html', calc_html=True))
            self.assertTrue(read.call_args.kwargs['omit_arrow'])

    def test_failure_still_records_source_and_output_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            book = Path(directory) / 'orders.xlsx'
            book.write_bytes(b'frozen')
            output = book.with_suffix('.html')
            metrics = {}
            with self.assertRaisesRegex(ValueError, 'format mismatch'):
                with unchanged_export_workspace(book, output, sha256(b'frozen').digest(), metrics):
                    raise ValueError('format mismatch')
            self.assertEqual(metrics, dict(export_source_unchanged=True, export_html_absent=True))


    def test_filename_ocr_anchor_rejects_ambiguity_and_out_of_frame_rows(self):
        label = ('File name:', 12, 352, 79, 366)
        unrelated = ('Automatic file name extension', 20, 440, 210, 456)
        self.assertEqual(filename_label_anchor([label, unrelated], 782, 515), '12,352,67,14,782,515')
        for rows, width in (([unrelated], 782), ([label, label], 782), ([label], 78)):
            with self.subTest(rows=rows, width=width), self.assertRaises(ValueError):
                filename_label_anchor(rows, width, 515)

    def test_filename_ocr_uses_only_label_column_and_returns_dialog_coordinates(self):
        from PIL import Image

        image = io.BytesIO()
        Image.new('RGB', (782, 515), 'white').save(image, format='PNG')
        tsv = ('\t'.join(POPUP_TSV_FIELDS) + '\n'
               '5\t1\t1\t1\t1\t1\t36\t180\t57\t36\t95\tFile\n'
               '5\t1\t1\t1\t1\t2\t102\t180\t78\t36\t95\tname:\n')
        with (patch('labwc_export_fixture.ocr_process', return_value=('tesseract', {})),
              patch('labwc_export_fixture.subprocess.run', return_value=Mock(stdout=tsv.encode())) as run):
            self.assertEqual(observe_filename_label(image.getvalue(), None, (93, 392, 669, 427)),
                             '12,352,48,12,782,515')
        with Image.open(io.BytesIO(run.call_args.kwargs['input'])) as crop:
            self.assertEqual(crop.size, (279, 300))


    def test_readonly_target_refresh_checks_both_ocr_regions(self):
        from PIL import Image

        def image(point=None, size=(782, 515)):
            png = io.BytesIO()
            with Image.new('RGB', size, 'white') as frame:
                if point is not None:
                    frame.putpixel(point, (0, 0, 0))
                frame.save(png, format='PNG')
            return png.getvalue()

        original = image()
        bounds = (93, 392, 669, 427)
        self.assertTrue(same_export_target_evidence(original, image((102, 355)), bounds))
        for changed in (image((12, 352)), image((100, 400)), image(size=(781, 515))):
            self.assertFalse(same_export_target_evidence(original, changed, bounds))


    def test_browser_preview_waits_for_bound_read_without_replaying_navigation(self):
        from labwc_export_fixture import wait_export_preview
        from labwc_mcp_client import NewDecisionRequired

        observe = Mock(side_effect=[NewDecisionRequired('pixels unavailable'), b'start', b'preview'])
        read = Mock(side_effect=[[('Open exported table',)], [('Order',), ('Amount',)]])
        pause = Mock()
        metrics = {}
        self.assertEqual(wait_export_preview(observe, read, metrics, pause=pause), b'preview')
        self.assertEqual(observe.call_count, 3)
        self.assertEqual([call.args for call in read.call_args_list], [(b'start',), (b'preview',)])
        self.assertEqual(pause.call_count, 2)
        self.assertEqual(metrics, {'export_browser_read_attempts': 3, 'export_browser_read_refusals': 1})

    def test_browser_preview_stops_on_scope_change_or_exhausted_read_budget(self):
        from labwc_export_fixture import wait_export_preview
        from labwc_mcp_client import NewDecisionRequired

        for error, attempts, message in (
            (ValueError('active view changed'), 1, 'active view changed'),
            (NewDecisionRequired('pixels unavailable'), 8, 'headers were not observed'),
        ):
            with self.subTest(message=message):
                observe = Mock(side_effect=error)
                read = Mock()
                with self.assertRaisesRegex(ValueError, message):
                    wait_export_preview(observe, read, {}, pause=Mock())
                self.assertEqual(observe.call_count, attempts)
                read.assert_not_called()


    def test_document_readback_records_only_allowlisted_diagnostics(self):
        from labwc_export_fixture import wait_export_document

        def evidence(status, match='false'):
            return {'isError': False, 'structuredContent': {
                'visible_documents': '1', 'expected_url_matches': match, 'document_status': status}}

        inspect = Mock(side_effect=[{'isError': True}, evidence('document_url_missing'),
                                   evidence('document_url_mismatch'), evidence('matched', 'true')])
        metrics = {}
        wait_export_document(inspect, metrics, pause=Mock())
        self.assertEqual(metrics['export_browser_document_checks'], 4)
        self.assertEqual(metrics['export_browser_document_status_counts'], {
            'request_refused': 1, 'document_url_missing': 1, 'document_url_mismatch': 1, 'matched': 1})
        self.assertTrue(metrics['export_browser_document_verified'])
        for reply in (evidence('file:///private.html'), evidence('document_url_mismatch', 'true')):
            with self.assertRaisesRegex(ValueError, 'malformed pinned Chromium document evidence'):
                wait_export_document(lambda: reply, {}, pause=Mock())


    def test_model_choice_uses_observed_rows_without_a_fixed_fallback(self):
        from labwc_export_fixture import choose_export_popup_bounds

        html = 'HTML Document (Calc) (.html)'
        ods = 'ODF Spreadsheet (.ods)'
        rows = [(ods, 6, 12, 100, 22), (html, 6, 30, 200, 40)]
        model = Mock(model='test-model', inference_ms=[2310])
        model.decide.return_value = {'label': html}
        metrics = {}
        self.assertEqual(choose_export_popup_bounds(rows, model, metrics),
                         dict(x=6, y=30, width=194, height=10))
        model.decide.assert_called_once_with([ods, html])
        self.assertTrue(metrics['export_model_selected_html'])
        self.assertEqual(metrics['export_model_inference_ms'], [2310])
        model.decide.return_value = {'label': ods}
        with self.assertRaisesRegex(ValueError, 'non-HTML format'):
            choose_export_popup_bounds(rows, model, metrics)
        self.assertFalse(metrics['export_model_selected_html'])
        model.reset_mock()
        with self.assertRaisesRegex(ValueError, 'unambiguous'):
            choose_export_popup_bounds([*rows, (html, 6, 60, 200, 70)], model, {})
        model.decide.assert_not_called()


if __name__ == '__main__':
    unittest.main()
