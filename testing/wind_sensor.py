"""Live single-plate wind sensor. Run on the Pi desktop: python wind_sensor.py."""

import csv
import time
from collections import Counter
from contextlib import nullcontext

import cv2

from wind.calibration_timing import FrameEpochClock
from wind.geometry import angular_difference
from wind.live_performance import Performance, frame_time, performance_line, region
from wind.plate_calibration import load_bundle, save_bundle
from wind.preview import WINDOW, render_observation
from wind.sensor_config import MODEL_PATH, RUNS_DIR, SETUP_PATH, load_setup, tracking_config
from wind.sensor_io import new_run_folder, write_json
from wind.sensor_runtime import (
    CSV_FIELDS,
    MODEL_FIELDS,
    ZERO_OFFSET_WARNING_DEG,
    SensorSession,
    apply_plate_models,
    check_session_zero,
    start_camera,
)
from wind.sensor_serial import LiveSender, live_serial
from wind.startup import CaptureCancelled, capture_zero_evidence, prepare_run

# Set False to measure without desktop drawing overhead; stop with Ctrl+C.
SHOW_PREVIEW = True
# 17 Dec green curve replay, sample SD of 826 non-training residuals.
SERIAL_UNCERTAINTY_M_S = 0.561
SERIAL_INTERPOLATION_DELAY_S = 0.20


TRACKING_WARNING_S = 0.25


class LiveOutput:
    """Separate a rejected observation from an explicit stop or zero check."""

    def __init__(self, publish):
        self.publish = publish
        self.sender = publish if isinstance(publish, LiveSender) else None
        self.last_speed = self.last_time = None
        self.holding = False
        self.warned = False
        self.label = 'offline' if publish is None else 'enabled'
        self.previous_writes = 0

    def clear(self):
        self.last_speed = self.last_time = None
        self.holding = self.warned = False
        if self.publish is not None:
            self.publish(None)

    def update(self, row, now, captured):
        speed = row['thick_wind_speed_m_s']
        if self.publish is None:
            return
        if speed is not None:
            self.last_speed = speed
            self.last_time = now if captured is None else captured
            self.holding = self.warned = False
            if self.sender:
                self.sender.publish(speed, captured_at=captured)
            else:
                self.publish(speed)
        elif row['thick_status'] != 'ok' and self.last_speed is not None:
            self.holding = True
            if self.sender:
                if not self.sender.tracking_lost():
                    self.clear()
                    return
            else:
                self.publish(self.last_speed)
            if not self.warned and now - self.last_time >= TRACKING_WARNING_S:
                print(f'Tracking lost. Holding {self.last_speed:.3f} m/s ({row["thick_status"]}).')
                self.warned = True
        else:
            self.clear()

    def display(self, state, now):
        if self.sender and self.sender.failures:
            return state, 'failed'
        if self.holding:
            label = 'TRACKING LOST' if self.warned else 'HOLDING'
            state = f'{label} | held {self.last_speed:.3f} m/s | {now-self.last_time:.2f}s old'
        return state, self.label

    def reset_rate(self):
        if self.sender:
            self.previous_writes = self.sender.stats()['writes']

    def report(self, elapsed):
        if not self.sender:
            return self.label
        info = self.sender.stats()
        rate = (info['writes'] - self.previous_writes) / elapsed
        self.previous_writes = info['writes']
        self.label = f"{info['status']} {rate:.1f} Hz"
        return (
            f"{self.label} | missed {info['missed_deadlines']} | held {info['held_writes']} | "
            f"unavailable {info['unavailable_slots']} | failures {info['write_failures']}"
        )

    def finish(self):
        self.clear()
        if self.sender:
            self.sender.shutdown()
            return self.sender.stats()
        return {'status': self.label}


def run_sensor(
    camera,
    setup,
    bundle,
    runs_dir=RUNS_DIR,
    preview=True,
    *,
    epoch_clock=None,
    fixed_references=False,
    publish_speed=None,
    run_profiles=None,
):
    setup = dict(setup)
    output = LiveOutput(publish_speed)
    curves = bundle['curves']
    zero_ready = {plate: check_session_zero(setup, bundle, curve) for plate, curve in curves.items()}
    baselines = {plate: curve.baseline_angle for plate, curve in curves.items()}
    folder = new_run_folder(runs_dir, 'measurement')
    write_json(folder / 'setup.json', setup)
    save_bundle(folder / 'calibration.json', bundle)
    path = folder / 'readings.csv'
    session = SensorSession(camera, setup, epoch_clock=epoch_clock, fixed_references=fixed_references)
    if run_profiles is not None:
        # Keep the serialised setup and its zero/plate identities unchanged.
        session.config.profiles = run_profiles
    print(f'Logging to {path}')
    print(f"CROPPING {'ON' if setup['crop_enabled'] else 'OFF'}: ROI={setup['session_geometry']['roi']}")
    print('Reporting the green thick plate. Unavailable angles show no speed.')
    if preview and fixed_references:
        print(
            'To set the run zero, turn airflow off, let the plate settle, then press z in the preview.'
        )
    session.report_performance = False
    start = time.monotonic()
    total, interval = Performance(start), Performance(start)
    display_at = start
    last_status_at = start
    rate = 'Measuring fps'
    print(f'Fixed uncertainty {SERIAL_UNCERTAINTY_M_S:.3f} m/s (17 Dec green curve).')
    states = Counter()
    count = 0
    extrapolating = False
    closed_cleanly = False
    fields = CSV_FIELDS + MODEL_FIELDS
    try:
        with path.open('x', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            while True:
                row, frame, result = session.read(baselines)
                row = apply_plate_models(row, curves, zero_ready)
                captured = frame_time(row) if hasattr(epoch_clock, 'boot_clock_ns') else None
                now = time.monotonic()
                age = None if captured is None else now - captured
                total.add(row, now, age)
                interval.add(row, now, age)
                speed = row['thick_wind_speed_m_s']
                state = region(row, curves.get('thick'))
                if speed is not None:
                    above = row['thick_model_status'] == 'extrapolated'
                    if above and not extrapolating:
                        print('WARNING  Above calibrated range. Wind speed is extrapolated.')
                    extrapolating = above
                states[state] += 1
                output.update(row, now, captured)
                writer.writerow(row)
                count += 1
                if count % 60 == 0:
                    handle.flush()
                if now - last_status_at >= 1:
                    stats = interval.summary(now)
                    rate = f"{stats['processed_fps']:.1f} fps"
                    value = '--' if speed is None else f'{speed:.3f} m/s'
                    serial_info = output.report(now - last_status_at)
                    print(
                        f'{value}  {output.display(state, now)[0]} | {performance_line(stats)} | Serial {serial_info}'
                    )
                    interval = Performance(now)
                    last_status_at = now
                if preview and now >= display_at:
                    display_at = now + 0.1
                    message = 'Z set zero (fan off)    Q quit'
                    if fixed_references and not zero_ready.get('thick'):
                        message = 'Zero required | fan off and plate settled | Z check    Q quit'
                    zero = baselines.get('thick')
                    zero_text = '--' if zero is None else f'{zero:+.2f}'
                    message += f'    Rest {zero_text} deg    {rate}'
                    header = (*output.display(state, now), SERIAL_UNCERTAINTY_M_S)
                    cv2.imshow(
                        WINDOW, render_observation(frame, result, setup, row, message, live=header)
                    )
                    key = cv2.waitKey(1) & 0xFF
                    if key == ord('q'):
                        break
                    if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) == 0:
                        break
                    if key == ord('z') and fixed_references and 'thick' in curves:
                        output.clear()
                        zero_ready['thick'] = False
                        total.pause(time.monotonic())
                        try:
                            evidence = capture_zero_evidence(
                                camera, setup, session.config, 'thick', fixed_references=True
                            )
                        except CaptureCancelled:
                            print('Zero check cancelled. Press z to retry.')
                            continue
                        finally:
                            session.last_timestamp = None
                            last_status_at = time.monotonic()
                            output.reset_rate()
                            total.resume(last_status_at)
                            interval = Performance(last_status_at)
                        curve = curves['thick']
                        checks = dict(setup.get('zero_checks', {}), thick=evidence)
                        passed = check_session_zero(dict(setup, zero_checks=checks), {}, curve, live_rezero=True)
                        setup['zero_checks'] = checks
                        write_json(folder / 'setup.json', setup)
                        mean = evidence['mean_angle_deg']
                        delta = angular_difference(mean, curve.baseline_angle) if mean is not None else None
                        if passed:
                            if abs(delta) > ZERO_OFFSET_WARNING_DEG:
                                print(f"Warning: run zero is {delta:+.2f} deg from calibration. "
                                      "Verify airflow is off and the plate is at rest.")
                            baselines['thick'] = evidence['mean_angle_deg']
                            zero_ready['thick'] = True
                            print(f"Run zero set to {baselines['thick']:+.2f} deg.")
                        else:
                            offset = 'unavailable' if delta is None else f"{delta:+.2f} deg"
                            print(
                                f"Zero check failed. Valid frames {evidence['valid_count']}/{evidence['sample_count']}, "
                                f"angle standard deviation {evidence['std_angle_deg']}, offset {offset}. Press z to retry."
                            )
        closed_cleanly = True
    except KeyboardInterrupt:
        closed_cleanly = True
        print('\nMeasurement stopped.')
    finally:
        ended = time.monotonic()
        serial_info = output.finish()
        summary = total.summary(ended)
        summary.update(
            serial=serial_info,
            closed_cleanly=closed_cleanly,
            measurement_states=dict(states),
            preview=preview,
            uncertainty_m_s=SERIAL_UNCERTAINTY_M_S,
        )
        if preview:
            cv2.destroyAllWindows()
        write_json(folder / 'performance.json', summary)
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
    print(
        'If physical geometry moved, repeat setup and calibration. This software cannot detect every change.'
    )
    from picamera2 import Picamera2

    with Picamera2() as camera:
        try:
            start_camera(camera, setup)
            run_profiles = tracking_config(setup).profiles
            active = prepare_run(
                camera, setup, preview=SHOW_PREVIEW, run_profiles=run_profiles,
                warn_area_change=True, allow_sampling=True
            )
            output = nullcontext()
            if serial_enabled:
                output = live_serial(
                    SERIAL_UNCERTAINTY_M_S, interpolation_delay_s=SERIAL_INTERPOLATION_DELAY_S
                )
            with output as publish_speed:
                run_sensor(
                    camera,
                    active,
                    bundle,
                    preview=SHOW_PREVIEW,
                    epoch_clock=FrameEpochClock(),
                    fixed_references=True,
                    publish_speed=publish_speed,
                    run_profiles=run_profiles,
                )
        except CaptureCancelled:
            print('Startup cancelled.')
        finally:
            camera.stop()
            if SHOW_PREVIEW:
                cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt) as error:
        print(f'Wind sensor stopped: {error}')
