"""Capture camera observations, check zero evidence and apply the active speed curve."""

import math
import time

from .assembly import CALIBRATION_RANGE
from .camera_config import capture_frame, configure_camera, require_frame_period
from .geometry import FIT_FIELDS, angular_difference
from .live_performance import FrameStats
from .marker_profiles import PLATE_ROLES
from .sensor_config import tracking_config
from .sensor_io import fingerprint, finite
from .tracking import detect_reference_markers

PLATE_FIELDS = (
    'centre_x',
    'centre_y',
    'reference_angle_deg',
    'deflection_deg',
    'status',
    'source',
    *FIT_FIELDS,
)
CSV_FIELDS = (
    'sensor_timestamp_ns',
    'time_s',
    'frame_epoch_s',
    'host_epoch_s',
    'exposure_us',
    'yellow_x',
    'yellow_y',
    'red_x',
    'red_y',
    'reference_span',
    *(f'{plate}_{name}' for plate in PLATE_ROLES for name in PLATE_FIELDS),
    'skipped_frames',
    'processing_ms',
)
MODEL_FIELDS = ('thick_wind_speed_m_s', 'thick_model_status')
LIVE_ZERO_DURATION_SECONDS = 2.0
LIVE_ZERO_MIN_SAMPLES = 10


def check_session_zero(setup, bundle, curve):
    """Check current zero evidence without shifting the calibrated baseline."""
    check = setup.get('zero_checks', {}).get(curve.plate)
    calibration = bundle.get('zero_evidence', {}).get(curve.plate)
    allowed_ids = {setup['setup_id']}
    calibration_matches = isinstance(calibration, dict) and (
        calibration.get('setup_id') == setup['setup_id']
        or (
            setup.get('alignment_id') is not None
            and calibration.get('alignment_id') == setup['alignment_id']
            and calibration.get('setup_id') in allowed_ids
        )
    )
    if isinstance(check, dict) and check.get('setup_id') not in allowed_ids:
        check = None
    evidence = check
    if calibration_matches:
        captured_at = calibration.get('measured_at_epoch_s')
        checked_at = check.get('measured_at_epoch_s') if isinstance(check, dict) else None
        is_newer = (
            type(captured_at) in (int, float)
            and type(checked_at) in (int, float)
            and captured_at > checked_at
        )
        was_in_capture = isinstance(check, dict) and calibration.get(
            'supersedes_zero_check'
        ) == fingerprint(check)
        if check is None or is_newer or was_in_capture:
            evidence = calibration
    if not isinstance(evidence, dict) or evidence.get('setup_id') not in allowed_ids:
        return False
    angle = evidence.get('mean_angle_deg')
    count = evidence.get('valid_count')
    fraction = evidence.get('valid_fraction')
    std = evidence.get('std_angle_deg')
    short_live_check = (
        evidence is check and evidence.get('capture_duration_s') == LIVE_ZERO_DURATION_SECONDS
    )
    min_samples = LIVE_ZERO_MIN_SAMPLES if short_live_check else 30
    return (
        type(count) is int
        and count >= min_samples
        and type(fraction) in (int, float)
        and 0.9 <= fraction <= 1
        and type(std) in (int, float)
        and 0 <= std <= 1
        and type(angle) in (int, float)
        and math.isfinite(angle)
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
        result = detect_reference_markers(
            frame, self.config, use_visible_candidate=True, fixed_references=self.fixed_references
        )
        processing = time.monotonic() - before
        timestamp = metadata['SensorTimestamp']
        if self.first_timestamp is None:
            self.first_timestamp = timestamp
        missed = 0
        if self.last_timestamp is not None:
            missed = max(
                0, round((timestamp - self.last_timestamp) / (metadata['FrameDuration'] * 1000)) - 1
            )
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
            exposure_us = finite(exposure_us, 'Per-frame ExposureTime')
            if exposure_us <= 0:
                raise ValueError('Per-frame ExposureTime must be positive for exposure timing.')
            exposure_epoch = self.epoch_clock.to_epoch(timestamp - round(exposure_us * 1000))
        row = {
            'sensor_timestamp_ns': timestamp,
            'time_s': (timestamp - self.first_timestamp) / 1e9,
            'frame_epoch_s': exposure_epoch,
            'host_epoch_s': receipt_epoch,
            'exposure_us': exposure_us,
            'yellow_x': None,
            'yellow_y': None,
            'red_x': None,
            'red_y': None,
            'reference_span': result.reference_span,
            'skipped_frames': missed,
            'processing_ms': processing * 1000,
        }
        for role in ('yellow', 'red'):
            point = result.references.get(role, {}).get('centre')
            if point is not None:
                row[role + '_x'], row[role + '_y'] = point
        baselines = baseline if isinstance(baseline, dict) else {}
        for plate, observation in result.plates.items():
            prefix = plate + '_'
            angle = observation.reference_angle_deg
            row.update(
                {
                    prefix + 'centre_x': observation.centre[0] if observation.centre else None,
                    prefix + 'centre_y': observation.centre[1] if observation.centre else None,
                    prefix + 'reference_angle_deg': angle,
                    prefix
                    + 'deflection_deg': (
                        angular_difference(angle, baselines[plate])
                        if angle is not None and plate in baselines
                        else None
                    ),
                    prefix + 'status': observation.status,
                    prefix + 'source': observation.fit.source if observation.fit else None,
                }
            )
            for field in FIT_FIELDS:
                row[prefix + field] = (
                    getattr(observation.fit, field) if observation.valid and observation.fit else None
                )
        return row, frame, result
