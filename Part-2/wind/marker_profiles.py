"""Three colour roles, one actual camera-control profile; current format only."""

import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import cv2

from .camera_config import (
    FRAME_DURATION_US,
    SUPPORTED_FRAME_DURATIONS_US,
    camera_controls_from_metadata,
    frame_duration_us,
)
from .colour_processing import GREEN_BGR, ColourSettings, analyse_colour, overlay_candidates
from .sensor_io import FORMAT_VERSION, read_versioned, write_json

ROLES = ('green', 'yellow', 'red')
# Preserve the pivot key in saved setup, tuning and CSV files.
DISPLAY_COLOURS = {'green': 'green', 'yellow': 'orange', 'red': 'red'}
MARKER_COLOURS_BGR = {'green': GREEN_BGR, 'yellow': (0, 128, 255), 'red': (0, 0, 255)}
PLATE_ROLES = {'thick': 'green'}


@dataclass
class MarkerProfiles:
    green: ColourSettings = field(default_factory=ColourSettings)
    yellow: ColourSettings = field(
        default_factory=lambda: ColourSettings((11, 100, 100), (24, 255, 255))
    )
    red: ColourSettings = field(default_factory=lambda: ColourSettings((170, 100, 100), (10, 255, 255)))
    controls: dict | None = None
    frame_duration_us: int = FRAME_DURATION_US

    @property
    def roles(self):
        return {role: getattr(self, role) for role in ROLES}

    def payload(self):
        return {role: asdict(settings) for role, settings in self.roles.items()}


def profiles_from_payload(payload, controls=None):
    if not isinstance(payload, dict) or set(payload) != set(ROLES):
        raise ValueError(
            'Colour tuning requires profiles for the thick plate, the pivot and the reference.'
        )
    try:
        return MarkerProfiles(
            **{role: ColourSettings(**payload[role]) for role in ROLES}, controls=controls
        )
    except (TypeError, KeyError) as error:
        raise ValueError('Invalid colour tuning profiles.') from error


def save_marker_profiles(path, profiles, metadata, locked):
    controls = camera_controls_from_metadata(metadata)
    write_json(
        path,
        dict(
            version=FORMAT_VERSION,
            roles=profiles.payload(),
            controls=controls,
            controls_locked=bool(locked),
            frame_duration_us=frame_duration_us(),
        ),
    )


def load_marker_profiles(path):
    payload = read_versioned(path)
    period = payload.get('frame_duration_us', FRAME_DURATION_US)
    if type(period) is not int or period not in SUPPORTED_FRAME_DURATIONS_US:
        raise ValueError('Colour tuning has an unsupported camera frame period. Save tuning again.')
    controls = camera_controls_from_metadata(payload.get('controls'), max_frame_duration_us=period)
    profiles = profiles_from_payload(payload.get('roles'), controls)
    profiles.frame_duration_us = period
    return profiles


def save_diagnostics(folder, frame, profiles, active_role, metadata, locked):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix='markers_', dir=folder))
    images = {'original.png': frame}
    for role, settings in profiles.roles.items():
        result = analyse_colour(frame, settings)
        colour = DISPLAY_COLOURS[role]
        images[f'{colour}_raw_mask.png'] = result.raw_mask
        images[f'{colour}_mask.png'] = result.mask
        images[f'{colour}_candidates.png'] = overlay_candidates(frame, result, MARKER_COLOURS_BGR[role])
    for name, image in images.items():
        if not cv2.imwrite(str(destination / name), image):
            raise OSError(f'Could not write {name}')
    save_marker_profiles(destination / 'settings.json', profiles, metadata, locked)
    write_json(destination / 'capture.json', {'active_role': active_role, 'metadata': metadata})
    return destination
