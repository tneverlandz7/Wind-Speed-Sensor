import unittest
from unittest.mock import patch

import numpy as np
from test_reference_config import profile_fixture
from test_reference_tracking import assembly
import sensor_setup
from wind.sensor_config import tracking_config
from wind.tracking import detect_reference_markers


class SetupPreviewTests(unittest.TestCase):
    def test_preview_only_tracks_green_after_alignment(self):
        setup = profile_fixture()
        shifted = assembly()
        shifted[:, :150] = np.roll(shifted[:, :150], 6, axis=1)
        hidden = assembly()
        hidden[:, :150] = 0
        moving = np.roll(hidden, 10, axis=0)
        frames = [assembly(), shifted, hidden, moving, np.zeros_like(hidden)]
        with (patch('sensor_setup.capture_frame', side_effect=[(frame, {}) for frame in frames]),
              patch('sensor_setup.render_observation', wraps=sensor_setup.render_observation) as render,
              patch('sensor_setup.cv2.imshow'),
              patch('sensor_setup.cv2.waitKey', side_effect=map(ord, 'z   q'))):
            with self.assertRaises(sensor_setup.CaptureCancelled):
                sensor_setup.verify_setup(None, setup, None)
        for call in render.call_args_list:
            _, observation, _, row, message = call.args
            self.assertEqual(set(observation.masks), {'green'})
            for role in ('yellow', 'red'):
                self.assertEqual(observation.references[role]['status'], 'locked')
                self.assertEqual(observation.references[role]['centre'], tuple(setup['session_geometry'][role]))
            self.assertNotIn('warning', message.lower())
        for call in render.call_args_list[1:3]:
            self.assertTrue(call.args[1].plates['thick'].fit.corners)
            self.assertEqual(call.args[3]['thick_reference_angle_deg'], -90)
            self.assertEqual(call.args[3]['thick_deflection_deg'], 0)
        self.assertLess(render.call_args_list[3].args[3]['thick_deflection_deg'], 0)
        self.assertIsNone(render.call_args.args[3]['thick_reference_angle_deg'])

    def test_dynamic_alignment_checks_remain_strict(self):
        config = tracking_config(profile_fixture())
        frame = assembly()
        frame[:70] = np.roll(frame[:70], 5, axis=1)
        self.assertIn('realign', detect_reference_markers(frame, config).status)
        frame[:, :150] = 0
        self.assertFalse(detect_reference_markers(frame, config).valid)
