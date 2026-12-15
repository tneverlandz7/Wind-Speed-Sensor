"""Record timestamped camera angles and steady windows: python calibrate.py."""

import csv
from datetime import datetime, timezone
import sys
from pathlib import Path

import cv2

from calibration_preview import TerminalCommands
from calibration_recording import run_recording, sheet_identity
from reference_config import THICK_PLATE_MM
from sensor_config import RUNS_DIR, load_setup, write_json
from sensor_runtime import start_camera
from sensor_setup import prepare_run, CaptureCancelled


def write_points(folder, points):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / 'points.json', points)
    fields = (
        'plate',
        'window_name',
        'selected_plate',
        'role',
        'direction',
        'reference_speed_m_s',
        'mean_raw_angle_deg',
        'mean_angle_deg',
        'std_angle_deg',
        'valid_fraction',
        'sample_count',
        'valid_count',
        'skipped_frames',
        'raw_file',
    )
    with (folder / 'points.csv').open('w', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(points)


def main(preview=True):
    if preview and not sys.stdin.isatty():
        raise ValueError('Live calibration requires an interactive Pi desktop terminal, not piped input.')
    setup = load_setup()
    print(datetime.now(timezone.utc).strftime('Pi clock %Y-%m-%d %H:%M:%S UTC'))
    print('Start the reference CSV on the laptop. Check its clock against the Pi clock.')
    print('Keep the camera and plate assembly fixed once recording starts.')
    commands = TerminalCommands()
    sheet = dict(name='thick plate', plates={'thick': list(THICK_PLATE_MM)})
    sheet_identity(sheet)
    from picamera2 import Picamera2

    with Picamera2() as camera:
        try:
            start_camera(camera, setup)
            active = prepare_run(camera, setup, preview)
            print('Reference alignment verified.')
            print(f"Setup {active['setup_id'][:12]} | Cropping {'ON' if active['crop_enabled'] else 'OFF'}")
            return run_recording(
                camera,
                active,
                sheet,
                RUNS_DIR,
                preview=preview,
                command_source=commands.poll,
                fixed_references=True,
            )
        finally:
            camera.stop()
            if preview:
                cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt, EOFError) as error:
        print(f'Calibration recording stopped: {error}')
