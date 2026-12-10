"""Version 2 assembly setup persistence; obsolete single-marker files are rejected."""
import json
from pathlib import Path

from reference_config import make_reference_setup
from sensor_io import read_versioned, write_json
from marker_profiles import PLATE_ROLES, profiles_from_payload
from reference_tracking import ReferenceTrackingConfig

ROOT = Path(__file__).resolve().parent
SETUP_PATH = ROOT / 'sensor_setup.json'
MODEL_PATH = ROOT / 'calibration.json'
RUNS_DIR = ROOT / 'sensor_runs'


def save_setup(path, setup):
    checked = make_reference_setup(setup['profile'], setup['enabled'], setup['session_geometry'],
                                   setup['calibration_ranges'])
    if 'zero_checks' in setup:
        checked['zero_checks'] = setup['zero_checks']
    if checked != setup:
        raise ValueError('Setup changed; recreate it with sensor_setup.py.')
    write_json(path, checked)


def load_setup(path=SETUP_PATH):
    payload = read_versioned(path)
    try:
        enabled = payload['enabled']
        checked = make_reference_setup(payload['profile'], enabled, payload['session_geometry'],
                                       payload['calibration_ranges'])
    except (KeyError, TypeError) as error:
        raise ValueError('Incomplete version 2 setup. Rerun colour tuning and sensor_setup.py.') from error
    # Enabled flags are operator controls; allow changing them directly in JSON.
    if not isinstance(enabled,dict) or any(type(value) is not bool for value in enabled.values()) or set(enabled) != set(PLATE_ROLES) or not any(enabled.values()):
        raise ValueError('Enable thin, thick or both in the setup JSON.')
    if payload.get('version') != 2 or payload.get('angle_convention') != 'shared_pivot_reference_v1':
        raise ValueError('Unsupported setup. Rerun colour tuning and sensor_setup.py.')
    if payload.get('profile_id') != checked['profile_id'] or payload.get('plate_ids') != checked['plate_ids']:
        raise ValueError('Setup assembly/profile identity is invalid. Rerun sensor_setup.py.')
    if isinstance(payload.get('zero_checks'), dict):
        checked['zero_checks'] = payload['zero_checks']
    return checked


def tracking_config(setup):
    profiles = profiles_from_payload(setup['profile']['roles'],
                                     setup['profile']['shared']['camera'].get('controls'))
    geometry = setup['session_geometry']
    templates = {}
    for plate in PLATE_ROLES:
        saved_template = setup['profile']['plates'][plate]['template']
        if setup['enabled'][plate] and saved_template is not None:
            template = dict(saved_template)
            if plate in geometry.get('sweeps', {}):
                template['sweep_deg'] = geometry['sweeps'][plate]
            templates[plate] = template
    return ReferenceTrackingConfig(tuple(geometry['roi']), profiles, templates,
                                  setup['enabled'],
                                  {'yellow': tuple(geometry['yellow']), 'red': tuple(geometry['red'])},
                                  setup['profile']['shared']['fixed_area_ratios'])
