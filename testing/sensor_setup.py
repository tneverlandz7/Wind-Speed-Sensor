"""Guided ROI/pivot and fixed-camera setup. Run on Pi desktop: python sensor_setup.py."""

from collections import Counter
import math
import time

import cv2
import numpy as np

from camera_config import (
    SENSOR_MODE,
    camera_controls_from_metadata,
    capture_frame,
    configure_camera,
    frame_duration_us,
    lock_current_controls,
    require_frame_period,
)
from colour_processing import colour_masks
from live_colours import LiveColourControls
from colour_test import bar, camera_limits, controls_applied
from sensor_config import MODEL_PATH, ROOT, SETUP_PATH, load_setup, save_setup, tracking_config
from marker_profiles import DISPLAY_COLOURS, MARKER_COLOURS_BGR, PLATE_ROLES, load_marker_profiles
from rectangular_marker import learn_marker_template, reference_angle
from reference_config import (
    build_assembly_profile,
    relock_profile,
    make_reference_setup,
    project_reference_roi,
    realign_reference_setup,
)
from sensor_runtime import (
    LIVE_ZERO_DURATION_SECONDS,
    LIVE_ZERO_MIN_SAMPLES,
    angular_difference,
    check_session_zero,
    highlight_colour_matches,
    render_observation,
    summarise_observations,
)
from plate_calibration import load_bundle
import reference_tracking
from reference_tracking import box_centre, detect_reference_markers
from sensor_io import fingerprint

MARKER_CAPTURE_SECONDS = 2.0
MARKER_MIN_VALID_FRACTION = 0.75
FIXED_ROLES = ('yellow', 'red')


class TemplateCaptureError(ValueError):
    """The stationary marker capture can be repeated without losing alignment."""


class CaptureCancelled(KeyboardInterrupt):
    """The operator cancelled a capture with a preview key."""


def _candidate_contours(mask, min_area):
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return [contour for contour in contours if cv2.contourArea(contour) >= min_area]


def _setup_masks(frame, settings, roles, roi):
    x, y, w, h = roi
    region = frame[y : y + h, x : x + w]
    return {role: colour_masks(region, settings[role]) for role in roles}


def _render_setup_preview(frame, masks, settings, roi):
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
        for contour in _candidate_contours(processed, settings[role].min_area):
            bx, by, bw, bh = cv2.boundingRect(contour)
            top_left = (round((x + bx) * scale_x), round((y + by) * scale_y))
            bottom_right = (round((x + bx + bw - 1) * scale_x), round((y + by + bh - 1) * scale_y))
            cv2.rectangle(view, top_left, bottom_right, MARKER_COLOURS_BGR[role], 2)
    return view


def reusable_profile(previous_setup, profiles):
    """Find reusable shared geometry. Moving-marker tuning is checked per plate."""
    if previous_setup is None:
        return None
    profile = previous_setup['profile']
    camera = profile['shared']['camera']
    if camera['frame_duration_us'] != frame_duration_us() or fingerprint(camera.get('sensor')) != fingerprint(
        SENSOR_MODE
    ):
        return None
    fixed = {role: profiles.payload()[role] for role in ('yellow', 'red')}
    if fingerprint(profile['shared']['fixed_roles']) != fingerprint(fixed):
        return None
    return profile


def begin_setup_preview(camera, tuning_path):
    """Start with actual saved-frame controls, or automatic controls pending l."""
    profiles = load_marker_profiles(tuning_path)
    require_frame_period(profiles.frame_duration_us)
    saved = profiles.controls
    configure_camera(camera)
    if saved is not None:
        camera.set_controls(dict(saved, AeEnable=False, AwbEnable=False))
    else:
        camera.set_controls({'AeEnable': True, 'AwbEnable': True})
    camera.start()
    return saved


def angle_statistics(angles, total_samples, *, min_valid_fraction=0.9, min_samples=30):
    rows = [dict(raw_angle_deg=angle, angle_deg=angle, status='ok') for angle in angles]
    rows.extend(dict(status='not_visible') for _ in range(total_samples - len(rows)))
    return summarise_observations(rows, min_samples=min_samples, min_valid_fraction=min_valid_fraction)


def validate_template_stability(angles, total_samples):
    return angle_statistics(angles, total_samples, min_valid_fraction=MARKER_MIN_VALID_FRACTION)['quality_ok']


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
                line = bar(view.shape[1], f'Capture {progress:.0%}   Visible {valid_count}/{len(samples)}')
                cv2.line(line, (0, 30), (int(progress * view.shape[1]), 30), (80, 210, 120), 3)
                cv2.imshow(title, np.vstack((view, line)))
                if cv2.waitKey(1) & 0xFF in (27, ord('q')):
                    raise CaptureCancelled
    finally:
        if preview and samples:
            cv2.destroyWindow(title)
    return samples


def capture_template(camera, profiles, role, roi, refs):
    x, y, _, _ = roi
    settings = profiles.roles
    rejections = Counter()

    def measure(masks):
        current, _ = _fixed_centres_from_masks(masks, settings, roi)
        tolerance = max(2.0, 0.01 * math.dist(refs['yellow'], refs['red']))
        if any(math.dist(current[key], refs[key]) > tolerance for key in refs):
            raise ValueError('The orange or red reference moved since alignment.')
        raw, processed = masks[role]
        candidates = _candidate_contours(processed, settings[role].min_area)
        if len(candidates) != 1:
            raise ValueError(f'Found {len(candidates)} {role} candidates above Min area. Need exactly one.')
        bx, by, bw, bh = cv2.boundingRect(candidates[0])
        if bx == 0 or by == 0 or bx + bw >= processed.shape[1] or by + bh >= processed.shape[0]:
            raise ValueError(f'The {role} marker touches the image or crop boundary.')
        box = np.s_[by : by + bh, bx : bx + bw]
        outline = np.zeros((bh, bw), np.uint8)
        cv2.drawContours(outline, candidates, 0, 255, cv2.FILLED, offset=(-bx, -by))
        marker = processed[box] & outline
        if np.count_nonzero(raw[box] & marker) < 0.9 * np.count_nonzero(marker):
            raise ValueError(f'Too much of the {role} marker is filled by Gap close.')
        origin_x, origin_y = x + bx, y + by
        pivot = (current['yellow'][0] - origin_x, current['yellow'][1] - origin_y)
        reference = (current['red'][0] - origin_x, current['red'][1] - origin_y)
        template = learn_marker_template(marker, pivot, reference)
        if reference_tracking.TRACKING_METHOD == 'bounding':
            centre = box_centre((0, 0, bw, bh))
        else:
            moments = cv2.moments(marker, binaryImage=True)
            centre = (moments['m10'] / moments['m00'], moments['m01'] / moments['m00'])
        return reference_angle(pivot, reference, centre), template

    def observe(frame):
        masks = _setup_masks(frame, settings, (*FIXED_ROLES, role), roi)
        try:
            sample = measure(masks)
            status = 'Frame accepted. Keep the plate still.'
        except ValueError as error:
            sample = None
            status = str(error)
            rejections[status] += 1
        view = _render_setup_preview(frame, masks, settings, roi)
        view = cv2.copyMakeBorder(view, 0, 26, 0, 0, cv2.BORDER_CONSTANT, value=(0, 0, 0))
        cv2.putText(
            view,
            status,
            (8, view.shape[0] - 8),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
        return sample, view

    samples = capture_stable_angles(
        camera,
        observe,
        f'Hold {role} marker fully visible for {MARKER_CAPTURE_SECONDS:g} s | q cancels',
        duration=MARKER_CAPTURE_SECONDS,
    )
    valid = [sample for sample in samples if sample is not None]
    angles = [angle for angle, _ in valid]
    if not validate_template_stability(angles, len(samples)):
        stats = angle_statistics(angles, len(samples), min_valid_fraction=MARKER_MIN_VALID_FRACTION)
        detail = ''
        if len(samples) < 30:
            detail += ' Too few frames were processed during capture.'
        if stats['std_angle_deg'] is not None and stats['std_angle_deg'] > 1:
            detail += f" Angle variation was {stats['std_angle_deg']:.2f} degrees SD (maximum 1)."
        if rejections:
            reason, count = rejections.most_common(1)[0]
            detail += f' Most common rejection affected {count} frames. {reason}'
        raise TemplateCaptureError(
            f'{role} template needs a steady angle and at least 30 valid frames '
            f'({MARKER_MIN_VALID_FRACTION:.0%} of the sample or more) over {MARKER_CAPTURE_SECONDS:g} seconds. '
            f'Found a complete marker in {len(valid)}/{len(samples)} frames.{detail}'
        )
    # A representative observed rectangle preserves the rigid template geometry.
    median = float(np.median([item['area_ratio'] for _, item in valid]))
    return min(valid, key=lambda sample: abs(sample[1]['area_ratio'] - median))[1]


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
    return dict(stats, setup_id=setup['setup_id'], measured_at_epoch_s=time.time(), capture_duration_s=duration)


def capture_alignment_zeros(camera, setup, config, previous_setup):
    try:
        bundle = load_bundle(MODEL_PATH, setup, keep_compatible=True)
    except FileNotFoundError:
        return
    except ValueError as error:
        print(f'Cannot use the active calibration: {error}')
        return
    if not bundle['curves']:
        print(
            'No compatible calibration. If the assembly is unchanged, run calibrate_from_csv.py with the original recording and reference CSV.'
        )
        return
    if previous_setup:
        checks = {}
        for plate, evidence in previous_setup.get('zero_checks', {}).items():
            if (
                plate in PLATE_ROLES
                and isinstance(evidence, dict)
                and evidence.get('setup_id') in {setup['setup_id']}
            ):
                checks[plate] = evidence
        if checks:
            setup['zero_checks'] = checks
    for plate, curve in bundle['curves'].items():
        if check_session_zero(setup, bundle, curve):
            continue
        answer = (
            input(
                f'Turn airflow off and expose the {plate} marker at natural rest. '
                'Press Enter to check for five seconds, skip to defer, or Q to cancel: '
            )
            .strip()
            .lower()
        )
        if answer == 'q':
            raise CaptureCancelled
        if answer == '':
            evidence = capture_zero_evidence(camera, setup, config, plate)
        else:
            evidence = dict(
                angle_statistics([], 0), setup_id=setup['setup_id'], measured_at_epoch_s=time.time()
            )
        setup.setdefault('zero_checks', {})[plate] = evidence
        if not check_session_zero(setup, bundle, curve):
            print('No passing zero check. With airflow off, press Z in wind_sensor.py before measuring speed.')


def _fixed_centres(frame, profiles, roi):
    settings = profiles.roles
    masks = _setup_masks(frame, settings, FIXED_ROLES, roi)
    return _fixed_centres_from_masks(masks, settings, roi)


def _fixed_centres_from_masks(masks, settings, roi):
    x, y, w, h = roi
    found = {}
    areas = {}
    for role in FIXED_ROLES:
        colour = DISPLAY_COLOURS[role]
        _, mask = masks[role]
        contours = _candidate_contours(mask, settings[role].min_area)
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
    if span < 50:
        raise ValueError('Orange pivot and red reference must be at least 50 pixels apart.')
    return found, {role: area / (span * span) for role, area in areas.items()}


def capture_reference_alignment(camera, profiles, frame_size, *, preview=True, expected_areas=None,
                                warn_area_change=False):
    """Acquire complete fixed references from a stable full-frame batch."""
    full_roi = (0, 0, *frame_size)
    settings = profiles.roles

    def observe(frame):
        masks = _setup_masks(frame, settings, FIXED_ROLES, full_roi)
        view = _render_setup_preview(frame, masks, settings, full_roi) if preview else None
        try:
            sample = _fixed_centres_from_masks(masks, settings, full_roi)
            if preview:
                pivot, red = (sample[0][k] for k in FIXED_ROLES)

                def pixel(point):
                    return tuple(round(a * b / c) for a, b, c in zip(point, view.shape[1::-1], frame_size))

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
        math.degrees(math.atan2(found['red'][1] - found['yellow'][1], found['red'][0] - found['yellow'][0]))
        for found, area in valid
        if all(
            math.dist(found[role], refs[role]) <= tolerance and 0.75 <= area[role] / ratios[role] <= 1.25
            for role in roles
        )
    ]
    stats = angle_statistics(angles, len(samples), min_valid_fraction=MARKER_MIN_VALID_FRACTION)
    if span < 50 or not stats['quality_ok']:
        raise ValueError(error)
    for role, expected in (expected_areas or {}).items():
        if not 0.75 <= ratios[role] / expected <= 1.25:
            message = f'{DISPLAY_COLOURS[role]} reference area changed. Check marker and camera view.'
            if not warn_area_change:
                raise ValueError(message)
            print(f'WARNING  {message} Continuing with stable references.')
    return refs, ratios


def acquire_run_alignment(camera, setup, *, preview, run_profiles=None):
    config = tracking_config(setup)
    frame_size = setup['profile']['shared']['camera']['frame_size']
    print('Checking orange and red references. Keep the camera still.')
    centres, _ = capture_reference_alignment(
        camera, run_profiles if run_profiles is not None else config.profiles, frame_size,
        preview=preview, expected_areas=config.fixed_area_ratios, warn_area_change=run_profiles is not None,
    )
    active = realign_reference_setup(setup, centres)
    print(f"Reference alignment {'verified' if active is setup else 'updated for this run'}.")
    return active


def prepare_run(camera, setup, preview, *, run_profiles=None):
    """Only live measurement supplies a private copy of the colour profiles."""
    live = {} if run_profiles is None else {'run_profiles': run_profiles}
    if not preview:
        return acquire_run_alignment(camera, setup, preview=False, **live)
    profiles = tracking_config(setup).profiles
    controls = setup['controls']
    while True:
        if run_profiles is None:
            controls = adjust_camera(camera, profiles, controls)
        else:
            controls = adjust_camera(camera, run_profiles, controls, saved_roles=profiles.roles)
        profile = relock_profile(setup['profile'], controls)
        active = make_reference_setup(profile, setup['session_geometry'])
        if setup['setup_id'] == active['setup_id']:
            active = setup
        while True:
            try:
                return acquire_run_alignment(camera, active, preview=True, **live)
            except ValueError as error:
                print(error)
                key = input('Enter retry alignment | B camera controls | Q quit: ').strip().lower()
                if key == 'q':
                    raise CaptureCancelled
                if key == 'b':
                    break


def adjust_camera(camera, profiles, saved, ui=cv2, *, saved_roles=None):
    """Framing only. Never edit the colour settings file."""
    window = '1/5 Camera | A auto | L lock | Enter continue | Q quit'
    colours = None
    if saved_roles is not None:
        window = 'Live camera | A auto | L lock | Enter continue | Q quit'
        colours = LiveColourControls(ui, profiles, saved_roles)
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
        masks = _setup_masks(frame, profiles.roles, profiles.roles, roi)
        view = _render_setup_preview(frame, masks, profiles.roles, roi)
        labels_now = []
        for role, (_, mask) in masks.items():
            contours = _candidate_contours(mask, profiles.roles[role].min_area)
            area = max(map(cv2.contourArea, contours), default=0)
            labels_now.append(f'{DISPLAY_COLOURS[role]} {len(contours)} ({area:.0f} px^2)')
        ready = saved and now >= settle and controls_applied(saved, metadata)
        mode = 'LOCKED' if ready else ('Settling' if saved else 'AUTO - press L to lock')
        info = f"{mode} | Exposure {metadata.get('ExposureTime','?')} us | Gain {metadata.get('AnalogueGain','?')} | WB {'locked' if saved else 'auto'}"
        panels = [view, bar(666, '    '.join(labels_now)), bar(666, info)]
        if colours:
            panels.append(colours.show(masks))
        ui.imshow(window, np.vstack(panels))
        key = ui.waitKey(25) & 255
        if colours:
            colours.handle(key)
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


def choose_roi(frame, enabled=True, *, previous=None):
    """Use a custom selector to distinguish Enter on an empty image from quit."""
    full = (0, 0, *frame.shape[1::-1])
    if not enabled:
        return full
    scale = 1000 / frame.shape[1]
    image = cv2.resize(frame, (1000, round(frame.shape[0] * scale)))
    height, width = image.shape[:2]
    window = '3/5 Crop'
    start = end = None
    dragging = False

    def mouse(event, x, y, flags, data):
        nonlocal start, end, dragging
        point = (max(0, min(width, x)), max(0, min(height, y)))
        if event == cv2.EVENT_LBUTTONDOWN and y < height:
            start = end = point
            dragging = True
        elif dragging:
            end = point
            if event == cv2.EVENT_LBUTTONUP:
                dragging = False

    cv2.namedWindow(window, cv2.WINDOW_AUTOSIZE)
    try:
        cv2.setMouseCallback(window, mouse)
        hint = 'Drag around both references and full swing | Enter accepts or uses full frame | Q cancel'
        if previous:
            hint += ' | R reuse'
        while True:
            view = image.copy()
            if start:
                cv2.rectangle(view, start, end, (255, 180, 0), 2)
            cv2.imshow(window, np.vstack((view, bar(width, hint))))
            key = cv2.waitKey(20) & 255
            if key in (27, ord('q'), ord('Q')):
                raise CaptureCancelled
            if previous and key in (ord('r'), ord('R')):
                return previous
            if key in (10, 13) and not dragging:
                if not start or start[0] == end[0] or start[1] == end[1]:
                    return full
                x0, x1 = sorted(round(x * frame.shape[1] / width) for x in (start[0], end[0]))
                y0, y1 = sorted(round(y * frame.shape[0] / height) for y in (start[1], end[1]))
                return x0, y0, x1 - x0, y1 - y0
    finally:
        cv2.destroyWindow(window)


def select_crop(frame, profiles, refs, previous):
    corners = previous['session_geometry']['roi_corners'] if previous and previous['crop_enabled'] else None
    projected = None
    if corners:
        try:
            projected = project_reference_roi(corners, refs['yellow'], refs['red'], frame.shape[1::-1])
        except ValueError as error:
            print(error)
    while True:
        roi = choose_roi(frame, previous=projected)
        try:
            centres, _ = _fixed_centres(frame, profiles, roi)
            tolerance = max(2.0, 0.01 * math.dist(refs['yellow'], refs['red']))
            if any(math.dist(centres[k], refs[k]) > tolerance for k in refs):
                raise ValueError('The crop must contain both verified references.')
            return roi, corners if roi == projected else None
        except ValueError as error:
            print(error, 'Redraw the crop or press Enter for full frame.')
            if roi == (0, 0, *frame.shape[1::-1]):
                raise


def verify_setup(camera, setup, previous):
    config = tracking_config(setup)
    zero = None
    while True:
        frame, _ = capture_frame(camera)
        observation = detect_reference_markers(
            frame, config, fixed_references=True, use_visible_candidate=True
        )
        obs = observation.plates['thick']
        angle = obs.reference_angle_deg if obs.valid else None
        row = dict(
            thick_reference_angle_deg=angle,
            thick_status=obs.status,
            thick_source=obs.fit.source if obs.fit else None,
            thick_deflection_deg=(
                angular_difference(angle, zero) if angle is not None and zero is not None else None
            ),
        )
        message = 'Z preview zero (optional) | S save | Q cancel'
        view = render_observation(frame, observation, setup, row, message)
        cv2.imshow('5/5 Verify green plate', view)
        key = cv2.waitKey(30) & 255
        if key in (ord('z'), ord('Z')):
            if angle is None:
                print('Wait for a valid green fit before setting preview zero.')
            else:
                zero = angle
        if key in (ord('s'), ord('S')):
            cv2.destroyAllWindows()
            capture_alignment_zeros(camera, setup, config, previous)
            save_setup(SETUP_PATH, setup)
            print(f'Saved {SETUP_PATH}. Preview zero was not saved.')
            return
        if key in (27, ord('q'), ord('Q')):
            raise CaptureCancelled


def main():
    tuning_path = ROOT / 'colour_settings.json'
    if not tuning_path.exists():
        raise ValueError('Run colour_test.py, tune all three marker colours and press s.')
    profiles = load_marker_profiles(tuning_path)
    try:
        previous = load_setup(SETUP_PATH)
    except (FileNotFoundError, ValueError):
        previous = None
    from picamera2 import Picamera2

    with Picamera2() as camera:
        try:
            saved = begin_setup_preview(camera, tuning_path)
            while True:
                saved = adjust_camera(camera, profiles, saved)
                profiles.controls = saved
                cached = reusable_profile(previous, profiles)
                size = tuple(camera.camera_configuration()['main']['size'])
                if cached and tuple(cached['shared']['camera']['frame_size']) != size:
                    cached = None
                while True:
                    try:
                        refs, areas = capture_reference_alignment(camera, profiles, size)
                        frame, _ = capture_frame(camera)
                        break
                    except ValueError as error:
                        print(error)
                        answer = input('Enter retry | B camera | Q quit: ').strip().lower()
                        if answer == 'q':
                            raise CaptureCancelled
                        if answer == 'b':
                            refs = None
                            break
                if not refs:
                    continue
                if cached and any(
                    abs(areas[k] / cached['shared']['fixed_area_ratios'][k] - 1) > 0.25 for k in FIXED_ROLES
                ):
                    print('Reference areas changed. A fresh template is required.')
                    cached = None
                try:
                    roi, corners = select_crop(frame, profiles, refs, previous if cached else None)
                    break
                except ValueError:
                    print('Check framing and realign the references.')
            profile = None
            if (
                cached
                and cached['plates']['thick']['template']
                and fingerprint(cached['roles']['green']) == fingerprint(profiles.payload()['green'])
            ):
                answer = input('4/5 Green template | Enter reuse | R relearn | Q cancel: ').strip().lower()
                if answer == 'q':
                    raise CaptureCancelled
                if not answer:
                    profile = relock_profile(cached, saved)
            while profile is None:
                if input('4/5 Expose complete green tape. Enter capture | Q cancel: ').strip().lower() == 'q':
                    raise CaptureCancelled
                try:
                    template = capture_template(camera, profiles, 'green', roi, refs)
                except TemplateCaptureError as error:
                    print(error)
                    continue
                profile = build_assembly_profile(
                    profiles,
                    {'thick': template},
                    areas,
                    frame_size=size,
                    physical_assembly=cached['shared']['physical_assembly'] if cached else None,
                )
            geometry = dict(refs, roi=roi, roi_corners=corners)
            verify_setup(camera, make_reference_setup(profile, geometry), previous)
        except CaptureCancelled:
            print('Setup cancelled. Previous setup unchanged.')
        finally:
            camera.stop()
            cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt, EOFError) as error:
        print(f'Setup stopped: {error}')
