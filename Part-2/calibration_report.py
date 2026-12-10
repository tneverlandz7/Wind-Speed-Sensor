"""Standalone SVG timeline for both plate angles and the measured reference speed."""
from datetime import datetime, timezone
import math
import xml.etree.ElementTree as ET

from sensor_runtime import angular_difference


def write_timeline(path, result):
    camera, reference = result['camera'], result['reference']
    origin, finish = camera[0]['aligned_epoch_s'], camera[-1]['aligned_epoch_s']
    if finish <= origin:
        raise ValueError('Timeline requires a positive recording duration.')
    root = ET.Element('svg', xmlns='http://www.w3.org/2000/svg', width='1200', height='820',
                      viewBox='0 0 1200 820', role='img')
    ET.SubElement(root, 'title').text = 'Aligned two-plate camera and measured reference windows'
    ET.SubElement(root, 'rect', width='1200', height='820', fill='white')
    group = ET.SubElement(root, 'g', {'font-family': 'sans-serif', 'font-size': '13', 'fill': '#17212b'})

    def text(x, y, value, **attrs):
        ET.SubElement(group, 'text', x=str(x), y=str(y), **attrs).text = value

    def line(x1, y1, x2, y2, **attrs):
        ET.SubElement(group, 'line', x1=str(x1), y1=str(y1), x2=str(x2), y2=str(y2), **attrs)

    x = lambda stamp: 90 + 1070 * (stamp - origin) / (finish - origin)
    text(90, 28, 'Camera / reference alignment — ' + result['run'].get('sheet', {}).get('name', 'two-plate assembly'),
         **{'font-size': '20'})
    text(90, 52, 'Separate axes; only marked steady intervals enter analysis. Red windows were excluded.')
    series = []
    for plate, label, colour in (('thin', 'Thin plate deflection (degrees)', '#16833a'),
                                 ('thick', 'Thick plate deflection (degrees)', '#126bb5')):
        baseline = result['baseline_angle'].get(plate)
        values = [(row['aligned_epoch_s'], angular_difference(row['angles'][plate], baseline)
                   if baseline is not None and row['angles'].get(plate) is not None else None) for row in camera]
        series.append((label, values, colour))
    series.append(('Reference speed (m/s)',
                   [(row['timestamp_epoch'], row['value_raw_mps']) for row in reference
                    if origin <= row['timestamp_epoch'] <= finish], '#cf6600'))

    for index, (label, values, colour) in enumerate(series):
        top = 105 + index * 230
        bottom = top + 170
        finite = [value for _, value in values if value is not None]
        low, high = min(finite, default=0), max(finite, default=1)
        margin = max((high - low) * .08, .1)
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
            rect = ET.SubElement(group, 'rect', x=str(x(left)), y=str(top), width=str(x(right)-x(left)),
                                 height='170', fill=fill, **{'data-window': window['name']})
            ET.SubElement(rect, 'title').text = f"{window['role']} / {window['name']}: {window['reason'] or 'accepted'}"
            if index == 0:
                text(x(left)+3, top+15, window['name'])
        for n in range(5):
            value = low + (high-low)*n/4
            line(90, y(value), 1160, y(value), stroke='#e5e7eb')
            text(78, y(value)+4, f'{value:.3g}', **{'text-anchor':'end'})
        for n in range(7):
            stamp = origin + (finish-origin)*n/6
            line(x(stamp), top, x(stamp), bottom, stroke='#e5e7eb')
            text(x(stamp), bottom+20, f'{stamp-origin:.1f}', **{'text-anchor':'middle'})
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
        stride = max(1, math.ceil(len(values)/1800))
        for segment in segments:
            sampled = segment[::stride]
            if sampled[-1] != segment[-1]:
                sampled.append(segment[-1])
            ET.SubElement(group, 'polyline', points=' '.join(f'{x(t):.2f},{y(v):.2f}' for t,v in sampled),
                          fill='none', stroke=colour, **{'stroke-width':'1.3'})
        line(90, bottom, 1160, bottom, stroke='#17212b')
    stamp = datetime.fromtimestamp(origin, timezone.utc).isoformat(timespec='milliseconds')
    text(90, 790, 'Seconds from first aligned camera exposure: ' + stamp)
    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)
