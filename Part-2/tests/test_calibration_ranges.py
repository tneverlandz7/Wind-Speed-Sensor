import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reference_calibration import select_calibration_plate


class CalibrationRangeTests(unittest.TestCase):
    def setUp(self):
        self.ranges = {'overall_min_mps': 0, 'overall_max_mps': 10,
                       'crossover_mps': 4, 'boundary_owner': 'thin'}

    def test_reference_mean_routes_exclusively_by_configured_boundary(self):
        self.assertEqual(select_calibration_plate(2, self.ranges), 'thin')
        self.assertEqual(select_calibration_plate(3.999, self.ranges), 'thin')
        self.assertEqual(select_calibration_plate(4, self.ranges), 'thin')
        self.assertEqual(select_calibration_plate(4.001, self.ranges), 'thick')
        self.assertEqual(select_calibration_plate(10, self.ranges), 'thick')

    def test_out_of_range_nonfinite_and_disabled_selection(self):
        self.assertIsNone(select_calibration_plate(-.01, self.ranges))
        self.assertIsNone(select_calibration_plate(10.01, self.ranges))
        with self.assertRaises(ValueError):
            select_calibration_plate(float('nan'), self.ranges)
        self.assertIsNone(select_calibration_plate(8, self.ranges, {'thin': True, 'thick': False}))
        self.assertEqual(select_calibration_plate(2, self.ranges, {'thin': True, 'thick': False}), 'thin')

    def test_boundary_can_be_assigned_to_thick(self):
        policy = dict(self.ranges, boundary_owner='thick')
        self.assertEqual(select_calibration_plate(4, policy), 'thick')


if __name__ == '__main__':
    unittest.main()
