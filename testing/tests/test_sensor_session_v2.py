import csv
from contextlib import nullcontext
import io
import json
import math
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from dataclasses import replace
from itertools import count
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from wind.sensor_runtime import SensorSession
from wind.preview import render_observation
from wind.sensor_config import tracking_config
from test_reference_config import profile_fixture
from test_reference_tracking import assembly
from test_reference_tracking import templates
from wind.calibration_recording import run_recording
from wind.marker_profiles import MarkerProfiles
from wind.plate_calibration import PlateCurve
from wind.assembly import build_assembly_profile, make_reference_setup
from wind.tracking import detect_reference_markers
from wind import startup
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


def rejected_size_frame():
    frame = assembly()
    frame[140:181, 200:241] = (0, 255, 0)
    frame[22:48, 240:318] = (0, 255, 0)  # Larger green patch away from the plate's path.
    return frame


class SensorSessionV2Tests(unittest.TestCase):
    def test_startup_realigns_crop_and_tracks_green_after_references_are_covered(self):
        original = profile_fixture()
        setup = make_reference_setup(original['profile'],
                                     dict(original['session_geometry'], roi=[70, 20, 190, 220], roi_corners=None))
        setup['zero_checks'] = {'thick': {'setup_id': setup['setup_id']}}
        frame = np.roll(assembly(), 100, axis=1)

        def acquire(camera, observe, title, **kwargs):
            return [observe(frame)[0] for _ in range(32)]

        with patch('wind.startup.capture_stable_angles', side_effect=acquire):
            active = startup.acquire_run_alignment(None, setup, preview=False)
        self.assertEqual(active['session_geometry']['roi'], [170, 20, 190, 220])
        self.assertEqual(active['plate_ids'], setup['plate_ids'])
        self.assertNotIn('zero_checks', active)
        camera = Camera()
        camera.frame = frame
        frame[:, :220] = 0  # Cover both fixed markers after acquisition.
        row, _, _ = SensorSession(camera, active, fixed_references=True).read()
        self.assertEqual(row['yellow_x'], 200)
        self.assertEqual(row['red_x'], 200)
        self.assertAlmostEqual(row['thick_reference_angle_deg'], -90)

    def test_recorder_uses_temporary_masks_for_alignment_and_csv_only(self):
        import calibrate

        setup = profile_fixture()
        original = json.dumps(setup)
        camera = SingleFrameCamera()
        camera.frame = assembly()
        camera.stop = lambda: None

        def adjust(camera, profiles, controls, *, saved_roles):
            self.assertEqual(saved_roles, profiles.roles)
            profiles.green = replace(profiles.green, lower=(70, 100, 100))
            profiles.red = replace(profiles.red, min_area=17)
            return controls

        def align(camera, profiles, size, **options):
            self.assertEqual(profiles.red.min_area, 17)
            self.assertFalse(options['warn_area_change'])
            return setup['session_geometry'], {}

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(sys.modules, picamera2=SimpleNamespace(Picamera2=lambda: nullcontext(camera))),
            patch('calibrate.RUNS_DIR', Path(folder)),
            patch('calibrate.load_setup', return_value=setup),
            patch('calibrate.sys.stdin.isatty', return_value=True),
            patch('calibrate.start_camera'),
            patch('calibrate.cv2.destroyAllWindows'),
            patch('calibrate.TerminalCommands', return_value=SimpleNamespace(poll=lambda: 'stop')),
            patch('wind.calibration_recording.pi_identity', return_value={'boot_id': 'test'}),
            patch('wind.calibration_recording.FrameEpochClock', RecordingClock),
            patch('wind.startup.adjust_camera', side_effect=adjust),
            patch('wind.startup.capture_reference_alignment', side_effect=align),
        ):
            run = calibrate.main()
            with (run / 'readings.csv').open(newline='') as stream:
                self.assertEqual(next(csv.DictReader(stream))['thick_status'], 'not_visible')
            self.assertEqual(json.loads((run / 'setup.json').read_text()), json.loads(original))
            self.assertEqual(json.dumps(setup), original)

    def test_calibration_entry_records_angles_and_snapshot_after_startup_realignment(self):
        import calibrate

        setup = profile_fixture()
        startup = np.roll(assembly(), 40, axis=1)
        camera = SingleFrameCamera()
        camera.frame = startup.copy()
        camera.frame[:, :160] = 0
        camera.stop = lambda: None
        camera_type = SimpleNamespace(Picamera2=lambda: nullcontext(camera))

        def acquire(camera, observe, title, **kwargs):
            return [observe(startup)[0]] * 30

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(sys.modules, picamera2=camera_type),
            patch('calibrate.RUNS_DIR', Path(folder)),
            patch('calibrate.load_setup', return_value=setup),
            patch('calibrate.start_camera'),
            patch('calibrate.TerminalCommands', return_value=SimpleNamespace(poll=lambda: 'stop')),
            patch('wind.calibration_recording.pi_identity', return_value={'boot_id': 'test'}),
            patch('wind.calibration_recording.FrameEpochClock', RecordingClock),
            patch('wind.startup.capture_stable_angles', side_effect=acquire),
        ):
            run = calibrate.main(preview=False)
            saved = json.loads((run / 'setup.json').read_text())
            metadata = json.loads((run / 'run.json').read_text())
            with (run / 'readings.csv').open(newline='') as stream:
                sample = next(csv.DictReader(stream))
        self.assertNotEqual(saved['setup_id'], setup['setup_id'])
        self.assertEqual(saved['setup_id'], metadata['setup_id'])
        self.assertEqual(saved['session_geometry']['red'], [140, 40])
        self.assertEqual(float(sample['red_x']), 140)
        self.assertAlmostEqual(float(sample['thick_reference_angle_deg']), -90)

    def test_live_zero_retry_gates_speed_and_saves_passing_evidence(self):
        setup = profile_fixture()
        camera = Camera()
        camera.frame = rejected_size_frame()
        camera.frame[:, :120] = 0
        curve = PlateCurve('thick', setup['plate_ids']['thick'], -95, (2, 8), (2, 8), 2, 8)
        bundle = dict(setup_id=setup['setup_id'], plate_ids=setup['plate_ids'],
                      ranges=setup['calibration_ranges'], curves={'thick': curve})
        angles = iter((None, -94, None, -92, -83.06))

        def zero_samples(camera, observe, title, **kwargs):
            self.assertEqual(kwargs.get('duration'), 2)
            return [next(angles)] * 10

        published = []
        with (
            tempfile.TemporaryDirectory() as folder,
            patch('wind_sensor.time.monotonic', side_effect=count()),
            patch('wind_sensor.render_observation'),
            patch('wind_sensor.cv2.imshow'),
            patch('wind_sensor.cv2.getWindowProperty', return_value=1),
            patch('wind_sensor.cv2.waitKey', side_effect=map(ord, 'zzzzzq')),
            patch('wind_sensor.cv2.destroyAllWindows'),
            patch('wind.startup.capture_stable_angles', side_effect=zero_samples),
            patch('builtins.print') as messages,
        ):
            path = run_sensor(camera, setup, bundle, folder, fixed_references=True,
                              publish_speed=published.append)
            with path.open(newline='') as stream:
                rows = list(csv.DictReader(stream))
            saved = json.loads((path.parent / 'setup.json').read_text())
        speeds = [float(row['thick_wind_speed_m_s']) if row['thick_wind_speed_m_s'] else None for row in rows]
        self.assertEqual(speeds[:2], [None, None])
        self.assertAlmostEqual(speeds[2], math.sqrt(24))
        self.assertIsNone(speeds[3])  # A failed repeat check disarms the previous zero.
        self.assertEqual(speeds[4], 2.0)
        self.assertIsNotNone(speeds[5])
        messages.assert_any_call('Warning: run zero is +11.94 deg from calibration. Verify airflow is off and the plate is at rest.')
        self.assertEqual([speed for speed in published if speed is not None], [speeds[2], speeds[4], speeds[5]])
        self.assertIsNone(published[-1])  # Disarm on exit.
        self.assertAlmostEqual(saved['zero_checks']['thick']['mean_angle_deg'], -83.06)
        self.assertEqual(saved['zero_checks']['thick']['valid_count'], 10)
        self.assertTrue(saved['zero_checks']['thick']['quality_ok'])
        self.assertNotIn('zero_checks', setup)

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

    @patch('wind.tracking.TRACKING_METHOD', 'rectangle')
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

    @patch('wind.tracking.TRACKING_METHOD', 'rectangle')
    def test_preview_draws_provisional_box_and_line_for_a_rejected_size(self):
        frame = rejected_size_frame()
        setup = profile_fixture()
        result = detect_reference_markers(frame, tracking_config(setup))
        view = render_observation(frame, result, setup, {})

        self.assertFalse(result.plates['thick'].valid)
        # The rejected box is drawn around the green pixels and a dashed
        # line connects its visible centre to orange.
        np.testing.assert_array_equal(view[-800:][400, 500], (0, 165, 255))
        np.testing.assert_array_equal(view[-800:][400, 550], (0, 165, 255))
        self.assertGreater(np.count_nonzero(np.all(view[-800:][400, 265:480] == (0, 165, 255), axis=1)), 10)

    def test_default_bounding_recording_and_speed(self):
        self.check_recording_and_speed('bounding', (0, 255, 0))

    @patch('wind.tracking.TRACKING_METHOD', 'rectangle')
    def test_recording_and_live_speed_use_the_dashed_candidate_when_the_solid_fit_fails(self):
        self.check_recording_and_speed('', (0, 165, 255))

    def check_recording_and_speed(self, source, colour):
        setup = profile_fixture()
        curve = PlateCurve('thick', setup['plate_ids']['thick'], -95, (2, 8), (2, 8), 2, 8)
        zero = dict(setup_id=setup['setup_id'], mean_angle_deg=-95,
                    valid_count=30, valid_fraction=1, std_angle_deg=0)
        bundle = dict(setup_id=setup['setup_id'], plate_ids=setup['plate_ids'],
                      ranges=setup['calibration_ranges'], curves={'thick': curve},
                      zero_evidence={'thick': zero})
        sheet = dict(name='thick plate', plates={'thick': [70, 60, 3.0]})
        camera = SingleFrameCamera()
        camera.frame = rejected_size_frame()
        row, frame, result = SensorSession(camera, setup).read()
        view = render_observation(frame, result, setup, row)
        np.testing.assert_array_equal(view[-800:][400, 500], colour)
        np.testing.assert_array_equal(view[-800:][400, 550], colour)

        with tempfile.TemporaryDirectory() as folder:
            camera = SingleFrameCamera()
            camera.frame = frame
            recorded = run_recording(camera, setup, sheet, folder, preview=False,
                                     command_source=lambda: 'stop', epoch_clock=RecordingClock(),
                                     identity={'boot_id': 'test'})
            with (recorded / 'readings.csv').open(newline='') as stream:
                sample = next(csv.DictReader(stream))
            self.assertEqual(sample['thick_status'], 'ok')
            self.assertEqual(sample['thick_source'], source)
            self.assertEqual(float(sample['thick_centre_x']), 220)
            self.assertEqual(float(sample['thick_reference_angle_deg']), -90)
            self.assertEqual(sample['thick_boundary_residual_px'], '')

            camera = SingleFrameCamera()
            camera.frame = frame
            path = run_sensor(camera, setup, bundle, folder, preview=False)
            with path.open(newline='') as stream:
                sample = next(csv.DictReader(stream))
            self.assertEqual(sample['thick_source'], source)
            self.assertAlmostEqual(float(sample['thick_wind_speed_m_s']), math.sqrt(34))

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
