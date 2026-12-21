# Reproduce the Group 4 demonstration figures

Run these commands from the root of the repository. The plots run offline
without a camera, Pi or desktop. The original rendering used Python 3.13.7
and the packages pinned in [requirements.txt](requirements.txt).

```bash
cd Part-2/analysis
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python generate_figures.py --verify
```

Both PNGs and vector PDFs are written to `figures/`. Use `--output PATH` to
choose another directory. The two PNG filenames match the LaTeX source.
Copy them into the report's `Figures/` directory.

| File stem | Source and processing |
| --- | --- |
| `Group4_demo_trajectory` | Original VDAS and Raspberry Pi streams at their own timestamps, with the first VDAS reading as time zero |
| `Group4_step_ramp_gust_shaded` | Raspberry Pi readings aligned by the logger to the VDAS timestamps, with interpolated threshold crossings and measured gust peaks |

The three CSV files in `data/` come from the same Group 4 demonstration.
The trajectory reads `value_raw_mps` in the VDAS and student logs.
The dynamic panels read `ground_truth_mps` and `student_mps` from the
aligned log. No smoothing or additional time shift is applied. Grey shading
covers samples with VDAS below 2 m/s, extending halfway to adjacent samples.
These intervals remain visible for the dynamic analysis. The error statistics
exclude 67 of the 429 aligned pairs.

## Timing calculations

Times are seconds from the first VDAS reading. Each interval includes its
start and excludes its end. Each trace uses its own initial and final means.

| Transition | Initial mean | Final mean | Pi duration | Pi minus VDAS midpoint |
| --- | --- | --- | --- | --- |
| First step | 44–47 | 50–54 | 2.93 s | −0.47 s |
| Second step | 59–62 | 66–70 | 0.78 s | −0.37 s |
| Ramp | 74–77.5 | 83–85 | 2.03 s | −0.41 s |

The code linearly interpolates the first crossings at 10%, 50% and 90%
of the change between the two means. A negative midpoint difference means
the Pi reached its own midpoint earlier. Different endpoints can affect
this comparison. The two gust windows span 85–94.5 s and 94.5–107.1 s.
Each label shows the maximum aligned reading for that signal in its window.

## Checking the images

The program compares the PNG dimensions and SHA-256 hashes of decoded RGB
pixels against the report originals. With `--verify`, a mismatch returns
a nonzero exit status. The original dimensions are 3500 × 1627 and
3200 × 3296 pixels. Fonts and rendering libraries can affect exact matches
on other platforms. The PDFs are for typesetting and are outside this check.
