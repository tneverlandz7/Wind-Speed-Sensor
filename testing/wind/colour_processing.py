"""Colour-isolation helpers; no Pi camera or desktop is needed to import these."""

from dataclasses import dataclass, field, replace

import cv2
import numpy as np

from .geometry import box_centre

GREEN_BGR = (0, 255, 0)
DEFAULT_LOWER_HSV = (35, 100, 100)
DEFAULT_UPPER_HSV = (85, 255, 255)
MAX_CLOSE_GAP = 20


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
            if any(
                type(v) is not int or not 0 <= v <= limit for v, limit in zip(values, (179, 255, 255))
            ):
                raise ValueError('HSV values must be integers: H 0..179, S/V 0..255.')
            object.__setattr__(self, name, tuple(values))
        if type(self.min_area) is not int or not 1 <= self.min_area <= 100000:
            raise ValueError('min_area must be an integer from 1 to 100000.')
        if type(self.cleanup) is not bool:
            raise ValueError('cleanup must be true or false.')
        if type(self.close_gap) is not int or not 0 <= self.close_gap <= MAX_CLOSE_GAP:
            raise ValueError(f'close_gap must be an integer radius from 0 to {MAX_CLOSE_GAP}.')


@dataclass
class ColourResult:
    mask: np.ndarray
    contours: list
    status: str
    raw_mask: np.ndarray | None = None
    raw_fragments: list = field(default_factory=list)
    tentative_groups: list = field(default_factory=list)


def sample_hsv(frame, x, y, settings):
    """Unwrap the 9x9 patch around its circular mean before taking percentiles."""
    patch = frame[max(0, y - 4) : y + 5, max(0, x - 4) : x + 5]
    pixels = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(float)
    if np.any(np.median(pixels[:, 1:], axis=0) < 35):
        raise ValueError('Too dark or grey. Click inside the tape again.')
    direction = np.exp(2j * np.pi * pixels[:, 0] / 180).mean()
    if abs(direction) < 0.8:
        raise ValueError('Mixed colours. Click nearer the centre of the tape.')
    centre = np.angle(direction) * 90 / np.pi
    pixels[:, 0] = np.rint(centre + (pixels[:, 0] - centre + 90) % 180 - 90)
    low, high = np.percentile(pixels, [10, 90], axis=0)

    def bounds(values):
        h, s, v = map(int, values)
        return h % 180, min(255, max(0, s)), min(255, max(0, v))

    return replace(
        settings, lower=bounds(np.floor(low) - (5, 30, 30)), upper=bounds(np.ceil(high) + (5, 30, 30))
    )


def colour_masks(frame, settings):
    """Threshold once; keep actual pixels separate from morphology-filled pixels."""
    if settings.lower[1] > settings.upper[1] or settings.lower[2] > settings.upper[2]:
        empty = np.zeros(frame.shape[:2], np.uint8)
        return empty, empty.copy()
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    low, high = settings.lower, settings.upper
    if low[0] <= high[0]:
        mask = cv2.inRange(hsv, low, high)
    else:  # Hue is circular: e.g. red covers 170..179 and 0..10.
        mask = cv2.bitwise_or(
            cv2.inRange(hsv, (low[0], low[1], low[2]), (179, high[1], high[2])),
            cv2.inRange(hsv, (0, low[1], low[2]), (high[0], high[1], high[2])),
        )
    raw = mask.copy()
    if settings.close_gap:
        size = 2 * settings.close_gap + 1
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((size, size), np.uint8))
    if settings.cleanup:
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    return raw, mask


def analyse_colour(frame, settings):
    """Return colour candidates; these are not yet validated marker identities."""
    if settings.lower[1] > settings.upper[1] or settings.lower[2] > settings.upper[2]:
        return ColourResult(np.zeros(frame.shape[:2], np.uint8), [], 'invalid S/V range')
    raw, mask = colour_masks(frame, settings)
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
    fragments, _ = cv2.findContours(raw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    fragments = [contour for contour in fragments if cv2.contourArea(contour) >= 1]
    tentative_groups = []
    if 1 < len(fragments) <= 512:
        fragment_mask = np.zeros_like(raw)
        cv2.drawContours(fragment_mask, fragments, -1, 255, cv2.FILLED)
        radius = max(2, settings.close_gap)
        expanded = cv2.dilate(fragment_mask, np.ones((2 * radius + 1, 2 * radius + 1), np.uint8))
        _, labels = cv2.connectedComponents(expanded, connectivity=8)
        nearby = {}
        for contour in fragments:
            x, y = contour[0, 0]
            nearby.setdefault(labels[y, x], []).append(contour)
        tentative_groups = [
            cv2.boundingRect(np.vstack(group)) for group in nearby.values() if len(group) > 1
        ]
    return ColourResult(mask, candidates, status, raw, fragments, tentative_groups)


def draw_candidates(overlay, result, colour, fragments=False):
    """Draw only regions surviving morphology and minimum area filtering."""
    if fragments:
        cv2.drawContours(overlay, result.raw_fragments, -1, (255, 0, 255), 1)
    for contour in result.contours:
        x, y, w, h = cv2.boundingRect(contour)
        cv2.rectangle(overlay, (x, y), (x + w - 1, y + h - 1), colour, 2)
        if colour == GREEN_BGR:
            centre = tuple(map(round, box_centre((x, y, w, h))))
        else:
            m = cv2.moments(contour)
            if not m['m00']:
                continue
            centre = (round(m['m10'] / m['m00']), round(m['m01'] / m['m00']))
        cv2.drawMarker(overlay, centre, colour, cv2.MARKER_CROSS, 9, 2)


def overlay_candidates(frame, result, colour=(0, 255, 0), fragments=True):
    overlay = frame.copy()
    draw_candidates(overlay, result, colour, fragments)
    return overlay
