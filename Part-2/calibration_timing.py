"""Map camera exposure times to epoch time and align independently checked PCs."""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import time

MAX_CLOCK_STEP_S = 0.10
MAX_UNCERTAINTY_S = 0.25


def finite_number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{label} must be finite.')
    return float(value)


def pi_identity():
    import socket
    return {'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'hostname': socket.gethostname()}


class FrameEpochClock:
    def __init__(self, wall_clock_ns=time.time_ns, boot_clock_ns=None):
        if boot_clock_ns is None:
            if not hasattr(time, 'CLOCK_BOOTTIME'):
                raise ValueError('Camera epoch timing requires Linux CLOCK_BOOTTIME on the Pi.')
            boot_clock_ns = lambda: time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        self.wall_clock_ns = wall_clock_ns
        self.boot_clock_ns = boot_clock_ns
        self.anchor = None
        self.last_anchor = None
        self.sample_anchor()

    def sample_anchor(self):
        before = self.wall_clock_ns()
        boot = self.boot_clock_ns()
        after = self.wall_clock_ns()
        if after < before or after - before > MAX_CLOCK_STEP_S * 1e9:
            raise ValueError('Wall clock step or delayed camera clock anchor.')
        epoch = (before + after) // 2
        anchor = dict(epoch_ns=epoch, boot_ns=boot, offset_ns=epoch - boot,
                      uncertainty_s=(after - before) / 2e9)
        if self.anchor is not None and abs(anchor['offset_ns'] - self.anchor['offset_ns']) > MAX_CLOCK_STEP_S * 1e9:
            raise ValueError('Pi wall clock step detected; repeat calibration with stable clocks.')
        if self.anchor is None:
            self.anchor = anchor
        self.last_anchor = anchor
        return dict(anchor)

    def to_epoch(self, sensor_timestamp_ns):
        stamp = finite_number(sensor_timestamp_ns, 'Sensor timestamp')
        if stamp < 0:
            raise ValueError('Sensor timestamp must be nonnegative.')
        return (sensor_timestamp_ns + self.anchor['offset_ns']) / 1e9


def measure_clock_offset(exchange, wall_clock=time.time, trials=8, monotonic_clock=time.monotonic):
    """exchange() returns Pi epoch_s, boot_id and hostname over an established link."""
    if not isinstance(trials, int) or trials < 1:
        raise ValueError('Need at least one clock trial.')
    observations = []
    identity = None
    for _ in range(trials):
        mono_before = monotonic_clock()
        before = wall_clock()
        reply = exchange()
        after = wall_clock()
        mono_after = monotonic_clock()
        before = finite_number(before, 'Laptop send time')
        after = finite_number(after, 'Laptop receive time')
        epoch = finite_number(reply.get('epoch_s'), 'Pi response time')
        rtt = after - before
        if rtt < 0 or abs(rtt - (mono_after - mono_before)) > MAX_CLOCK_STEP_S:
            raise ValueError('Laptop clock step detected during probe.')
        current_identity = (reply.get('boot_id'), reply.get('hostname'))
        if not all(isinstance(v, str) and v.strip() for v in current_identity):
            raise ValueError('Clock probe is missing Pi identity.')
        if identity is not None and current_identity != identity:
            raise ValueError('Pi boot identity changed during probe.')
        identity = current_identity
        midpoint = (before + after) / 2
        observations.append(dict(laptop_epoch_s=midpoint, pi_epoch_s=epoch,
                                 pi_minus_laptop_s=epoch - midpoint,
                                 round_trip_s=rtt, uncertainty_s=rtt / 2))
    best = min(observations, key=lambda row: row['round_trip_s'])
    return dict(best, schema_version=1, pi_boot_id=identity[0], pi_hostname=identity[1],
                trials=observations)


@dataclass(frozen=True)
class ClockAlignment:
    before: dict
    after: dict

    @property
    def pi_boot_id(self):
        return self.before['pi_boot_id']

    def camera_to_reference(self, epoch_s):
        epoch = finite_number(epoch_s, 'Camera epoch')
        left, right = self.before['pi_epoch_s'], self.after['pi_epoch_s']
        if not left <= epoch <= right:
            raise ValueError('Clock checks must bracket all camera times being aligned.')
        fraction = (epoch - left) / (right - left)
        offset = self.before['pi_minus_laptop_s'] + fraction * (
            self.after['pi_minus_laptop_s'] - self.before['pi_minus_laptop_s'])
        return epoch - offset


@dataclass(frozen=True)
class RecordedTimestampAlignment:
    """Use epoch timestamps unchanged; alignment of the two computers is assumed."""
    run_start: float
    run_end: float
    pi_boot_id: str

    def camera_to_reference(self, epoch_s):
        epoch = finite_number(epoch_s, 'Camera epoch')
        if not self.run_start <= epoch <= self.run_end:
            raise ValueError('Timestamp falls outside the recorded camera run.')
        return epoch


def load_alignment(before_path, after_path, run_start, run_end, pi_boot_id=None):
    checks = []
    for path in (before_path, after_path):
        payload = json.loads(Path(path).read_text())
        if not isinstance(payload, dict) or payload.get('schema_version') != 1:
            raise ValueError('Unsupported clock-check file.')
        for key in ('laptop_epoch_s', 'pi_epoch_s', 'pi_minus_laptop_s', 'uncertainty_s'):
            finite_number(payload.get(key), key)
        if not 0 <= payload['uncertainty_s'] <= MAX_UNCERTAINTY_S:
            raise ValueError('Clock-check uncertainty exceeds 0.25 seconds.')
        if abs(payload['pi_epoch_s'] - payload['laptop_epoch_s'] - payload['pi_minus_laptop_s']) > 1e-6:
            raise ValueError('Clock-check offset is inconsistent with its timestamps.')
        if not isinstance(payload.get('pi_boot_id'), str) or not payload['pi_boot_id'].strip():
            raise ValueError('Clock check lacks Pi boot identity.')
        checks.append(payload)
    before, after = checks
    if before.get('laptop_hostname') != after.get('laptop_hostname'):
        raise ValueError('Both clock checks must come from the same reference laptop.')
    if before['pi_boot_id'] != after['pi_boot_id'] or (pi_boot_id is not None and before['pi_boot_id'] != pi_boot_id):
        raise ValueError('Clock checks and camera recording must use the same Pi boot.')
    start, end = finite_number(run_start, 'Run start'), finite_number(run_end, 'Run end')
    if not before['pi_epoch_s'] <= start <= end <= after['pi_epoch_s'] or before['pi_epoch_s'] >= after['pi_epoch_s']:
        raise ValueError('Clock checks must bracket the complete camera recording.')
    if after['laptop_epoch_s'] <= before['laptop_epoch_s']:
        raise ValueError('Laptop clock checks are out of order.')
    if abs(after['pi_minus_laptop_s'] - before['pi_minus_laptop_s']) > MAX_CLOCK_STEP_S + 1e-9:
        raise ValueError('Pi/laptop clock drift exceeds 0.10 seconds; repeat with stable clocks.')
    return ClockAlignment(before, after)
