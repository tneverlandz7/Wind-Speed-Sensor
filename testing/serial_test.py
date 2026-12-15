"""Send synthetic wind readings to the Wind Tunnel Logger during a camera run."""

import argparse
import threading
import time

from wind.sensor_serial import RATE_HZ, encode_reading, open_port

SECONDS_PER_STEP = 5
UNCERTAINTY_M_S = 0.5


def send_test_signal(port, stop):
    """Transmit one 55-second staircase, paced from a monotonic clock."""
    start = time.monotonic()
    lines_per_step = RATE_HZ * SECONDS_PER_STEP
    line = 0
    for speed in range(11):
        payload = encode_reading(speed, UNCERTAINTY_M_S)
        for _ in range(lines_per_step):
            if stop.is_set():
                return
            port.write(payload)
            line += 1
            if stop.wait(max(0.0, start + line / RATE_HZ - time.monotonic())):
                return
    print('Serial test complete. Sent 0 through 10 m/s.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--serial-only', action='store_true', help='Run without the camera or calibration files.'
    )
    args = parser.parse_args()
    if not args.serial_only:
        from wind_sensor import main as run_camera

    stop = threading.Event()
    with open_port() as port:
        if args.serial_only:
            send_test_signal(port, stop)
            return

        sender = threading.Thread(target=send_test_signal, args=(port, stop))
        sender.start()
        try:
            run_camera(serial_enabled=False)
        finally:
            stop.set()
            sender.join()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(f'Serial test stopped: {error}') from error
    except KeyboardInterrupt:
        print('\nSerial test stopped.')
