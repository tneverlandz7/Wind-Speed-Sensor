"""Write calibration points, the measurement timeline and the fitted curve."""

import csv
import math
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from .geometry import angular_difference
from .sensor_io import write_json


def write_timeline(path, result):
    camera, reference = result['camera'], result['reference']
    origin, finish = camera[0]['aligned_epoch_s'], camera[-1]['aligned_epoch_s']
    if finish <= origin:
        raise ValueError('Timeline requires a positive recording duration.')
    root = ET.Element(
        'svg',
        xmlns='http://www.w3.org/2000/svg',
        width='1200',
        height='820',
        viewBox='0 0 1200 820',
        role='img',
    )
    ET.SubElement(root, 'title').text = 'Aligned thick plate camera and measured reference windows'
    ET.SubElement(root, 'rect', width='1200', height='820', fill='white')
    group = ET.SubElement(root, 'g', {'font-family': 'sans-serif', 'font-size': '13', 'fill': '#17212b'})

    def text(x, y, value, **attrs):
        ET.SubElement(group, 'text', x=str(x), y=str(y), **attrs).text = value

    def line(x1, y1, x2, y2, **attrs):
        ET.SubElement(group, 'line', x1=str(x1), y1=str(y1), x2=str(x2), y2=str(y2), **attrs)

    x = lambda stamp: 90 + 1070 * (stamp - origin) / (finish - origin)
    text(
        90,
        28,
        'Camera / reference alignment — ' + result['run'].get('sheet', {}).get('name', 'thick plate'),
        **{'font-size': '20'},
    )
    text(90, 52, 'Green = zero     Blue = calibration     Orange = validation     Red = excluded')
    series = []
    for plate, label, colour in [('thick', 'Thick plate deflection (degrees)', '#16833a')]:
        baseline = result['baseline_angle'].get(plate)
        values = [
            (
                row['aligned_epoch_s'],
                (
                    angular_difference(row['angles'][plate], baseline)
                    if baseline is not None and row['angles'].get(plate) is not None
                    else None
                ),
            )
            for row in camera
        ]
        series.append((label, values, colour))
    series.append(
        (
            'Reference speed (m/s)',
            [
                (row['timestamp_epoch'], row['value_raw_mps'])
                for row in reference
                if origin <= row['timestamp_epoch'] <= finish
            ],
            '#cf6600',
        )
    )

    for index, (label, values, colour) in enumerate(series):
        top = 105 + index * 230
        bottom = top + 170
        finite = [value for _, value in values if value is not None]
        low, high = min(finite, default=0), max(finite, default=1)
        margin = max((high - low) * 0.08, 0.1)
        low, high = low - margin, high + margin
        y = lambda value: bottom - 170 * (value - low) / (high - low)
        text(90, top - 18, label, **{'font-weight': 'bold'})
        for window in result['windows']:
            start, end = window.get('aligned_start_epoch'), window.get('aligned_end_epoch')
            if start is None or end is None or end <= start:
                continue
            left, right = max(origin, start), min(finish, end)
            if right <= left:
                continue
            fill = '#dbeafe' if window['role'] == 'cal' else '#ffedd5'
            if window['role'] == 'zero':
                fill = '#dcfce7'
            if not window['accepted']:
                fill = '#fecaca'
            rect = ET.SubElement(
                group,
                'rect',
                x=str(x(left)),
                y=str(top),
                width=str(x(right) - x(left)),
                height='170',
                fill=fill,
                **{'data-window': window['name']},
            )
            ET.SubElement(rect, 'title').text = (
                f"{window['role']} / {window['name']}: {window['reason'] or 'accepted'}"
            )
            if index == 0:
                text(x(left) + 3, top + 15, window['role'].upper() + ' ' + window['name'])
        for n in range(5):
            value = low + (high - low) * n / 4
            line(90, y(value), 1160, y(value), stroke='#e5e7eb')
            text(78, y(value) + 4, f'{value:.3g}', **{'text-anchor': 'end'})
        for n in range(7):
            stamp = origin + (finish - origin) * n / 6
            line(x(stamp), top, x(stamp), bottom, stroke='#e5e7eb')
            text(x(stamp), bottom + 20, f'{stamp-origin:.1f}', **{'text-anchor': 'middle'})
        segments, current = [], []
        for stamp, value in values:
            if value is None:
                if current:
                    segments.append(current)
                    current = []
            else:
                current.append((stamp, value))
        if current:
            segments.append(current)
        stride = max(1, math.ceil(len(values) / 1800))
        for segment in segments:
            sampled = segment[::stride]
            if sampled[-1] != segment[-1]:
                sampled.append(segment[-1])
            ET.SubElement(
                group,
                'polyline',
                points=' '.join(f'{x(t):.2f},{y(v):.2f}' for t, v in sampled),
                fill='none',
                stroke=colour,
                **{'stroke-width': '1.3'},
            )
        line(90, bottom, 1160, bottom, stroke='#17212b')
    stamp = datetime.fromtimestamp(origin, timezone.utc).isoformat(timespec='milliseconds')
    text(90, 790, 'Seconds from first aligned camera exposure: ' + stamp)
    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)


def write_points(folder, points):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / 'points.json', points)
    fields = (
        'plate',
        'window_name',
        'selected_plate',
        'role',
        'direction',
        'reference_speed_m_s',
        'mean_raw_angle_deg',
        'mean_angle_deg',
        'std_angle_deg',
        'valid_fraction',
        'sample_count',
        'valid_count',
        'skipped_frames',
        'raw_file',
    )
    with (folder / 'points.csv').open('w', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(points)


def write_plate_plot(path, plate, points, curve):
    """Write a per-plate SVG showing accepted camera summaries and its interpolation."""
    colour = '#17823b'
    observed = [
        p
        for p in points
        if p.get('plate') == plate
        and p.get('role') in ('calibration', 'validation')
        and p.get('mean_angle_deg') is not None
        and p.get('reference_speed_m_s') is not None
    ]
    xs = list(curve.angles) + [float(p['mean_angle_deg']) for p in observed]
    ys = list(curve.speeds) + [float(p['reference_speed_m_s']) for p in observed]
    zero_endpoint = curve.zero_segment_endpoint()
    if zero_endpoint is not None:
        xs.append(0)
        ys.append(0)
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    xpad = max((xmax - xmin) * 0.08, 0.5)
    ypad = max((ymax - ymin) * 0.08, 0.2)
    xmin -= xpad
    xmax += xpad
    ymin = max(0, ymin - ypad)
    ymax += ypad
    left, right, top, bottom = 80, 690, 65, 470
    x = lambda value: left + (value - xmin) / (xmax - xmin) * (right - left)
    y = lambda value: bottom - (value - ymin) / (ymax - ymin) * (bottom - top)
    root = ET.Element(
        'svg',
        xmlns='http://www.w3.org/2000/svg',
        width='850',
        height='560',
        viewBox='0 0 850 560',
        role='img',
    )
    ET.SubElement(root, 'title').text = f'{plate.title()} plate calibration curve'
    ET.SubElement(root, 'rect', width='850', height='560', fill='white')
    group = ET.SubElement(root, 'g', {'font-family': 'sans-serif', 'font-size': '13', 'fill': '#17212b'})

    def text(px, py, value, **attrs):
        ET.SubElement(group, 'text', x=str(px), y=str(py), **attrs).text = value

    text(
        left,
        28,
        f'{plate.title()} plate: speed versus signed angle from its own zero',
        **{'font-size': '18'},
    )
    text(710, 87, '● Calibration', fill=colour)
    text(710, 112, '● Validation', fill='#d56a12')
    text(710, 137, '● Rest zero', fill='#334155')
    text(710, 172, '━ Measured', fill=colour)
    if zero_endpoint is not None:
        text(710, 197, '┅ Estimated', fill=colour)
    for i in range(6):
        xv = xmin + (xmax - xmin) * i / 5
        yv = ymin + (ymax - ymin) * i / 5
        ET.SubElement(
            group, 'line', x1=str(x(xv)), y1=str(top), x2=str(x(xv)), y2=str(bottom), stroke='#e5e7eb'
        )
        ET.SubElement(
            group, 'line', x1=str(left), y1=str(y(yv)), x2=str(right), y2=str(y(yv)), stroke='#e5e7eb'
        )
        text(x(xv), bottom + 20, f'{xv:.3g}', **{'text-anchor': 'middle'})
        text(left - 9, y(yv) + 4, f'{yv:.3g}', **{'text-anchor': 'end'})
    ET.SubElement(
        group, 'line', x1=str(left), y1=str(bottom), x2=str(right), y2=str(bottom), stroke='#17212b'
    )
    ET.SubElement(
        group, 'line', x1=str(left), y1=str(top), x2=str(left), y2=str(bottom), stroke='#17212b'
    )
    text((left + right) / 2, 525, 'Signed angle from zero (degrees)', **{'text-anchor': 'middle'})
    text(
        20,
        (top + bottom) / 2,
        'Wind speed (m/s)',
        transform=f'rotate(-90 20 {(top+bottom)/2})',
        **{'text-anchor': 'middle'},
    )
    angles = [
        a + (b - a) * step / 30 for a, b in zip(curve.angles, curve.angles[1:]) for step in range(30)
    ]
    angles.append(curve.angles[-1])
    ET.SubElement(
        group,
        'polyline',
        points=' '.join(f'{x(a):.2f},{y(curve.predict(a)):.2f}' for a in angles),
        fill='none',
        stroke=colour,
        **{'stroke-width': '2'},
    )
    if zero_endpoint is not None:
        angle, speed = zero_endpoint
        samples = [(angle * (step / 30) ** 2, speed * step / 30) for step in range(31)]
        ET.SubElement(
            group,
            'polyline',
            points=' '.join(f'{x(a):.2f},{y(s):.2f}' for a, s in samples),
            fill='none',
            stroke=colour,
            **{'stroke-width': '2', 'stroke-dasharray': '5 4'},
        )
    for point in observed:
        role = point['role']
        cx, cy = x(float(point['mean_angle_deg'])), y(float(point['reference_speed_m_s']))
        fill = colour if role == 'calibration' else '#d56a12'
        if point['reference_speed_m_s'] == 0:
            fill = '#334155'
        ET.SubElement(
            group,
            'circle',
            cx=str(cx),
            cy=str(cy),
            r='4',
            fill=fill,
            **{'data-role': role, 'data-window': str(point.get('window_name', ''))},
        )
    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)
