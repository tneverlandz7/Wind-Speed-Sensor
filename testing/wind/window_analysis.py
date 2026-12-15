"""Read measured reference CSVs and pair steady intervals with raw camera angles."""

import csv
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .assembly import sheet_identity
from .calibration_stats import summarise_observations
from .geometry import FIT_FIELDS, angular_difference
from .sensor_config import load_setup
from .sensor_io import FORMAT_VERSION, finite


def select_calibration_plate(reference_mean_mps, ranges):
    reference_mean_mps = finite(reference_mean_mps, "Reference speed")
    if ranges['overall_min_mps'] < reference_mean_mps <= ranges['overall_max_mps']:
        return 'thick'
    return None


@dataclass(frozen=True)
class AnalysisSettings:
    trim_s: float = 0.5
    min_duration_s: float = 5.0
    max_gap_s: float = 1.0
    min_camera_samples: int = 30
    min_valid_fraction: float = 0.90
    max_angle_std_deg: float = 2.5
    reference_std_floor_m_s: float = 0.10
    reference_std_fraction: float = 0.05
    zero_reference_limit_m_s: float = 1.0
    repeat_speed_tolerance_m_s: float = 0.10

    def __post_init__(self):
        for name, value in asdict(self).items():
            if finite(value, name) < 0:
                raise ValueError(f'{name} must be nonnegative.')
        if self.trim_s < 0.5 or self.min_duration_s < 5:
            raise ValueError(
                'Trim at least 0.5 seconds from each end and keep at least 5 usable seconds.'
            )
        if self.max_gap_s <= 0:
            raise ValueError('Gap limit must be positive.')
        if type(self.min_camera_samples) is not int or self.min_camera_samples < 30:
            raise ValueError('At least 30 camera samples are required by the model.')
        if not 0.90 <= self.min_valid_fraction <= 1:
            raise ValueError('Camera valid fraction must be between .90 and 1.')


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
    return finite(number, label)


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
    if not isinstance(metadata, dict) or metadata.get('schema_version') != FORMAT_VERSION:
        raise ValueError('Unsupported run format. Rerun sensor setup and calibration recording.')
    if metadata.get('state') not in ('complete', 'interrupted'):
        raise ValueError('Camera run is unfinished or failed.')
    if sheet_identity(metadata.get('sheet')) != metadata.get('sheet_id'):
        raise ValueError('Recording assembly identity differs from its snapshot.')
    setup = load_setup(folder / 'setup.json')
    if metadata.get('setup_id') != setup['setup_id']:
        raise ValueError('Recording setup does not match its snapshot.')
    if metadata.get('calibration_ranges') != setup['calibration_ranges']:
        raise ValueError('Recording speed-range policy differs from its setup.')
    start = finite(metadata.get('started_epoch_s'), 'Recording start')
    end = finite(metadata.get('ended_epoch_s'), 'Recording end')
    if end <= start:
        raise ValueError('Recording end must follow start.')
    anchors = [metadata.get(key) for key in ('clock_anchor', 'final_clock_anchor')]
    for anchor in anchors:
        if not isinstance(anchor, dict):
            raise ValueError('Recording has no comparable exposure clock anchor.')
        for key in ('epoch_ns', 'boot_ns', 'offset_ns', 'uncertainty_s'):
            finite(anchor.get(key), f'Clock anchor {key}')
        if (
            abs(anchor['epoch_ns'] - anchor['boot_ns'] - anchor['offset_ns']) > 1
            or not 0 <= anchor['uncertainty_s'] <= 0.05
        ):
            raise ValueError('Exposure clock anchor is inconsistent or uncertain.')
    if abs(anchors[1]['offset_ns'] - anchors[0]['offset_ns']) > 0.10e9:
        raise ValueError('Pi clock step detected.')
    raw = read_csv(
        folder / 'readings.csv',
        (
            'sensor_timestamp_ns',
            'frame_epoch_s',
            'exposure_us',
            'thick_status',
            'thick_reference_angle_deg',
        ),
    )
    rows = []
    previous = None
    for source in raw:
        stamp = csv_number(source['sensor_timestamp_ns'], 'Sensor timestamp')
        epoch = csv_number(source['frame_epoch_s'], 'Camera frame epoch')
        exposure = csv_number(source['exposure_us'], 'Exposure time')
        if exposure <= 0 or previous is not None and stamp <= previous:
            raise ValueError('Bad exposure duration or duplicate/backward frame time.')
        previous = stamp
        if abs(epoch - (stamp - round(exposure * 1000) + anchors[0]['offset_ns']) / 1e9) > 1e-6:
            raise ValueError('Frame epoch disagrees with exposure timestamp.')
        angles = {}
        statuses = {}
        sources = {}
        quality = {}
        for plate in ('thick',):
            status = source[plate + '_status']
            value = source[plate + '_reference_angle_deg']
            statuses[plate] = status
            sources[plate] = source.get(plate + '_source') or None
            angles[plate] = csv_number(value, plate + ' angle') if status == 'ok' and value else None
            if status == 'ok' and angles[plate] is None:
                raise ValueError('Valid plate observation lacks its angle.')
            quality[plate] = {
                field: csv_number(source[f'{plate}_{field}'], field)
                for field in FIT_FIELDS
                if status == 'ok' and source.get(f'{plate}_{field}')
            }
        rows.append(
            dict(
                frame_epoch_s=epoch,
                angles=angles,
                statuses=statuses,
                sources=sources,
                quality=quality,
                skipped_frames=int(source.get('skipped_frames') or 0),
            )
        )
    if type(metadata.get('sample_count')) is not int or metadata['sample_count'] != len(rows):
        raise ValueError('Run row count mismatch.')
    return metadata, setup, rows


def read_windows(path, *, validation_only=False):
    source = read_csv(path, ('name', 'role', 'target', 'start_epoch', 'end_epoch'))
    windows = []
    names = set()
    previous_end = None
    for row in source:
        name, role, target = row['name'], row['role'], row['target']
        if not name or name in names or role not in ('zero', 'cal', 'val') or target != 'thick':
            raise ValueError('Window names, roles and thick targets must be valid.')
        names.add(name)
        start = csv_number(row['start_epoch'], 'Window start')
        end = csv_number(row['end_epoch'], 'Window end') if row['end_epoch'] else None
        if end is not None and end <= start:
            raise ValueError('Window end must follow start.')
        if windows and (previous_end is None or start < previous_end):
            raise ValueError('Windows overlap or are out of order.')
        windows.append(dict(name=name, role=role, target=target, start_epoch=start, end_epoch=end))
        previous_end = end
    if validation_only:
        if any(window['role'] != 'val' for window in windows):
            raise ValueError('Validation-only analysis requires validation windows only.')
        return windows
    seen_zeros = set()
    for window in windows:
        if window['role'] != 'zero':
            continue
        plate = window['target']
        if plate in seen_zeros:
            raise ValueError(f'Duplicate zero window for {plate}.')
        seen_zeros.add(plate)
    return windows


def coverage(times, start, end, max_gap_s, label):
    if len(times) < 2 or len(set(times)) < 2:
        return f'{label}: fewer than two distinct timestamps'
    if times[0] - start > max_gap_s or end - times[-1] > max_gap_s:
        return f'{label}: missing endpoint coverage'
    if max(b - a for a, b in zip(times, times[1:])) > max_gap_s:
        return f'{label}: timestamp gap exceeds {max_gap_s:g} s'
    return None


def source_fractions(rows, plate):
    """Group both box methods under the existing summary column."""
    counts = dict.fromkeys(('full', 'split', 'outline', 'box', 'partial', 'quadrilateral'), 0)
    for row in rows:
        source = row.get('sources', {}).get(plate)
        if source == 'bounding':
            source = 'box'
        if source in counts:
            counts[source] += 1
    return {f'{plate}_{key}_fraction': count / max(len(rows), 1) for key, count in counts.items()}


def summarise_windows(
    run_dir, reference_path, alignment, settings=None, *, capture=None, validation_baselines=None
):
    settings = AnalysisSettings() if settings is None else settings
    metadata, setup, camera = read_capture(run_dir) if capture is None else capture
    if metadata.get('pi_boot_id') != alignment.pi_boot_id:
        raise ValueError('Clock checks do not belong to this Pi boot.')
    reference = read_reference_csv(reference_path)
    windows = read_windows(
        Path(run_dir) / 'windows.csv', validation_only=validation_baselines is not None
    )
    for window in windows:
        if (
            window['start_epoch'] < metadata['started_epoch_s']
            or (window['end_epoch'] or window['start_epoch']) > metadata['ended_epoch_s']
        ):
            raise ValueError('Window outside recorded camera run.')
    for row in camera:
        row['aligned_epoch_s'] = alignment.camera_to_reference(row['frame_epoch_s'])
    baselines = dict(validation_baselines or {})
    summaries = []
    points = []
    excluded = []
    previous_speed = None
    ranges = setup['calibration_ranges']
    for window in windows:
        summary = dict(window, accepted=False, reason='')
        summaries.append(summary)
        if window['end_epoch'] is None:
            summary['reason'] = 'unfinished window'
            excluded.append(dict(name=window['name'], role=window['role'], reason=summary['reason']))
            continue
        start = alignment.camera_to_reference(window['start_epoch']) + settings.trim_s
        end = alignment.camera_to_reference(window['end_epoch']) - settings.trim_s
        summary.update(aligned_start_epoch=start, aligned_end_epoch=end)
        raw = [r for r in camera if start <= r['aligned_epoch_s'] < end]
        ref = [r for r in reference if start <= r['timestamp_epoch'] < end]
        reasons = []
        if window['role'] == 'zero' and end - start < settings.min_duration_s:
            reasons.append('window too short after trimming')
        if not ref:
            reasons.append('no reference rows')
        mean = std = None
        if ref:
            speeds = np.array([r['value_raw_mps'] for r in ref])
            mean = math.fsum(speeds) / len(speeds)
            std = float(np.std(speeds))
            unsteady = std > max(
                settings.reference_std_floor_m_s, settings.reference_std_fraction * abs(mean)
            )
            summary.update(
                reference_speed_m_s=mean,
                reference_std_m_s=std,
                reference_unsteady=unsteady,
                reference_min_m_s=float(np.min(speeds)),
                reference_max_m_s=float(np.max(speeds)),
            )
        role, target = window['role'], window['target']
        if role == 'zero':
            selected = target
            if mean is not None and abs(mean) > settings.zero_reference_limit_m_s:
                reasons.append('zero reference is not near zero')
        elif mean is None:
            selected = None
        else:
            selected = select_calibration_plate(mean, ranges)
            if selected is None:
                reasons.append('reference speed must be above 0 and at most 10 m/s')
        summary['selected_plate'] = selected
        for plate in ('thick',):
            summary.update(source_fractions(raw, plate))
            for field in FIT_FIELDS:
                values = [row.get('quality', {}).get(plate, {}).get(field) for row in raw]
                values = [value for value in values if value is not None]
                summary[f'{plate}_mean_{field}'] = math.fsum(values) / len(values) if values else None
        if selected and selected not in baselines and role != 'zero':
            reasons.append(f'{selected} zero window must precede cal/val')
        if selected:
            plate_rows = [
                dict(
                    frame_epoch_s=r['aligned_epoch_s'],
                    status=r['statuses'][selected],
                    skipped_frames=r.get('skipped_frames', 0),
                    raw_angle_deg=r['angles'][selected],
                    angle_deg=r['angles'][selected],
                )
                for r in raw
            ]
            max_std = min(1.0, settings.max_angle_std_deg) if role == 'zero' else math.inf
            stats = summarise_observations(
                plate_rows,
                settings.min_camera_samples,
                min_valid_fraction=settings.min_valid_fraction,
                max_angle_std_deg=max_std,
            )
            summary.update(stats)
            if not stats['quality_ok']:
                reason = 'insufficient valid readings'
                if (
                    role == 'zero'
                    and stats['std_angle_deg'] is not None
                    and stats['std_angle_deg'] > max_std
                ):
                    reason = 'unstable resting angle'
                reasons.append(f'{selected}: {reason}')
            for times, label in (
                ([r['aligned_epoch_s'] for r in raw], 'camera'),
                (
                    [r['aligned_epoch_s'] for r in raw if r['angles'][selected] is not None],
                    'usable camera',
                ),
                ([r['timestamp_epoch'] for r in ref], 'reference'),
            ):
                problem = coverage(times, start, end, settings.max_gap_s, label)
                if problem:
                    reasons.append(problem)
        summary['reason'] = '; '.join(reasons)
        if reasons:
            excluded.append(
                dict(name=window['name'], role=role, plate=selected, reason=summary['reason'])
            )
            continue
        if role == 'zero':
            baselines[selected] = summary['mean_angle_deg']
            angle = 0.0
            speed = 0.0
            direction = 'other'
        else:
            angle = angular_difference(summary['mean_angle_deg'], baselines[selected])
            speed = mean
            delta = None if previous_speed is None else speed - previous_speed
            direction = (
                'other' if delta is None or abs(delta) <= 0.10 else ('up' if delta > 0 else 'down')
            )
            previous_speed = speed
        summary.update(
            accepted=True,
            mean_raw_angle_deg=summary['mean_angle_deg'],
            mean_angle_deg=angle,
            direction=direction,
        )
        points.append(
            dict(
                summary,
                plate=selected,
                reference_speed_m_s=speed,
                role='validation' if role == 'val' else 'calibration',
                window_name=window['name'],
                raw_file='readings.csv',
                quality_ok=True,
            )
        )
    inputs = {
        name: provenance(Path(run_dir) / name)
        for name in ('run.json', 'setup.json', 'readings.csv', 'windows.csv')
    }
    inputs['reference'] = provenance(reference_path)
    return dict(
        schema_version=FORMAT_VERSION,
        setup=setup,
        run=metadata,
        baseline_angle=baselines,
        points=points,
        windows=summaries,
        excluded=excluded,
        inputs=inputs,
        settings=asdict(settings),
        camera=camera,
        reference=reference,
    )
