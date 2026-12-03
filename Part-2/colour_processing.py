"""Colour-isolation helpers; no Pi camera or desktop is needed to import these."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import tempfile

import cv2
import numpy as np

from camera_config import FRAME_SIZE, SENSOR_MODE, TARGET_FPS, camera_controls_from_metadata

DEFAULT_LOWER_HSV = (35, 100, 100)
DEFAULT_UPPER_HSV = (85, 255, 255)


@dataclass(frozen=True)
class ColourSettings:
    # Green is only a starting point. Tune for your actual tape and lighting.
    lower: tuple = DEFAULT_LOWER_HSV
    upper: tuple = DEFAULT_UPPER_HSV
    min_area: int = 100
    cleanup: bool = False
    close_gap: int = 0  # Radius in native camera pixels; 0 disables closing.

    def __post_init__(self):
        for name in ('lower', 'upper'):
            values = getattr(self, name)
            if not isinstance(values, (tuple, list)) or len(values) != 3:
                raise ValueError(f'{name} must contain H, S, V.')
            if any(type(v) is not int or not 0 <= v <= limit
                   for v, limit in zip(values, (179, 255, 255))):
                raise ValueError('HSV values must be integers: H 0..179, S/V 0..255.')
            object.__setattr__(self, name, tuple(values))
        if type(self.min_area) is not int or not 1 <= self.min_area <= 100000:
            raise ValueError('min_area must be an integer from 1 to 100000.')
        if type(self.cleanup) is not bool:
            raise ValueError('cleanup must be true or false.')
        if type(self.close_gap) is not int or not 0 <= self.close_gap <= 5:
            raise ValueError('close_gap must be an integer radius from 0 to 5.')


@dataclass
class ColourResult:
    mask: np.ndarray
    contours: list
    status: str


def analyse_colour(frame, settings):
    """Return a full-resolution mask and area-qualified candidates, not identities."""
    if settings.lower[1] > settings.upper[1] or settings.lower[2] > settings.upper[2]:
        return ColourResult(np.zeros(frame.shape[:2], np.uint8), [], 'invalid S/V range')
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    low, high = settings.lower, settings.upper
    if low[0] <= high[0]:
        mask = cv2.inRange(hsv, low, high)
    else:  # Hue is circular: e.g. red covers 170..179 and 0..10.
        mask = cv2.bitwise_or(
            cv2.inRange(hsv, (low[0], low[1], low[2]), (179, high[1], high[2])),
            cv2.inRange(hsv, (0, low[1], low[2]), (high[0], high[1], high[2])),
        )
    if settings.close_gap:
        size = 2 * settings.close_gap + 1
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((size, size), np.uint8))
    if settings.cleanup:
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = [c for c in contours if cv2.contourArea(c) >= settings.min_area]
    status = 'no candidate' if not candidates else 'one candidate'
    if len(candidates) > 1:
        status = 'multiple candidates'
    elif candidates:
        x, y, w, h = cv2.boundingRect(candidates[0])
        height, width = frame.shape[:2]
        if x == 0 or y == 0 or x + w >= width or y + h >= height:
            status = 'candidate touches edge'
    return ColourResult(mask, candidates, status)


def overlay_candidates(frame, result):
    overlay = frame.copy()
    colour = (0, 255, 0) if result.status == 'one candidate' else (0, 165, 255)
    cv2.drawContours(overlay, result.contours, -1, colour, 2)
    for contour in result.contours:
        x, y, w, h = cv2.boundingRect(contour)
        cv2.rectangle(overlay, (x, y), (x + w, y + h), colour, 2)
    return overlay


def _json_default(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    return str(value)


def save_settings(path, settings, metadata=None, locked=False):
    """Save HSV tuning plus diagnostic capture metadata. Colour test reloads tuning; setup can reuse locked camera controls."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(version=1, **asdict(settings), controls_locked=locked,
                   camera={'main_size': FRAME_SIZE, 'sensor': SENSOR_MODE, 'target_fps': TARGET_FPS},
                   capture_metadata=metadata or {})
    try:
        payload['camera_controls'] = camera_controls_from_metadata(metadata)
    except ValueError:
        # Diagnostic snapshots can have incomplete metadata; don't invent controls.
        payload['camera_controls'] = None
    # Atomic replacement avoids leaving a truncated tuning file on interruption.
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, suffix='.tmp', delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(payload, handle, indent=2, default=_json_default, allow_nan=False)
            handle.write('\n')
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_settings(path):
    payload = json.loads(Path(path).read_text())
    if not isinstance(payload, dict) or payload.get('version', 1) != 1:
        raise ValueError('Unsupported colour settings file.')
    return ColourSettings(**{key: payload[key] for key in ('lower', 'upper', 'min_area', 'cleanup', 'close_gap')
                             if key in payload})


def load_saved_controls(path):
    """Reuse actual saved-frame controls, whether saved during auto or manual mode."""
    payload = json.loads(Path(path).read_text())
    if not isinstance(payload, dict):
        return None
    source = payload.get('camera_controls') or payload.get('capture_metadata')
    try:
        return camera_controls_from_metadata(source)
    except ValueError:
        return None


def save_snapshot(folder, frame, result, settings, metadata, locked=False):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    prefix = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_')
    destination = Path(tempfile.mkdtemp(prefix=prefix, dir=folder))
    try:
        for filename, image in (('original.png', frame), ('mask.png', result.mask),
                                ('overlay.png', overlay_candidates(frame, result))):
            if not cv2.imwrite(str(destination / filename), image):
                raise OSError(f'Could not write {filename} in {destination}')
        save_settings(destination / 'settings.json', settings, metadata, locked)
    except BaseException:
        # Only remove this call's newly allocated directory, never earlier snapshots.
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return destination
