"""Live two-plate wind sensor. Run on the Pi desktop: python wind_sensor.py."""

import csv
import time

import cv2

from calibration_timing import FrameEpochClock
from plate_calibration import load_bundle, save_bundle
from sensor_config import SETUP_PATH, MODEL_PATH, RUNS_DIR, load_setup, write_json
from sensor_runtime import (CSV_FIELDS, MODEL_FIELDS, WINDOW, SensorSession, apply_plate_models,
                            check_session_zero, new_run_folder, render_observation, start_camera)

# Set False to measure without desktop drawing overhead; stop with Ctrl+C.
SHOW_PREVIEW = True


def run_sensor(camera, setup, bundle, runs_dir=RUNS_DIR, preview=True, *, epoch_clock=None):
    curves = bundle['curves']
    zero_ready = {plate: check_session_zero(setup, bundle, curve) for plate, curve in curves.items()}
    baselines = {plate: curve.baseline_angle for plate, curve in curves.items()}
    folder = new_run_folder(runs_dir, 'measurement')
    write_json(folder / 'setup.json', setup)
    save_bundle(folder / 'calibration.json', bundle)
    path = folder / 'readings.csv'
    session = SensorSession(camera, setup, epoch_clock=epoch_clock)
    print(f'Logging to {path}')
    print(f"CROPPING {'ON' if setup['crop_enabled'] else 'OFF'}: ROI={setup['session_geometry']['roi']}")
    print('Reporting each enabled plate independently; hidden/uncertain plates show no speed.')
    display_at = last_status_at = 0
    count = 0
    closed_cleanly = False
    fields = CSV_FIELDS + MODEL_FIELDS
    try:
        with path.open('x', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            while True:
                row, frame, result = session.read(baselines)
                row = apply_plate_models(row, curves, setup['enabled'], zero_ready)
                writer.writerow(row)
                count += 1
                if count % 60 == 0:
                    handle.flush()
                now = time.monotonic()
                if now - last_status_at >= 1:
                    last_status_at = now
                    parts = []
                    for plate in ('thin', 'thick'):
                        speed = row[plate + '_wind_speed_m_s']
                        value = '--' if speed is None else f'{speed:.3f} m/s'
                        status = row[plate + '_model_status']
                        parts.append(f'{plate}: {value} ({status})')
                    print(' | '.join(parts))
                if preview and now >= display_at:
                    display_at = now + 0.1
                    cv2.imshow(WINDOW, render_observation(frame, result, setup, row, session.last_report))
                    if cv2.waitKey(1) & 0xFF == ord('q'):
                        break
                    if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) == 0:
                        break
        closed_cleanly = True
    except KeyboardInterrupt:
        closed_cleanly = True
        print('\nMeasurement stopped.')
    finally:
        if preview:
            cv2.destroyAllWindows()
        if closed_cleanly:
            print(f'Saved {count} readings; estimated skipped frames: {session.total_skipped}')
        else:
            print(f'Partial log at {path}; {count} rows attempted, persisted count unknown.')
    return path


def main():
    setup = load_setup(SETUP_PATH)
    bundle = load_bundle(MODEL_PATH, setup, keep_compatible=True)
    ready = [plate for plate in ('thin', 'thick') if plate in bundle['curves'] and setup['enabled'][plate]]
    if not ready:
        raise ValueError('No enabled plate has a calibration curve. Run calibration first.')
    print(f"Setup {setup['setup_id'][:12]} | enabled calibrated plates: {', '.join(ready)}")
    print('Check that the same assembly, markers, camera alignment and lighting are installed.')
    print('If physical geometry moved, repeat setup and calibration. This software cannot detect every change.')
    from picamera2 import Picamera2
    with Picamera2() as camera:
        try:
            start_camera(camera, setup)
            run_sensor(camera, setup, bundle, preview=SHOW_PREVIEW, epoch_clock=FrameEpochClock())
        finally:
            camera.stop()
            cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt) as error:
        print(f'Wind sensor stopped: {error}')
