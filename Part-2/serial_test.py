"""Send synthetic wind readings to the Wind Tunnel Logger during a camera run."""

import argparse
import threading
import time


PORT = '/dev/ttyAMA0'
BAUD = 115200
RATE_HZ = 200
SECONDS_PER_STEP = 5
UNCERTAINTY_M_S = 0.5


def send_test_signal(port, stop):
    """Transmit one 55-second staircase, paced from a monotonic clock."""
    start = time.monotonic()
    lines_per_step = RATE_HZ * SECONDS_PER_STEP
    line = 0
    for speed in range(11):
        payload = f'{speed:.3f},{UNCERTAINTY_M_S:.3f}\n'.encode('ascii')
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
    parser.add_argument('--serial-only', action='store_true', help='Run without the camera or calibration files.')
    args = parser.parse_args()
    try:
        import serial
    except ImportError as error:
        raise SystemExit('PySerial is required. Activate the Pi environment or install python3-serial.') from error

    if not args.serial_only:
        from wind_sensor import main as run_camera

    stop = threading.Event()
    with serial.Serial(PORT, BAUD, write_timeout=1) as port:
        if args.serial_only:
            send_test_signal(port, stop)
            return

        sender = threading.Thread(target=send_test_signal, args=(port, stop))
        sender.start()
        try:
            run_camera()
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
