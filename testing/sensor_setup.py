"""Guided ROI/pivot and fixed-camera setup. Run on Pi desktop: python sensor_setup.py."""

import math
import time
from collections import Counter

import cv2
import numpy as np

from wind import startup, tracking
from wind.assembly import (
    build_assembly_profile,
    make_reference_setup,
    project_reference_roi,
    relock_profile,
)
from wind.camera_config import (
    SENSOR_MODE,
    capture_frame,
    configure_camera,
    frame_duration_us,
    require_frame_period,
)
from wind.colour_controls import bar
from wind.geometry import angular_difference, box_centre, reference_angle
from wind.marker_profiles import PLATE_ROLES, load_marker_profiles
from wind.plate_calibration import load_bundle
from wind.preview import render_observation
from wind.rectangular_marker import learn_marker_template
from wind.sensor_config import (
    COLOUR_PATH,
    MODEL_PATH,
    SETUP_PATH,
    load_setup,
    save_setup,
    tracking_config,
)
from wind.sensor_io import fingerprint
from wind.sensor_runtime import check_session_zero
from wind.startup import (
    FIXED_ROLES,
    MARKER_CAPTURE_SECONDS,
    MARKER_MIN_VALID_FRACTION,
    CaptureCancelled,
    adjust_camera,
    angle_statistics,
    candidate_contours,
    capture_reference_alignment,
    capture_zero_evidence,
    fixed_centres,
    fixed_centres_from_masks,
    render_setup_preview,
    setup_masks,
)


class TemplateCaptureError(ValueError):
    """The stationary marker capture can be repeated without losing alignment."""


def reusable_profile(previous_setup, profiles):
    """Find reusable shared geometry. Moving-marker tuning is checked per plate."""
    if previous_setup is None:
        return None
    profile = previous_setup['profile']
    camera = profile['shared']['camera']
    if camera['frame_duration_us'] != frame_duration_us() or fingerprint(
        camera.get('sensor')
    ) != fingerprint(SENSOR_MODE):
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


def validate_template_stability(angles, total_samples):
    return angle_statistics(angles, total_samples, min_valid_fraction=MARKER_MIN_VALID_FRACTION)[
        'quality_ok'
    ]


def capture_template(camera, profiles, role, roi, refs):
    x, y, _, _ = roi
    settings = profiles.roles
    rejections = Counter()

    def measure(masks):
        current, _ = fixed_centres_from_masks(masks, settings, roi)
        tolerance = max(2.0, 0.01 * math.dist(refs['yellow'], refs['red']))
        if any(math.dist(current[key], refs[key]) > tolerance for key in refs):
            raise ValueError('The orange or red reference moved since alignment.')
        raw, processed = masks[role]
        candidates = candidate_contours(processed, settings[role].min_area)
        if len(candidates) != 1:
            raise ValueError(
                f'Found {len(candidates)} {role} candidates above Min area. Need exactly one.'
            )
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
        if tracking.TRACKING_METHOD == 'bounding':
            centre = box_centre((0, 0, bw, bh))
        else:
            moments = cv2.moments(marker, binaryImage=True)
            centre = (moments['m10'] / moments['m00'], moments['m01'] / moments['m00'])
        return reference_angle(pivot, reference, centre), template

    def observe(frame):
        masks = setup_masks(frame, settings, (*FIXED_ROLES, role), roi)
        try:
            sample = measure(masks)
            status = 'Frame accepted. Keep the plate still.'
        except ValueError as error:
            sample = None
            status = str(error)
            rejections[status] += 1
        view = render_setup_preview(frame, masks, settings, roi)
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

    samples = startup.capture_stable_angles(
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
            print(
                'No passing zero check. With airflow off, press Z in wind_sensor.py before measuring speed.'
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
    corners = (
        previous['session_geometry']['roi_corners'] if previous and previous['crop_enabled'] else None
    )
    projected = None
    if corners:
        try:
            projected = project_reference_roi(corners, refs['yellow'], refs['red'], frame.shape[1::-1])
        except ValueError as error:
            print(error)
    while True:
        roi = choose_roi(frame, previous=projected)
        try:
            centres, _ = fixed_centres(frame, profiles, roi)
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
        observation = tracking.detect_reference_markers(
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
    tuning_path = COLOUR_PATH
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
                    abs(areas[k] / cached['shared']['fixed_area_ratios'][k] - 1) > 0.25
                    for k in FIXED_ROLES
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
                answer = (
                    input('4/5 Green template | Enter reuse | R relearn | Q cancel: ').strip().lower()
                )
                if answer == 'q':
                    raise CaptureCancelled
                if not answer:
                    profile = relock_profile(cached, saved)
            while profile is None:
                if (
                    input('4/5 Expose complete green tape. Enter capture | Q cancel: ').strip().lower()
                    == 'q'
                ):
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
