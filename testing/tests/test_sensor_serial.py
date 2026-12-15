from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from wind import sensor_serial
from wind.sensor_serial import LiveSender


def transmit(events, *, delay=0.2, stop_at=140):
    """Run the real sender against a serial port and clock driven by test ticks."""
    received = {}
    clock = SimpleNamespace(now=0.0, tick=0)

    def write(payload):
        received[clock.tick] = (clock.now, payload)

    sender = LiveSender(SimpleNamespace(write=write), 0.5, interpolation_delay_s=delay)

    def publish_at_tick():
        if clock.tick in events:
            sender.publish(events[clock.tick])

    def wait(duration):
        clock.now += duration
        clock.tick += 1
        publish_at_tick()

    sender.stop = SimpleNamespace(is_set=lambda: clock.tick >= stop_at, wait=wait)
    with patch.object(sensor_serial.time, 'monotonic', lambda: clock.now):
        publish_at_tick()
        sender.send()
    return received


class LiveSerialTests(unittest.TestCase):
    def test_serial_interpolates_unevenly_spaced_speeds_at_200_hz(self):
        stream = transmit({0: 2, 20: 4, 50: 7}, stop_at=92)
        self.assertFalse(any(tick in stream for tick in range(40)))
        for tick, line in ((40, b'2.000,0.500\n'), (50, b'3.000,0.500\n'),
                           (60, b'4.000,0.500\n'), (64, b'4.400,0.500\n'),
                           (90, b'7.000,0.500\n')):
            self.assertAlmostEqual(stream[tick][0], tick * .005)
            self.assertEqual(stream[tick][1], line)
        self.assertEqual(set(stream), set(range(40, 92)))

    def test_missing_speed_clears_the_pair_and_zero_speed_can_resume_it(self):
        stream = transmit({0: 1, 20: 2, 48: None, 52: 0, 62: 0}, stop_at=95)
        self.assertIn(47, stream)
        self.assertFalse(any(tick in stream for tick in range(48, 92)))
        self.assertEqual(stream[93][1], b'0.000,0.500\n')

    def test_single_sample_stays_silent_and_late_readings_never_bridge_long_gaps(self):
        self.assertEqual(transmit({0: 2}, stop_at=58), {})
        stream = transmit({0: 2, 20: 4, 90: 8, 110: 10})
        self.assertEqual(stream[70][1], b'4.000,0.500\n')
        self.assertFalse(any(tick in stream for tick in range(81, 130)))
        self.assertEqual(stream[132][1], b'8.200,0.500\n')

    def test_zero_delay_repeats_the_latest_speed_until_it_expires(self):
        stream = transmit({0: 2, 20: 4}, delay=0, stop_at=225)
        self.assertEqual(stream[0][1], b'2.000,0.500\n')
        self.assertEqual(stream[19][1], b'2.000,0.500\n')
        self.assertEqual(stream[20][1], b'4.000,0.500\n')
        self.assertEqual(stream[219][1], b'4.000,0.500\n')
        self.assertNotIn(221, stream)


if __name__ == '__main__':
    unittest.main()
