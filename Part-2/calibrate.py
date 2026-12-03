"""Record timestamped camera angles and steady windows: python calibrate.py."""
import csv
import math
import sys
from pathlib import Path

import cv2

from calibration_model import save_model, validation_report, write_plot
from calibration_preview import TerminalCommands
from calibration_recording import run_recording, sheet_identity
from sensor_config import RUNS_DIR, load_setup, write_json
from sensor_runtime import start_camera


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


def main(preview=True):
    if preview and not sys.stdin.isatty():
        raise ValueError('Live calibration requires an interactive Pi desktop terminal, not piped input.')
    setup = load_setup()
    print(f"Setup {setup['setup_id'][:12]} | Cropping {'ON' if setup['crop_enabled'] else 'OFF'}")
    print('Start the reference CSV on the laptop. Calibration will use the recorded timestamps directly.')
    print('Keep camera, pivot, marker, sheet and lighting unchanged throughout one run.')
    commands = TerminalCommands()
    name = commands.ask('Sheet description (e.g. thin acrylic): ').strip()
    thickness = float(commands.ask('Sheet thickness in mm (1.5 or 3 for your sheets): ').strip())
    sheet = dict(name=name, width_mm=70, height_mm=60, thickness_mm=thickness)
    sheet_identity(sheet)
    from picamera2 import Picamera2
    with Picamera2() as camera:
        try:
            start_camera(camera, setup)
            return run_recording(camera, setup, sheet, RUNS_DIR, preview=preview,
                                 command_source=commands.poll)
        finally:
            camera.stop()
            if preview:
                cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt, EOFError) as error:
        print(f'Calibration recording stopped: {error}')
