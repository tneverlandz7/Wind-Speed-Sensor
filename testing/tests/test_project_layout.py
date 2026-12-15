"""Regression checks for the public programs and shared code."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PROGRAMS = {
    'camera_test',
    'colour_test',
    'sensor_setup',
    'calibrate',
    'calibrate_from_csv',
    'wind_sensor',
    'serial_test',
}


class LayoutTests(unittest.TestCase):
    def test_run_from_another_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            check = """import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from wind import sensor_config as paths
for field, name in [('SETUP_PATH','sensor_setup.json'), ('MODEL_PATH','calibration.json'),
                    ('RUNS_DIR','sensor_runs'), ('COLOUR_PATH','colour_settings.json'),
                    ('SNAPSHOTS_DIR','colour_snapshots')]:
    assert getattr(paths,field) == root / name
import calibrate_from_csv
assert not set(sys.modules).intersection({'calibrate','sensor_setup','colour_test','wind_sensor','picamera2'})
"""
            result = subprocess.run(
                [sys.executable, '-B', '-c', check, str(ROOT)], cwd=tmp, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_entry_points(self):
        self.assertEqual({p.stem for p in ROOT.glob('*.py')}, PROGRAMS)

    def test_colour_slider_parity(self):
        from test_colour_live import FakeUI
        from wind.marker_profiles import MarkerProfiles
        from wind.colour_controls import LiveColourControls, MASK_SLIDERS
        import colour_test

        profiles = MarkerProfiles()
        live, permanent = FakeUI([]), FakeUI([])
        controls = LiveColourControls(live, profiles, profiles.roles)
        colour_test._create_controls(permanent, profiles.green, ((1, 8333), (10, 160)))
        self.assertEqual(len(MASK_SLIDERS), 9)
        for name, maximum in MASK_SLIDERS:
            self.assertEqual(permanent.slider_maxima[name], live.slider_maxima[name])
            self.assertEqual(live.sliders[name], permanent.sliders[name])
            live.sliders[name] = permanent.sliders[name] = maximum
        controls.read()
        self.assertEqual(profiles.green, colour_test._read_controls(permanent)[0])

    def test_original_minimum_area_slider_bounds(self):
        import colour_test
        from test_colour_live import FakeUI
        from unittest.mock import Mock
        from wind.colour_controls import LiveColourControls
        from wind.marker_profiles import MarkerProfiles

        profiles = MarkerProfiles()
        ui = FakeUI([])
        ui.setTrackbarMin = Mock()
        colour_test._create_controls(ui, profiles.green, ((1, 8333), (10, 160)))
        self.assertNotIn('Min area', [call.args[0] for call in ui.setTrackbarMin.call_args_list])
        ui.sliders['Min area'] = 0
        self.assertEqual(colour_test._read_controls(ui)[0].min_area, 1)
        controls = LiveColourControls(ui, profiles, profiles.roles)
        self.assertEqual(ui.setTrackbarMin.call_args.args[0], 'Min area')
        self.assertEqual(ui.setTrackbarMin.call_args.args[2], 1)
        controls.handle(ord(']'))
        controls.read()
        self.assertEqual(profiles.green.min_area, 110)

    def test_camera_command_with_simulated_hardware(self):
        import runpy
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        from test_camera_config import Camera
        from test_sensor_session_v2 import Camera as Frames

        camera = Camera()
        frames = Frames()
        camera.capture_request = frames.capture_request
        camera.frames = 0
        camera.capture_array = lambda stream: frames.frame
        camera.start = MagicMock()
        camera.stop = MagicMock()
        manager = MagicMock()
        manager.__enter__.return_value = camera
        with (
            patch.dict(sys.modules, picamera2=SimpleNamespace(Picamera2=lambda: manager)),
            patch('time.sleep'),
            patch('cv2.imshow'),
            patch('cv2.waitKey', side_effect=[-1, ord('q')]),
            patch('cv2.destroyAllWindows'),
        ):
            runpy.run_path(str(ROOT / 'camera_test.py'), run_name='__main__')
        camera.start.assert_called_once()
        camera.stop.assert_called_once()
        self.assertEqual(frames.released, 4)

    def test_serial_only_command_format(self):
        import serial_test
        from unittest.mock import MagicMock, patch

        port = MagicMock()
        with (
            patch.object(sys, 'argv', ['serial_test.py', '--serial-only']),
            patch.object(serial_test, 'open_port', return_value=port),
            patch('threading.Event.wait', return_value=False),
        ):
            serial_test.main()
        writes = port.__enter__.return_value.write.call_args_list
        self.assertEqual(len(writes), 11000)
        self.assertEqual(writes[0].args[0], b'0.000,0.500\n')
        self.assertEqual(writes[-1].args[0], b'10.000,0.500\n')

    def test_headless_alignment_captures_frames_without_opening_windows(self):
        from unittest.mock import patch
        from test_reference_config import profile_fixture
        from test_sensor_session_v2 import Camera
        from wind.startup import prepare_run

        setup = profile_fixture()
        camera = Camera()
        with (
            patch('wind.startup.time.monotonic', side_effect=[0] + [0.1] * 32 + [2.1]),
            patch('wind.startup.cv2.imshow') as show,
        ):
            self.assertIs(prepare_run(camera, setup, preview=False), setup)
        show.assert_not_called()
        self.assertEqual(camera.released, 32)
