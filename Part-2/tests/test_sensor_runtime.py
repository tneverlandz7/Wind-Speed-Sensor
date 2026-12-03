import contextlib
import csv
import io
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sensor_runtime import (SensorSession, angular_difference, summarise_observations,
                            collect_batch, render_observation)
from sensor_config import make_setup


def setup_fixture():
    return make_setup({'roi': [0, 0, 300, 300], 'pivot': [150, 20], 'min_length': 60},
                      {'ExposureTime': 1000, 'AnalogueGain': 1, 'ColourGains': [1, 1]})


class Camera:
    frames = 0
    released = 0

    def capture_request(self):
        self.frames += 1
        parent = self
        class Request:
            def make_array(self, stream):
                image = np.zeros((990, 1332, 3), np.uint8)
                cv2.line(image, (150, 60), (150, 250), (0, 255, 0), 10)
                return image
            def get_metadata(self):
                return {'SensorTimestamp': parent.frames * 8333000, 'FrameDuration': 8333, 'ExposureTime': 1000}
            def release(self):
                parent.released += 1
        return Request()


class RuntimeTests(unittest.TestCase):
    def test_angle_wrap_and_summary_reject_invalid_or_unstable(self):
        self.assertAlmostEqual(angular_difference(-179, 179), 2)
        good = [{'raw_angle_deg': 10, 'angle_deg': 2, 'status': 'ok'} for _ in range(30)]
        summary = summarise_observations(good)
        self.assertEqual(summary['mean_angle_deg'], 2)
        self.assertTrue(summary['quality_ok'])
        bad = good[:20] + [{'raw_angle_deg': None, 'angle_deg': None, 'status': 'no marker'}] * 10
        self.assertFalse(summarise_observations(bad)['quality_ok'])
        unstable = [dict(row, angle_deg=(0 if n % 2 else 10)) for n, row in enumerate(good)]
        self.assertFalse(summarise_observations(unstable)['quality_ok'])
        self.assertFalse(summarise_observations([])['quality_ok'])

    def test_no_baseline_does_not_invent_zero_deflection_and_buffer_released(self):
        camera = Camera()
        session = SensorSession(camera, setup_fixture())
        row, frame, result = session.read()
        self.assertAlmostEqual(row['raw_angle_deg'], 0, delta=.1)
        self.assertIsNone(row['angle_deg'])
        self.assertEqual(camera.released, 1)
        row, _, _ = session.read(baseline=5)
        self.assertAlmostEqual(row['angle_deg'], -5, delta=.1)
        self.assertEqual(row['skipped_frames'], 0)
        preview = render_observation(frame, result, setup_fixture(), row)
        self.assertGreater(preview.shape[0], 0)

    def test_preview_highlights_all_colour_matches_even_for_rejected_marker(self):
        from dowel_tracking import TrackingResult
        frame = np.full((600, 900, 3), 40, np.uint8)
        before = frame.copy()
        setup = make_setup({'roi': [100, 100, 300, 300], 'pivot': [130, 130]},
                           {'ExposureTime': 1000, 'AnalogueGain': 1, 'ColourGains': [1, 1]})
        mask = np.zeros((300, 300), np.uint8)
        mask[60:100, 60:100] = 255
        mask[200:202, 200:202] = 255  # Even a tiny match below candidate area is visible.
        mask_before = mask.copy()
        result = TrackingResult(False, 'no marker', None, mask)
        row = {'angle_deg': None, 'wind_speed_m_s': None, 'status': result.status}
        preview = render_observation(frame, result, setup, row)
        image = preview[-600:]
        self.assertFalse(np.array_equal(image[180, 180], frame[180, 180]))
        self.assertFalse(np.array_equal(image[300, 300], frame[300, 300]))
        np.testing.assert_array_equal(image[200, 50], frame[200, 50])
        np.testing.assert_array_equal(image[350, 250], frame[350, 250])
        np.testing.assert_array_equal(frame, before)
        np.testing.assert_array_equal(mask, mask_before)

    def test_preview_keeps_accepted_line_green_over_colour_highlight(self):
        from dowel_tracking import TrackingResult
        frame = np.full((600, 900, 3), 40, np.uint8)
        setup = make_setup({'roi': [100, 100, 300, 300], 'pivot': [200, 120]},
                           {'ExposureTime': 1000, 'AnalogueGain': 1, 'ColourGains': [1, 1]})
        mask = np.zeros((300, 300), np.uint8)
        mask[120:180, 80:120] = 255
        result = TrackingResult(True, 'ok', 0, mask, (200, 250), ((200, 120), (200, 250)))
        row = {'angle_deg': 0, 'wind_speed_m_s': 0, 'status': 'ok'}
        image = render_observation(frame, result, setup, row)[-600:]
        np.testing.assert_array_equal(image[240, 200], (0, 255, 0))
        self.assertFalse(np.array_equal(image[250, 190], frame[250, 190]))

    def test_tiny_valid_crop_does_not_crash_downscaled_preview(self):
        from dowel_tracking import TrackingResult
        frame = np.zeros((990, 1332, 3), np.uint8)
        setup = make_setup({'roi': [1, 1, 1, 1], 'pivot': [1, 1]},
                           {'ExposureTime': 1000, 'AnalogueGain': 1, 'ColourGains': [1, 1]})
        result = TrackingResult(False, 'no marker', None, np.zeros((1, 1), np.uint8))
        row = {'angle_deg': None, 'wind_speed_m_s': None, 'status': result.status}
        self.assertEqual(render_observation(frame, result, setup, row).shape[1], 900)

    def test_new_batch_does_not_count_operator_wait_as_missed_frames(self):
        camera = Camera()
        session = SensorSession(camera, setup_fixture())
        session.read(0)
        camera.frames += 1200  # Ten seconds waiting for operator reference entry.
        session.begin_segment()
        row, _, _ = session.read(0)
        self.assertEqual(row['time_s'], 0)
        self.assertEqual(row['skipped_frames'], 0)

    def test_batch_csv_survives_keyboard_interrupt(self):
        camera = Camera()
        session = SensorSession(camera, setup_fixture())
        original = session.read
        def read(baseline=None):
            if camera.frames == 3:
                raise KeyboardInterrupt
            return original(baseline)
        session.read = read
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'batch.csv'
            with contextlib.redirect_stdout(io.StringIO()):
                batch = collect_batch(session, path, baseline=0, duration=20, preview=False)
            self.assertTrue(batch['aborted'])
            with path.open() as handle:
                self.assertEqual(len(list(csv.DictReader(handle))), 3)
            self.assertFalse(batch['quality_ok'])


if __name__ == '__main__':
    unittest.main()
