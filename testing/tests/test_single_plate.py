import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wind.calibration_recording import parse_recording_command
from wind.marker_profiles import MarkerProfiles, PLATE_ROLES
from wind.window_analysis import select_calibration_plate
from wind.sensor_runtime import CSV_FIELDS, MODEL_FIELDS
from wind.sensor_config import load_setup
from colour_test import run_colour_test
from test_colour_live import FakeCamera, FakeUI


class SinglePlateTests(unittest.TestCase):
    def test_only_thick_green_marker_and_one_output(self):
        self.assertEqual(PLATE_ROLES, {'thick': 'green'})
        self.assertEqual(set(MarkerProfiles().roles), {'green', 'yellow', 'red'})
        self.assertIn('thick_reference_angle_deg', CSV_FIELDS)
        self.assertEqual(MODEL_FIELDS, ('thick_wind_speed_m_s', 'thick_model_status'))
        self.assertFalse(any(field.startswith('thin_') for field in CSV_FIELDS))

    def test_thick_is_the_only_target_at_positive_tunnel_speeds(self):
        domain = {'overall_min_mps': 0, 'overall_max_mps': 10}
        for speed, target in [(0, None), (2, 'thick'), (10, 'thick'), (10.1, 'thick')]:
            self.assertEqual(select_calibration_plate(speed, domain), target)
        self.assertEqual(parse_recording_command('begincal thick low'), ('cal', 'thick', 'low'))
        with self.assertRaises(ValueError):
            parse_recording_command('begincal both low')

    def test_old_tuning_is_left_on_disk_until_the_operator_saves(self):
        old = '{"version": 2, "roles": {}}'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'colour_settings.json'
            path.write_text(old)
            ticks = iter(i * .1 for i in range(100))
            run_colour_test(FakeCamera(), path, Path(folder), ui=FakeUI([ord('q')]),
                            clock=lambda: next(ticks))
            self.assertEqual(path.read_text(), old)
            with self.assertRaisesRegex(ValueError, 'sensor setup'):
                load_setup(path)

    def test_tuner_refuses_a_newer_file_format(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'colour_settings.json'
            path.write_text('{"version": 4}')
            with self.assertRaisesRegex(ValueError, 'Unsupported'):
                run_colour_test(FakeCamera(), path, Path(folder), ui=FakeUI([ord('q')]))
