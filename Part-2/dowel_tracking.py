"""Track a coloured patch or strip on a rigid assembly rotating about a pivot."""
from dataclasses import dataclass
import math
from numbers import Real

import cv2
import numpy as np

from colour_processing import DEFAULT_LOWER_HSV, DEFAULT_UPPER_HSV, ColourSettings, analyse_colour


@dataclass(frozen=True)
class TrackingConfig:
    """Pixel geometry in full-frame coordinates; ROI is integer (x, y, w, h).

    Fit error is RMS contour distance, including the strip's half-width.
    Set tolerances for the actual strip, lighting and perspective.
    """
    roi: tuple
    pivot: tuple
    lower: tuple = DEFAULT_LOWER_HSV
    upper: tuple = DEFAULT_UPPER_HSV
    min_area: int = 100
    cleanup: bool = False
    min_length: float = 60
    min_aspect: float = 4
    max_pivot_distance: float = 25
    border_margin: int = 2
    max_line_error: float = 8
    marker_mode: str = 'strip'  # Existing strip profiles remain explicit; setup uses patch.
    patch_radius: float | None = None
    patch_area: float | None = None
    patch_radius_tolerance: float = 0.2
    patch_area_tolerance: float = 0.25
    min_patch_distance: float = 10
    close_gap: int = 0

    def __post_init__(self):
        if (not isinstance(self.roi, (tuple, list)) or len(self.roi) != 4
                or any(type(value) is not int for value in self.roi)):
            raise ValueError('roi must contain integer x, y, width and height.')
        x, y, width, height = self.roi
        if x < 0 or y < 0 or width <= 0 or height <= 0:
            raise ValueError('ROI origin must be nonnegative and size positive.')
        if (not isinstance(self.pivot, (tuple, list)) or len(self.pivot) != 2
                or any(isinstance(value, bool) or not isinstance(value, Real)
                       or not math.isfinite(value) for value in self.pivot)):
            raise ValueError('pivot must contain two finite coordinates.')
        px, py = self.pivot
        if not (x <= px < x + width and y <= py < y + height):
            raise ValueError('pivot must lie inside the ROI.')
        for name in ('min_length', 'min_aspect', 'max_pivot_distance', 'max_line_error'):
            value = getattr(self, name)
            if (isinstance(value, bool) or not isinstance(value, Real)
                    or not math.isfinite(value) or value <= 0):
                raise ValueError(f'{name} must be finite and positive.')
        if type(self.border_margin) is not int or self.border_margin < 0:
            raise ValueError('border_margin must be a nonnegative integer.')
        if self.marker_mode not in ('patch', 'strip'):
            raise ValueError('marker_mode must be patch or strip.')
        for name in ('patch_radius', 'patch_area', 'min_patch_distance'):
            value = getattr(self, name)
            if value is None and name != 'min_patch_distance':
                continue
            if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value) or value <= 0:
                raise ValueError(f'{name} must be finite and positive.')
        for name in ('patch_radius_tolerance', 'patch_area_tolerance'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value) or not 0 < value <= 1:
                raise ValueError(f'{name} must be between zero (exclusive) and one.')
        settings = ColourSettings(self.lower, self.upper, self.min_area, self.cleanup,
                                  close_gap=self.close_gap)
        for name in ('lower', 'upper'):
            object.__setattr__(self, name, getattr(settings, name))
        object.__setattr__(self, 'roi', tuple(self.roi))
        object.__setattr__(self, 'pivot', tuple(self.pivot))


@dataclass
class TrackingResult:
    """Crop-sized mask and optional full-frame centre and ordered line endpoints."""
    valid: bool
    status: str
    angle_deg: float | None
    mask: np.ndarray
    centre: tuple | None = None
    line: tuple | None = None
    area: float | None = None


def detect_dowel(frame, config):
    """Detect a marker without changing the BGR input.

    Patch mode measures the vector from the pivot to the colour contour centroid;
    it does not require a long strip or alignment of a strip with the pivot.
    Saved patch radius/area reject large changes from occlusion or replacement.
    This requires a fixed marker and approximately image-plane rotation.
    Strip mode fits the long strip axis as before.

    Only the ROI is colour-processed. Angles use atan2(dx, dy): zero downward,
    positive right, with the vector oriented from pivot toward marker centre.
    Multiple plausible strips suppress the numeric angle. Any area-qualified
    colour region near the crop boundary also suppresses it, before shape
    filtering: clipping may make a real dowel appear short or misshapen.
    This is image-plane geometry, not calibrated physical angle or identity;
    similarly coloured collinear clutter can still resemble a valid strip.
    """
    x, y, width, height = config.roi
    if x + width > frame.shape[1] or y + height > frame.shape[0]:
        raise ValueError('ROI must fit entirely inside the image.')
    crop = frame[y:y + height, x:x + width]
    colour = analyse_colour(crop, ColourSettings(config.lower, config.upper,
                                               config.min_area, config.cleanup, close_gap=config.close_gap))
    # Reject clipping before shape gating can discard the actual dowel and
    # leave a different interior colour region as a false positive.
    for contour in colour.contours:
        bx, by, bw, bh = cv2.boundingRect(contour)
        margin = config.border_margin
        if (bx <= margin or by <= margin
                or bx + bw - 1 >= width - 1 - margin
                or by + bh - 1 >= height - 1 - margin):
            return TrackingResult(False, 'crop boundary', None, colour.mask)
    if config.marker_mode == 'patch':
        return _detect_patch(colour, config)
    candidates = []
    for contour in colour.contours:
        sides = cv2.minAreaRect(contour)[1]
        length, thickness = max(sides), min(sides)
        if (length < config.min_length or thickness <= 0
                or length / thickness < config.min_aspect):
            continue
        points = contour.reshape(-1, 2).astype(np.float64) + (x, y)
        vx, vy, cx, cy = cv2.fitLine(points.astype(np.float32), cv2.DIST_L2,
                                    0, 0.01, 0.01).ravel()
        direction = np.array([vx, vy], dtype=float)
        centre = np.array([cx, cy], dtype=float)
        offsets = points - centre
        residuals = offsets[:, 0] * vy - offsets[:, 1] * vx
        pivot_offset = np.asarray(config.pivot) - centre
        pivot_distance = abs(pivot_offset[0] * vy - pivot_offset[1] * vx)
        if (pivot_distance > config.max_pivot_distance
                or np.sqrt(np.mean(residuals ** 2)) > config.max_line_error):
            continue
        if np.dot(direction, centre - config.pivot) < 0:
            direction = -direction
        distances = offsets @ direction
        near = centre + distances.min() * direction
        far = centre + distances.max() * direction
        candidates.append((direction, centre, near, far))
    if not candidates:
        return TrackingResult(False, 'no marker', None, colour.mask)
    if len(candidates) > 1:
        return TrackingResult(False, 'ambiguous', None, colour.mask)
    direction, centre, near, far = candidates[0]
    return TrackingResult(True, 'ok', math.degrees(math.atan2(*direction)), colour.mask,
                          tuple(centre), (tuple(near), tuple(far)))


def _detect_patch(colour, config):
    x, y, _, _ = config.roi
    candidates = []
    rejected = 'no marker'
    for contour in colour.contours:
        moments = cv2.moments(contour)
        if moments['m00'] <= 0:
            continue
        centre = (moments['m10'] / moments['m00'] + x,
                  moments['m01'] / moments['m00'] + y)
        dx, dy = centre[0] - config.pivot[0], centre[1] - config.pivot[1]
        radius = math.hypot(dx, dy)
        area = float(cv2.contourArea(contour))
        if radius < config.min_patch_distance:
            rejected = 'patch too close to pivot'
            continue
        if config.patch_radius is not None and abs(radius / config.patch_radius - 1) > config.patch_radius_tolerance:
            rejected = 'patch radius changed'
            continue
        if config.patch_area is not None and abs(area / config.patch_area - 1) > config.patch_area_tolerance:
            rejected = 'patch area changed'
            continue
        candidates.append((centre, area, math.degrees(math.atan2(dx, dy))))
    if not candidates:
        return TrackingResult(False, rejected, None, colour.mask)
    if len(candidates) > 1:
        return TrackingResult(False, 'ambiguous', None, colour.mask)
    centre, area, angle = candidates[0]
    return TrackingResult(True, 'ok', angle, colour.mask, centre, (config.pivot, centre), area)
