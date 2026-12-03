"""Shared measured-angle stream, visible ROI boundary, and interruption-safe logs."""

from datetime import datetime, timezone
import csv
from pathlib import Path
import tempfile
import time

import cv2
import numpy as np

from camera_config import capture_frame, configure_camera
from calibration_timing import finite_number
from colour_test import FrameStats
from dowel_tracking import detect_dowel
from sensor_config import tracking_config, write_json

WINDOW = 'Wind sensor - ROI crop shown in blue'
CSV_FIELDS = ('sensor_timestamp_ns', 'time_s', 'frame_epoch_s', 'host_epoch_s', 'exposure_us', 'raw_angle_deg', 'angle_deg',
              'wind_speed_m_s', 'detection_valid', 'status', 'skipped_frames', 'processing_ms')


def angular_difference(angle, baseline):
    return (angle - baseline + 180) % 360 - 180


def start_camera(camera, setup):
    configure_camera(camera)
    camera.set_controls(dict(setup['controls'], AeEnable=False, AwbEnable=False))
    camera.start()
    # Let controls apply and discard queued startup frames before measurement.
    until = time.monotonic() + 0.5
    while time.monotonic() < until:
        capture_frame(camera)


class SensorSession:
    def __init__(self, camera, setup, epoch_clock=None):
        self.camera = camera
        self.setup = setup
        self.config = tracking_config(setup)
        self.epoch_clock = epoch_clock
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
        result = detect_dowel(frame, self.config)
        processing = time.monotonic() - before
        timestamp = metadata['SensorTimestamp']
        if self.first_timestamp is None:
            self.first_timestamp = timestamp
        missed = 0
        if self.last_timestamp is not None:
            missed = max(0, round((timestamp - self.last_timestamp) /
                                 (metadata['FrameDuration'] * 1000)) - 1)
        self.last_timestamp = timestamp
        self.total_skipped += missed
        self.stats.add(metadata, 'one candidate' if result.valid else result.status, processing)
        raw = result.angle_deg if result.valid else None
        exposure_us = metadata.get('ExposureTime')
        exposure_epoch = None
        if self.epoch_clock:
            exposure_us = finite_number(exposure_us, 'Per-frame ExposureTime')
            if exposure_us <= 0:
                raise ValueError('Per-frame ExposureTime must be positive for exposure timing.')
            # Picamera2 guide §6.4.1: SensorTimestamp is first-pixel readout;
            # subtract this frame's exposure duration for first-row exposure start.
            exposure_epoch = self.epoch_clock.to_epoch(timestamp - round(exposure_us * 1000))
        row = {'sensor_timestamp_ns': timestamp, 'time_s': (timestamp - self.first_timestamp) / 1e9,
               'frame_epoch_s': exposure_epoch, 'host_epoch_s': receipt_epoch, 'exposure_us': exposure_us,
               'raw_angle_deg': raw,
               'angle_deg': angular_difference(raw, baseline) if raw is not None and baseline is not None else None,
               'wind_speed_m_s': None, 'detection_valid': result.valid, 'status': result.status,
               'skipped_frames': missed, 'processing_ms': processing * 1000}
        now = time.monotonic()
        if now - self.stats.started >= 1:
            received = self.camera.frames
            self.last_report = self.stats.report(now, received)
            if self.report_performance:
                print(self.last_report)
            self.stats = FrameStats(now, received, last_timestamp=self.stats.last_timestamp)
        return row, frame, result


def render_observation(frame, result, setup, row, message=''):
    """Show the whole scene: cropping is explicit and never hidden by a cropped-only view."""
    width = 900
    scale = width / frame.shape[1]
    view = cv2.resize(frame, (width, round(frame.shape[0] * scale)), interpolation=cv2.INTER_AREA)
    x, y, w, h = setup['tracking']['roi']
    # Display the same crop mask used by detection, including matches rejected
    # by later geometry checks. Work at preview size and never change raw frames.
    left = min(view.shape[1] - 1, round(x * scale))
    top = min(view.shape[0] - 1, round(y * scale))
    right = min(view.shape[1], max(left + 1, round((x + w) * scale)))
    bottom = min(view.shape[0], max(top + 1, round((y + h) * scale)))
    region = view[top:bottom, left:right]
    mask = cv2.resize(result.mask, (region.shape[1], region.shape[0]),
                      interpolation=cv2.INTER_NEAREST)
    selected = mask != 0
    magenta = np.array((255, 0, 255), dtype=np.float32)
    region[selected] = (region[selected] * 0.55 + magenta * 0.45).astype(np.uint8)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(region, contours, -1, (255, 0, 255), 1)
    colour = (0, 0, 255) if result.status == 'crop boundary' else (255, 160, 40)
    cv2.rectangle(view, (round(x * scale), round(y * scale)),
                  (round((x + w - 1) * scale), round((y + h - 1) * scale)), colour, 2)
    px, py = setup['tracking']['pivot']
    cv2.circle(view, (round(px * scale), round(py * scale)), 5, (255, 255, 255), -1)
    if result.centre is not None:
        cv2.circle(view, tuple(round(v * scale) for v in result.centre), 5, (0, 255, 0), -1)
    if result.line is not None:
        a, b = result.line
        cv2.line(view, tuple(round(v * scale) for v in a), tuple(round(v * scale) for v in b),
                 (0, 255, 0), 2)
    heading = np.zeros((110, width, 3), np.uint8)
    crop = 'CROPPING ON' if setup['crop_enabled'] else 'CROPPING OFF - full frame'
    raw = row.get('raw_angle_deg')
    if row['angle_deg'] is None and raw is not None:
        angle_text = f'Raw orientation {raw:+.2f} deg'
    else:
        angle = '--' if row['angle_deg'] is None else f"{row['angle_deg']:+.2f} deg"
        angle_text = f'Deflection {angle}'
    speed = '--' if row['wind_speed_m_s'] is None else f"{row['wind_speed_m_s']:.2f} m/s"
    for n, text in enumerate((f'{crop} | ROI x={x} y={y} w={w} h={h}',
                               f"{row['status']} | {angle_text} | Speed {speed}",
                               'Magenta: colour matches | Green: accepted marker | Blue/red: crop boundary',
                               message)):
        cv2.putText(heading, text[:125], (8, 22 + n * 26), cv2.FONT_HERSHEY_SIMPLEX,
                    0.5, (255, 255, 255), 1, cv2.LINE_AA)
    return np.vstack((heading, view))


def summarise_observations(rows, min_samples=30):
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
    quality = len(valid) >= min_samples and fraction >= 0.9 and std is not None and std <= 1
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
