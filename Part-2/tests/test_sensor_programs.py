import contextlib
import csv
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from calibrate import point_from_batch, export_calibration, archive_calibration
from wind_sensor import run_sensor, apply_model
from calibration_model import build_model, load_model
from test_sensor_runtime import Camera, setup_fixture
from sensor_runtime import SensorSession


class ProgramTests(unittest.TestCase):
    def test_rejected_or_aborted_batch_cannot_enter_calibration(self):
        bad = {'quality_ok': False, 'aborted': False, 'mean_angle_deg': None}
        with self.assertRaises(ValueError):
            point_from_batch(bad, 2, 'up', 'calibration')
        good = {'quality_ok': True, 'aborted': False, 'mean_angle_deg': 5,
                'std_angle_deg': .1, 'valid_fraction': 1}
        point = point_from_batch(good, 2, 'up', 'validation')
        self.assertEqual(point['role'], 'validation')
        self.assertEqual(point['reference_speed_m_s'], 2)

    def test_export_uses_only_training_and_preserves_validation_report(self):
        setup = setup_fixture()
        points = [dict(mean_angle_deg=a, reference_speed_m_s=s, std_angle_deg=.1,
                       valid_fraction=1, direction='up', role='calibration')
                  for a, s in ((0, 0), (10, 2), (20, 4))]
        points.append(dict(points[1], mean_angle_deg=15, reference_speed_m_s=3.2, role='validation'))
        model = build_model(points, setup['setup_id'], 0)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            report = export_calibration(root / 'run', root / 'current.json', setup, points, model)
            self.assertEqual(report['count'], 1)
            self.assertAlmostEqual(report['rmse_m_s'], .2)
            self.assertEqual(load_model(root / 'current.json', setup['setup_id']).predict(15), 3)
            self.assertTrue((root / 'run' / 'calibration.svg').exists())
            self.assertTrue((root / 'run' / 'points.csv').exists())

    def test_validation_archive_has_exact_model_and_all_summary_rows(self):
        setup = setup_fixture()
        training = [dict(mean_angle_deg=a, reference_speed_m_s=s, std_angle_deg=.1,
                         valid_fraction=1, direction='up', role='calibration')
                    for a, s in ((0, 0), (10, 2), (20, 4))]
        validation = [dict(training[1], role='validation', mean_angle_deg=15,
                           reference_speed_m_s=3.2)]
        model = build_model(training, setup['setup_id'], 7)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            archive_calibration(path, setup, validation, model)
            self.assertEqual(load_model(path / 'calibration.json', setup['setup_id']), model)
            with (path / 'points.csv').open() as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['role'], 'validation')

    def test_invalid_and_out_of_range_never_become_zero_speed(self):
        model = build_model([dict(mean_angle_deg=a, reference_speed_m_s=s, std_angle_deg=.1,
                                 valid_fraction=1, direction='up', role='calibration')
                             for a, s in ((0, 0), (10, 2), (20, 4))], 'setup', 0)
        row = apply_model({'angle_deg': None, 'detection_valid': False, 'status': 'no marker'}, model)
        self.assertIsNone(row['wind_speed_m_s'])
        row = apply_model({'angle_deg': 25, 'detection_valid': True, 'status': 'ok'}, model)
        self.assertIsNone(row['wind_speed_m_s'])
        self.assertEqual(row['status'], 'out of calibration range')
        row = apply_model({'angle_deg': 10, 'detection_valid': True, 'status': 'ok'}, model)
        self.assertEqual(row['wind_speed_m_s'], 2)

    def test_calibration_entry_records_without_manually_entered_speeds(self):
        import calibrate
        import json
        from calibration_timing import FrameEpochClock
        setup = setup_fixture()
        class GuidedCamera(Camera):
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def stop(self):
                pass
        camera = GuidedCamera()
        class Commands:
            answers = iter(['thin acrylic', '1.5'])
            def ask(self, prompt):
                return next(self.answers)
            def poll(self):
                return {1: 'begin zero rest', 4: 'end', 6: 'begin cal point',
                        10: 'end', 12: 'stop'}.get(camera.frames)
        ticks = lambda: camera.frames * 8333000
        epoch = FrameEpochClock(wall_clock_ns=lambda: 1_000_000_000_000 + ticks(), boot_clock_ns=ticks)
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            root = Path(folder)
            with patch.dict(sys.modules, {'picamera2': types.SimpleNamespace(Picamera2=lambda: camera)}):
                with patch('calibrate.load_setup', return_value=setup), \
                     patch('calibrate.start_camera'), \
                     patch('calibrate.RUNS_DIR', root / 'runs'), \
                     patch('calibrate.TerminalCommands', return_value=Commands()), \
                     patch('calibration_recording.FrameEpochClock', return_value=epoch), \
                     patch('calibration_recording.pi_identity', return_value={'boot_id': 'test-pi'}):
                    calibrate.main(preview=False)
            run = next((root / 'runs').iterdir())
            self.assertEqual(json.loads((run / 'run.json').read_text())['sheet']['thickness_mm'], 1.5)
            with (run / 'readings.csv').open() as handle:
                self.assertEqual(len(list(csv.DictReader(handle))), 12)
            self.assertFalse((run / 'calibration.json').exists())

    def test_disk_close_failure_does_not_report_successful_save(self):
        setup = setup_fixture()
        model = build_model([dict(mean_angle_deg=a, reference_speed_m_s=s, std_angle_deg=.1,
                                 valid_fraction=1, direction='up', role='calibration')
                             for a, s in ((0, 0), (10, 2), (20, 4))], setup['setup_id'], -5)
        camera = Camera()
        real_open = Path.open
        class FailedClose:
            def __init__(self, handle):
                self.handle = handle
            def __enter__(self):
                return self.handle
            def __exit__(self, *args):
                self.handle.close()
                raise OSError('simulated disk flush failure')
        def open_path(path, *args, **kwargs):
            handle = real_open(path, *args, **kwargs)
            return FailedClose(handle) if path.name == 'readings.csv' else handle
        original = SensorSession.read
        def interrupt(session, baseline=None):
            if camera.frames == 1:
                raise KeyboardInterrupt
            return original(session, baseline)
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(output):
            with patch('wind_sensor.SensorSession.read', new=interrupt):
                with patch.object(Path, 'open', new=open_path):
                    with self.assertRaises(OSError):
                        run_sensor(camera, setup, model, Path(folder), preview=False)
        self.assertNotIn('Saved 1 readings', output.getvalue())
        self.assertIn('persisted count unknown', output.getvalue())

    def test_live_log_stays_readable_on_interrupt(self):
        setup = setup_fixture()
        model = build_model([dict(mean_angle_deg=a, reference_speed_m_s=s, std_angle_deg=.1,
                                 valid_fraction=1, direction='up', role='calibration')
                             for a, s in ((0, 0), (10, 2), (20, 4))], setup['setup_id'], -5)
        camera = Camera()
        original = SensorSession.read
        def interrupted(session, baseline=None):
            if camera.frames == 4:
                raise KeyboardInterrupt
            return original(session, baseline)
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            with patch('wind_sensor.SensorSession.read', new=interrupted):
                path = run_sensor(camera, setup, model, Path(folder), preview=False)
            with path.open() as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 4)
            self.assertAlmostEqual(float(rows[0]['wind_speed_m_s']), 1, delta=1e-5)
            self.assertTrue((path.parent / 'setup.json').exists())


if __name__ == '__main__':
    unittest.main()
