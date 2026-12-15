"""Map camera exposure times to epoch time for comparison with recorded CSV timestamps."""
from dataclasses import dataclass
import math
from pathlib import Path
import time

MAX_CLOCK_STEP_S = 0.10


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
