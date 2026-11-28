# Author: Dr. Denys Dutykh (Mathematics Department, Khalifa University of Science and Technology,
#         Abu Dhabi, UAE)
"""The least-squares forecast against cases whose answer is known exactly."""

import pytest

from deskcheck.history import DAY, History, Sample, fill_level, fit
from deskcheck.model import Level
from deskcheck.state import State

GIB = 2.0**30
T0 = 1_795_786_194.0  # times of the order of today's, to test the accuracy of the fit


def series(days, used_of_day, free=100 * GIB):
    return [Sample(T0 + d * DAY, used_of_day(d), free - (used_of_day(d) - used_of_day(days[0])), 1e13)
            for d in days]


def test_a_disk_filling_exactly_one_gib_a_day_gives_that_slope_and_free_over_slope_days():
    samples = series([0, 0.5, 1, 1.5, 2, 3], lambda d: 500 * GIB + d * GIB)
    trend = fit(samples, window_days=7, min_span_hours=36, min_growth=GIB)
    assert trend.state == "growing"
    assert trend.slope == pytest.approx(GIB, rel=1e-9)
    newest = samples[-1]
    assert trend.days_to_full == pytest.approx(newest.avail / GIB, rel=1e-9)


def test_the_forecast_waits_for_three_measurements_over_thirty_six_hours():
    assert fit(series([0, 1], lambda d: d * GIB), 7, 36, GIB).state == "collecting"
    assert fit(series([0, 0.5, 1], lambda d: d * GIB), 7, 36, GIB).state == "collecting"
    assert fit(series([0, 1, 1.6], lambda d: d * GIB), 7, 36, GIB).state == "growing"
    assert fit([], 7, 36, GIB).state == "none"


def test_measurements_older_than_the_window_are_ignored():
    # Fast growth long ago, flat for the last week: the line of the window is flat.
    old = series([-30, -29, -28], lambda d: (d + 30) * 10 * GIB)
    recent = [Sample(T0 + d * DAY, 30 * GIB, 50 * GIB, 1e13) for d in (0, 1, 2, 3)]
    trend = fit(old + recent, 7, 36, GIB)
    assert trend.state == "steady"
    assert trend.slope == pytest.approx(0.0, abs=1e-3)


def test_a_disk_that_shrinks_is_said_to_shrink():
    trend = fit(series([0, 1, 2, 3], lambda d: 500 * GIB - 2 * d * GIB), 7, 36, GIB)
    assert trend.state == "shrinking"
    assert trend.slope == pytest.approx(-2 * GIB)


def test_growth_below_the_minimum_counts_as_steady():
    trend = fit(series([0, 1, 2, 3], lambda d: 500 * GIB + d * 100e6), 7, 36, GIB)
    assert trend.state == "steady"


def test_the_pace_of_the_last_day_uses_a_measurement_between_18_and_36_hours_old():
    days = [0, 1, 2, 2.5, 3]
    samples = series(days, lambda d: 500 * GIB + (40 * GIB if d >= 2.5 else 0))
    trend = fit(samples, 7, 36, GIB)
    assert trend.pace == pytest.approx(40 * GIB, rel=1e-9)  # from the measurement of day 2
    far = series([0, 1, 1.25, 2.75], lambda d: 0.0)  # ages 66, 36 and 17.9 hours... only 36 h qualifies
    assert fit(far, 7, 36, GIB).pace is not None
    none = series([0, 0.2, 0.3, 2.3], lambda d: 0.0)  # ages 55, 50 and 48 hours: none qualifies
    assert fit(none, 7, 36, GIB).pace is None


def test_days_left_give_the_levels_of_the_settings():
    assert fill_level(2.0, 30, 14, 3) == Level.CRITICAL
    assert fill_level(10.0, 30, 14, 3) == Level.WARNING
    assert fill_level(20.0, 30, 14, 3) == Level.NOTICE
    assert fill_level(40.0, 30, 14, 3) == Level.OK
    assert fill_level(None, 30, 14, 3) == Level.OK


def test_measurements_are_kept_at_most_one_every_ten_minutes_and_old_ones_are_pruned(tmp_path):
    state = State(tmp_path)
    state.ensure()
    history = History(state, keep_days=10)
    assert history.record([("disk:a", "/", 100, 10, 90)], T0) == ["disk:a"]
    assert history.record([("disk:a", "/", 100, 11, 89)], T0 + 300) == []
    assert history.record([("disk:a", "/", 100, 12, 88)], T0 + 700) == ["disk:a"]
    history.record([("disk:a", "/", 100, 13, 87)], T0 + 12 * DAY)
    reloaded = History(state, keep_days=10).load()
    assert [s.used for s in reloaded["disk:a"]] == [13]
