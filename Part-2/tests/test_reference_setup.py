from copy import deepcopy
import sys
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marker_profiles import MarkerProfiles
from sensor_setup import (_fixed_centres, begin_setup_preview, reusable_profile,
                          missing_sweep_checks, validate_template_stability, capture_reference_alignment,
                          capture_template, capture_alignment_zeros)
from marker_profiles import save_marker_profiles
from test_reference_config import profile_fixture


class ReferenceSetupTests(unittest.TestCase):
    def test_setup_refuses_tuning_saved_at_a_different_frame_period(self):
        from sensor_io import write_json
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'colour_settings.json'
            write_json(path, dict(version=3, roles=MarkerProfiles().payload(), frame_duration_us=12500,
                                 controls={'ExposureTime': 10000, 'AnalogueGain': 1, 'ColourGains': (1, 1)}))
            with self.assertRaisesRegex(ValueError, 'frame period'):
                begin_setup_preview(None, path)

    def test_thick_only_setup_saves_with_or_without_a_manual_sweep(self):
        for record_sweep in (True, False):
            with self.subTest(record_sweep=record_sweep):
                self._check_thick_only_setup(record_sweep)

    def _check_thick_only_setup(self, record_sweep):
        from sensor_config import load_setup
        from sensor_setup import main
        from test_reference_tracking import assembly

        base = assembly()
        green = cv2.inRange(base, (0, 255, 0), (0, 255, 0))
        def scene_at(degrees):
            frame = base.copy()
            frame[green > 0] = 0
            transform = cv2.getRotationMatrix2D((100, 160), degrees, 1)
            moved = cv2.warpAffine(green, transform, (360, 320), flags=cv2.INTER_NEAREST)
            frame[moved > 0] = (0, 255, 0)
            return frame

        class Camera:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def set_controls(self, controls): pass
            def start(self): pass
            def stop(self): pass

        if record_sweep:
            preview_frames = [scene_at(degrees) for degrees in (0, -5, -10, -15, -20, -20, -20)]
            keys = [13, ord('g'), -1, -1, -1, ord('g'), ord('f'), ord('s')]
        else:
            preview_frames = [base, base]
            keys = [13, ord('s'), ord('q')]
        frames = iter([base, base, *preview_frames])
        fail_first_template = not record_sweep
        def stationary_batch(camera, observe, title, duration=5.0):
            nonlocal fail_first_template
            sample, _ = observe(base)
            if fail_first_template and title.startswith('Hold green'):
                fail_first_template = False
                return [sample] * 29
            return [sample] * 30
        controls = {'ExposureTime': 1000, 'AnalogueGain': 1., 'ColourGains': (1.2, 1.4)}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            setup_path = root / 'sensor_setup.json'
            save_marker_profiles(root / 'colour_settings.json', MarkerProfiles(), controls, True)
            with (patch.dict(sys.modules, {'picamera2': SimpleNamespace(Picamera2=Camera)}),
                  patch('sensor_setup.ROOT', root), patch('sensor_setup.SETUP_PATH', setup_path),
                  patch('sensor_setup.MODEL_PATH', root / 'calibration.json'),
                  patch('sensor_setup.configure_camera'),
                  patch('sensor_setup.capture_frame', side_effect=lambda camera: (next(frames), {})),
                  patch('sensor_setup.capture_stable_angles', side_effect=stationary_batch),
                  patch('sensor_setup.cv2.imshow') as show, patch('sensor_setup.cv2.destroyAllWindows'),
                  patch('sensor_setup.cv2.waitKey', side_effect=keys),
                  patch('builtins.input', side_effect=(['n', '', 'yes'] if record_sweep
                                                      else ['n', '', '', 'yes']))):
                main()
            framing = show.call_args_list[0].args[1]
            self.assertGreater(framing[248, 407, 0], 100)  # Magenta tint inside the green patch.
            self.assertTrue(setup_path.is_file(), 'Setup should save even if the operator skipped the sweep.')
            saved = load_setup(setup_path)
            self.assertFalse(saved['crop_enabled'])
            self.assertNotIn('enabled', saved)
            self.assertIsNotNone(saved['profile']['plates']['thick']['template'])
            if record_sweep:
                low, high = saved['session_geometry']['sweeps']['thick']
                self.assertGreater(high - low, 19)
            else:
                self.assertNotIn('sweeps', saved['session_geometry'])

    def test_setup_preserves_failed_newer_check_across_flag_change(self):
        from plate_calibration import PlateCurve
        from reference_config import make_reference_setup
        previous = profile_fixture()
        previous['zero_checks'] = {'thick': dict(setup_id=previous['setup_id'], valid_count=0,
                                                measured_at_epoch_s=30)}
        setup = make_reference_setup(previous['profile'], previous['session_geometry'])
        model = PlateCurve('thick', setup['plate_ids']['thick'], 0, (0, 1, 2), (0, 2, 4), 0, 4)
        evidence = dict(setup_id=previous['setup_id'], alignment_id=previous['alignment_id'],
                        mean_angle_deg=0, valid_count=30, valid_fraction=1, std_angle_deg=0,
                        measured_at_epoch_s=20)
        with patch('sensor_setup.load_bundle', return_value={'curves': {'thick': model},
                                                              'zero_evidence': {'thick': evidence}}):
            with patch('builtins.input', return_value='skip') as prompt:
                capture_alignment_zeros(None, setup, None, previous)
        prompt.assert_called_once()
        self.assertEqual(setup['zero_checks']['thick']['valid_count'], 0)

    def scene(self, duplicate=False):
        frame = np.zeros((220, 260, 3), dtype=np.uint8)
        cv2.circle(frame, (100, 60), 10, (0, 128, 255), -1)
        cv2.circle(frame, (100, 160), 10, (0, 0, 255), -1)
        if duplicate:
            cv2.circle(frame, (210, 60), 10, (0, 128, 255), -1)
        return frame

    def test_fixed_reference_centres_and_area_ratios_share_one_clear_frame(self):
        centres, ratios = _fixed_centres(self.scene(), MarkerProfiles(), (0, 0, 260, 220))
        self.assertEqual(centres['yellow'], (100.0, 60.0))
        self.assertEqual(centres['red'], (100.0, 160.0))
        self.assertGreater(ratios['yellow'], 0)
        self.assertAlmostEqual(ratios['yellow'], ratios['red'])

    def test_timed_capture_windows_highlight_the_current_markers(self):
        profiles = MarkerProfiles()
        roi = (0, 0, 260, 220)
        frame = self.scene()
        refs, _ = _fixed_centres(frame, profiles, roi)
        frame[50:71, 135:176] = (0, 255, 0)
        frame[135:156, 155:196] = (255, 0, 0)
        original = frame.copy()
        captures = [
            ('fixed references', (100, 60), 90, (0, 128, 255),
             lambda: capture_reference_alignment(None, profiles, roi[2:])),
            ('green', (155, 60), 135, (0, 255, 0),
             lambda: capture_template(None, profiles, 'green', roi, refs)),
        ]
        for label, (x, y), box_x, box_colour, capture in captures:
            with (
                self.subTest(stage=label),
                patch('sensor_setup.capture_frame', return_value=(frame, {})),
                patch('sensor_setup.time.monotonic', side_effect=[0] + [0.1] * 30 + [2]),
                patch('sensor_setup.cv2.imshow') as show,
                patch('sensor_setup.cv2.waitKey', return_value=-1),
                patch('sensor_setup.cv2.destroyWindow'),
            ):
                capture()
                view = show.call_args.args[1]
                display_y = round(y * 495 / 220)
                b, _, r = view[display_y, round(x * 666 / 260)]
                self.assertGreater(b, 100)
                self.assertGreater(r, 100)
                np.testing.assert_array_equal(view[display_y, round(box_x * 666 / 260)], box_colour)
        np.testing.assert_array_equal(frame, original)

    def test_setup_refuses_ambiguous_fixed_references(self):
        with self.assertRaisesRegex(ValueError, 'orange'):
            _fixed_centres(self.scene(duplicate=True), MarkerProfiles(), (0, 0, 260, 220))

    def test_fixed_references_require_a_stable_unambiguous_full_frame_batch(self):
        def capture(frames):
            def batch(camera, observe, title, duration=5.0):
                self.assertEqual(duration, 2.0)
                return [observe(frame)[0] for frame in frames]
            with patch('sensor_setup.capture_stable_angles', side_effect=batch):
                return capture_reference_alignment(None, MarkerProfiles(), (260, 220))

        scene = self.scene()
        self.assertEqual(capture([scene]*30)[0]['yellow'], (100, 60))
        self.assertEqual(capture([scene]*30 + [self.scene(duplicate=True)]*10)[0]['red'], (100, 160))
        with self.assertRaisesRegex(ValueError, 'stable'):
            capture([scene]*30 + [self.scene(duplicate=True)]*11)
        with self.assertRaisesRegex(ValueError, 'stable'):
            capture([scene]*29 + [self.scene(duplicate=True)]*6)
        with self.assertRaisesRegex(ValueError, 'stable'):
            capture([scene, np.roll(scene, 6, axis=1)]*18)

    def test_template_angles_use_fixed_markers_from_the_same_frames(self):
        frame = self.scene()
        frame[50:71, 129:142] = (0, 255, 0)
        shifted_up = np.roll(frame, -2, axis=0)
        shifted_down = np.roll(frame, 2, axis=0)
        refs, _ = _fixed_centres(frame, MarkerProfiles(), (0, 0, 260, 220))

        def batch(camera, observe, title, duration=5.0):
            return [observe(item)[0] for item in [shifted_up, shifted_down]*18]
        with patch('sensor_setup.capture_stable_angles', side_effect=batch):
            template = capture_template(None, MarkerProfiles(), 'green', (0, 0, 260, 220), refs)
        self.assertAlmostEqual(template['radius_ratio'], .35, places=2)

    def test_template_learning_applies_saved_closing_to_a_narrow_seam(self):
        frame = self.scene()
        frame[50:71, 135:176] = (0, 255, 0)
        frame[50:71, 153:155] = 0
        profiles = MarkerProfiles()
        profiles.green = replace(profiles.green, close_gap=2)
        roi = (0, 0, 260, 220)
        refs, _ = _fixed_centres(frame, profiles, roi)
        def batch(camera, observe, title, duration=5.0):
            return [observe(frame)[0] for _ in range(30)]
        with patch('sensor_setup.capture_stable_angles', side_effect=batch):
            template = capture_template(None, profiles, 'green', roi, refs)
        self.assertAlmostEqual(template['radius_ratio'], .55, places=2)

    def test_template_ignores_specks_below_the_preview_min_area(self):
        profiles = MarkerProfiles()
        roi = (0, 0, 260, 220)
        frame = self.scene()
        frame[50:71, 135:176] = (0, 255, 0)
        frame[120:127, 212:219] = (0, 255, 0)
        refs, _ = _fixed_centres(frame, profiles, roi)

        def batch(camera, observe, title, duration):
            sample, _ = observe(frame)
            return [sample] * 30

        with patch('sensor_setup.capture_stable_angles', side_effect=batch):
            template = capture_template(None, profiles, 'green', roi, refs)
        self.assertAlmostEqual(template['radius_ratio'], .55, places=2)

    def test_template_failure_explains_why_a_visible_candidate_was_rejected(self):
        profiles = MarkerProfiles()
        roi = (0, 0, 260, 220)
        frame = self.scene()
        cv2.circle(frame, (155, 60), 12, (0, 255, 0), -1)
        refs, _ = _fixed_centres(frame, profiles, roi)

        def batch(camera, observe, title, duration):
            return [observe(frame)[0] for _ in range(30)]

        with patch('sensor_setup.capture_stable_angles', side_effect=batch):
            with self.assertRaisesRegex(ValueError, r'0/30.*fully exposed rectangular marker'):
                capture_template(None, profiles, 'green', roi, refs)

    def test_green_template_use_the_short_alignment_threshold(self):
        profiles = MarkerProfiles()
        roi = (0, 0, 260, 220)
        missing = self.scene()
        refs, _ = _fixed_centres(missing, profiles, roi)
        for role, bgr in [('green', (0, 255, 0)),]:
            frame = missing.copy()
            frame[50:71, 135:176] = bgr
            for good, missed, should_pass in [(30, 10, True), (30, 11, False), (29, 0, False)]:
                with self.subTest(role=role, good=good, missed=missed):
                    def batch(camera, observe, title, duration=5.0):
                        self.assertEqual(duration, 2.0)
                        return [observe(frame)[0]] * good + [observe(missing)[0]] * missed

                    with patch('sensor_setup.capture_stable_angles', side_effect=batch):
                        if should_pass:
                            template = capture_template(None, profiles, role, roi, refs)
                            self.assertAlmostEqual(template['radius_ratio'], .55, places=2)
                        else:
                            with self.assertRaisesRegex(ValueError, '75%'):
                                capture_template(None, profiles, role, roi, refs)

    def test_setup_reuses_camera_controls_saved_by_three_role_tuning(self):
        class Camera:
            controls=None
            started=False
            def set_controls(self, controls): self.controls=controls
            def start(self): self.started=True
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'colour_settings.json'
            profiles=MarkerProfiles()
            expected={'ExposureTime':1500,'AnalogueGain':1.3,'ColourGains':(1.2,1.4)}
            save_marker_profiles(path,profiles,expected,True)
            camera=Camera()
            with patch('sensor_setup.configure_camera'):
                actual=begin_setup_preview(camera,path)
            self.assertEqual(actual,expected)
            self.assertEqual(camera.controls['ExposureTime'],1500)
            self.assertFalse(camera.controls['AeEnable'])
            self.assertTrue(camera.started)

    def test_physical_template_reused_for_daily_alignment_but_not_changed_tuning(self):
        previous=profile_fixture()
        profiles=MarkerProfiles(controls={'ExposureTime':1000,'AnalogueGain':1.0,'ColourGains':(1.2,1.4)})
        self.assertIs(reusable_profile(previous,profiles),previous['profile'])
        legacy = deepcopy(previous)
        legacy['profile']['shared']['physical_assembly']['thick_plate_mm'] = [70, 60, 3]
        self.assertIsNone(reusable_profile(legacy, profiles))
        changed=MarkerProfiles(controls=profiles.controls)
        changed.green=type(changed.green)(lower=(36,100,100),upper=changed.green.upper)
        self.assertIs(reusable_profile(previous,changed),previous['profile'])
        changed.red=type(changed.red)(lower=(171,100,100),upper=changed.red.upper)
        self.assertIsNone(reusable_profile(previous,changed))

    def test_full_sweep_confirmation_requires_each_enabled_plate_to_move(self):
        angles = {'thick': [-8, 12]}
        self.assertEqual(missing_sweep_checks(angles, {'thick': [-8, -3, 2, 7, 12]}), [])
        self.assertEqual(missing_sweep_checks(angles, {'thick': [-8, 12]}), ['thick'])

    def test_template_capture_requires_sample_count_fraction_and_stability(self):
        self.assertTrue(validate_template_stability([2.0]*30,30))
        self.assertTrue(validate_template_stability([2.0]*30,33))
        self.assertFalse(validate_template_stability([2.0]*26,30))
        self.assertFalse(validate_template_stability([2.0]*29,30))
        self.assertFalse(validate_template_stability([0 if i%2 else 3 for i in range(30)],30))


if __name__ == '__main__':
    unittest.main()
