"""Hardware boundary double: exercise requested configuration and buffer ownership."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from wind.camera_config import configure_camera, capture_frame, camera_controls_from_metadata, lock_current_controls


class Camera:
    sensor_modes = [{'size': (1332, 990), 'bit_depth': 10, 'fps': 120.05}]

    def create_video_configuration(self, **kwargs):
        return kwargs

    def configure(self, config):
        self.config = config

    def camera_configuration(self):
        return self.config


class CameraTests(unittest.TestCase):
    def test_long_exposure_mode_uses_40fps_and_allows_a_20ms_exposure(self):
        camera = Camera()
        metadata = {'ExposureTime': 20000, 'AnalogueGain': 1, 'ColourGains': (1, 1)}
        with patch('wind.camera_config.LONG_EXPOSURE', True, create=True):
            configure_camera(camera)
            self.assertEqual(camera.config['controls']['FrameDurationLimits'], (25000, 25000))
            self.assertEqual(camera_controls_from_metadata(metadata)['ExposureTime'], 20000)

    def test_exposure_validation_uses_trial_frame_time(self):
        metadata = {'ExposureTime': 10000, 'AnalogueGain': 1, 'ColourGains': (1, 1)}
        with self.assertRaises(ValueError):
            camera_controls_from_metadata(metadata)
        with patch('wind.camera_config.FLICKER_50HZ', True):
            self.assertEqual(camera_controls_from_metadata(metadata)['ExposureTime'], 10000)

    def test_50hz_trial_leaves_room_for_a_full_lighting_cycle(self):
        camera = Camera()
        camera.camera_controls = {'AeFlickerMode': (0, 1, 0), 'AeFlickerPeriod': (0, 10000, 0)}
        camera.set_controls = lambda controls: setattr(camera, 'applied', controls)
        libcamera = SimpleNamespace(controls=SimpleNamespace(
            AeFlickerModeEnum=SimpleNamespace(FlickerManual=1)))
        with patch.dict(sys.modules, {'libcamera': libcamera}), patch('wind.camera_config.FLICKER_50HZ', True):
            configure_camera(camera)
        low, high = camera.config['controls']['FrameDurationLimits']
        self.assertEqual((low, high), (12500, 12500))
        self.assertEqual(camera.applied, {'AeFlickerMode': 1, 'AeFlickerPeriod': 10000})

    def test_50hz_trial_can_run_on_a_camera_without_flicker_controls(self):
        camera = Camera()
        camera.camera_controls = {}
        with patch('wind.camera_config.FLICKER_50HZ', True):
            configure_camera(camera)
        self.assertEqual(camera.config['controls']['FrameDurationLimits'], (12500, 12500))

    def test_requests_matching_sensor_colour_size_and_frame_period(self):
        camera = Camera()
        configure_camera(camera)
        self.assertEqual(camera.config['sensor'], {'output_size': (1332, 990), 'bit_depth': 10})
        self.assertEqual(camera.config['main'], {'size': (1332, 990), 'format': 'RGB888'})
        self.assertEqual(camera.config['controls']['FrameDurationLimits'], (8333, 8333))

    def test_rejects_unsupported_or_silently_changed_mode(self):
        camera = Camera()
        camera.sensor_modes = [{'size': (1332, 990), 'bit_depth': 12, 'fps': 102}]
        with self.assertRaises(RuntimeError):
            configure_camera(camera)
        camera = Camera()
        camera.camera_configuration = lambda: {'sensor': {'output_size': (2028, 1080), 'bit_depth': 12}}
        with self.assertRaises(RuntimeError):
            configure_camera(camera)

    def test_lock_freezes_latest_automatic_values_instead_of_defaults(self):
        camera = Camera()
        camera.set_controls = lambda controls: setattr(camera, 'applied', controls)
        metadata = {'ExposureTime': 8155, 'AnalogueGain': 1.48, 'ColourGains': (1.25, 1.6)}
        controls = lock_current_controls(camera, metadata)
        self.assertEqual(controls['ExposureTime'], 8155)
        self.assertEqual(controls['AnalogueGain'], 1.48)
        self.assertEqual(camera.applied['ExposureTime'], 8155)
        self.assertFalse(camera.applied['AeEnable'])
        self.assertFalse(camera.applied['AwbEnable'])

    def test_incomplete_or_nonfinite_metadata_cannot_lock(self):
        for metadata in ({}, {'ExposureTime': 8155, 'AnalogueGain': float('nan'),
                             'ColourGains': [1, 1]}):
            with self.assertRaises(ValueError):
                camera_controls_from_metadata(metadata)

    def test_release_request_even_when_image_conversion_fails(self):
        class Request:
            released = False

            def make_array(self, stream):
                raise ValueError('conversion failed')

            def release(self):
                self.released = True

        request = Request()
        camera = Camera()
        camera.capture_request = lambda: request
        with self.assertRaises(ValueError):
            capture_frame(camera)
        self.assertTrue(request.released)


if __name__ == '__main__':
    unittest.main()
