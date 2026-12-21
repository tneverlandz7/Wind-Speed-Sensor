"""Single-plate assembly, plate identities, daily alignment and speed policy."""

import math
from copy import deepcopy

from .camera_config import FRAME_SIZE, SENSOR_MODE, frame_duration_us
from .geometry import MIN_REFERENCE_SPAN_PX
from .marker_profiles import PLATE_ROLES
from .sensor_io import FORMAT_VERSION, fingerprint, finite


def _xy(point, name):
    if not isinstance(point, (tuple, list)) or len(point) != 2:
        raise ValueError(f'{name} must be a two-coordinate point.')
    return [finite(point[0], name), finite(point[1], name)]


# Historical metadata used in saved setup identities, not a speed limiter.
CALIBRATION_RANGE = dict(overall_min_mps=0.0, overall_max_mps=10.0)
THICK_PLATE_MM = (70, 60, 3)


def build_assembly_profile(
    profiles, templates, fixed_area_ratios, frame_size=FRAME_SIZE, camera=None, physical_assembly=None
):
    if set(templates) != set(PLATE_ROLES) or not templates.get("thick"):
        raise ValueError('Learn a complete moving-marker template for the thick plate.')
    if set(fixed_area_ratios) != {'yellow', 'red'}:
        raise ValueError('Learn the orange pivot and red reference geometry.')
    roles = profiles.payload()
    fixed = {key: finite(value, f'{key} area ratio') for key, value in fixed_area_ratios.items()}
    if any(value <= 0 for value in fixed.values()):
        raise ValueError('Fixed marker area ratios must be positive.')
    camera = camera or dict(
        frame_size=list(frame_size),
        sensor=SENSOR_MODE,
        frame_duration_us=frame_duration_us(),
        controls=profiles.controls,
    )
    physical = (
        dict(thick_plate_mm=list(THICK_PLATE_MM)) if physical_assembly is None else physical_assembly
    )
    if not isinstance(physical, dict) or set(physical) != {"thick_plate_mm"}:
        raise ValueError('Assembly plate dimensions are missing.')
    for plate in PLATE_ROLES:
        dimensions = physical.get(plate + '_plate_mm')
        if (
            not isinstance(dimensions, (list, tuple))
            or len(dimensions) != 3
            or any(finite(value, f'{plate} plate dimensions') <= 0 for value in dimensions)
        ):
            raise ValueError('Assembly plate dimensions must be positive.')
    shared = dict(
        version=FORMAT_VERSION,
        angle_convention='shared_pivot_reference_v1',
        camera=camera,
        physical_assembly=physical,
        fixed_roles={role: roles[role] for role in ('yellow', 'red')},
        fixed_area_ratios=fixed,
    )
    shared['shared_id'] = fingerprint(shared)
    plate_records, plate_ids = {}, {}
    for plate, role in PLATE_ROLES.items():
        item = dict(
            plate=plate,
            marker_role=role,
            marker_dimensions_mm={'width': 10, 'height': 5},
            dimensions_verified=False,
            colour=roles[role],
            template=deepcopy(templates.get(plate)),
        )
        plate_ids[plate] = fingerprint(dict(shared_id=shared['shared_id'], plate=item))
        plate_records[plate] = item
    result = dict(shared=shared, plates=plate_records, plate_ids=plate_ids, roles=roles)
    result['plate_ids'] = {plate: plate_calibration_id(result, plate) for plate in PLATE_ROLES}
    result['profile_id'] = fingerprint(result)
    return result


def plate_calibration_id(profile, plate_key):
    if plate_key not in PLATE_ROLES or plate_key not in profile.get('plates', {}):
        raise ValueError('Unknown plate calibration identity.')
    role = PLATE_ROLES[plate_key]
    plate = profile['plates'][plate_key]
    measured_geometry = {key: plate[key] for key in ('plate', 'marker_role', 'colour', 'template')}
    return fingerprint(
        dict(
            shared_id=profile['shared']['shared_id'],
            plate=measured_geometry,
            role_settings=profile.get('roles', {}).get(role, profile['plates'][plate_key]['colour']),
        )
    )


def validate_calibration_transfer(recorded_setup, current_setup):
    """Check size and placement of the markers relative to the fixed reference span."""
    recorded, current = recorded_setup['profile'], current_setup['profile']
    if recorded['shared']['physical_assembly'] != current['shared']['physical_assembly']:
        raise ValueError('Plate dimensions changed. Record a new calibration run.')

    recorded_fixed = recorded['shared']['fixed_area_ratios']
    current_fixed = current['shared']['fixed_area_ratios']
    recorded_green = recorded['plates']['thick']['template']
    current_green = current['plates']['thick']['template']
    comparisons = [
        (
            'green marker distance from the pivot',
            recorded_green['radius_ratio'],
            current_green['radius_ratio'],
            0.50,
        ),
        ('green marker area', recorded_green['area_ratio'], current_green['area_ratio'], 0.25),
        ('orange marker area', recorded_fixed['yellow'], current_fixed['yellow'], 0.25),
    ]
    for label, previous, installed, tolerance in comparisons:
        previous, installed = finite(previous, label), finite(installed, label)
        if previous <= 0 or not previous * (1 - tolerance) <= installed <= previous * (1 + tolerance):
            raise ValueError(
                f'Setup differs in {label} relative to the orange–red span '
                f'(allowed change {tolerance:.0%}). Record a new calibration run if the hardware moved.'
            )


def roi_to_reference(roi, yellow_xy, red_xy):
    x, y, w, h = roi
    corners = ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
    yellow, red = _xy(yellow_xy, 'yellow'), _xy(red_xy, 'red')
    delta = [red[0] - yellow[0], red[1] - yellow[1]]
    span = math.hypot(*delta)
    if span < MIN_REFERENCE_SPAN_PX:
        raise ValueError('Fixed references are too close to define the crop frame.')
    ux, uy = delta[0] / span, delta[1] / span
    return [
        [
            ((px - yellow[0]) * ux + (py - yellow[1]) * uy) / span,
            (-(px - yellow[0]) * uy + (py - yellow[1]) * ux) / span,
        ]
        for px, py in corners
    ]


def project_reference_roi(corners, yellow_xy, red_xy, frame_size):
    if not isinstance(corners, list) or len(corners) != 4:
        raise ValueError('Saved crop requires four normalized corners.')
    yellow, red = _xy(yellow_xy, 'yellow'), _xy(red_xy, 'red')
    dx, dy = red[0] - yellow[0], red[1] - yellow[1]
    span = math.hypot(dx, dy)
    if span < MIN_REFERENCE_SPAN_PX:
        raise ValueError('Fixed references are too close to project the crop.')
    ux, uy = dx / span, dy / span
    points = []
    for point in corners:
        a, b = point
        points.append((yellow[0] + span * (a * ux - b * uy), yellow[1] + span * (a * uy + b * ux)))
    x0, y0 = math.floor(min(p[0] for p in points)), math.floor(min(p[1] for p in points))
    x1, y1 = math.ceil(max(p[0] for p in points)), math.ceil(max(p[1] for p in points))
    width, height = frame_size
    if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
        raise ValueError(
            'Projected crop extends outside the camera frame; reframe or select a new crop.'
        )
    return int(x0), int(y0), int(x1 - x0), int(y1 - y0)


def make_reference_setup(profile, session_geometry):
    if (
        set(profile["plates"]) != set(PLATE_ROLES)
        or profile["plates"]["thick"]["marker_role"] != "green"
    ):
        raise ValueError("Setup requires the green thick plate.")
    expected_plate_ids = {plate: plate_calibration_id(profile, plate) for plate in PLATE_ROLES}
    profile_content = {key: value for key, value in profile.items() if key != 'profile_id'}
    if profile.get('plate_ids') != expected_plate_ids or profile.get('profile_id') != fingerprint(
        profile_content
    ):
        raise ValueError('Assembly profile fingerprint is invalid; recreate it in sensor_setup.py.')
    yellow = _xy(session_geometry.get('yellow'), 'yellow')
    red = _xy(session_geometry.get('red'), 'red')
    roi = session_geometry.get('roi')
    if (
        not isinstance(roi, (tuple, list))
        or len(roi) != 4
        or any(type(v) is not int for v in roi)
        or min(roi[:2]) < 0
        or min(roi[2:]) <= 0
    ):
        raise ValueError('Invalid camera crop.')
    frame_size = profile['shared']['camera']['frame_size']
    if roi[0] + roi[2] > frame_size[0] or roi[1] + roi[3] > frame_size[1]:
        raise ValueError('Camera crop exceeds the configured frame.')
    geometry = dict(
        yellow=yellow,
        red=red,
        roi=list(roi),
        roi_corners=session_geometry.get('roi_corners') or roi_to_reference(roi, yellow, red),
    )
    if 'sweeps' in session_geometry:
        sweeps = session_geometry['sweeps']
        if not isinstance(sweeps, dict) or set(sweeps) - set(PLATE_ROLES):
            raise ValueError('Invalid plate sweep bounds.')
        geometry['sweeps'] = {}
        for plate, bounds in sweeps.items():
            low, high = _xy(bounds, f'{plate} sweep')
            if not 0 < high - low <= 360:
                raise ValueError(f'Invalid {plate} sweep span.')
            geometry['sweeps'][plate] = [low, high]
    setup = dict(
        version=FORMAT_VERSION,
        angle_convention='shared_pivot_reference_v1',
        profile=profile,
        profile_id=profile['profile_id'],
        plate_ids=profile['plate_ids'],
        controls=profile['shared']['camera'].get('controls'),
        plates={plate: dict(profile['plates'][plate]) for plate in PLATE_ROLES},
        calibration_ranges=dict(CALIBRATION_RANGE),
        session_geometry=geometry,
        crop_enabled=tuple(roi) != (0, 0, *frame_size),
    )
    setup['setup_id'] = _setup_id(setup)
    setup['alignment_id'] = fingerprint(
        dict(
            profile_id=setup['profile_id'],
            session_geometry=setup['session_geometry'],
            angle_convention=setup['angle_convention'],
        )
    )
    return setup


def _setup_id(setup):
    return fingerprint(
        dict(
            profile_id=setup['profile_id'],
            session_geometry=setup['session_geometry'],
            calibration_ranges=setup['calibration_ranges'],
            angle_convention=setup['angle_convention'],
        )
    )


def realign_reference_setup(saved_setup, centres):
    """Build a run setup from the original crop and today's fixed markers."""
    geometry = saved_setup['session_geometry']
    tolerance = max(2.0, 0.01 * math.dist(geometry['yellow'], geometry['red']))
    if all(math.dist(geometry[role], centres[role]) <= tolerance for role in ('yellow', 'red')):
        return saved_setup
    frame_size = saved_setup['profile']['shared']['camera']['frame_size']
    roi = (0, 0, *frame_size)
    if saved_setup['crop_enabled']:
        roi = project_reference_roi(
            geometry['roi_corners'], centres['yellow'], centres['red'], frame_size
        )
    return make_reference_setup(saved_setup['profile'], dict(geometry, **centres, roi=roi))


def relock_profile(profile, controls):
    """Retain the original assembly's calibration key on a controls-only edit.

    shared_id anchors the existing plate curve. The full profile fingerprint
    covers the actual controls, so old session zero evidence no longer matches.
    """
    from .camera_config import camera_controls_from_metadata

    updated = deepcopy(profile)
    camera = updated['shared']['camera']
    camera['controls'] = camera_controls_from_metadata(
        controls, max_frame_duration_us=camera['frame_duration_us']
    )
    updated.pop('profile_id')
    updated['profile_id'] = fingerprint(updated)
    return updated


def sheet_identity(sheet):
    if (
        not isinstance(sheet, dict)
        or sheet.get('name') != 'thick plate'
        or sheet.get('plates') != {'thick': list(THICK_PLATE_MM)}
    ):
        raise ValueError('Calibration requires the configured thick plate assembly.')
    return fingerprint(sheet)
