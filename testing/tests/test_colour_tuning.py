import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from test_colour_live import FakeCamera, FakeUI
import colour_test as tuner
from wind.marker_profiles import MarkerProfiles, load_marker_profiles, save_marker_profiles
from wind.colour_processing import ColourSettings, analyse_colour


class TuningTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'colour_settings.json'
        self.camera = FakeCamera()

    def tune(self, keys):
        ui = FakeUI(map(ord, keys))
        ui.setMouseCallback = lambda window, callback: setattr(ui, 'click', callback)
        wait = ui.waitKey

        def event(delay):
            key = wait(delay)
            if key == ord('*'):
                ui.click(cv2.EVENT_LBUTTONDOWN, 86, 140, 0, None)
                return -1
            return key

        ui.waitKey = event
        ticks = iter(i * 0.5 for i in range(500))
        tuner.run_colour_test(self.camera, self.path, self.path.parent, ui, lambda: next(ticks))
        return ui

    def test_restores_camera_without_rounding(self):
        saved = dict(ExposureTime=3400, AnalogueGain=1.48, ColourGains=(1.3, 1.7))
        save_marker_profiles(self.path, MarkerProfiles(), saved, True)
        ui = self.tune('q')
        self.assertEqual(self.camera.controls, [dict(saved, AeEnable=False, AwbEnable=False)])
        self.assertEqual(ui.sliders['Gain x10'], 15)

    def test_area_changes_stay_local_and_restore_last_save(self):
        self.tune(']2+1s]u4]3-sq')
        p = load_marker_profiles(self.path)
        self.assertEqual([s.min_area for s in p.roles.values()], [110, 101, 99])

    def test_confirmed_click_changes_only_hsv_and_cancel_keeps_previous(self):
        self.tune(']c*\r2c*\x1bsq')
        profiles = load_marker_profiles(self.path)
        self.assertEqual(profiles.green.lower, (55, 225, 225))
        self.assertEqual(profiles.green.min_area, 110)
        self.assertEqual(profiles.yellow, MarkerProfiles().yellow)

    def test_red_wrap_and_dark_sample(self):
        hsv = np.full((9, 9, 3), (179, 255, 255), np.uint8)
        hsv[:4, :, 0] = 1
        selected = tuner.sample_hsv(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), 4, 4, ColourSettings())
        self.assertEqual((selected.lower[0], selected.upper[0]), (174, 6))
        with self.assertRaises(ValueError):
            tuner.sample_hsv(np.zeros_like(hsv), 4, 4, ColourSettings())

    def test_raw_view_shows_gap_and_summary_counts_only_processed_candidates(self):
        frame = np.zeros((100, 180, 3), np.uint8)
        frame[30:50, 20:40] = (0, 255, 0)
        frame[38:40] = 0
        result = analyse_colour(frame, ColourSettings(close_gap=2))
        view = tuner.build_preview(frame, result, '', panel_width=180, raw=True)
        self.assertEqual(view[32 + 39, 180 + 30, 0], 0)
        self.assertEqual(result.mask[39, 30], 255)
        self.assertIn('361', tuner.candidate_summary(result))

    def test_all_view_draws_three_boxes_without_changing_frame(self):
        frame = np.zeros((120, 240, 3), np.uint8)
        for x, colour in zip((20, 90, 160), ((0, 220, 0), (0, 120, 240), (0, 0, 220))):
            frame[30:60, x : x + 30] = colour
        before = frame.copy()
        results = {k: analyse_colour(frame, v) for k, v in MarkerProfiles().roles.items()}
        view = tuner.all_preview(frame, results, '', width=240)
        for x, colour in zip((20, 90, 160), ((0, 255, 0), (0, 128, 255), (0, 0, 255))):
            self.assertTrue(np.any(np.all(view[:, x] == colour, axis=1)))
        np.testing.assert_array_equal(before, frame)

    def test_quit_warning_allows_saving_pending_changes(self):
        self.tune(']qsq')
        self.assertEqual(load_marker_profiles(self.path).green.min_area, 110)

    def test_stale_camera_metadata_does_not_overwrite_saved_controls(self):
        saved = dict(ExposureTime=3400, AnalogueGain=1.48, ColourGains=(1.3, 1.7))
        save_marker_profiles(self.path, MarkerProfiles(), saved, True)
        before = self.path.read_bytes()
        self.tune('  sq')
        self.assertEqual(self.path.read_bytes(), before)

    def test_slider_limits_respect_camera_capabilities(self):
        self.camera.camera_controls = {'ExposureTime': (50, 8000, 1000), 'AnalogueGain': (1.0, 8.0, 1.0)}
        ui = self.tune('q')
        self.assertEqual(ui.slider_maxima['Exposure us'], 8000)
        self.assertEqual(ui.slider_maxima['Gain x10'], 80)
