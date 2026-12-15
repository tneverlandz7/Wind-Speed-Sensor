"""Draw camera views for setup, recording and live measurement."""

import cv2
import numpy as np

from .geometry import box_centre
from .marker_profiles import MARKER_COLOURS_BGR, PLATE_ROLES
from .tracking import visible_candidate_box

WINDOW = 'Wind sensor - ROI crop shown in blue'


def highlight_colour_matches(view, raw_masks):
    matches = np.zeros(view.shape[:2], dtype=bool)
    for mask in raw_masks:
        matches |= cv2.resize(mask, view.shape[1::-1], interpolation=cv2.INTER_NEAREST) > 0
    view[matches] = view[matches] // 2 + np.array((127, 0, 127), dtype=np.uint8)


def _draw_candidate(view, box, pivot, scale):
    colour = (0, 165, 255)
    x, y, w, h = box
    left = (round(x * scale), round(y * scale))
    right = (round((x + w - 1) * scale), round((y + h - 1) * scale))
    centre = tuple(round(value * scale) for value in box_centre(box))
    cv2.rectangle(view, left, right, colour, 1)
    if pivot is not None:
        start = np.asarray(pivot) * scale
        delta = np.asarray(centre) - start
        length = np.linalg.norm(delta)
        for distance in range(0, int(length), 12):
            begin = start + delta * (distance / length)
            end = start + delta * (min(length, distance + 7) / length)
            cv2.line(view, tuple(np.rint(begin).astype(int)), tuple(np.rint(end).astype(int)), colour, 2)
    cv2.circle(view, centre, 4, colour, -1)


def render_observation(frame, result, setup, row, message='', *, live=None):
    width = 900
    scale = width / frame.shape[1]
    view = cv2.resize(frame, (width, round(frame.shape[0] * scale)), interpolation=cv2.INTER_AREA)
    highlight_colour_matches(view, result.raw_masks.values())
    geometry = setup.get('session_geometry', {})
    x, y, w, h = geometry.get('roi', (0, 0, frame.shape[1], frame.shape[0]))
    x0, y0, x1, y1 = round(x * scale), round(y * scale), round((x + w) * scale), round((y + h) * scale)
    clipped = any('crop boundary' in obs.status for obs in result.plates.values())
    cv2.rectangle(view, (x0, y0), (x1, y1), (0, 0, 255) if clipped else (255, 160, 40), 2)
    fixed_points = [result.references.get(role, {}).get('centre') for role in ('yellow', 'red')]
    if all(point is not None for point in fixed_points):
        pivot_px, reference_px = [tuple(round(v * scale) for v in point) for point in fixed_points]
        cv2.line(view, pivot_px, reference_px, (255, 255, 255), 1)
    for role in ('yellow', 'red'):
        point = result.references.get(role, {}).get('centre')
        if point:
            cv2.circle(view, tuple(round(v * scale) for v in point), 4, MARKER_COLOURS_BGR[role], -1)
    provisional = set()
    for plate, role in PLATE_ROLES.items():
        color = MARKER_COLOURS_BGR[role]
        obs = result.plates.get(plate)
        if obs is None:
            continue
        pivot = result.references.get('yellow', {}).get('centre')
        if obs.candidate_box is not None:
            _draw_candidate(view, obs.candidate_box, pivot, scale)
        elif obs.centre:
            p = tuple(round(v * scale) for v in obs.centre)
            cv2.circle(view, p, 5, color, -1)
            if pivot:
                cv2.line(view, tuple(round(v * scale) for v in pivot), p, color, 2)
            if obs.fit and obs.fit.corners:
                box_colour = (0, 200, 255) if obs.fit.source == 'partial' else color
                cv2.polylines(
                    view,
                    [np.round(np.array(obs.fit.corners) * scale).astype(np.int32)],
                    True,
                    box_colour,
                    1,
                )
        elif result.tracking_method == 'rectangle' and role in result.masks:
            template = setup.get('profile', {}).get('plates', {}).get(plate, {}).get('template')
            box = visible_candidate_box(
                result.masks[role], result.raw_masks[role], pivot, result.reference_span, template
            )
            if box is not None:
                _draw_candidate(view, box, pivot, scale)
                provisional.add(plate)
    heading = np.zeros((130, width, 3), np.uint8)
    lines = [
        f"CROPPING {'ON' if setup.get('crop_enabled') else 'OFF'} | ROI x={x} y={y} w={w} h={h}",
        'ORANGE PIVOT '
        + result.references.get('yellow', {}).get('status', '--')
        + ' | RED '
        + result.references.get('red', {}).get('status', '--'),
    ]
    for plate in PLATE_ROLES:
        angle = row.get(plate + '_reference_angle_deg')
        deflection = row.get(plate + '_deflection_deg')
        speed = row.get(plate + '_wind_speed_m_s')
        angle_text = '--' if angle is None else f'{angle:+.2f} deg'
        deflection_text = '' if deflection is None else f' | deflection {deflection:+.2f} deg'
        speed_text = '--' if speed is None else f'{speed:.3f} m/s'
        status = row.get(plate + '_model_status', row.get(plate + '_status', ''))
        obs = result.plates.get(plate)
        source = row.get(plate + '_source') or (obs.fit.source if obs and obs.fit else None)
        if obs and not obs.valid:
            status = obs.status
        fit_label = ' | reconstructed' if source == 'partial' else f' | {source}' if source else ''
        if plate in provisional:
            fit_label = ' | candidate only'
        lines.append(
            f'{plate.upper()} | {status}{fit_label} | ref {angle_text}{deflection_text} | speed {speed_text}'
        )
    lines.append(message)
    for obs in result.plates.values():
        if not obs.valid and obs.fit and obs.fit.box_rejection:
            lines.append(obs.fit.box_rejection)
    for i, text in enumerate(lines):
        cv2.putText(
            heading,
            text[:125],
            (8, 22 + i * 25),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
    if live is not None:
        state, serial, uncertainty = live
        green, amber, red = (90, 232, 120), (50, 194, 255), (80, 80, 255)
        colour = green if state in ('ZERO', 'MEASURED RANGE') else amber
        if state.startswith(('TRACKING LOST', 'OUT OF RANGE')):
            colour = red
        heading[:] = (34, 29, 24)
        cv2.putText(
            heading,
            f'{speed_text}    {state}',
            (10, 29),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.77,
            colour,
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            heading,
            f'Serial {serial}    Uncertainty {uncertainty:.3f} m/s (provisional)',
            (10, 57),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.56,
            red if serial.startswith(('offline', 'failed')) else green,
            1,
            cv2.LINE_AA,
        )
        for y, label in ((85, lines[2]), (113, message)):
            cv2.putText(
                heading, label, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.53, (240, 240, 240), 1, cv2.LINE_AA
            )
    return np.vstack((heading, view))
