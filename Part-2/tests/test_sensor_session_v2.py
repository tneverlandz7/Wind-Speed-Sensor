import csv
import io
import sys
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sensor_runtime import SensorSession, render_observation
from sensor_config import tracking_config
from test_reference_config import profile_fixture
from test_reference_tracking import assembly
from test_reference_tracking import templates
from calibration_recording import run_recording
from marker_profiles import MarkerProfiles
from reference_config import build_assembly_profile, make_reference_setup
from reference_tracking import detect_reference_markers
from wind_sensor import run_sensor


class Request:
    def __init__(self, camera): self.camera=camera
    def make_array(self, stream): return self.camera.frame.copy()
    def get_metadata(self): return {'SensorTimestamp':1_000_000_000,'FrameDuration':8333,'ExposureTime':1000}
    def release(self): self.camera.released += 1


class Camera:
    frames=1
    def __init__(self): self.frame=assembly();self.released=0
    def capture_request(self): return Request(self)


class Clock:
    def to_epoch(self, timestamp): return (timestamp+99_000_000)/1e9


class RecordingClock(Clock):
    anchor = {'epoch_ns': 0, 'boot_ns': 0, 'offset_ns': 0, 'uncertainty_s': 0}

    def sample_anchor(self):
        return dict(self.anchor, epoch_ns=2_000_000_000, boot_ns=2_000_000_000)


class SingleFrameCamera(Camera):
    def capture_request(self):
        if self.released:
            raise KeyboardInterrupt
        return super().capture_request()


class SensorSessionV2Tests(unittest.TestCase):
    def test_measurement_csv_records_exposure_epoch_when_given_pi_clock(self):
        setup = profile_fixture()
        bundle = dict(setup_id=setup['setup_id'], plate_ids=setup['plate_ids'],
                      ranges=setup['calibration_ranges'], curves={})
        with tempfile.TemporaryDirectory() as folder:
            path = run_sensor(SingleFrameCamera(), setup, bundle, folder, preview=False, epoch_clock=Clock())
            with path.open(newline='') as stream:
                row = next(csv.DictReader(stream))
            self.assertAlmostEqual(float(row['frame_epoch_s']), 1.098)

    def test_session_exposes_reference_angle_deflection_and_fit_quality_separately(self):
        session = SensorSession(Camera(), profile_fixture())
        row, _, result = session.read({'thick': -95})
        self.assertEqual(row['thick_reference_angle_deg'], -90)
        self.assertEqual(row['thick_deflection_deg'], 5)
        self.assertEqual(row['thick_boundary_residual_px'], result.plates['thick'].fit.boundary_residual_px)

    def test_setup_recorder_and_measurement_agree_on_marker_fits(self):
        initial = profile_fixture()
        profiles = MarkerProfiles(controls=initial['controls'])
        profiles.green = replace(profiles.green, close_gap=2)
        profile = build_assembly_profile(profiles, templates(), {'yellow': .016, 'red': .016},
                                         frame_size=(360, 320))
        setup = make_reference_setup(profile, initial['session_geometry'])
        bundle = dict(setup_id=setup['setup_id'], plate_ids=setup['plate_ids'],
                      ranges=setup['calibration_ranges'], curves={})
        sheet = dict(name='thick plate', plates={'thick': [70, 60, 3.0]})
        for case in ('closed seam', 'identifiable partial', 'visible skew', 'uncertain sliver', 'missing reference'):
            frame = assembly()
            if case == 'closed seam':
                frame[150:171, 219:222] = 0
            elif case == 'identifiable partial':
                frame[150:171, 200:218] = 0
            elif case == 'visible skew':
                frame[150:171, 200:241] = 0
                cv2.fillConvexPoly(frame, np.array([[154, 239], [171, 277], [158, 284], [135, 249]]),
                                   (0, 255, 0))
            elif case == 'uncertain sliver':
                frame[150:171, 200:237] = 0
            else:
                frame[30:51, 90:111] = 0
            with self.subTest(case=case), tempfile.TemporaryDirectory() as folder:
                direct = detect_reference_markers(frame, tracking_config(setup))
                if case == 'closed seam':
                    self.assertIn(direct.plates['thick'].fit.source, ('full', 'split'))
                    self.assertEqual(direct.raw_masks['green'][160, 220], 0)
                    self.assertEqual(direct.masks['green'][160, 220], 255)
                elif case == 'identifiable partial':
                    self.assertEqual(direct.plates['thick'].fit.source, 'partial')
                elif case == 'visible skew':
                    self.assertEqual(direct.plates['thick'].fit.source, 'quadrilateral')
                    self.assertAlmostEqual(direct.plates['thick'].reference_angle_deg, -152, delta=1)
                    preview = render_observation(frame, direct, setup, {})
                    # The midpoint between the orange pivot and fitted green centre.
                    np.testing.assert_array_equal(preview[662, 320], (0, 255, 0))
                else:
                    self.assertFalse(direct.plates['thick'].valid)
                capture_camera = SingleFrameCamera()
                capture_camera.frame = frame
                recorded = run_recording(capture_camera, setup, sheet, folder, preview=False,
                                         command_source=lambda: 'stop', epoch_clock=RecordingClock(),
                                         identity={'boot_id': 'test'})
                live_camera = SingleFrameCamera()
                live_camera.frame = frame
                measured = run_sensor(live_camera, setup, bundle, folder, preview=False)
                for path in (recorded / 'readings.csv', measured):
                    with path.open(newline='') as stream:
                        row = next(csv.DictReader(stream))
                    marker = direct.plates['thick']
                    self.assertEqual(row['thick_status'], marker.status)
                    if marker.valid:
                        self.assertEqual(row['thick_source'], marker.fit.source)
                        self.assertAlmostEqual(float(row['thick_reference_angle_deg']), marker.reference_angle_deg)
                        self.assertAlmostEqual(float(row['thick_centre_x']), marker.centre[0])
                    else:
                        self.assertEqual(row['thick_reference_angle_deg'], '')

    def test_preview_draws_fixed_reference_line(self):
        setup = profile_fixture()
        row, frame, result = SensorSession(Camera(), setup).read()
        preview = render_observation(frame, result, setup, row)
        np.testing.assert_array_equal(preview[-800:][250, 250], (255, 255, 255))

    def test_preview_highlights_rejected_colour_and_leaves_image_unchanged(self):
        camera = Camera()
        camera.frame[30:51, 90:111] = 0  # Loss of red invalidates both plate fits.
        original = camera.frame.copy()
        setup = profile_fixture()
        row, frame, result = SensorSession(camera, setup).read()
        view = render_observation(frame, result, setup, row)
        self.assertFalse(result.plates['thick'].valid)
        np.testing.assert_array_equal(frame, original)
        blue, _, red = view[-800:][410, 550]
        self.assertGreater(blue, 0)
        self.assertGreater(red, 0)

    def test_preview_draws_provisional_box_and_line_for_a_rejected_size(self):
        camera = Camera()
        camera.frame[140:181, 200:241] = (0, 255, 0)
        camera.frame[22:48, 240:318] = (0, 255, 0)  # Larger green patch away from the plate's path.
        setup = profile_fixture()
        row, frame, result = SensorSession(camera, setup).read()
        view = render_observation(frame, result, setup, row)

        self.assertFalse(result.plates['thick'].valid)
        self.assertIsNone(row['thick_reference_angle_deg'])
        self.assertIsNone(row['thick_centre_x'])
        # The rejected box is drawn around the green pixels and a dashed
        # line connects its visible centre to orange.
        np.testing.assert_array_equal(view[-800:][400, 500], (0, 165, 255))
        np.testing.assert_array_equal(view[-800:][400, 550], (0, 165, 255))
        self.assertGreater(np.count_nonzero(np.all(view[-800:][400, 265:480] == (0, 165, 255), axis=1)), 10)

    def test_one_live_session_emits_thick_plate_angle_and_exposure_time(self):
        camera=Camera()
        setup=profile_fixture()
        session=SensorSession(camera,setup,epoch_clock=Clock())
        direct=session.config
        row,frame,observation=session.read({'thick':0})
        self.assertTrue(observation.plates['thick'].valid)
        self.assertAlmostEqual(row['thick_reference_angle_deg'],observation.plates['thick'].reference_angle_deg)
        self.assertEqual(row['frame_epoch_s'],(1_000_000_000-1_000_000+99_000_000)/1e9)
        self.assertEqual(camera.released,1)
        self.assertEqual(frame.shape,assembly().shape)
        self.assertFalse(any(key.startswith('thin_') for key in row))

if __name__=='__main__':unittest.main()
