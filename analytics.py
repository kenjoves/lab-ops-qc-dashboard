"""Analysis logic for the lab operations dashboard. No Streamlit code lives here, so it can be tested.

Conventions: `events` is the stage_events table with wait_h, work_h, src_instrument and src_lot
added (see app.load). `samples` is the samples table. Dates are pandas Timestamps.
"""
from math import erf, sqrt

import numpy as np
import pandas as pd

BASELINE_DAYS = 56       # control limits and baselines come from the first 8 weeks of data
MIN_DAILY_N = 5          # fewest measurements a day needs to get a control chart point
PATTERN_RULES = ["rule_2_2s", "rule_10x"]   # sustained signals that raise an alert
RULE_TEXT = {"rule_1_3s": "one point beyond 3 SD",
             "rule_2_2s": "two points in a row beyond 2 SD",
             "rule_10x": "10 days in a row on one side of the mean"}


# --------------------------------------------------------------------------
# Control charts
# --------------------------------------------------------------------------
def daily_means(events, gate, instrument):
    e = events[(events.stage == gate) & (events.src_instrument == instrument)].copy()
    e["date"] = e.started_at.dt.normalize()
    d = e.groupby("date").value.agg(value="mean", n="size").reset_index()
    return d[d.n >= MIN_DAILY_N].reset_index(drop=True)  # a mean of 1 or 2 samples is too noisy to chart


def apply_rules(d, baseline_days=BASELINE_DAYS):
    """Add z-scores and Westgard-style rule flags to a frame with date and value columns."""
    if len(d) < 10:
        return d.assign(z=np.nan), np.nan, np.nan
    d = d.copy()
    base = d[d.date < d.date.min() + pd.Timedelta(days=baseline_days)].value
    mean, sd = base.mean(), base.std()
    d["z"] = (d.value - mean) / sd
    side = np.sign(d.z)
    beyond2 = d.z.abs() > 2
    d["rule_1_3s"] = d.z.abs() > 3
    d["rule_2_2s"] = beyond2 & beyond2.shift(1, fill_value=False) & (side == side.shift(1))
    run = side.groupby((side != side.shift()).cumsum()).cumcount() + 1
    d["rule_10x"] = (run >= 10) & (side != 0)
    d["flagged"] = d[list(RULE_TEXT)].any(axis=1)
    d["pattern"] = d[PATTERN_RULES].any(axis=1)
    return d, mean, sd


def control_series(events, gate, instrument):
    return apply_rules(daily_means(events, gate, instrument))


def instruments_for(events, gate):
    return sorted(events[events.stage == gate].src_instrument.dropna().unique())


# --------------------------------------------------------------------------
# Small statistics helpers
# --------------------------------------------------------------------------
def _p_two_sided(z):
    return 2 * 0.5 * (1 - erf(abs(z) / sqrt(2)))


def two_proportion_test(x1, n1, x2, n2):
    """Two-sided z-test for a difference in proportions. Returns (p1, p2, p_value)."""
    p1, p2 = x1 / n1, x2 / n2
    pool = (x1 + x2) / (n1 + n2)
    se = sqrt(pool * (1 - pool) * (1 / n1 + 1 / n2))
    if se == 0:
        return p1, p2, 1.0
    return p1, p2, _p_two_sided((p2 - p1) / se)


def mean_difference_test(a, b):
    """Welch-style test using a normal approximation, fine for samples of a few dozen or more."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    se = sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))
    if se == 0:
        return a.mean(), b.mean(), 1.0
    return a.mean(), b.mean(), _p_two_sided((b.mean() - a.mean()) / se)


def rag_status(value, target, direction, band=0.05):
    """On target, Watch (within `band` of the target), or Off target."""
    if pd.isna(value):
        return "No data"
    met = value >= target if direction == "min" else value <= target
    if met:
        return "On target"
    gap = abs(value - target) / abs(target) if target else abs(value - target)
    return "Watch" if gap <= band else "Off target"


# --------------------------------------------------------------------------
# Incidents: impact and detection delay
# --------------------------------------------------------------------------
def repeat_cost_hours(samples):
    """Median extra lab turnaround for a sample that needed one repeat."""
    done = samples[samples.final_status == "Complete"]
    m = done.groupby(done.repeated_gates.clip(upper=1)).tat_hours.median()
    return float(m.get(1, np.nan) - m.get(0, np.nan))


def _scoped(events, inc):
    e = events[events.stage == inc.impact_stage]
    if inc.scope_type == "instrument":
        e = e[e.src_instrument == inc.scope_value]
    elif inc.scope_type == "lot":
        e = e[e.src_lot == inc.scope_value]
    elif inc.scope_type == "team":
        e = e[e.team == inc.scope_value]
    return e


def incident_impact(inc, events, repeat_cost_h, asof, baseline_days=BASELINE_DAYS):
    """Estimated delay caused by one incident, in sample-hours.

    Wait incidents: extra queue hours above the baseline average for that step.
    Fail incidents: failures above the baseline fail rate, times the typical cost of a repeat.
    """
    start = pd.Timestamp(inc.start_date)
    end = pd.Timestamp(inc.end_date) if pd.notna(inc.end_date) else asof
    base_cut = events.started_at.min() + pd.Timedelta(days=baseline_days)
    stage_events = events[events.stage == inc.impact_stage]
    scoped = _scoped(events, inc)
    if inc.impact_kind == "wait":
        base = stage_events[(stage_events.queued_at < base_cut)]
        if inc.scope_type == "team":
            base = base[base.team == inc.scope_value]
        base_mean, base_sd = base.wait_h.mean(), base.wait_h.std()
        win = scoped[(scoped.queued_at >= start) & (scoped.queued_at < end + pd.Timedelta(days=1 + int(inc.tail_days)))]
        excess = float((win.wait_h - base_mean).sum())
        return {"Samples touched": len(win), "Extra events": int((win.wait_h > base_mean + 2 * base_sd).sum()),
                "Delay (sample-hours)": max(excess, 0.0), "Samples stopped": 0}
    base = stage_events[stage_events.started_at < base_cut]
    base_rate = (base.outcome == "fail").mean()
    win = scoped[(scoped.started_at >= start) & (scoped.started_at < end + pd.Timedelta(days=1))]
    fails = int((win.outcome == "fail").sum())
    excess = max(fails - base_rate * len(win), 0.0)
    return {"Samples touched": len(win), "Extra events": round(excess, 1),
            "Delay (sample-hours)": excess * repeat_cost_h,
            "Samples stopped": int(((win.outcome == "fail") & (win.attempt == 2)).sum())}


def first_signal(inc, events):
    """First date the data itself flagged a sustained problem for this incident."""
    lo = pd.Timestamp(inc.start_date) - pd.Timedelta(days=3)
    if inc.impact_kind == "fail":
        insts = [inc.scope_value] if inc.scope_type == "instrument" else instruments_for(events, inc.impact_stage)
        hits = []
        for i in insts:
            d, _, _ = control_series(events, inc.impact_stage, i)
            if "pattern" in d:
                hit = d[d.pattern & (d.date >= lo)]
                if len(hit):
                    hits.append(hit.date.min())
        return min(hits) if hits else pd.NaT
    e = _scoped(events, inc)
    if inc.impact_stage == "report_review":      # weekend arrivals wait for Monday by design
        e = e[e.queued_at.dt.dayofweek < 4]
    e = e.assign(date=e.queued_at.dt.normalize())
    d = e.groupby("date").wait_h.agg(value="mean", n="size").reset_index()
    d = d[d.n >= MIN_DAILY_N]
    d, _, _ = apply_rules(d)
    if "pattern" not in d:
        return pd.NaT
    hit = d[(d.z > 0) & d.pattern & (d.date >= lo)]
    return hit.date.min() if len(hit) else pd.NaT


def incident_table(incidents, events, samples, asof):
    rc = repeat_cost_hours(samples)
    rows = []
    for inc in incidents.itertuples():
        impact = incident_impact(inc, events, rc, asof)
        sig = first_signal(inc, events)
        detected = pd.Timestamp(inc.detected_on)
        rows.append({"Incident": inc.incident_id, "Title": inc.title, "Category": inc.category,
                     "Status": inc.status, "Started": pd.Timestamp(inc.start_date).date(),
                     "Ended": pd.Timestamp(inc.end_date).date() if pd.notna(inc.end_date) else None,
                     "First signal": sig.date() if pd.notna(sig) else None,
                     "Logged": detected.date(),
                     "Detection delay (days)": (detected - sig).days if pd.notna(sig) else np.nan,
                     **impact})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------
# Corrective actions
# --------------------------------------------------------------------------
def action_status(actions, asof):
    a = actions.copy()
    for col in ("opened_date", "due_date", "closed_date"):
        a[col] = pd.to_datetime(a[col])
    closed = a.closed_date.notna()
    a["is_closed"] = closed
    a["on_time"] = np.where(closed, a.closed_date <= a.due_date, np.nan)
    a["days_to_close"] = np.where(closed, (a.closed_date - a.opened_date).dt.days, np.nan)
    a["days_late"] = np.where(closed, (a.closed_date - a.due_date).dt.days.clip(lower=0),
                              (asof - a.due_date).dt.days.clip(lower=0))
    a["days_open"] = np.where(closed, np.nan, (asof - a.opened_date).dt.days)
    a["is_overdue"] = ~closed & (a.due_date < asof)
    a["state"] = np.select(
        [closed & (a.closed_date <= a.due_date), closed, a.is_overdue],
        ["Closed on time", "Closed late", "Overdue"], default=a.status)
    return a


def _metric_series(events, action):
    e = events[events.stage == action.kpi_stage]
    if action.kpi_scope_type == "instrument":
        e = e[e.src_instrument == action.kpi_scope_value]
    elif action.kpi_scope_type == "team":
        e = e[e.team == action.kpi_scope_value]
    if action.kpi_type == "fail_rate":
        return pd.DataFrame({"date": e.started_at.dt.normalize(), "x": (e.outcome == "fail").astype(float)})
    if action.kpi_type == "mean_value":
        return pd.DataFrame({"date": e.started_at.dt.normalize(), "x": e.value})
    return pd.DataFrame({"date": e.queued_at.dt.normalize(), "x": e.wait_h})  # mean_wait


def effectiveness(action, events, asof, window=28, min_n=30):
    """Compare the linked metric in the window before the action with the window after it."""
    if pd.isna(action.kpi_type):
        return {"Verdict": "No metric linked"}
    s = _metric_series(events, action)
    closed = pd.notna(action.closed_date)
    pivot = pd.Timestamp(action.closed_date if closed else action.opened_date)
    before = s[(s.date >= pivot - pd.Timedelta(days=window)) & (s.date < pivot)].x
    after = s[(s.date >= pivot) & (s.date < min(pivot + pd.Timedelta(days=window), asof + pd.Timedelta(days=1)))].x
    basis = "After closure" if closed else "Since opened (action still open)"
    if len(before) < min_n or len(after) < min_n:
        return {"Basis": basis, "Verdict": "Too early to judge"}
    if action.kpi_type == "fail_rate":
        b, a, p = two_proportion_test(before.sum(), len(before), after.sum(), len(after))
        lower_is_better = True
    else:
        b, a, p = mean_difference_test(before, after)
        lower_is_better = action.kpi_type == "mean_wait"
    if p < 0.05:
        better = (a < b) if lower_is_better else (a > b)
        verdict = "Improved" if better else "Worse"
    else:
        verdict = "No significant change"
    return {"Basis": basis, "Before": b, "After": a, "n before": len(before), "n after": len(after),
            "p-value": p, "Verdict": verdict}


def action_effectiveness_table(actions, events, asof):
    rows = []
    for a in actions.itertuples():
        if pd.isna(a.kpi_type):
            continue
        r = effectiveness(a, events, asof)
        rows.append({"Action": a.action_id, "Title": a.title, "Metric": f"{a.kpi_stage} {a.kpi_type}"
                     + (f" ({a.kpi_scope_value})" if pd.notna(a.kpi_scope_value) else ""), **r})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------
# Capacity and forecasting
# --------------------------------------------------------------------------
def capacity_weekly(reporting_daily, productive_hours, target_utilization):
    d = reporting_daily.copy()
    d["week"] = d.date.dt.to_period("W").dt.start_time
    g = (d.groupby(["team", "week"])
         .agg(days=("date", "size"), workload_h=("workload_hours_arrived", "sum"),
              capacity_h=("capacity_hours", "sum"), scheduled_fte=("scheduled_fte", "mean"),
              cases=("cases_arrived", "sum"), backlog_h=("backlog_hours", "last")).reset_index())
    g = g[g.days == 7].copy()     # drop partial weeks at the edges of the data
    g["utilization"] = g.workload_h / g.capacity_h.replace(0, np.nan)
    g["required_fte"] = g.workload_h / (5 * productive_hours * target_utilization)
    g["gap_fte"] = g.scheduled_fte - g.required_fte
    return g


def forecast_weekly(history, horizon=8, growth_pct_per_month=0.0, n_base=8):
    """Forecast weekly volume: recent average, optional monthly growth, and an 80% band from week-to-week spread.
    A deliberately simple method, suited to steady volume."""
    h = history.dropna().tail(n_base)
    level, sd = float(h.mean()), float(h.std(ddof=1)) if len(h) > 1 else 0.0
    growth = growth_pct_per_month / 100.0
    last = history.index[-1]
    rows = []
    for k in range(1, horizon + 1):
        f = level * (1 + growth) ** (k / 4.345)
        rows.append({"week": last + pd.Timedelta(weeks=k), "forecast": f,
                     "low": max(f - 1.28 * sd, 0.0), "high": f + 1.28 * sd})
    return pd.DataFrame(rows)


def required_fte(cases_per_week, minutes_per_case, productive_hours, target_utilization):
    return cases_per_week * minutes_per_case / 60 / (5 * productive_hours * target_utilization)


# --------------------------------------------------------------------------
# Weekly update text
# --------------------------------------------------------------------------
def weekly_update(week_label, rows, alerts, overdue, due_next, notes):
    """Plain-language stakeholder update built only from computed numbers."""
    off = [r for r in rows if r["status"] == "Off target"]
    watch = [r for r in rows if r["status"] == "Watch"]
    lines = [f"Weekly operations update: week of {week_label}", ""]
    lines.append(f"Headline: {len(off)} of {len(rows)} KPIs are off target and {len(watch)} are on watch.")
    lines += ["", "KPIs against target"]
    for r in rows:
        prev = f", last week {r['previous']}" if r.get("previous") else ""
        lines.append(f"- {r['label']}: {r['value']} (target {r['target']}{prev}). {r['status']}.")
    if notes:
        lines += ["", "What changed"] + [f"- {n}" for n in notes]
    lines += ["", "Risks and asks"]
    if alerts:
        lines += [f"- Control signal: {a}" for a in alerts]
    if overdue:
        lines += [f"- Overdue corrective action {o}" for o in overdue]
    if not alerts and not overdue:
        lines.append("- None this week.")
    if due_next:
        lines += ["", "Actions due in the next 7 days"] + [f"- {d}" for d in due_next]
    return "\n".join(lines)
