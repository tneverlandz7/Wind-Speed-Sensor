"""Version 2 assembly, plate identities, daily alignment and speed policy."""
from copy import deepcopy
import math

from camera_config import FRAME_SIZE, SENSOR_MODE, frame_duration_us
from marker_profiles import PLATE_ROLES
from sensor_io import finite, fingerprint


def _xy(point, name):
    if not isinstance(point, (tuple, list)) or len(point) != 2:
        raise ValueError(f'{name} must be a two-coordinate point.')
    return [finite(point[0], name), finite(point[1], name)]


def _ranges(ranges):
    if not isinstance(ranges, dict) or not {'crossover_mps', 'boundary_owner'} <= set(ranges) or set(ranges) - {'overall_min_mps', 'overall_max_mps', 'crossover_mps', 'boundary_owner'}:
        raise ValueError('Set overall range, crossover and boundary owner explicitly.')
    low = finite(ranges.get('overall_min_mps', 0), 'overall_min_mps')
    high = finite(ranges.get('overall_max_mps', 10), 'overall_max_mps')
    cross = finite(ranges['crossover_mps'], 'crossover_mps')
    if low != 0 or high != 10 or not low < cross < high or ranges['boundary_owner'] not in ('thin', 'thick'):
        raise ValueError('Current policy requires 0..10 m/s and an interior crossover owned by thin or thick.')
    return dict(overall_min_mps=low, overall_max_mps=high, crossover_mps=cross,
                boundary_owner=ranges['boundary_owner'])


def build_assembly_profile(profiles, templates, fixed_area_ratios, frame_size=FRAME_SIZE,
                           camera=None, physical_assembly=None):
    if not templates or set(templates) - set(PLATE_ROLES):
        raise ValueError('Learn a complete moving-marker template for at least one plate.')
    if set(fixed_area_ratios) != {'yellow', 'red'}:
        raise ValueError('Learn the orange pivot and red reference geometry.')
    roles = profiles.payload()
    fixed = {key: finite(value, f'{key} area ratio') for key, value in fixed_area_ratios.items()}
    if any(value <= 0 for value in fixed.values()):
        raise ValueError('Fixed marker area ratios must be positive.')
    camera = camera or dict(frame_size=list(frame_size), sensor=SENSOR_MODE,
                            frame_duration_us=frame_duration_us(),
                            controls=profiles.controls)
    physical = (dict(thin_plate_mm=[70, 60, 1.5], thick_plate_mm=[70, 60, 3])
                if physical_assembly is None else physical_assembly)
    if not isinstance(physical, dict):
        raise ValueError('Assembly plate dimensions are missing.')
    for plate in PLATE_ROLES:
        dimensions = physical.get(plate + '_plate_mm')
        if (not isinstance(dimensions, (list, tuple)) or len(dimensions) != 3
                or any(finite(value, f'{plate} plate dimensions') <= 0 for value in dimensions)):
            raise ValueError('Assembly plate dimensions must be positive.')
    shared = dict(version=2, angle_convention='shared_pivot_reference_v1', camera=camera,
                  physical_assembly=physical,
                  fixed_roles={role: roles[role] for role in ('yellow', 'red')},
                  fixed_area_ratios=fixed)
    shared['shared_id'] = fingerprint(shared)
    plate_records, plate_ids = {}, {}
    for plate, role in PLATE_ROLES.items():
        item = dict(plate=plate, marker_role=role, enabled_default=True,
                    marker_dimensions_mm={'width': 10, 'height': 5}, dimensions_verified=False,
                    colour=roles[role], template=deepcopy(templates.get(plate)))
        plate_ids[plate] = fingerprint(dict(shared_id=shared['shared_id'], plate=item))
        plate_records[plate] = item
    result = dict(shared=shared, plates=plate_records, plate_ids=plate_ids, roles=roles)
    result['plate_ids'] = {plate: plate_calibration_id(result, plate) for plate in PLATE_ROLES}
    result['profile_id'] = fingerprint(result)
    return result


def plate_calibration_id(profile, plate_key):
    if plate_key not in PLATE_ROLES or plate_key not in profile.get('plates', {}):
        raise ValueError('Unknown plate calibration identity.')
    role=PLATE_ROLES[plate_key]
    plate=profile['plates'][plate_key]
    measured_geometry={key:plate[key] for key in ('plate','marker_role','colour','template')}
    return fingerprint(dict(shared_id=profile['shared']['shared_id'], plate=measured_geometry,
                            role_settings=profile.get('roles',{}).get(role,profile['plates'][plate_key]['colour'])))


def roi_to_reference(roi, yellow_xy, red_xy):
    x, y, w, h = roi
    corners = ((x, y), (x+w, y), (x+w, y+h), (x, y+h))
    yellow, red = _xy(yellow_xy, 'yellow'), _xy(red_xy, 'red')
    delta = [red[0]-yellow[0], red[1]-yellow[1]]
    span = math.hypot(*delta)
    if span < 50:
        raise ValueError('Fixed references are too close to define the crop frame.')
    ux, uy = delta[0]/span, delta[1]/span
    return [[((px-yellow[0])*ux+(py-yellow[1])*uy)/span,
             (-(px-yellow[0])*uy+(py-yellow[1])*ux)/span] for px, py in corners]


def project_reference_roi(corners, yellow_xy, red_xy, frame_size):
    if not isinstance(corners, list) or len(corners) != 4:
        raise ValueError('Saved crop requires four normalized corners.')
    yellow, red = _xy(yellow_xy, 'yellow'), _xy(red_xy, 'red')
    dx, dy = red[0]-yellow[0], red[1]-yellow[1]
    span = math.hypot(dx, dy)
    if span < 50:
        raise ValueError('Fixed references are too close to project the crop.')
    ux, uy = dx/span, dy/span
    points = []
    for point in corners:
        a, b = point
        points.append((yellow[0]+span*(a*ux-b*uy), yellow[1]+span*(a*uy+b*ux)))
    x0, y0 = math.floor(min(p[0] for p in points)), math.floor(min(p[1] for p in points))
    x1, y1 = math.ceil(max(p[0] for p in points)), math.ceil(max(p[1] for p in points))
    width, height = frame_size
    if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
        raise ValueError('Projected crop extends outside the camera frame; reframe or select a new crop.')
    return int(x0), int(y0), int(x1-x0), int(y1-y0)


def make_reference_setup(profile, enabled, session_geometry, ranges=None):
    if ranges is None:
        raise ValueError('Choose a calibration crossover and exact-boundary owner.')
    expected_plate_ids={plate:plate_calibration_id(profile,plate) for plate in PLATE_ROLES}
    profile_content={key:value for key,value in profile.items() if key!='profile_id'}
    if profile.get('plate_ids')!=expected_plate_ids or profile.get('profile_id')!=fingerprint(profile_content):
        raise ValueError('Assembly profile fingerprint is invalid; recreate it in sensor_setup.py.')
    if set(enabled) != set(PLATE_ROLES) or any(type(value) is not bool for value in enabled.values()) or not any(enabled.values()):
        raise ValueError('Enable thin, thick or both plates.')
    yellow = _xy(session_geometry.get('yellow'), 'yellow')
    red = _xy(session_geometry.get('red'), 'red')
    roi = session_geometry.get('roi')
    if not isinstance(roi, (tuple, list)) or len(roi) != 4 or any(type(v) is not int for v in roi) or min(roi[:2]) < 0 or min(roi[2:]) <= 0:
        raise ValueError('Invalid camera crop.')
    frame_size = profile['shared']['camera']['frame_size']
    if roi[0] + roi[2] > frame_size[0] or roi[1] + roi[3] > frame_size[1]:
        raise ValueError('Camera crop exceeds the configured frame.')
    geometry = dict(yellow=yellow, red=red, roi=list(roi),
                    roi_corners=session_geometry.get('roi_corners') or roi_to_reference(roi, yellow, red))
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
    setup = dict(version=2, angle_convention='shared_pivot_reference_v1', profile=profile,
                 profile_id=profile['profile_id'], plate_ids=profile['plate_ids'], enabled=dict(enabled),
                 controls=profile['shared']['camera'].get('controls'),
                 plates={plate: dict(profile['plates'][plate]) for plate in PLATE_ROLES},
                 calibration_ranges=_ranges(ranges), session_geometry=geometry,
                 crop_enabled=tuple(roi) != (0, 0, *frame_size))
    setup['setup_id'] = _setup_id(setup, setup['enabled'])
    setup['alignment_id'] = fingerprint(dict(profile_id=setup['profile_id'],
        session_geometry=setup['session_geometry'], angle_convention=setup['angle_convention']))
    return setup


def _setup_id(setup, enabled):
    return fingerprint(dict(profile_id=setup['profile_id'], enabled=enabled,
        session_geometry=setup['session_geometry'], calibration_ranges=setup['calibration_ranges'],
        angle_convention=setup['angle_convention']))


def compatible_zero_setup_ids(setup, plate):
    """Identify the same alignment with the other plate's tracking toggled."""
    identifiers = {setup['setup_id']}
    if setup.get('enabled', {}).get(plate):
        other = next(key for key in PLATE_ROLES if key != plate)
        alternate = dict(setup['enabled'])
        alternate[other] = not alternate[other]
        identifiers.add(_setup_id(setup, alternate))
    return identifiers
