"""Record timestamped camera angles and steady windows: python calibrate.py."""
import csv
import sys
from pathlib import Path

import cv2

from calibration_preview import TerminalCommands
from calibration_recording import run_recording, sheet_identity
from sensor_config import RUNS_DIR, load_setup, write_json
from sensor_runtime import start_camera
from sensor_setup import acquire_run_alignment


def write_points(folder, points):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / 'points.json', points)
    fields = ('plate','window_name','selected_plate','role', 'direction', 'reference_speed_m_s',
              'mean_raw_angle_deg','mean_angle_deg', 'std_angle_deg',
              'valid_fraction', 'sample_count', 'valid_count', 'skipped_frames', 'raw_file')
    with (folder / 'points.csv').open('w', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(points)


def main(preview=True):
    if preview and not sys.stdin.isatty():
        raise ValueError('Live calibration requires an interactive Pi desktop terminal, not piped input.')
    setup = load_setup()
    print('Start the reference CSV on the laptop. Calibration will use the recorded timestamps directly.')
    print('Keep camera, pivot, marker, sheet and lighting unchanged throughout one run.')
    print('With airflow off and the plate at natural rest, record beginzero thick NAME.')
    print('For speed windows use: begincal thick NAME or beginval thick NAME, then end when the steady interval is complete.')
    commands = TerminalCommands()
    dimensions = setup['profile']['shared']['physical_assembly']['thick_plate_mm']
    sheet = dict(name='thick plate', plates={'thick': list(dimensions)})
    sheet_identity(sheet, dimensions=dimensions)
    from picamera2 import Picamera2
    with Picamera2() as camera:
        try:
            start_camera(camera, setup)
            active = acquire_run_alignment(camera, setup, preview=preview)
            print(f"Setup {active['setup_id'][:12]} | Cropping {'ON' if active['crop_enabled'] else 'OFF'}")
            return run_recording(camera, active, sheet, RUNS_DIR, preview=preview,
                                 command_source=commands.poll, fixed_references=True)
        finally:
            camera.stop()
            if preview:
                cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt, EOFError) as error:
        print(f'Calibration recording stopped: {error}')
