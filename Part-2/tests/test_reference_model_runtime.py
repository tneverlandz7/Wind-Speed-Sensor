import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plate_calibration import PlateCurve
from sensor_runtime import apply_plate_models, check_session_zero


def curve(plate, low, high):
    return PlateCurve(plate, plate + '-profile', 0.0, (0.0, 10.0, 20.0),
                      (low, (low + high) / 2, high), low, high)


class ReferenceModelRuntimeTests(unittest.TestCase):
    def test_stationary_plate_does_not_publish_zero_wind(self):
        row = {'thin_status': 'ok', 'thin_deflection_deg': 0.0}
        result = apply_plate_models(row, {'thin': curve('thin', 0, 4)}, {'thin': True, 'thick': False})
        self.assertIsNone(result['thin_wind_speed_m_s'])
        self.assertEqual(result['thin_model_status'], 'no measurable deflection')

    def test_newer_calibration_zero_replaces_old_failed_check(self):
        model = curve('thin', 0, 4)
        evidence = dict(setup_id='same', mean_angle_deg=0, valid_count=30,
                        valid_fraction=1, std_angle_deg=0, measured_at_epoch_s=20)
        bundle = {'zero_evidence': {'thin': evidence}}
        failed = dict(setup_id='same', valid_count=0, measured_at_epoch_s=10)
        setup = dict(setup_id='same', zero_checks={'thin': failed})
        self.assertTrue(check_session_zero(setup, bundle, model))
        failed['measured_at_epoch_s'] = 30
        self.assertFalse(check_session_zero(setup, bundle, model))

    def test_flag_only_reload_preserves_zero_for_other_plate(self):
        from reference_config import make_reference_setup
        from test_reference_config import profile_fixture
        both = profile_fixture()
        thin = make_reference_setup(both['profile'], {'thin': True, 'thick': False},
                                    both['session_geometry'], both['calibration_ranges'])
        evidence = dict(setup_id=both['setup_id'], mean_angle_deg=0, valid_count=30,
                        valid_fraction=1, std_angle_deg=0,
                        alignment_id=both.get('alignment_id'))
        self.assertTrue(check_session_zero(thin, {'zero_evidence': {'thin': evidence}},
                                           curve('thin', 0, 4)))

    def test_calibration_zero_is_valid_only_at_its_capture_alignment(self):
        model = curve('thin', 0, 4)
        evidence = dict(setup_id='original', mean_angle_deg=.4, valid_count=30,
                        valid_fraction=.95, std_angle_deg=.2)
        bundle = {'zero_evidence': {'thin': evidence}}
        self.assertTrue(check_session_zero({'setup_id': 'original'}, bundle, model))
        self.assertFalse(check_session_zero({'setup_id': 'moved'}, bundle, model))
        moved = {'setup_id': 'moved', 'zero_checks': {'thin': dict(evidence, setup_id='moved')}}
        self.assertTrue(check_session_zero(moved, bundle, model))
        failed = {'setup_id': 'original', 'zero_checks': {'thin': dict(evidence, valid_count=0)}}
        self.assertFalse(check_session_zero(failed, bundle, model))

    def test_plates_are_predicted_independently_and_hidden_one_stays_blank(self):
        row = {'thin_status': 'ok', 'thin_deflection_deg': 5.0,
               'thick_status': 'hidden', 'thick_deflection_deg': None}
        result = apply_plate_models(row, {'thin': curve('thin', 0, 4), 'thick': curve('thick', 4, 10)},
                                    {'thin': True, 'thick': True})
        self.assertEqual(result['thin_wind_speed_m_s'], 1)
        self.assertIsNone(result['thick_wind_speed_m_s'])
        self.assertEqual(result['thick_model_status'], 'hidden')

    def test_disabled_or_uncalibrated_plate_is_never_measured(self):
        row = {'thin_status': 'ok', 'thin_deflection_deg': 5.0,
               'thick_status': 'ok', 'thick_deflection_deg': 5.0}
        result = apply_plate_models(row, {'thin': curve('thin', 0, 4)},
                                    {'thin': True, 'thick': False})
        self.assertEqual(result['thin_wind_speed_m_s'], 1)
        self.assertIsNone(result['thick_wind_speed_m_s'])
        self.assertEqual(result['thick_model_status'], 'disabled')

    def test_each_prediction_is_confined_to_its_curve_coverage(self):
        row = {'thin_status': 'ok', 'thin_deflection_deg': 30.0,
               'thick_status': 'ok', 'thick_deflection_deg': 5.0}
        result = apply_plate_models(row, {'thin': curve('thin', 0, 4), 'thick': curve('thick', 4, 10)},
                                    {'thin': True, 'thick': True})
        self.assertIsNone(result['thin_wind_speed_m_s'])
        self.assertEqual(result['thin_model_status'], 'out of calibration range')
        self.assertEqual(result['thick_wind_speed_m_s'], 5.5)


if __name__ == '__main__':
    unittest.main()
