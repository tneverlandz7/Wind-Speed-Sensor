import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reference_calibration import AnalysisSettings, read_reference_csv, summarise_windows
from calibration_timing import load_alignment
from csv_calibration_fixture import synthetic_run, edit_csv, edit_json, write_csv


class ReferenceCalibrationTests(unittest.TestCase):
    def summary(self, run, reference, before, after, settings=None):
        alignment = load_alignment(before, after, 1000, 1075, pi_boot_id='test-pi-boot')
        return summarise_windows(run, reference, alignment, settings or AnalysisSettings())

    def test_different_rates_are_averaged_over_the_same_aligned_window(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            result = self.summary(*paths)
            self.assertEqual(result['baseline_angle'], 5)
            self.assertEqual([p['mean_angle_deg'] for p in result['points']], [0, 10, 20, 15])
            for point, speed in zip(result['points'], [0, 2, 4, 3.2]):
                self.assertAlmostEqual(point['reference_speed_m_s'], speed)
            self.assertEqual(result['points'][-1]['role'], 'validation')
            self.assertEqual(result['windows'][1]['sample_count'], 180)
            self.assertEqual(result['windows'][1]['reference_count'], 36)
            self.assertEqual(result['excluded'], [])

    def test_half_open_trimmed_window_excludes_its_right_edge(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            def spike(rows):
                for row in rows:
                    if float(row['timestamp_epoch']) == 1007.5:  # Pi 1009.5: trimmed zero-window end.
                        row['value_raw_mps'] = 200
            edit_csv(paths[1], spike)
            self.assertEqual(self.summary(*paths)['baseline_angle'], 5)

    def test_duplicate_reference_times_are_allowed_but_backward_or_nonfinite_are_not(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'reference.csv'
            rows = [dict(timestamp_epoch=100, value_raw_mps=2), dict(timestamp_epoch=100, value_raw_mps=2.1)]
            write_csv(path, rows[0].keys(), rows)
            self.assertEqual(len(read_reference_csv(path)), 2)
            for field, value in [('timestamp_epoch', 99), ('value_raw_mps', 'nan')]:
                broken = [rows[0], dict(rows[1], **{field: value})]
                write_csv(path, rows[0].keys(), broken)
                with self.subTest(field=field), self.assertRaises(ValueError):
                    read_reference_csv(path)

    def test_load_cell_log_is_not_mistaken_for_reference_export(self):
        path = Path(__file__).resolve().parents[2] / 'Part-1/data/lab_run03.csv'
        with self.assertRaisesRegex(ValueError, 'timestamp_epoch.*value_raw_mps'):
            read_reference_csv(path)

    def test_real_part1_reference_schema_is_supported(self):
        path = Path(__file__).resolve().parents[2] / 'Part-1/data/T4_20261104_155058_giga_vdas.csv'
        rows = read_reference_csv(path)
        self.assertGreater(len(rows), 100)
        self.assertAlmostEqual(rows[0]['value_raw_mps'], 5.498340)

    def test_reference_gaps_and_unstable_camera_exclude_the_affected_windows(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            edit_csv(paths[1], lambda rows: [r for r in rows if not 1021 < float(r['timestamp_epoch']) < 1024])
            def unstable(rows):
                for i, row in enumerate(rows):
                    if 1040 <= float(row['frame_epoch_s']) < 1050:
                        row['raw_angle_deg'] = 25 + (3 if i % 2 else -3)
            edit_csv(paths[0] / 'readings.csv', unstable)
            result = self.summary(*paths)
            self.assertEqual([p['window_name'] for p in result['points']], ['rest', 'check'])
            self.assertIn('gap', result['excluded'][0]['reason'])
            self.assertIn('camera', result['excluded'][1]['reason'])

    def test_lost_marker_fraction_and_reference_variation_are_checked(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            def lost(rows):
                for row in rows:
                    if 1021 <= float(row['frame_epoch_s']) < 1023:
                        row.update(raw_angle_deg='', detection_valid='False', status='no marker')
            edit_csv(paths[0] / 'readings.csv', lost)
            def variable(rows):
                for i, row in enumerate(rows):
                    if 1038 <= float(row['timestamp_epoch']) < 1048:
                        row['value_raw_mps'] = 3 if i % 2 else 5
            edit_csv(paths[1], variable)
            result = self.summary(*paths)
            self.assertEqual(len(result['excluded']), 2)
            self.assertIn('reference', result['excluded'][1]['reason'])

    def test_zero_must_be_first_unique_completed_and_near_zero_reference(self):
        changes = [lambda rows: rows[1:],
                   lambda rows: [dict(rows[0], end_epoch='')] + rows[1:],
                   lambda rows: [rows[1], rows[0]] + rows[2:],
                   lambda rows: rows + [dict(rows[0], name='another_zero', start_epoch=1071, end_epoch=1074)]]
        for change in changes:
            with tempfile.TemporaryDirectory() as root, self.subTest(change=change):
                paths = synthetic_run(root)
                edit_csv(paths[0] / 'windows.csv', change)
                with self.assertRaisesRegex(ValueError, 'zero|order'):
                    self.summary(*paths)
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            def bad_zero(rows):
                for row in rows:
                    if 998 <= float(row['timestamp_epoch']) < 1008:
                        row['value_raw_mps'] = .3
            edit_csv(paths[1], bad_zero)
            with self.assertRaisesRegex(ValueError, 'zero'):
                self.summary(*paths)

    def test_angular_wrap_does_not_corrupt_zero(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            def wrapped(rows):
                for i, row in enumerate(rows):
                    if 1000 <= float(row['frame_epoch_s']) < 1010:
                        row['raw_angle_deg'] = 179.8 if i % 2 else -179.8
            edit_csv(paths[0] / 'readings.csv', wrapped)
            result = self.summary(*paths)
            self.assertAlmostEqual(abs(result['baseline_angle']), 180)
            self.assertEqual(result['points'][0]['mean_angle_deg'], 0)

    def test_sheet_setup_and_failed_run_metadata_are_enforced(self):
        for update in (dict(sheet_id='wrong-sheet'), dict(setup_id='other-setup'), dict(state='failed')):
            with tempfile.TemporaryDirectory() as root, self.subTest(update=update):
                paths = synthetic_run(root)
                edit_json(paths[0] / 'run.json', **update)
                with self.assertRaises(ValueError):
                    self.summary(*paths)

    def test_unfinished_validation_is_retained_but_excluded(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            edit_csv(paths[0] / 'windows.csv', lambda rows: rows[:-1] + [dict(rows[-1], end_epoch='')])
            result = self.summary(*paths)
            self.assertEqual(len(result['points']), 3)
            self.assertIn('unfinished', result['excluded'][0]['reason'])

    def test_clock_evidence_must_bracket_windows_inside_the_recorded_run(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            edit_csv(paths[0] / 'windows.csv', lambda rows: rows + [dict(name='outside', role='cal',
                       start_epoch=1076, end_epoch=1079)])
            with self.assertRaisesRegex(ValueError, 'recording|run'):
                self.summary(*paths)

    def test_short_windows_and_duplicate_camera_timestamps_do_not_become_points(self):
        with tempfile.TemporaryDirectory() as root:
            paths = synthetic_run(root)
            edit_csv(paths[0] / 'windows.csv', lambda rows: [rows[0], dict(rows[1], end_epoch=1024)] + rows[2:])
            self.assertIn('short', self.summary(*paths)['excluded'][0]['reason'])
            def duplicate(rows):
                rows[1]['sensor_timestamp_ns'] = rows[0]['sensor_timestamp_ns']
            edit_csv(paths[0] / 'readings.csv', duplicate)
            with self.assertRaisesRegex(ValueError, 'duplicate|backward'):
                self.summary(*paths)

    def test_usable_angle_coverage_rejects_long_tracking_holes_despite_ninety_percent_valid(self):
        for lost_start, lost_end in ((1025, 1027), (1020.5, 1022)):
            with tempfile.TemporaryDirectory() as root, self.subTest(lost_start=lost_start):
                paths = synthetic_run(root)
                edit_csv(paths[0] / 'windows.csv', lambda rows: [rows[0], dict(rows[1], end_epoch=1050), rows[-1]])
                def camera(rows):
                    for row in rows:
                        t = float(row['frame_epoch_s'])
                        if 1020 <= t < 1050:
                            row['raw_angle_deg'] = 15
                        if lost_start <= t < lost_end:
                            row.update(raw_angle_deg='', detection_valid='False', status='crop boundary')
                def reference(rows):
                    for row in rows:
                        if 1018 <= float(row['timestamp_epoch']) < 1048:
                            row['value_raw_mps'] = 2
                edit_csv(paths[0] / 'readings.csv', camera)
                edit_csv(paths[1], reference)
                result = self.summary(*paths)
                self.assertGreater(result['windows'][1]['valid_fraction'], .90)
                self.assertEqual(result['excluded'][0]['name'], 'low')
                self.assertIn('usable camera', result['excluded'][0]['reason'])


if __name__ == '__main__':
    unittest.main()
