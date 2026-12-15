"""Shared pixel geometry and signed angles for both marker detectors."""

import math
from dataclasses import dataclass, field

import numpy as np

MIN_REFERENCE_SPAN_PX = 20
RECOMMENDED_REFERENCE_SPAN_PX = 50
MIN_GREEN_RADIUS_PX = 20
# A transverse one-pixel shift corresponds to one degree at this radius.
RECOMMENDED_GREEN_RADIUS_PX = 1 / math.tan(math.radians(1))


@dataclass
class MarkerFit:
    valid: bool = False
    status: str = 'not_visible'
    centre: tuple | None = None
    corners: list | None = None
    source: str | None = None
    fragments: list = field(default_factory=list)
    observed_area: float = 0
    reconstructed_area: float = 0
    angle_span_deg: float | None = None
    centre_span_px: float | None = None
    boundary_residual_px: float | None = None
    angle_deg: float | None = None
    box_rejection: str | None = None


def wrap(angle):
    """Return degrees in the half-open interval [-180, 180)."""
    return (angle + 180) % 360 - 180


def reference_angle(yellow, red, centre):
    """Signed plate angle relative to the red direction. Yellow is the stored orange pivot key."""
    r = np.asarray(red, float) - yellow
    c = np.asarray(centre, float) - yellow
    return wrap(math.degrees(math.atan2(c[0] * r[1] - c[1] * r[0], float(c @ r))))


def box_centre(box):
    """Midpoint of the first and last pixel in an OpenCV bounding rectangle."""
    x, y, w, h = box
    return x + (w - 1) / 2, y + (h - 1) / 2


def angular_difference(angle, baseline):
    return wrap(angle - baseline)


FIT_FIELDS = (
    'observed_area',
    'reconstructed_area',
    'angle_span_deg',
    'centre_span_px',
    'boundary_residual_px',
)
