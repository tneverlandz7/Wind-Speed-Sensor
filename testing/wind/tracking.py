"""The single same-frame detector used by setup, recording and measurement."""

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .bounding_marker import fit_bounding_marker
from .colour_processing import colour_masks
from .geometry import (
    MIN_GREEN_RADIUS_PX, MIN_REFERENCE_SPAN_PX, RECOMMENDED_GREEN_RADIUS_PX,
    box_centre, reference_angle, wrap,
)
from .marker_profiles import DISPLAY_COLOURS, PLATE_ROLES, ROLES
from .rectangular_marker import fit_rectangular_marker

TRACKING_METHOD = 'bounding'  # Set to 'rectangle' to restore the original detector.


@dataclass
class ReferenceTrackingConfig:
    roi: tuple
    profiles: object
    templates: dict
    alignment: dict | None = None
    fixed_area_ratios: dict = field(default_factory=dict)
    warned_short_radius: bool = field(default=False, init=False, repr=False, compare=False)

    def __post_init__(self):
        if (
            len(self.roi) != 4
            or any(type(v) is not int for v in self.roi)
            or min(self.roi[:2]) < 0
            or min(self.roi[2:]) <= 0
        ):
            raise ValueError('ROI must be nonnegative x/y and positive integer width/height.')


@dataclass
class PlateObservation:
    valid: bool = False
    status: str = 'not_visible'
    reference_angle_deg: float | None = None
    centre: tuple | None = None
    line: tuple | None = None
    fit: object | None = None
    candidate_box: tuple | None = None


@dataclass
class AssemblyObservation:
    status: str
    references: dict
    masks: dict
    raw_masks: dict
    plates: dict
    reference_span: float | None = None
    tracking_method: str = field(default_factory=lambda: TRACKING_METHOD)

    @property
    def valid(self):
        return any(p.valid for p in self.plates.values())


def reference_geometry(yellow_xy, red_xy, marker_xy):
    span = math.dist(yellow_xy, red_xy)
    radius = math.dist(yellow_xy, marker_xy)
    if span < MIN_REFERENCE_SPAN_PX or radius < MIN_GREEN_RADIUS_PX:
        raise ValueError('Degenerate reference geometry.')
    return dict(
        reference_angle_deg=reference_angle(yellow_xy, red_xy, marker_xy),
        reference_span=span,
        radius_ratio=radius / span,
    )


def visible_candidate_box(mask, raw_mask, pivot, span, template, *, min_area=0):
    """Pick the same visible colour match for the preview and fallback reading."""
    if not cv2.countNonZero(mask):
        mask = raw_mask
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    if pivot is None or span is None or template is None:
        best = max(contours, key=cv2.contourArea)
    else:
        expected_area = template['area_ratio'] * span**2
        expected_radius = template['radius_ratio'] * span

        def priority(contour):
            centre = box_centre(cv2.boundingRect(contour))
            area_error = abs(math.log((cv2.contourArea(contour) + 1) / (expected_area + 1)))
            radius_error = abs(math.dist(centre, pivot) - expected_radius) / max(
                1, 0.1 * expected_radius
            )
            return area_error + radius_error

        best = min(contours, key=priority)
    return cv2.boundingRect(best) if cv2.contourArea(best) >= min_area else None


def _candidate_observation(box, pivot, red, template, roi):
    if box is None:
        return None
    x, y, w, h = roi
    bx, by, bw, bh = box
    if bx <= x or by <= y or bx + bw >= x + w or by + bh >= y + h:
        return None
    centre = box_centre(box)
    if math.dist(centre, pivot) < RECOMMENDED_GREEN_RADIUS_PX:
        return None
    angle = reference_angle(pivot, red, centre)
    low, high = template.get('sweep_deg', (-180.0, 180.0))
    sweep_centre = (low + high) / 2
    if not low <= sweep_centre + wrap(angle - sweep_centre) <= high:
        return None
    return PlateObservation(
        valid=True,
        status='ok',
        reference_angle_deg=angle,
        centre=centre,
        line=(pivot, centre),
        candidate_box=box,
    )


def detect_reference_markers(frame, config, *, use_visible_candidate=False, fixed_references=False):
    if TRACKING_METHOD not in ('bounding', 'rectangle'):
        raise ValueError(f'Unknown tracking method {TRACKING_METHOD}')
    x, y, w, h = config.roi
    if x + w > frame.shape[1] or y + h > frame.shape[0]:
        raise ValueError('Crop exceeds frame.')
    masks, raw_masks, refs = {}, {}, {}
    roles = PLATE_ROLES.values() if fixed_references else ROLES
    for role in roles:
        a, b = colour_masks(frame[y : y + h, x : x + w], config.profiles.roles[role])
        if (h, w) == frame.shape[:2]:
            raw, processed = a, b
        else:
            raw = np.zeros(frame.shape[:2], np.uint8)
            processed = raw.copy()
            raw[y : y + h, x : x + w], processed[y : y + h, x : x + w] = a, b
        raw_masks[role], masks[role] = raw, processed
    error = None
    for role in ('yellow', 'red'):
        if fixed_references:
            centre = (config.alignment or {}).get(role)
            if centre is None or not all(map(math.isfinite, centre)):
                error = 'missing locked reference'
                refs[role] = dict(status=error, centre=None)
            else:
                refs[role] = dict(status='locked', centre=centre)
            continue
        contours, _ = cv2.findContours(masks[role], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contours = [c for c in contours if cv2.contourArea(c) >= config.profiles.roles[role].min_area]
        status = 'ok' if len(contours) == 1 else ('not_visible' if not contours else 'ambiguous')
        centre = None
        area = None
        if len(contours) == 1:
            c = contours[0]
            bx, by, bw, bh = cv2.boundingRect(c)
            moments = cv2.moments(c)
            area = moments['m00']
            if bx <= x or by <= y or bx + bw >= x + w or by + bh >= y + h:
                status = 'crop boundary'
            elif area > 0:
                centre = (moments['m10'] / area, moments['m01'] / area)
            else:
                status = 'empty'
        refs[role] = dict(status=status, centre=centre, area=area)
        if status != 'ok':
            error = f'{DISPLAY_COLOURS[role]}: {status}'
    span = None
    if error is None:
        span = math.dist(refs['yellow']['centre'], refs['red']['centre'])
        if span < MIN_REFERENCE_SPAN_PX:
            error = 'reference span too small'
        elif not fixed_references:
            for role in ('yellow', 'red'):
                if (
                    role in config.fixed_area_ratios
                    and abs(refs[role]['area'] / span**2 / config.fixed_area_ratios[role] - 1) > 0.25
                ):
                    error = f'{DISPLAY_COLOURS[role]}: reference area changed'
                if config.alignment and math.dist(refs[role]['centre'], config.alignment[role]) > max(
                    2, 0.01 * math.dist(config.alignment['yellow'], config.alignment['red'])
                ):
                    error = f'{DISPLAY_COLOURS[role]}: camera moved; realign'
    plates = {}
    for plate, role in PLATE_ROLES.items():
        if error:
            plates[plate] = PlateObservation(status=error)
            continue
        if plate not in config.templates:
            plates[plate] = PlateObservation(status='template_required')
            continue
        pivot, red = refs['yellow']['centre'], refs['red']['centre']
        template = config.templates[plate]
        min_area = config.profiles.roles[role].min_area
        if TRACKING_METHOD == 'bounding':
            fit = fit_bounding_marker(masks[role], pivot, red, template, config.roi, min_area)
        else:
            fit = fit_rectangular_marker(
                raw_masks[role], masks[role], pivot, red, template, config.roi, {'min_area': min_area}
            )
        observation = PlateObservation(
            fit.valid,
            fit.status,
            fit.angle_deg,
            fit.centre,
            (pivot, fit.centre) if fit.valid else None,
            fit,
        )
        if TRACKING_METHOD == 'rectangle' and use_visible_candidate and not fit.valid:
            box = visible_candidate_box(
                masks[role], raw_masks[role], pivot, span, template, min_area=min_area
            )
            observation = _candidate_observation(box, pivot, red, template, config.roi) or observation
        if observation.valid and not config.warned_short_radius:
            radius = math.dist(observation.centre, pivot)
            if radius < RECOMMENDED_GREEN_RADIUS_PX:
                print(
                    f'WARNING  Orange and green are {radius:.1f} pixels apart. '
                    'A one-pixel shift can change the angle by over 1 degree. Tracking continues.'
                )
                config.warned_short_radius = True
        plates[plate] = observation
    return AssemblyObservation(error or 'ok', refs, masks, raw_masks, plates, span)
