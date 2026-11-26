"""Synthetic BGR images exercise geometry and crop safety without a camera."""
from dataclasses import FrozenInstanceError
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dowel_tracking as tracker


def draw_strip(image, pivot, angle, start=20, end=150, width=10, colour=(0, 255, 255)):
    radians = np.deg2rad(angle)
    direction = np.array([np.sin(radians), np.cos(radians)])
    normal = np.array([direction[1], -direction[0]]) * width / 2
    near = np.array(pivot) + start * direction
    far = np.array(pivot) + end * direction
    polygon = np.rint([near + normal, far + normal, far - normal, near - normal]).astype(np.int32)
    cv2.fillConvexPoly(image, polygon, colour)


class DowelTrackingTests(unittest.TestCase):
    def test_signed_angles_follow_the_marker_away_from_pivot(self):
        # Reversing the fitted vector or swapping atan2 arguments must fail.
        for angle in (0, 30, -30, 75, -75, 150, -150):
            with self.subTest(angle=angle):
                image = np.zeros((420, 460, 3), np.uint8)
                draw_strip(image, (230, 210), angle)
                config = tracker.TrackingConfig(roi=(0, 0, 460, 420), pivot=(230, 210))
                result = tracker.detect_dowel(image, config)
                self.assertTrue(result.valid, result.status)
                self.assertEqual(result.status, 'ok')
                self.assertAlmostEqual(result.angle_deg, angle, delta=0.7)

    def test_roi_mask_excludes_other_pixels_and_returns_full_frame_geometry(self):
        image = np.zeros((400, 500, 3), np.uint8)
        draw_strip(image, (220, 120), 0)
        cv2.rectangle(image, (0, 0), (100, 399), (0, 255, 255), -1)
        before = image.copy()
        result = tracker.detect_dowel(image, tracker.TrackingConfig((180, 100, 120, 220), (220, 120)))
        self.assertTrue(result.valid)
        self.assertEqual(result.mask.shape, (220, 120))
        self.assertEqual(result.mask[60, 40], 255)
        self.assertAlmostEqual(result.centre[0], 220, delta=0.1)
        self.assertAlmostEqual(result.centre[1], 205, delta=0.1)
        self.assertAlmostEqual(result.line[0][1], 140, delta=0.1)
        self.assertAlmostEqual(result.line[1][1], 270, delta=0.1)
        np.testing.assert_array_equal(image, before)

    def test_absent_wrong_colour_and_round_clutter_are_not_markers(self):
        for kind in ('blank', 'blue', 'round', 'short'):
            with self.subTest(kind=kind):
                image = np.zeros((300, 320, 3), np.uint8)
                if kind == 'blue':
                    draw_strip(image, (160, 40), 0, colour=(255, 0, 0))
                elif kind == 'round':
                    cv2.circle(image, (160, 130), 35, (0, 255, 255), -1)
                elif kind == 'short':
                    draw_strip(image, (160, 40), 0, end=60, width=6)
                result = tracker.detect_dowel(image, tracker.TrackingConfig((0, 0, 320, 300), (160, 40)))
                self.assertFalse(result.valid)
                self.assertEqual(result.status, 'no marker')
                self.assertIsNone(result.angle_deg)
                self.assertEqual(result.mask.shape, (300, 320))

    def test_unrelated_larger_strip_does_not_replace_a_pivot_consistent_marker(self):
        image = np.zeros((400, 500, 3), np.uint8)
        draw_strip(image, (130, 70), -30)
        cv2.rectangle(image, (350, 50), (370, 350), (0, 255, 255), -1)
        result = tracker.detect_dowel(image, tracker.TrackingConfig((0, 0, 500, 400), (130, 70)))
        self.assertTrue(result.valid, result.status)
        self.assertAlmostEqual(result.angle_deg, -30, delta=0.7)

    def test_two_plausible_strips_are_ambiguous(self):
        image = np.zeros((360, 440, 3), np.uint8)
        draw_strip(image, (220, 70), 30, start=40)
        draw_strip(image, (220, 70), -30, start=40)
        result = tracker.detect_dowel(image, tracker.TrackingConfig((0, 0, 440, 360), (220, 70)))
        self.assertFalse(result.valid)
        self.assertEqual(result.status, 'ambiguous')
        self.assertIsNone(result.angle_deg)

    def test_line_missing_pivot_is_rejected(self):
        image = np.zeros((300, 320, 3), np.uint8)
        cv2.rectangle(image, (220, 60), (230, 230), (0, 255, 255), -1)
        result = tracker.detect_dowel(image, tracker.TrackingConfig((0, 0, 320, 300), (160, 40)))
        self.assertEqual(result.status, 'no marker')
        self.assertIsNone(result.angle_deg)

    def test_bent_colour_region_is_rejected_by_line_residual(self):
        image = np.zeros((300, 320, 3), np.uint8)
        cv2.polylines(image, [np.array([[160, 65], [175, 140], [160, 220]])],
                      False, (0, 255, 255), 8)
        result = tracker.detect_dowel(image, tracker.TrackingConfig(
            (0, 0, 320, 300), (160, 40), max_line_error=4))
        self.assertEqual(result.status, 'no marker')
        self.assertIsNone(result.angle_deg)

    def test_crop_or_frame_edge_contact_never_reports_an_angle(self):
        for roi in ((0, 0, 320, 220), (100, 30, 140, 190), (100, 30, 140, 192)):
            with self.subTest(roi=roi):
                height = 220 if roi[0] == 0 else 300
                image = np.zeros((height, 320, 3), np.uint8)
                # Last case stops one pixel short: the margin is also unsafe.
                end = 180 if roi[3] == 192 else 200
                draw_strip(image, (160, 40), 0, end=end)
                result = tracker.detect_dowel(image, tracker.TrackingConfig(roi, (160, 40)))
                self.assertFalse(result.valid)
                self.assertEqual(result.status, 'crop boundary')
                self.assertIsNone(result.angle_deg)

    def test_out_of_image_roi_raises_instead_of_silently_truncating(self):
        image = np.zeros((100, 100, 3), np.uint8)
        for roi in ((0, 0, 101, 100), (0, 1, 100, 100), (100, 0, 20, 100)):
            with self.subTest(roi=roi):
                config = tracker.TrackingConfig(roi, (roi[0] + 5, 5))
                with self.assertRaises(ValueError):
                    tracker.detect_dowel(image, config)

    def test_short_clipped_strip_warns_even_with_an_interior_marker(self):
        # Clipping can remove enough length to fail shape gating; an interior
        # strip must not then replace the actual marker and produce an angle.
        for interior_marker in (False, True):
            with self.subTest(interior_marker=interior_marker):
                image = np.zeros((400, 400, 3), np.uint8)
                draw_strip(image, (80, 80), -90, start=10, end=120)
                if interior_marker:
                    draw_strip(image, (80, 80), 40)
                config = tracker.TrackingConfig((45, 25, 280, 320), (80, 80))
                result = tracker.detect_dowel(image, config)
                self.assertEqual(result.status, 'crop boundary')
                self.assertFalse(result.valid)
                self.assertIsNone(result.angle_deg)
                self.assertEqual(result.mask.shape, (320, 280))
                self.assertEqual(result.mask[55, 0], 255)

    def test_config_rejects_malformed_nonfinite_or_nonpositive_geometry(self):
        invalid = [
            {'roi': (-1, 0, 100, 100)}, {'roi': (0, 0, 0, 100)},
            {'roi': (0, 0, 100.5, 100)}, {'roi': (0, 0, 100)},
            {'pivot': (100, 50)}, {'pivot': (50, float('nan'))},
            {'pivot': (float('inf'), 50)}, {'pivot': (50,)},
            {'min_length': 0}, {'min_length': float('nan')},
            {'min_aspect': 0}, {'max_pivot_distance': -1},
            {'max_pivot_distance': float('inf')}, {'max_line_error': 0},
            {'border_margin': -1}, {'border_margin': 1.5},
            {'lower': (180, 100, 100)}, {'min_area': 0}, {'cleanup': 1},
        ]
        for changes in invalid:
            with self.subTest(changes=changes):
                arguments = dict(roi=(0, 0, 100, 100), pivot=(50, 50))
                arguments.update(changes)
                with self.assertRaises(ValueError):
                    tracker.TrackingConfig(**arguments)

    def test_config_freezes_normalized_values(self):
        config = tracker.TrackingConfig([0, 0, 100, 100], [50, 50], lower=[20, 100, 100])
        self.assertEqual(config.roi, (0, 0, 100, 100))
        self.assertEqual(config.pivot, (50, 50))
        self.assertEqual(config.lower, (20, 100, 100))
        with self.assertRaises(FrozenInstanceError):
            config.roi = (0, 0, 10, 10)


if __name__ == '__main__':
    unittest.main()
