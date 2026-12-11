"""Live single-plate wind sensor. Run on the Pi desktop: python wind_sensor.py."""

from contextlib import nullcontext
import csv
import time

import cv2

from calibration_timing import FrameEpochClock
from plate_calibration import load_bundle, save_bundle
from sensor_config import SETUP_PATH, MODEL_PATH, RUNS_DIR, load_setup, write_json
from sensor_runtime import (CSV_FIELDS, MODEL_FIELDS, WINDOW, SensorSession, angular_difference, apply_plate_models,
                            check_session_zero, new_run_folder, render_observation, start_camera)
from sensor_setup import CaptureCancelled, acquire_run_alignment, capture_zero_evidence
from sensor_serial import live_serial

# Set False to measure without desktop drawing overhead; stop with Ctrl+C.
SHOW_PREVIEW = True
SERIAL_UNCERTAINTY_M_S = 0.5
SERIAL_INTERPOLATION_DELAY_S = 0.20


def run_sensor(camera, setup, bundle, runs_dir=RUNS_DIR, preview=True, *, epoch_clock=None,
               fixed_references=False, publish_speed=None):
    setup = dict(setup)
    curves = bundle['curves']
    zero_ready = {plate: check_session_zero(setup, bundle, curve) for plate, curve in curves.items()}
    baselines = {plate: curve.baseline_angle for plate, curve in curves.items()}
    folder = new_run_folder(runs_dir, 'measurement')
    write_json(folder / 'setup.json', setup)
    save_bundle(folder / 'calibration.json', bundle)
    path = folder / 'readings.csv'
    session = SensorSession(camera, setup, epoch_clock=epoch_clock, fixed_references=fixed_references)
    print(f'Logging to {path}')
    print(f"CROPPING {'ON' if setup['crop_enabled'] else 'OFF'}: ROI={setup['session_geometry']['roi']}")
    print('Reporting the green thick plate. Unavailable angles show no speed.')
    if preview and fixed_references:
        print('To set the run zero, turn airflow off, let the plate settle, then press z in the preview.')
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
                row = apply_plate_models(row, curves, zero_ready)
                if publish_speed is not None:
                    publish_speed(row['thick_wind_speed_m_s'])
                writer.writerow(row)
                count += 1
                if count % 60 == 0:
                    handle.flush()
                now = time.monotonic()
                if now - last_status_at >= 1:
                    last_status_at = now
                    parts = []
                    for plate in ('thick',):
                        speed = row[plate + '_wind_speed_m_s']
                        value = '--' if speed is None else f'{speed:.3f} m/s'
                        status = row[plate + '_model_status']
                        parts.append(f'{plate}: {value} ({status})')
                    print(' | '.join(parts))
                if preview and now >= display_at:
                    display_at = now + 0.1
                    message = session.last_report
                    if fixed_references and not zero_ready.get('thick'):
                        message = 'Zero check required | airflow off and plate settled | z to check'
                    cv2.imshow(WINDOW, render_observation(frame, result, setup, row, message))
                    key = cv2.waitKey(1) & 0xFF
                    if key == ord('q'):
                        break
                    if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) == 0:
                        break
                    if key == ord('z') and fixed_references and 'thick' in curves:
                        if publish_speed is not None:
                            publish_speed(None)
                        try:
                            evidence = capture_zero_evidence(camera, setup, session.config, 'thick',
                                                             fixed_references=True)
                        except CaptureCancelled:
                            print('Zero check cancelled. Press z to retry.')
                            continue
                        curve = curves['thick']
                        checks = dict(setup.get('zero_checks', {}), thick=evidence)
                        passed = check_session_zero(dict(setup, zero_checks=checks), {}, curve)
                        if passed or not zero_ready['thick']:
                            setup['zero_checks'] = checks
                            write_json(folder / 'setup.json', setup)
                        if passed:
                            baselines['thick'] = evidence['mean_angle_deg']
                            zero_ready['thick'] = True
                            print(f"Run zero set to {baselines['thick']:+.2f} deg.")
                        else:
                            mean = evidence['mean_angle_deg']
                            offset = 'unavailable' if mean is None else f"{angular_difference(mean, curve.baseline_angle):+.2f} deg"
                            print(f"Zero check failed. Valid frames {evidence['valid_count']}/{evidence['sample_count']}, "
                                  f"angle standard deviation {evidence['std_angle_deg']}, offset {offset}. Press z to retry.")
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


def main(*, serial_enabled=True):
    setup = load_setup(SETUP_PATH)
    bundle = load_bundle(MODEL_PATH, setup, keep_compatible=True)
    if 'thick' not in bundle['curves']:
        raise ValueError('No thick plate calibration curve. Run calibration first.')
    print(f"Setup {setup['setup_id'][:12]} | calibrated thick plate")
    print('Check that the same assembly, markers and lighting are installed.')
    print('If physical geometry moved, repeat setup and calibration. This software cannot detect every change.')
    from picamera2 import Picamera2
    with Picamera2() as camera:
        try:
            start_camera(camera, setup)
            active = acquire_run_alignment(camera, setup, preview=SHOW_PREVIEW)
            output = nullcontext()
            if serial_enabled:
                output = live_serial(SERIAL_UNCERTAINTY_M_S, interpolation_delay_s=SERIAL_INTERPOLATION_DELAY_S)
            with output as publish_speed:
                run_sensor(camera, active, bundle, preview=SHOW_PREVIEW, epoch_clock=FrameEpochClock(),
                           fixed_references=True, publish_speed=publish_speed)
        finally:
            camera.stop()
            if SHOW_PREVIEW:
                cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt) as error:
        print(f'Wind sensor stopped: {error}')
