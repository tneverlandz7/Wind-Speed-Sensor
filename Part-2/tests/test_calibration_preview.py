"""Preview must keep updating while terminal input is pending, on the main thread."""
import contextlib
import io
import os
import tempfile
from unittest.mock import patch
import sys
import threading
import unittest
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from calibration_preview import CalibrationPreview
from sensor_runtime import SensorSession
from test_patch_pipeline import PatchCamera, patch_image, ROI, PIVOT
from sensor_setup import build_tracking_setup
from colour_processing import ColourSettings


class PreviewUI:
    def __init__(self, on_wait):
        self.on_wait = on_wait
        self.shown = []
        self.threads = []
        self.closed = False

    def imshow(self, window, image):
        self.shown.append(image.copy())
        self.threads.append(threading.current_thread())

    def waitKey(self, delay):
        return self.on_wait()

    def getWindowProperty(self, *args):
        return 1

    def destroyAllWindows(self):
        self.closed = True


class CalibrationPreviewTests(unittest.TestCase):
    def test_recording_commands_poll_without_blocking_or_losing_pasted_lines(self):
        from calibration_preview import TerminalCommands
        read_fd, write_fd = os.pipe()
        try:
            with os.fdopen(read_fd, 'r') as stream:
                commands = TerminalCommands(stream)
                self.assertIsNone(commands.poll())
                os.write(write_fd, b'begin zero rest\nend\n')
                self.assertEqual(commands.poll(), 'begin zero rest')
                self.assertEqual(commands.poll(), 'end')
                self.assertIsNone(commands.poll())
                os.close(write_fd)
                write_fd = None
                with self.assertRaises(EOFError):
                    commands.poll()
        finally:
            if write_fd is not None:
                os.close(write_fd)

    def session(self):
        camera = PatchCamera()
        setup = build_tracking_setup(ROI, PIVOT, ColourSettings(), camera.controls)
        return SensorSession(camera, setup)

    def test_terminal_wait_updates_video_and_returns_text_without_background_gui(self):
        read_fd, write_fd = os.pipe()
        count = [0]
        def wait_key():
            count[0] += 1
            if count[0] == 3:
                os.write(write_fd, b'3.2\nnext\n')
            return -1
        ui = PreviewUI(wait_key)
        ticks = iter(i * .2 for i in range(100))
        session = self.session()
        try:
            with os.fdopen(read_fd, 'r') as stream, contextlib.redirect_stdout(io.StringIO()):
                preview = CalibrationPreview(session, ui=ui, input_stream=stream, clock=lambda: next(ticks))
                self.assertEqual(preview('Reference speed: '), '3.2')
                self.assertEqual(preview('Next: '), 'next')
            self.assertGreaterEqual(len(ui.shown), 3)
            self.assertTrue(all(t is threading.current_thread() for t in ui.threads))
            self.assertTrue(session.report_performance)
            self.assertEqual(ui.shown[0].shape[1], 900)
        finally:
            os.close(write_fd)

    def test_q_during_terminal_prompt_exits_and_restores_statistics(self):
        read_fd, write_fd = os.pipe()
        ui = PreviewUI(lambda: ord('q'))
        session = self.session()
        try:
            with os.fdopen(read_fd, 'r') as stream, contextlib.redirect_stdout(io.StringIO()):
                preview = CalibrationPreview(session, ui=ui, input_stream=stream)
                with self.assertRaises(KeyboardInterrupt):
                    preview('Wait for settling: ')
            self.assertTrue(session.report_performance)
            self.assertGreater(len(ui.shown), 0)
        finally:
            os.close(write_fd)

    def test_batch_keeps_window_open_before_next_terminal_prompt(self):
        from sensor_runtime import collect_batch
        session = self.session()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            with patch('sensor_runtime.cv2.imshow'), \
                 patch('sensor_runtime.cv2.waitKey', return_value=ord('q')), \
                 patch('sensor_runtime.cv2.destroyAllWindows') as close:
                summary = collect_batch(session, Path(folder) / 'batch.csv',
                                        keep_preview_open=True)
            self.assertTrue(summary['aborted'])
            close.assert_not_called()

    def test_main_rejects_piped_answers_before_mixing_input_readers(self):
        import calibrate
        with patch('calibrate.sys.stdin', io.StringIO('n\nZERO\n')):
            with self.assertRaisesRegex(ValueError, 'interactive'):
                calibrate.main()

    def test_terminal_eof_ends_prompt_without_hanging(self):
        read_fd, write_fd = os.pipe()
        os.close(write_fd)
        with os.fdopen(read_fd, 'r') as stream, contextlib.redirect_stdout(io.StringIO()):
            preview = CalibrationPreview(self.session(), ui=PreviewUI(lambda: -1), input_stream=stream)
            with self.assertRaises(EOFError):
                preview('Input: ')


if __name__ == '__main__':
    unittest.main()
