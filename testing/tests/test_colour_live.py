"""Exercise the live loop with real image processing and only hardware/GUI doubled."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colour_test import run_colour_test, build_preview
from wind.live_performance import FrameStats
from wind.colour_processing import ColourSettings, analyse_colour
from wind.marker_profiles import load_marker_profiles


class FakeUI:
    def __init__(self, keys):
        self.keys = iter(keys)
        self.sliders = {}
        self.slider_maxima = {}
        self.closed = False
        self.shown = []

    def namedWindow(self, *args):
        pass

    def createTrackbar(self, name, window, value, maximum, callback):
        self.sliders[name] = value
        self.slider_maxima[name] = maximum

    def setTrackbarPos(self, name, window, value):
        self.sliders[name] = value

    def getTrackbarPos(self, name, window):
        return self.sliders[name]

    def imshow(self, name, image):
        self.shown.append(image.shape)

    def waitKey(self, delay):
        return next(self.keys, ord('q'))

    def getWindowProperty(self, *args):
        return 1

    def destroyAllWindows(self):
        self.closed = True


class FakeCamera:
    frames = 0
    stopped = False
    released = 0

    def __init__(self):
        self.controls = []

    def start(self):
        pass

    def stop(self):
        self.stopped = True

    def set_controls(self, controls):
        self.controls.append(controls)

    def capture_request(self):
        self.frames += 1
        camera = self

        class Request:
            def make_array(self, stream):
                image = np.zeros((100, 180, 3), np.uint8)
                image[10:85, 30:40] = (0, 255, 0)
                return image

            def get_metadata(self):
                return {'SensorTimestamp': camera.frames * 8333000, 'FrameDuration': 8333,
                        'ExposureTime': 1000, 'AnalogueGain': 1.0, 'ColourGains': (1.2, 1.4)}

            def release(self):
                camera.released += 1

        return Request()


class LiveTests(unittest.TestCase):
    def test_gap_slider_changes_saved_tuning_and_snapshot_mask(self):
        import cv2
        camera = FakeCamera()
        original = camera.capture_request
        def capture():
            request = original()
            make_array = request.make_array
            def array(stream):
                image = make_array(stream)
                image[35:65, 30:40] = 0
                return image
            request.make_array = array
            return request
        camera.capture_request = capture
        ui = FakeUI([-1, ord('s'), ord('p'), ord('q')])
        original_wait = ui.waitKey
        def wait(delay):
            ui.sliders['Gap close'] = 20
            return original_wait(delay)
        ui.waitKey = wait
        ticks = iter(i * .05 for i in range(100))
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            root = Path(folder)
            run_colour_test(camera, root / 'settings.json', root / 'snapshots', ui=ui, clock=lambda: next(ticks))
            self.assertEqual(ui.slider_maxima['Gap close'], 20)
            self.assertEqual(load_marker_profiles(root / 'settings.json').green.close_gap, 20)
            snapshot = next((root / 'snapshots').iterdir())
            self.assertEqual(cv2.imread(str(snapshot / 'green_mask.png'), 0)[45, 35], 255)
            np.testing.assert_array_equal(cv2.imread(str(snapshot / 'original.png'))[45, 35], [0, 0, 0])

    def test_preview_has_three_panels_and_never_modifies_frame(self):
        image = np.zeros((100, 180, 3), np.uint8)
        result = analyse_colour(image, ColourSettings())
        preview = build_preview(image, result, 'status', panel_width=180)
        self.assertEqual(preview.shape, (164, 540, 3))
        self.assertEqual(np.count_nonzero(image), 0)

    def test_preview_preserves_top_and_bottom_marker_pixels(self):
        image = np.zeros((100, 180, 3), np.uint8)
        image[:, 20:30] = (0, 255, 0)
        result = analyse_colour(image, ColourSettings())
        preview = build_preview(image, result, 'status', panel_width=180)
        # 32-row heading and footer are OUTSIDE the image, not painted over it.
        np.testing.assert_array_equal(preview[32:132, :180], image)
        np.testing.assert_array_equal(preview[32:132, 180:360, 0], result.mask)

    def test_unsupported_visibility_property_does_not_exit_preview(self):
        camera = FakeCamera()
        ui = FakeUI([ord('s'), ord('p'), ord('q')])
        ui.getWindowProperty = lambda *args: -1
        ticks = iter(i * 0.05 for i in range(100))
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            run_colour_test(camera, Path(folder) / 'settings.json', Path(folder) / 'snapshots',
                            ui=ui, clock=lambda: next(ticks))
            self.assertTrue((Path(folder) / 'settings.json').exists())
            self.assertEqual(len(list((Path(folder) / 'snapshots').glob('*/green_mask.png'))), 1)
        self.assertEqual(camera.frames, 3)

    def test_timestamp_gap_and_candidate_rate_are_counted(self):
        stats = FrameStats(0, 10)
        stats.add({'SensorTimestamp': 1000000000, 'FrameDuration': 10000}, 'one candidate', 0.002)
        stats.add({'SensorTimestamp': 1030000000, 'FrameDuration': 10000}, 'no candidate', 0.004)
        self.assertEqual(stats.skipped, 2)
        self.assertEqual(stats.one_candidate, 1)
        self.assertEqual(stats.processed, 2)
        self.assertIn('50%', stats.report(1, 110))

    def test_live_keys_save_snapshot_lock_restore_and_cleanup(self):
        camera = FakeCamera()
        ui = FakeUI([ord('s'), ord('p'), ord('l'), ord('a'), ord('q')])
        ticks = iter(i * 0.05 for i in range(200))
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            settings = Path(folder) / 'colour_settings.json'
            snapshots = Path(folder) / 'snapshots'
            run_colour_test(camera, settings, snapshots, ui=ui, clock=lambda: next(ticks))
            self.assertEqual(load_marker_profiles(settings).green, ColourSettings())
            self.assertEqual(len(list(snapshots.glob('*/original.png'))), 1)
        self.assertTrue(camera.stopped)
        self.assertTrue(ui.closed)
        self.assertEqual(camera.released, camera.frames)
        self.assertFalse(camera.controls[0]['AeEnable'])
        self.assertEqual(camera.controls[0]['ExposureTime'], 1000)
        self.assertTrue(camera.controls[1]['AeEnable'])
        self.assertTrue(camera.controls[1]['AwbEnable'])

    def test_lock_preserves_auto_values_despite_slider_rounding(self):
        camera = FakeCamera()
        original = camera.capture_request
        def capture():
            request = original()
            read_metadata = request.get_metadata
            request.get_metadata = lambda: dict(read_metadata(), ExposureTime=8155, AnalogueGain=1.48)
            return request
        camera.capture_request = capture
        ui = FakeUI([ord('l'), -1, ord('s'), ord('q')])
        ticks = iter(i * 0.5 for i in range(100))
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            path = Path(folder) / 'settings.json'
            run_colour_test(camera, path, Path(folder), ui=ui, clock=lambda: next(ticks))
            import json
            saved = json.loads(path.read_text())
            self.assertEqual(saved['controls']['ExposureTime'], 8155)
            self.assertEqual(saved['controls']['AnalogueGain'], 1.48)
        self.assertEqual(len(camera.controls), 1)  # No unsolicited switch to rounded 1.5x.
        self.assertEqual(camera.controls[0]['ExposureTime'], 8155)
        self.assertEqual(camera.controls[0]['AnalogueGain'], 1.48)
        self.assertEqual(ui.sliders['Exposure us'], 8155)
        self.assertEqual(ui.sliders['Gain x10'], 15)

    def test_save_waits_after_manual_change_and_preserves_unmoved_gain(self):
        camera = FakeCamera()
        camera.actual = {'ExposureTime': 8155, 'AnalogueGain': 1.48, 'ColourGains': (1.2, 1.4)}
        original_capture = camera.capture_request
        def capture():
            request = original_capture()
            metadata = request.get_metadata()
            request.get_metadata = lambda: dict(metadata, **camera.actual)
            return request
        def set_controls(controls):
            camera.controls.append(controls)
            camera.actual.update({k: v for k, v in controls.items() if k in camera.actual})
        camera.capture_request = capture
        camera.set_controls = set_controls
        def change_exposure():
            ui.sliders['Exposure us'] = 4000
            return -1
        ui = FakeUI([ord('l'), -1, ord('s'), *([-1] * 10), ord('s'), ord('q')])
        original_key = ui.waitKey
        reads = [0]
        def wait_key(delay):
            reads[0] += 1
            key = original_key(delay)
            return change_exposure() if reads[0] == 2 else key
        ui.waitKey = wait_key
        ticks = iter(i * .05 for i in range(300))
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(output):
            path = Path(folder) / 'settings.json'
            run_colour_test(camera, path, Path(folder), ui=ui, clock=lambda: next(ticks))
            import json
            saved = json.loads(path.read_text())
        self.assertIn('settling', output.getvalue())
        self.assertEqual(saved['controls']['ExposureTime'], 4000)
        self.assertEqual(saved['controls']['AnalogueGain'], 1.48)
        self.assertNotIn('AnalogueGain', camera.controls[1])

    def test_capture_failure_stops_camera_and_closes_windows(self):
        camera = FakeCamera()
        def fail():
            raise RuntimeError('camera disconnected')
        camera.capture_request = fail
        ui = FakeUI([])
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(RuntimeError):
                run_colour_test(camera, Path(folder) / 'settings.json', Path(folder), ui=ui)
        self.assertTrue(camera.stopped)
        self.assertTrue(ui.closed)


if __name__ == '__main__':
    unittest.main()
