"""Exercise the real saved-patch pipeline through calibration and live CSV output.

Only the Pi camera, wall clock and desktop windows are doubled. Angles, masks,
setup/model files, interpolation, summaries and measurement logs use real code.
"""
import contextlib
import csv
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from calibration_model import build_model, load_model, validation_report
from calibrate import point_from_batch, export_calibration
from camera_config import FRAME_SIZE
from colour_processing import ColourSettings, save_settings
from dowel_tracking import detect_dowel
from sensor_config import load_setup, save_setup, tracking_config, make_setup
from sensor_setup import begin_setup_preview, build_tracking_setup
from sensor_runtime import SensorSession, collect_batch
from wind_sensor import run_sensor

PIVOT = (600, 150)
ROI = (400, 50, 500, 650)


def patch_image(angle, state='ok'):
    image = np.full((990, 1332, 3), 35, np.uint8)
    # Same-colour clutter outside the saved crop must not affect tracking.
    cv2.rectangle(image, (50, 50), (140, 140), (0, 255, 255), -1)
    if state != 'lost':
        radians = np.deg2rad(angle)
        rotation = np.array([[np.cos(radians), np.sin(radians)],
                             [-np.sin(radians), np.cos(radians)]])
        corners = np.array([[-30, 280], [30, 280], [30, 320], [-30, 320]])
        corners = np.rint(corners @ rotation.T + PIVOT).astype(np.int32)
        cv2.fillConvexPoly(image, corners, (0, 255, 255))
    if state == 'clipped':
        cv2.rectangle(image, (395, 300), (420, 340), (0, 255, 255), -1)
    return image


class PatchCamera:
    sensor_modes = [{'size': FRAME_SIZE, 'bit_depth': 10, 'fps': 120.05}]
    camera_properties = {'Model': 'SIMULATED IMX477'}

    def __init__(self):
        self.frames = self.released = 0
        self.controls = {'ExposureTime': 8155, 'AnalogueGain': 1.48, 'ColourGains': (1.2, 1.4)}
        self.image = patch_image(5)
        self.queue = None

    def create_video_configuration(self, **kwargs):
        return kwargs

    def configure(self, config):
        self.config = config

    def camera_configuration(self):
        return self.config

    def set_controls(self, controls):
        self.controls.update(controls)

    def start(self):
        pass

    def clock(self):
        return self.frames * .008333

    def capture_request(self):
        if self.queue is not None:
            try:
                self.image = next(self.queue)
            except StopIteration:
                raise KeyboardInterrupt
        self.frames += 1
        camera = self
        class Request:
            def make_array(self, stream):
                return camera.image.copy()
            def get_metadata(self):
                return dict(camera.controls, SensorTimestamp=camera.frames * 8333000,
                            FrameDuration=8333)
            def release(self):
                camera.released += 1
        return Request()


class PatchPipelineTests(unittest.TestCase):
    def test_saved_controls_patch_calibration_validation_and_live_failures(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            root = Path(folder)
            camera = PatchCamera()
            tuning = root / 'colour_settings.json'
            save_settings(tuning, ColourSettings(), camera.controls, locked=True)
            controls = begin_setup_preview(camera, tuning)
            self.assertEqual(controls['ExposureTime'], 8155)
            self.assertEqual(controls['AnalogueGain'], 1.48)
            provisional = build_tracking_setup(ROI, PIVOT, ColourSettings(), controls)
            reference = detect_dowel(camera.image, tracking_config(provisional))
            self.assertTrue(reference.valid)
            setup = build_tracking_setup(ROI, PIVOT, ColourSettings(), controls, reference)
            save_setup(root / 'setup.json', setup)
            setup = load_setup(root / 'setup.json')
            self.assertEqual(setup['tracking']['marker_mode'], 'patch')
            self.assertIsNotNone(setup['tracking']['patch_area'])
            session = SensorSession(camera, setup)
            # Advance simulated wall time by the physical camera frame period.
            # These are software-fixture speeds/angles, not real calibration data.
            with patch('sensor_runtime.time.monotonic', side_effect=camera.clock), \
                 patch('sensor_runtime.cv2.imshow') as display, \
                 patch('sensor_runtime.cv2.waitKey', return_value=-1), \
                 patch('sensor_runtime.cv2.getWindowProperty', return_value=1), \
                 patch('sensor_runtime.cv2.destroyAllWindows'):
                zero = collect_batch(session, root / 'zero.csv', duration=.5, preview=True)
                self.assertTrue(zero['quality_ok'])
                baseline = zero['mean_angle_deg']
                zero['mean_angle_deg'] = 0.0
                points = [point_from_batch(zero, 0, 'other', 'calibration')]
                for angle, speed in ((15, 2), (25, 4)):
                    camera.image = patch_image(angle)
                    summary = collect_batch(session, root / f'point_{speed}.csv', baseline,
                                            duration=.5, preview=True)
                    self.assertTrue(summary['quality_ok'])
                    points.append(point_from_batch(summary, speed, 'up', 'calibration'))
                model = build_model(points, setup['setup_id'], baseline)
                camera.image = patch_image(20)
                held_out = collect_batch(session, root / 'validation.csv', baseline,
                                         duration=.5, preview=True)
                points.append(point_from_batch(held_out, 3, 'other', 'validation'))
                self.assertGreater(display.call_count, 0)
            report = export_calibration(root / 'calibration_run', root / 'calibration.json',
                                        setup, points, model)
            self.assertEqual(report['count'], 1)
            self.assertLess(report['rmse_m_s'], .04)
            model = load_model(root / 'calibration.json', setup['setup_id'])
            # Normal measurement consumes exactly the same patch setup/model.
            camera.queue = iter([patch_image(15), patch_image(15, 'lost'),
                                 patch_image(15, 'clipped'), patch_image(15)])
            path = run_sensor(camera, setup, model, root / 'runs', preview=False)
            with path.open() as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 4)
            self.assertAlmostEqual(float(rows[0]['wind_speed_m_s']), 2, delta=.04)
            self.assertEqual(rows[1]['status'], 'no marker')
            self.assertEqual(rows[2]['status'], 'crop boundary')
            for row in rows[1:3]:
                self.assertEqual(row['angle_deg'], '')
                self.assertEqual(row['wind_speed_m_s'], '')
            self.assertAlmostEqual(float(rows[3]['wind_speed_m_s']), 2, delta=.04)
            self.assertEqual(camera.released, camera.frames)

    def test_new_patch_geometry_rejects_old_calibration(self):
        controls = {'ExposureTime': 1000, 'AnalogueGain': 1, 'ColourGains': [1, 1]}
        patch_setup = build_tracking_setup(ROI, PIVOT, ColourSettings(), controls)
        strip_setup = make_setup({'roi': ROI, 'pivot': PIVOT}, controls)
        points = [dict(reference_speed_m_s=s, mean_angle_deg=a, std_angle_deg=.1,
                       valid_fraction=1, direction='up', role='calibration')
                  for a, s in ((0, 0), (10, 2), (20, 4))]
        model = build_model(points, strip_setup['setup_id'], 0)
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                run_sensor(PatchCamera(), patch_setup, model, Path(folder), preview=False)
            self.assertEqual(list(Path(folder).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
