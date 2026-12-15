"""Live marker-colour tuning. Run on the Pi desktop: python colour_test.py.

q: quit, s: save HSV tuning, p: snapshot, l: freeze current automatic controls, a: auto.
No video is recorded. Defaults start at green; use the HSV sliders for your tape.
"""

import time
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

from wind.camera_config import capture_frame, configure_camera, frame_duration_us, lock_current_controls
from wind.colour_controls import (
    HEADER,
    adjust_area,
    bar,
    camera_limits,
    controls_applied,
    create_mask_sliders,
    read_mask_sliders,
    resize_mask,
    selected_role,
    show_mask_sliders,
)
from wind.colour_processing import analyse_colour, draw_candidates, overlay_candidates
from wind.live_performance import FrameStats
from wind.marker_profiles import (
    DISPLAY_COLOURS,
    MARKER_COLOURS_BGR,
    MarkerProfiles,
    load_marker_profiles,
    save_diagnostics,
    save_marker_profiles,
)
from wind.sensor_config import COLOUR_PATH, SNAPSHOTS_DIR
from wind.sensor_io import UnsupportedFormatError

PREVIEW = 'Original | HSV mask | Candidates'
CONTROLS = 'Colour controls'
PREVIEW_FPS = 30
PANEL = 444
HELP = '1 Green   2 Orange   3 Red   4 All   L Lock   A Auto   C Sample   M Mask   F Fragments   S Save   P Snapshot   H Help   Q Quit'


def sample_hsv(frame, x, y, settings):
    """Unwrap the 9x9 patch around its circular mean before taking percentiles."""
    patch = frame[max(0, y - 4) : y + 5, max(0, x - 4) : x + 5]
    pixels = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(float)
    if np.any(np.median(pixels[:, 1:], axis=0) < 35):
        raise ValueError('Too dark or grey. Click inside the tape again.')
    direction = np.exp(2j * np.pi * pixels[:, 0] / 180).mean()
    if abs(direction) < 0.8:
        raise ValueError('Mixed colours. Click nearer the centre of the tape.')
    centre = np.angle(direction) * 90 / np.pi
    pixels[:, 0] = np.rint(centre + (pixels[:, 0] - centre + 90) % 180 - 90)
    low, high = np.percentile(pixels, [10, 90], axis=0)

    def bounds(values):
        h, s, v = map(int, values)
        return h % 180, min(255, max(0, s)), min(255, max(0, v))

    return replace(
        settings, lower=bounds(np.floor(low) - (5, 30, 30)), upper=bounds(np.ceil(high) + (5, 30, 30))
    )


def candidate_summary(result):
    areas = sorted((cv2.contourArea(c) for c in result.contours), reverse=True)
    values = ', '.join(f'{a:g}' for a in areas[:3]) + (' ...' if len(areas) > 3 else '')
    return f'{result.status} | {values} px^2' if areas else result.status


def build_preview(
    frame, result, status, panel_width=PANEL, *, raw=False, colour=(0, 255, 0), fragments=True
):
    height = max(1, round(frame.shape[0] * panel_width / frame.shape[1]))
    size = (panel_width, height)
    original = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    mask = result.raw_mask if raw and result.raw_mask is not None else result.mask
    mask = resize_mask(mask, size)
    overlay = overlay_candidates(frame, result, colour, fragments)
    overlay = cv2.resize(overlay, size, interpolation=cv2.INTER_AREA)
    heading = np.hstack(
        (
            bar(panel_width, 'Original'),
            bar(panel_width, 'Raw mask' if raw else 'Processed mask'),
            bar(panel_width, candidate_summary(result), colour),
        )
    )
    row = np.hstack((original, cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR), overlay))
    return np.vstack((heading, row, bar(row.shape[1], status)))


def all_preview(frame, results, status, width=888):
    view = frame.copy()
    labels = []
    for role, result in results.items():
        colour = MARKER_COLOURS_BGR[role]
        draw_candidates(view, result, colour)
        labels.append(
            bar(
                width,
                f'{DISPLAY_COLOURS[role].upper()}   {len(result.contours)}   {candidate_summary(result)}',
                colour,
            )
        )
    height = round(width * frame.shape[0] / frame.shape[1])
    return np.vstack(
        [cv2.resize(view, (width, height), interpolation=cv2.INTER_AREA), *labels, bar(width, status)]
    )


def sync_manual(ui, controls):
    ui.setTrackbarPos('Exposure us', CONTROLS, controls['ExposureTime'])
    ui.setTrackbarPos('Gain x10', CONTROLS, min(160, max(10, round(controls['AnalogueGain'] * 10))))
    # Remember displayed values so slider rounding never changes the locked camera.
    return _read_controls(ui)[1:]


def _create_controls(ui, settings, limits):
    ui.namedWindow(CONTROLS, cv2.WINDOW_NORMAL)
    create_mask_sliders(ui, CONTROLS, settings)
    for name, value, (minimum, maximum) in zip(('Exposure us', 'Gain x10'), (1000, 10), limits):
        ui.createTrackbar(name, CONTROLS, min(maximum, max(minimum, value)), maximum, lambda value: None)
        if minimum and hasattr(ui, 'setTrackbarMin'):
            ui.setTrackbarMin(name, CONTROLS, minimum)
    ui.namedWindow(PREVIEW, cv2.WINDOW_AUTOSIZE)


def _read_controls(ui):
    settings = read_mask_sliders(ui, CONTROLS)
    exposure = ui.getTrackbarPos('Exposure us', CONTROLS)
    gain = ui.getTrackbarPos('Gain x10', CONTROLS)
    return settings, max(1, exposure), max(1.0, gain / 10)


def _show_role_sliders(ui, settings):
    show_mask_sliders(ui, CONTROLS, settings)


def run_colour_test(camera, settings_path, snapshots_dir, ui=cv2, clock=time.monotonic):
    settings_path = Path(settings_path)
    try:
        profiles = load_marker_profiles(settings_path)
    except FileNotFoundError:
        profiles = MarkerProfiles()
    except UnsupportedFormatError as error:
        if type(error.version) is not int or error.version not in (1, 2):
            raise
        print('Previous tuning format. Starting with defaults. Press s to replace old tuning.')
        profiles = MarkerProfiles()

    saved = profiles.roles
    active = 'green'
    settings = saved[active]
    all_mode = raw = sampling = reset = dirty_camera = False
    fragments = True
    click = suggestion = None
    limits = camera_limits(camera)
    controls = profiles.controls
    quit_pending = False
    locked = (
        controls is not None
        and profiles.frame_duration_us == frame_duration_us()
        and limits[0][0] <= controls['ExposureTime'] <= limits[0][1]
        and limits[1][0] <= 10 * controls['AnalogueGain'] <= limits[1][1]
    )
    if profiles.controls and not locked:
        print(
            'Camera settings incompatible with current mode. Reusing colours with automatic camera controls.'
        )
    started = False
    total_skipped = 0
    settle = 0
    message = ''
    panel_height = 0

    def mouse(event, x, y, flags, data):
        nonlocal click
        if (
            sampling
            and event == cv2.EVENT_LBUTTONDOWN
            and 0 <= x < PANEL
            and HEADER <= y < HEADER + panel_height
        ):
            # Sample the displayed frame, even if the plate moves before the next capture.
            click = (frame, x * frame.shape[1] // PANEL, (y - HEADER) * frame.shape[0] // panel_height)

    try:
        _create_controls(ui, settings, limits)
        if hasattr(ui, 'setMouseCallback'):
            ui.setMouseCallback(PREVIEW, mouse)
        if locked:
            camera.set_controls(dict(profiles.controls, AeEnable=False, AwbEnable=False))
            last_manual = sync_manual(ui, profiles.controls)
            settle = clock() + 1
        camera.start()
        started = True
        stats = FrameStats(clock(), camera.frames)
        next_display = 0
        performance = ''
        print(HELP)
        print('H low > high wraps red. Lock before changing exposure or gain.')
        while True:
            frame, metadata = capture_frame(camera)
            now = clock()
            show = now >= next_display
            if show:
                sliders, exposure, gain = _read_controls(ui)
                if not all_mode:
                    settings = sliders
                    setattr(profiles, active, settings)
                manual = (exposure, gain)
                if locked and manual != last_manual:
                    updates = {}
                    if exposure != last_manual[0]:
                        updates['ExposureTime'] = exposure
                    if gain != last_manual[1]:
                        updates['AnalogueGain'] = gain
                    camera.set_controls(updates)
                    controls.update(updates)
                    last_manual = manual
                    dirty_camera = True
                    settle = now + 1
            before = clock()
            if all_mode:
                results = {k: analyse_colour(frame, v) for k, v in profiles.roles.items()}
                status = (
                    'one candidate'
                    if all(r.status == 'one candidate' for r in results.values())
                    else 'check'
                )
            else:
                result = analyse_colour(frame, settings)
                status = result.status
            stats.add(metadata, status, clock() - before)
            if now - stats.started >= 1:
                performance = stats.report(now, camera.frames)
                print(performance)
                total_skipped += stats.skipped
                stats = FrameStats(now, camera.frames, last_timestamp=stats.last_timestamp)
            if not show:
                continue
            next_display = now + 1 / PREVIEW_FPS
            actual = metadata.get('ExposureTime') or 0
            mode = 'LOCKED' if locked else 'AUTO'
            info = (
                f'{mode}  Exposure {actual} us ({actual/frame_duration_us():.0%})  '
                f'Gain {(metadata.get("AnalogueGain") or 0):.2f}x  WB {metadata.get("ColourGains","?")}'
            )
            settling = now < settle or (locked and not controls_applied(controls, metadata))
            if settling:
                info += '  SETTLING'
            hint = message or HELP
            if all_mode:
                preview = all_preview(frame, results, info)
                hint = (
                    message
                    or '1 Green   2 Orange   3 Red   S Save   P Snapshot   Q Quit   |   HSV sliders paused'
                )
            else:
                panel_height = round(frame.shape[0] * PANEL / frame.shape[1])
                info = (
                    f'{DISPLAY_COLOURS[active].upper()}   {info}   Fragments {len(result.raw_fragments)}'
                    f'   Candidates {len(result.contours)}   Gap {settings.close_gap}'
                )
                if settings.lower[0] > settings.upper[0]:
                    info += '   Hue wraps'
                preview = build_preview(
                    frame, result, info, raw=raw, colour=MARKER_COLOURS_BGR[active], fragments=fragments
                )
            if sampling:
                hint = message or 'Click tape in Original | Esc cancel'
                if suggestion:
                    hint = f'HSV {suggestion.lower} to {suggestion.upper} | Enter apply | Esc cancel'
            if reset:
                hint = 'Reset this colour to defaults? Enter confirm | Esc cancel'
            width = preview.shape[1]
            ui.imshow(PREVIEW, np.vstack((preview, bar(width, performance), bar(width, hint))))
            key = ui.waitKey(1) & 0xFF
            if key in range(65, 91):
                key += 32
            if key == ord('q') and not quit_pending and (saved != profiles.roles or dirty_camera):
                message = 'Unsaved edits. Q again to discard, S to save, Esc to return.'
                quit_pending = True
                sampling = reset = False
                click = suggestion = None
                continue
            if key == ord('q') or any(
                ui.getWindowProperty(w, cv2.WND_PROP_VISIBLE) == 0 for w in (PREVIEW, CONTROLS)
            ):
                if saved != profiles.roles or dirty_camera:
                    print('Unsaved changes discarded.')
                break
            if key != 255:
                quit_pending = False
                message = ''
            if sampling or reset:
                if key == 27:
                    sampling = reset = False
                    click = suggestion = None
                elif click is not None:
                    try:
                        suggestion = sample_hsv(*click, settings)
                        message = ''
                    except ValueError as error:
                        suggestion = None
                        message = str(error)
                    click = None
                elif key in (10, 13) and (reset or suggestion):
                    _show_role_sliders(ui, MarkerProfiles().roles[active] if reset else suggestion)
                    sampling = reset = False
                    suggestion = None
                continue
            if key in map(ord, '123'):
                all_mode = False
                active = selected_role(key)
                settings = profiles.roles[active]
                _show_role_sliders(ui, settings)
            elif key == ord('4'):
                all_mode = True
            elif key == ord('h'):
                message = 'C sample | R reset | U restore | [ ] area +/-10 | - + area +/-1 | M mask | F outlines | Esc cancel'
            elif key == ord('l'):
                try:
                    controls = lock_current_controls(camera, metadata)
                except ValueError as error:
                    message = str(error)
                    continue
                last_manual = sync_manual(ui, controls)
                locked = dirty_camera = True
                settle = now + 1
            elif key == ord('a'):
                camera.set_controls({'AeEnable': True, 'AwbEnable': True})
                locked = False
                dirty_camera = True
                settle = now + 1
            elif key in (ord('s'), ord('p')):
                try:
                    if key == ord('p'):
                        destination = save_diagnostics(
                            snapshots_dir, frame, profiles, active, metadata, locked
                        )
                        message = f'Saved snapshot {destination.name}'
                    elif settling:
                        message = 'Camera controls are settling. Check actual values or press A to return to auto.'
                    elif any(
                        any(a > b for a, b in zip(v.lower[1:], v.upper[1:]))
                        for v in profiles.roles.values()
                    ):
                        message = 'Invalid S/V range. Check all three colours before saving.'
                    else:
                        save_marker_profiles(settings_path, profiles, metadata, locked)
                        saved = profiles.roles
                        dirty_camera = False
                        message = 'Saved all three colours and current camera values.'
                        if not locked:
                            message += ' Auto active. Setup locks these values.'
                except (OSError, ValueError, cv2.error) as error:
                    message = f'Could not save: {error}'
                print(message)
            elif not all_mode:
                if key == ord('c'):
                    sampling = True
                elif key == ord('r'):
                    reset = True
                elif key == ord('u'):
                    _show_role_sliders(ui, saved[active])
                elif key == ord('m'):
                    raw = not raw
                elif key == ord('f'):
                    fragments = not fragments
                elif chr(key) in '[]-+=':
                    adjust_area(ui, CONTROLS, key, settings)
    except KeyboardInterrupt:
        print('Colour test stopped.')
    finally:
        try:
            if started:
                camera.stop()
        finally:
            ui.destroyAllWindows()
        if 'stats' in locals():
            print(f'Estimated skipped frames: {total_skipped + stats.skipped}')


def main():
    # Picamera2 is only available on the Pi; processing tests run on a laptop.
    from picamera2 import Picamera2

    with Picamera2() as camera:
        configure_camera(camera)
        run_colour_test(camera, COLOUR_PATH, SNAPSHOTS_DIR)


if __name__ == '__main__':
    main()
