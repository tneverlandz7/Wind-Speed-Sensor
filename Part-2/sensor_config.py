"""Validated, fingerprinted setup shared by calibration and live measurement."""

from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import tempfile

from camera_config import FRAME_SIZE, FRAME_DURATION_US, SENSOR_MODE
from dowel_tracking import TrackingConfig

ROOT = Path(__file__).resolve().parent
SETUP_PATH = ROOT / 'sensor_setup.json'
MODEL_PATH = ROOT / 'calibration.json'
RUNS_DIR = ROOT / 'sensor_runs'


def write_json(path, payload):
    """Atomically replace a JSON file without truncating an earlier valid file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(payload, handle, indent=2, allow_nan=False)
            handle.write('\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{name} must be a finite number.')
    if not low <= value <= high:
        raise ValueError(f'{name} must be between {low} and {high}.')
    return float(value)


def make_setup(tracking, controls):
    try:
        config = TrackingConfig(**tracking)
    except (TypeError, KeyError) as error:
        raise ValueError(f'Invalid tracker configuration: {error}') from error
    x, y, w, h = config.roi
    if x + w > FRAME_SIZE[0] or y + h > FRAME_SIZE[1]:
        raise ValueError('Crop extends outside the configured camera image.')
    exposure = _number(controls.get('ExposureTime'), 'ExposureTime', 1, FRAME_DURATION_US)
    if int(exposure) != exposure:
        raise ValueError('ExposureTime must be integer microseconds.')
    gain = _number(controls.get('AnalogueGain'), 'AnalogueGain', 0.01, 64)
    colour = controls.get('ColourGains')
    if not isinstance(colour, (tuple, list)) or len(colour) != 2:
        raise ValueError('ColourGains must contain the saved red and blue gains.')
    colour = [_number(v, 'ColourGains', 0.01, 32) for v in colour]
    payload = {
        'version': 1,
        'camera': {'frame_size': FRAME_SIZE, 'sensor': SENSOR_MODE,
                   'frame_duration_us': FRAME_DURATION_US},
        'tracking': asdict(config),
        'crop_enabled': tuple(config.roi) != (0, 0, *FRAME_SIZE),
        'controls': {'ExposureTime': int(exposure), 'AnalogueGain': gain, 'ColourGains': colour},
    }
    # A disabled new mask option must preserve existing setups/calibrations.
    # Enabling it changes the mask geometry and therefore changes the setup ID.
    if config.close_gap == 0:
        payload['tracking'].pop('close_gap')
    # Canonicalise tuples to JSON lists so in-memory and loaded profiles agree.
    payload = json.loads(json.dumps(payload, allow_nan=False))
    canonical = json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False)
    payload['setup_id'] = hashlib.sha256(canonical.encode()).hexdigest()
    return payload


def save_setup(path, setup):
    checked = make_setup(setup['tracking'], setup['controls'])
    if checked != setup:
        raise ValueError('Setup has changed; recreate it with sensor_setup.py.')
    write_json(path, checked)


def load_setup(path=SETUP_PATH):
    payload = json.loads(Path(path).read_text())
    if not isinstance(payload, dict) or payload.get('version') != 1:
        raise ValueError('Unsupported sensor setup. Run sensor_setup.py.')
    try:
        checked = make_setup(payload['tracking'], payload['controls'])
    except (KeyError, TypeError) as error:
        raise ValueError('Incomplete sensor setup. Run sensor_setup.py.') from error
    if checked != payload:
        raise ValueError('Setup/camera settings changed or file edited. Run sensor_setup.py and recalibrate.')
    return checked


def tracking_config(setup):
    return TrackingConfig(**setup['tracking'])
