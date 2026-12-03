"""Signed angle-to-speed calibration, independent of camera and capture code."""
from bisect import bisect_left
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

SCHEMA_VERSION = 1


def _finite(value) -> bool:
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:
        return False


def _checked_point(row: dict) -> tuple[float, float, float]:
    """Reject bad reference data instead of quietly fitting an incomplete experiment."""
    if not isinstance(row, dict):
        raise ValueError('Each summary point must be a dictionary')
    speed, angle = row.get('reference_speed_m_s'), row.get('mean_angle_deg')
    std, fraction = row.get('std_angle_deg'), row.get('valid_fraction')
    if not all(_finite(value) for value in (speed, angle, std, fraction)):
        raise ValueError('Summary speed, angle, standard deviation and valid fraction must be finite')
    if speed < 0 or not 0 <= std <= 1 or not 0.9 <= fraction <= 1:
        raise ValueError('Summary requires nonnegative speed, std <= 1 degree and valid fraction >= 0.9')
    if row.get('direction') not in ('up', 'down', 'other'):
        raise ValueError('Summary direction must be up, down or other')
    return float(speed), float(angle), float(std)


@dataclass(frozen=True)
class CalibrationModel:
    setup_id: str
    baseline_angle: float
    angles: tuple[float, ...]
    speeds: tuple[float, ...]
    metadata: dict | None = None

    def predict(self, angle: float | None) -> float | None:
        if not _finite(angle):
            return None
        if angle < self.angles[0] or angle > self.angles[-1]:
            return None
        index = bisect_left(self.angles, angle)
        if self.angles[index] == angle:
            return self.speeds[index]
        fraction = (angle - self.angles[index - 1]) / (self.angles[index] - self.angles[index - 1])
        return self.speeds[index - 1] + fraction * (self.speeds[index] - self.speeds[index - 1])


def build_model(points: list[dict], setup_id: str, baseline_angle: float) -> CalibrationModel:
    """Fit one signed monotonic branch; held-out validation rows never enter the fit.

    Accepted repeated nonzero speeds have equal weight per batch, since summaries
    do not provide sample counts. Their full range must satisfy the hysteresis
    gate max(2 degrees, 3 * maximum reported std). Zero-speed batches also check
    drift from the baseline with that tolerance; their fitted knot stays (0, 0).
    """
    if not isinstance(setup_id, str) or not setup_id.strip():
        raise ValueError('A nonempty setup_id is required')
    if not _finite(baseline_angle):
        raise ValueError('Baseline angle must be finite')
    by_speed = {}
    for row in points:
        if not isinstance(row, dict) or row.get('role') not in ('calibration', 'validation'):
            raise ValueError('Summary role must be calibration or validation')
        if row['role'] == 'validation':
            continue
        speed, angle, std = _checked_point(row)
        by_speed.setdefault(speed, []).append((angle, std))
    if len(by_speed) < 3 or 0.0 not in by_speed:
        raise ValueError('At least three distinct reference speeds including zero are required')
    ordered = []
    for speed, repeats in sorted(by_speed.items()):
        angles = [angle for angle, _ in repeats]
        tolerance = max(2.0, 3 * max(std for _, std in repeats))
        if max(angles) - min(angles) > tolerance:
            raise ValueError(f'Repeated speed {speed:g} m/s shows hysteresis or inconsistent angles')
        if speed == 0:
            if any(abs(angle) > tolerance for angle in angles):
                raise ValueError('Zero-speed angle differs from the baseline; check drift or hysteresis')
            ordered.append((0.0, 0.0))
        else:
            ordered.append((math.fsum(angle / len(angles) for angle in angles), speed))
    changes = [right[0] - left[0] for left, right in zip(ordered, ordered[1:])]
    if not (all(delta > 0 for delta in changes) or all(delta < 0 for delta in changes)):
        raise ValueError('Angles must be strictly monotonic with reference speed; use one signed branch')
    ordered.sort()
    return CalibrationModel(setup_id, float(baseline_angle),
                            tuple(angle for angle, _ in ordered),
                            tuple(speed for _, speed in ordered))


def _model_from_payload(payload: dict, setup_id: str) -> CalibrationModel:
    if not isinstance(payload, dict):
        raise ValueError('Calibration file must contain a JSON object')
    if type(payload.get('schema_version')) is not int or payload['schema_version'] != SCHEMA_VERSION:
        raise ValueError('Unsupported calibration schema version')
    saved_setup = payload.get('setup_id')
    if not isinstance(saved_setup, str) or not saved_setup.strip() or saved_setup != setup_id:
        raise ValueError('Calibration setup_id does not match this setup')
    baseline = payload.get('baseline_angle')
    angles, speeds = payload.get('angles'), payload.get('speeds')
    if not _finite(baseline):
        raise ValueError('Calibration baseline angle must be finite')
    if not isinstance(angles, list) or not isinstance(speeds, list):
        raise ValueError('Calibration angles and speeds must be arrays')
    if len(angles) < 3 or len(angles) != len(speeds):
        raise ValueError('Calibration requires at least three matched angle/speed points')
    if not all(_finite(value) for value in angles + speeds) or any(speed < 0 for speed in speeds):
        raise ValueError('Calibration requires finite angles and nonnegative finite speeds')
    if not all(right > left for left, right in zip(angles, angles[1:])):
        raise ValueError('Calibration angles must be strictly increasing')
    if not (all(right > left for left, right in zip(speeds, speeds[1:])) or
            all(right < left for left, right in zip(speeds, speeds[1:]))):
        raise ValueError('Calibration speeds must be strictly monotonic')
    if not ((angles[0] == 0 and speeds[0] == 0) or (angles[-1] == 0 and speeds[-1] == 0)):
        raise ValueError('Calibration must have an endpoint at zero deflection and zero speed')
    metadata = {key: payload[key] for key in ('sheet', 'sheet_id', 'source_run_id') if key in payload}
    if 'sheet' in metadata and not isinstance(metadata['sheet'], dict):
        raise ValueError('Calibration sheet metadata must be an object.')
    for key in ('sheet_id', 'source_run_id'):
        if key in metadata and (not isinstance(metadata[key], str) or not metadata[key].strip()):
            raise ValueError(f'Calibration {key} must be a nonempty string.')
    return CalibrationModel(saved_setup, float(baseline), tuple(map(float, angles)), tuple(map(float, speeds)),
                            metadata or None)


def save_model(path, model: CalibrationModel) -> None:
    """Atomically replace a JSON model; a failed write leaves its predecessor intact."""
    payload = dict(schema_version=SCHEMA_VERSION, setup_id=model.setup_id,
                   baseline_angle=model.baseline_angle,
                   angles=list(model.angles), speeds=list(model.speeds))
    if model.metadata:
        payload.update({key: model.metadata[key] for key in ('sheet', 'sheet_id', 'source_run_id')
                        if key in model.metadata})
    save_model_payload(path, payload, model.setup_id)


def save_model_payload(path, payload: dict, setup_id: str) -> None:
    """Validate and durably replace a model while preserving optional provenance."""
    _model_from_payload(payload, setup_id)
    destination = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=destination.parent,
                                         prefix=f'.{destination.name}.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, indent=2, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def load_model(path, setup_id: str) -> CalibrationModel:
    """Load only a validated JSON schema and exact physical-setup identifier."""
    with Path(path).open(encoding='utf-8') as stream:
        return _model_from_payload(json.load(stream), setup_id)


def validation_report(model: CalibrationModel, points: list[dict]) -> dict:
    """Report held-out error as prediction minus reference; never refit the model."""
    errors = []
    rejected = 0
    for row in points:
        if not isinstance(row, dict) or row.get('role') != 'validation':
            continue
        try:
            reference, angle, _ = _checked_point(row)
            predicted = model.predict(angle)
            if predicted is None:
                raise ValueError('Validation angle outside calibrated range')
        except ValueError:
            rejected += 1
            continue
        errors.append(dict(reference_speed_m_s=reference, mean_angle_deg=angle,
                           predicted_speed_m_s=predicted, error_m_s=predicted - reference,
                           direction=row['direction']))
    values = [row['error_m_s'] for row in errors]
    count = len(values)
    return dict(count=count, rejected_count=rejected,
                rmse_m_s=math.hypot(*values) / math.sqrt(count) if count else None,
                bias_m_s=math.fsum(value / count for value in values) if count else None,
                max_abs_error_m_s=max(map(abs, values)) if count else None,
                errors=errors)


def write_plot(path, points: list[dict], model: CalibrationModel) -> None:
    """Write a standalone SVG of measured summaries and the fitted interpolation.

    Colours distinguish roles, shapes distinguish sweep directions. Finite
    rejected batches remain visible with reduced opacity; no points are invented.
    """
    rows = [row for row in points if isinstance(row, dict)
            and row.get('role') in ('calibration', 'validation')
            and _finite(row.get('mean_angle_deg'))
            and _finite(row.get('reference_speed_m_s'))
            and row['reference_speed_m_s'] >= 0]
    xs = list(model.angles) + [row['mean_angle_deg'] for row in rows]
    ys = list(model.speeds) + [row['reference_speed_m_s'] for row in rows]
    xmin, xmax = min(xs), max(xs)
    xpad = (xmax - xmin) * 0.07 or 1.0
    xmin, xmax = xmin - xpad, xmax + xpad
    ymax = max(ys) * 1.1 or 1.0
    left, right, top, bottom = 85, 670, 75, 480

    def x(value):
        return left + (value - xmin) / (xmax - xmin) * (right - left)

    def y(value):
        return bottom - value / ymax * (bottom - top)

    root = ET.Element('svg', xmlns='http://www.w3.org/2000/svg',
                      viewBox='0 0 900 580', width='900', height='580', role='img')
    ET.SubElement(root, 'title').text = f'Wind calibration: {model.setup_id}'
    ET.SubElement(root, 'rect', width='900', height='580', fill='white')
    chart = ET.SubElement(root, 'g', {'font-family': 'sans-serif', 'font-size': '13', 'fill': '#17212b'})

    def text(px, py, value, **attrs):
        element = ET.SubElement(chart, 'text', x=str(px), y=str(py), **attrs)
        element.text = value

    def line(x1, y1, x2, y2, **attrs):
        ET.SubElement(chart, 'line', x1=str(x1), y1=str(y1), x2=str(x2), y2=str(y2), **attrs)

    text(left, 30, f'Wind calibration — {model.setup_id}', **{'font-size': '20'})
    text(left, 52, f'Signed deflection from baseline {model.baseline_angle:g} deg; interpolation only')
    for index in range(6):
        angle = xmin + (xmax - xmin) * index / 5
        speed = ymax * index / 5
        line(x(angle), top, x(angle), bottom, stroke='#e5e8eb')
        line(left, y(speed), right, y(speed), stroke='#e5e8eb')
        text(x(angle), bottom + 22, f'{angle:.3g}', **{'text-anchor': 'middle'})
        text(left - 10, y(speed) + 4, f'{speed:.3g}', **{'text-anchor': 'end'})
    line(left, bottom, right, bottom, stroke='#17212b')
    line(left, top, left, bottom, stroke='#17212b')
    text((left + right) / 2, 535, 'Deflection angle (deg)', **{'text-anchor': 'middle'})
    text(25, (top + bottom) / 2, 'Wind speed (m/s)',
         transform=f'rotate(-90 25 {(top + bottom) / 2})', **{'text-anchor': 'middle'})
    ET.SubElement(chart, 'polyline', {'class': 'model-curve', 'fill': 'none', 'stroke': '#17212b',
                  'stroke-width': '2', 'points': ' '.join(f'{x(a):.3f},{y(s):.3f}'
                                                       for a, s in zip(model.angles, model.speeds))})
    colours = {'calibration': '#126bb5', 'validation': '#cf6600'}

    def marker(parent, px, py, direction, colour):
        if direction in ('up', 'down'):
            sign = -1 if direction == 'up' else 1
            vertices = [(px, py + sign * 6), (px - 5, py - sign * 4), (px + 5, py - sign * 4)]
            ET.SubElement(parent, 'polygon', points=' '.join(f'{a:.3f},{b:.3f}' for a, b in vertices),
                          fill=colour, stroke='white')
        else:
            ET.SubElement(parent, 'circle', cx=f'{px:.3f}', cy=f'{py:.3f}', r='5',
                          fill=colour, stroke='white')

    for row in rows:
        angle, speed = row['mean_angle_deg'], row['reference_speed_m_s']
        try:
            _checked_point(row)
            quality = 'accepted'
        except ValueError:
            quality = 'rejected'
        group = ET.SubElement(chart, 'g', {'class': 'measurement', 'data-angle': f'{angle:g}',
                 'data-speed': f'{speed:g}', 'data-role': row['role'],
                 'data-direction': str(row.get('direction', 'other')), 'data-quality': quality,
                 'opacity': '1' if quality == 'accepted' else '0.4'})
        ET.SubElement(group, 'title').text = (
            f"{row['role']} / {row.get('direction', 'other')}: {angle:g} deg, {speed:g} m/s; {quality}")
        marker(group, x(angle), y(speed), row.get('direction'), colours[row['role']])
    text(705, 100, 'Role (colour)', **{'font-weight': 'bold'})
    for index, (role, colour) in enumerate(colours.items()):
        marker(chart, 715, 125 + index * 25, 'other', colour)
        text(730, 130 + index * 25, role)
    text(705, 205, 'Direction (shape)', **{'font-weight': 'bold'})
    for index, direction in enumerate(('up', 'down', 'other')):
        marker(chart, 715, 230 + index * 25, direction, '#17212b')
        text(730, 235 + index * 25, direction)
    text(705, 335, 'Faded: rejected quality')
    text(left, 565, 'Curve: calibration batches only. Validation markers are held out.')
    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)
