"""Current-frame rectangle tracking with a four-corner fit for visible skewed markers.

Metric tape dimensions are descriptive only. Templates are learned in a radial
frame normalized by the fixed reference span. No previous frame is a measurement.
"""

import math
from functools import cache, lru_cache

import cv2
import numpy as np

from .geometry import MIN_GREEN_RADIUS_PX, MIN_REFERENCE_SPAN_PX, MarkerFit, reference_angle, wrap

TEMPLATE_MIN_RECTANGLE_FILL = 0.80
VISIBLE_BOX_MIN_FILL = 0.80
VISIBLE_BOX_RADIUS_TOLERANCE_PX = 6


def _template_rectangle(contour, *, min_fill=0.9):
    rect = cv2.minAreaRect(contour)
    box_area = np.prod(rect[1])
    area = cv2.contourArea(contour)
    if min(rect[1]) < 3 or area < min_fill * box_area:
        return None
    if area < 0.85 * box_area and _four_corner_outline(contour) is None:
        return None
    return rect


def _rectangle_after_edge_cleanup(mask, *, min_fill=0.9):
    # A thin protrusion can widen the enclosing rectangle considerably
    # when the tape is narrow. Discard only a small share of real pixels.
    cleaned = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    remaining = cv2.countNonZero(cleaned)
    original = cv2.countNonZero(mask)
    if not 0.95 * original <= remaining < original:
        return None
    contours, _ = cv2.findContours(cleaned, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return _template_rectangle(contours[0], min_fill=min_fill) if len(contours) == 1 else None


def _four_corner_outline(contour):
    epsilon = min(2.0, 0.015 * cv2.arcLength(contour, True))
    polygon = cv2.approxPolyDP(contour, epsilon, True)
    if len(polygon) != 4 or not cv2.isContourConvex(polygon):
        return None
    return polygon.reshape(4, 2)


def learn_marker_template(full_mask, pivot_xy, red_xy):
    contours, _ = cv2.findContours(full_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = [c for c in contours if cv2.contourArea(c) >= 4]
    if len(contours) != 1:
        raise ValueError('Expose one complete rectangle before learning its template.')
    rect = _template_rectangle(contours[0], min_fill=TEMPLATE_MIN_RECTANGLE_FILL)
    if rect is None:
        rect = _rectangle_after_edge_cleanup(full_mask, min_fill=TEMPLATE_MIN_RECTANGLE_FILL)
        if rect is None:
            raise ValueError(
                f'A fully exposed rectangular marker is required ({TEMPLATE_MIN_RECTANGLE_FILL:.0%} fill).'
            )
    y, r, centre = np.array(pivot_xy, float), np.array(red_xy, float), np.array(rect[0], float)
    span, radius = np.linalg.norm(r - y), np.linalg.norm(centre - y)
    if span < MIN_REFERENCE_SPAN_PX or radius < MIN_GREEN_RADIUS_PX:
        raise ValueError(f'Reference span must be >={MIN_REFERENCE_SPAN_PX}px and marker radius >={MIN_GREEN_RADIUS_PX}px.')
    radial = (centre - y) / radius
    basis = np.column_stack((radial, (-radial[1], radial[0])))
    corners = (cv2.boxPoints(rect).astype(float) - y) @ basis / span
    template = dict(
        corners=corners.tolist(),
        radius_ratio=float(radius / span),
        area_ratio=float(np.prod(rect[1]) / span**2),
        sweep_deg=[-180.0, 180.0],
    )
    if cv2.contourArea(contours[0]) < 0.9 * np.prod(rect[1]):
        outline = _four_corner_outline(contours[0])
        if outline is not None:
            template['visible_outline'] = ((outline - y) @ basis / span).tolist()
    return template


def projected_corners(template, yellow, red, angle):
    delta = np.asarray(red, float) - yellow
    span = np.linalg.norm(delta)
    alpha = math.atan2(delta[1], delta[0]) - math.radians(angle)
    radial = np.array((math.cos(alpha), math.sin(alpha)))
    basis = np.column_stack((radial, (-radial[1], radial[0])))
    return np.asarray(template['corners'], float) @ basis.T * span + yellow


@lru_cache(maxsize=128)
def edge_sample_fractions(count):
    return np.linspace(0, 1, count)[:, None]


def _mask_agreement(mask, corners):
    """Compare one observed contour mask with a polygon in local coordinates."""
    h, w = mask.shape
    left, top = np.minimum(np.floor(corners.min(axis=0)).astype(int), (0, 0))
    right, bottom = np.maximum(np.ceil(corners.max(axis=0)).astype(int) + 1, (w, h))
    expected = np.zeros((bottom - top, right - left), np.uint8)
    cv2.fillConvexPoly(expected, np.rint(corners - (left, top)).astype(np.int32), 255)
    overlap = cv2.countNonZero(expected[-top : h - top, -left : w - left] & mask)
    return overlap / (cv2.countNonZero(expected) + cv2.countNonZero(mask) - overlap)


def _groups(mask, max_gap, max_extent, hypothesis_limit=512):
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    pieces = [contour for contour in contours if cv2.contourArea(contour) >= 1]
    bounds = [cv2.boundingRect(piece) for piece in pieces]
    if len(pieces) > hypothesis_limit:
        return None
    neighbours = [set() for _ in pieces]
    for i, (ax, ay, aw, ah) in enumerate(bounds):
        for j in range(i + 1, len(bounds)):
            bx, by, bw, bh = bounds[j]
            gap = math.hypot(max(0, ax - bx - bw, bx - ax - aw), max(0, ay - by - bh, by - ay - ah))
            if gap <= max_gap:
                neighbours[i].add(j)
                neighbours[j].add(i)

    # Keep alternative groups until the rigid-template fit scores them.
    seen = {(i,) for i in range(len(pieces))}
    pending = sorted(seen, reverse=True)
    while pending:
        group = pending.pop()
        yield_candidates = set().union(*(neighbours[i] for i in group)) - set(group)
        for index in sorted(yield_candidates):
            candidate = tuple(sorted((*group, index)))
            if candidate in seen:
                continue
            points = np.vstack([pieces[i] for i in candidate])
            if max(cv2.minAreaRect(points)[1]) <= max_extent:
                seen.add(candidate)
                pending.append(candidate)
                if len(seen) > hypothesis_limit:
                    return None
    return [[pieces[i] for i in group] for group in sorted(seen)]


def fit_rectangular_marker(raw_mask, processed_mask, pivot_xy, red_xy, template, roi, limits=None):
    limits = dict(limits or {})
    min_support = limits.get('min_support', 0.25)
    max_residual = limits.get('max_residual_px', 2.0)
    y, r = np.asarray(pivot_xy, float), np.asarray(red_xy, float)
    span = np.linalg.norm(r - y)
    if span < MIN_REFERENCE_SPAN_PX:
        return MarkerFit(status='reference too close')
    radius = span * template['radius_ratio']
    if radius < MIN_GREEN_RADIUS_PX:
        return MarkerFit(status='marker radius too small')
    # The optional rectangle fit needs this precision to reject shallow occlusions.
    if math.degrees(math.atan2(1, radius)) > 1:
        return MarkerFit(status='marker radius too small for 1 degree')
    if not np.any(processed_mask):
        return MarkerFit()

    @cache
    def project(angle):
        return projected_corners(template, y, r, angle)

    base = project(0.0)
    edges = np.roll(base, -1, axis=0) - base
    lengths = np.linalg.norm(edges, axis=1)
    expected_sizes = sorted(lengths[:2])
    expected_area = abs(cv2.contourArea(base.astype(np.float32)))
    x, top, w, h = roi
    if expected_area < limits.get('min_area', 1):
        return MarkerFit(status='marker too small')
    low, high = template.get('sweep_deg', [-180.0, 180.0])
    sweep_centre = (low + high) / 2
    # A genuine occluder can hide the entire middle of a marker. Use the
    # rectangle diagonal as a prefilter and let the rigid fit reject clutter.
    group_gap = float(np.linalg.norm(lengths[:2])) + 2
    groups = _groups(processed_mask, group_gap, float(max(lengths)) * 1.3)
    if groups is None:
        return MarkerFit(status='ambiguous partial/group')
    single_visible_marker = (
        sum(
            len(group) == 1 and cv2.contourArea(group[0]) >= min_support * expected_area
            for group in groups
        )
        == 1
    )
    box_rejection = (
        None if single_visible_marker or not groups else 'Box needs one substantial green region.'
    )
    # This mask is a grouping selector, not extra closing; raw evidence is intact.
    candidates = []
    clipped = False
    boundary = np.zeros_like(raw_mask)
    raw_contours, _ = cv2.findContours(raw_mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    cv2.drawContours(boundary, raw_contours, -1, 255, 1)
    distances = cv2.distanceTransform(255 - boundary, cv2.DIST_L2, 3)
    height, width = raw_mask.shape

    def containment(corners, pixels, tolerance):
        a, b = corners[1] - corners[0], corners[3] - corners[0]
        q = pixels - corners[0]
        pa, pb = q @ (a / np.linalg.norm(a)), q @ (b / np.linalg.norm(b))
        return np.mean(
            (pa >= -tolerance)
            & (pa <= np.linalg.norm(a) + tolerance)
            & (pb >= -tolerance)
            & (pb <= np.linalg.norm(b) + tolerance)
        )

    def score(angle, pixels):
        corners = project(angle)
        if (
            corners[:, 0].min() <= x
            or corners[:, 1].min() <= top
            or corners[:, 0].max() >= x + w - 1
            or corners[:, 1].max() >= top + h - 1
        ):
            return None
        contained = containment(corners, pixels, 2)
        if contained < 0.90:
            return None
        left, t = np.floor(corners.min(axis=0)).astype(int)
        right, bottom = np.ceil(corners.max(axis=0)).astype(int) + 1
        shape = np.zeros((bottom - t, right - left), np.uint8)
        cv2.fillConvexPoly(shape, np.round(corners - (left, t)).astype(np.int32), 255)
        local = pixels - (left, t)
        inside_box = (
            (local[:, 0] >= 0)
            & (local[:, 0] < shape.shape[1])
            & (local[:, 1] >= 0)
            & (local[:, 1] < shape.shape[0])
        )
        inside_pixels = local[inside_box]
        support = np.count_nonzero(shape[inside_pixels[:, 1], inside_pixels[:, 0]]) / max(
            np.count_nonzero(shape), 1
        )
        if support < min_support:
            return None
        supported_edges, residuals = [], []
        centre = corners.mean(axis=0)
        for start, end in zip(corners, np.roll(corners, -1, axis=0)):
            count = max(3, math.ceil(np.linalg.norm(end - start)))
            pts = start + (end - start) * edge_sample_fractions(count)
            normal = centre - (start + end) / 2
            normal /= np.linalg.norm(normal)
            inside = np.zeros(count, bool)
            outside = np.zeros(count, bool)
            for d in (1, 2):
                ip = np.round(pts + normal * d).astype(int)
                op = np.round(pts - normal * d).astype(int)
                ip[:, 0] = ip[:, 0].clip(0, width - 1)
                ip[:, 1] = ip[:, 1].clip(0, height - 1)
                op[:, 0] = op[:, 0].clip(0, width - 1)
                op[:, 1] = op[:, 1].clip(0, height - 1)
                inside |= raw_mask[ip[:, 1], ip[:, 0]] > 0
                outside |= raw_mask[op[:, 1], op[:, 0]] == 0
            good = inside & outside
            supported_edges.append(good.mean() >= 0.25)
            p = np.round(pts[good]).astype(int)
            if len(p):
                residuals.extend(distances[p[:, 1], p[:, 0]].tolist())
        if not any(supported_edges[i] and supported_edges[(i + 1) % 4] for i in range(4)):
            return None
        residual = float(np.median(residuals)) if residuals else float('inf')
        if residual > max_residual:
            return None
        cost = float(1 - contained + residual / 2)
        boundary_support = len(residuals) / sum(max(3, math.ceil(v)) for v in lengths)
        return (
            cost + 1 - boundary_support,
            float(angle),
            corners,
            float(support),
            residual,
            cost,
            boundary_support,
            tuple(supported_edges),
        )

    def score_full_rectangle(rect, pixels, offset=(0, 0)):
        if not all(
            abs(actual - expected) <= max(1.0, 0.03 * expected)
            for actual, expected in zip(sorted(rect[1]), expected_sizes)
        ):
            return None
        centre = np.asarray(rect[0]) + offset
        angle = sweep_centre + wrap(reference_angle(y, r, centre) - sweep_centre)
        full = score(angle, pixels) if low <= angle <= high else None
        return full if full is not None and full[3] >= 0.9 else None

    def score_visible_box(raw_group, origin):
        contours, _ = cv2.findContours(raw_group, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if len(contours) != 1:
            return None, 'Box needs one connected region in the raw mask.'
        contour = contours[0]
        rect = cv2.minAreaRect(contour)
        observed_width, observed_length = sorted(rect[1])
        expected_width, expected_length = expected_sizes
        min_width = max(3, expected_width - max(2, 0.40 * expected_width))
        max_width = expected_width + max(4, 0.80 * expected_width)
        max_length = expected_length + max(4, 0.30 * expected_length)
        # Losing an end shifts a box midpoint by half the missing length.
        # Allow up to 10% shortening when that shift is small at this radius.
        shortening = max(2, min(0.10 * expected_length, 2 * radius * math.sin(math.radians(1))))
        min_length = expected_length - shortening
        if (
            not min_width <= observed_width <= max_width
            or not min_length - 1e-6 <= observed_length <= max_length
        ):
            return None, (
                f'Box size {observed_width:.1f} x {observed_length:.1f} px. '
                f'Allowed width {min_width:.1f}-{max_width:.1f}, '
                f'length {min_length:.1f}-{max_length:.1f} px.'
            )

        # Use the same bounding box as the colour preview. The rotated box
        # checks the silhouette without requiring four exact raster corners.
        bx, by, bw, bh = cv2.boundingRect(contour)
        corners = np.array(
            [[bx, by], [bx + bw - 1, by], [bx + bw - 1, by + bh - 1], [bx, by + bh - 1]], float
        )
        local_centre = corners.mean(axis=0)
        moments = cv2.moments(raw_group, binaryImage=True)
        centroid = np.array((moments['m10'], moments['m01'])) / moments['m00']
        if np.linalg.norm(centroid - local_centre) > 1.5:
            return None, 'The green pixels are uneven around the box centre.'
        centre = local_centre + origin
        observed_radius = np.linalg.norm(centre - y)
        radius_error = abs(observed_radius - radius)
        radius_limit = VISIBLE_BOX_RADIUS_TOLERANCE_PX
        if radius_error > 4:
            outline = _four_corner_outline(contour)
            if outline is not None:
                diagonal_offset = np.linalg.norm((outline[0] + outline[2] - outline[1] - outline[3]) / 2)
                if diagonal_offset > 2:
                    # Let the four-corner fit locate the centre of a skewed outline.
                    radius_limit = 4
        if radius_error > radius_limit:
            return None, (
                f'Pivot distance {observed_radius:.1f} px. '
                f'Expected {radius:.1f} px within {radius_limit} px.'
            )
        angle = sweep_centre + wrap(reference_angle(y, r, centre) - sweep_centre)
        if not low <= angle <= high:
            return None, f'Angle {wrap(angle):.1f} deg is outside the saved sweep.'

        observed_box = cv2.boxPoints(rect).astype(float)
        agreement = _mask_agreement(raw_group, observed_box)
        if agreement < VISIBLE_BOX_MIN_FILL:
            return None, f'Box overlap {agreement:.0%}. Need at least {VISIBLE_BOX_MIN_FILL:.0%}.'
        world_box = observed_box + origin
        if (
            world_box[:, 0].min() <= x
            or world_box[:, 1].min() <= top
            or world_box[:, 0].max() >= x + w - 1
            or world_box[:, 1].max() >= top + h - 1
        ):
            return None, 'The rotated box reaches the image or crop boundary.'
        residuals = []
        for start, end in zip(world_box, np.roll(world_box, -1, axis=0)):
            count = max(3, math.ceil(np.linalg.norm(end - start)))
            edge = np.rint(start + (end - start) * edge_sample_fractions(count)).astype(int)
            residuals.extend(distances[edge[:, 1], edge[:, 0]])
        residual = float(np.median(residuals))
        if residual > max_residual:
            return None, f'Box edge differs from the observed outline by {residual:.1f} px.'
        cost = 1 - agreement + residual / 2
        return (cost, angle, corners + origin, agreement, residual, cost, agreement, (True,) * 4), None

    def score_learned_outline(raw_group, origin):
        contours, _ = cv2.findContours(raw_group, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if len(contours) != 1:
            return None
        observed = _four_corner_outline(contours[0])
        if observed is None:
            return None
        observed = observed + origin
        shape = {'corners': template['visible_outline']}
        seed = reference_angle(y, r, cv2.minAreaRect(observed.astype(np.float32))[0])
        guess = projected_corners(shape, y, r, seed)
        closest = np.argmin(np.linalg.norm(guess[:, None] - observed[None, :], axis=2), axis=1)
        if len(set(closest)) != 4:
            return None
        observed = observed[closest]

        u, v = guess - y, observed - y
        rotation = math.atan2(np.sum(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]), np.sum(u * v))
        angle = sweep_centre + wrap(seed - math.degrees(rotation) - sweep_centre)
        if not low <= angle <= high:
            return None
        predicted = projected_corners(shape, y, r, angle)
        errors = np.linalg.norm(predicted - observed, axis=1)
        if np.max(errors) > max_residual:
            return None
        if (
            predicted[:, 0].min() <= x
            or predicted[:, 1].min() <= top
            or predicted[:, 0].max() >= x + w - 1
            or predicted[:, 1].max() >= top + h - 1
        ):
            return None

        # Compare the fitted silhouette with observed pixels, including the
        # ends of the strip. Close corners alone cannot fill in missing tape.
        agreement = _mask_agreement(raw_group, predicted - origin)
        if agreement < 0.9:
            return None
        residual = float(np.median(errors))
        cost = 1 - agreement + residual / 2
        return (cost, angle, project(angle), agreement, residual, cost, agreement, (True,) * 4)

    def fit_visible_quadrilateral(rigid_angles=()):
        # Only a single intact-looking silhouette can use its observed corners.
        # Closing may connect pieces, so derive the corners from raw evidence.
        contours = [contour for contour in raw_contours if cv2.contourArea(contour) >= 1]
        if clipped or len(groups) != 1 or len(contours) != 1:
            return None
        contour = contours[0]
        bx, by, bw, bh = cv2.boundingRect(contour)
        if bx <= x or by <= top or bx + bw >= x + w or by + bh >= top + h:
            return None
        epsilon = min(max_residual, 0.015 * cv2.arcLength(contour, True))
        polygon = cv2.approxPolyDP(contour, epsilon, True)
        if len(polygon) != 4 or not cv2.isContourConvex(polygon):
            return None
        area = cv2.contourArea(polygon)
        observed_area = cv2.contourArea(contour)
        if not 0.75 * expected_area <= area <= 1.25 * expected_area or observed_area < 0.95 * area:
            return None

        corners = polygon.reshape(4, 2).astype(float)
        # A projected rectangle can have diagonals that no longer bisect one
        # another. An apparently smaller rectangle alone could be occluded.
        first_midpoint = (corners[0] + corners[2]) / 2
        second_midpoint = (corners[1] + corners[3]) / 2
        if np.linalg.norm(first_midpoint - second_midpoint) <= 2:
            return None
        first = corners[2] - corners[0]
        second = corners[3] - corners[1]
        fraction, _ = np.linalg.solve(np.column_stack((first, -second)), corners[1] - corners[0])
        centre = corners[0] + fraction * first
        angle = sweep_centre + wrap(reference_angle(y, r, centre) - sweep_centre)
        if not low <= angle <= high or abs(np.linalg.norm(centre - y) - radius) > 2:
            return None
        if any(abs(wrap(rigid_angle - angle)) > 1 for rigid_angle in rigid_angles):
            return None

        expected = project(angle)
        corner_errors = np.linalg.norm(corners[:, None] - expected[None, :], axis=2)
        closest = np.argmin(corner_errors, axis=1)
        if len(set(closest)) != 4 or np.max(np.min(corner_errors, axis=1)) > max(2, 0.30 * min(lengths)):
            return None
        residuals = []
        for start, end in zip(corners, np.roll(corners, -1, axis=0)):
            count = max(3, math.ceil(np.linalg.norm(end - start)))
            edge = np.rint(start + (end - start) * edge_sample_fractions(count)).astype(int)
            errors = distances[edge[:, 1], edge[:, 0]]
            if np.mean(errors <= max_residual) < 0.9:
                return None
            residuals.extend(errors)
        return MarkerFit(
            valid=True,
            status='ok',
            centre=tuple(map(float, centre)),
            corners=corners.tolist(),
            source='quadrilateral',
            fragments=[contour],
            observed_area=float(observed_area),
            reconstructed_area=float(area),
            angle_span_deg=0.0,
            centre_span_px=0.0,
            boundary_residual_px=float(np.median(residuals)),
            angle_deg=wrap(angle),
        )

    for fragments in groups:
        points = np.vstack(fragments)
        gx, gy, gw, gh = cv2.boundingRect(points)
        group_mask = np.zeros_like(raw_mask)
        cv2.drawContours(group_mask, fragments, -1, 255, -1)
        py, px = np.where((group_mask > 0) & (raw_mask > 0))
        pixels = np.column_stack((px, py))
        if len(pixels) < min_support * expected_area:
            continue
        if gx <= x or gy <= top or gx + gw >= x + w or gy + gh >= top + h:
            clipped = True
            continue
        full = score_full_rectangle(cv2.minAreaRect(points), pixels)
        if full is None and len(fragments) == 1:
            # Use the cleaned outline to propose a centre; score against the
            # original colour evidence so missing edges still count.
            box = np.s_[gy : gy + gh, gx : gx + gw]
            cleaned_rect = _rectangle_after_edge_cleanup(processed_mask[box] & group_mask[box])
            if cleaned_rect is not None:
                full = score_full_rectangle(cleaned_rect, pixels, (gx, gy))
        if full is not None:
            candidates.append((full, fragments, len(pixels), 'full' if len(fragments) == 1 else 'split'))
            continue
        if len(fragments) == 1:
            box = np.s_[gy : gy + gh, gx : gx + gw]
            raw_group = group_mask[box] & raw_mask[box]
            if template.get('visible_outline'):
                outline = score_learned_outline(raw_group, (gx, gy))
                if outline is not None:
                    candidates.append((outline, fragments, len(pixels), 'outline'))
                    continue
            if single_visible_marker:
                visible_box, rejection = score_visible_box(raw_group, (gx, gy))
                if cv2.contourArea(fragments[0]) >= min_support * expected_area:
                    box_rejection = rejection
                if visible_box is not None:
                    candidates.append((visible_box, fragments, len(pixels), 'box'))
                    continue
        # At coarse angles only test expanded containment. Area, crop, and
        # boundary gates are applied at the refined angle where they are valid.
        extra = 2 * max(np.linalg.norm(base - y, axis=1)) * math.sin(math.radians(0.125))
        surviving = []
        for angle in (*np.arange(low, high, 0.5), high):
            corners = project(float(angle))
            if containment(corners, pixels, 2 + extra) >= 0.90:
                surviving.append(float(angle))
        found = []
        for angle in sorted({round(a + d, 5) for a in surviving for d in np.arange(-0.5, 0.501, 0.1)}):
            if low <= angle <= high:
                match = score(angle, pixels)
                if match is not None:
                    found.append(match)
        if found:
            best_match = min(found, key=lambda match: match[0])
            plausible = [match for match in found if match[0] <= best_match[0] + 0.1]
            # An occlusion edge may match the opposite end of the rectangle
            # by chance. Retain both interpretations when they have similar
            # distributed support, even if pixel residual favours one end.
            for match in found:
                if match[6] < best_match[6] - 0.05:
                    continue
                swapped_ends = any(
                    best_match[7][edge]
                    and not best_match[7][edge + 2]
                    and match[7][edge + 2]
                    and not match[7][edge]
                    or match[7][edge]
                    and not match[7][edge + 2]
                    and best_match[7][edge + 2]
                    and not best_match[7][edge]
                    for edge in (0, 1)
                )
                if swapped_ends and abs(wrap(match[1] - best_match[1])) > 1:
                    return MarkerFit(status='ambiguous partial/group', box_rejection=box_rejection)
            candidates.extend((a, fragments, len(pixels), 'partial') for a in plausible)
    if not candidates:
        quadrilateral = fit_visible_quadrilateral()
        if quadrilateral is not None:
            return quadrilateral
        return MarkerFit(
            status='crop boundary' if clipped else ('partial_uncertain' if groups else 'not_visible'),
            box_rejection=box_rejection,
        )
    # Rank nearby alternatives using distributed boundary support. A separate
    # group that passes the original score still competes, even if it exposes
    # fewer edges than a full marker elsewhere on the sweep.
    best = min(candidates, key=lambda item: item[0][0])
    supporting = {id(piece) for piece in best[1]}
    marker_extent = float(max(lengths))
    best_centre = best[0][2].mean(axis=0)
    for candidate in candidates:
        match, fragments, _, _ = candidate
        if (
            match[5] <= best[0][5] + 0.1
            and supporting.isdisjoint(id(piece) for piece in fragments)
            and np.linalg.norm(match[2].mean(axis=0) - best_centre) > marker_extent
        ):
            return MarkerFit(status='ambiguous partial/group', box_rejection=box_rejection)
    best_cost = best[0][0]
    candidates = [candidate for candidate in candidates if candidate[0][0] <= best_cost + 0.1]
    angles = [a[0][1] for a in candidates]
    centres = np.array([a[0][2].mean(axis=0) for a in candidates])
    # Circular offsets avoid a false 360-degree uncertainty at the wrap.
    offsets = [wrap(a - angles[0]) for a in angles]
    angle_span = max(offsets) - min(offsets)
    centre_span = float(np.linalg.norm(np.ptp(centres, axis=0)))
    if angle_span > 1 + 1e-8 or centre_span > 2 + 1e-8:
        quadrilateral = fit_visible_quadrilateral(angles)
        if quadrilateral is not None:
            return quadrilateral
        return MarkerFit(status='ambiguous partial/group', box_rejection=box_rejection)
    # Once the remaining fits agree on centre and angle, prefer visible full
    # geometry over a reconstruction from only one of its fragments.
    match, fragments, area, source = min(candidates, key=lambda a: (a[3] == 'partial', a[0][0]))
    _, angle, corners, _, residual, *_ = match
    centre = tuple(map(float, corners.mean(axis=0)))
    return MarkerFit(
        True,
        'ok',
        centre,
        corners.tolist(),
        source,
        fragments,
        float(area),
        expected_area,
        angle_span,
        centre_span,
        residual,
        wrap(angle),
    )
