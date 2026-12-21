import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from wind.window_analysis import select_calibration_plate


class CalibrationRangeTests(unittest.TestCase):
    def setUp(self):
        self.ranges = {'overall_min_mps': 0, 'overall_max_mps': 10}

    def test_positive_reference_mean_routes_to_thick(self):
        self.assertEqual(select_calibration_plate(2, self.ranges), 'thick')
        self.assertEqual(select_calibration_plate(3.999, self.ranges), 'thick')
        self.assertEqual(select_calibration_plate(4, self.ranges), 'thick')
        self.assertEqual(select_calibration_plate(4.001, self.ranges), 'thick')
        self.assertEqual(select_calibration_plate(10, self.ranges), 'thick')

    def test_out_of_range_nonfinite(self):
        self.assertIsNone(select_calibration_plate(-.01, self.ranges))
        self.assertEqual(select_calibration_plate(10.01, self.ranges), 'thick')
        with self.assertRaises(ValueError):
            select_calibration_plate(float('nan'), self.ranges)
