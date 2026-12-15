"""Single-plate assembly setup persistence."""

from pathlib import Path

from .assembly import make_reference_setup
from .marker_profiles import PLATE_ROLES, profiles_from_payload
from .sensor_io import UnsupportedFormatError, read_versioned, write_json
from .tracking import ReferenceTrackingConfig

ROOT = Path(__file__).resolve().parents[1]
COLOUR_PATH = ROOT / 'colour_settings.json'
SNAPSHOTS_DIR = ROOT / 'colour_snapshots'
SETUP_PATH = ROOT / 'sensor_setup.json'
MODEL_PATH = ROOT / 'calibration.json'
RUNS_DIR = ROOT / 'sensor_runs'


def save_setup(path, setup):
    checked = make_reference_setup(setup['profile'], setup['session_geometry'])
    if 'zero_checks' in setup:
        checked['zero_checks'] = setup['zero_checks']
    if checked != setup:
        raise ValueError('Setup changed; recreate it with sensor_setup.py.')
    write_json(path, checked)


def load_setup(path=SETUP_PATH):
    try:
        payload = read_versioned(path)
    except UnsupportedFormatError as error:
        raise ValueError('Unsupported setup format. Rerun colour tuning and sensor setup.') from error
    try:
        checked = make_reference_setup(payload['profile'], payload['session_geometry'])
    except (KeyError, TypeError) as error:
        raise ValueError('Incomplete setup. Rerun sensor_setup.py.') from error
    if any(
        payload.get(key) != checked[key]
        for key in ('angle_convention', 'profile_id', 'plate_ids', 'calibration_ranges')
    ):
        raise ValueError('Setup identity is invalid. Rerun sensor_setup.py.')
    if isinstance(payload.get('zero_checks'), dict):
        checked['zero_checks'] = payload['zero_checks']
    return checked


def tracking_config(setup):
    profiles = profiles_from_payload(
        setup['profile']['roles'], setup['profile']['shared']['camera'].get('controls')
    )
    geometry = setup['session_geometry']
    templates = {}
    for plate in PLATE_ROLES:
        saved_template = setup['profile']['plates'][plate]['template']
        if saved_template is not None:
            template = dict(saved_template)
            if plate in geometry.get('sweeps', {}):
                template['sweep_deg'] = geometry['sweeps'][plate]
            templates[plate] = template
    return ReferenceTrackingConfig(
        tuple(geometry['roi']),
        profiles,
        templates,
        {'yellow': tuple(geometry['yellow']), 'red': tuple(geometry['red'])},
        setup['profile']['shared']['fixed_area_ratios'],
    )
