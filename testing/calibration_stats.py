"""Display-only statistics. No filtering or edits to recorded samples."""

from dataclasses import dataclass
import math

from sensor_runtime import angular_difference


@dataclass
class WindowStats:
    total: int = 0
    valid: int = 0
    skipped: int = 0
    _anchor: float = 0.0
    _mean: float = 0.0
    _m2: float = 0.0

    def add(self, row):
        self.total += 1
        self.skipped += row['skipped_frames']
        angle = row['thick_reference_angle_deg']
        if row['thick_status'] != 'ok' or angle is None or not math.isfinite(angle):
            return
        # Match summarise_observations' wrap convention and population SD.
        if not self.valid:
            self._anchor = angle
        value = angular_difference(angle, self._anchor)
        self.valid += 1
        delta = value - self._mean
        self._mean += delta / self.valid
        self._m2 += delta * (value - self._mean)

    @property
    def mean(self):
        return angular_difference(self._anchor + self._mean, 0) if self.valid else None

    @property
    def sd(self):
        return math.sqrt(max(0.0, self._m2) / self.valid) if self.valid else None

    def text(self):
        mean = '--' if not self.valid else f'{self.mean:+.2f}'
        sd = '--' if not self.valid else f'{self.sd:.2f}'
        fraction = f'{self.valid/self.total:.1%}' if self.total else '--'
        return (
            f'Mean ref {mean} deg | SD {sd} deg | Valid {self.valid}/{self.total} '
            f'({fraction}) | Skipped {self.skipped}'
        )
