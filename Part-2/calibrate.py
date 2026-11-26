"""Guided measured-speed calibration. Run on Pi desktop: python calibrate.py."""

import csv
import math
import sys
from pathlib import Path

import cv2

from calibration_preview import CalibrationPreview
from calibration_model import build_model, load_model, save_model, validation_report, write_plot
from sensor_config import ROOT, SETUP_PATH, MODEL_PATH, RUNS_DIR, load_setup, write_json
from sensor_runtime import SensorSession, collect_batch, new_run_folder, start_camera


def point_from_batch(summary, reference, direction, role):
    if not summary.get('quality_ok') or summary.get('aborted'):
        raise ValueError('Rejected/aborted batch cannot enter calibration or validation.')
    if not math.isfinite(reference) or reference < 0:
        raise ValueError('Reference speed must be finite and nonnegative.')
    if direction not in ('up', 'down', 'other') or role not in ('calibration', 'validation'):
        raise ValueError('Invalid sweep direction or batch role.')
    return dict(summary, reference_speed_m_s=reference, direction=direction, role=role)


def write_points(folder, points):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / 'points.json', points)
    fields = ('role', 'direction', 'reference_speed_m_s', 'mean_angle_deg', 'std_angle_deg',
              'valid_fraction', 'sample_count', 'valid_count', 'skipped_frames', 'raw_file')
    with (folder / 'points.csv').open('w', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(points)


def archive_calibration(folder, setup, points, model):
    """Snapshot the exact model used for these held-out results, not just its setup ID."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / 'setup.json', setup)
    write_points(folder, points)
    report = validation_report(model, points)
    write_json(folder / 'validation.json', report)
    write_plot(folder / 'calibration.svg', points, model)
    save_model(folder / 'calibration.json', model)
    return report


def export_calibration(folder, current_path, setup, points, model):
    """Archive diagnostics before replacing the current operating model."""
    report = archive_calibration(folder, setup, points, model)
    save_model(current_path, model)
    return report


def ask_reference(ask=None):
    ask = input if ask is None else ask
    while True:
        try:
            speed = float(ask('Measured reference wind speed (m/s): ').strip())
            if not math.isfinite(speed) or speed < 0:
                raise ValueError
            return speed
        except ValueError:
            print('Enter a finite, nonnegative speed from the reference instrument.')


def record_point(session, folder, baseline, reference, direction, role, ask=None):
    ask = input if ask is None else ask
    batch_folder = new_run_folder(folder, 'batch')
    write_json(batch_folder / 'reference.json', {'reference_speed_m_s': reference,
               'direction': direction, 'role': role, 'baseline_angle': baseline,
               'setup_id': session.setup['setup_id']})
    print('Recording 5 seconds. q or Ctrl+C cancels this batch and preserves its raw file.')
    preview_options = {'keep_preview_open': True} if getattr(ask, 'keeps_preview_open', False) is True else {}
    summary = collect_batch(session, batch_folder / 'readings.csv', baseline=baseline, **preview_options)
    summary['raw_file'] = str((batch_folder / 'readings.csv').relative_to(folder))
    mean, std = summary['mean_angle_deg'], summary['std_angle_deg']
    print(f"Valid {summary['valid_count']}/{summary['sample_count']} "
          f"({summary['valid_fraction']:.0%}); mean={mean} deg; std={std} deg; "
          f"skipped={summary['skipped_frames']}")
    accepted = False
    if not summary['quality_ok']:
        print('Rejected: need at least 30 valid readings, >=90% valid and std <=1 deg; batch must finish.')
    else:
        accepted = ask('Accept this batch? [y/N]: ').strip().lower() == 'y'
    write_json(batch_folder / 'decision.json', dict(summary, accepted=accepted))
    if accepted:
        return point_from_batch(summary, reference, direction, role)
    print('Raw batch retained. Repeat the measurement when ready.')
    return None


def prompt_point(session, folder, baseline, role, ask=None):
    ask = input if ask is None else ask
    direction = ask('Sweep direction up/down/other [other]: ').strip().lower() or 'other'
    if direction not in ('up', 'down', 'other'):
        print('Direction must be up, down or other.')
        return None
    ask('Set the desired tunnel condition, wait for settling, then press Enter: ')
    reference = ask_reference(ask)
    ask('Keep that condition unchanged. Press Enter to record its measured reference: ')
    return record_point(session, folder, baseline, reference, direction, role, ask=ask)


def print_report(report):
    if report['count']:
        print(f"Held-out batches: {report['count']}; rejected: {report['rejected_count']}; "
              f"RMSE={report['rmse_m_s']:.3f} m/s; bias={report['bias_m_s']:+.3f} m/s; "
              f"max error={report['max_abs_error_m_s']:.3f} m/s")
    else:
        print('No usable held-out validation yet. The fitted curve is not an accuracy test.')


def main(preview=True):
    if preview and not sys.stdin.isatty():
        raise ValueError('Live calibration requires an interactive Pi desktop terminal, not piped input.')
    setup = load_setup()
    print(f"Setup {setup['setup_id'][:12]} | Cropping {'ON' if setup['crop_enabled'] else 'OFF'} "
          f"ROI={setup['tracking']['roi']}")
    print('Keep camera, pivot, tape, mechanism and lighting unchanged. Reference speed is entered manually.')
    mode = input('n = new calibration, v = validate existing calibration, q = quit [n]: ').strip().lower() or 'n'
    if mode == 'q':
        return
    if mode not in ('n', 'v'):
        raise ValueError('Choose n or v.')
    model = load_model(MODEL_PATH, setup['setup_id']) if mode == 'v' else None
    folder = new_run_folder(RUNS_DIR, 'validation' if model else 'calibration')
    write_json(folder / 'setup.json', setup)
    points = []
    baseline = model.baseline_angle if model else None
    if model is not None:
        archive_calibration(folder, setup, points, model)
    from picamera2 import Picamera2
    with Picamera2() as camera:
        try:
            start_camera(camera, setup)
            session = SensorSession(camera, setup)
            ask = CalibrationPreview(session, baseline) if preview else input
            if preview:
                print('Live camera remains visible. Type answers in the TERMINAL; q in video exits while waiting.')
            if mode == 'n':
                while baseline is None:
                    response = ask('Turn tunnel OFF, let dowel settle. Type ZERO to record baseline, q to leave: ').strip()
                    if response.lower() == 'q':
                        return
                    if response != 'ZERO':
                        continue
                    point = record_point(session, folder, None, 0.0, 'other', 'calibration', ask=ask)
                    if point is not None:
                        baseline = point['mean_angle_deg']
                        if preview:
                            ask.baseline = baseline
                        point['raw_baseline_angle_deg'] = baseline
                        point['mean_angle_deg'] = 0.0
                        points.append(point)
                        write_points(folder, points)
                        print(f'Baseline saved for this calibration: {baseline:+.3f} degrees.')
            while True:
                print('\na = add calibration point | v = add held-out validation point | b = build/export | q = finish')
                command = ask('Choose: ').strip().lower()
                if command == 'q':
                    if points and model is None:
                        print('Raw points saved, but no new model exported. Any earlier calibration.json remains unchanged.')
                    return
                if command == 'b':
                    if mode == 'v':
                        print('Validation-only session: the model will not be refitted.')
                        continue
                    try:
                        candidate = build_model(points, setup['setup_id'], baseline)
                        report = export_calibration(folder, MODEL_PATH, setup, points, candidate)
                    except (ValueError, OSError) as error:
                        print(f'Cannot build/export: {error}')
                        continue
                    model = candidate
                    print(f'Exported {MODEL_PATH}; diagnostics: {folder}')
                    print_report(report)
                    continue
                if command not in ('a', 'v'):
                    continue
                if command == 'a' and mode == 'v':
                    print('Start a new calibration session to add fitting points.')
                    continue
                if command == 'v' and model is None:
                    print('Build/export a calibration first, then collect independent validation batches.')
                    continue
                role = 'calibration' if command == 'a' else 'validation'
                point = prompt_point(session, folder, baseline, role, ask=ask)
                if point is None:
                    continue
                points.append(point)
                write_points(folder, points)
                if role == 'calibration':
                    # Accepted new fitting data requires a fresh explicit build/export.
                    model = None
                else:
                    report = archive_calibration(folder, setup, points, model)
                    print_report(report)
        finally:
            camera.stop()
            cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt, EOFError) as error:
        print(f'Calibration stopped: {error}')
