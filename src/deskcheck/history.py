# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
# License: LGPL-2.1-or-later, see the LICENSE file of the distribution.
"""The history of space in use, and the forecast of the day a disk or a plan is full.

Each run records one measurement per filesystem and per cloud plan, at most one every ten
minutes. The forecast fits a straight line by least squares to the measurements of the last
days (seven by default): with ``x_i`` the time of measurement ``i`` in days and ``y_i`` the bytes
in use, the slope is

    b = Σ (x_i − x̄)(y_i − ȳ) / Σ (x_i − x̄)²,

the centred form of (k Σ x_i y_i − Σ x_i Σ y_i) / (k Σ x_i² − (Σ x_i)²), which keeps its accuracy
whatever the size of the numbers. When the line rises, the days left are the free space divided
by the slope. Working on the bytes in use rather than on the percentage keeps the forecast
right when a disk is enlarged. A second test on the last 24 hours catches a sudden burst that
the week's line would smooth away.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from deskcheck.model import Level
from deskcheck.state import State

HISTORY = "history.jsonl"
LOCK = "history.lock"
MIN_INTERVAL = 600
DAY = 86400.0


@dataclass
class Sample:
    t: float
    used: float
    avail: float
    size: float


@dataclass
class Trend:
    state: str
    samples: int = 0
    span_hours: float = 0.0
    slope: float | None = None
    grown: float | None = None
    pace: float | None = None
    days_to_full: float | None = None


def fit(samples: list[Sample], window_days: float, min_span_hours: float, min_growth: float) -> Trend:
    """The trend of one series of measurements, taken over the window ending at the newest."""
    if not samples:
        return Trend("none")
    samples = sorted(samples, key=lambda s: s.t)
    newest = samples[-1]
    window = [s for s in samples if s.t >= newest.t - window_days * DAY]
    k = len(window)
    span_hours = (window[-1].t - window[0].t) / 3600.0
    if k < 3 or span_hours < min_span_hours:
        return Trend("collecting", samples=k, span_hours=span_hours)
    xs = [(s.t - window[0].t) / DAY for s in window]
    ys = [s.used for s in window]
    mean_x = sum(xs) / k
    mean_y = sum(ys) / k
    sxx = sum((x - mean_x) ** 2 for x in xs)
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    slope = sxy / sxx if sxx > 0 else 0.0
    grown = ys[-1] - ys[0]
    trend = Trend("steady", samples=k, span_hours=span_hours, slope=slope, grown=grown)
    if slope > 0 and grown >= min_growth:
        trend.state = "growing"
        trend.days_to_full = newest.avail / slope if slope > 0 else None
    elif slope < 0 and -grown >= min_growth:
        trend.state = "shrinking"
    best = None
    for s in window[:-1]:
        age = newest.t - s.t
        if 18 * 3600 <= age <= 36 * 3600:
            gap = abs(age - DAY)
            if best is None or gap < best[0]:
                best = (gap, s)
    if best is not None:
        old = best[1]
        trend.pace = (newest.used - old.used) / ((newest.t - old.t) / DAY)
    return trend


def fill_level(days: float | None, notice: float, warning: float, critical: float) -> Level:
    if days is None:
        return Level.OK
    if days < critical:
        return Level.CRITICAL
    if days < warning:
        return Level.WARNING
    if days < notice:
        return Level.NOTICE
    return Level.OK


class History:
    def __init__(self, state: State, keep_days: float = 90):
        self.state = state
        self.keep_days = keep_days
        self.series: dict[str, list[Sample]] = {}
        self.names: dict[str, str] = {}
        self.loaded = False

    def load(self) -> dict[str, list[Sample]]:
        self.series = {}
        for line in self.state.read_lines(HISTORY):
            try:
                row = json.loads(line)
                key = str(row["k"])
                sample = Sample(float(row["t"]), float(row["u"]), float(row["a"]), float(row["s"]))
            except (ValueError, KeyError, TypeError):
                continue
            self.series.setdefault(key, []).append(sample)
            if row.get("n"):
                self.names[key] = str(row["n"])
        self.loaded = True
        return self.series

    def record(self, entries: list[tuple[str, str, float, float, float]], now: float) -> list[str]:
        """Add one measurement per (key, name, size, used, available); returns the keys added."""
        added: list[str] = []
        with self.state.lock(LOCK, wait=5) as got:
            if not got:
                if not self.loaded:
                    self.load()
                return added
            self.load()
            lines = []
            for key, name, size, used, avail in entries:
                series = self.series.setdefault(key, [])
                if series and now - max(s.t for s in series) < MIN_INTERVAL:
                    continue
                series.append(Sample(now, used, avail, size))
                self.names[key] = name
                lines.append(json.dumps({"t": round(now), "k": key, "n": name, "s": int(size),
                                         "u": int(used), "a": int(avail)}))
                added.append(key)
            self.state.append_lines(HISTORY, lines)
            oldest = min((s.t for series in self.series.values() for s in series), default=now)
            if now - oldest > (self.keep_days + 1) * DAY:
                self._prune(now)
        return added

    def _prune(self, now: float) -> None:
        limit = now - self.keep_days * DAY
        lines = []
        for key, series in self.series.items():
            kept = [s for s in series if s.t >= limit]
            self.series[key] = kept
            for s in kept:
                lines.append((s.t, json.dumps({"t": round(s.t), "k": key, "n": self.names.get(key, ""),
                                                "s": int(s.size), "u": int(s.used), "a": int(s.avail)})))
        lines.sort()
        self.state.write_bytes(HISTORY, "".join(line + "\n" for _t, line in lines).encode())
