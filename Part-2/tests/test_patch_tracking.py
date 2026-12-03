"""Regression: a broad acrylic marker passes colour detection but is not a strip."""
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colour_processing import ColourSettings, analyse_colour
from dowel_tracking import TrackingConfig, detect_dowel
from sensor_setup import build_tracking_setup


class PatchTests(unittest.TestCase):
    def test_gap_closing_is_shared_by_colour_setup_and_measurement(self):
        import tempfile
        from colour_processing import load_settings, save_settings
        from sensor_config import load_setup, save_setup, tracking_config
        from sensor_runtime import SensorSession
        from test_sensor_runtime import Camera
        image = np.zeros((990, 1332, 3), np.uint8)
        image[:400, :400] = self.image()
        image[279:281, 185:216] = 0
        self.assertEqual(detect_dowel(image, self.config()).status, 'ambiguous')
        controls = {'ExposureTime': 1000, 'AnalogueGain': 1, 'ColourGains': [1, 1]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            save_settings(root / 'colour.json', ColourSettings(close_gap=1))
            colour = load_settings(root / 'colour.json')
            setup = build_tracking_setup((20, 20, 360, 360), (200, 170), colour, controls)
            result = detect_dowel(image, tracking_config(setup))
            self.assertTrue(result.valid, result.status)
            self.assertAlmostEqual(result.centre[1], 280)
            setup = build_tracking_setup((20, 20, 360, 360), (200, 170), colour, controls, result)
            save_setup(root / 'setup.json', setup)
            camera = Camera()
            capture = camera.capture_request
            def request():
                req = capture()
                req.make_array = lambda stream: image.copy()
                return req
            camera.capture_request = request
            row, _, detected = SensorSession(camera, load_setup(root / 'setup.json')).read(baseline=0)
            self.assertTrue(detected.valid, detected.status)
            self.assertAlmostEqual(row['angle_deg'], 0)
        clipped = image.copy()
        cv2.rectangle(clipped, (20, 250), (30, 280), (0, 255, 0), -1)
        self.assertEqual(detect_dowel(clipped, tracking_config(setup)).status, 'crop boundary')

    def test_default_tracking_uses_green_without_retuning_and_rejects_yellow(self):
        config = self.config()
        for colour, valid in (((0, 255, 0), True), ((0, 255, 255), False)):
            image = np.zeros((400, 400, 3), np.uint8)
            cv2.rectangle(image, (185, 265), (215, 295), colour, -1)
            result = detect_dowel(image, config)
            self.assertEqual(result.valid, valid, result.status)
            if valid:
                self.assertAlmostEqual(result.angle_deg, 0)

    def image(self, angle=0, radius=110, size=30):
        image = np.zeros((400, 400, 3), np.uint8)
        pivot = np.array([200, 170])
        direction = np.array([np.sin(np.deg2rad(angle)), np.cos(np.deg2rad(angle))])
        centre = np.rint(pivot + radius * direction).astype(int)
        cv2.rectangle(image, tuple(centre - size // 2), tuple(centre + size // 2), (0, 255, 0), -1)
        return image

    def config(self, **changes):
        return TrackingConfig(roi=(20, 20, 360, 360), pivot=(200, 170), marker_mode='patch', **changes)

    def test_broad_patch_passes_colour_and_patch_tracker_at_signed_angles(self):
        for angle in (0, 35, -35, 120, -120):
            with self.subTest(angle=angle):
                image = self.image(angle)
                self.assertEqual(len(analyse_colour(image, ColourSettings()).contours), 1)
                result = detect_dowel(image, self.config())
                self.assertTrue(result.valid, result.status)
                self.assertAlmostEqual(result.angle_deg, angle, delta=.5)
                self.assertEqual(result.line[0], (200, 170))
                self.assertAlmostEqual(result.area, 900, delta=1)

    def test_legacy_strip_mode_still_rejects_a_square(self):
        config = TrackingConfig((20, 20, 360, 360), (200, 170))
        self.assertFalse(detect_dowel(self.image(), config).valid)

    def test_two_patches_are_ambiguous_and_clipping_stays_invalid(self):
        image = self.image()
        cv2.rectangle(image, (260, 240), (290, 270), (0, 255, 0), -1)
        self.assertEqual(detect_dowel(image, self.config()).status, 'ambiguous')
        self.assertEqual(detect_dowel(self.image(radius=195), self.config()).status, 'crop boundary')

    def test_saved_patch_radius_and_area_reject_replacements_or_occlusion(self):
        config = self.config(patch_radius=110, patch_area=900)
        self.assertTrue(detect_dowel(self.image(35), config).valid)
        self.assertFalse(detect_dowel(self.image(radius=50), config).valid)
        self.assertFalse(detect_dowel(self.image(size=15), config).valid)
        self.assertFalse(detect_dowel(self.image(radius=0), self.config()).valid)

    def test_setup_selects_patch_mode_and_saves_reference_geometry(self):
        controls = {'ExposureTime': 1000, 'AnalogueGain': 1, 'ColourGains': [1, 1]}
        setup = build_tracking_setup((20, 20, 360, 360), (200, 170), ColourSettings(), controls)
        self.assertEqual(setup['tracking']['marker_mode'], 'patch')
        result = detect_dowel(self.image(), self.config())
        anchored = build_tracking_setup((20, 20, 360, 360), (200, 170), ColourSettings(), controls, result)
        self.assertAlmostEqual(anchored['tracking']['patch_radius'], 110, delta=.1)
        self.assertAlmostEqual(anchored['tracking']['patch_area'], 900, delta=1)
        self.assertNotEqual(anchored['setup_id'], setup['setup_id'])

    def test_saved_patch_profile_roundtrip_uses_shared_measurement_session(self):
        import tempfile
        from sensor_config import save_setup, load_setup
        from sensor_runtime import SensorSession
        from test_sensor_runtime import Camera
        image = np.zeros((990, 1332, 3), np.uint8)
        image[:400, :400] = self.image(35)
        result = detect_dowel(image, self.config())
        setup = build_tracking_setup((20, 20, 360, 360), (200, 170), ColourSettings(),
                    {'ExposureTime': 1000, 'AnalogueGain': 1, 'ColourGains': [1, 1]}, result)
        camera = Camera()
        original = camera.capture_request
        def capture():
            request = original()
            request.make_array = lambda stream: image.copy()
            return request
        camera.capture_request = capture
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'setup.json'
            save_setup(path, setup)
            session = SensorSession(camera, load_setup(path))
            row, _, detected = session.read(baseline=5)
        self.assertTrue(detected.valid, detected.status)
        self.assertAlmostEqual(row['angle_deg'], 30, delta=.5)
        self.assertEqual(camera.released, 1)

    def test_patch_config_rejects_invalid_modes_and_references(self):
        for changes in ({'marker_mode': 'guess'}, {'patch_radius': -1}, {'patch_area': float('nan')},
                        {'patch_radius_tolerance': 0}, {'patch_area_tolerance': 2}):
            arguments = dict(roi=(0, 0, 400, 400), pivot=(200, 170), marker_mode='patch')
            arguments.update(changes)
            with self.assertRaises(ValueError):
                TrackingConfig(**arguments)


if __name__ == '__main__':
    unittest.main()
