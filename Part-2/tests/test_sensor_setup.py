import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sensor_setup import choose_roi, begin_setup_preview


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

    def test_setup_reuses_saved_actual_controls_without_default_manual_values(self):
        import tempfile
        from colour_processing import ColourSettings, save_settings
        from test_camera_config import Camera
        camera = Camera()
        camera.applied = []
        camera.set_controls = lambda values: camera.applied.append(values)
        camera.start = lambda: None
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'colour_settings.json'
            metadata = {'ExposureTime': 8155, 'AnalogueGain': 1.48, 'ColourGains': [1.2, 1.4]}
            save_settings(path, ColourSettings(), metadata, locked=True)
            saved = begin_setup_preview(camera, path)
        self.assertEqual(saved['ExposureTime'], 8155)
        self.assertEqual(camera.applied[-1]['AnalogueGain'], 1.48)
        self.assertEqual(camera.applied[-1]['ColourGains'], (1.2, 1.4))
        self.assertFalse(camera.applied[-1]['AeEnable'])

    def test_auto_only_saved_tuning_keeps_setup_automatic_until_lock(self):
        import tempfile
        from colour_processing import ColourSettings, save_settings
        from test_camera_config import Camera
        camera = Camera()
        camera.applied = []
        camera.set_controls = lambda values: camera.applied.append(values)
        camera.start = lambda: None
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'colour_settings.json'
            save_settings(path, ColourSettings(), locked=False)
            self.assertIsNone(begin_setup_preview(camera, path))
        self.assertTrue(camera.applied[-1]['AeEnable'])
        self.assertTrue(camera.applied[-1]['AwbEnable'])


if __name__ == '__main__':
    unittest.main()
