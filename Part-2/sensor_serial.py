"""Serial output for the Wind Tunnel Logger."""

from collections import deque
from contextlib import contextmanager
import math
import threading
import time


PORT = '/dev/ttyAMA0'
BAUD = 115200
RATE_HZ = 200
MAX_SAMPLE_AGE_S = 1.0
MAX_INTERPOLATION_GAP_S = 0.30


def open_port():
    try:
        import serial
    except ImportError as error:
        raise OSError('PySerial is required. Install python3-serial in the Pi environment.') from error
    return serial.Serial(PORT, BAUD, write_timeout=1)


def encode_reading(speed, uncertainty):
    return f'{speed:.3f},{uncertainty:.3f}\n'.encode('ascii')


class LiveSender:
    def __init__(self, port, uncertainty, *, interpolation_delay_s=0.0):
        if not math.isfinite(interpolation_delay_s) or interpolation_delay_s < 0:
            raise ValueError('Serial interpolation delay must be finite and nonnegative.')
        self.port = port
        self.uncertainty = uncertainty
        self.interpolation_delay_s = interpolation_delay_s
        self.samples = deque()
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def publish(self, speed):
        with self.lock:
            if speed is None:
                self.samples.clear()
                return
            timestamp = time.monotonic()
            if not self.interpolation_delay_s or (
                self.samples and timestamp - self.samples[-1][0] > MAX_INTERPOLATION_GAP_S
            ):
                self.samples.clear()
            if self.samples and timestamp == self.samples[-1][0]:
                self.samples.pop()
            self.samples.append((timestamp, speed))
            # Keep one sample at or before the earliest delayed time we can send.
            while len(self.samples) > 2 and self.samples[1][0] <= timestamp - self.interpolation_delay_s:
                self.samples.popleft()

    def _speed_at(self, now):
        with self.lock:
            if not self.samples:
                return None
            latest_at, latest_speed = self.samples[-1]
            if not self.interpolation_delay_s:
                return latest_speed if now - latest_at <= MAX_SAMPLE_AGE_S else None
            if len(self.samples) < 2 or now - latest_at > MAX_INTERPOLATION_GAP_S:
                return None

            target = now - self.interpolation_delay_s
            if target < self.samples[0][0]:
                return None
            if target >= latest_at:
                return latest_speed

            while len(self.samples) > 2 and self.samples[1][0] <= target:
                self.samples.popleft()
            (left_at, left_speed), (right_at, right_speed) = self.samples[0], self.samples[1]
            fraction = (target - left_at) / (right_at - left_at)
            return left_speed + fraction * (right_speed - left_speed)

    def send(self):
        period = 1 / RATE_HZ
        deadline = time.monotonic()
        try:
            while not self.stop.is_set():
                speed = self._speed_at(time.monotonic())
                if speed is not None:
                    self.port.write(encode_reading(speed, self.uncertainty))
                deadline += period
                now = time.monotonic()
                if deadline < now:
                    deadline = now + period
                self.stop.wait(deadline - now)
        except OSError as error:
            print(f'Serial output stopped: {error}', flush=True)


@contextmanager
def live_serial(uncertainty, *, interpolation_delay_s=0.0):
    try:
        port = open_port()
    except OSError as error:
        print(f'Serial unavailable: {error}. Continuing with local measurements.')
        yield None
        return

    with port:
        print(f'Serial output on {PORT} at {RATE_HZ} Hz. Uncertainty {uncertainty:.3f} m/s.')
        sender = LiveSender(port, uncertainty, interpolation_delay_s=interpolation_delay_s)
        if interpolation_delay_s:
            print(f'Serial speed interpolation enabled with {interpolation_delay_s * 1000:g} ms delay.')
        else:
            print('Serial output repeats the latest reading with no interpolation delay.')
        thread = threading.Thread(target=sender.send, name='wind-sensor-serial')
        thread.start()
        try:
            yield sender.publish
        finally:
            sender.stop.set()
            thread.join()
