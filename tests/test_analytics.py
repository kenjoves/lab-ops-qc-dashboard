"""Tests for analytics.py. Run with:  pytest -q"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import analytics as an  # noqa: E402


def make_daily(values, start="2026-05-04"):
    return pd.DataFrame({"date": pd.date_range(start, periods=len(values)), "value": values})


def test_two_proportion_test_detects_clear_difference():
    p1, p2, p = an.two_proportion_test(170, 1000, 15, 1000)
    assert p1 == pytest.approx(0.17) and p2 == pytest.approx(0.015)
    assert p < 0.001


def test_two_proportion_test_same_rates_is_not_significant():
    *_, p = an.two_proportion_test(50, 1000, 52, 1000)
    assert p > 0.5


def test_mean_difference_test():
    rng = np.random.default_rng(0)
    a, b = rng.normal(90, 1, 200), rng.normal(87, 1, 200)
    _, _, p = an.mean_difference_test(a, b)
    assert p < 0.001


@pytest.mark.parametrize("value,target,direction,expected", [
    (96, 95, "min", "On target"), (93, 95, "min", "Watch"), (80, 95, "min", "Off target"),
    (0.8, 1.0, "max", "On target"), (1.03, 1.0, "max", "Watch"), (2.0, 1.0, "max", "Off target"),
    (np.nan, 95, "min", "No data"),
])
def test_rag_status(value, target, direction, expected):
    assert an.rag_status(value, target, direction) == expected


def test_control_rules_flag_a_sustained_shift_but_not_noise():
    rng = np.random.default_rng(1)
    stable = rng.normal(92, 0.3, 60)
    shifted = rng.normal(90, 0.3, 20)
    d, mean, sd = an.apply_rules(make_daily(np.concatenate([stable, shifted])))
    assert d.pattern.iloc[60:].any()
    assert not d.pattern.iloc[:56].any() or d.pattern.iloc[:56].sum() <= 2
    assert mean == pytest.approx(92, abs=0.3)


def test_control_rules_need_enough_data():
    d, mean, sd = an.apply_rules(make_daily([1.0] * 5))
    assert np.isnan(sd)


def test_single_outlier_is_flagged_but_not_a_pattern():
    values = np.random.default_rng(2).normal(92, 0.3, 80)
    values[70] = 85
    d, *_ = an.apply_rules(make_daily(values))
    assert d.rule_1_3s.iloc[70]
    assert not d.pattern.iloc[70]


def test_action_status_overdue_and_on_time():
    actions = pd.DataFrame({
        "action_id": ["a", "b", "c", "d"],
        "opened_date": ["2026-10-01"] * 4,
        "due_date": ["2026-10-10", "2026-10-10", "2026-10-10", "2026-12-01"],
        "closed_date": ["2026-10-09", "2026-10-15", None, None],
        "status": ["Closed", "Closed", "Open", "In progress"],
    })
    a = an.action_status(actions, pd.Timestamp("2026-11-01")).set_index("action_id")
    assert a.state["a"] == "Closed on time"
    assert a.state["b"] == "Closed late" and a.days_late["b"] == 5
    assert a.state["c"] == "Overdue" and a.days_late["c"] == 22
    assert a.state["d"] == "In progress"
    assert a.on_time[["a", "b"]].tolist() == [1.0, 0.0]


def test_required_fte():
    # 200 cases a week at 60 minutes is 200 hours; one reviewer gives 5 days x 6 h x 0.85 = 25.5 h
    assert an.required_fte(200, 60, 6.0, 0.85) == pytest.approx(200 / 25.5)


def test_forecast_growth_and_band():
    history = pd.Series([100, 110, 90, 105, 95, 100, 102, 98],
                        index=pd.date_range("2026-08-03", periods=8, freq="7D"))
    flat = an.forecast_weekly(history, horizon=4, growth_pct_per_month=0)
    grow = an.forecast_weekly(history, horizon=4, growth_pct_per_month=10)
    assert len(flat) == 4 and flat.forecast.nunique() == 1
    assert grow.forecast.is_monotonic_increasing and grow.forecast.iloc[-1] > flat.forecast.iloc[-1]
    assert (flat.low <= flat.forecast).all() and (flat.forecast <= flat.high).all()
    assert flat.week.iloc[0] == history.index[-1] + pd.Timedelta(weeks=1)


def test_capacity_weekly_drops_partial_weeks_and_flags_gap():
    days = pd.date_range("2026-08-03", periods=21)   # three full weeks starting Monday
    daily = pd.DataFrame({"date": days, "team": "T", "scheduled_fte": 5.0,
                          "capacity_hours": [30.0 if d.dayofweek < 5 else 0.0 for d in days],
                          "cases_arrived": 10, "workload_hours_arrived": 9.0, "backlog_hours": 1.0})
    w = an.capacity_weekly(daily, productive_hours=6.0, target_utilization=0.85)
    assert len(w) == 3
    assert w.utilization.iloc[0] == pytest.approx(63 / 150)
    assert w.required_fte.iloc[0] == pytest.approx(63 / (5 * 6 * 0.85))
    partial = an.capacity_weekly(daily.iloc[:-3], 6.0, 0.85)
    assert len(partial) == 2
