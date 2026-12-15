"""Shared measured-angle stream, visible ROI boundary, and interruption-safe logs."""

from datetime import datetime, timezone
import csv
import math
from pathlib import Path
import tempfile
import time

import cv2
import numpy as np

from camera_config import capture_frame, configure_camera, require_frame_period
from calibration_timing import finite_number
from colour_test import FrameStats
from marker_profiles import MARKER_COLOURS_BGR, PLATE_ROLES
from reference_config import CALIBRATION_RANGE
from reference_tracking import box_centre, detect_reference_markers, visible_candidate_box
from sensor_config import tracking_config, write_json
from sensor_io import fingerprint

WINDOW = 'Wind sensor - ROI crop shown in blue'
FIT_FIELDS = ('observed_area', 'reconstructed_area', 'angle_span_deg', 'centre_span_px', 'boundary_residual_px')
PLATE_FIELDS = ('centre_x', 'centre_y', 'reference_angle_deg', 'deflection_deg', 'status', 'source', *FIT_FIELDS)
CSV_FIELDS = (
    'sensor_timestamp_ns', 'time_s', 'frame_epoch_s', 'host_epoch_s', 'exposure_us',
    'yellow_x', 'yellow_y', 'red_x', 'red_y', 'reference_span',
    *(f'{plate}_{name}' for plate in PLATE_ROLES for name in PLATE_FIELDS),
    'skipped_frames', 'processing_ms',
)
MODEL_FIELDS = ('thick_wind_speed_m_s', 'thick_model_status')
LIVE_ZERO_DURATION_SECONDS = 2.0
LIVE_ZERO_MIN_SAMPLES = 10


def angular_difference(angle, baseline):
    return (angle - baseline + 180) % 360 - 180


def check_session_zero(setup, bundle, curve):
    """Check current zero evidence without shifting the calibrated baseline."""
    check = setup.get('zero_checks', {}).get(curve.plate)
    calibration = bundle.get('zero_evidence', {}).get(curve.plate)
    allowed_ids = {setup['setup_id']}
    calibration_matches = isinstance(calibration, dict) and (
        calibration.get('setup_id') == setup['setup_id']
        or (setup.get('alignment_id') is not None and calibration.get('alignment_id') == setup['alignment_id']
            and calibration.get('setup_id') in allowed_ids)
    )
    if isinstance(check, dict) and check.get('setup_id') not in allowed_ids:
        check = None
    evidence = check
    if calibration_matches:
        captured_at = calibration.get('measured_at_epoch_s')
        checked_at = check.get('measured_at_epoch_s') if isinstance(check, dict) else None
        is_newer = (type(captured_at) in (int, float) and type(checked_at) in (int, float)
                    and captured_at > checked_at)
        was_in_capture = (isinstance(check, dict)
                          and calibration.get('supersedes_zero_check') == fingerprint(check))
        if check is None or is_newer or was_in_capture:
            evidence = calibration
    if not isinstance(evidence, dict) or evidence.get('setup_id') not in allowed_ids:
        return False
    angle = evidence.get('mean_angle_deg')
    count = evidence.get('valid_count')
    fraction = evidence.get('valid_fraction')
    std = evidence.get('std_angle_deg')
    short_live_check = evidence is check and evidence.get('capture_duration_s') == LIVE_ZERO_DURATION_SECONDS
    min_samples = LIVE_ZERO_MIN_SAMPLES if short_live_check else 30
    return (
        type(count) is int and count >= min_samples
        and type(fraction) in (int, float) and .9 <= fraction <= 1
        and type(std) in (int, float) and 0 <= std <= 1
        and type(angle) in (int, float) and math.isfinite(angle)
        and abs(angular_difference(angle, curve.baseline_angle)) <= 5
    )


def apply_plate_models(row, curves, zero_ready=None):
    """Add independent speed estimates without borrowing another plate's curve."""
    result = dict(row)
    for plate in PLATE_ROLES:
        speed_key, model_key = plate + '_wind_speed_m_s', plate + '_model_status'
        result[speed_key] = None
        status = result.get(plate + '_status', 'missing')
        if status != 'ok':
            result[model_key] = status
            continue
        curve = curves.get(plate)
        if curve is None:
            result[model_key] = 'no calibration'
            continue
        if zero_ready is not None and not zero_ready.get(plate, False):
            result[model_key] = 'zero check required'
            continue
        deflection = result.get(plate + '_deflection_deg')
        if deflection is not None and math.isfinite(deflection) and deflection <= 0 <= curve.angles[0]:
            result[speed_key] = 0.0
            result[model_key] = 'ok'
            continue
        if deflection is not None and abs(deflection) <= 1e-9:
            result[model_key] = 'no measurable deflection'
            continue
        # Saturate only beyond the high-speed end. Offline validation remains strict.
        if deflection is not None and math.isfinite(deflection):
            increasing = curve.speeds[-1] > curve.speeds[0]
            past_high = deflection > curve.angles[-1] if increasing else deflection < curve.angles[0]
            if past_high:
                result[speed_key] = CALIBRATION_RANGE['overall_max_mps']
                result[model_key] = f"capped at {result[speed_key]:g} m/s"
                continue
        speed = curve.predict(deflection)
        result[speed_key] = speed
        result[model_key] = 'ok' if speed is not None else 'out of calibration range'
    return result


def start_camera(camera, setup):
    require_frame_period(setup['profile']['shared']['camera']['frame_duration_us'])
    configure_camera(camera)
    camera.set_controls(dict(setup['controls'], AeEnable=False, AwbEnable=False))
    camera.start()
    # Let controls apply and discard queued startup frames before measurement.
    until = time.monotonic() + 0.5
    while time.monotonic() < until:
        capture_frame(camera)


class SensorSession:
    def __init__(self, camera, setup, epoch_clock=None, *, fixed_references=False):
        self.camera = camera
        self.setup = setup
        self.config = tracking_config(setup)
        self.epoch_clock = epoch_clock
        self.fixed_references = fixed_references
        self.report_performance = True
        self.begin_segment()

    def begin_segment(self):
        """Reset batch timing so operator pauses are not counted as missed readings."""
        self.first_timestamp = self.last_timestamp = None
        self.stats = FrameStats(time.monotonic(), self.camera.frames)
        self.last_report = 'Waiting for performance report'
        self.total_skipped = 0

    def read(self, baseline=None):
        frame, metadata = capture_frame(self.camera)
        receipt_epoch = time.time()
        before = time.monotonic()
        result = detect_reference_markers(frame, self.config, use_visible_candidate=True,
                                          fixed_references=self.fixed_references)
        processing = time.monotonic() - before
        timestamp = metadata['SensorTimestamp']
        if self.first_timestamp is None:
            self.first_timestamp = timestamp
        missed = 0
        if self.last_timestamp is not None:
            missed = max(0, round((timestamp - self.last_timestamp) / (metadata['FrameDuration'] * 1000)) - 1)
        self.last_timestamp = timestamp
        self.total_skipped += missed
        valid = sum(plate.valid for plate in result.plates.values())
        self.stats.add(metadata, 'one candidate' if valid else result.status, processing)
        now = time.monotonic()
        if self.report_performance and now - self.stats.started >= 1:
            self.last_report = self.stats.report(now, self.camera.frames)
            self.stats = FrameStats(now, self.camera.frames, last_timestamp=timestamp)
        exposure_us = metadata.get('ExposureTime')
        exposure_epoch = None
        if self.epoch_clock:
            exposure_us = finite_number(exposure_us, 'Per-frame ExposureTime')
            if exposure_us <= 0:
                raise ValueError('Per-frame ExposureTime must be positive for exposure timing.')
            exposure_epoch = self.epoch_clock.to_epoch(timestamp - round(exposure_us * 1000))
        row = {'sensor_timestamp_ns': timestamp, 'time_s': (timestamp - self.first_timestamp) / 1e9,
               'frame_epoch_s': exposure_epoch, 'host_epoch_s': receipt_epoch, 'exposure_us': exposure_us,
               'yellow_x': None, 'yellow_y': None, 'red_x': None, 'red_y': None,
               'reference_span': result.reference_span, 'skipped_frames': missed, 'processing_ms': processing * 1000}
        for role in ('yellow','red'):
            point=result.references.get(role,{}).get('centre')
            if point is not None:
                row[role+'_x'],row[role+'_y']=point
        baselines = baseline if isinstance(baseline,dict) else {}
        for plate, observation in result.plates.items():
            prefix=plate+'_'
            angle=observation.reference_angle_deg
            row.update({prefix+'centre_x': observation.centre[0] if observation.centre else None,
                        prefix+'centre_y': observation.centre[1] if observation.centre else None,
                        prefix+'reference_angle_deg': angle,
                        prefix+'deflection_deg': angular_difference(angle,baselines[plate]) if angle is not None and plate in baselines else None,
                        prefix+'status': observation.status,
                        prefix+'source': observation.fit.source if observation.fit else None})
            for field in FIT_FIELDS:
                row[prefix + field] = getattr(observation.fit, field) if observation.valid and observation.fit else None
        return row, frame, result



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
    width=900; scale=width/frame.shape[1]
    view=cv2.resize(frame,(width,round(frame.shape[0]*scale)),interpolation=cv2.INTER_AREA)
    highlight_colour_matches(view, result.raw_masks.values())
    geometry=setup.get('session_geometry',{})
    x,y,w,h=geometry.get('roi',(0,0,frame.shape[1],frame.shape[0]))
    x0,y0,x1,y1=round(x*scale),round(y*scale),round((x+w)*scale),round((y+h)*scale)
    clipped = any('crop boundary' in obs.status for obs in result.plates.values())
    cv2.rectangle(view,(x0,y0),(x1,y1),(0,0,255) if clipped else (255,160,40),2)
    fixed_points = [result.references.get(role, {}).get('centre') for role in ('yellow', 'red')]
    if all(point is not None for point in fixed_points):
        pivot_px, reference_px = [tuple(round(v * scale) for v in point) for point in fixed_points]
        cv2.line(view, pivot_px, reference_px, (255, 255, 255), 1)
    for role in ('yellow', 'red'):
        point=result.references.get(role,{}).get('centre')
        if point:
            cv2.circle(view,tuple(round(v*scale) for v in point),4,MARKER_COLOURS_BGR[role],-1)
    provisional = set()
    for plate, role in PLATE_ROLES.items():
        color = MARKER_COLOURS_BGR[role]
        obs=result.plates.get(plate)
        if obs is None: continue
        pivot = result.references.get('yellow', {}).get('centre')
        if obs.candidate_box is not None:
            _draw_candidate(view, obs.candidate_box, pivot, scale)
        elif obs.centre:
            p=tuple(round(v*scale) for v in obs.centre)
            cv2.circle(view,p,5,color,-1)
            if pivot: cv2.line(view,tuple(round(v*scale) for v in pivot),p,color,2)
            if obs.fit and obs.fit.corners:
                box_colour = (0, 200, 255) if obs.fit.source == 'partial' else color
                cv2.polylines(view,[np.round(np.array(obs.fit.corners)*scale).astype(np.int32)],True,box_colour,1)
        elif result.tracking_method == 'rectangle' and role in result.masks:
            template = setup.get('profile', {}).get('plates', {}).get(plate, {}).get('template')
            box = visible_candidate_box(result.masks[role], result.raw_masks[role],
                                        pivot, result.reference_span, template)
            if box is not None:
                _draw_candidate(view, box, pivot, scale)
                provisional.add(plate)
    heading=np.zeros((130,width,3),np.uint8)
    lines=[f"CROPPING {'ON' if setup.get('crop_enabled') else 'OFF'} | ROI x={x} y={y} w={w} h={h}",
           'ORANGE PIVOT '+result.references.get('yellow',{}).get('status','--')+' | RED '+result.references.get('red',{}).get('status','--')]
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
        lines.append(f'{plate.upper()} | {status}{fit_label} | ref {angle_text}{deflection_text} | speed {speed_text}')
    lines.append(message)
    for obs in result.plates.values():
        if not obs.valid and obs.fit and obs.fit.box_rejection:
            lines.append(obs.fit.box_rejection)
    for i, text in enumerate(lines):
        cv2.putText(heading, text[:125], (8, 22+i*25), cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1, cv2.LINE_AA)
    if live is not None:
        state, serial, uncertainty = live
        green, amber, red = (90, 232, 120), (50, 194, 255), (80, 80, 255)
        colour = green if state in ('ZERO', 'MEASURED RANGE') else amber
        if state.startswith(('TRACKING LOST', 'OUT OF RANGE')):
            colour = red
        heading[:] = (34, 29, 24)
        cv2.putText(heading, f'{speed_text}    {state}', (10, 29), cv2.FONT_HERSHEY_SIMPLEX,
                    .77, colour, 2, cv2.LINE_AA)
        cv2.putText(heading, f'Serial {serial}    Uncertainty {uncertainty:.3f} m/s (provisional)',
                    (10, 57), cv2.FONT_HERSHEY_SIMPLEX, .56,
                    red if serial.startswith(('offline', 'failed')) else green, 1, cv2.LINE_AA)
        for y, label in ((85, lines[2]), (113, message)):
            cv2.putText(heading, label, (10, y), cv2.FONT_HERSHEY_SIMPLEX, .53,
                        (240, 240, 240), 1, cv2.LINE_AA)
    return np.vstack((heading,view))



def summarise_observations(rows, min_samples=30, *, min_valid_fraction=0.9, max_angle_std_deg=1.0):
    valid = [r for r in rows if r['status'] == 'ok' and r['raw_angle_deg'] is not None]
    values = [r['angle_deg'] if r['angle_deg'] is not None else r['raw_angle_deg'] for r in valid]
    # Centre around the first sample to avoid a false 358-degree swing at +/-180.
    if values:
        centred = np.array([values[0] + angular_difference(v, values[0]) for v in values])
        mean = float(np.mean(centred))
        mean = angular_difference(mean, 0)
        std = float(np.std(centred))
    else:
        mean = std = None
    fraction = len(valid) / max(len(rows), 1)
    quality = (len(valid) >= min_samples and fraction >= min_valid_fraction
               and std is not None and std <= max_angle_std_deg)
    return {'sample_count': len(rows), 'valid_count': len(valid), 'valid_fraction': fraction,
            'mean_angle_deg': mean, 'std_angle_deg': std, 'quality_ok': quality,
            'skipped_frames': sum(r.get('skipped_frames', 0) for r in rows)}


def new_run_folder(root, prefix):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_')
    return Path(tempfile.mkdtemp(prefix=prefix + '_' + stamp, dir=root))


def collect_batch(session, path, baseline=None, duration=5.0, preview=True, keep_preview_open=False):
    """Record a fixed-duration batch. q/Ctrl+C returns a rejected, preserved partial batch."""
    session.begin_segment()
    rows = []
    aborted = False
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    display_at = start
    try:
        with path.open('x', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
            writer.writeheader()
            while time.monotonic() - start < duration:
                row, frame, result = session.read(baseline)
                writer.writerow(row)
                rows.append(row)
                if len(rows) % 60 == 0:
                    handle.flush()
                now = time.monotonic()
                if preview and now >= display_at:
                    display_at = now + 0.1
                    ui = render_observation(frame, result, session.setup, row,
                                            'Recording calibration batch | q cancels this batch')
                    cv2.imshow(WINDOW, ui)
                    if cv2.waitKey(1) & 0xFF == ord('q'):
                        aborted = True
                        break
                    if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) == 0:
                        aborted = True
                        break
    except KeyboardInterrupt:
        aborted = True
    finally:
        if preview and not keep_preview_open:
            cv2.destroyAllWindows()
    summary = summarise_observations(rows)
    summary.update(aborted=aborted, quality_ok=summary['quality_ok'] and not aborted,
                   raw_file=str(path.name))
    write_json(path.with_suffix('.json'), summary)
    return summary
