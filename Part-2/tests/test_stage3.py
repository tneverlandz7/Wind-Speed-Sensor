"""Exercise the live recorder with real angle processing and synthetic camera time."""

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np
import calibrate
from wind import calibration_recording as recording
from wind.window_analysis import read_capture, read_windows
from test_reference_config import profile_fixture
from test_sensor_session_v2 import Camera, Request, RecordingClock


class TimedCamera(Camera):
    def capture_request(self):
        request = Request(self)
        request.get_metadata = lambda: dict(
            SensorTimestamp=101_000_000 + self.released * 10_000_000, ExposureTime=1000, FrameDuration=10000
        )
        return request


class TestClock(RecordingClock):
    def to_epoch(self, timestamp):
        return timestamp / 1e9


def record(folder, commands, camera=None, setup=None, preview=False):
    camera = camera or TimedCamera()
    stream = iter(commands)
    return recording.run_recording(
        camera,
        setup or profile_fixture(),
        dict(name='thick plate', plates={'thick': [70, 60, 3]}),
        Path(folder),
        preview=preview,
        command_source=lambda: next(stream),
        epoch_clock=TestClock(),
        identity={'boot_id': 'test'},
        fixed_references=True,
    )


class StageThreeTests(unittest.TestCase):
    def test_short_commands(self):
        for text, result in [
            ('zero', ('zero', 'thick', 'zero')),
            ('cal 4', ('cal', 'thick', '4')),
            ('val 4_down', ('val', 'thick', '4_down')),
        ]:
            self.assertEqual(recording.parse_recording_command(text), result)
        for text in ('cal', 'val', 'cal 4 up', 'zero 1', 'end x'):
            with self.assertRaises(ValueError):
                recording.parse_recording_command(text)

    def test_recording_preserves_raw_frames_and_half_open_windows(self):
        commands = [
            'zero',
            'cancel',
            'zero',
            'end',
            'zero',
            'end',
            'cal 4',
            'cal overlap',
            'bogus',
            'status',
            'end',
            'cal 4',
            'end',
            'val 4',
            'end',
            'val 4',
            'cancel',
            'help',
            'val 4',
            'end',
            'stop',
        ]
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
            path = record(tmp, commands)
            metadata, _, rows = read_capture(path)
            windows = read_windows(path / 'windows.csv')
            self.assertEqual(len(rows), len(commands))
            self.assertEqual(metadata['state'], 'complete')
            self.assertEqual([w['name'] for w in windows], ['zero', '4', '4_2', '4_3', '4_4'])
            self.assertEqual([w['role'] for w in windows], ['zero', 'cal', 'cal', 'val', 'val'])
            self.assertTrue(all(w['target'] == 'thick' for w in windows))
            self.assertAlmostEqual(windows[1]['start_epoch'], 0.16)
            self.assertAlmostEqual(windows[1]['end_epoch'], 0.20)
            self.assertIn('4/4', out.getvalue())
            self.assertIn('cancelled', out.getvalue())
            self.assertIn('Duplicate zero', out.getvalue())
            self.assertIn('Active', out.getvalue())
            self.assertIn('Unknown', out.getvalue())
            with (path / 'readings.csv').open() as f:
                self.assertTrue(all(r['thick_deflection_deg'] == '' for r in csv.DictReader(f)))

    def test_invalid_frames_short_windows_and_unfinished_stop(self):
        camera = TimedCamera()
        camera.frame[:] = 0
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
            path = record(tmp, ['val a', 'end', 'val b', 'stop'], camera)
            windows = read_windows(path / 'windows.csv', validation_only=True)
            self.assertEqual(len(windows), 2)
            self.assertIsNone(windows[1]['end_epoch'])
            self.assertIn('0/1', out.getvalue())
            self.assertIn('Unfinished', out.getvalue())

    def test_summary_lists_files_and_explains_validation_only(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
            record(tmp, ['val a', 'end', 'stop'])
        self.assertIn('validation-only', out.getvalue())
        for name in ('readings.csv', 'windows.csv', 'setup.json', 'run.json'):
            self.assertIn(name, out.getvalue())

    def test_preview_quit_retains_active_and_completed_windows(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            redirect_stdout(io.StringIO()),
            patch('wind.calibration_recording.cv2.imshow'),
            patch('wind.calibration_recording.cv2.destroyAllWindows'),
            patch('wind.calibration_recording.cv2.getWindowProperty', return_value=1),
            patch('wind.calibration_recording.cv2.waitKey', side_effect=[-1, -1, ord('Q')]),
            patch('wind.calibration_recording.time.monotonic', side_effect=iter(range(100))),
        ):
            run = record(tmp, ['zero', 'end', 'cal 2'], preview=True)
            self.assertEqual(read_capture(run)[0]['state'], 'interrupted')
            finished, partial = read_windows(run / 'windows.csv')
            self.assertIsNotNone(finished['end_epoch'])
            self.assertIsNone(partial['end_epoch'])

    def test_wrapped_mean_population_sd_and_missing(self):
        stats = recording.WindowStats()
        for angle in (179, None, -179):
            stats.add(
                dict(
                    thick_reference_angle_deg=angle, thick_status='ok' if angle else 'missing', skipped_frames=2
                )
            )
        self.assertEqual(stats.total, 3)
        self.assertEqual(stats.valid, 2)
        self.assertEqual(stats.skipped, 6)
        self.assertAlmostEqual(abs(stats.mean), 180)
        self.assertAlmostEqual(stats.sd, 1)
        self.assertIn('66.7%', stats.text())

    def test_camera_retry_relocks_only_snapshot(self):
        original = profile_fixture()
        original['zero_checks'] = {'thick': {'setup_id': original['setup_id']}}
        before = json.dumps(original)
        controls = dict(original['controls'], ExposureTime=2000)
        with (
            patch('wind.startup.adjust_camera', return_value=controls),
            patch(
                'wind.startup.acquire_run_alignment',
                side_effect=[ValueError('missing'), ValueError('missing'), None],
            ) as align,
            patch('builtins.input', side_effect=['', 'b']),
        ):
            calibrate.prepare_run(None, original, True)
        active = align.call_args.args[1]
        self.assertEqual(active['controls'], controls)
        self.assertNotEqual(active['setup_id'], original['setup_id'])
        self.assertEqual(active['plate_ids'], original['plate_ids'])
        self.assertNotIn('zero_checks', active)
        self.assertEqual(json.dumps(original), before)
        with tempfile.TemporaryDirectory() as tmp:
            path = record(tmp, ['stop'], setup=active)
            self.assertEqual(read_capture(path)[1]['controls']['ExposureTime'], 2000)

    def test_preview_reports_stats_without_mutating_measurements(self):
        from wind.calibration_preview import recording_preview

        frame = np.zeros((800, 900, 3), np.uint8)
        stats = recording.WindowStats()
        image = recording_preview(frame, stats, 119.5, 2.34, 7)
        self.assertGreater(image.shape[0], 800)
        self.assertTrue(np.any(image))
        self.assertFalse(np.any(frame))
