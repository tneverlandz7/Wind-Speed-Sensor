"""Read measured reference CSVs and pair steady intervals with raw camera angles."""
import csv
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

import numpy as np

from calibration_recording import sheet_identity
from calibration_timing import finite_number
from sensor_config import load_setup
from sensor_runtime import angular_difference, summarise_observations


@dataclass(frozen=True)
class AnalysisSettings:
    trim_s: float = .5
    min_duration_s: float = 5.0
    max_gap_s: float = 1.0
    min_camera_samples: int = 30
    min_valid_fraction: float = .90
    max_angle_std_deg: float = 1.0
    reference_std_floor_m_s: float = .10
    reference_std_fraction: float = .05
    zero_reference_limit_m_s: float = .20
    repeat_speed_tolerance_m_s: float = .10

    def __post_init__(self):
        for name, value in asdict(self).items():
            if finite_number(value, name) < 0:
                raise ValueError(f'{name} must be nonnegative.')
        if self.min_duration_s <= 0 or self.max_gap_s <= 0:
            raise ValueError('Duration and gap limits must be positive.')
        if type(self.min_camera_samples) is not int or self.min_camera_samples < 30:
            raise ValueError('At least 30 camera samples are required by the model.')
        if not .90 <= self.min_valid_fraction <= 1 or not 0 <= self.max_angle_std_deg <= 1:
            raise ValueError('Camera settings must meet the model gates: fraction >= .90, std <= 1 degree.')


def provenance(path):
    path = Path(path)
    return dict(path=str(path.resolve()), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def read_csv(path, required):
    with Path(path).open(newline='', encoding='utf-8-sig') as stream:
        reader = csv.DictReader(stream)
        missing = [key for key in required if key not in (reader.fieldnames or ())]
        if missing:
            raise ValueError(f'{path}: missing columns {", ".join(missing)}')
        rows = list(reader)
    if not rows:
        raise ValueError(f'{path}: no rows.')
    return rows


def csv_number(value, label):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f'{label} must contain finite numbers.') from error
    return finite_number(number, label)


def read_reference_csv(path):
    rows = read_csv(path, ('timestamp_epoch', 'value_raw_mps'))
    previous = None
    result = []
    for row in rows:
        timestamp = csv_number(row['timestamp_epoch'], 'Reference timestamp_epoch')
        speed = csv_number(row['value_raw_mps'], 'Reference value_raw_mps')
        if previous is not None and timestamp < previous:
            raise ValueError('Reference clock moved backward or rows are out of order.')
        previous = timestamp
        result.append(dict(timestamp_epoch=timestamp, value_raw_mps=speed))
    return result


def read_capture(run_dir):
    folder = Path(run_dir)
    metadata = json.loads((folder / 'run.json').read_text())
    if not isinstance(metadata, dict) or metadata.get('schema_version') != 1:
        raise ValueError('Unsupported camera recording metadata.')
    if metadata.get('state') not in ('complete', 'interrupted'):
        raise ValueError('Camera run is unfinished or failed; clock or recording errors prevent calibration.')
    setup = load_setup(folder / 'setup.json')
    if metadata.get('setup_id') != setup['setup_id']:
        raise ValueError('Recording setup does not match its setup snapshot.')
    if sheet_identity(metadata.get('sheet')) != metadata.get('sheet_id'):
        raise ValueError('Recording sheet metadata changed; do not mix sheets in one run.')
    if not isinstance(metadata.get('run_id'), str) or not metadata['run_id']:
        raise ValueError('Recording has no run identity.')
    start = finite_number(metadata.get('started_epoch_s'), 'Recording start')
    end = finite_number(metadata.get('ended_epoch_s'), 'Recording end')
    if end <= start:
        raise ValueError('Recording end must follow start.')
    anchors = [metadata.get(key) for key in ('clock_anchor', 'final_clock_anchor')]
    for anchor in anchors:
        if not isinstance(anchor, dict):
            raise ValueError('Recording has no comparable exposure clock anchor.')
        for key in ('epoch_ns', 'boot_ns', 'offset_ns', 'uncertainty_s'):
            finite_number(anchor.get(key), f'Clock anchor {key}')
        if abs(anchor['epoch_ns'] - anchor['boot_ns'] - anchor['offset_ns']) > 1:
            raise ValueError('Exposure clock anchor is inconsistent.')
        if not 0 <= anchor['uncertainty_s'] <= .05:
            raise ValueError('Exposure clock anchor is too uncertain.')
    if abs(anchors[1]['offset_ns'] - anchors[0]['offset_ns']) > .10e9:
        raise ValueError('Pi clock step detected in exposure anchors.')
    raw = read_csv(folder / 'readings.csv', ('sensor_timestamp_ns', 'frame_epoch_s', 'exposure_us', 'raw_angle_deg',
                                           'detection_valid', 'status'))
    rows = []
    previous = None
    for source in raw:
        stamp = csv_number(source['sensor_timestamp_ns'], 'Sensor timestamp')
        epoch = csv_number(source['frame_epoch_s'], 'Camera frame_epoch_s')
        exposure_us = csv_number(source['exposure_us'], 'Per-frame exposure_us')
        if exposure_us <= 0:
            raise ValueError('Per-frame exposure_us must be positive.')
        if previous is not None and stamp <= previous:
            raise ValueError('Camera clock moved backward or duplicate frames were logged.')
        previous = stamp
        if abs(epoch - (stamp - round(exposure_us * 1000) + anchors[0]['offset_ns']) / 1e9) > 1e-6:
            raise ValueError('Camera epoch does not match its exposure timestamp and clock anchor.')
        valid = source['detection_valid'].lower()
        if valid not in ('true', 'false'):
            raise ValueError('Camera detection_valid must be True or False.')
        angle = csv_number(source['raw_angle_deg'], 'Camera angle') if source['raw_angle_deg'] != '' else None
        if valid == 'true' and (angle is None or source['status'] != 'ok'):
            raise ValueError('Valid camera detection requires an angle and ok status.')
        rows.append(dict(frame_epoch_s=epoch, raw_angle_deg=angle if valid == 'true' else None,
                         angle_deg=None, status=source['status'] if valid == 'true' else 'invalid',
                         skipped_frames=int(source.get('skipped_frames') or 0)))
    if type(metadata.get('sample_count')) is not int or metadata['sample_count'] != len(rows):
        raise ValueError('Camera row count does not match the finished recording metadata.')
    if rows[0]['frame_epoch_s'] < start - .1 or rows[-1]['frame_epoch_s'] > end + .1:
        raise ValueError('Camera samples fall outside their recorded run.')
    return metadata, setup, rows


def read_windows(path):
    source = read_csv(path, ('name', 'role', 'start_epoch', 'end_epoch'))
    windows = []
    names = set()
    previous_end = None
    for row in source:
        name, role = row['name'], row['role']
        if not name or name in names or role not in ('zero', 'cal', 'val'):
            raise ValueError('Window names must be unique and roles zero/cal/val.')
        names.add(name)
        start = csv_number(row['start_epoch'], 'Window start')
        end = csv_number(row['end_epoch'], 'Window end') if row['end_epoch'] else None
        if end is not None and end <= start:
            raise ValueError('Window end must follow start.')
        if windows and (previous_end is None or start < previous_end):
            raise ValueError('Windows overlap or are out of order.')
        windows.append(dict(name=name, role=role, start_epoch=start, end_epoch=end))
        previous_end = end
    if windows[0]['role'] != 'zero' or sum(w['role'] == 'zero' for w in windows) != 1:
        raise ValueError('Exactly one initial zero window is required before all other windows.')
    if windows[0]['end_epoch'] is None:
        raise ValueError('Initial zero window is unfinished.')
    return windows


def coverage(times, start, end, max_gap_s, label):
    if len(times) < 2 or len(set(times)) < 2:
        return f'{label}: fewer than two distinct timestamps'
    if times[0] - start > max_gap_s or end - times[-1] > max_gap_s:
        return f'{label}: missing endpoint coverage'
    if max(b - a for a, b in zip(times, times[1:])) > max_gap_s:
        return f'{label}: timestamp gap exceeds {max_gap_s:g} s'
    return None


def summarise_windows(run_dir, reference_path, alignment, settings=None, *, capture=None):
    settings = AnalysisSettings() if settings is None else settings
    metadata, setup, camera = read_capture(run_dir) if capture is None else capture
    if metadata.get('pi_boot_id') != alignment.pi_boot_id:
        raise ValueError('Clock checks do not belong to the recorded Pi boot.')
    reference = read_reference_csv(reference_path)
    windows = read_windows(Path(run_dir) / 'windows.csv')
    for window in windows:
        if window['start_epoch'] < metadata['started_epoch_s'] or (
                (window['end_epoch'] or window['start_epoch']) > metadata['ended_epoch_s']):
            raise ValueError('Measurement windows must lie inside the recorded camera run.')
    for row in camera:
        row['aligned_epoch_s'] = alignment.camera_to_reference(row['frame_epoch_s'])
    summaries, points, excluded = [], [], []
    baseline = None
    previous_speed = None
    for window in windows:
        summary = dict(window, accepted=False, reason='')
        summaries.append(summary)
        if window['end_epoch'] is None:
            summary['reason'] = 'unfinished window'
        else:
            try:
                start = alignment.camera_to_reference(window['start_epoch']) + settings.trim_s
                end = alignment.camera_to_reference(window['end_epoch']) - settings.trim_s
            except ValueError:
                raise ValueError('Window lies outside the recorded timing bounds.') from None
            summary.update(aligned_start_epoch=start, aligned_end_epoch=end)
            reasons = []
            if end - start < settings.min_duration_s:
                reasons.append('window too short after trimming')
            raw = [r for r in camera if start <= r['aligned_epoch_s'] < end]
            ref = [r for r in reference if start <= r['timestamp_epoch'] < end]
            angle_stats = summarise_observations(raw, settings.min_camera_samples)
            summary.update(angle_stats)
            summary.update(reference_count=len(ref))
            for times, label in (([r['aligned_epoch_s'] for r in raw], 'camera'),
                                 ([r['aligned_epoch_s'] for r in raw if r['status'] == 'ok' and r['raw_angle_deg'] is not None], 'usable camera'),
                                 ([r['timestamp_epoch'] for r in ref], 'reference')):
                problem = coverage(times, start, end, settings.max_gap_s, label)
                if problem:
                    reasons.append(problem)
            if not angle_stats['quality_ok'] or angle_stats['valid_fraction'] < settings.min_valid_fraction or (
                angle_stats['std_angle_deg'] is not None and angle_stats['std_angle_deg'] > settings.max_angle_std_deg):
                reasons.append('camera: insufficient valid readings or unstable angle')
            if ref:
                speeds = np.array([r['value_raw_mps'] for r in ref])
                mean = float(np.mean(speeds))
                std = float(np.std(speeds))
                times = np.array([r['timestamp_epoch'] - start for r in ref])
                centred = times - np.mean(times)
                denominator = float(np.dot(centred, centred))
                slope = float(np.dot(centred, speeds - mean) / denominator) if denominator > 0 else None
                summary.update(reference_speed_m_s=mean, reference_std_m_s=std,
                               reference_min_m_s=float(np.min(speeds)), reference_max_m_s=float(np.max(speeds)),
                               reference_trend_m_s_per_s=slope,
                               reference_coverage_s=float(times[-1] - times[0]))
                if std > max(settings.reference_std_floor_m_s, settings.reference_std_fraction * abs(mean)):
                    reasons.append('reference: speed is not steady enough')
                if window['role'] == 'zero':
                    if abs(mean) > settings.zero_reference_limit_m_s:
                        reasons.append('zero reference is not near zero; verify tunnel-off/reference zero')
                elif mean < 0:
                    reasons.append('reference: mean speed must be nonnegative')
            summary['reason'] = '; '.join(reasons)
        if summary['reason']:
            excluded.append(dict(name=window['name'], role=window['role'], reason=summary['reason']))
            if window['role'] == 'zero':
                raise ValueError('Unusable initial zero: ' + summary['reason'])
            continue
        if window['role'] == 'zero':
            baseline = summary['mean_angle_deg']
            angle, speed, direction = 0.0, 0.0, 'other'
        else:
            angle = angular_difference(summary['mean_angle_deg'], baseline)
            speed = summary['reference_speed_m_s']
            delta = None if previous_speed is None else speed - previous_speed
            direction = 'other' if delta is None or abs(delta) <= .10 else ('up' if delta > 0 else 'down')
            previous_speed = speed
        summary.update(accepted=True, mean_raw_angle_deg=summary['mean_angle_deg'],
                       mean_angle_deg=angle, direction=direction)
        point = dict(summary, reference_speed_m_s=speed,
                     role='validation' if window['role'] == 'val' else 'calibration',
                     window_name=window['name'], raw_file='readings.csv', quality_ok=True)
        points.append(point)
    inputs = {name: provenance(Path(run_dir) / name) for name in ('run.json', 'setup.json', 'readings.csv', 'windows.csv')}
    inputs['reference'] = provenance(reference_path)
    return dict(schema_version=1, setup=setup, run=metadata, baseline_angle=baseline,
                points=points, windows=summaries, excluded=excluded, inputs=inputs,
                settings=asdict(settings), camera=camera, reference=reference)
