"""Recreate the two Group 4 report figures from the original logger CSVs."""

from pathlib import Path
import argparse
import hashlib
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.ticker import MultipleLocator
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
BLUE, ORANGE, PURPLE = "#167ec1", "#e66b11", "#7047a0"
SHADE = "#dce2ea"
# SHA-256 of decoded RGB pixels in the two report attachments.
EXPECTED = {
    "Group4_demo_trajectory": (
        (3500, 1627),
        "8f394ea93b3a8b093a6c5bb30a6a1555f4421ea950150bbc05510f1c92040aa5",
    ),
    "Group4_step_ramp_gust_shaded": (
        (3200, 3296),
        "37db419fc9394b6b9322bdc5055c09f983865aa54cd31c00f9077cd108533737",
    ),
}


def read(kind, *fields):
    path = ROOT / "data" / f"Group4_log1_20261217_123330_{kind}.csv"
    with path.open() as stream:
        header = stream.readline().strip().split(",")
        cols = [header.index(name) for name in ("timestamp_epoch", *fields)]
        return np.loadtxt(stream, delimiter=",", usecols=cols).T


def exclusions(ax, t, reference, end):
    # Each VDAS sample represents the interval halfway to its neighbours.
    edges = np.r_[0, (t[:-1] + t[1:]) / 2, end]
    for i, j in np.flatnonzero(np.diff(np.r_[False, reference < 2, False])).reshape(
        -1, 2
    ):
        ax.axvspan(edges[i], edges[j], color=SHADE, lw=0, zorder=0)
    ax.axhline(2, color="#727e8c", lw=0.85, ls=(0, (4, 4)), zorder=1.6)


def trajectory(t, v, s, y):
    fig, ax = plt.subplots(figsize=(10, 4.65))
    fig.subplots_adjust(left=0.082, right=0.981, bottom=0.155, top=0.735)
    exclusions(ax, t, v, s[-1])
    ax.set_axisbelow(True)
    ax.grid(color="#adb5bd", alpha=0.19, lw=0.65)
    (ref,) = ax.plot(
        t, v, color="#1f77b4", lw=2, label="VDAS / Pitot reference (~4 Hz)"
    )
    (pi,) = ax.plot(
        s, y, color="#ff7f0e", lw=0.95, label="Raspberry Pi estimate (~200 Hz)"
    )
    ax.tick_params(direction="out", length=5)
    ax.set(
        xlim=(s[0], s[-1]),
        ylim=(-0.55, 11.2),
        xticks=np.arange(0, 106, 10),
        yticks=np.arange(0, 11, 2),
    )
    ax.set_ylabel("Airspeed (m/s)", fontsize=12)
    ax.set_xlabel("Elapsed time from first VDAS sample (s)", fontsize=12, labelpad=6)
    ax.set_title(
        "Run 1 — complete wind-tunnel trajectory",
        loc="left",
        fontweight="bold",
        fontsize=14,
        pad=10,
    )
    fig.legend(
        handles=[ref, pi, Patch(facecolor=SHADE, label="Excluded (VDAS < 2 m/s)")],
        loc="upper center",
        bbox_to_anchor=(0.52, 0.995),
        frameon=False,
        ncol=3,
        fontsize=10.5,
        columnspacing=1.7,
    )
    return fig


def crossings(t, speed, windows):
    """First 10%, 50% and 90% of progress between two plateau means."""
    a, b, c, d = windows
    start, finish = [speed[(t >= lo) & (t < hi)].mean() for lo, hi in [(a, b), (c, d)]]
    progress = (speed - start) / (finish - start)
    points = []
    for fraction in (0.1, 0.5, 0.9):
        j = np.flatnonzero((t >= b) & (t < d) & (progress >= fraction))[0]
        time = np.interp(fraction, progress[j - 1 : j + 1], t[j - 1 : j + 1])
        points.append((time, start + fraction * (finish - start)))
    return points


def measure(ax, left, right, height, color, label):
    for x, w in [left, right]:
        ax.plot([x, x], [w, height], ":", color=color, lw=1.15)
        ax.scatter(
            x,
            w,
            marker="D" if color == PURPLE else "o",
            s=44,
            color=color,
            zorder=6,
            edgecolors="white",
            linewidth=0.8,
        )
    ax.annotate(
        "",
        xy=(left[0], height),
        xytext=(right[0], height),
        arrowprops=dict(arrowstyle="<->", color=color, lw=1.35, shrinkA=0, shrinkB=0),
    )
    ax.annotate(
        label,
        ((left[0] + right[0]) / 2, height),
        xytext=(0, 6),
        textcoords="offset points",
        ha="center",
        color=color,
        fontsize=10.5,
        zorder=9,
        bbox=dict(facecolor="white", edgecolor="none", pad=0.45),
    )


def dynamics(t, v, y):
    fig = plt.figure(figsize=(10, 10.3))
    grid = fig.add_gridspec(
        3, 2, left=0.078, right=0.98, bottom=0.06, top=0.93, hspace=0.5, wspace=0.17
    )
    axes = [
        fig.add_subplot(cell)
        for cell in (grid[0, 0], grid[0, 1], grid[1, :], grid[2, :])
    ]
    panels = [
        ("(a)  First upward step", (44, 51), (6.5, 9.25)),
        ("(b)  Second upward step", (59, 66), (7.8, 10.85)),
        ("(c)  Ramp-like deceleration", (76, 85), (0, 11.5)),
        ("(d)  Gust-like response", (85, 107), (0, 12.6)),
    ]
    for n, (ax, (title, xlim, ylim)) in enumerate(zip(axes, panels)):
        ax.set_title(title, loc="left", weight="bold", fontsize=13, pad=9)
        ax.set(
            xlim=xlim,
            ylim=ylim,
            xlabel="Elapsed time (s)",
            ylabel="Airspeed (m/s)" if n != 1 else "",
        )
        ax.xaxis.set_major_locator(MultipleLocator(2 if n == 3 else 1))
        ax.yaxis.set_major_locator(MultipleLocator(0.5 if n < 2 else 2))
        ax.grid(color="#e9edf1", linewidth=0.65)
        ax.set_axisbelow(True)
        ax.plot(
            t,
            y,
            "-",
            color=BLUE,
            lw=1.65,
            marker=".",
            ms=4,
            label="Raspberry Pi (aligned)",
        )
        ax.plot(
            t, v, "--", color=ORANGE, lw=1.65, marker=".", ms=4, label="VDAS reference"
        )
        if n >= 2:
            exclusions(ax, t, v, t[-1])
    # Plateau windows in seconds, followed by annotation heights in m/s.
    for ax, (windows, h1, h2) in zip(
        axes,
        [
            ((44, 47, 50, 54), 8.43, 8.88),
            ((59, 62, 66, 70), 9.97, 10.45),
            ((74, 77.5, 83, 85), 1, 9.9),
        ],
    ):
        p, q = crossings(t, y, windows), crossings(t, v, windows)
        dt = p[2][0] - p[0][0]
        lag = p[1][0] - q[1][0]
        title = "Rise (10–90%)" if p[2][1] > p[0][1] else "Fall (90–10%)"
        measure(ax, p[0], p[2], h1, BLUE, title + f"   {dt:.2f} s")
        measure(
            ax, p[1], q[1], h2, PURPLE, f"Lag (50%)   {lag:+.2f} s".replace("-", "−")
        )
    ax = axes[-1]
    for a, b in [(85, 94.5), (94.5, 107.1)]:
        for speed, col, off in [(y, BLUE, -1.95), (v, ORANGE, 2.0)]:
            j = np.argmax(np.where((t >= a) & (t < b), speed, -np.inf))
            ax.scatter(
                t[j], speed[j], s=35, color=col, edgecolor="white", lw=0.65, zorder=5
            )
            ax.annotate(
                f"{speed[j]:.2f} m/s",
                (t[j], speed[j]),
                (t[j] + off, 10.95),
                ha="center",
                color=col,
                arrowprops=dict(arrowstyle="-", color=col, lw=1),
            )
    handles = axes[0].get_legend_handles_labels()[0] + [
        Patch(facecolor=SHADE, label="Excluded from error metrics (VDAS < 2 m/s)")
    ]
    fig.legend(handles=handles, loc="upper center", frameon=False, ncol=3)
    return fig


def save(fig, out, name, dpi):
    path = out / (name + ".png")
    fig.savefig(path.with_suffix(".pdf"), dpi=dpi)
    fig.savefig(path, dpi=dpi)
    plt.close(fig)
    with Image.open(path) as image:
        digest = hashlib.sha256(image.convert("RGB").tobytes()).hexdigest()
        match = (image.size, digest) == EXPECTED[name]
    print(path, "pixel match" if match else "pixels differ from report")
    return match


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "figures")
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Fail if either PNG differs from the report.",
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    plt.rcdefaults()
    plt.rcParams.update(
        {
            "pdf.fonttype": 42,
            "font.size": 11,
            "axes.spines.top": False,
            "axes.spines.right": False,
        }
    )
    t, v = read("vdas", "value_raw_mps")
    s, y = read("student", "value_raw_mps")
    a, r, x = read("aligned", "ground_truth_mps", "student_mps")
    if not (np.array_equal(t, a) and np.array_equal(v, r)):
        raise ValueError("VDAS and aligned logs disagree")
    s -= t[0]
    t -= t[0]
    first = save(trajectory(t, v, s, y), args.output, "Group4_demo_trajectory", 350)
    second = save(dynamics(t, r, x), args.output, "Group4_step_ramp_gust_shaded", 320)
    if args.verify and not (first and second):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
