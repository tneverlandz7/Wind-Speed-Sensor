import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class MarkerProfileTests(unittest.TestCase):
    def test_long_exposure_tuning_loads_for_reuse_in_setup(self):
        api = self.api()
        metadata = dict(ExposureTime=20000, AnalogueGain=1, ColourGains=(1, 1))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            with patch('wind.camera_config.LONG_EXPOSURE', True, create=True):
                api.save_marker_profiles(path, api.MarkerProfiles(), metadata, True)
            profiles = api.load_marker_profiles(path)
        self.assertEqual(profiles.frame_duration_us, 25000)
        self.assertEqual(profiles.controls['ExposureTime'], 20000)

    def test_trial_tuning_records_period_and_can_be_opened_for_retuning_at_120fps(self):
        api = self.api()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            metadata = dict(ExposureTime=10000, AnalogueGain=1, ColourGains=(1, 1))
            with patch('wind.camera_config.FLICKER_50HZ', True):
                api.save_marker_profiles(path, api.MarkerProfiles(), metadata, True)
            self.assertEqual(json.loads(path.read_text())['frame_duration_us'], 12500)
            profiles = api.load_marker_profiles(path)
            self.assertEqual(profiles.frame_duration_us, 12500)
            self.assertEqual(profiles.controls['ExposureTime'], 10000)

    def test_pretemplate_diagnostics_show_small_raw_fragments_and_tentative_group(self):
        from wind.colour_processing import ColourSettings, analyse_colour
        frame = np.zeros((80, 120, 3), np.uint8)
        frame[30:42, 20:29] = (0, 255, 0)
        frame[30:42, 31:40] = (0, 255, 0)
        result = analyse_colour(frame, ColourSettings(min_area=150, close_gap=2))
        self.assertEqual(len(result.raw_fragments), 2)
        self.assertEqual(len(result.tentative_groups), 1)
        self.assertEqual(len(result.contours), 1)
        self.assertEqual(result.raw_mask[35, 30], 0)
        self.assertEqual(result.mask[35, 30], 255)

    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('wind.marker_profiles'), 'four-role persistence is missing')
        from wind import marker_profiles
        return marker_profiles

    def test_three_roles_roundtrip_actual_controls_and_obsolete_rejection(self):
        api = self.api()
        profiles = api.MarkerProfiles()
        metadata = dict(ExposureTime=2345, AnalogueGain=1.37, ColourGains=(1.7, 1.2))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'colours.json'
            api.save_marker_profiles(path, profiles, metadata, True)
            loaded = api.load_marker_profiles(path)
            self.assertEqual(loaded.controls['ExposureTime'], 2345)
            self.assertEqual(loaded.controls['AnalogueGain'], 1.37)
            self.assertEqual(set(loaded.roles), {'green', 'yellow', 'red'})
            self.assertEqual(loaded.roles, profiles.roles)
            path.write_text('{"version":1,"lower":[35,100,100]}')
            with self.assertRaisesRegex(ValueError, 'tuning'):
                api.load_marker_profiles(path)

    def test_real_hue_roles_and_raw_mask_survives_closing(self):
        api = self.api()
        from dataclasses import replace
        from wind.colour_processing import colour_masks
        profiles = api.MarkerProfiles()
        for hue, owner in [(10, 'red'), (11, 'yellow'), (16, 'yellow'), (24, 'yellow'),
                           (30, None), (35, 'green'), (110, None), (175, 'red'), (3, 'red')]:
            hsv = np.full((40, 60, 3), (hue, 240, 240), np.uint8)
            frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
            hits = [role for role, settings in profiles.roles.items() if colour_masks(frame, settings)[0].any()]
            self.assertEqual(hits, [] if owner is None else [owner], f'OpenCV hue {hue}')
        frame = np.zeros((60, 80, 3), np.uint8)
        frame[20:40, 20:60] = (0, 255, 0)
        frame[:, 39:41] = 0
        raw, processed = colour_masks(frame, replace(profiles.green, close_gap=2))
        self.assertEqual(int(raw[30, 40]), 0)
        self.assertEqual(int(processed[30, 40]), 255)

    def test_failed_save_preserves_previous_bytes(self):
        api = self.api()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            path.write_text('previous')
            with self.assertRaises(ValueError):
                api.save_marker_profiles(path, api.MarkerProfiles(), {}, True)
            self.assertEqual(path.read_text(), 'previous')

    def test_live_switch_saves_all_roles_and_actual_controls(self):
        api = self.api()
        from colour_test import run_colour_test
        from test_colour_live import FakeCamera, FakeUI
        camera = FakeCamera()
        ui = FakeUI([ord('2'), -1, ord('s'), ord('q')])
        wait = ui.waitKey
        def edit(delay):
            key = wait(delay)
            if key == -1:
                ui.sliders['Gap close'] = 2
            return key
        ui.waitKey = edit
        ticks = iter(i * .1 for i in range(1000))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            run_colour_test(camera, path, Path(folder) / 'snapshots', ui=ui, clock=lambda: next(ticks))
            self.assertEqual(json.loads(path.read_text())["version"], 3, "live loop still saves obsolete single-role tuning")
            saved = api.load_marker_profiles(path)
            self.assertEqual(saved.yellow.close_gap, 2)
            self.assertEqual(saved.green.close_gap, 0)
            self.assertEqual(saved.controls['ColourGains'], (1.2, 1.4))


if __name__ == '__main__':
    unittest.main()
