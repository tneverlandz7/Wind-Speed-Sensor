import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def scene(angle=0, split=False, partial=False):
    # Independent image geometry: pivot(100,160), reference(100,40),
    # moving rectangle centre(220,160), size40x20; rotate the whole rigid marker.
    mask = np.zeros((320, 360), np.uint8)
    corners = np.array([[200,150],[240,150],[240,170],[200,170]], np.float64)
    theta = np.deg2rad(angle)
    matrix = np.array([[np.cos(theta),-np.sin(theta)],[np.sin(theta),np.cos(theta)]])
    corners = (corners-(100,160)) @ matrix.T+(100,160)
    cv2.fillConvexPoly(mask, np.round(corners).astype(np.int32),255)
    if split:
        mask[:,219:222]=0
    if partial:
        mask[:, :218]=0
    return mask, (100.,160.), (100.,40.)


class RectangleTests(unittest.TestCase):
    def test_box_accepts_minor_shortening_when_the_pivot_is_far_enough(self):
        api = self.api()
        pivot, reference = (100, 160), (100, 40)
        roi = (0, 0, 640, 320)
        initial = np.zeros((320, 640), np.uint8)
        initial[120:201, 430:447] = 255
        template = api.learn_marker_template(initial, pivot, reference)
        live = np.zeros_like(initial)
        live[124:197, 430:447] = 255

        fit = api.fit_rectangular_marker(live, live, pivot, reference, template, roi)

        self.assertTrue(fit.valid, fit.status)
        self.assertEqual(fit.source, 'box')
        self.assertAlmostEqual(fit.angle_deg, -90.)

    def test_box_accepts_a_small_change_in_pivot_distance(self):
        api = self.api()
        pivot, reference = (100, 160), (100, 40)
        template_mask = np.zeros((320, 360), np.uint8)
        template_mask[120:201, 210:228] = 255
        template = api.learn_marker_template(template_mask, pivot, reference)
        live_mask = np.zeros_like(template_mask)
        live_mask[120:201, 215:234] = 255  # Centre is 5.5 pixels farther out.

        fit = api.fit_rectangular_marker(live_mask, live_mask, pivot, reference, template, (0, 0, 360, 320))

        self.assertTrue(fit.valid, fit.status)
        self.assertEqual(fit.source, 'box')
        np.testing.assert_allclose(fit.centre, (224., 160.))
        self.assertAlmostEqual(fit.angle_deg, -90.)

    def test_rejected_box_reports_size_or_pivot_distance(self):
        api = self.api()
        mask, pivot, reference = scene()
        roi = (0, 0, 360, 320)
        template = api.learn_marker_template(mask, pivot, reference)
        too_wide = np.zeros_like(mask)
        too_wide[140:181, 200:241] = 255
        too_far = np.roll(mask, 12, axis=1)
        for image, reason in ((too_wide, 'Box size'), (too_far, 'Pivot distance')):
            with self.subTest(reason=reason):
                fit = api.fit_rectangular_marker(image, image, pivot, reference, template, roi)
                self.assertFalse(fit.valid)
                self.assertIn(reason, fit.box_rejection)

    def test_box_accepts_larger_size_variations_on_a_complete_diagonal_strip(self):
        api = self.api()
        pivot, reference = (145, 175), (145, 40)
        roi = (0, 0, 410, 390)

        def marker(width, length, rotation):
            corners = np.array([[-width / 2, -length / 2], [width / 2, -length / 2],
                                [width / 2, length / 2], [-width / 2, length / 2]])
            transform = cv2.getRotationMatrix2D(pivot, rotation, 1)
            corners = cv2.transform((corners + (260, 175))[None], transform)[0]
            frame = np.zeros((390, 410), np.uint8)
            cv2.fillConvexPoly(frame, np.rint(corners).astype(np.int32), 255)
            return frame

        template = api.learn_marker_template(marker(16, 70, 0), pivot, reference)
        for width, length in ((24, 84), (12, 70), (24, 89)):
            with self.subTest(width=width, length=length):
                frame = marker(width, length, 35)
                fit = api.fit_rectangular_marker(frame, frame, pivot, reference, template, roi)
                self.assertTrue(fit.valid, fit.status)
                self.assertEqual(fit.source, 'box')
                self.assertAlmostEqual(fit.angle_deg, -55, delta=1)

        cropped = marker(24, 58, 35)
        fit = api.fit_rectangular_marker(cropped, cropped, pivot, reference, template, roi)
        self.assertNotEqual(fit.source, 'box')

    def test_diagonal_strip_uses_the_colour_candidate_box(self):
        api = self.api()
        pivot, reference = (145, 175), (145, 40)
        roi = (0, 0, 410, 390)
        points = np.array([[256, 140], [264, 140], [264, 210], [256, 210]])
        upright = np.zeros((390, 410), np.uint8)
        cv2.fillConvexPoly(upright, points, 255)
        template = api.learn_marker_template(upright, pivot, reference)

        for rotation in (-35, 35, 55):
            with self.subTest(rotation=rotation):
                # One more pixel on either side simulates a slightly wider mask.
                live = points + np.array([[-1, 0], [1, 0], [1, 0], [-1, 0]])
                transform = cv2.getRotationMatrix2D(pivot, rotation, 1)
                polygon = np.rint(cv2.transform(live[None].astype(float), transform)[0]).astype(np.int32)
                frame = np.zeros_like(upright)
                cv2.fillConvexPoly(frame, polygon, 255)

                fit = api.fit_rectangular_marker(frame, frame, pivot, reference, template, roi)

                self.assertTrue(fit.valid, fit.status)
                self.assertEqual(fit.source, 'box')
                x, y, w, h = cv2.boundingRect(polygon)
                np.testing.assert_array_equal(fit.corners, [[x, y], [x+w-1, y], [x+w-1, y+h-1], [x, y+h-1]])
                self.assertAlmostEqual(fit.angle_deg, -90 + rotation, delta=1)

                live[:2, 1] += 12
                clipped = np.rint(cv2.transform(live[None].astype(float), transform)[0]).astype(np.int32)
                frame.fill(0)
                cv2.fillConvexPoly(frame, clipped, 255)
                fit = api.fit_rectangular_marker(frame, frame, pivot, reference, template, roi)
                self.assertNotEqual(fit.source, 'box')
                if fit.valid:
                    self.assertAlmostEqual(fit.angle_deg, -90 + rotation, delta=1)

    def test_template_accepts_visible_strip_at_eighty_percent_fill(self):
        mask = np.zeros((320, 360), np.uint8)
        cv2.fillConvexPoly(mask, np.array([[213, 120], [225, 120], [228, 200], [209, 200]]), 255)
        api = self.api()
        pivot, reference = (100, 160), (100, 40)
        template = api.learn_marker_template(mask, pivot, reference)
        self.assertAlmostEqual(template['radius_ratio'], 118.5 / 120, delta=.01)
        fit = api.fit_rectangular_marker(mask, mask, pivot, reference, template, (0, 0, 360, 320))
        self.assertTrue(fit.valid, fit.status)

    def test_visible_box_uses_observed_centre_without_requiring_a_new_outline(self):
        api = self.api()
        pivot, reference = (100, 160), (100, 40)
        roi = (0, 0, 360, 320)
        full = np.zeros((320, 360), np.uint8)
        full[120:201, 210:228] = 255
        template = api.learn_marker_template(full, pivot, reference)
        visible = np.zeros_like(full)
        visible[120:201, 210:230] = 255

        fit = api.fit_rectangular_marker(visible, visible, pivot, reference, template, roi)

        self.assertTrue(fit.valid, fit.status)
        self.assertEqual(fit.source, 'box')
        np.testing.assert_allclose(fit.centre, (219.5, 160), atol=.25)
        self.assertAlmostEqual(fit.angle_deg, -90, delta=1)

        cropped = visible.copy()
        cropped[120:135] = 0
        for frame, bounds in ((cropped, roi), (cropped, (0, 135, 360, 185))):
            fit = api.fit_rectangular_marker(frame, frame, pivot, reference, template, bounds)
            self.assertNotEqual(fit.source, 'box')

    def test_learned_outline_resolves_tapered_strip_without_accepting_its_cut_end(self):
        api = self.api()
        mask = np.zeros((320, 360), np.uint8)
        outline = np.array([[212, 120], [225, 120], [227, 200], [210, 200]])
        cv2.fillConvexPoly(mask, outline, 255)
        pivot, reference = (100, 160), (100, 40)
        roi = (0, 0, 360, 320)
        template = api.learn_marker_template(mask, pivot, reference)

        for rotation in (0, -35):
            with self.subTest(rotation=rotation):
                frame = np.zeros_like(mask)
                transform = cv2.getRotationMatrix2D(pivot, rotation, 1)
                rotated = np.rint(cv2.transform(outline[None].astype(float), transform)[0]).astype(np.int32)
                cv2.fillConvexPoly(frame, rotated, 255)
                fit = api.fit_rectangular_marker(frame, frame, pivot, reference, template, roi)
                self.assertTrue(fit.valid, fit.status)
                self.assertEqual(fit.source, 'outline')
                self.assertAlmostEqual(fit.angle_deg, -90 + rotation, delta=1)

        for delta in ([[0, 0], [1, 0], [0, 0], [0, 0]], [[1, 0], [0, -1], [0, 0], [0, 0]],
                      [[0, 0], [0, 0], [-1, 0], [0, -1]]):
            with self.subTest(delta=delta):
                frame = np.zeros_like(mask)
                cv2.fillConvexPoly(frame, outline + delta, 255)
                frame[36:40, 240:244] = 255
                fit = api.fit_rectangular_marker(frame, frame, pivot, reference, template, roi)
                self.assertTrue(fit.valid, fit.status)
                self.assertAlmostEqual(fit.angle_deg, -90, delta=1)

        mask[120:135] = 0
        fit = api.fit_rectangular_marker(mask, mask, pivot, reference, template, roi)
        self.assertNotEqual(fit.source, 'outline')
        if fit.valid:
            self.assertAlmostEqual(fit.angle_deg, -90, delta=1)

    def test_template_accepts_a_slightly_tapered_visible_strip(self):
        api = self.api()
        mask = np.zeros((320, 360), np.uint8)
        cv2.fillConvexPoly(mask, np.array([[214, 120], [226, 120], [227, 200], [210, 200]]), 255)
        # This complete contour fills about 85.4% of its enclosing rectangle.
        pivot, reference = (100, 160), (100, 40)

        template = api.learn_marker_template(mask, pivot, reference)

        fit = api.fit_rectangular_marker(mask, mask, pivot, reference, template, (0, 0, 360, 320))
        self.assertTrue(fit.valid, fit.status)
        self.assertAlmostEqual(fit.angle_deg, -90, delta=1)

    def test_template_learns_a_narrow_strip_with_a_small_edge_spur(self):
        api = self.api()
        mask = np.zeros((320, 360), np.uint8)
        mask[120:201, 210:225] = 255
        mask[160, 225:230] = 255
        pivot, reference = (100, 160), (100, 40)

        # Setup passes the marker's tight bounding crop and local reference coordinates.
        template = api.learn_marker_template(mask[120:201, 210:230], (-110, 40), (-110, -80))

        self.assertAlmostEqual(template['radius_ratio'], 117 / 120, delta=.01)
        fit = api.fit_rectangular_marker(mask, mask, pivot, reference, template, (0, 0, 360, 320))
        self.assertTrue(fit.valid, fit.status)
        self.assertAlmostEqual(fit.angle_deg, -90, delta=1)

    def test_template_still_rejects_a_strip_with_a_substantial_missing_edge(self):
        mask = np.zeros((320, 360), np.uint8)
        mask[120:201, 210:225] = 255
        mask[120:165, 218:225] = 0
        with self.assertRaisesRegex(ValueError, 'fully exposed'):
            self.api().learn_marker_template(mask, (100, 160), (100, 40))

    def test_short_radius_rasterised_occlusion_does_not_get_a_full_fit(self):
        api = self.api()
        pivot, reference = (115, 115), (115, 50)
        full = np.zeros((230, 230), np.uint8)
        cv2.fillConvexPoly(full, np.array([[132,118],[146,111],[151,122],[137,129]]), 255)
        raw = np.zeros_like(full)
        cv2.fillConvexPoly(raw, np.array([[101,104],[86,103],[87,91],[102,92]]), 255)
        fit = api.fit_rectangular_marker(raw, raw, pivot, reference,
                                         api.learn_marker_template(full, pivot, reference), (0, 0, 230, 230))
        if fit.valid:
            self.assertAlmostEqual(fit.angle_deg, 48.5571, delta=1)

    def test_occlusion_edge_cannot_create_a_confident_wrong_angle(self):
        api = self.api()
        pivot, reference = (155, 155), (155, 70)
        full = np.zeros((310, 310), np.uint8)
        cv2.fillConvexPoly(full, np.array([[284,98],[293,124],[270,133],[260,106]]), 255)
        template = api.learn_marker_template(full, pivot, reference)
        template['sweep_deg'] = [-80, -60]
        partial = np.zeros_like(full)
        cv2.fillConvexPoly(partial, np.array([[284,100],[292,119],[269,128],[261,109]]), 255)
        fit = api.fit_rectangular_marker(partial, partial, pivot, reference, template, (0, 0, 310, 310))
        if fit.valid:
            self.assertAlmostEqual(fit.angle_deg, -69.83, delta=1)
            np.testing.assert_allclose(fit.centre, (275.15, 110.86), atol=2)

    def test_identifiable_ends_are_grouped_across_a_wide_occlusion(self):
        api = self.api()
        pivot, reference = (100, 300), (100, 40)
        full = np.zeros((360, 400), np.uint8)
        full[290:311, 220:281] = 255
        template = api.learn_marker_template(full, pivot, reference)
        template['sweep_deg'] = [-110, -70]
        raw = full.copy()
        raw[:, 233:268] = 0
        fit = api.fit_rectangular_marker(raw, raw, pivot, reference, template, (0, 0, 400, 360))
        self.assertTrue(fit.valid, fit.status)
        self.assertEqual(fit.source, 'partial')
        self.assertAlmostEqual(fit.angle_deg, -90, delta=1)
        np.testing.assert_allclose(fit.centre, (250, 300), atol=2)

    def test_hidden_marker_skips_geometry_search(self):
        api = self.api()
        full, pivot, reference = scene()
        template = api.learn_marker_template(full, pivot, reference)
        empty = np.zeros_like(full)
        with patch('wind.rectangular_marker.cv2.distanceTransform', wraps=cv2.distanceTransform) as distances:
            fit = api.fit_rectangular_marker(empty, empty, pivot, reference, template, (0, 0, 360, 320))
        self.assertEqual(fit.status, 'not_visible')
        distances.assert_not_called()

    def test_shallow_occlusion_cannot_pass_as_a_shifted_full_rectangle(self):
        api = self.api()
        pivot, reference = (100, 160), (100, 40)
        full = np.zeros((320, 360), np.uint8)
        full[150:171, 115:136] = 255
        template = api.learn_marker_template(full, pivot, reference)
        template['sweep_deg'] = [-100, -80]
        for cut in (1, 2, 3):
            with self.subTest(cut=cut):
                raw = full.copy()
                raw[171-cut:] = 0
                fit = api.fit_rectangular_marker(raw, raw, pivot, reference, template, (0, 0, 360, 320))
                if fit.valid:
                    self.assertAlmostEqual(fit.angle_deg, -90, delta=1)
                    self.assertEqual(fit.source, 'partial')

    def test_full_marker_and_competing_partial_group_are_ambiguous(self):
        api = self.api()
        pivot, reference = (180, 160), (180, 90)
        mask = np.zeros((320, 360), np.uint8)
        mask[150:171, 280:321] = 255
        template = api.learn_marker_template(mask, pivot, reference)
        template['sweep_deg'] = [-95, 5]
        mask[20:43, 170:191] = 255
        fit = api.fit_rectangular_marker(mask, mask, pivot, reference, template, (0, 0, 360, 320))
        self.assertFalse(fit.valid)
        self.assertIsNone(fit.angle_deg)

    def test_split_fragments_below_area_threshold_survive_grouping(self):
        api = self.api()
        full, pivot, reference = scene()
        split = scene(split=True)[0]
        split[40:53, 300:315] = 255
        split[176:185, 215:230] = 255  # Close enough for a gap-only merger to attach it.
        template = api.learn_marker_template(full, pivot, reference)
        fit = api.fit_rectangular_marker(split, split, pivot, reference, template,
                                         (0, 0, 360, 320), {'min_area': 500})
        self.assertTrue(fit.valid, fit.status)
        self.assertEqual(len(fit.fragments), 2)
        np.testing.assert_allclose(fit.centre, (220, 160), atol=2)

    def test_partial_fit_between_coarse_samples_at_large_radius(self):
        api = self.api()
        pivot, reference = (120, 300), (120, 100)
        radius, angle = 450, 13.25
        full = np.zeros((650, 720), np.uint8)
        corners = np.array([[420, -18], [480, -18], [480, 18], [420, 18]])
        cv2.fillConvexPoly(full, corners + pivot, 255)
        template = api.learn_marker_template(full, pivot, reference)
        theta = np.deg2rad(angle)
        rotation = np.array([[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]])
        visible = corners.copy()
        visible[[0, 3], 0] += 23
        partial = np.zeros_like(full)
        cv2.fillConvexPoly(partial, np.rint(visible @ rotation.T + pivot).astype(np.int32), 255)
        fit = api.fit_rectangular_marker(partial, partial, pivot, reference, template, (0, 0, 720, 650))
        self.assertTrue(fit.valid, fit.status)
        self.assertEqual(fit.source, 'partial')
        self.assertAlmostEqual(fit.angle_deg, -90 - angle, delta=1)
        np.testing.assert_allclose(fit.centre, np.array([radius, 0]) @ rotation.T + pivot, atol=2)

    def test_partial_fit_survives_camera_translation_roll_and_scale(self):
        api = self.api()
        full, pivot, reference = scene()
        partial, _, _ = scene(partial=True)
        template = api.learn_marker_template(full, pivot, reference)
        transform = cv2.getRotationMatrix2D(pivot, 12, 1.15)
        transform[:, 2] += (14, 9)
        transformed = cv2.warpAffine(partial, transform, (400, 340), flags=cv2.INTER_NEAREST)
        move = lambda point: transform @ np.array((*point, 1))
        fit = api.fit_rectangular_marker(transformed, transformed, move(pivot), move(reference),
                                         template, (0, 0, 400, 340))
        self.assertTrue(fit.valid, fit.status)
        self.assertAlmostEqual(fit.angle_deg, -90, delta=1)
        np.testing.assert_allclose(fit.centre, move((220, 160)), atol=2)

    def test_filled_mask_cannot_supply_missing_raw_area(self):
        api = self.api()
        full, pivot, reference = scene()
        raw = full.copy()
        raw[:, :234] = 0
        fit = api.fit_rectangular_marker(raw, full, pivot, reference,
                                         api.learn_marker_template(full, pivot, reference),
                                         (0, 0, 360, 320))
        self.assertFalse(fit.valid)
        self.assertIsNone(fit.angle_deg)

    def test_verified_sweep_excludes_even_a_full_marker(self):
        from wind.rectangular_marker import learn_marker_template, fit_rectangular_marker
        mask = np.zeros((240, 260), np.uint8)
        mask[150:171, 180:221] = 255
        pivot, reference = (100, 160), (100, 50)
        template = learn_marker_template(mask, pivot, reference)
        template['sweep_deg'] = [0, 30]
        fit = fit_rectangular_marker(mask, mask, pivot, reference, template, (0, 0, 260, 240))
        self.assertFalse(fit.valid)

    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('wind.rectangular_marker'), 'rectangle estimator missing')
        from wind import rectangular_marker
        return rectangular_marker

    def test_full_and_split_use_complete_centre(self):
        api=self.api()
        full,y,r=scene()
        template=api.learn_marker_template(full,y,r)
        for raw in (full,scene(split=True)[0]):
            fit=api.fit_rectangular_marker(raw,raw,y,r,template,(0,0,360,320))
            self.assertTrue(fit.valid,fit.status)
            np.testing.assert_allclose(fit.centre,(220,160),atol=2)

    def test_asymmetric_partial_recovers_hidden_centre_and_reacquires(self):
        api=self.api()
        full,y,r=scene()
        template=api.learn_marker_template(full,y,r)
        partial=scene(partial=True)[0]
        self.assertGreater(np.where(partial)[1].mean(),225)
        fit=api.fit_rectangular_marker(partial,partial,y,r,template,(0,0,360,320))
        self.assertTrue(fit.valid,fit.status)
        np.testing.assert_allclose(fit.centre,(220,160),atol=2)
        self.assertEqual(fit.source,'partial')

    def test_sliver_hidden_and_crop_are_not_measurements(self):
        api=self.api()
        full,y,r=scene()
        template=api.learn_marker_template(full,y,r)
        sliver=full.copy(); sliver[:,:237]=0
        for raw,roi in ((sliver,(0,0,360,320)),(np.zeros_like(full),(0,0,360,320)),(full,(0,0,225,320))):
            fit=api.fit_rectangular_marker(raw,raw,y,r,template,roi)
            self.assertFalse(fit.valid)
            self.assertIsNone(fit.centre)

    def test_rotated_marker_and_duplicate_groups(self):
        api=self.api()
        full,y,r=scene()
        template=api.learn_marker_template(full,y,r)
        rotated,_,_=scene(17.25)
        fit=api.fit_rectangular_marker(rotated,rotated,y,r,template,(0,0,360,320))
        self.assertTrue(fit.valid,fit.status)
        expected=(100+120*np.cos(np.deg2rad(17.25)),160+120*np.sin(np.deg2rad(17.25)))
        np.testing.assert_allclose(fit.centre,expected,atol=2)
        duplicate=np.maximum(full,scene(-40)[0])
        fit=api.fit_rectangular_marker(duplicate,duplicate,y,r,template,(0,0,360,320))
        self.assertFalse(fit.valid)
        self.assertIn('ambiguous',fit.status)

    def test_complete_skewed_marker_recovers_the_diagonal_intersection(self):
        full, pivot, reference = scene()
        template = self.api().learn_marker_template(full, pivot, reference)
        # A 62-degree rotation and a perspective warp about the marker centre.
        # The projected centre remains near (156.34, 265.95).
        skewed = np.zeros_like(full)
        cv2.fillConvexPoly(skewed, np.array([[154, 239], [171, 277], [158, 284], [135, 249]]), 255)
        roi = (0, 0, 360, 320)

        fit = self.api().fit_rectangular_marker(skewed, skewed, pivot, reference, template, roi)

        self.assertTrue(fit.valid, fit.status)
        self.assertEqual(fit.source, 'quadrilateral')
        self.assertAlmostEqual(fit.angle_deg, -152, delta=1)
        np.testing.assert_allclose(fit.centre, (156.34, 265.95), atol=1)

        clipped = skewed.copy()
        clipped[267:] = 0
        extra_candidate = cv2.circle(skewed.copy(), (310, 240), 9, 255, -1)
        for label, mask, candidate_roi, active_template in [
            ('occluded', clipped, roi, template),
            ('crop boundary', clipped, (0, 0, 360, 267), template),
            ('competing colour match', extra_candidate, roi, template),
            ('outside verified sweep', skewed, roi, {**template, 'sweep_deg': [-110, -70]}),
        ]:
            with self.subTest(label=label):
                rejected = self.api().fit_rectangular_marker(
                    mask, mask, pivot, reference, active_template, candidate_roi,
                )
                self.assertFalse(rejected.valid, rejected.source)


if __name__=='__main__': unittest.main()
