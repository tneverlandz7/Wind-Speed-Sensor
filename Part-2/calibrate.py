"""Record timestamped camera angles and steady windows: python calibrate.py."""

import sys
from datetime import datetime, timezone

import cv2

from wind.assembly import THICK_PLATE_MM, sheet_identity
from wind.calibration_preview import TerminalCommands
from wind.calibration_recording import run_recording
from wind.sensor_config import RUNS_DIR, load_setup, tracking_config
from wind.sensor_runtime import start_camera
from wind.startup import prepare_run


def main(preview=True):
    if preview and not sys.stdin.isatty():
        raise ValueError(
            'Live calibration requires an interactive Pi desktop terminal, not piped input.'
        )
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
            run_profiles = tracking_config(setup).profiles
            active = prepare_run(camera, setup, preview, run_profiles=run_profiles)
            print('Reference alignment verified.')
            print(
                f"Setup {active['setup_id'][:12]} | Cropping {'ON' if active['crop_enabled'] else 'OFF'}"
            )
            return run_recording(
                camera,
                active,
                sheet,
                RUNS_DIR,
                preview=preview,
                command_source=commands.poll,
                fixed_references=True,
                run_profiles=run_profiles,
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
