"""Serial output for the Wind Tunnel Logger."""

from contextlib import contextmanager
import threading
import time


PORT = '/dev/ttyAMA0'
BAUD = 115200
RATE_HZ = 200
MAX_SAMPLE_AGE_S = 1.0


def open_port():
    try:
        import serial
    except ImportError as error:
        raise OSError('PySerial is required. Install python3-serial in the Pi environment.') from error
    return serial.Serial(PORT, BAUD, write_timeout=1)


def encode_reading(speed, uncertainty):
    return f'{speed:.3f},{uncertainty:.3f}\n'.encode('ascii')


class LiveSender:
    def __init__(self, port, uncertainty):
        self.port = port
        self.uncertainty = uncertainty
        self.latest = None
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def publish(self, speed):
        sample = None if speed is None else (time.monotonic(), encode_reading(speed, self.uncertainty))
        with self.lock:
            self.latest = sample

    def send(self):
        period = 1 / RATE_HZ
        deadline = time.monotonic()
        try:
            while not self.stop.is_set():
                with self.lock:
                    sample = self.latest
                if sample is not None and time.monotonic() - sample[0] <= MAX_SAMPLE_AGE_S:
                    self.port.write(sample[1])
                deadline += period
                now = time.monotonic()
                if deadline < now:
                    deadline = now + period
                self.stop.wait(deadline - now)
        except OSError as error:
            print(f'Serial output stopped: {error}', flush=True)


@contextmanager
def live_serial(uncertainty):
    try:
        port = open_port()
    except OSError as error:
        print(f'Serial unavailable: {error}. Continuing with local measurements.')
        yield None
        return

    with port:
        print(f'Serial output on {PORT} at {RATE_HZ} Hz. Uncertainty {uncertainty:.3f} m/s.')
        sender = LiveSender(port, uncertainty)
        thread = threading.Thread(target=sender.send, name='wind-sensor-serial')
        thread.start()
        try:
            yield sender.publish
        finally:
            sender.stop.set()
            thread.join()
