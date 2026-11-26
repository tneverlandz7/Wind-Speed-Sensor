"""Pure calibration tests use hand-computed interpolation and held-out errors."""
import importlib
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def point(speed, angle, **overrides):
    result = dict(reference_speed_m_s=speed, mean_angle_deg=angle,
                  std_angle_deg=0.2, valid_fraction=1.0,
                  direction='up', role='calibration')
    result.update(overrides)
    return result


class CalibrationTests(unittest.TestCase):
    def core(self):
        self.assertIsNotNone(importlib.util.find_spec('calibration_model'),
                             'The standalone calibration model must exist')
        return importlib.import_module('calibration_model')

    def test_signed_branches_interpolate_without_extrapolation(self):
        core = self.core()
        for angles, query in [([0, 10, 30], 20), ([0, -10, -30], -20)]:
            with self.subTest(angles=angles):
                model = core.build_model([point(s, a) for s, a in zip([0, 2, 6], angles)],
                                         'rig-1', 12.5)
                self.assertEqual(model.setup_id, 'rig-1')
                self.assertEqual(model.baseline_angle, 12.5)
                self.assertEqual(model.predict(query), 4)
                self.assertEqual(model.predict(angles[0]), 0)
                self.assertEqual(model.predict(angles[-1]), 6)
                for invalid in [None, float('nan'), float('inf'), -100, 100, '10', True, []]:
                    self.assertIsNone(model.predict(invalid))
                self.assertEqual(model.angles, tuple(sorted(angles)))

    def test_fit_ignores_validation_rows_even_when_they_would_change_the_curve(self):
        core = self.core()
        rows = [point(0, 0), point(2, 10), point(6, 30),
                point(1, 20, role='validation'),
                point(float('nan'), None, role='validation')]
        self.assertEqual(core.build_model(rows, 'rig', 5).predict(20), 4)

    def test_duplicate_speed_is_combined_but_hysteresis_is_rejected(self):
        core = self.core()
        rows = [point(0, 0), point(2, 9), point(2, 11, direction='down'), point(6, 30)]
        model = core.build_model(rows, 'rig', 0)
        self.assertEqual(model.angles, (0, 10, 30))
        self.assertEqual(model.predict(10), 2)
        rows[2]['mean_angle_deg'] = 12
        with self.assertRaisesRegex(ValueError, '(?i)hysteresis|repeat'):
            core.build_model(rows, 'rig', 0)
        rows[1]['std_angle_deg'] = 1
        rows[2]['std_angle_deg'] = 1
        self.assertEqual(core.build_model(rows, 'rig', 0).predict(10.5), 2)

    def test_zero_speed_repeats_check_consistency_without_moving_baseline_anchor(self):
        core = self.core()
        for sign in (1, -1):
            with self.subTest(sign=sign):
                rows = [point(0, 0), point(2, sign * 10), point(4, sign * 20),
                        point(0, sign * 1.2, direction='down')]
                model = core.build_model(rows, 'rig', 12)
                self.assertEqual(model.predict(0), 0)
                self.assertEqual(model.predict(sign * 5), 1)
                self.assertEqual(model.baseline_angle, 12)
                self.assertEqual(model.angles[0 if sign == 1 else -1], 0)
        allowed = [point(0, 3, std_angle_deg=1), point(2, 10), point(4, 20)]
        self.assertEqual(core.build_model(allowed, 'rig', 12).predict(0), 0)

    def test_zero_speed_drift_or_mixed_branch_after_anchoring_is_rejected(self):
        core = self.core()
        cases = [
            [point(0, 3), point(0, 3.1), point(2, 10), point(4, 20)],
            [point(0, -3), point(2, -10), point(4, -20)],
            [point(0, 3.01, std_angle_deg=1), point(2, 10), point(4, 20)],
            [point(0, -1), point(2, -0.5), point(4, 0.5)],
        ]
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                core.build_model(rows, 'rig', 12)

    def test_fit_rejects_poor_quality_malformed_or_ambiguous_data(self):
        core = self.core()
        good = [point(0, 0), point(2, 10), point(6, 30)]
        invalid_sets = [good[:2], [point(1, 0), point(2, 10), point(6, 30)],
                        [point(0, 0), point(2, 10), point(6, 5)],
                        [point(0, 0), point(2, 10), point(6, 10)],
                        [point(0, 0), point(2, 10), point(2, 11)]]
        for field, values in {
            'reference_speed_m_s': [-1, float('nan'), float('inf'), None],
            'mean_angle_deg': [float('nan'), float('inf'), None],
            'std_angle_deg': [-0.1, 1.01, float('nan')],
            'valid_fraction': [0.89, 1.01, float('nan')],
            'direction': ['invalid'], 'role': ['invalid'],
        }.items():
            for value in values:
                invalid_sets.append([good[0], dict(good[1], **{field: value}), good[2]])
        for rows in invalid_sets:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                core.build_model(rows, 'rig', 0)
        for baseline in [None, float('nan'), float('inf')]:
            with self.subTest(baseline=baseline), self.assertRaises(ValueError):
                core.build_model(good, 'rig', baseline)

    def test_fit_accepts_quality_thresholds_and_all_directions(self):
        core = self.core()
        rows = [point(0, 0, std_angle_deg=1, valid_fraction=0.9),
                point(2, 10, direction='down'), point(6, 30, direction='other')]
        self.assertEqual(core.build_model(rows, 'rig', 0).predict(20), 4)

    def test_json_roundtrip_preserves_signed_curve_and_exact_setup(self):
        core = self.core()
        self.assertTrue(callable(getattr(core, 'save_model', None)))
        self.assertTrue(callable(getattr(core, 'load_model', None)))
        model = core.build_model([point(0, 0), point(2, -10), point(6, -30)], 'Rig 1', 12.5)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'model.json'
            core.save_model(path, model)
            payload = json.loads(path.read_text())
            self.assertEqual(payload['schema_version'], 1)
            self.assertEqual(core.load_model(path, 'Rig 1'), model)
            with self.assertRaises(ValueError):
                core.load_model(path, 'rig 1')

    def test_load_rejects_malformed_or_nonmonotonic_saved_models(self):
        core = self.core()
        self.assertTrue(callable(getattr(core, 'load_model', None)))
        good = dict(schema_version=1, setup_id='rig', baseline_angle=0,
                    angles=[0, 10, 30], speeds=[0, 2, 6])
        invalid = ['not JSON', '[]', '{}']
        for field, values in {
            'schema_version': [2, None, True],
            'baseline_angle': [None, float('nan'), '0'],
            'angles': [[0, 0, 30], [30, 10, 0], [0, 10], [0, float('inf'), 30], 'abc'],
            'speeds': [[0, 2], [0, 2, 1], [0, 2, 2], [-1, 2, 6], [0, float('nan'), 6]],
            'setup_id': ['', None, 'other'],
        }.items():
            invalid.extend(json.dumps(dict(good, **{field: value})) for value in values)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'model.json'
            for payload in invalid:
                path.write_text(payload)
                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    core.load_model(path, 'rig')

    def test_failed_atomic_save_preserves_previous_model_and_cleans_temp(self):
        core = self.core()
        self.assertTrue(callable(getattr(core, 'save_model', None)))
        model = core.build_model([point(0, 0), point(2, 10), point(6, 30)], 'rig', 0)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'model.json'
            path.write_text('previous model')
            with patch('os.replace', side_effect=OSError('disk error')):
                with self.assertRaises(OSError):
                    core.save_model(path, model)
            self.assertEqual(path.read_text(), 'previous model')
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_disk_schema_rejects_missing_or_shifted_zero_speed_anchor(self):
        core = self.core()
        invalid = [([0, 10, 20], [1, 2, 4]),
                   ([0.6, 10, 20], [0, 2, 4]),
                   ([-20, -10, -0.6], [4, 2, 0]),
                   ([-10, 0, 10], [0, 2, 4])]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'model.json'
            for angles, speeds in invalid:
                payload = dict(schema_version=1, setup_id='rig', baseline_angle=12,
                               angles=angles, speeds=speeds)
                path.write_text(json.dumps(payload))
                with self.subTest(angles=angles, speeds=speeds), self.assertRaises(ValueError):
                    core.load_model(path, 'rig')
                model = core.CalibrationModel('rig', 12, tuple(angles), tuple(speeds))
                path.write_text('existing model')
                with self.subTest(save_angles=angles), self.assertRaises(ValueError):
                    core.save_model(path, model)
                with self.subTest(preserved_angles=angles):
                    self.assertEqual(path.read_text(), 'existing model')

    def test_held_out_report_uses_only_valid_in_range_validation_data(self):
        core = self.core()
        self.assertTrue(callable(getattr(core, 'validation_report', None)))
        calibration = [point(0, 0), point(2, 10), point(6, 30)]
        model = core.build_model(calibration, 'rig', 0)
        report = core.validation_report(model, calibration + [
            point(3, 20, role='validation'),  # predicts 4: error +1
            point(4, 10, role='validation', direction='down'),  # predicts 2: error -2
            point(3, 20, role='validation', valid_fraction=0.8),
            point(7, 40, role='validation'),
            point(1, float('nan'), role='validation'),
        ])
        self.assertEqual(report['count'], 2)
        self.assertEqual(report['rejected_count'], 3)
        self.assertAlmostEqual(report['rmse_m_s'], 1.5811388300841898)
        self.assertEqual(report['bias_m_s'], -0.5)
        self.assertEqual(report['max_abs_error_m_s'], 2)
        self.assertEqual([row['error_m_s'] for row in report['errors']], [1, -2])
        empty = core.validation_report(model, calibration)
        self.assertEqual(empty['count'], 0)
        for name in ('rmse_m_s', 'bias_m_s', 'max_abs_error_m_s'):
            self.assertIsNone(empty[name])

    def test_svg_contains_actual_signed_measurements_curve_and_role_direction_keys(self):
        core = self.core()
        self.assertTrue(callable(getattr(core, 'write_plot', None)))
        rows = [point(0, 0), point(2, -10, direction='down'),
                point(6, -30, direction='other'),
                point(3, -20, role='validation', valid_fraction=0.8),
                point(3, float('nan'), role='validation')]
        model = core.build_model(rows, 'Rig <one>', 12)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'diagnostics.svg'
            core.write_plot(path, rows, model)
            root = ET.parse(path).getroot()
            measured = [element for element in root.iter() if element.get('class') == 'measurement']
            self.assertEqual(len(measured), 4)
            self.assertEqual([(element.get('data-angle'), element.get('data-speed')) for element in measured],
                             [('0', '0'), ('-10', '2'), ('-30', '6'), ('-20', '3')])
            self.assertEqual({element.get('data-direction') for element in measured}, {'up', 'down', 'other'})
            self.assertEqual({element.get('data-role') for element in measured}, {'calibration', 'validation'})
            self.assertEqual(measured[-1].get('data-quality'), 'rejected')
            curves = [element for element in root.iter() if element.get('class') == 'model-curve']
            self.assertEqual(len(curves), 1)
            self.assertEqual(len(curves[0].get('points').split()), 3)
            text = ' '.join(root.itertext())
            for label in ['Deflection angle (deg)', 'Wind speed (m/s)', 'calibration', 'validation',
                          'up', 'down', 'other', 'Rig <one>']:
                self.assertIn(label, text)


if __name__ == '__main__':
    unittest.main()
