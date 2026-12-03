"""Real OpenCV tests: catch wrong channels, wrap-around bugs and false candidates."""
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colour_processing import ColourSettings, analyse_colour, load_settings, save_settings, save_snapshot, load_saved_controls


class ColourTests(unittest.TestCase):
    def test_small_gap_can_be_closed_without_widening_colour_or_changing_input(self):
        image = np.zeros((100, 100, 3), np.uint8)
        image[20:80, 20:80] = (0, 255, 0)
        image[49:51, 20:80] = 0
        before = image.copy()
        self.assertEqual(len(analyse_colour(image, ColourSettings()).contours), 2)
        result = analyse_colour(image, ColourSettings(close_gap=1))
        self.assertEqual(result.status, 'one candidate')
        self.assertTrue(np.all(result.mask[49:51, 20:80] == 255))
        np.testing.assert_array_equal(image, before)

    def test_gap_closing_does_not_join_distant_objects(self):
        image = np.zeros((100, 100, 3), np.uint8)
        image[20:40, 20:80] = (0, 255, 0)
        image[60:80, 20:80] = (0, 255, 0)
        self.assertEqual(analyse_colour(image, ColourSettings(close_gap=2)).status, 'multiple candidates')

    def test_gap_setting_roundtrips_and_old_settings_keep_it_disabled(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            save_settings(path, ColourSettings(close_gap=1))
            self.assertEqual(load_settings(path).close_gap, 1)
            path.write_text('{"version": 1, "lower": [35,100,100], "upper": [85,255,255]}')
            self.assertEqual(load_settings(path).close_gap, 0)
        for invalid in (-1, 6, 1.5, True):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                ColourSettings(close_gap=invalid)

    def test_default_mask_selects_green_and_rejects_yellow_and_blue(self):
        image = np.array([[[0, 255, 0], [0, 255, 255], [255, 0, 0]]], dtype=np.uint8)
        self.assertEqual(analyse_colour(image, ColourSettings()).mask.tolist(), [[255, 0, 0]])

    def setUp(self):
        self.settings = ColourSettings(lower=(20, 100, 100), upper=(40, 255, 255), min_area=40)
        self.image = np.zeros((100, 180, 3), np.uint8)
        cv2.rectangle(self.image, (30, 10), (40, 85), (0, 255, 255), -1)
        cv2.rectangle(self.image, (80, 10), (90, 85), (255, 0, 0), -1)

    def test_yellow_bgr_selected_blue_rejected(self):
        result = analyse_colour(self.image, self.settings)
        self.assertEqual(result.mask[30, 35], 255)
        self.assertEqual(result.mask[30, 85], 0)
        self.assertEqual(len(result.contours), 1)
        self.assertEqual(result.status, 'one candidate')

    def test_blank_and_tiny_specks_are_not_candidates(self):
        blank = np.zeros_like(self.image)
        blank[30, 30] = (0, 255, 255)
        result = analyse_colour(blank, self.settings)
        self.assertEqual(len(result.contours), 0)
        self.assertEqual(result.status, 'no candidate')

    def test_hue_wrap_selects_both_red_ends_not_green(self):
        hsv = np.array([[[0, 255, 255], [179, 255, 255], [60, 255, 255]]], np.uint8)
        image = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        settings = ColourSettings(lower=(170, 100, 100), upper=(10, 255, 255))
        self.assertEqual(analyse_colour(image, settings).mask.tolist(), [[255, 255, 0]])

    def test_inverted_saturation_is_empty_with_warning(self):
        settings = ColourSettings(lower=(20, 200, 100), upper=(40, 100, 255))
        result = analyse_colour(self.image, settings)
        self.assertEqual(np.count_nonzero(result.mask), 0)
        self.assertEqual(result.status, 'invalid S/V range')

    def test_ambiguity_and_edge_contact_are_visible(self):
        two = self.image.copy()
        cv2.rectangle(two, (120, 10), (130, 85), (0, 255, 255), -1)
        self.assertEqual(analyse_colour(two, self.settings).status, 'multiple candidates')
        clipped = np.zeros_like(two)
        cv2.rectangle(clipped, (0, 10), (10, 85), (0, 255, 255), -1)
        self.assertEqual(analyse_colour(clipped, self.settings).status, 'candidate touches edge')

    def test_cleanup_removes_single_pixel_without_changing_input(self):
        image = self.image.copy()
        image[95, 160] = (0, 255, 255)
        before = image.copy()
        settings = ColourSettings(lower=(20, 100, 100), upper=(40, 255, 255), cleanup=True)
        self.assertEqual(analyse_colour(image, settings).mask[95, 160], 0)
        np.testing.assert_array_equal(image, before)

    def test_settings_roundtrip_and_bad_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            save_settings(path, self.settings)
            self.assertEqual(load_settings(path), self.settings)
            path.write_text('{"lower": [200, 0, 0], "upper": [179, 255, 255]}')
            with self.assertRaises(ValueError):
                load_settings(path)

    def test_setup_reuses_complete_saved_frame_controls_in_locked_or_auto_mode(self):
        metadata = {'ExposureTime': 8155, 'AnalogueGain': 1.48, 'ColourGains': (1.2, 1.4)}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            save_settings(path, self.settings, metadata, locked=True)
            controls = load_saved_controls(path)
            self.assertEqual(controls['ExposureTime'], 8155)
            self.assertEqual(controls['AnalogueGain'], 1.48)
            save_settings(path, self.settings, metadata, locked=False)
            self.assertEqual(load_saved_controls(path)['ExposureTime'], 8155)
            # Older locked tuning files only carried capture_metadata.
            import json
            payload = json.loads(path.read_text())
            payload['controls_locked'] = True
            payload.pop('camera_controls', None)
            path.write_text(json.dumps(payload))
            self.assertEqual(load_saved_controls(path)['ExposureTime'], 8155)

    def test_failed_snapshot_does_not_leave_partial_output(self):
        real_write = cv2.imwrite
        def fail_mask(filename, image):
            return False if filename.endswith('mask.png') else real_write(filename, image)
        with tempfile.TemporaryDirectory() as folder:
            with patch('colour_processing.cv2.imwrite', side_effect=fail_mask):
                with self.assertRaises(OSError):
                    save_snapshot(Path(folder), self.image, analyse_colour(self.image, self.settings),
                                  self.settings, {})
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_snapshot_saves_matching_images_and_numpy_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            result = analyse_colour(self.image, self.settings)
            path = save_snapshot(Path(folder), self.image, result, self.settings,
                                 {'ExposureTime': np.int64(1000), 'ColourGains': (1.2, 1.4)})
            np.testing.assert_array_equal(cv2.imread(str(path / 'original.png')), self.image)
            np.testing.assert_array_equal(cv2.imread(str(path / 'mask.png'), 0), result.mask)
            self.assertTrue((path / 'overlay.png').is_file())
            self.assertIn('1000', (path / 'settings.json').read_text())


if __name__ == '__main__':
    unittest.main()
