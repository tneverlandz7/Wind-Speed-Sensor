import math
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from wind.plate_calibration import PlateCurve
from wind.sensor_runtime import apply_plate_models, check_session_zero


def curve(plate, low, high):
    return PlateCurve(plate, plate + '-profile', 0.0, (0.0, 10.0, 20.0),
                      (low, (low + high) / 2, high), low, high)


class ReferenceModelRuntimeTests(unittest.TestCase):
    def test_stationary_plate_reports_zero_for_positive_angle_curve(self):
        row = {'thick_status': 'ok', 'thick_deflection_deg': 0.0}
        result = apply_plate_models(row, {'thick': curve('thick', 0, 4)})
        self.assertEqual(result['thick_wind_speed_m_s'], 0.0)
        self.assertEqual(result['thick_model_status'], 'ok')

    def test_negative_deflection_reports_zero_for_positive_angle_curve(self):
        row = {'thick_status': 'ok', 'thick_deflection_deg': -1.82}
        model = PlateCurve('thick', 'profile', 0., (2., 4., 6.), (2., 4., 6.), 2., 6.)
        result = apply_plate_models(row, {'thick': model}, {'thick': True})
        self.assertEqual(result['thick_wind_speed_m_s'], 0.0)
        self.assertEqual(result['thick_model_status'], 'ok')
        gated = apply_plate_models(row, {'thick': model}, {'thick': False})
        self.assertIsNone(gated['thick_wind_speed_m_s'])
        negative_model = PlateCurve('thick', 'profile', 0., (-3., -2., -1.), (3., 2., 1.), 1., 3.)
        result = apply_plate_models(row, {'thick': negative_model}, {'thick': True})
        self.assertAlmostEqual(result['thick_wind_speed_m_s'], math.sqrt(3.46))

    def test_newer_calibration_zero_replaces_old_failed_check(self):
        model = curve('thick', 0, 4)
        evidence = dict(setup_id='same', mean_angle_deg=0, valid_count=30,
                        valid_fraction=1, std_angle_deg=0, measured_at_epoch_s=20)
        bundle = {'zero_evidence': {'thick': evidence}}
        failed = dict(setup_id='same', valid_count=0, measured_at_epoch_s=10)
        setup = dict(setup_id='same', zero_checks={'thick': failed})
        self.assertTrue(check_session_zero(setup, bundle, model))
        failed['measured_at_epoch_s'] = 30
        self.assertFalse(check_session_zero(setup, bundle, model))

    def test_calibration_zero_is_valid_only_at_its_capture_alignment(self):
        model = curve('thick', 0, 4)
        evidence = dict(setup_id='original', mean_angle_deg=.4, valid_count=30,
                        valid_fraction=.95, std_angle_deg=.2)
        bundle = {'zero_evidence': {'thick': evidence}}
        self.assertTrue(check_session_zero({'setup_id': 'original'}, bundle, model))
        self.assertFalse(check_session_zero({'setup_id': 'moved'}, bundle, model))
        moved = {'setup_id': 'moved', 'zero_checks': {'thick': dict(evidence, setup_id='moved')}}
        self.assertTrue(check_session_zero(moved, bundle, model))
        failed = {'setup_id': 'original', 'zero_checks': {'thick': dict(evidence, valid_count=0)}}
        self.assertFalse(check_session_zero(failed, bundle, model))

    def test_speed_requires_valid_geometry_zero_and_curve_coverage(self):
        models = {'thick': curve('thick', 4, 10)}
        for status, angle, zero_ready, expected in [
            ('hidden', None, True, 'hidden'),
            ('ok', 5., False, 'zero check required'),
            ('ok', 30., True, 'extrapolated'),
            ('ok', 5., True, 'ok'),
        ]:
            row = {'thick_status': status, 'thick_deflection_deg': angle}
            result = apply_plate_models(row, models, {'thick': zero_ready})
            self.assertEqual(result['thick_model_status'], expected)
            if expected == 'extrapolated':
                self.assertAlmostEqual(result['thick_wind_speed_m_s'], math.sqrt(151))
            elif expected == 'ok':
                self.assertAlmostEqual(result['thick_wind_speed_m_s'], math.sqrt(32.5))
            else:
                self.assertIsNone(result['thick_wind_speed_m_s'])

    def test_live_zero_offset_and_quality_limits(self):
        model = curve('thick', 0, 4)
        for sign in (-1, 1):
            for offset in (5, 5.94, 10, 10.01, 45, 179):
                evidence = dict(setup_id='same', mean_angle_deg=sign * offset, valid_count=10,
                                valid_fraction=.9, std_angle_deg=.01844, capture_duration_s=2)
                setup = dict(setup_id='same', zero_checks={'thick': evidence})
                self.assertEqual(check_session_zero(setup, {}, model), offset <= 5)
                self.assertTrue(check_session_zero(setup, {}, model, live_rezero=True))
                for key, value in [('valid_count', 9), ('valid_fraction', .89), ('std_angle_deg', 1.01)]:
                    bad = dict(setup, zero_checks={'thick': dict(evidence, **{key: value})})
                    self.assertFalse(check_session_zero(bad, {}, model, live_rezero=True))

    def test_saved_zero_accepts_a_steady_offset_up_to_five_degrees(self):
        model = curve('thick', 0, 4)
        for offset, std, expected in [(5, .5, True), (-5, .5, True), (5.01, .5, False), (4, 1.01, False)]:
            with self.subTest(offset=offset, std=std):
                evidence = dict(setup_id='same', mean_angle_deg=offset, valid_count=30,
                                valid_fraction=1, std_angle_deg=std)
                setup = dict(setup_id='same', zero_checks={'thick': evidence})
                self.assertEqual(check_session_zero(setup, {}, model), expected)


if __name__ == '__main__':
    unittest.main()
