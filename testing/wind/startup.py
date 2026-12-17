"""Camera controls, reference acquisition and zero checks shared across sessions."""

import math
import time

import cv2
import numpy as np

from .assembly import make_reference_setup, realign_reference_setup, relock_profile
from .calibration_stats import summarise_observations
from .camera_config import camera_controls_from_metadata, capture_frame, lock_current_controls
from .colour_controls import LiveColourControls, bar, camera_limits, controls_applied
from .colour_processing import colour_masks
from .geometry import MIN_REFERENCE_SPAN_PX, RECOMMENDED_REFERENCE_SPAN_PX
from .marker_profiles import DISPLAY_COLOURS, MARKER_COLOURS_BGR
from .preview import highlight_colour_matches, render_observation
from .sensor_config import tracking_config
from .sensor_runtime import LIVE_ZERO_DURATION_SECONDS, LIVE_ZERO_MIN_SAMPLES
from .tracking import detect_reference_markers

MARKER_CAPTURE_SECONDS = 2.0
MARKER_MIN_VALID_FRACTION = 0.75
FIXED_ROLES = ('yellow', 'red')


class CaptureCancelled(KeyboardInterrupt):
    """The operator cancelled a capture with a preview key."""


def candidate_contours(mask, min_area):
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return [contour for contour in contours if cv2.contourArea(contour) >= min_area]


def setup_masks(frame, settings, roles, roi):
    x, y, w, h = roi
    region = frame[y : y + h, x : x + w]
    return {role: colour_masks(region, settings[role]) for role in roles}


def render_setup_preview(frame, masks, settings, roi):
    """Highlight colour matches before setup has learned the marker geometry."""
    x, y, w, h = roi
    view = cv2.resize(frame, (666, 495))
    scale_x = view.shape[1] / frame.shape[1]
    scale_y = view.shape[0] / frame.shape[0]
    raw_matches = np.zeros(frame.shape[:2], np.uint8)
    region = raw_matches[y : y + h, x : x + w]
    for raw, _ in masks.values():
        region |= raw
    highlight_colour_matches(view, (raw_matches,))
    for role, (_, processed) in masks.items():
        for contour in candidate_contours(processed, settings[role].min_area):
            bx, by, bw, bh = cv2.boundingRect(contour)
            top_left = (round((x + bx) * scale_x), round((y + by) * scale_y))
            bottom_right = (round((x + bx + bw - 1) * scale_x), round((y + by + bh - 1) * scale_y))
            cv2.rectangle(view, top_left, bottom_right, MARKER_COLOURS_BGR[role], 2)
    return view


def angle_statistics(angles, total_samples, *, min_valid_fraction=0.9, min_samples=30):
    rows = [dict(raw_angle_deg=angle, angle_deg=angle, status='ok') for angle in angles]
    rows.extend(dict(status='not_visible') for _ in range(total_samples - len(rows)))
    return summarise_observations(rows, min_samples=min_samples, min_valid_fraction=min_valid_fraction)


def capture_stable_angles(camera, observe, title, duration=5.0, *, preview=True):
    """Collect a stationary pose with live feedback and a cancellable preview."""
    samples = []
    valid_count = 0
    deadline = time.monotonic() + duration
    try:
        while (now := time.monotonic()) < deadline:
            frame, _ = capture_frame(camera)
            sample, view = observe(frame)
            samples.append(sample)
            if preview:
                valid_count += sample is not None
                progress = 1 - (deadline - now) / duration
                line = bar(
                    view.shape[1], f'Capture {progress:.0%}   Visible {valid_count}/{len(samples)}'
                )
                cv2.line(line, (0, 30), (int(progress * view.shape[1]), 30), (80, 210, 120), 3)
                cv2.imshow(title, np.vstack((view, line)))
                if cv2.waitKey(1) & 0xFF in (27, ord('q')):
                    raise CaptureCancelled
    finally:
        if preview and samples:
            cv2.destroyWindow(title)
    return samples


def capture_zero_evidence(camera, setup, config, plate, *, fixed_references=False):
    def observe(frame):
        result = detect_reference_markers(
            frame, config, fixed_references=fixed_references, use_visible_candidate=fixed_references
        )
        observation = result.plates[plate]
        row = {
            f'{plate}_reference_angle_deg': observation.reference_angle_deg,
            f'{plate}_status': observation.status,
        }
        return observation.reference_angle_deg, render_observation(frame, result, setup, row)

    duration = LIVE_ZERO_DURATION_SECONDS if fixed_references else 5.0
    minimum = LIVE_ZERO_MIN_SAMPLES if fixed_references else 30
    samples = capture_stable_angles(
        camera, observe, f'{plate} zero check ({duration:g} s) | q cancels', duration=duration
    )
    stats = angle_statistics(
        [angle for angle in samples if angle is not None], len(samples), min_samples=minimum
    )
    return dict(
        stats, setup_id=setup['setup_id'], measured_at_epoch_s=time.time(), capture_duration_s=duration
    )


def fixed_centres(frame, profiles, roi):
    settings = profiles.roles
    masks = setup_masks(frame, settings, FIXED_ROLES, roi)
    return fixed_centres_from_masks(masks, settings, roi)


def fixed_centres_from_masks(masks, settings, roi):
    x, y, w, h = roi
    found = {}
    areas = {}
    for role in FIXED_ROLES:
        colour = DISPLAY_COLOURS[role]
        _, mask = masks[role]
        contours = candidate_contours(mask, settings[role].min_area)
        if len(contours) != 1:
            raise ValueError(f'Need exactly one clear {colour} marker in setup view.')
        cx, cy, cw, ch = cv2.boundingRect(contours[0])
        if cx <= 0 or cy <= 0 or cx + cw >= w or cy + ch >= h:
            raise ValueError(f'{colour} reference touches the image or crop boundary.')
        m = cv2.moments(contours[0])
        if not m['m00']:
            raise ValueError(f'{colour} marker has no measurable area.')
        found[role] = (m['m10'] / m['m00'] + x, m['m01'] / m['m00'] + y)
        areas[role] = float(m['m00'])
    span = math.dist(found['yellow'], found['red'])
    if span < MIN_REFERENCE_SPAN_PX:
        raise ValueError(f'Orange pivot and red reference must be at least {MIN_REFERENCE_SPAN_PX} pixels apart.')
    return found, {role: area / (span * span) for role, area in areas.items()}


def capture_reference_alignment(
    camera, profiles, frame_size, *, preview=True, expected_areas=None, warn_area_change=False
):
    """Acquire complete fixed references from a stable full-frame batch."""
    full_roi = (0, 0, *frame_size)
    settings = profiles.roles

    def observe(frame):
        masks = setup_masks(frame, settings, FIXED_ROLES, full_roi)
        view = render_setup_preview(frame, masks, settings, full_roi) if preview else None
        try:
            sample = fixed_centres_from_masks(masks, settings, full_roi)
            if preview:
                pivot, red = (sample[0][k] for k in FIXED_ROLES)

                def pixel(point):
                    return tuple(
                        round(a * b / c) for a, b, c in zip(point, view.shape[1::-1], frame_size)
                    )

                cv2.line(view, pixel(pivot), pixel(red), (255, 255, 255), 1)
                view = np.vstack(
                    (
                        view,
                        bar(
                            view.shape[1],
                            f'Orange {pivot[0]:.1f},{pivot[1]:.1f}   Red {red[0]:.1f},{red[1]:.1f}   Span {math.dist(pivot,red):.1f} px',
                        ),
                    )
                )
            return sample, view
        except ValueError:
            return None, view

    preview_args = {} if preview else {'preview': False}
    samples = capture_stable_angles(
        camera,
        observe,
        f'Keep both fixed markers visible for {MARKER_CAPTURE_SECONDS:g} s | q cancels',
        duration=MARKER_CAPTURE_SECONDS,
        **preview_args,
    )
    valid = [sample for sample in samples if sample is not None]
    error = (
        f'Need a stable, unambiguous orange pivot and red reference for {MARKER_CAPTURE_SECONDS:g} seconds. '
        f'Found both markers in {len(valid)}/{len(samples)} frames before stability checks.'
    )
    if not valid:
        raise ValueError(error)
    roles = ('yellow', 'red')
    refs = {role: tuple(np.median([sample[0][role] for sample in valid], axis=0)) for role in roles}
    ratios = {role: float(np.median([sample[1][role] for sample in valid])) for role in roles}
    span = math.dist(refs['yellow'], refs['red'])
    tolerance = max(2.0, 0.01 * span)
    angles = [
        math.degrees(
            math.atan2(found['red'][1] - found['yellow'][1], found['red'][0] - found['yellow'][0])
        )
        for found, area in valid
        if all(
            math.dist(found[role], refs[role]) <= tolerance and 0.75 <= area[role] / ratios[role] <= 1.25
            for role in roles
        )
    ]
    stats = angle_statistics(angles, len(samples), min_valid_fraction=MARKER_MIN_VALID_FRACTION)
    if span < MIN_REFERENCE_SPAN_PX or not stats['quality_ok']:
        raise ValueError(error)
    if span < RECOMMENDED_REFERENCE_SPAN_PX:
        print(
            f'WARNING  Orange and red are only {span:.1f} pixels apart. '
            f'Aim for at least {RECOMMENDED_REFERENCE_SPAN_PX} pixels for better angular accuracy.'
        )
    for role, expected in (expected_areas or {}).items():
        if not 0.75 <= ratios[role] / expected <= 1.25:
            message = f'{DISPLAY_COLOURS[role]} reference area changed. Check marker and camera view.'
            if not warn_area_change:
                raise ValueError(message)
            print(f'WARNING  {message} Continuing with stable references.')
    return refs, ratios


def acquire_run_alignment(camera, setup, *, preview, run_profiles=None, warn_area_change=False):
    config = tracking_config(setup)
    frame_size = setup['profile']['shared']['camera']['frame_size']
    print('Checking orange and red references. Keep the camera still.')
    centres, _ = capture_reference_alignment(
        camera,
        run_profiles if run_profiles is not None else config.profiles,
        frame_size,
        preview=preview,
        expected_areas=config.fixed_area_ratios,
        warn_area_change=warn_area_change,
    )
    active = realign_reference_setup(setup, centres)
    print(f"Reference alignment {'verified' if active is setup else 'updated for this run'}.")
    return active


def prepare_run(camera, setup, preview, *, run_profiles=None, warn_area_change=False, allow_sampling=False):
    """Keep colour edits across retries without modifying the saved setup."""
    alignment = dict(run_profiles=run_profiles, warn_area_change=warn_area_change)
    if not preview:
        return acquire_run_alignment(camera, setup, preview=False, **alignment)
    profiles = tracking_config(setup).profiles
    controls = setup['controls']
    while True:
        if run_profiles is None:
            controls = adjust_camera(camera, profiles, controls)
        else:
            options = {'saved_roles': profiles.roles}
            if allow_sampling:
                options['allow_sampling'] = True
            controls = adjust_camera(camera, run_profiles, controls, **options)
        profile = relock_profile(setup['profile'], controls)
        active = make_reference_setup(profile, setup['session_geometry'])
        if setup['setup_id'] == active['setup_id']:
            active = setup
        while True:
            try:
                return acquire_run_alignment(camera, active, preview=True, **alignment)
            except ValueError as error:
                print(error)
                key = input('Enter retry alignment | B camera controls | Q quit: ').strip().lower()
                if key == 'q':
                    raise CaptureCancelled
                if key == 'b':
                    break


def adjust_camera(camera, profiles, saved, ui=cv2, *, saved_roles=None, allow_sampling=False):
    """Framing only. Never edit the colour settings file."""
    window = '1/5 Camera | A auto | L lock | Enter continue | Q quit'
    colours = None
    if saved_roles is not None:
        window = 'Live camera | A auto | L lock | Enter continue | Q quit'
        colours = LiveColourControls(ui, profiles, saved_roles, allow_sampling=allow_sampling)
    sliders = 'Exposure and gain'
    labels = ('Exposure us', 'Gain x10')
    limits = camera_limits(camera)
    ui.namedWindow(sliders, cv2.WINDOW_NORMAL)
    for label, (low, high) in zip(labels, limits):
        ui.createTrackbar(label, sliders, low, high, lambda value: None)
        if hasattr(ui, 'setTrackbarMin'):
            ui.setTrackbarMin(label, sliders, low)

    def read():
        return tuple(ui.getTrackbarPos(k, sliders) for k in labels)

    def sync(controls):
        values = (controls['ExposureTime'], round(controls['AnalogueGain'] * 10))
        for k, value, (low, high) in zip(labels, values, limits):
            ui.setTrackbarPos(k, sliders, min(high, max(low, value)))
        return read()

    manual = sync(saved) if saved else None
    settle = time.monotonic() + 1
    while True:
        frame, metadata = capture_frame(camera)
        now = time.monotonic()
        current = read()
        if saved and manual != current:
            changes = {}
            if current[0] != manual[0]:
                changes['ExposureTime'] = current[0]
            if current[1] != manual[1]:
                changes['AnalogueGain'] = current[1] / 10
            camera.set_controls(changes)
            saved = dict(saved, **changes)
            settle = now + 1
            manual = current
        if colours:
            colours.read()
        roi = (0, 0, *frame.shape[1::-1])
        masks = setup_masks(frame, profiles.roles, profiles.roles, roi)
        view = render_setup_preview(frame, masks, profiles.roles, roi)
        labels_now = []
        for role, (_, mask) in masks.items():
            contours = candidate_contours(mask, profiles.roles[role].min_area)
            area = max(map(cv2.contourArea, contours), default=0)
            labels_now.append(f'{DISPLAY_COLOURS[role]} {len(contours)} ({area:.0f} px^2)')
        ready = saved and now >= settle and controls_applied(saved, metadata)
        mode = 'LOCKED' if ready else ('Settling' if saved else 'AUTO - press L to lock')
        info = f"{mode} | Exposure {metadata.get('ExposureTime','?')} us | Gain {metadata.get('AnalogueGain','?')} | WB {'locked' if saved else 'auto'}"
        panels = [view, bar(666, '    '.join(labels_now)), bar(666, info)]
        if colours:
            panels.append(colours.show(masks))
        ui.imshow(window, np.vstack(panels))
        if colours and allow_sampling:
            colours.bind_preview(window, frame, view)
        key = ui.waitKey(25) & 255
        if colours and colours.handle(key):
            continue
        if key in (27, ord('q'), ord('Q')):
            raise CaptureCancelled
        if key in (ord('a'), ord('A')):
            camera.set_controls({'AeEnable': True, 'AwbEnable': True})
            saved = None
        elif key in (ord('l'), ord('L')):
            try:
                saved = lock_current_controls(camera, metadata)
            except ValueError as error:
                print(error)
                continue
            manual = sync(saved)
            settle = now + 1
        elif key in (10, 13):
            if ready:
                ui.destroyAllWindows()
                return camera_controls_from_metadata(metadata)
            print(
                'Press L to lock camera controls.'
                if not saved
                else 'Wait for the camera to settle, or use A to retry.'
            )
