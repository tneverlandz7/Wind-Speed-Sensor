import csv
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock, MagicMock

from test_sensor_session_v2 import Camera, SingleFrameCamera, assembly, profile_fixture, PlateCurve
from wind import startup
import calibrate
import wind_sensor as live
from wind import sensor_serial as serial


def fixture():
    setup = profile_fixture()
    curve = PlateCurve('thick', setup['plate_ids']['thick'], -95, (2, 5, 8), (2, 5, 8), 2, 8)
    zero = dict(setup_id=setup['setup_id'], mean_angle_deg=-95,
                valid_count=30, valid_fraction=1, std_angle_deg=0)
    bundle = dict(setup_id=setup['setup_id'], plate_ids=setup['plate_ids'],
                  ranges=setup['calibration_ranges'], curves={'thick': curve},
                  zero_evidence={'thick': zero})
    return setup, bundle


class StartupTests(unittest.TestCase):
    def test_shared_preparation_headless_and_cancel(self):
        self.assertIs(live.prepare_run, calibrate.prepare_run)
        setup, _ = fixture()
        with patch('wind.startup.adjust_camera', side_effect=startup.CaptureCancelled), \
             patch('wind.startup.acquire_run_alignment', return_value=setup) as align:
            self.assertIs(live.prepare_run(None, setup, False), setup)
            with self.assertRaises(startup.CaptureCancelled):
                live.prepare_run(None, setup, True)
            align.assert_called_once_with(None, setup, preview=False, run_profiles=None, warn_area_change=False)

    def test_live_serial_uses_green_uncertainty(self):
        setup, bundle = fixture()
        with patch.dict(sys.modules, picamera2=MagicMock()), \
             patch.object(live, 'load_setup', return_value=setup), \
             patch.object(live, 'load_bundle', return_value=bundle), \
             patch.object(live, 'start_camera'), patch.object(live, 'FrameEpochClock'), \
             patch.object(live, 'prepare_run', return_value=setup), \
             patch.object(live, 'run_sensor'), patch.object(live.cv2, 'destroyAllWindows'), \
             patch.object(live, 'live_serial') as output:
            live.main()
            output.assert_called_once_with(0.561, interpolation_delay_s=0.2)
            self.assertEqual(serial.encode_reading(12.4, output.call_args.args[0]), b'12.400,0.561\n')

    def test_live_uses_active_geometry_and_stops_camera(self):
        setup, bundle = fixture()
        camera = Mock()
        with patch.dict(sys.modules, picamera2=SimpleNamespace(Picamera2=Mock(return_value=camera))), \
             patch.object(live, 'load_setup', return_value=setup), \
             patch.object(live, 'load_bundle', return_value=bundle), \
             patch.object(live, 'start_camera'), patch.object(live, 'FrameEpochClock'), \
             patch.object(live, 'prepare_run', return_value=setup) as prep, \
             patch.object(live, 'run_sensor') as run, patch.object(live.cv2, 'destroyAllWindows'):
            camera.__enter__ = Mock(return_value=camera)
            camera.__exit__ = Mock(return_value=False)
            live.main(serial_enabled=False)
            profiles = run.call_args.kwargs['run_profiles']
            prep.assert_called_once_with(camera, setup, preview=True, run_profiles=profiles, warn_area_change=True, allow_sampling=True)
            self.assertIsNotNone(profiles)
            self.assertTrue(run.call_args.kwargs['fixed_references'])
            camera.stop.assert_called_once()


class PerformanceTests(unittest.TestCase):
    def test_live_summary_and_original_csv(self):
        setup, bundle = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = live.run_sensor(SingleFrameCamera(), setup, bundle, tmp, preview=False)
            summary = json.loads((path.parent/'performance.json').read_text())
            self.assertEqual(summary['processed_frames'], 1)
            self.assertEqual(summary['valid_detections'], 1)
            self.assertEqual(summary['serial']['status'], 'offline')
            self.assertEqual(summary['uncertainty_m_s'], 0.561)
            with path.open() as stream:
                self.assertEqual(next(csv.reader(stream)),list(live.CSV_FIELDS + live.MODEL_FIELDS))

    def test_regions_and_timing(self):
        from wind.live_performance import region, Performance, exposure_time
        curve = fixture()[1]['curves']['thick']
        for value, label in [(-1,'ZERO'),(1,'LOW-SPEED ESTIMATE'),(5,'MEASURED RANGE'),(9,'OUT OF RANGE')]:
            row = {'thick_status':'ok','thick_deflection_deg':value,'thick_model_status':'ok' if value<=8 else 'out of calibration range'}
            self.assertEqual(region(row,curve),label)
        row = dict(sensor_timestamp_ns=20_000_000_000,exposure_us=2000,processing_ms=4,
                   thick_status='ok',skipped_frames=3)
        self.assertAlmostEqual(exposure_time(row, 10, 20.01),9.988)
        with self.assertRaises(ValueError):
            exposure_time(row, 10, 18)
        stats = Performance(10)
        stats.add(row, 10.01, .01)
        stats.pause(10.1)
        stats.resume(12.1)
        stats.add(dict(row, thick_status='not_visible', skipped_frames=0),12.15,.02)
        result = stats.summary(12.2)
        self.assertAlmostEqual(result['duration_s'],.2)
        self.assertAlmostEqual(result['processed_fps'],10)
        self.assertEqual(result['skipped_frames'],3)
        self.assertEqual(result['valid_fraction'],.5)
        self.assertEqual(result['processing_p95_ms'],4)


class SenderTests(unittest.TestCase):
    @patch('wind.sensor_serial.time.monotonic')
    def test_explicit_loss_holds_indefinitely_and_recovers_without_bridging(self, clock):
        clock.return_value = 1.0
        sender = serial.LiveSender(Mock(), .5, interpolation_delay_s=.2)
        sender.tracking_lost()
        self.assertIsNone(sender._speed_at(1))
        sender.publish(3, captured_at=1.)
        clock.return_value = 1.1
        sender.publish(5, captured_at=1.1)
        self.assertAlmostEqual(sender._speed_at(1.25),4)
        for tick in range(12,91):
            with patch('wind.sensor_serial.time.monotonic', return_value=tick/10):
                sender.tracking_lost()
        self.assertEqual(sender._speed_at(9),5)
        clock.return_value = 9.
        sender.publish(8, captured_at=9.)
        self.assertEqual(sender._speed_at(9.01),8)
        clock.return_value = 9.1
        sender.publish(9, captured_at=9.1)
        self.assertAlmostEqual(sender._speed_at(9.25),8.5)
        sender.publish(None)
        sender.tracking_lost()
        self.assertIsNone(sender._speed_at(10))

    def test_deadlines_and_short_writes(self):
        clock = SimpleNamespace(now=0.)
        def write(data):
            clock.now += .012
            return len(data) if clock.now < .02 else 0
        sender = serial.LiveSender(SimpleNamespace(write=write), .5)
        sender.stop.wait = lambda seconds: setattr(clock,'now',clock.now+seconds)
        sender.stop.is_set = lambda: clock.now > .07
        with patch('wind.sensor_serial.time.monotonic', lambda: clock.now):
            sender.publish(2)
            sender.send()
            info = sender.stats()
        self.assertEqual(info['write_failures'],1)
        self.assertEqual(info['status'],'failed')
        self.assertEqual(info['writes'],1)
        self.assertEqual(info['missed_deadlines'],2)

    def test_held_serial_readings_are_absent_from_csv(self):
        setup, bundle = fixture()
        camera = Camera()
        sender = serial.LiveSender(Mock(), .5)
        states = []
        def read():
            if camera.released:
                states.append(sender._speed_at(serial.time.monotonic()))
            if camera.released == 3:
                raise KeyboardInterrupt
            camera.frame = assembly()
            if camera.released == 1:
                camera.frame[:,170:] = 0
            if camera.released == 2:
                camera.frame[:,170:] = 0
                camera.frame[130:151,200:241] = (0,255,0)
            return original()
        original = camera.capture_request
        camera.capture_request = read
        with tempfile.TemporaryDirectory() as tmp:
            path = live.run_sensor(camera,setup,bundle,tmp,preview=False,fixed_references=True,publish_speed=sender)
            with path.open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[1]['thick_wind_speed_m_s'],'')
            self.assertEqual(rows[2]['thick_model_status'],'extrapolated')
            self.assertEqual(states[:2], [5., 5.])
            self.assertGreater(states[2], 10)
            self.assertEqual(states[2], float(rows[2]['thick_wind_speed_m_s']))
            self.assertEqual(live.region(rows[2], bundle['curves']['thick']), 'EXTRAPOLATED')

    def test_serial_holds_extrapolated_value_without_clipping(self):
        sender = serial.LiveSender(Mock(), .5)
        sender.publish(12.4)
        sender.tracking_lost()
        sender.port.write.return_value = len(b'12.400,0.500\n')
        sender.stop.wait = lambda seconds: sender.stop.set()
        sender.send()
        sender.port.write.assert_called_once_with(b'12.400,0.500\n')
        self.assertEqual(sender.stats()['held_writes'], 1)
        self.assertEqual(serial.RATE_HZ, 200)

    def test_holding_does_not_count_as_new_measurement(self):
        sender = serial.LiveSender(Mock(), .5)
        sender.publish(0)
        sender.tracking_lost()
        sender.port.write.return_value = len(b'0.000,0.500\n')
        sender.stop.wait = lambda seconds: sender.stop.set()
        sender.send()
        self.assertEqual(sender.stats()['held_writes'],1)
        self.assertEqual(sender.stats()['writes'],1)

    def test_stall_after_continuous_tracking_loss_expires(self):
        sender = serial.LiveSender(Mock(), .5, interpolation_delay_s=.2)
        with patch('wind.sensor_serial.time.monotonic',return_value=1):
            sender.publish(5, captured_at=1)
        for i in range(1,101):
            t = 1+i*.1
            with patch('wind.sensor_serial.time.monotonic',return_value=t):
                sender.tracking_lost()
            self.assertEqual(sender._speed_at(t+.03),5)
        self.assertIsNone(sender._speed_at(t+1.1))

    def test_exit_joins_sender_before_collecting_last_write(self):
        sender = serial.LiveSender(Mock(), .5)
        sender.thread = Mock()
        def finish_write():
            sender.writes += 1
            sender.finished = 2.
        sender.thread.join.side_effect = finish_write
        summary = live.LiveOutput(sender).finish()
        self.assertEqual(summary['writes'],1)
        self.assertEqual(summary['status'],'stopped')

    def test_reset_rate_on_zero(self):
        sender = serial.LiveSender(Mock(), .5)
        output = live.LiveOutput(sender)
        sender.writes = 185
        output.reset_rate()
        sender.writes += 200
        self.assertIn('200.0 Hz',output.report(1))

    def test_warning_and_clearing_after_hold(self):
        sender = serial.LiveSender(Mock(), .5)
        output = live.LiveOutput(sender)
        output.update(dict(thick_status='ok',thick_wind_speed_m_s=4),1,1)
        missing = dict(thick_status='not_visible',thick_wind_speed_m_s=None)
        output.update(missing,1.1,None)
        self.assertFalse(output.warned)
        output.update(missing,1.26,None)
        self.assertTrue(output.warned)
        output.clear()
        output.update(missing,2,None)
        self.assertFalse(output.holding)
        self.assertIsNone(sender._speed_at(2))

    def test_live_extrapolation_reaches_sender_and_holds(self):
        curve = PlateCurve('thick','id',93.,(21.,36.,65.),(4.,6.,9.992),4.,9.992)
        self.assertIsNone(curve.predict(66., measured_only=True))
        sender = serial.LiveSender(Mock(), .5)
        output = live.LiveOutput(sender)
        slope = (9.992**2 - 6**2) / 29
        for angle,expected in [(65,9.992),(65.01,(9.992**2 + .01*slope)**.5),
                               (70,(9.992**2 + 5*slope)**.5),(36,6.)]:
            row = live.apply_plate_models(dict(thick_status='ok',thick_deflection_deg=angle),{'thick':curve})
            output.update(row,1,1)
            self.assertAlmostEqual(sender._speed_at(1),expected)
            if angle == 70:
                output.update(dict(thick_status='missing', thick_wind_speed_m_s=None), 1.1, None)
                self.assertAlmostEqual(sender._speed_at(1.1),expected)
            self.assertEqual(row['thick_deflection_deg'],angle)
        for angle in (None,float('inf'),float('nan')):
            row = live.apply_plate_models(dict(thick_status='ok',thick_deflection_deg=angle),{'thick':curve})
            self.assertIsNone(row['thick_wind_speed_m_s'])

    def test_camera_exception_disarms_sender_and_saves_partial_summary(self):
        setup,bundle = fixture()
        camera = Camera()
        original = camera.capture_request
        def read():
            if camera.released:
                raise OSError('camera disconnected')
            return original()
        camera.capture_request = read
        sender = serial.LiveSender(Mock(),.5)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(OSError,'disconnected'):
                live.run_sensor(camera,setup,bundle,tmp,False,publish_speed=sender)
            summary = json.loads(next(Path(tmp).glob('*/performance.json')).read_text())
            self.assertFalse(summary['closed_cleanly'])
            self.assertTrue(sender.stop.is_set())
            self.assertEqual(summary['measurement_states'],{'MEASURED RANGE':1})

    def test_unavailable_port_and_write_failure(self):
        with patch('wind.sensor_serial.open_port',side_effect=OSError('offline')):
            with serial.live_serial(.5) as output:
                self.assertIsNone(output)
        port = Mock()
        port.write.side_effect = OSError('disconnected')
        sender = serial.LiveSender(port,.5)
        sender.publish(4)
        sender.send()
        self.assertEqual(sender.stats()['status'],'failed')
        self.assertEqual(sender.stats()['writes'],0)

    def test_camera_processing_latency_is_not_serial_stall_time(self):
        sender = serial.LiveSender(Mock(), .5, interpolation_delay_s=.2)
        with patch('wind.sensor_serial.time.monotonic',return_value=.18):
            sender.publish(3,captured_at=0)
        with patch('wind.sensor_serial.time.monotonic',return_value=.34):
            sender.publish(4,captured_at=.16)
        self.assertAlmostEqual(sender._speed_at(.34),3.875)
        self.assertEqual(sender._speed_at(.48),4)
        self.assertIsNone(sender._speed_at(.65))

    def test_stalled_camera_cannot_reactivate_an_expired_speed(self):
        for delay, stall in ((.2,.4),(0,1.1)):
            sender = serial.LiveSender(Mock(),.5,interpolation_delay_s=delay)
            output = live.LiveOutput(sender)
            with patch('wind.sensor_serial.time.monotonic',return_value=1):
                output.update(dict(thick_status='ok',thick_wind_speed_m_s=5),1,1)
            self.assertIsNone(sender._speed_at(1+stall))
            with patch('wind.sensor_serial.time.monotonic',return_value=1+stall):
                output.update(dict(thick_status='not_visible',thick_wind_speed_m_s=None),1+stall,None)
            self.assertFalse(output.holding)
            self.assertIsNone(sender._speed_at(1+stall))
