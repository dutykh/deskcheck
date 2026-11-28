# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The figure of the README: how deskcheck forecasts the day a disk is full.

A disk of 500 GiB is simulated, filling by 3 GiB a day with day-to-day noise, measured at the
irregular times of a person who runs deskcheck each morning and now and then in the afternoon.
The forecast is computed by deskcheck's own code (deskcheck.history.fit) and drawn with the
house style. Run from the root of the repository:

    uv run --group figure python docs/forecast_figure.py
"""

import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "docs"))

import house_style as hs  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

from deskcheck.history import DAY, Sample, fit  # noqa: E402

GIB = 2.0**30
SIZE = 500 * GIB
NOW = 1_795_800_000.0  # any moment will do: the fit works on times relative to the first sample


def simulated() -> list[Sample]:
    rng = random.Random(20261128)
    samples = []
    for day in range(-8, 1):
        hours = [8.5 + rng.gauss(0, 0.6)]
        if rng.random() < 0.45:
            hours.append(15.0 + rng.gauss(0, 1.5))
        for hour in hours:
            t = NOW + (day + (hour - 9.0) / 24.0) * DAY
            if t > NOW:
                continue
            used = 438 * GIB + 3.0 * GIB * (t - NOW) / DAY + rng.gauss(0, 0.9) * GIB
            samples.append(Sample(t, used, SIZE - used, SIZE))
    samples.append(Sample(NOW, 438 * GIB, SIZE - 438 * GIB, SIZE))
    return sorted(samples, key=lambda s: s.t)


def main() -> None:
    samples = simulated()
    trend = fit(samples, window_days=7, min_span_hours=36, min_growth=GIB)
    window = [s for s in samples if s.t >= NOW - 7 * DAY]
    older = [s for s in samples if s.t < NOW - 7 * DAY]
    newest = samples[-1]
    xs = [(s.t - window[0].t) / DAY for s in window]
    mean_x = sum(xs) / len(xs)
    mean_y = sum(s.used for s in window) / len(window)
    intercept = mean_y - trend.slope * mean_x  # the fitted line, in days from the first sample in the window

    def line(t: float) -> float:
        return (intercept + trend.slope * (t - window[0].t) / DAY) / GIB

    full_day = trend.days_to_full
    hs.configure()
    fig, ax = plt.subplots(figsize=(hs.WIDTH, 2.7), layout="constrained")
    ax.axhline(SIZE / GIB, color=hs.SLATE, linewidth=0.8)
    ax.text(-7.6, SIZE / GIB + 1.2, "size of the disk", color=hs.SLATE, fontsize=7.5, va="bottom")
    start, end = (window[0].t - NOW) / DAY, full_day
    ax.plot([start, 0.0], [line(window[0].t), line(NOW)], color=hs.NAVY, linewidth=1.3,
            label="least-squares line over the last 7 days")
    ax.plot([0.0, end], [line(NOW), line(NOW + end * DAY)], color=hs.NAVY, linewidth=1.3, linestyle=(0, (5, 2)),
            label="the same line, carried forward")
    ax.plot([(s.t - NOW) / DAY for s in window], [s.used / GIB for s in window], linestyle="none",
            **{k: v for k, v in hs.series(0).items() if k != "linestyle"}, markersize=4.2,
            label="measurements, one per run")
    ax.plot([(s.t - NOW) / DAY for s in older], [s.used / GIB for s in older], linestyle="none",
            marker="o", markerfacecolor="white", markeredgecolor=hs.MIST, color=hs.MIST, markersize=4.2,
            label="older measurements, left out")
    day_old = min((s for s in window if 18 * 3600 <= NOW - s.t <= 36 * 3600), key=lambda s: abs(NOW - s.t - DAY))
    ax.plot([(day_old.t - NOW) / DAY, 0.0], [day_old.used / GIB, newest.used / GIB], color=hs.WINE,
            linewidth=2.4, linestyle=(0, (1.6, 1.6)), zorder=4, label="pace of the last 24 hours")
    ax.annotate("", xy=(0.0, SIZE / GIB), xytext=(0.0, newest.used / GIB),
                arrowprops={"arrowstyle": "<->", "color": hs.TEAL, "linewidth": 0.9, "shrinkA": 0, "shrinkB": 0})
    ax.text(0.45, (SIZE / GIB + newest.used / GIB) / 2, "free space $F$", color=hs.TEAL, fontsize=7.5,
            va="center")
    ax.plot([end], [SIZE / GIB], marker="D", markersize=4.5, color=hs.OCHRE, markerfacecolor="white",
            markeredgecolor=hs.OCHRE, linestyle="none")
    ax.annotate(f"full in about {round(full_day)} days:\n$T = F/b$, $b$ the slope",
                xy=(end, SIZE / GIB), xytext=(end - 7.4, 470), fontsize=7.5, color=hs.INK,
                arrowprops={"arrowstyle": "-", "color": hs.SLATE, "linewidth": 0.6})
    ax.set_xlim(-8.6, end + 2.5)
    ax.set_ylim(408, 512)
    ax.set_xlabel("time $t$ (days; 0 is now)")
    ax.set_ylabel("space in use $y$ (GiB)")
    hs.legend_outside(ax, "right")
    # The style checks and writes a PDF; GitHub shows SVG, so the checked PDF is converted.
    with tempfile.TemporaryDirectory() as folder:
        pdf = hs.save(fig, Path(folder) / "forecast.pdf")
        subprocess.run(["pdftocairo", "-svg", str(pdf), str(ROOT / "docs" / "forecast.svg")], check=True)
    print(f"slope {trend.slope / GIB:.2f} GiB a day, pace {trend.pace / GIB:.2f} GiB a day, "
          f"full in {full_day:.1f} days, {len(window)} measurements in the window")


if __name__ == "__main__":
    main()
