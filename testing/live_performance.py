"""Per-run live diagnostics. All durations use the monotonic clock."""
from array import array
import time

import numpy as np


def exposure_time(row, now, boot_now):
    """Map the CSV exposure start from Linux BOOTTIME to monotonic seconds."""
    age = boot_now - (row['sensor_timestamp_ns'] / 1e9 - row['exposure_us'] / 1e6)
    if not 0 <= age <= 1:
        raise ValueError('Camera frame stale or camera timestamp outside the Pi clock range.')
    return now - age


def frame_time(row):
    if row['frame_epoch_s'] is None or not hasattr(time, 'CLOCK_BOOTTIME'):
        return None
    before = time.monotonic()
    boot = time.clock_gettime(time.CLOCK_BOOTTIME)
    after = time.monotonic()
    if after - before > .005:
        # Resample if scheduling interrupted the clock pair.
        before = time.monotonic()
        boot = time.clock_gettime(time.CLOCK_BOOTTIME)
        after = time.monotonic()
        if after - before > .005:
            raise ValueError('Could not synchronise camera and serial clocks.')
    return exposure_time(row, (before + after) / 2, boot)


def region(row, curve):
    status = row['thick_model_status']
    if status == 'zero check required':
        return 'ZERO REQUIRED'
    if row['thick_status'] != 'ok':
        return 'TRACKING LOST'
    if status == 'out of calibration range':
        return 'OUT OF RANGE'
    if status != 'ok':
        return status.upper()
    angle = row['thick_deflection_deg']
    if angle <= 0 <= curve.angles[0]:
        return 'ZERO'
    if not curve.angles[0] <= angle <= curve.angles[-1]:
        return 'LOW-SPEED ESTIMATE'
    return 'MEASURED RANGE'


class Performance:
    def __init__(self, now):
        self.started = now
        self.paused = None
        self.valid = self.skips = 0
        self.processing = array('d')
        self.age = array('d')
        self.lost_at = None
        self.longest = 0.
        self.previous_stamp = None
        self.camera_seconds = 0.
        self.camera_intervals = 0

    def _end_loss(self, now):
        if self.lost_at is not None:
            self.longest = max(self.longest, now - self.lost_at)
            self.lost_at = None

    def pause(self, now):
        self._end_loss(now)
        self.paused = now
        self.previous_stamp = None

    def resume(self, now):
        self.started += now - self.paused
        self.paused = None

    def add(self, row, now, age):
        self.processing.append(row['processing_ms'])
        if age is not None:
            self.age.append(age * 1000)
        stamp = row['sensor_timestamp_ns']
        if self.previous_stamp is not None and stamp > self.previous_stamp:
            self.camera_seconds += (stamp - self.previous_stamp) / 1e9
            self.camera_intervals += 1 + row['skipped_frames']
        self.previous_stamp = stamp
        self.skips += row['skipped_frames']
        if row['thick_status'] == 'ok':
            self.valid += 1
            self._end_loss(now)
        elif self.lost_at is None:
            self.lost_at = now

    def summary(self, now):
        elapsed = max(0., (now if self.paused is None else self.paused) - self.started)
        count = len(self.processing)
        median, p95 = map(float, np.percentile(self.processing, [50, 95])) if count else (None, None)
        loss = now - self.lost_at if self.lost_at is not None else 0.
        return dict(duration_s=elapsed, processed_frames=count, valid_detections=self.valid,
                    invalid_detections=count-self.valid, valid_fraction=self.valid/max(1,count),
                    skipped_frames=self.skips, processed_fps=count/elapsed if elapsed else 0.,
                    estimated_camera_fps=self.camera_intervals/self.camera_seconds if self.camera_seconds else None,
                    processing_median_ms=median, processing_p95_ms=p95,
                    age_p95_ms=float(np.percentile(self.age, 95)) if self.age else None,
                    longest_tracking_loss_s=max(loss, self.longest))


def performance_line(stats):
    fps = stats['estimated_camera_fps']
    age = stats['age_p95_ms']
    camera = '--' if fps is None else f'{fps:.1f}'
    latency = '--' if age is None else f'{age:.1f}'
    return (f"Camera ~{camera} fps | processed {stats['processed_fps']:.1f} fps | "
            f"valid {stats['valid_fraction']:.1%} | skipped {stats['skipped_frames']} | "
            f"processing median/P95 {stats['processing_median_ms']:.1f}/{stats['processing_p95_ms']:.1f} ms | "
            f"age P95 {latency} ms")
