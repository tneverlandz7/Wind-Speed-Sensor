import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from unittest.mock import patch

import cv2
from test_colour_live import FakeUI, FakeCamera
from test_stage5 import fixture, assembly, SingleFrameCamera
from wind import startup
from wind.sensor_config import tracking_config
from wind.sensor_runtime import check_session_zero
from wind_sensor import run_sensor


class LiveColourTests(unittest.TestCase):
    def setUp(self):
        self.setup, self.bundle = fixture()
        self.profiles = tracking_config(self.setup).profiles
        self.original = json.dumps(self.setup)
        self.saved = self.profiles.roles

    def test_click_sample_is_run_only_and_enter_does_not_exit(self):
        ui = FakeUI([])
        ui.setMouseCallback = lambda name, callback: setattr(ui, 'mouse', callback)
        frame = assembly().copy()
        frame[:] = (0, 0, 0)
        h, w = frame.shape[:2]
        frame[h//2-8:h//2+9, w//2-8:w//2+9] = (0, 0, 255)
        keys = iter(['3', 'C', 'click', 'esc', 'c', 'click', '\r', '1', '\r'])

        def press(delay):
            key = next(keys)
            if key == 'click':
                ui.mouse(cv2.EVENT_LBUTTONDOWN, 333, 248, 0, None)
                return -1
            if key == 'c':
                self.assertEqual(self.profiles.red, self.saved['red'])
            return 27 if key == 'esc' else ord(key)

        ui.waitKey = press
        controls = self.setup['controls']
        with patch('wind.startup.capture_frame', return_value=(frame, controls)), \
             patch('wind.startup.time.monotonic', side_effect=range(50)):
            startup.adjust_camera(FakeCamera(), self.profiles, controls, ui,
                                  saved_roles=self.saved, allow_sampling=True)
        self.assertEqual(list(keys), [])
        self.assertEqual(self.profiles.red, replace(self.saved['red'], lower=(175, 225, 225),
                                                    upper=(5, 255, 255)))
        self.assertEqual(self.profiles.green, self.saved['green'])
        self.assertEqual(json.dumps(self.setup), self.original)

    def test_sliders_switch_reset_and_commit_same_keypress(self):
        ui = FakeUI([])
        actions = iter([({'H low':42, 'Min area':150, 'Gap close':3, 'Cleanup':1}, '2'),
                        ({'S low':180}, '3'), ({'H high':6},'1'), ({},'2'), ({},'R'), ({},'3'),
                        ({'V low':132},'\r')])
        def press(delay):
            changes, key = next(actions)
            if key == '2' and not changes:
                self.assertEqual(ui.sliders['H low'],42)
            if key == '1':
                self.assertGreater(ui.sliders['H low'],ui.sliders['H high'])
            ui.sliders.update(changes)
            return ord(key)
        ui.waitKey = press
        controls = self.setup['controls']
        with patch('wind.startup.capture_frame',return_value=(assembly(),controls)), \
             patch('wind.startup.time.monotonic',side_effect=range(50)):
            startup.adjust_camera(FakeCamera(), self.profiles, controls, ui, saved_roles=self.saved)
        self.assertEqual(self.profiles.green, replace(self.saved['green'],lower=(42,100,100),
                                                     min_area=150, close_gap=3, cleanup=True))
        self.assertEqual(self.profiles.yellow,self.saved['yellow'])
        self.assertEqual(self.profiles.red.upper[0],6)
        self.assertEqual(self.profiles.red.lower[2],132)
        self.assertEqual(json.dumps(self.setup),self.original)
        self.assertEqual(tracking_config(self.setup).profiles.roles,self.saved)

    def test_retry_uses_current_masks_and_saved_reset_keeps_zero(self):
        self.profiles.red = replace(self.profiles.red,lower=(170,100,100), upper=(5,255,255))
        def adjust(camera, profiles, controls, *, saved_roles):
            self.assertEqual(saved_roles,self.saved)
            self.assertEqual(profiles.red.upper[0],5)
            return controls
        def align(camera, profiles, *args, **kwargs):
            self.assertIs(profiles,self.profiles)
            if capture.call_count == 1:
                raise ValueError('retry')
            return self.setup['session_geometry'], {}
        with patch('wind.startup.adjust_camera',side_effect=adjust), \
             patch('wind.startup.capture_reference_alignment',side_effect=align) as capture, \
             patch('builtins.input',return_value='b'):
            active = startup.prepare_run(None,self.setup,True,run_profiles=self.profiles)
        self.assertIs(active,self.setup)
        self.assertTrue(check_session_zero(active,self.bundle,self.bundle['curves']['thick']))
        self.assertEqual(json.dumps(active),self.original)

    def test_area_warning_only_for_live_and_still_requires_both_markers(self):
        frame = assembly()
        cv2.circle(frame,(100,40),14,(0,0,255),-1)
        def batch(camera,observe,*args,**kwargs):
            return [observe(frame)[0]]*40
        with patch('wind.startup.capture_stable_angles',side_effect=batch), redirect_stdout(io.StringIO()) as out:
            with self.assertRaisesRegex(ValueError,'reference area changed'):
                startup.prepare_run(None,self.setup,False)
            startup.prepare_run(None,self.setup,False,run_profiles=self.profiles,warn_area_change=True)
            self.assertIn('WARNING',out.getvalue())
            self.profiles.red = replace(self.profiles.red,lower=(25,100,100),upper=(26,255,255))
            with self.assertRaisesRegex(ValueError,'stable'):
                startup.prepare_run(None,self.setup,False,run_profiles=self.profiles,warn_area_change=True)

    def test_green_exclusion_is_temporary_and_never_written(self):
        self.profiles.green = replace(self.profiles.green,lower=(70,100,100))
        with tempfile.TemporaryDirectory() as root:
            for profiles,expected in [(self.profiles,'not_visible'),(None,'ok')]:
                path = run_sensor(SingleFrameCamera(),self.setup,self.bundle,root,False,
                                  fixed_references=True,run_profiles=profiles)
                with path.open() as stream:
                    self.assertEqual(next(csv.DictReader(stream))['thick_status'],expected)
                snapshot = json.loads((path.parent/'setup.json').read_text())
                self.assertEqual(snapshot,json.loads(self.original))

    def test_live_zero_uses_temporary_green_mask(self):
        from test_sensor_session_v2 import Camera
        self.profiles.green = replace(self.profiles.green, min_area=1000)
        def batch(camera, observe, *args, **kwargs):
            angle, _ = observe(assembly())
            self.assertIsNone(angle)
            return [angle]*15
        with tempfile.TemporaryDirectory() as root, \
             patch('wind.startup.capture_stable_angles',side_effect=batch) as capture, \
             patch('wind_sensor.cv2.imshow'), patch('wind_sensor.cv2.getWindowProperty',return_value=1), \
             patch('wind_sensor.cv2.destroyAllWindows'), patch('wind_sensor.cv2.waitKey',side_effect=[ord('z'),ord('q')]), \
             patch('wind_sensor.time.monotonic',side_effect=range(100)):
            path = run_sensor(Camera(),self.setup,self.bundle,root,True,
                              fixed_references=True,run_profiles=self.profiles)
            capture.assert_called_once()
            saved = json.loads((path.parent/'setup.json').read_text())
            self.assertEqual(saved['profile'],json.loads(self.original)['profile'])
            self.assertEqual(saved['zero_checks']['thick']['valid_count'],0)

    def test_auto_lock_and_cancel_keep_original_profiles(self):
        ui = FakeUI([ord('a'),ord('l'),ord('q')])
        camera = FakeCamera()
        def press(delay):
            ui.sliders['H low'] = 44
            return next(ui.keys)
        ui.waitKey = press
        with patch('wind.startup.capture_frame',return_value=(assembly(),self.setup['controls'])), \
             self.assertRaises(startup.CaptureCancelled):
            startup.adjust_camera(camera,self.profiles,self.setup['controls'],ui,saved_roles=self.saved)
        self.assertEqual([step['AeEnable'] for step in camera.controls],[True,False])
        self.assertEqual(self.profiles.green.lower[0],44)
        self.assertEqual(tracking_config(self.setup).profiles.roles,self.saved)
