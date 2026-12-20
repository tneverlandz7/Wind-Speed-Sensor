"""Guided ROI/pivot and fixed-camera setup. Run on Pi desktop: python sensor_setup.py."""

from collections import Counter
import math
import time

import cv2
import numpy as np

from camera_config import capture_frame, configure_camera, frame_duration_us, lock_current_controls, require_frame_period
from colour_processing import colour_masks
from sensor_config import MODEL_PATH, ROOT, SETUP_PATH, load_setup, save_setup, tracking_config
from marker_profiles import DISPLAY_COLOURS, MARKER_COLOURS_BGR, PLATE_ROLES, load_marker_profiles
from rectangular_marker import learn_marker_template, reference_angle
from reference_config import (THICK_PLATE_MM, build_assembly_profile,
                              make_reference_setup, project_reference_roi, realign_reference_setup)
from sensor_runtime import (LIVE_ZERO_DURATION_SECONDS, LIVE_ZERO_MIN_SAMPLES,
                            angular_difference, check_session_zero, highlight_colour_matches,
                            render_observation, summarise_observations)
from plate_calibration import load_bundle
from reference_tracking import detect_reference_markers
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
    region = frame[y:y+h, x:x+w]
    return {role: colour_masks(region, settings[role]) for role in roles}


def _render_setup_preview(frame, masks, settings, roi):
    """Highlight colour matches before setup has learned the marker geometry."""
    x, y, w, h = roi
    view = cv2.resize(frame, (666, 495))
    scale_x = view.shape[1] / frame.shape[1]
    scale_y = view.shape[0] / frame.shape[0]
    raw_matches = np.zeros(frame.shape[:2], np.uint8)
    region = raw_matches[y:y+h, x:x+w]
    for raw, _ in masks.values():
        region |= raw
    highlight_colour_matches(view, (raw_matches,))
    for role, (_, processed) in masks.items():
        for contour in _candidate_contours(processed, settings[role].min_area):
            bx, by, bw, bh = cv2.boundingRect(contour)
            top_left = (round((x + bx) * scale_x), round((y + by) * scale_y))
            bottom_right = (round((x + bx + bw) * scale_x), round((y + by + bh) * scale_y))
            cv2.rectangle(view, top_left, bottom_right, MARKER_COLOURS_BGR[role], 2)
    return view


def reusable_profile(previous_setup, profiles):
    """Find reusable shared geometry. Moving-marker tuning is checked per plate."""
    if previous_setup is None:
        return None
    profile=previous_setup['profile']
    if profile['shared']['physical_assembly']['thick_plate_mm'] != list(THICK_PLATE_MM):
        return None
    if profile['shared']['camera']['frame_duration_us'] != frame_duration_us():
        return None
    saved_controls=profile['shared']['camera'].get('controls')
    fixed = {role: profiles.payload()[role] for role in ('yellow', 'red')}
    if fingerprint(profile['shared']['fixed_roles']) != fingerprint(fixed):
        return None
    if fingerprint(saved_controls)!=fingerprint(profiles.controls):
        return None
    return profile


def missing_sweep_checks(angle_ranges, samples, minimum_span_deg=1.0):
    """Require valid evidence near both ends and through the interior sweep."""
    missing = []
    for plate in PLATE_ROLES:
        ends = angle_ranges.get(plate, ())
        if len(ends) != 2 or any(value is None or not math.isfinite(value) for value in ends):
            missing.append(plate)
            continue
        low, high = sorted(ends)
        span = high - low
        angles = samples.get(plate, ())
        checkpoints = [low + span * fraction for fraction in (.25, .5, .75)]
        if span < minimum_span_deg or any(
            not any(abs(angular_difference(angle, target)) <= span / 8 for angle in angles)
            for target in checkpoints
        ):
            missing.append(plate)
    return missing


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
    deadline = time.monotonic() + duration
    try:
        while time.monotonic() < deadline:
            frame, _ = capture_frame(camera)
            sample, view = observe(frame)
            samples.append(sample)
            if preview:
                cv2.imshow(title, view)
                if cv2.waitKey(1) & 0xff in (27, ord('q')):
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
        tolerance = max(2., .01 * math.dist(refs['yellow'], refs['red']))
        if any(math.dist(current[key], refs[key]) > tolerance for key in refs):
            raise ValueError('The orange or red reference moved since alignment.')
        raw, processed = masks[role]
        candidates = _candidate_contours(processed, settings[role].min_area)
        if len(candidates) != 1:
            raise ValueError(f'Found {len(candidates)} {role} candidates above Min area. Need exactly one.')
        bx, by, bw, bh = cv2.boundingRect(candidates[0])
        if bx == 0 or by == 0 or bx + bw >= processed.shape[1] or by + bh >= processed.shape[0]:
            raise ValueError(f'The {role} marker touches the image or crop boundary.')
        box = np.s_[by:by+bh, bx:bx+bw]
        outline = np.zeros((bh, bw), np.uint8)
        cv2.drawContours(outline, candidates, 0, 255, cv2.FILLED, offset=(-bx, -by))
        marker = processed[box] & outline
        if np.count_nonzero(raw[box] & marker) < .9 * np.count_nonzero(marker):
            raise ValueError(f'Too much of the {role} marker is filled by Gap close.')
        origin_x, origin_y = x + bx, y + by
        pivot = (current['yellow'][0] - origin_x, current['yellow'][1] - origin_y)
        reference = (current['red'][0] - origin_x, current['red'][1] - origin_y)
        template = learn_marker_template(marker, pivot, reference)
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
        cv2.putText(view, status, (8, view.shape[0] - 8), cv2.FONT_HERSHEY_SIMPLEX,
                    .46, (255, 255, 255), 1, cv2.LINE_AA)
        return sample, view

    samples = capture_stable_angles(
        camera, observe, f'Hold {role} marker fully visible for {MARKER_CAPTURE_SECONDS:g} s | q cancels',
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
        result = detect_reference_markers(frame, config, fixed_references=fixed_references,
                                          use_visible_candidate=fixed_references)
        observation = result.plates[plate]
        row = {f'{plate}_reference_angle_deg': observation.reference_angle_deg,
               f'{plate}_status': observation.status}
        return observation.reference_angle_deg, render_observation(frame, result, setup, row)

    duration = LIVE_ZERO_DURATION_SECONDS if fixed_references else 5.0
    minimum = LIVE_ZERO_MIN_SAMPLES if fixed_references else 30
    samples = capture_stable_angles(camera, observe, f'{plate} zero check ({duration:g} s) | q cancels',
                                    duration=duration)
    stats = angle_statistics([angle for angle in samples if angle is not None], len(samples), min_samples=minimum)
    return dict(stats, setup_id=setup['setup_id'], measured_at_epoch_s=time.time(), capture_duration_s=duration)


def capture_alignment_zeros(camera, setup, config, previous_setup):
    try:
        bundle = load_bundle(MODEL_PATH, setup, keep_compatible=True)
    except (FileNotFoundError, ValueError):
        return
    if previous_setup:
        checks = {}
        for plate, evidence in previous_setup.get('zero_checks', {}).items():
            if (plate in PLATE_ROLES and isinstance(evidence, dict)
                    and evidence.get('setup_id') in {setup['setup_id']}):
                checks[plate] = evidence
        if checks:
            setup['zero_checks'] = checks
    for plate, curve in bundle['curves'].items():
        if check_session_zero(setup, bundle, curve):
            continue
        answer = input(f'Turn airflow off and expose the {plate} marker at natural rest. '
                       'Press Enter to check for five seconds, or type skip: ').strip().lower()
        if answer == '':
            evidence = capture_zero_evidence(camera, setup, config, plate)
        else:
            evidence = dict(angle_statistics([], 0), setup_id=setup['setup_id'], measured_at_epoch_s=time.time())
        setup.setdefault('zero_checks', {})[plate] = evidence
        if not check_session_zero(setup, bundle, curve):
            print(f'{plate} has no passing zero check. Its angles remain available for calibration.')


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


def _fixed_centres(frame, profiles, roi):
    settings = profiles.roles
    masks = _setup_masks(frame, settings, FIXED_ROLES, roi)
    return _fixed_centres_from_masks(masks, settings, roi)


def _fixed_centres_from_masks(masks, settings, roi):
    x,y,w,h=roi; found={};areas={}
    for role in FIXED_ROLES:
        colour = DISPLAY_COLOURS[role]
        _, mask = masks[role]
        contours = _candidate_contours(mask, settings[role].min_area)
        if len(contours)!=1: raise ValueError(f'Need exactly one clear {colour} marker in setup view.')
        cx, cy, cw, ch = cv2.boundingRect(contours[0])
        if cx <= 0 or cy <= 0 or cx + cw >= w or cy + ch >= h:
            raise ValueError(f'{colour} reference touches the image or crop boundary.')
        m=cv2.moments(contours[0])
        if not m['m00']: raise ValueError(f'{colour} marker has no measurable area.')
        found[role]=(m['m10']/m['m00']+x,m['m01']/m['m00']+y)
        areas[role]=float(m['m00'])
    span=math.dist(found['yellow'],found['red'])
    if span<50: raise ValueError('Orange pivot and red reference must be at least 50 pixels apart.')
    return found,{role:area/(span*span) for role,area in areas.items()}


def capture_reference_alignment(camera, profiles, frame_size, *, preview=True, expected_areas=None):
    """Acquire complete fixed references from a stable full-frame batch."""
    full_roi = (0, 0, *frame_size)
    settings = profiles.roles

    def observe(frame):
        masks = _setup_masks(frame, settings, FIXED_ROLES, full_roi)
        view = _render_setup_preview(frame, masks, settings, full_roi) if preview else None
        try:
            return _fixed_centres_from_masks(masks, settings, full_roi), view
        except ValueError:
            return None, view

    preview_args = {} if preview else {'preview': False}
    samples = capture_stable_angles(
        camera, observe, f'Keep both fixed markers visible for {MARKER_CAPTURE_SECONDS:g} s | q cancels',
        duration=MARKER_CAPTURE_SECONDS, **preview_args,
    )
    valid = [sample for sample in samples if sample is not None]
    error = (f'Need a stable, unambiguous orange pivot and red reference for {MARKER_CAPTURE_SECONDS:g} seconds. '
             f'Found both markers in {len(valid)}/{len(samples)} frames before stability checks.')
    if not valid:
        raise ValueError(error)
    roles = ('yellow', 'red')
    refs = {role: tuple(np.median([sample[0][role] for sample in valid], axis=0)) for role in roles}
    ratios = {role: float(np.median([sample[1][role] for sample in valid])) for role in roles}
    span = math.dist(refs['yellow'], refs['red'])
    tolerance = max(2., .01 * span)
    angles = [
        math.degrees(math.atan2(found['red'][1] - found['yellow'][1], found['red'][0] - found['yellow'][0]))
        for found, area in valid
        if all(math.dist(found[role], refs[role]) <= tolerance
               and .75 <= area[role] / ratios[role] <= 1.25 for role in roles)
    ]
    stats = angle_statistics(angles, len(samples), min_valid_fraction=MARKER_MIN_VALID_FRACTION)
    if span < 50 or not stats['quality_ok']:
        raise ValueError(error)
    for role, expected in (expected_areas or {}).items():
        if not .75 <= ratios[role] / expected <= 1.25:
            raise ValueError(f'{DISPLAY_COLOURS[role]} reference area changed. Check marker and camera view.')
    return refs, ratios


def acquire_run_alignment(camera, setup, *, preview):
    config = tracking_config(setup)
    frame_size = setup['profile']['shared']['camera']['frame_size']
    print('Checking orange and red references. Keep the camera still.')
    centres, _ = capture_reference_alignment(camera, config.profiles, frame_size,
                                             preview=preview, expected_areas=config.fixed_area_ratios)
    active = realign_reference_setup(setup, centres)
    print(f"Reference alignment {'verified' if active is setup else 'updated for this run'}.")
    return active


def main():
    tuning_path=ROOT/'colour_settings.json'
    if not tuning_path.exists(): raise ValueError('Run colour_test.py, tune all three marker colours and press s.')
    profiles=load_marker_profiles(tuning_path)
    try:
        previous_setup=load_setup(SETUP_PATH)
    except (FileNotFoundError, ValueError):
        previous_setup=None
    from picamera2 import Picamera2
    with Picamera2() as camera:
        try:
            saved=begin_setup_preview(camera,tuning_path)
            settings = profiles.roles
            preview_roles = (*FIXED_ROLES, *PLATE_ROLES.values())
            print('Check camera framing and keep both fixed references visible.')
            while True:
                frame,metadata=capture_frame(camera)
                full_roi = (0, 0, frame.shape[1], frame.shape[0])
                masks = _setup_masks(frame, settings, preview_roles, full_roi)
                cv2.imshow('Sensor setup | l lock | a auto | Enter crop | q quit',
                           _render_setup_preview(frame, masks, settings, full_roi))
                key=cv2.waitKey(25)&0xff
                if key==ord('a'): camera.set_controls({'AeEnable':True,'AwbEnable':True});saved=None
                elif key==ord('l'):
                    saved=lock_current_controls(camera,metadata)
                    print('Current camera exposure and white balance locked.')
                elif key in (10,13) and saved is not None: break
                elif key in (27,ord('q')): return
            cv2.destroyAllWindows()
            profiles.controls=saved
            cached_profile=reusable_profile(previous_setup,profiles)
            frame_size = (frame.shape[1], frame.shape[0])
            refs, fixed_area = capture_reference_alignment(camera, profiles, frame_size)
            frame, _ = capture_frame(camera)
            roi_corners = None
            if cached_profile and previous_setup['crop_enabled'] and input('Reuse the saved crop? [Y/n]: ').strip().lower() != 'n':
                roi_corners = previous_setup['session_geometry']['roi_corners']
                roi = project_reference_roi(roi_corners, refs['yellow'], refs['red'], frame_size)
            else:
                roi=choose_roi(frame, input('Enable crop? [Y/n]: ').strip().lower()!='n')
            cropped_refs, _ = _fixed_centres(frame, profiles, roi)
            tolerance = max(2., .01 * math.dist(refs['yellow'], refs['red']))
            if any(math.dist(cropped_refs[role], refs[role]) > tolerance for role in refs):
                raise ValueError('The crop must contain both fixed references at their verified positions.')
            templates={}
            if cached_profile is not None:
                current_roles = profiles.payload()
                for plate, role in PLATE_ROLES.items():
                    saved_plate = cached_profile['plates'][plate]
                    if fingerprint(saved_plate['colour']) == fingerprint(current_roles[role]):
                        templates[plate] = saved_plate['template']
                if input('Relearn the green marker template? [y/N]: ').strip().lower() == 'y':
                    templates.clear()
                fixed_area = cached_profile['shared']['fixed_area_ratios']
            for plate,role in PLATE_ROLES.items():
                while plate not in templates:
                    answer = input(f'Expose the complete {role} rectangle. Press Enter to capture or type q to cancel: ')
                    if answer.strip().lower() == 'q':
                        return
                    try:
                        templates[plate] = capture_template(camera, profiles, role, roi, refs)
                    except TemplateCaptureError as error:
                        print(error)
            profile=build_assembly_profile(profiles,templates,fixed_area,frame_size=frame_size,
                                           camera=cached_profile['shared']['camera'] if cached_profile else None,
                                           physical_assembly=cached_profile['shared']['physical_assembly'] if cached_profile else None)
            geometry={'yellow':refs['yellow'],'red':refs['red'],'roi':roi,'roi_corners':roi_corners}
            setup=make_reference_setup(profile,geometry)
            config=tracking_config(setup)
            if input('Viewed from the side, confirm the orange marker is centred on the hinge axis. Type yes to continue: ').strip().lower()!='yes':
                print('Setup cancelled; previous setup is unchanged.')
                return
            print('Press s to save or q to cancel. To record optional sweep limits, '
                  'press g at each end, then f to confirm.')
            angle_ranges={plate:[None,None] for plate in PLATE_ROLES}
            sweep_samples = {plate: set() for plate in PLATE_ROLES}
            full_sweep_confirmed=False
            while True:
                frame,_=capture_frame(camera)
                observation=detect_reference_markers(frame,config)
                row={}
                for plate,obs in observation.plates.items():
                    row[plate+'_reference_angle_deg']=obs.reference_angle_deg
                    row[plate+'_status']=obs.status
                    row[plate+'_source']=obs.fit.source if obs.fit else None
                    if obs.valid and angle_ranges[plate][0] is not None:
                        sweep_samples[plate].add(round(obs.reference_angle_deg, 2))
                cv2.imshow('Verify thick plate setup', render_observation(
                    frame, observation, setup, row, 's save | q cancel | optional sweep: g capture ends, f confirm',
                ))
                key=cv2.waitKey(30)&0xff
                if key == ord('g'):
                    plate = 'thick'
                    if observation.plates[plate].valid:
                        angle = observation.plates[plate].reference_angle_deg
                        first, second = angle_ranges[plate]
                        full_sweep_confirmed = False
                        if first is None or second is not None:
                            angle_ranges[plate] = [angle, None]
                            sweep_samples[plate] = {angle}
                            print(f'{plate}: first end captured. Move it to the other end and press the same key.')
                        elif abs(angular_difference(angle, first)) >= 1:
                            angle_ranges[plate] = sorted((first, first + angular_difference(angle, first)))
                            print(f'{plate}: both ends captured.')
                        else:
                            print(f'{plate}: move at least one degree to capture the other end.')
                    else: print(f'Cannot confirm {plate}: {observation.plates[plate].status}')
                if key==ord('f'):
                    missing=missing_sweep_checks(angle_ranges,sweep_samples)
                    if missing: print('Move slowly through the full sweep with the marker visible: '+', '.join(missing))
                    else: full_sweep_confirmed=True;print('Both ends of the sweep confirmed.')
                if key==ord('s'):
                    cv2.destroyAllWindows()
                    sweeps = {}
                    if cached_profile is not None:
                        sweeps = {
                            plate: bounds
                            for plate, bounds in previous_setup['session_geometry'].get('sweeps', {}).items()
                            if cached_profile['plate_ids'][plate] == profile['plate_ids'][plate]
                        }
                    if full_sweep_confirmed:
                        # Allow one degree at each end for image sampling and endpoint jitter.
                        sweeps.update({
                            plate: [low - 1, high + 1]
                            for plate, (low, high) in angle_ranges.items()
                        })
                    if sweeps:
                        geometry['sweeps'] = sweeps
                    setup = make_reference_setup(profile, geometry)
                    config = tracking_config(setup)
                    capture_alignment_zeros(camera, setup, config, previous_setup)
                    save_setup(SETUP_PATH,setup)
                    print(f'Saved {SETUP_PATH}. Run calibrate.py to record separate zeros and speed ranges.')
                    return
                if key in (ord('q'),27): return
        finally:
            camera.stop();cv2.destroyAllWindows()



if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyboardInterrupt, EOFError) as error:
        print(f'Setup stopped: {error}')
