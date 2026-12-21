"""Serial output for the Wind Tunnel Logger."""

import math
import threading
import time
from collections import deque
from contextlib import contextmanager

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
        self.thread = None
        self.last_frame = None
        self.holding = self.recovering = False
        self.started = self.finished = None
        self.writes = self.held_writes = self.missed = self.unavailable = self.failures = 0

    def __call__(self, speed):
        self.publish(speed)

    def _expire_stall(self, now):
        timeout = (
            MAX_SAMPLE_AGE_S
            if self.holding or not self.interpolation_delay_s
            else MAX_INTERPOLATION_GAP_S
        )
        if self.last_frame is not None and now - self.last_frame > timeout:
            self.samples.clear()
            self.holding = self.recovering = False

    def tracking_lost(self):
        """Only an explicit marker loss can hold a value indefinitely."""
        with self.lock:
            now = time.monotonic()
            self._expire_stall(now)
            self.last_frame = now
            self.holding = bool(self.samples)
            return self.holding

    def publish(self, speed, *, captured_at=None):
        with self.lock:
            if speed is None:
                self.samples.clear()
                self.holding = self.recovering = False
                return
            # Receipt time detects a stalled producer. Exposure time locates the sample.
            received = time.monotonic()
            self._expire_stall(received)
            self.last_frame = received
            timestamp = self.last_frame if captured_at is None else captured_at
            if not math.isfinite(timestamp) or not math.isfinite(speed):
                raise ValueError('Invalid serial reading or timestamp.')
            if self.holding:
                self.samples.clear()
                self.holding = False
                self.recovering = True
            if self.samples:
                gap = timestamp - self.samples[-1][0]
                if gap < 0:
                    raise ValueError('Camera measurement timestamp went backwards.')
                if gap > MAX_INTERPOLATION_GAP_S or not self.interpolation_delay_s:
                    self.samples.clear()
                    self.recovering = False
                elif gap == 0:
                    self.samples.pop()
            self.samples.append((timestamp, speed))
            while len(self.samples) > 2 and self.samples[1][0] <= timestamp - self.interpolation_delay_s:
                self.samples.popleft()

    def _speed_at(self, now):
        with self.lock:
            return self._sample(now)[0]

    def _sample(self, now):
        """Read a speed and whether it was held. Caller owns the lock."""
        self._expire_stall(now)
        if not self.samples:
            return None, False
        latest_at, latest_speed = self.samples[-1]
        if self.holding:
            return latest_speed, True
        if not self.interpolation_delay_s:
            return latest_speed, False
        target = now - self.interpolation_delay_s
        if len(self.samples) < 2 or target < self.samples[0][0]:
            if self.recovering:
                return self.samples[0][1], True
            return None, False
        self.recovering = False
        if target >= latest_at:
            return latest_speed, target > latest_at
        while len(self.samples) > 2 and self.samples[1][0] <= target:
            self.samples.popleft()
        (left_at, left_speed), (right_at, right_speed) = self.samples[0], self.samples[1]
        fraction = (target - left_at) / (right_at - left_at)
        return left_speed + fraction * (right_speed - left_speed), False

    def stats(self):
        with self.lock:
            end = self.finished if self.finished is not None else time.monotonic()
            duration = max(0.0, end - self.started) if self.started is not None else 0.0
            status = 'failed' if self.failures else 'stopped' if self.finished is not None else 'active'
            return dict(
                status=status,
                writes=self.writes,
                held_writes=self.held_writes,
                missed_deadlines=self.missed,
                unavailable_slots=self.unavailable,
                write_failures=self.failures,
                duration_s=duration,
                effective_hz=self.writes / duration if duration else 0.0,
                interpolation_delay_s=self.interpolation_delay_s,
                target_hz=RATE_HZ,
            )

    def shutdown(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join()

    def send(self):
        period = 1 / RATE_HZ
        self.started = deadline = time.monotonic()
        try:
            while not self.stop.is_set():
                with self.lock:
                    speed, held = self._sample(time.monotonic())
                    if speed is None:
                        self.unavailable += 1
                if speed is not None:
                    payload = encode_reading(speed, self.uncertainty)
                    written = self.port.write(payload)
                    if written is not None and written != len(payload):
                        raise OSError('Incomplete serial write')
                    with self.lock:
                        self.writes += 1
                        self.held_writes += int(held)
                deadline += period
                now = time.monotonic()
                if deadline < now:
                    skipped = math.ceil((now - deadline) / period)
                    with self.lock:
                        self.missed += skipped
                    deadline += skipped * period
                self.stop.wait(max(0.0, deadline - now))
        except OSError as error:
            with self.lock:
                self.failures += 1
            print(f'Serial output stopped: {error}', flush=True)
        finally:
            with self.lock:
                self.finished = time.monotonic()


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
        sender.thread = threading.Thread(target=sender.send, name='wind-sensor-serial')
        sender.thread.start()
        try:
            yield sender
        finally:
            sender.shutdown()
