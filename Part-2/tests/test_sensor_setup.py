import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sensor_setup import choose_roi, ask_number


class GuidedSetupTests(unittest.TestCase):
    def test_scaled_selection_maps_to_full_resolution_crop(self):
        frame = np.zeros((990, 1332, 3), np.uint8)
        with patch('sensor_setup.cv2.selectROI', return_value=(100, 50, 300, 400)):
            with patch('sensor_setup.cv2.destroyWindow'):
                self.assertEqual(choose_roi(frame), (133, 67, 400, 532))
        self.assertEqual(choose_roi(frame, enabled=False), (0, 0, 1332, 990))

    def test_cancel_selection_does_not_return_empty_crop(self):
        with patch('sensor_setup.cv2.selectROI', return_value=(0, 0, 0, 0)):
            with patch('sensor_setup.cv2.destroyWindow'):
                with self.assertRaises(ValueError):
                    choose_roi(np.zeros((990, 1332, 3), np.uint8))

    def test_numeric_prompt_rejects_nan_and_fractional_integer(self):
        with patch('builtins.input', side_effect=['nan', '1.5', '1000']):
            self.assertEqual(ask_number('Exposure', 1000, 1, 8333, integer=True), 1000)


if __name__ == '__main__':
    unittest.main()
