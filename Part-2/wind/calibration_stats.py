"""Running preview statistics and batch quality checks for signed angle observations."""

import math
from dataclasses import dataclass

import numpy as np

from .geometry import angular_difference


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
    quality = (
        len(valid) >= min_samples
        and fraction >= min_valid_fraction
        and std is not None
        and std <= max_angle_std_deg
    )
    return {
        'sample_count': len(rows),
        'valid_count': len(valid),
        'valid_fraction': fraction,
        'mean_angle_deg': mean,
        'std_angle_deg': std,
        'quality_ok': quality,
        'skipped_frames': sum(r.get('skipped_frames', 0) for r in rows),
    }
