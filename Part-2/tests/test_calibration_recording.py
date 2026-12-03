"""Continuous capture must retain transitions but mark only explicit steady windows."""
import contextlib
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from calibration_recording import WindowRecorder, run_recording
from calibration_timing import FrameEpochClock
from test_sensor_runtime import Camera, setup_fixture

SHEET = dict(name='thin acrylic', width_mm=70, height_mm=60, thickness_mm=1.5)


class RecordingTests(unittest.TestCase):
    def test_window_markers_are_independent_from_raw_samples(self):
        stream = io.StringIO()
        windows = WindowRecorder(stream)
        windows.begin('zero', 'rest', 100)
        windows.end(110)
        windows.begin('cal', 'point_1', 120)
        windows.end(130)
        windows.begin('val', 'check_1', 140)
        windows.stop()
        rows = list(csv.DictReader(io.StringIO(stream.getvalue())))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1], dict(name='point_1', role='cal', start_epoch='120.0', end_epoch='130.0'))
        self.assertEqual(rows[2]['end_epoch'], '')

    def test_window_order_names_and_roles_are_checked(self):
        windows = WindowRecorder(io.StringIO())
        with self.assertRaisesRegex(ValueError, 'zero'):
            windows.begin('cal', 'first', 1)
        windows.begin('zero', 'rest', 1)
        with self.assertRaisesRegex(ValueError, 'active'):
            windows.begin('cal', 'point', 2)
        with self.assertRaisesRegex(ValueError, 'after'):
            windows.end(1)
        windows.end(10)
        for role, name, when in (('zero', 'again', 12), ('cal', 'rest', 12),
                                 ('wrong', 'point', 12), ('cal', 'point', 9)):
            with self.subTest(role=role, name=name), self.assertRaises(ValueError):
                windows.begin(role, name, when)

    def record(self, root, interrupt=False):
        camera = Camera()
        ticks = lambda: round(camera.frames * .008333 * 1e9)
        epoch = FrameEpochClock(wall_clock_ns=lambda: 1_000_000_000_000 + ticks(),
                                boot_clock_ns=ticks)
        commands = {1: 'begin zero rest', 4: 'end', 6: 'begin cal low',
                    10: 'end', 12: 'begin val check', 14: 'stop'}
        def poll():
            if interrupt and camera.frames == 8:
                raise KeyboardInterrupt
            return commands.get(camera.frames)
        return run_recording(camera, setup_fixture(), SHEET, root, preview=False,
                             command_source=poll, epoch_clock=epoch,
                             identity=dict(boot_id='test-pi', hostname='test-pi'))

    def test_continuous_csv_includes_unmarked_frames_and_sheet_snapshot(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            run = self.record(Path(folder))
            with (run / 'readings.csv').open() as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 14)
            self.assertTrue(all(float(row['frame_epoch_s']) > 1000 for row in rows))
            self.assertTrue(all(row['angle_deg'] == '' for row in rows))
            metadata = json.loads((run / 'run.json').read_text())
            self.assertEqual(metadata['sheet'], SHEET)
            self.assertEqual(metadata['state'], 'complete')
            self.assertEqual(metadata['sample_count'], 14)
            self.assertEqual(metadata['pi_boot_id'], 'test-pi')
            self.assertTrue((run / 'setup.json').exists())
            with (run / 'windows.csv').open() as handle:
                self.assertEqual([r['role'] for r in csv.DictReader(handle)], ['zero', 'cal', 'val'])

    def test_interrupt_keeps_rows_and_unfinished_window(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            run = self.record(Path(folder), interrupt=True)
            with (run / 'readings.csv').open() as handle:
                self.assertEqual(len(list(csv.DictReader(handle))), 8)
            with (run / 'windows.csv').open() as handle:
                self.assertEqual(list(csv.DictReader(handle))[-1]['end_epoch'], '')
            self.assertEqual(json.loads((run / 'run.json').read_text())['state'], 'interrupted')

    def test_invalid_sheet_is_rejected_before_creating_a_run(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, 'thickness'):
                run_recording(Camera(), setup_fixture(), dict(SHEET, thickness_mm=0), Path(folder), preview=False)
            self.assertEqual(list(Path(folder).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
