"""Live calibrated wind sensor. Run on the Pi desktop: python wind_sensor.py."""

import csv
import time

import cv2

from calibration_model import load_model, save_model
from sensor_config import SETUP_PATH, MODEL_PATH, RUNS_DIR, load_setup, write_json
from sensor_runtime import (CSV_FIELDS, WINDOW, SensorSession, new_run_folder,
                            render_observation, start_camera)

# Set False to measure without desktop drawing overhead; stop with Ctrl+C.
SHOW_PREVIEW = True


def apply_model(row, model):
    row = dict(row)
    row['wind_speed_m_s'] = None
    if row['detection_valid'] and row['angle_deg'] is not None:
        row['wind_speed_m_s'] = model.predict(row['angle_deg'])
        if row['wind_speed_m_s'] is None:
            row['status'] = 'out of calibration range'
    return row


def run_sensor(camera, setup, model, runs_dir=RUNS_DIR, preview=True):
    if model.setup_id != setup['setup_id']:
        raise ValueError('Calibration is incompatible with this sensor setup.')
    folder = new_run_folder(runs_dir, 'measurement')
    write_json(folder / 'setup.json', setup)
    save_model(folder / 'calibration.json', model)
    path = folder / 'readings.csv'
    session = SensorSession(camera, setup)
    print(f'Logging to {path}')
    print(f"CROPPING {'ON' if setup['crop_enabled'] else 'OFF'}: ROI={setup['tracking']['roi']}")
    print('Using saved no-wind baseline; no automatic zero. q in preview or Ctrl+C to stop.')
    display_at = 0
    last_status_at = 0
    count = 0
    closed_cleanly = False
    try:
        with path.open('x', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
            writer.writeheader()
            while True:
                row, frame, result = session.read(model.baseline_angle)
                row = apply_model(row, model)
                writer.writerow(row)
                count += 1
                if count % 60 == 0:
                    handle.flush()
                now = time.monotonic()
                if now - last_status_at >= 1:
                    last_status_at = now
                    speed = '--' if row['wind_speed_m_s'] is None else f"{row['wind_speed_m_s']:.3f} m/s"
                    print(f"Wind: {speed} | {row['status']}")
                if preview and now >= display_at:
                    display_at = now + 0.1
                    cv2.imshow(WINDOW, render_observation(frame, result, setup, row, session.last_report))
                    if cv2.waitKey(1) & 0xFF == ord('q'):
                        break
                    if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) == 0:
                        break
        closed_cleanly = True
    except KeyboardInterrupt:
        closed_cleanly = True  # The with-block closed successfully before this handler.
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
    model = load_model(MODEL_PATH, setup['setup_id'])
    if model.metadata and 'sheet' in model.metadata:
        sheet = model.metadata['sheet']
        print(f"Calibration sheet: {sheet.get('name')} / {sheet.get('thickness_mm')} mm. Check the mounted sheet matches.")
    print('Check camera, pivot, marker, plate and lighting match the calibration setup.')
    print('If geometry or mechanism moved, rerun setup and calibration. This software cannot detect every physical change.')
    from picamera2 import Picamera2
    with Picamera2() as camera:
        try:
            start_camera(camera, setup)
            run_sensor(camera, setup, model, preview=SHOW_PREVIEW)
        finally:
            camera.stop()
            cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt) as error:
        print(f'Wind sensor stopped: {error}')
