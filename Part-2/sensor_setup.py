"""Guided ROI/pivot and fixed-camera setup. Run on Pi desktop: python sensor_setup.py."""

from dataclasses import asdict
import math
import time

import cv2

from camera_config import FRAME_SIZE, capture_frame, configure_camera
from colour_processing import load_settings
from sensor_config import ROOT, SETUP_PATH, make_setup, save_setup, tracking_config
from sensor_runtime import render_observation
from dowel_tracking import detect_dowel


def ask_number(prompt, default, low, high, integer=False):
    while True:
        text = input(f'{prompt} [{default}]: ').strip()
        try:
            value = float(text) if text else float(default)
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError
            if integer and value != int(value):
                raise ValueError
            return int(value) if integer else value
        except ValueError:
            print(f'Enter a finite {"integer" if integer else "number"} between {low} and {high}.')


def choose_roi(frame, enabled=True):
    """Select on a scaled image, returning a fixed full-resolution x/y/w/h crop."""
    if not enabled:
        return (0, 0, frame.shape[1], frame.shape[0])
    width = 1000
    scale = width / frame.shape[1]
    image = cv2.resize(frame, (width, round(frame.shape[0] * scale)))
    window = 'CROPPING: drag around pivot AND whole dowel swing, Enter accepts, Esc cancels'
    x, y, w, h = cv2.selectROI(window, image, fromCenter=False, showCrosshair=True)
    cv2.destroyWindow(window)
    if w == 0 or h == 0:
        raise ValueError('Crop selection cancelled; previous setup has not been changed.')
    x0, y0 = round(x / scale), round(y / scale)
    x1 = min(frame.shape[1], round((x + w) / scale))
    y1 = min(frame.shape[0], round((y + h) / scale))
    return (x0, y0, x1 - x0, y1 - y0)


def choose_pivot(frame, roi):
    width = 1000
    scale = width / frame.shape[1]
    image = cv2.resize(frame, (width, round(frame.shape[0] * scale)))
    selected = []
    window = 'Click pivot centre INSIDE crop, Enter accepts, q cancels'
    x, y, w, h = roi
    cv2.rectangle(image, (round(x * scale), round(y * scale)),
                  (round((x + w) * scale), round((y + h) * scale)), (255, 160, 40), 2)
    def click(event, cx, cy, flags, data):
        if event == cv2.EVENT_LBUTTONDOWN:
            px, py = round(cx / scale), round(cy / scale)
            if x <= px < x + w and y <= py < y + h:
                selected[:] = [px, py]
    cv2.namedWindow(window)
    cv2.setMouseCallback(window, click)
    try:
        while True:
            view = image.copy()
            if selected:
                cv2.circle(view, (round(selected[0] * scale), round(selected[1] * scale)),
                           5, (0, 255, 0), -1)
            cv2.imshow(window, view)
            key = cv2.waitKey(30) & 0xFF
            if key in (10, 13) and selected:
                return tuple(selected)
            if key in (27, ord('q')) or cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) == 0:
                raise ValueError('Pivot selection cancelled; previous setup unchanged.')
    finally:
        cv2.destroyAllWindows()


def main():
    tuning_path = ROOT / 'colour_settings.json'
    if not tuning_path.exists():
        raise ValueError('Run colour_test.py, tune the actual marker and press s before setup.')
    colour = load_settings(tuning_path)
    print('SETUP: steady tunnel lighting, continuous colour strip on rigid dowel.')
    print('Crop is FIXED: it must include the pivot and the marker through its WHOLE swing.')
    crop_enabled = input('Enable cropping to speed processing? [Y/n]: ').strip().lower() != 'n'
    exposure = ask_number('Manual exposure (microseconds)', 1000, 1, 8333, integer=True)
    gain = ask_number('Manual analogue gain (1 means 1x)', 1, 1, 16)
    from picamera2 import Picamera2
    with Picamera2() as camera:
        configure_camera(camera)
        camera.start()
        try:
            window = 'Setup - wait for auto WB, l locks, Enter selects ROI, q cancels'
            locked_at = None
            print('Move through the full swing to check framing. Press l after white balance settles.')
            while True:
                frame, metadata = capture_frame(camera)
                cv2.imshow(window, cv2.resize(frame, (666, 495)))
                key = cv2.waitKey(25) & 0xFF
                if key == ord('l') and 'ColourGains' in metadata:
                    camera.set_controls({'AeEnable': False, 'AwbEnable': False,
                                         'ExposureTime': exposure, 'AnalogueGain': gain,
                                         'ColourGains': metadata['ColourGains']})
                    locked_at = time.monotonic()
                    print('Controls locked. Wait one second; press Enter when the picture is sharp.')
                if key in (10, 13) and locked_at is not None and time.monotonic() - locked_at >= 1:
                    controls = {key: metadata[key] for key in ('ExposureTime', 'AnalogueGain', 'ColourGains')}
                    break
                if key in (27, ord('q')) or cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) == 0:
                    print('Setup cancelled.')
                    return
            cv2.destroyAllWindows()
            roi = choose_roi(frame, crop_enabled)
            pivot = choose_pivot(frame, roi)
            tracking = dict(roi=roi, pivot=pivot, **asdict(colour))
            setup = make_setup(tracking, controls)
            config = tracking_config(setup)
            print(f"Cropping {'ON' if setup['crop_enabled'] else 'OFF'}: ROI={roi}; pivot={pivot}.")
            print('Verify the fitted line through the ENTIRE swing. Boundary contact is invalid.')
            print('s saves setup; q cancels. No calibration is performed here.')
            while True:
                frame, _ = capture_frame(camera)
                result = detect_dowel(frame, config)
                row = {'raw_angle_deg': result.angle_deg, 'angle_deg': None,
                       'wind_speed_m_s': None, 'status': result.status}
                cv2.imshow('Verify setup', render_observation(frame, result, setup, row,
                           'Raw orientation only - no baseline yet. s save | q cancel'))
                key = cv2.waitKey(50) & 0xFF
                if key == ord('s'):
                    if not result.valid:
                        print('Cannot save with invalid marker detection; correct setup/tuning first.')
                        continue
                    save_setup(SETUP_PATH, setup)
                    print(f'Saved {SETUP_PATH}. Run calibrate.py next.')
                    return
                if key in (27, ord('q')) or cv2.getWindowProperty('Verify setup', cv2.WND_PROP_VISIBLE) == 0:
                    print('Setup cancelled; previous setup unchanged.')
                    return
        finally:
            camera.stop()
            cv2.destroyAllWindows()



if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt, EOFError) as error:
        print(f'Setup stopped: {error}')
