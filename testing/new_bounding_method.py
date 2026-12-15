"""Select the current green marker from the cleaned, cropped mask."""
import math

import cv2

from rectangular_marker import MarkerFit, reference_angle, wrap

RADIUS_TOLERANCE = .20


def box_centre(box):
    x, y, w, h = box
    return x + (w - 1) / 2, y + (h - 1) / 2


def fit_bounding_marker(mask, pivot, red, template, roi, min_area):
    x, y, w, h = roi
    span = math.dist(pivot, red)
    expected_radius = template['radius_ratio'] * span
    expected_area = template['area_ratio'] * span ** 2
    low, high = template.get('sweep_deg', (-180., 180.))
    mid = (low + high) / 2
    contours, _ = cv2.findContours(mask[y:y+h, x:x+w], cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE, offset=(x, y))
    candidates = []
    rejection = 'not_visible'
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < min_area:
            continue
        box = cv2.boundingRect(contour)
        bx, by, bw, bh = box
        if bx <= x or by <= y or bx + bw >= x + w or by + bh >= y + h:
            rejection = 'crop boundary'
            continue
        centre = box_centre(box)
        radius = math.dist(centre, pivot)
        if math.degrees(math.atan2(1, radius)) > 1:
            rejection = 'too close to pivot'
            continue
        error = abs(radius - expected_radius)
        if error > RADIUS_TOLERANCE * expected_radius + 1e-9:
            rejection = 'outside radius tolerance'
            continue
        angle = reference_angle(pivot, red, centre)
        if not low <= mid + wrap(angle - mid) <= high:
            rejection = 'outside sweep'
            continue
        score = abs(math.log((area + 1) / (expected_area + 1))) + error / max(1, .1 * expected_radius)
        candidates.append((score, box, centre, area, angle))

    if not candidates:
        return MarkerFit(status=rejection)
    candidates.sort(key=lambda item: item[0])
    if len(candidates) > 1 and math.isclose(candidates[0][0], candidates[1][0], abs_tol=1e-9):
        return MarkerFit(status='ambiguous')
    _, (bx, by, bw, bh), centre, area, angle = candidates[0]
    right, bottom = bx + bw - 1, by + bh - 1
    return MarkerFit(valid=True, status='ok', centre=centre, source='bounding',
                     corners=[(bx, by), (right, by), (right, bottom), (bx, bottom)],
                     observed_area=area, angle_deg=angle)
