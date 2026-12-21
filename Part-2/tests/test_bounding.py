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

    def test_radius_only_ranks_and_no_stale_or_fallback_angle(self):
        for x in (195, 196, 244, 245):
            self.assertTrue(self.observe((x, 160)).valid)
        for boxes in [(), ((299, 160),)]:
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

    def test_short_reference_alignment(self):
        from wind.startup import capture_reference_alignment
        from wind.assembly import roi_to_reference, project_reference_roi

        for span in (19, 20, 49, 50):
            refs = dict(yellow=(100, 160), red=(100, 160-span))
            sample = (refs, dict(yellow=.1, red=.1))
            with self.subTest(span=span), patch('builtins.print') as log, patch(
                'wind.startup.capture_stable_angles', return_value=[sample]*60
            ):
                def align():
                    return capture_reference_alignment(None, self.cfg.profiles, (320, 300), preview=False)
                if span < 20:
                    with self.assertRaises(ValueError):
                        align()
                    continue
                self.assertEqual(align()[0], refs)
                self.assertEqual(log.call_count, int(span < 50))
                points = refs['yellow'], refs['red']
                corners = roi_to_reference(self.cfg.roi, *points)
                project_reference_roi(corners, *points, (320, 300))
                self.cfg.alignment = refs
                self.assertTrue(self.observe((220, 160)).valid)

    def test_reference_masks_at_minimum_separation(self):
        import numpy as np
        from types import SimpleNamespace
        from wind.startup import fixed_centres_from_masks

        def detect(span):
            masks = {}
            for role, x in [('yellow', 10), ('red', 10 + span)]:
                mask = np.zeros((40, 60), dtype=np.uint8)
                mask[8:13, x-2:x+3] = 255
                masks[role] = (None, mask)
            settings = {role: SimpleNamespace(min_area=5) for role in masks}
            return fixed_centres_from_masks(masks, settings, (0, 0, 60, 40))

        with self.assertRaisesRegex(ValueError, '20 pixels'):
            detect(19)
        self.assertEqual(detect(20)[0]['red'], (30, 10))

    def test_short_green_radius_warns_once_for_selected_marker_only(self):
        with patch('builtins.print') as log:
            self.assertEqual(self.observe((119, 160)).status, 'too close to pivot')
            self.assertTrue(self.observe((158, 160)).valid)
            self.assertEqual(self.observe((130, 160), (220, 160)).centre, (220, 160))
            log.assert_not_called()
            for radius in (57, 20, 20):
                self.assertTrue(self.observe((100 + radius, 160)).valid)
            log.assert_called_once()
            self.assertIn('WARNING', log.call_args.args[0])
