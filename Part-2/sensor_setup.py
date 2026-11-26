"""Guided ROI/pivot and fixed-camera setup. Run on Pi desktop: python sensor_setup.py."""

from dataclasses import asdict
import math
import time

import cv2

from camera_config import capture_frame, configure_camera, lock_current_controls
from colour_processing import load_settings, load_saved_controls
from sensor_config import ROOT, SETUP_PATH, make_setup, save_setup, tracking_config
from sensor_runtime import render_observation
from dowel_tracking import detect_dowel


def begin_setup_preview(camera, tuning_path):
    """Start with actual saved-frame controls, or automatic controls pending l."""
    saved = load_saved_controls(tuning_path)
    configure_camera(camera)
    if saved is not None:
        camera.set_controls(dict(saved, AeEnable=False, AwbEnable=False))
    else:
        camera.set_controls({'AeEnable': True, 'AwbEnable': True})
    camera.start()
    return saved


def choose_roi(frame, enabled=True):
    """Select on a scaled image, returning a fixed full-resolution x/y/w/h crop."""
    if not enabled:
        return (0, 0, frame.shape[1], frame.shape[0])
    width = 1000
    scale = width / frame.shape[1]
    image = cv2.resize(frame, (width, round(frame.shape[0] * scale)))
    window = 'CROPPING: drag around pivot AND whole patch movement, Enter accepts, Esc cancels'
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


def build_tracking_setup(roi, pivot, colour, controls, reference=None):
    """A broad patch on the acrylic is tracked by its centre, not a fitted strip."""
    tracking = dict(roi=roi, pivot=pivot, marker_mode='patch', **asdict(colour))
    if reference is not None:
        if not reference.valid or reference.centre is None or reference.area is None:
            raise ValueError('A valid patch is needed before saving its reference geometry.')
        tracking['patch_radius'] = math.hypot(reference.centre[0] - pivot[0], reference.centre[1] - pivot[1])
        tracking['patch_area'] = reference.area
    return make_setup(tracking, controls)


def main():
    tuning_path = ROOT / 'colour_settings.json'
    if not tuning_path.exists():
        raise ValueError('Run colour_test.py, tune the actual marker and press s before setup.')
    colour = load_settings(tuning_path)
    print('SETUP: steady tunnel lighting, coloured patch fixed to the acrylic sheet.')
    print('Crop is FIXED: it must include the pivot and the marker through its WHOLE swing.')
    crop_enabled = input('Enable cropping to speed processing? [Y/n]: ').strip().lower() != 'n'
    from picamera2 import Picamera2
    with Picamera2() as camera:
        try:
            saved_controls = begin_setup_preview(camera, tuning_path)
            window = 'Setup - a auto, l freezes current controls, Enter selects ROI, q cancels'
            locked_at = time.monotonic() if saved_controls is not None else None
            if saved_controls is not None:
                print(f'Reusing saved frame controls from colour tuning: {saved_controls}')
                print('Wait one second, then Enter selects crop. a returns to auto if retuning is needed.')
            else:
                print('No usable saved camera controls. Let automatic settings settle, then press l to freeze them.')
            print('Move through the full swing to check framing.')
            while True:
                frame, metadata = capture_frame(camera)
                cv2.imshow(window, cv2.resize(frame, (666, 495)))
                key = cv2.waitKey(25) & 0xFF
                if key == ord('a'):
                    camera.set_controls({'AeEnable': True, 'AwbEnable': True})
                    locked_at = None
                    print('Automatic controls enabled. Let the image settle, then press l.')
                if key == ord('l'):
                    try:
                        lock_current_controls(camera, metadata)
                    except ValueError as error:
                        print(error)
                        continue
                    locked_at = time.monotonic()
                    print('Current automatic settings frozen. Wait one second, then press Enter.')
                if key in (10, 13) and locked_at is not None and time.monotonic() - locked_at >= 1:
                    controls = {key: metadata[key] for key in ('ExposureTime', 'AnalogueGain', 'ColourGains')}
                    break
                if key in (27, ord('q')) or cv2.getWindowProperty(window, cv2.WND_PROP_VISIBLE) == 0:
                    print('Setup cancelled.')
                    return
            cv2.destroyAllWindows()
            roi = choose_roi(frame, crop_enabled)
            pivot = choose_pivot(frame, roi)
            setup = build_tracking_setup(roi, pivot, colour, controls)
            config = tracking_config(setup)
            print(f"Cropping {'ON' if setup['crop_enabled'] else 'OFF'}: ROI={roi}; pivot={pivot}.")
            print('Verify the green line runs from pivot to patch centre through the ENTIRE swing.')
            print('Boundary contact is invalid; multiple matching patches are ambiguous.')
            print('s saves setup; q cancels. No calibration is performed here.')
            while True:
                frame, _ = capture_frame(camera)
                result = detect_dowel(frame, config)
                row = {'raw_angle_deg': result.angle_deg, 'angle_deg': None,
                       'wind_speed_m_s': None, 'status': result.status}
                cv2.imshow('Verify setup', render_observation(frame, result, setup, row,
                           'PATCH centre tracking | s save reference geometry | q cancel'))
                key = cv2.waitKey(50) & 0xFF
                if key == ord('s'):
                    if not result.valid:
                        print('Cannot save with invalid marker detection; correct setup/tuning first.')
                        continue
                    setup = build_tracking_setup(roi, pivot, colour, controls, result)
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
