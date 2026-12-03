"""Synthetic logs exercise the real offline fit, reports and deployment file."""
import contextlib
import hashlib
import io
import json
import os
import statistics
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from calibrate_from_csv import analyse_run, activate_analysis, main
from calibration_model import load_model, save_model
from csv_calibration_fixture import synthetic_run, edit_csv, edit_json
from wind_sensor import apply_model


class CsvCalibrationPipelineTests(unittest.TestCase):
    def aligned_recordings(self, root):
        run, reference, before, after = synthetic_run(root)
        def same_clock(rows):
            for row in rows:
                row['timestamp_epoch'] = float(row['timestamp_epoch']) + 2
        edit_csv(reference, same_clock)
        before.unlink()
        after.unlink()
        return run, reference

    def test_recorded_epoch_calibration_needs_only_the_run_and_reference_csv(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.aligned_recordings(root)
            analysis = analyse_run(run, reference)
            active = Path(root) / 'active.json'
            activate_analysis(analysis, active, setup_path=run / 'setup.json')
            payload = json.loads(active.read_text())
            self.assertEqual(payload['speeds'], [0, 2, 4])
            manifest = json.loads((analysis / 'analysis.json').read_text())
            summary = json.loads((analysis / 'summary.json').read_text())
            for document in (manifest, summary):
                self.assertEqual(document['clock_alignment']['method'], 'recorded_epoch_assumed_aligned')
                self.assertFalse(document['clock_alignment']['verified'])
                self.assertEqual(document['clock_alignment']['offset_s'], 0)
            self.assertFalse((analysis / 'inputs/before_clock.json').exists())
            self.assertFalse((analysis / 'inputs/after_clock.json').exists())

    def test_direct_timestamps_still_reject_nonoverlapping_recordings(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.aligned_recordings(root)
            def other_time(rows):
                for row in rows:
                    row['timestamp_epoch'] = float(row['timestamp_epoch']) + 1000
            edit_csv(reference, other_time)
            with self.assertRaisesRegex(ValueError, 'zero|coverage|overlap'):
                analyse_run(run, reference)

    def test_complete_offline_fit_validation_and_live_prediction(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference, before, after = synthetic_run(root)
            analysis = analyse_run(run, reference, before, after)
            active = Path(root) / 'active.json'
            self.assertFalse(active.exists())
            activate_analysis(analysis, active, setup_path=run / 'setup.json')
            setup_id = json.loads((run / 'run.json').read_text())['setup_id']
            model = load_model(active, setup_id)
            self.assertEqual(model.baseline_angle, 5)
            self.assertEqual(model.angles, (0, 10, 20))
            self.assertEqual(model.predict(15), 3)
            report = json.loads((analysis / 'validation.json').read_text())
            self.assertEqual(report['count'], 1)
            self.assertAlmostEqual(report['rmse_m_s'], .2)
            row = apply_model(dict(angle_deg=15, detection_valid=True, status='ok'), model)
            self.assertEqual(row['wind_speed_m_s'], 3)
            lost = apply_model(dict(angle_deg=None, detection_valid=False, status='no marker'), model)
            self.assertIsNone(lost['wind_speed_m_s'])
            self.assertEqual(json.loads(active.read_text())['sheet']['thickness_mm'], 1.5)
            self.assertTrue((analysis / 'inputs/reference.csv').exists())
            ET.parse(analysis / 'timeline.svg')
            ET.parse(analysis / 'calibration.svg')

    def test_validation_changes_errors_but_never_fitted_knots(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            first = analyse_run(*paths)
            def change_validation(rows):
                for row in rows:
                    if 1058 <= float(row['timestamp_epoch']) < 1068:
                        row['value_raw_mps'] = 3.8
            edit_csv(paths[1], change_validation)
            second = analyse_run(*paths)
            self.assertNotEqual(first, second)
            one = json.loads((first / 'calibration.json').read_text())
            two = json.loads((second / 'calibration.json').read_text())
            self.assertEqual(one['angles'], two['angles'])
            self.assertEqual(one['speeds'], two['speeds'])
            self.assertAlmostEqual(json.loads((second / 'validation.json').read_text())['rmse_m_s'], .8)

    def test_no_independent_validation_prevents_activation(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            edit_csv(paths[0] / 'windows.csv', lambda rows: rows[:-1])
            analysis = analyse_run(*paths)
            active = Path(root) / 'active.json'
            active.write_text('previous model')
            with self.assertRaisesRegex(ValueError, 'validation'):
                activate_analysis(analysis, active, setup_path=paths[0] / 'setup.json')
            self.assertEqual(active.read_text(), 'previous model')

    def test_out_of_range_validation_has_no_error_score_or_activation(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            def outside(rows):
                for row in rows:
                    if 1060 <= float(row['frame_epoch_s']) < 1070:
                        row['raw_angle_deg'] = 35
            edit_csv(paths[0] / 'readings.csv', outside)
            analysis = analyse_run(*paths)
            report = json.loads((analysis / 'validation.json').read_text())
            self.assertEqual(report['count'], 0)
            self.assertEqual(report['rejected_count'], 1)
            self.assertIsNone(report['rmse_m_s'])
            with self.assertRaisesRegex(ValueError, 'validation'):
                activate_analysis(analysis, Path(root) / 'active.json', setup_path=paths[0] / 'setup.json')

    def test_inconsistent_repeated_speed_preserves_diagnostics_without_candidate(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            edit_csv(paths[0] / 'windows.csv', lambda rows: rows[:-1] + [dict(rows[-1], role='cal')])
            def repeat(rows):
                for row in rows:
                    if 1058 <= float(row['timestamp_epoch']) < 1068:
                        row['value_raw_mps'] = 2.01
            edit_csv(paths[1], repeat)
            analysis = analyse_run(*paths)
            self.assertFalse((analysis / 'calibration.json').exists())
            self.assertTrue((analysis / 'timeline.svg').exists())
            manifest = json.loads((analysis / 'analysis.json').read_text())
            self.assertIn('hysteresis', manifest['fit_error'])

    def test_changed_inputs_or_candidate_cannot_be_activated(self):
        for relative in ('calibration.json', 'inputs/run.json', 'points.json'):
            with tempfile.TemporaryDirectory() as root, self.subTest(relative=relative):
                paths = synthetic_run(root)
                analysis = analyse_run(*paths)
                target = analysis / relative
                target.write_text(target.read_text() + '\n')
                active = Path(root) / 'active.json'
                active.write_text('previous model')
                with self.assertRaisesRegex(ValueError, 'changed|hash'):
                    activate_analysis(analysis, active, setup_path=paths[0] / 'setup.json')
                self.assertEqual(active.read_text(), 'previous model')

    def test_failed_export_preserves_the_previous_active_file(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            analysis = analyse_run(*paths)
            active = Path(root) / 'active.json'
            active.write_text('previous model')
            with patch('os.replace', side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    activate_analysis(analysis, active, setup_path=paths[0] / 'setup.json')
            self.assertEqual(active.read_text(), 'previous model')

    def test_sync_failure_before_replace_preserves_active_bytes(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            analysis = analyse_run(*paths)
            active = Path(root) / 'active.json'
            active.write_bytes(b'previous model')
            with patch('os.fsync', side_effect=OSError('sync failed')):
                with self.assertRaisesRegex(OSError, 'sync failed'):
                    activate_analysis(analysis, active, setup_path=paths[0] / 'setup.json')
            self.assertEqual(active.read_bytes(), b'previous model')

    def test_fitted_values_always_describe_the_archived_reference_snapshot(self):
        import reference_calibration
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            original_read = reference_calibration.read_reference_csv
            changed = []
            def concurrent_replacement(path):
                rows = original_read(path)
                if not changed:
                    def replace(rows):
                        for row in rows:
                            if 1018 <= float(row['timestamp_epoch']) < 1028:
                                row['value_raw_mps'] = 3
                    edit_csv(paths[1], replace)
                    changed.append(True)
                return rows
            with patch('reference_calibration.read_reference_csv', side_effect=concurrent_replacement):
                analysis = analyse_run(*paths)
            snapshot = original_read(analysis / 'inputs/reference.csv')
            actual = statistics.mean(r['value_raw_mps'] for r in snapshot if 1018.5 <= r['timestamp_epoch'] < 1027.5)
            points = json.loads((analysis / 'points.json').read_text())
            self.assertAlmostEqual(points[1]['reference_speed_m_s'], actual)

    def test_nearby_repeat_speeds_share_one_level_and_cannot_hide_hysteresis(self):
        from reference_calibration import AnalysisSettings
        from calibrate_from_csv import prepare_fit_points
        def point(angle, speed, role='calibration'):
            return dict(mean_angle_deg=angle, reference_speed_m_s=speed, std_angle_deg=.1,
                        valid_fraction=1, direction='other', role=role)
        training = [point(0, 0), point(10, 2), point(11, 2.01), point(20, 4)]
        fitting = prepare_fit_points(training + [point(99, 2.02, 'validation')], AnalysisSettings())
        self.assertEqual(len(fitting), 3)
        self.assertAlmostEqual(fitting[1]['mean_angle_deg'], 10.5)
        self.assertAlmostEqual(fitting[1]['reference_speed_m_s'], 2.005)
        with self.assertRaisesRegex(ValueError, 'hysteresis|inconsistent'):
            prepare_fit_points([point(0, 0), point(10, 2), point(15, 2.01), point(20, 4)], AnalysisSettings())
        from calibration_model import build_model
        with self.assertRaisesRegex(ValueError, 'three distinct'):
            build_model(prepare_fit_points(training[:-1], AnalysisSettings()), 'setup', 0)

    def test_repeat_groups_do_not_chain_across_distinct_levels(self):
        from reference_calibration import AnalysisSettings
        from calibrate_from_csv import prepare_fit_points
        points = [dict(mean_angle_deg=angle, reference_speed_m_s=speed, std_angle_deg=.1,
                       valid_fraction=1, direction='other', role='calibration')
                  for angle, speed in [(0, 0), (10, 2), (10.5, 2.09), (20, 2.18)]]
        fitted = prepare_fit_points(points, AnalysisSettings())
        self.assertEqual(len(fitted), 3)
        self.assertAlmostEqual(fitted[-1]['reference_speed_m_s'], 2.18)

    def test_cancelled_interactive_export_leaves_active_calibration_untouched(self):
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()):
            paths = self.aligned_recordings(root)
            active = Path(root) / 'active.json'
            active.write_text('previous model')
            answers = [*(str(p) for p in paths), '', 'n']
            with patch('builtins.input', side_effect=answers), patch('calibrate_from_csv.MODEL_PATH', active):
                main()
            self.assertEqual(active.read_text(), 'previous model')

    def test_bad_clock_evidence_never_creates_a_model(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            edit_json(paths[3], pi_minus_laptop_s=8)
            with self.assertRaises(ValueError):
                analyse_run(*paths)
            self.assertFalse((paths[0] / 'calibration.json').exists())

    def test_candidate_source_run_identity_is_checked_alongside_sheet_identity(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            analysis = analyse_run(*paths)
            candidate = analysis / 'calibration.json'
            edit_json(candidate, source_run_id='another-run')
            manifest = json.loads((analysis / 'analysis.json').read_text())
            manifest['files']['calibration.json'] = hashlib.sha256(candidate.read_bytes()).hexdigest()
            (analysis / 'analysis.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'run'):
                activate_analysis(analysis, Path(root) / 'active.json', setup_path=paths[0] / 'setup.json')

    def test_quality_excluded_validation_is_counted_as_unscored(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            edit_csv(paths[0] / 'windows.csv', lambda rows: rows[:-1] + [dict(rows[-1], end_epoch='')])
            analysis = analyse_run(*paths)
            report = json.loads((analysis / 'validation.json').read_text())
            self.assertEqual(report['unscored_count'], 1)
            self.assertEqual(report['quality_excluded_count'], 1)

    def test_measurement_model_archive_preserves_the_sheet_and_source_run(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            analysis = analyse_run(*paths)
            payload = json.loads((analysis / 'calibration.json').read_text())
            model = load_model(analysis / 'calibration.json', payload['setup_id'])
            archived = Path(root) / 'measurement_model.json'
            save_model(archived, model)  # The same operation used by run_sensor.
            copy = json.loads(archived.read_text())
            self.assertEqual(copy['sheet'], payload['sheet'])
            self.assertEqual(copy['source_run_id'], payload['source_run_id'])


if __name__ == '__main__':
    unittest.main()
