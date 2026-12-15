import unittest
from unittest.mock import patch

from test_reference_tracking import assembly, templates, MarkerProfiles
from wind import tracking as tracking


class BoundingTests(unittest.TestCase):
    def setUp(self):
        self.cfg = tracking.ReferenceTrackingConfig(
            (70, 20, 250, 270), MarkerProfiles(), templates(),
            {'yellow': (100, 160), 'red': (100, 40)})

    def observe(self, *centres, fixed=True):
        frame = assembly()
        frame[:, 170:] = 0
        for x, y in centres:
            frame[y-10:y+11, x-20:x+21] = (0, 255, 0)
        return tracking.detect_reference_markers(
            frame, self.cfg, fixed_references=fixed, use_visible_candidate=fixed).plates['thick']

    def test_default_for_dynamic_and_locked_references(self):
        with patch.object(tracking, 'fit_rectangular_marker', side_effect=AssertionError):
            for fixed in (False, True):
                obs = self.observe((220, 160), fixed=fixed)
                self.assertEqual(obs.fit.source, 'bounding')
                self.assertEqual(obs.centre, (220, 160))
                self.assertEqual(obs.reference_angle_deg, -90)
                self.assertIsNone(obs.candidate_box)

    def test_radius_limits_and_no_stale_or_fallback_angle(self):
        for x in (196, 244):
            self.assertTrue(self.observe((x, 160)).valid)
        for boxes in [(), ((195, 160),), ((245, 160),), ((299, 160),)]:
            obs = self.observe(*boxes)
            self.assertFalse(obs.valid)
            self.assertIsNone(obs.reference_angle_deg)
            self.assertIsNone(obs.centre)

    def test_rank_and_ties(self):
        self.assertEqual(self.observe((220, 160), (220, 220)).centre, (220, 160))
        self.assertEqual(self.observe((220, 120), (220, 200)).status, 'ambiguous')

    def test_missing_alignment(self):
        self.cfg.alignment = None
        self.assertFalse(self.observe((220, 160)).valid)

    def test_tuning_and_template_use_midpoint_on_asymmetric_marker(self):
        from wind.colour_processing import analyse_colour, overlay_candidates
        import sensor_setup
        frame = assembly()
        frame[150:157, 200:211] = 0
        profiles = self.cfg.profiles
        result = analyse_colour(frame, profiles.roles['green'])
        with patch('cv2.drawMarker') as cross:
            overlay_candidates(frame, result)
            self.assertEqual(cross.call_args.args[1], (220, 160))

        def batch(camera, observe, title, duration):
            sample, _ = observe(frame)
            self.assertIsNotNone(sample)
            self.assertAlmostEqual(sample[0], -90.)
            return [sample] * 35

        with patch('wind.startup.capture_stable_angles', side_effect=batch):
            sensor_setup.capture_template(None, profiles, 'green', self.cfg.roi, self.cfg.alignment)

    def test_box_summary_preserves_header(self):
        from wind.window_analysis import source_fractions
        rows = [dict(sources={'thick': s}) for s in ('bounding', 'box', None, 'full')]
        fractions = source_fractions(rows, 'thick')
        self.assertEqual(fractions['thick_box_fraction'], .5)
        self.assertEqual(fractions['thick_full_fraction'], .25)
        self.assertEqual(len(fractions), 6)
