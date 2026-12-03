"""Exposure timing and computer-clock alignment; all times here are synthetic."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from calibration_timing import FrameEpochClock, measure_clock_offset, load_alignment


def clock_check(laptop=90.0, offset=2.0, uncertainty=.01, boot='test-pi-boot'):
    return dict(schema_version=1, laptop_epoch_s=laptop, pi_epoch_s=laptop + offset,
                pi_minus_laptop_s=offset, uncertainty_s=uncertainty,
                pi_boot_id=boot, pi_hostname='test-pi')


class TimingTests(unittest.TestCase):
    def alignment(self, before=None, after=None, start=100, end=120):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / 'before.json', Path(folder) / 'after.json']
            for path, value in zip(paths, (before or clock_check(), after or clock_check(130))):
                path.write_text(json.dumps(value))
            return load_alignment(*paths, start, end, pi_boot_id='test-pi-boot')

    def test_exposure_is_mapped_from_boot_clock_not_frame_receipt(self):
        clock = FrameEpochClock(wall_clock_ns=lambda: 1_000_000_000_000,
                                boot_clock_ns=lambda: 10_000_000_000)
        self.assertEqual(clock.to_epoch(9_000_000_000), 999.0)
        self.assertEqual(clock.anchor['offset_ns'], 990_000_000_000)

    def test_wall_clock_step_is_rejected_without_moving_exposure_origin(self):
        wall = [1_000_000_000_000]
        clock = FrameEpochClock(wall_clock_ns=lambda: wall[0], boot_clock_ns=lambda: 10_000_000_000)
        wall[0] += 200_000_000
        with self.assertRaisesRegex(ValueError, 'clock.*step'):
            clock.sample_anchor()
        self.assertEqual(clock.to_epoch(9_000_000_000), 999)

    def test_alignment_subtracts_pi_minus_laptop_offset(self):
        aligned = self.alignment()
        self.assertEqual(aligned.camera_to_reference(102), 100)

    def test_small_offset_drift_is_interpolated(self):
        aligned = self.alignment(after=clock_check(130, offset=2.08))
        # Halfway between Pi epochs 92 and 132.08, offset is 2.04.
        self.assertAlmostEqual(aligned.camera_to_reference(112.04), 110)

    def test_bad_clock_evidence_blocks_pairing(self):
        cases = [
            (clock_check(101), clock_check(130), 'bracket'),
            (clock_check(), clock_check(110), 'bracket'),
            (clock_check(uncertainty=.251), clock_check(130), 'uncertainty'),
            (clock_check(), clock_check(130, offset=2.11), 'drift'),
            (clock_check(), clock_check(130, boot='other-pi'), 'boot'),
            (dict(clock_check(), pi_minus_laptop_s=float('nan')), clock_check(130), 'finite'),
            (dict(clock_check(), pi_epoch_s=999), clock_check(130), 'inconsistent'),
        ]
        for before, after, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.alignment(before, after)

    def test_best_round_trip_is_selected_and_all_trials_retained(self):
        wall = iter([100., 100.2, 101., 101.02])
        monotonic = iter([0., .2, 1., 1.02])
        replies = iter([dict(epoch_s=102.1, boot_id='pi', hostname='pi'),
                        dict(epoch_s=103.01, boot_id='pi', hostname='pi')])
        check = measure_clock_offset(lambda: next(replies), lambda: next(wall), trials=2,
                                     monotonic_clock=lambda: next(monotonic))
        self.assertAlmostEqual(check['pi_minus_laptop_s'], 2)
        self.assertAlmostEqual(check['uncertainty_s'], .01)
        self.assertEqual(len(check['trials']), 2)

    def test_network_failure_is_not_a_zero_offset(self):
        def unavailable():
            raise OSError('SSH unavailable')
        with self.assertRaisesRegex(OSError, 'SSH unavailable'):
            measure_clock_offset(unavailable)

    def test_laptop_clock_step_during_probe_is_rejected(self):
        wall = iter([100., 102.])
        mono = iter([0., .01])
        with self.assertRaisesRegex(ValueError, 'clock.*step'):
            measure_clock_offset(lambda: dict(epoch_s=102, boot_id='pi', hostname='pi'),
                                 lambda: next(wall), trials=1, monotonic_clock=lambda: next(mono))

    def test_runtime_exposes_exposure_and_receipt_times_separately(self):
        from sensor_runtime import SensorSession
        from test_sensor_runtime import Camera, setup_fixture
        clock = FrameEpochClock(wall_clock_ns=lambda: 1_000_000_000_000,
                                boot_clock_ns=lambda: 10_000_000_000)
        session = SensorSession(Camera(), setup_fixture(), epoch_clock=clock)
        row, _, _ = session.read()
        self.assertAlmostEqual(row['frame_epoch_s'], 990.007333)
        self.assertEqual(row['sensor_timestamp_ns'], 8333000)
        self.assertEqual(row['exposure_us'], 1000)
        self.assertGreater(row['host_epoch_s'], row['frame_epoch_s'])

    def test_exposure_start_uses_each_frames_actual_exposure(self):
        from sensor_runtime import SensorSession
        from test_sensor_runtime import Camera, setup_fixture
        class ExposureCamera(Camera):
            def capture_request(self):
                request = super().capture_request()
                get = request.get_metadata
                request.get_metadata = lambda: dict(get(), ExposureTime=8000 if self.frames == 1 else 3000)
                return request
        clock = FrameEpochClock(wall_clock_ns=lambda: 1_000_000_000_000,
                                boot_clock_ns=lambda: 10_000_000_000)
        session = SensorSession(ExposureCamera(), setup_fixture(), epoch_clock=clock)
        first, _, _ = session.read()
        second, _, _ = session.read()
        self.assertAlmostEqual(first['frame_epoch_s'], 990.000333)
        self.assertAlmostEqual(second['frame_epoch_s'], 990.013666)

    def test_ssh_probe_rejects_destinations_that_are_options_or_commands(self):
        from check_calibration_clocks import SshClockProbe
        for target in ('-oProxyCommand=bad', 'pi@host;echo bad', 'pi@host\ncommand', ''):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, 'destination'):
                SshClockProbe(target)

    def test_missing_ssh_reports_failure(self):
        from check_calibration_clocks import SshClockProbe
        with patch('check_calibration_clocks.subprocess.Popen', side_effect=FileNotFoundError('ssh missing')):
            with self.assertRaisesRegex(OSError, 'ssh missing'):
                with SshClockProbe('pi@example.local'):
                    pass

    def test_probe_exchanges_real_pipe_messages_and_closes_its_process(self):
        from check_calibration_clocks import SshClockProbe
        real_popen = subprocess.Popen
        processes = []
        def transport(argv, **kwargs):
            self.assertEqual(argv[-2], 'pi@example.local')
            server = ('import json,sys,time\nfor line in sys.stdin:\n'
                      ' print(json.dumps(dict(epoch_s=time.time(), boot_id="test-boot", hostname="pi")), flush=True)\n')
            process = real_popen([sys.executable, '-u', '-c', server], **kwargs)
            processes.append(process)
            return process
        with patch('check_calibration_clocks.subprocess.Popen', side_effect=transport):
            with SshClockProbe('pi@example.local') as exchange:
                exchange()  # Warm up the simulated external transport.
                measured = measure_clock_offset(exchange)
        self.assertEqual(measured['pi_boot_id'], 'test-boot')
        self.assertEqual(len(measured['trials']), 8)
        self.assertLess(abs(measured['pi_minus_laptop_s']), .1)
        self.assertIsNotNone(processes[0].poll())

    def test_wrong_laptop_clock_checks_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'laptop'):
            self.alignment(dict(clock_check(), laptop_hostname='laptop-A'),
                           dict(clock_check(130), laptop_hostname='laptop-B'))


if __name__ == '__main__':
    unittest.main()
