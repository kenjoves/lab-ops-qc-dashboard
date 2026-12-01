"""Lab operations and QC dashboard (Streamlit).

Run:   streamlit run app.py
Reads labops.db, built by generate_data.py. All data is synthetic.
Set LABOPS_DB to point at a database somewhere else.
"""
import os
import sqlite3
from pathlib import Path

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

import analytics as an
from analytics import PATTERN_RULES, RULE_TEXT

DB_PATH = Path(os.environ.get("LABOPS_DB", Path(__file__).parent / "labops.db"))

INK, BLUE, RED, AMBER, GREEN, GREY = "#1B2733", "#2F5D8A", "#C23B3B", "#D9A21B", "#3E8E6B", "#8A97A3"
STAGE_ORDER = ["extraction", "extraction_check", "normalization", "library_prep", "library_check", "hybridization",
               "capture_pcr", "capture_check", "pooling", "sequencing", "run_check", "report_review"]
STAGE_LABEL = {"extraction": "Extraction", "extraction_check": "Extraction check",
               "normalization": "Normalization", "library_prep": "Library prep",
               "library_check": "Library check", "hybridization": "Hybridization",
               "capture_pcr": "Capture and PCR", "capture_check": "Capture check",
               "pooling": "Pooling", "sequencing": "Sequencing",
               "run_check": "Run check", "report_review": "Report review and sign-out"}
STAGE_LABELS_ORDERED = [STAGE_LABEL[s] for s in STAGE_ORDER]
GATE_NAME = {g: STAGE_LABEL[g] for g in ("extraction_check", "library_check", "capture_check", "run_check")}
GATES = {  # gate -> measure label, unit, step it checks
    "extraction_check": ("DNA yield", "ng", "extraction"),
    "library_check": ("Library concentration", "nM", "library_prep"),
    "capture_check": ("Post-capture concentration", "nM", "capture_pcr"),
    "run_check": ("Q30 base quality", "%", "sequencing"),
}
ALERT_WINDOW_DAYS = 14
STATUS_COLORS = {"On target": ("#E3F1EA", "#1F5E43"), "Watch": ("#FBF1D6", "#7A5A00"),
                 "Off target": ("#F6DEDE", "#8E2525"), "No data": ("#EDF1F5", "#5A6772"),
                 "Overdue": ("#F6DEDE", "#8E2525"), "Closed late": ("#FBF1D6", "#7A5A00"),
                 "Closed on time": ("#E3F1EA", "#1F5E43")}

st.set_page_config(page_title="Lab operations and QC", layout="wide")

# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
if not DB_PATH.exists():
    st.error(f"Database not found at `{DB_PATH}`.")
    st.write("Run `python generate_data.py` to create it, then reload this page.")
    st.stop()


def to_dt(frame, cols):
    for c in cols:
        frame[c] = pd.to_datetime(frame[c], format="ISO8601")
    return frame


@st.cache_data(show_spinner=False)
def load(mtime):
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        samples = to_dt(pd.read_sql("SELECT * FROM samples", con), ["received_at", "completed_at", "report_signed_at"])
        events = to_dt(pd.read_sql("SELECT * FROM stage_events", con), ["queued_at", "started_at", "completed_at"])
        rep = to_dt(pd.read_sql("SELECT * FROM reporting_daily", con), ["date"])
        incidents = pd.read_sql("SELECT * FROM incidents", con)
        actions = pd.read_sql("SELECT * FROM actions", con)
        targets = pd.read_sql("SELECT * FROM kpi_targets", con)
        assume = pd.read_sql("SELECT * FROM assumptions", con)
    finally:
        con.close()
    events["wait_h"] = (events.started_at - events.queued_at).dt.total_seconds() / 3600
    events["work_h"] = (events.completed_at - events.started_at).dt.total_seconds() / 3600
    # A QC gate checks the step before it, so a gate result belongs to that step's
    # instrument and reagent lot. Join each gate row to the event it checked.
    checked = events[["event_id", "instrument_id", "lot_id"]].rename(
        columns={"event_id": "checks_event_id", "instrument_id": "src_instrument", "lot_id": "src_lot"})
    events["checks_event_id"] = events.checks_event_id.astype("float64")
    checked["checks_event_id"] = checked.checks_event_id.astype("float64")
    events = events.merge(checked, on="checks_event_id", how="left")
    events["src_instrument"] = events.src_instrument.fillna(events.instrument_id)
    events["src_lot"] = events.src_lot.fillna(events.lot_id)
    for col in ("start_date", "end_date", "detected_on"):
        incidents[col] = pd.to_datetime(incidents[col])
    return samples, events, rep, incidents, actions, targets, dict(zip(assume.key, assume.value))


MTIME = DB_PATH.stat().st_mtime
samples_all, events_all, rep_all, incidents, actions_raw, targets, A = load(MTIME)
AS_OF = events_all.completed_at.max().normalize()
TARGET_BY_KPI = targets.set_index("kpi")


def week_start(s):
    return s.dt.to_period("W").dt.start_time


def style_status(frame, columns):
    def paint(v):
        bg, fg = STATUS_COLORS.get(v, (None, None))
        return f"background-color: {bg}; color: {fg}" if bg else ""
    styler = frame.style
    apply_cells = styler.map if hasattr(styler, "map") else styler.applymap   # pandas 2.1+ renamed applymap
    return apply_cells(paint, subset=columns)


# --------------------------------------------------------------------------
# Cached analysis
# --------------------------------------------------------------------------
@st.cache_data(show_spinner=False)
def all_alerts(mtime):
    series = []
    for gate, (label, unit, _) in GATES.items():
        for inst in an.instruments_for(events_all, gate):
            d, mean, sd = an.control_series(events_all, gate, inst)
            if "flagged" in d:
                series.append((gate, inst, label, unit, d, mean))
    latest = max(d.date.max() for *_, d, _ in series)
    rows = []
    for gate, inst, label, unit, d, mean in series:
        recent = d[(d.date > latest - pd.Timedelta(days=ALERT_WINDOW_DAYS)) & d.pattern]
        if recent.empty:
            continue
        rules = "; ".join(RULE_TEXT[k] for k in PATTERN_RULES if recent[k].any())
        # find when this episode began: walk back until there is a gap of more than a week
        dates = list(d[d.pattern & (d.date <= recent.date.max())].date)
        i = len(dates) - 1
        while i > 0 and (dates[i] - dates[i - 1]).days <= 7:
            i -= 1
        rows.append({"Gate": GATE_NAME[gate], "Instrument": inst, "Measure": label,
                     "Rules tripped": rules,
                     "Episode began": dates[i].date(),
                     "Last flagged": recent.date.max().date(),
                     "Latest daily mean": f"{d.value.iloc[-1]:.1f} {unit}",
                     "Baseline mean": f"{mean:.1f} {unit}"})
    return pd.DataFrame(rows)


@st.cache_data(show_spinner=False)
def incident_results(mtime):
    return an.incident_table(incidents, events_all, samples_all, AS_OF)


@st.cache_data(show_spinner=False)
def effectiveness_results(mtime):
    return an.action_effectiveness_table(actions_raw, events_all, AS_OF)


alerts = all_alerts(MTIME)
inc_tbl = incident_results(MTIME)
act_state = an.action_status(actions_raw, AS_OF)

# --------------------------------------------------------------------------
# KPI calculation (used by the scorecard and the weekly update)
# --------------------------------------------------------------------------
def compute_kpis(samp, rep, lab_target_h):
    done = samp[samp.final_status == "Complete"]
    weekdays = rep[rep.date.dt.dayofweek < 5]
    closed = act_state[act_state.is_closed]
    capacity = rep.capacity_hours.sum()
    return {
        "lab_within_target_pct": 100 * (done.tat_hours <= lab_target_h).mean() if len(done) else np.nan,
        "report_within_target_pct": 100 * (done.report_tat_hours <= A["report_tat_target_h"]).mean() if len(done) else np.nan,
        "total_within_target_pct": 100 * (done.total_tat_hours <= A["total_tat_target_h"]).mean() if len(done) else np.nan,
        "right_first_time_pct": 100 * (samp.repeated_gates == 0).mean() if len(samp) else np.nan,
        "failed_qc_pct": 100 * (samp.final_status == "Failed QC").mean() if len(samp) else np.nan,
        "report_backlog_hours": weekdays.groupby("date").backlog_hours.sum().mean() if len(weekdays) else np.nan,
        "reporting_utilization_pct": 100 * rep.workload_hours_arrived.sum() / capacity if capacity else np.nan,
        "action_on_time_pct": 100 * closed.on_time.mean() if len(closed) else np.nan,
        "detection_delay_days": inc_tbl["Detection delay (days)"].median(),
    }


def fmt_value(kpi, v):
    if pd.isna(v):
        return "n/a"
    unit = TARGET_BY_KPI.loc[kpi, "unit"]
    return f"{v:.1f}%" if unit == "%" else f"{v:.0f} {unit}"


def fmt_target(kpi):
    t = TARGET_BY_KPI.loc[kpi]
    word = "at least" if t.direction == "min" else "at most"
    return f"{word} {t.target:g}{'%' if t.unit == '%' else ' ' + t.unit}"


def kpi_frame(values):
    rows = []
    for kpi, v in values.items():
        t = TARGET_BY_KPI.loc[kpi]
        rows.append({"kpi": kpi, "KPI": t.label, "Value": fmt_value(kpi, v), "Target": fmt_target(kpi),
                     "Status": an.rag_status(v, t.target, t.direction), "Owner": t.owner, "raw": v})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------
# Sidebar filters
# --------------------------------------------------------------------------
with st.sidebar:
    st.header("Filters")
    lo, hi = samples_all.received_at.min().date(), samples_all.received_at.max().date()
    date_range = st.date_input("Received between", (lo, hi), min_value=lo, max_value=hi)
    assay = st.multiselect("Assay", sorted(samples_all.assay.unique()), placeholder="All assays")
    specimen = st.multiselect("Specimen type", sorted(samples_all.specimen_type.unique()),
                              placeholder="All specimen types")
    priority = st.multiselect("Priority", sorted(samples_all.priority.unique()),
                              placeholder="All priorities")
    target_h = st.number_input("Lab turnaround target (hours)", 24, 600, int(A["lab_tat_target_h"]), step=12,
                               help="Receipt to passing the run check.")
    st.caption("Filters apply to the Scorecard table, Turnaround, Workflow, and QC tabs. Control charts, Incidents, "
               "Actions, Capacity, and the weekly update use all data.")
    st.caption("Synthetic data. No real patient, employer, or lab information.")

if isinstance(date_range, tuple) and len(date_range) == 2:
    start, end = pd.Timestamp(date_range[0]), pd.Timestamp(date_range[1]) + pd.Timedelta(days=1)
else:
    start, end = pd.Timestamp(lo), pd.Timestamp(hi) + pd.Timedelta(days=1)

samples = samples_all[(samples_all.received_at >= start) & (samples_all.received_at < end)]
if assay:
    samples = samples[samples.assay.isin(assay)]
if specimen:
    samples = samples[samples.specimen_type.isin(specimen)]
if priority:
    samples = samples[samples.priority.isin(priority)]
events = events_all[events_all.sample_id.isin(samples.sample_id)].merge(
    samples[["sample_id", "specimen_type", "assay", "priority"]], on="sample_id")

if samples.empty:
    st.title("Lab operations and QC")
    st.info("No samples match these filters. Widen the date range or clear a filter.")
    st.stop()

samples = samples.assign(week=week_start(samples.received_at))
done = samples[samples.final_status == "Complete"]

# --------------------------------------------------------------------------
# Header, alerts, key numbers
# --------------------------------------------------------------------------
st.title("Lab operations and QC")
st.caption("Hybrid-capture NGS workflow: 11 lab steps with four QC gates, then report review and sign-out. "
           f"Showing {len(samples):,} samples received "
           f"{start:%d %b %Y} to {(end - pd.Timedelta(days=1)):%d %b %Y}. Data runs to {AS_OF:%d %b %Y}.")

if alerts.empty:
    st.success("No sustained control signals in the last 14 days of data.")
else:
    st.error(f"{len(alerts)} instrument measure(s) show a sustained control signal in the last "
             f"{ALERT_WINDOW_DAYS} days of data. Open the Control charts tab to investigate.")
    st.dataframe(alerts, hide_index=True)
    st.caption("Alerts need a pattern: two days in a row beyond 2 SD, or 10 days on one side of the mean. "
               "A single point beyond 3 SD shows on the charts but does not raise an alert, which keeps one-off "
               "outliers from causing alert fatigue.")

k1, k2, k3, k4, k5, k6 = st.columns(6)
k1.metric("Samples received", f"{len(samples):,}")
k2.metric("Median lab turnaround", f"{done.tat_hours.median():.0f} h",
          help="Received to passing the run check, for samples that completed.")
k3.metric(f"Lab done within {target_h} h", f"{(done.tat_hours <= target_h).mean():.0%}")
k4.metric("Median report turnaround", f"{done.report_tat_hours.median():.0f} h",
          help="Passing run check to report sign-out.")
k5.metric("Right first time", f"{(samples.repeated_gates == 0).mean():.1%}",
          help="Share of samples that passed every QC gate without repeating a step.")
k6.metric("Failed QC", f"{(samples.final_status == 'Failed QC').mean():.1%}",
          help="Samples that failed a gate twice and were stopped.")

(tab_score, tab_tat, tab_flow, tab_qc, tab_ctrl, tab_inc, tab_act, tab_cap, tab_data) = st.tabs(
    ["Scorecard", "Turnaround", "Workflow and repeats", "QC failures", "Control charts",
     "Incidents", "Actions", "Capacity", "Data and method"])

# --------------------------------------------------------------------------
# Scorecard and weekly update
# --------------------------------------------------------------------------
with tab_score:
    sel_rep = rep_all[(rep_all.date >= start) & (rep_all.date < end)]
    values = compute_kpis(samples, sel_rep, target_h)
    score = kpi_frame(values)
    n_off, n_watch = (score.Status == "Off target").sum(), (score.Status == "Watch").sum()
    st.subheader("KPIs against target")
    st.write(f"{n_off} of {len(score)} KPIs are off target and {n_watch} are on watch for the selected period. "
             "Watch means within 5% of target.")
    st.dataframe(style_status(score[["KPI", "Value", "Target", "Status", "Owner"]], ["Status"]), hide_index=True)
    st.caption("Reporting KPIs use the selected date range. Action and detection KPIs cover all incidents and "
               "actions. Definitions are in docs/kpi_definitions.md.")

    st.subheader("Weekly trend")
    trend_kpis = {"Lab turnaround within target": "lab_within_target_pct",
                  "Report turnaround within target": "report_within_target_pct",
                  "Total turnaround within target": "total_within_target_pct",
                  "Right first time": "right_first_time_pct", "Failed QC": "failed_qc_pct"}
    pick = st.selectbox("KPI", list(trend_kpis), key="trend_pick")
    kpi_key = trend_kpis[pick]
    weekly_rows = []
    for wk, grp in samples.groupby("week"):
        if len(grp) >= 100:   # skip thin edge weeks
            weekly_rows.append({"week": wk, "value": compute_kpis(grp, sel_rep.iloc[0:0], target_h)[kpi_key]})
    wk_df = pd.DataFrame(weekly_rows, columns=["week", "value"])
    tgt = TARGET_BY_KPI.loc[kpi_key, "target"]
    line = (alt.Chart(wk_df).mark_line(point=True, color=BLUE)
            .encode(x=alt.X("week:T", title="Week received"),
                    y=alt.Y("value:Q", title=f"{pick} (%)", scale=alt.Scale(zero=False)),
                    tooltip=["week:T", alt.Tooltip("value:Q", format=".1f")]))
    rule = alt.Chart(pd.DataFrame({"y": [tgt]})).mark_rule(color=RED, strokeDash=[5, 4]).encode(y="y:Q")
    if wk_df.empty:
        st.info("The selected range has no full week of at least 100 samples to trend.")
    else:
        st.altair_chart((line + rule).properties(width="container", height=260))
        st.caption(f"Dashed line: target of {tgt:g}%.")

    st.subheader("Weekly update draft")
    weeks_all = samples_all.assign(week=week_start(samples_all.received_at)).groupby("week").size()
    weeks_ok = [w for w, n in weeks_all.items() if n >= 200]
    wk_pick = st.selectbox("Week", weeks_ok[::-1], index=0, key="update_week",
                           format_func=lambda w: f"{w:%d %b %Y}")
    prev_pick = weeks_ok[weeks_ok.index(wk_pick) - 1] if weeks_ok.index(wk_pick) > 0 else None

    def week_values(w):
        s = samples_all[week_start(samples_all.received_at) == w]
        r = rep_all[(rep_all.date >= w) & (rep_all.date < w + pd.Timedelta(days=7))]
        return compute_kpis(s, r, int(A["lab_tat_target_h"]))

    cur = week_values(wk_pick)
    prev = week_values(prev_pick) if prev_pick is not None else None
    cur_df = kpi_frame(cur)
    rows = []
    for r in cur_df.itertuples():
        rows.append({"label": r.KPI, "value": r.Value, "target": fmt_target(r.kpi), "status": r.Status,
                     "previous": fmt_value(r.kpi, prev[r.kpi]) if prev else None})

    notes = []
    wk_samples = samples_all[week_start(samples_all.received_at) == wk_pick]
    if prev_pick is not None:
        prev_samples = samples_all[week_start(samples_all.received_at) == prev_pick]
        m1, m0 = wk_samples.tat_hours.median(), prev_samples.tat_hours.median()
        if abs(m1 - m0) / m0 > 0.05:
            notes.append(f"Median lab turnaround was {m1:.0f} h, {'up' if m1 > m0 else 'down'} from {m0:.0f} h last week.")
        r1, r0 = wk_samples.report_tat_hours.median(), prev_samples.report_tat_hours.median()
        if abs(r1 - r0) / r0 > 0.15:
            notes.append(f"Median report turnaround was {r1:.0f} h, {'up' if r1 > r0 else 'down'} from {r0:.0f} h last week.")
        b1, b0 = cur["report_backlog_hours"], prev["report_backlog_hours"]
        if b0 and abs(b1 - b0) / b0 > 0.15:
            notes.append(f"Average reporting backlog was {b1:.0f} h of work, {'up' if b1 > b0 else 'down'} from {b0:.0f} h.")
    wk_events = events_all[(events_all.stage.isin(GATES)) & (week_start(events_all.started_at) == wk_pick)]
    worst = (wk_events.groupby("stage").outcome.agg(n="size", fails=lambda s: (s == "fail").sum())
             .assign(rate=lambda d: d.fails / d.n).sort_values("rate", ascending=False))
    if len(worst) and worst.rate.iloc[0] > 0.05:
        notes.append(f"Highest QC fail rate was {GATE_NAME[worst.index[0]].lower()} at {worst.rate.iloc[0]:.1%}.")

    alert_lines = [f"{a['Instrument']} {a['Measure']}, daily mean {a['Latest daily mean']} against a baseline of "
                   f"{a['Baseline mean']} ({a['Rules tripped']})" for _, a in alerts.iterrows()]
    overdue = act_state[act_state.is_overdue].sort_values("days_late", ascending=False)
    overdue_lines = [f"{o.action_id}, {o.title}, owner {o.owner}, {int(o.days_late)} days late"
                     for o in overdue.itertuples()]
    due_next = act_state[(~act_state.is_closed) & (act_state.due_date >= AS_OF)
                         & (act_state.due_date < AS_OF + pd.Timedelta(days=7))]
    due_lines = [f"{d.action_id}, {d.title}, owner {d.owner}, due {d.due_date:%d %b}" for d in due_next.itertuples()]
    draft = an.weekly_update(f"{wk_pick:%d %b %Y}", rows, alert_lines, overdue_lines, due_lines, notes)
    st.text_area("Draft", draft, height=420, key=f"draft_{wk_pick}")
    st.caption(f"Built only from the numbers above. Control signals and actions are as of {AS_OF:%d %b %Y}. "
               "Sample KPIs cover the chosen week of receipt.")
    st.download_button("Download update as text", draft, file_name=f"weekly_update_{wk_pick:%Y%m%d}.txt")

    def ai_rewrite(text):
        import anthropic
        client = anthropic.Anthropic()
        prompt = ("Rewrite this lab operations update as a short, clear note for lab and reporting leaders. "
                  "Use only the facts and numbers in the draft. Do not add numbers, causes, or recommendations "
                  "that are not in it.\n\n" + text)
        msg = client.messages.create(model=os.environ.get("LABOPS_MODEL", "claude-haiku-5-5"), max_tokens=800,
                                     messages=[{"role": "user", "content": prompt}])
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")

    if os.environ.get("ANTHROPIC_API_KEY"):
        if st.button("Rewrite with Claude"):
            try:
                st.markdown(ai_rewrite(draft))
                st.caption("AI rewrite of the draft above. Check every number against the draft before sending.")
            except Exception as exc:   # network, key, or model-name problems
                st.warning(f"The rewrite did not run: {exc}")
    else:
        st.caption("Optional: set ANTHROPIC_API_KEY to add an AI rewrite of this draft. Only the aggregate text above "
                   "is sent, never row-level data.")

# --------------------------------------------------------------------------
# Turnaround
# --------------------------------------------------------------------------
with tab_tat:
    weekly = done.groupby("week").tat_hours.agg(
        median="median", p90=lambda s: s.quantile(0.9), n="size").reset_index()
    long = weekly.melt("week", ["median", "p90"], var_name="measure", value_name="hours")
    long["measure"] = long.measure.map({"median": "Median", "p90": "90th percentile"})
    line = (alt.Chart(long).mark_line(point=True)
            .encode(x=alt.X("week:T", title="Week received"),
                    y=alt.Y("hours:Q", title="Lab turnaround (hours)", scale=alt.Scale(zero=False)),
                    color=alt.Color("measure:N", title=None, scale=alt.Scale(range=[BLUE, AMBER]),
                                    legend=alt.Legend(orient="top")),
                    tooltip=["week:T", "measure", alt.Tooltip("hours:Q", format=".0f")]))
    rule = (alt.Chart(pd.DataFrame({"y": [target_h]})).mark_rule(color=RED, strokeDash=[5, 4])
            .encode(y="y:Q"))
    st.subheader("Weekly lab turnaround")
    st.altair_chart((line + rule).properties(width="container", height=300))
    st.caption(f"Dashed line: {target_h} h target. Lab turnaround runs from receipt to passing the run check. "
               "Weeks are grouped by the day the sample was received.")

    st.subheader("Lab, reporting, and total turnaround")
    three = (done.groupby("week")[["tat_hours", "report_tat_hours", "total_tat_hours"]].median().reset_index()
             .melt("week", var_name="measure", value_name="hours"))
    three["measure"] = three.measure.map({"tat_hours": "Lab (receipt to run check)",
                                          "report_tat_hours": "Reporting (run check to sign-out)",
                                          "total_tat_hours": "Total (receipt to sign-out)"})
    st.altair_chart(
        alt.Chart(three).mark_line(point=True)
        .encode(x=alt.X("week:T", title="Week received"), y=alt.Y("hours:Q", title="Median hours"),
                color=alt.Color("measure:N", title=None, legend=alt.Legend(orient="top"),
                                scale=alt.Scale(range=[BLUE, AMBER, INK])),
                tooltip=["week:T", "measure", alt.Tooltip("hours:Q", format=".0f")])
        .properties(width="container", height=260))
    st.caption("Lab incidents lift the lab line. The reporting line rises only when reviewers cannot keep up.")

    st.subheader("Where the time goes")
    per = (events.groupby(["sample_id", "stage"])[["wait_h", "work_h"]].sum()
           .groupby("stage").mean().reset_index())
    per = per.melt("stage", ["wait_h", "work_h"], var_name="kind", value_name="hours")
    per["kind"] = per.kind.map({"wait_h": "Waiting in queue", "work_h": "Processing"})
    per["Step"] = per.stage.map(STAGE_LABEL)
    st.altair_chart(
        alt.Chart(per).mark_bar()
        .encode(y=alt.Y("Step:N", sort=STAGE_LABELS_ORDERED, title=None),
                x=alt.X("hours:Q", title="Average hours per sample", stack="zero"),
                color=alt.Color("kind:N", title=None, scale=alt.Scale(range=[AMBER, BLUE]),
                                legend=alt.Legend(orient="top")),
                tooltip=["Step", "kind", alt.Tooltip("hours:Q", format=".1f")])
        .properties(width="container", height=alt.Step(24)))
    st.caption("Includes time spent on repeat attempts. Hybridization and sequencing are long because "
               "they run for many hours, not because samples wait.")

    st.subheader("Queue wait by step and week")
    wk = events.assign(week=week_start(events.queued_at)).groupby(["week", "stage"]).wait_h.mean().reset_index()
    wk["Step"] = wk.stage.map(STAGE_LABEL)
    wk["Week"] = wk.week.dt.strftime("%d %b")
    week_order = list(wk.sort_values("week").Week.unique())
    st.altair_chart(
        alt.Chart(wk).mark_rect()
        .encode(x=alt.X("Week:O", sort=week_order, title="Week the sample joined the queue",
                        axis=alt.Axis(labelAngle=-90, labelOverlap="parity")),
                y=alt.Y("Step:N", sort=STAGE_LABELS_ORDERED, title=None),
                color=alt.Color("wait_h:Q", title="Average wait (h)",
                                scale=alt.Scale(range=["#EDF1F5", AMBER, RED])),
                tooltip=["Week", "Step", alt.Tooltip("wait_h:Q", format=".1f", title="Average wait (h)")])
        .properties(width="container", height=alt.Step(22)))
    st.caption("A dark patch in one row marks a bottleneck at that step in that week.")

    st.subheader("Turnaround by specimen type and priority")
    grp = (done.groupby(["specimen_type", "priority"])
           .agg(samples=("tat_hours", "size"), lab=("tat_hours", "median"), report=("report_tat_hours", "median"),
                total=("total_tat_hours", "median"), total_p90=("total_tat_hours", lambda s: s.quantile(0.9)))
           .round(0).reset_index()
           .rename(columns={"specimen_type": "Specimen type", "priority": "Priority", "samples": "Samples",
                            "lab": "Lab median (h)", "report": "Report median (h)", "total": "Total median (h)",
                            "total_p90": "Total 90th percentile (h)"}))
    st.dataframe(grp, hide_index=True)

# --------------------------------------------------------------------------
# Workflow and repeats
# --------------------------------------------------------------------------
with tab_flow:
    first = events[(events.attempt == 1) & events.stage.isin(GATES)]
    gate_rows = []
    for gate, (label, _, checks) in GATES.items():
        g = first[first.stage == gate]
        gate_rows.append({
            "Gate": GATE_NAME[gate], "Checks": STAGE_LABEL[checks],
            "First attempts": len(g),
            "Repeat rate": (g.outcome == "fail").mean() if len(g) else np.nan,
            "Stopped after a failed repeat": int((samples.failed_gate == gate).sum()),
        })
    gates_df = pd.DataFrame(gate_rows)

    st.subheader("Repeat rate by QC gate")
    st.altair_chart(
        alt.Chart(gates_df).mark_bar(color=BLUE)
        .encode(y=alt.Y("Gate:N", sort=None, title=None),
                x=alt.X("Repeat rate:Q", axis=alt.Axis(format="%"), title="First attempts that failed the gate"),
                tooltip=["Gate", "Checks", "First attempts", alt.Tooltip("Repeat rate:Q", format=".1%")])
        .properties(width="container", height=alt.Step(34)))
    show = gates_df.assign(**{"Repeat rate": gates_df["Repeat rate"].map("{:.1%}".format)})
    st.dataframe(show, hide_index=True)
    st.caption("A failed gate sends the sample back to repeat the step it checks once. "
               "The capture check repeats hybridization and capture together.")

    st.subheader("What a repeat costs in turnaround")
    cost = done.assign(repeats=done.repeated_gates.clip(upper=2).map({0: "No repeats", 1: "One repeat", 2: "Two repeats"}))
    cost = (cost.groupby("repeats").tat_hours
            .agg(Samples="size", Median="median", p90=lambda s: s.quantile(0.9)).round(0)
            .reindex(["No repeats", "One repeat", "Two repeats"]).dropna().reset_index()
            .rename(columns={"repeats": "Repeats", "Median": "Median (h)", "p90": "90th percentile (h)"}))
    st.dataframe(cost, hide_index=True)
    if "No repeats" in set(cost.Repeats) and "One repeat" in set(cost.Repeats):
        base = cost.loc[cost.Repeats == "No repeats", "Median (h)"].iloc[0]
        one = cost.loc[cost.Repeats == "One repeat", "Median (h)"].iloc[0]
        st.caption(f"One repeat adds about {one - base:.0f} hours to the median lab turnaround. "
                   "Each avoided repeat is time and reagent saved.")

    st.subheader("Where failed samples stopped")
    stopped = samples[samples.final_status == "Failed QC"].failed_gate.value_counts()
    if stopped.empty:
        st.info("No samples were stopped in this selection.")
    else:
        st.dataframe(stopped.rename_axis("Gate").reset_index(name="Samples")
                     .assign(Gate=lambda d: d.Gate.map(GATE_NAME)), hide_index=True)

# --------------------------------------------------------------------------
# QC failures
# --------------------------------------------------------------------------
with tab_qc:
    measured = events[events.stage.isin(GATES)]
    c1, c2 = st.columns(2)
    gate = c1.selectbox("QC gate", list(GATES), format_func=lambda g: f"{STAGE_LABEL[g]} ({GATES[g][0][0].lower() + GATES[g][0][1:] if not GATES[g][0][:3].isupper() else GATES[g][0]})")
    by = c2.selectbox("Compare by", ["Upstream instrument", "Upstream reagent lot", "Specimen type"],
                      help="Upstream means the step the gate checks, because that is where a fault starts.")
    col = {"Upstream instrument": "src_instrument", "Upstream reagent lot": "src_lot",
           "Specimen type": "specimen_type"}[by]
    g_ev = measured[measured.stage == gate]

    st.subheader(f"{GATE_NAME[gate]} fail rate by {by.lower()}")
    g = g_ev.groupby(col).outcome.agg(attempts="size", fails=lambda s: (s == "fail").sum()).reset_index()
    g["fail_rate"] = g.fails / g.attempts
    g = g[g.attempts >= 20]
    if g.empty:
        st.info("Not enough attempts in this selection to compare groups (minimum 20 each).")
    else:
        overall = (g_ev.outcome == "fail").mean()
        bars = (alt.Chart(g).mark_bar()
                .encode(y=alt.Y(f"{col}:N", sort="-x", title=None),
                        x=alt.X("fail_rate:Q", title="Fail rate", axis=alt.Axis(format="%")),
                        color=alt.condition(alt.datum.fail_rate > overall * 2, alt.value(RED), alt.value(BLUE)),
                        tooltip=[alt.Tooltip(f"{col}:N", title=by), "attempts:Q", "fails:Q",
                                 alt.Tooltip("fail_rate:Q", format=".1%")]))
        avg = alt.Chart(pd.DataFrame({"x": [overall]})).mark_rule(color=INK, strokeDash=[4, 3]).encode(x="x:Q")
        st.altair_chart((bars + avg).properties(width="container", height=alt.Step(30)))
        st.caption(f"Dashed line: overall fail rate of {overall:.1%}. Red bars are more than twice the "
                   "overall rate. Groups with fewer than 20 attempts are hidden because their rates are unstable. "
                   "Compare all three views: a fault tied to one lot or one instrument shows up in only that view.")

    st.subheader("Weekly fail rate by gate")
    wf = (measured.assign(week=week_start(measured.started_at))
          .groupby(["week", "stage"]).outcome.agg(n="size", fails=lambda s: (s == "fail").sum()).reset_index())
    wf["fail_rate"] = wf.fails / wf.n
    wf["Gate"] = wf.stage.map(GATE_NAME)
    st.altair_chart(
        alt.Chart(wf).mark_line(point=True)
        .encode(x=alt.X("week:T", title=None), y=alt.Y("fail_rate:Q", title="Fail rate", axis=alt.Axis(format="%")),
                color=alt.Color("Gate:N", title=None, legend=alt.Legend(orient="top"),
                                scale=alt.Scale(range=[GREY, RED, AMBER, BLUE])),
                tooltip=["week:T", "Gate", "n:Q", "fails:Q", alt.Tooltip("fail_rate:Q", format=".1%")])
        .properties(width="container", height=260))

# --------------------------------------------------------------------------
# Control charts
# --------------------------------------------------------------------------
with tab_ctrl:
    st.write("Daily average of a QC measure for the instrument that ran the step, against limits set from its "
             f"first {an.BASELINE_DAYS // 7} weeks of data, using only days with at least {an.MIN_DAILY_N} "
             "measurements. These charts use all samples and ignore the sidebar filters, so the rules stay stable.")
    c1, c2 = st.columns(2)
    gate = c1.selectbox("Measure", list(GATES), index=3, key="ctrl_gate",
                        format_func=lambda g: f"{GATES[g][0]} ({GATE_NAME[g].lower()})")
    label, unit, checks = GATES[gate]
    insts = an.instruments_for(events_all, gate)
    default = insts.index("SEQ-03") if "SEQ-03" in insts else 0
    inst = c2.selectbox(f"Instrument ({STAGE_LABEL[checks].lower()})", insts, index=default)
    d, mean, sd = an.control_series(events_all, gate, inst)

    if d.empty or np.isnan(sd):
        st.info("Not enough daily data to set control limits for this instrument.")
    else:
        d = d.assign(status=np.where(d.flagged, "Rule tripped", "In control"))
        bands = pd.DataFrame({"y": [mean + k * sd for k in (-3, -2, -1, 0, 1, 2, 3)],
                              "kind": ["3 SD", "2 SD", "1 SD", "Mean", "1 SD", "2 SD", "3 SD"]})
        y_scale = alt.Scale(zero=False)
        rules = (alt.Chart(bands).mark_rule()
                 .encode(y=alt.Y("y:Q", scale=y_scale),
                         color=alt.Color("kind:N", legend=None, scale=alt.Scale(
                             domain=["3 SD", "2 SD", "1 SD", "Mean"], range=[RED, AMBER, GREY, INK])),
                         strokeDash=alt.condition(alt.datum.kind == "Mean", alt.value([1, 0]), alt.value([5, 4]))))
        line = alt.Chart(d).mark_line(color=BLUE, opacity=0.5).encode(
            x=alt.X("date:T", title=None), y=alt.Y("value:Q", title=f"{label} ({unit})", scale=y_scale))
        pts = (alt.Chart(d).mark_point(filled=True, size=45)
               .encode(x="date:T", y=alt.Y("value:Q", scale=y_scale),
                       color=alt.Color("status:N", title=None, legend=alt.Legend(orient="top"),
                                       scale=alt.Scale(domain=["In control", "Rule tripped"], range=[BLUE, RED])),
                       tooltip=[alt.Tooltip("date:T"), alt.Tooltip("value:Q", format=".2f"),
                                alt.Tooltip("z:Q", format=".1f", title="SD from mean")]))
        st.altair_chart((rules + line + pts).properties(width="container", height=340))
        st.caption(f"Baseline mean {mean:.1f} {unit}, SD {sd:.2f}. Lines show the mean and 1, 2, and 3 SD limits.")

        flagged = d[d.flagged]
        if flagged.empty:
            st.success("No rules tripped for this instrument.")
        else:
            st.markdown("**Days that tripped a rule**")
            out = flagged[["date", "value", "z"] + list(RULE_TEXT)].copy()
            out["Rule"] = out[list(RULE_TEXT)].apply(
                lambda r: "; ".join(RULE_TEXT[k] for k in RULE_TEXT if r[k]), axis=1)
            out = out.rename(columns={"date": "Date", "value": f"Daily mean ({unit})", "z": "SD from mean"})
            out = out[["Date", f"Daily mean ({unit})", "SD from mean", "Rule"]]
            out[[f"Daily mean ({unit})", "SD from mean"]] = out[[f"Daily mean ({unit})", "SD from mean"]].round(2)
            st.dataframe(out, hide_index=True)

    st.markdown(f"**Is it one instrument or all of them? ({GATES[gate][0]})**")
    rows = []
    for other in insts:
        od, _, osd = an.control_series(events_all, gate, other)
        if "flagged" in od and od.flagged.any():
            f = od[od.flagged]
            rows.append({"Instrument": other, "Days flagged": len(f),
                         "First flagged": f.date.min().date(), "Last flagged": f.date.max().date()})
        else:
            rows.append({"Instrument": other, "Days flagged": 0, "First flagged": None, "Last flagged": None})
    st.dataframe(pd.DataFrame(rows), hide_index=True)
    st.caption("One instrument flagged on its own points to that instrument. Several flagged over the same weeks "
               "point to something they share, such as a reagent lot. Check the QC failures tab, comparing by "
               "upstream reagent lot, to confirm.")

# --------------------------------------------------------------------------
# Incidents and root cause
# --------------------------------------------------------------------------
with tab_inc:
    st.write("Each incident is matched to the data: when the first control signal appeared, when the team logged "
             "it, and how many sample-hours of delay it caused. Incidents ignore the sidebar filters.")
    i1, i2, i3 = st.columns(3)
    i1.metric("Incidents", f"{len(inc_tbl)}")
    i2.metric("Estimated delay", f"{inc_tbl['Delay (sample-hours)'].sum():,.0f} sample-hours")
    i3.metric("Median detection delay", f"{inc_tbl['Detection delay (days)'].median():.0f} days",
              help="Days between the first control signal and the date the incident was logged.")

    st.subheader("Timeline: when the data signaled, and when we noticed")
    tl = inc_tbl.assign(Started=pd.to_datetime(inc_tbl.Started), end=pd.to_datetime(inc_tbl.Ended).fillna(AS_OF),
                        Label=inc_tbl.Incident + "  " + inc_tbl.Title)
    order = list(tl.Label)
    bars = (alt.Chart(tl).mark_bar(height=14, color="#C9D3DD")
            .encode(x=alt.X("Started:T", title=None), x2="end:T", y=alt.Y("Label:N", sort=order, title=None),
                    tooltip=["Incident", "Title", "Category", "Status"]))
    ev_rows = []
    for _, r in tl.iterrows():
        if r["First signal"] is not None and pd.notna(r["First signal"]):
            ev_rows.append({"Label": r["Label"], "date": pd.Timestamp(r["First signal"]), "Event": "First control signal"})
        ev_rows.append({"Label": r["Label"], "date": pd.Timestamp(r["Logged"]), "Event": "Logged by the team"})
    pts = (alt.Chart(pd.DataFrame(ev_rows)).mark_point(shape="diamond", size=130, filled=True)
           .encode(x="date:T", y=alt.Y("Label:N", sort=order),
                   color=alt.Color("Event:N", title=None, legend=alt.Legend(orient="top"),
                                   scale=alt.Scale(domain=["First control signal", "Logged by the team"],
                                                   range=[BLUE, RED])),
                   tooltip=["Event", "date:T"]))
    st.altair_chart((bars + pts).properties(width="container", height=alt.Step(36)))
    st.caption("Grey bars span each incident. The gap between the blue and red diamonds is the detection delay: "
               "the time a daily control chart review would have saved.")

    st.subheader("What each incident cost")
    show = inc_tbl[["Incident", "Title", "Category", "Status", "Samples touched", "Delay (sample-hours)",
                    "Samples stopped", "Detection delay (days)"]].copy()
    show["Delay (sample-hours)"] = show["Delay (sample-hours)"].round(0)
    st.dataframe(show, hide_index=True)
    pareto = inc_tbl.sort_values("Delay (sample-hours)", ascending=False).reset_index(drop=True)
    pareto["cum"] = pareto["Delay (sample-hours)"].cumsum() / pareto["Delay (sample-hours)"].sum()
    pareto["Label"] = pareto.Incident + "  " + pareto.Title.str.slice(0, 28)
    base = alt.Chart(pareto).encode(x=alt.X("Label:N", sort=None, title=None, axis=alt.Axis(labelAngle=-20)))
    bars = base.mark_bar(color=BLUE).encode(
        y=alt.Y("Delay (sample-hours):Q", title="Estimated delay (sample-hours)"),
        tooltip=["Incident", "Category", alt.Tooltip("Delay (sample-hours):Q", format=",.0f")])
    cum = base.mark_line(point=True, color=AMBER).encode(
        y=alt.Y("cum:Q", title="Cumulative share", axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 1])))
    st.altair_chart(alt.layer(bars, cum).resolve_scale(y="independent").properties(width="container", height=300))
    by_cat = (inc_tbl.groupby("Category")["Delay (sample-hours)"].sum().round(0).sort_values(ascending=False)
              .rename_axis("Category").reset_index())
    st.dataframe(by_cat, hide_index=True)
    st.caption("Delay is estimated. Wait incidents count queue hours above the baseline average for that step. "
               "Quality incidents count failures above the baseline fail rate, each costing the typical delay of "
               "one repeat. A Pareto chart shows which causes deserve attention first.")

    st.subheader("Root cause notes")
    pick = st.selectbox("Incident", list(incidents.incident_id), key="inc_pick",
                        format_func=lambda i: f"{i}  {incidents.set_index('incident_id').title[i]}")
    row = incidents.set_index("incident_id").loc[pick]
    st.markdown(f"**Category:** {row.category}  \n**Root cause:** {row.root_cause}")
    st.text(row.five_whys)
    linked = act_state[act_state.incident_id == pick][["action_id", "title", "owner", "state"]]
    if not linked.empty:
        st.markdown("**Corrective actions**")
        st.dataframe(style_status(linked.rename(columns={"action_id": "Action", "title": "Title",
                                                         "owner": "Owner", "state": "State"}), ["State"]),
                     hide_index=True)
    st.caption("Root causes and five-whys chains are invented for this simulation.")

# --------------------------------------------------------------------------
# Corrective actions
# --------------------------------------------------------------------------
with tab_act:
    st.write("Every corrective action has an owner, a due date, and a status. Actions that are open past their due "
             "date show as overdue. Actions ignore the sidebar filters.")
    openn = act_state[~act_state.is_closed]
    closed = act_state[act_state.is_closed]
    a1, a2, a3, a4 = st.columns(4)
    a1.metric("Open actions", f"{len(openn)}")
    a2.metric("Overdue", f"{int(act_state.is_overdue.sum())}")
    a3.metric("Closed on time", f"{100 * closed.on_time.mean():.0f}%", help="Closed on or before the due date.")
    a4.metric("Median days to close", f"{closed.days_to_close.median():.0f}")

    f1, f2 = st.columns(2)
    owner_pick = f1.multiselect("Owner", sorted(act_state.owner.unique()), placeholder="All owners", key="act_owner")
    state_pick = f2.multiselect("State", ["Overdue", "Open", "In progress", "Closed late", "Closed on time"],
                                placeholder="All states", key="act_state")
    view = act_state.copy()
    if owner_pick:
        view = view[view.owner.isin(owner_pick)]
    if state_pick:
        view = view[view.state.isin(state_pick)]
    table = view.assign(
        Incident=view.incident_id.fillna("none"), Due=view.due_date.dt.date,
        Closed=view.closed_date.dt.date, Late=view.days_late.astype(int))[
        ["action_id", "Incident", "title", "owner", "priority", "Due", "Closed", "state", "Late"]].rename(columns={
            "action_id": "Action", "title": "Title", "owner": "Owner", "priority": "Priority",
            "state": "State", "Late": "Days late"})
    st.dataframe(style_status(table, ["State"]), hide_index=True)

    st.subheader("Open actions by owner")
    if openn.empty:
        st.info("No open actions.")
    else:
        by_owner = (openn.assign(Standing=np.where(openn.is_overdue, "Overdue", "On schedule"))
                    .groupby(["owner", "Standing"]).size().reset_index(name="Actions"))
        st.altair_chart(
            alt.Chart(by_owner).mark_bar()
            .encode(y=alt.Y("owner:N", sort="-x", title=None), x=alt.X("Actions:Q", title="Open actions"),
                    color=alt.Color("Standing:N", title=None, legend=alt.Legend(orient="top"),
                                    scale=alt.Scale(domain=["On schedule", "Overdue"], range=[BLUE, RED])),
                    tooltip=["owner", "Standing", "Actions"])
            .properties(width="container", height=alt.Step(30)))

    st.subheader("Did the fix work?")
    eff = effectiveness_results(MTIME)
    eff_show = eff.copy()
    for c in ("Before", "After"):
        eff_show[c] = eff_show[c].map(lambda v: "" if pd.isna(v) else f"{v:.3g}")
    eff_show["p-value"] = eff_show["p-value"].map(lambda v: "" if pd.isna(v) else ("<0.001" if v < 0.001 else f"{v:.3f}"))
    st.dataframe(eff_show.drop(columns=["Title"]), hide_index=True)
    st.caption("Compares the linked metric over the 28 days before and after the action closed, or since opening for "
               "actions still open. Fail rates use a two-proportion test and averages use a mean-difference test. "
               "Timing matters: A-501 added staff on Oct 23, but the backlog built during the shortfall was still "
               "clearing, so the first 28 days look worse. Recheck once the backlog is back to normal. "
               "A-401 is still open, and SEQ-03 Q30 keeps falling.")

# --------------------------------------------------------------------------
# Capacity and forecast
# --------------------------------------------------------------------------
with tab_cap:
    prod_h, util_target = float(A["productive_hours_per_fte_day"]), float(A["target_utilization"])
    st.write("Reporting teams review each completed sample. Capacity is reviewers times productive hours. "
             "Change the assumptions to see how many reviewers the forecast volume needs. This tab ignores the "
             "sidebar filters.")
    s1, s2, s3 = st.columns(3)
    growth = s1.slider("Volume growth per month (%)", -20, 40, 0, key="cap_growth")
    mins_delta = s2.slider("Change in review time per case (%)", -20, 30, 0, key="cap_mins")
    util_pick = s3.slider("Planning utilization ceiling", 0.60, 0.95, util_target, 0.05, key="cap_util")

    cap = an.capacity_weekly(rep_all, prod_h, util_pick)
    teams = list(cap.team.unique())
    avg_minutes = (rep_all.groupby("team").workload_hours_arrived.sum() / rep_all.groupby("team").cases_arrived.sum() * 60)
    default_fte = cap.groupby("team").scheduled_fte.median().round(1)
    pcols = st.columns(len(teams))
    planned = {t: pcols[i].number_input(f"Planned reviewers: {t}", 1.0, 40.0, float(default_fte[t]), 0.5,
                                        key=f"cap_fte_{t}") for i, t in enumerate(teams)}

    st.subheader("Backlog of review work")
    bl = rep_all.assign(team_label=rep_all.team)
    st.altair_chart(
        alt.Chart(bl).mark_line()
        .encode(x=alt.X("date:T", title=None), y=alt.Y("backlog_hours:Q", title="Hours of review work waiting"),
                color=alt.Color("team_label:N", title=None, legend=alt.Legend(orient="top"),
                                scale=alt.Scale(range=[RED, BLUE])),
                tooltip=["date:T", "team_label", alt.Tooltip("backlog_hours:Q", format=".0f")])
        .properties(width="container", height=260))
    st.caption("A staffing shortfall shows up here first, then in sign-out times.")

    st.subheader("Utilization and staffing, week by week")
    cu = cap.assign(util_pct=cap.utilization)
    rule85 = alt.Chart(pd.DataFrame({"y": [util_pick]})).mark_rule(color=INK, strokeDash=[4, 3]).encode(y="y:Q")
    st.altair_chart(
        (alt.Chart(cu).mark_line(point=True)
         .encode(x=alt.X("week:T", title=None), y=alt.Y("util_pct:Q", title="Utilization", axis=alt.Axis(format="%")),
                 color=alt.Color("team:N", title=None, legend=alt.Legend(orient="top"),
                                 scale=alt.Scale(range=[RED, BLUE])),
                 tooltip=["week:T", "team", alt.Tooltip("util_pct:Q", format=".0%")]) + rule85)
        .properties(width="container", height=240))
    fcols = st.columns(len(teams))
    for i, t in enumerate(teams):
        ct = cap[cap.team == t].copy()
        ct["Required"] = ct.workload_h / (5 * prod_h * util_pick)
        long = ct.melt("week", ["scheduled_fte", "Required"], var_name="measure", value_name="reviewers")
        long["measure"] = long.measure.map({"scheduled_fte": "Scheduled", "Required": "Required"})
        fcols[i].markdown(f"**{t}**")
        fcols[i].altair_chart(
            alt.Chart(long).mark_line()
            .encode(x=alt.X("week:T", title=None), y=alt.Y("reviewers:Q", title="Reviewers"),
                    color=alt.Color("measure:N", title=None, legend=alt.Legend(orient="top"),
                                    scale=alt.Scale(domain=["Scheduled", "Required"], range=[BLUE, AMBER])),
                    strokeDash=alt.StrokeDash("measure:N", legend=None,
                                              scale=alt.Scale(domain=["Scheduled", "Required"], range=[[1, 0], [5, 4]])),
                    tooltip=["week:T", "measure", alt.Tooltip("reviewers:Q", format=".1f")])
            .properties(width="container", height=220))

    st.subheader("Forecast: reviewers needed over the next 8 weeks")
    fcols = st.columns(len(teams))
    for i, t in enumerate(teams):
        ct = cap[cap.team == t].set_index("week")
        fc = an.forecast_weekly(ct.cases, horizon=8, growth_pct_per_month=growth)
        mins = avg_minutes[t] * (1 + mins_delta / 100)
        for src, dst in (("forecast", "need"), ("low", "need_lo"), ("high", "need_hi")):
            fc[dst] = an.required_fte(fc[src], mins, prod_h, util_pick)
        planned_t = planned[t]
        band = alt.Chart(fc).mark_area(opacity=0.25, color=AMBER).encode(
            x=alt.X("week:T", title=None), y=alt.Y("need_lo:Q", title="Reviewers"), y2="need_hi:Q")
        mid = alt.Chart(fc).mark_line(color=AMBER).encode(
            x="week:T", y="need:Q", tooltip=["week:T", alt.Tooltip("need:Q", format=".1f", title="Needed")])
        plan = alt.Chart(pd.DataFrame({"y": [planned_t]})).mark_rule(color=BLUE).encode(y="y:Q")
        fcols[i].markdown(f"**{t}**")
        fcols[i].altair_chart((band + mid + plan).properties(width="container", height=220))
        need, lo_n, hi_n = fc.need.mean(), fc.need_lo.mean(), fc.need_hi.mean()
        gap = planned_t - need
        need_text = f"Needs about {need:.1f} reviewers (range {lo_n:.1f} to {hi_n:.1f}) against {planned_t:g} planned"
        if gap >= 0.5:
            fcols[i].caption(f"{need_text}, a cushion of {gap:.1f}.")
        elif gap > -0.5:
            fcols[i].info(f"{need_text}. Staffing matches forecast volume, with little room for leave or growth.")
        else:
            fcols[i].warning(f"{need_text}, a shortfall of {-gap:.1f}.")
    st.caption("Forecast: the average of the last 8 full weeks of cases, grown by the chosen monthly rate, with a band "
               "from week-to-week variation. It suits steady volume and cannot predict launches or seasonality. "
               "Reviewers needed = cases x review minutes, divided by productive hours at the planning ceiling over a "
               "five-day week. Real plans also need leave cover, training time, and skill mix.")

# --------------------------------------------------------------------------
# Data and method
# --------------------------------------------------------------------------
with tab_data:
    st.markdown(
        "**About the data.** Simulated by `generate_data.py`. The step order follows Illumina's public guides to "
        "the NGS workflow and hybrid-capture target enrichment (links in the README): extraction, extraction check, normalization, "
        "library prep (end repair and A-tailing, ligation, cleanup, PCR, PCR cleanup), library check, hybridization, capture and "
        "PCR, capture check, pooling, sequencing, and run check. After the run check, each case goes to a reporting team for review and "
        "sign-out. The QC gates, timings, thresholds, staffing, and failure rates are design choices of this project, "
        "not taken from those guides.\n\n"
        "**Repeats.** A QC gate checks the step before it. A failed gate repeats that step once (the capture check repeats "
        "hybridization and capture together). A second failure stops the sample as Failed QC. Lab turnaround is "
        "receipt to passing the run check, report turnaround is the run check to sign-out, and total turnaround is receipt to sign-out.\n\n"
        "**Upstream attribution.** Each gate row points to the event it checked, so a QC failure is credited to the "
        "instrument and reagent lot of the step that caused it, not the QC instrument.\n\n"
        "**Control rules.** Daily means are compared with limits from the first 8 weeks. A day is flagged when it lands "
        "beyond 3 SD, when two days in a row land beyond 2 SD on the same side, or when 10 days in a row sit on one "
        "side of the mean. Only the last two patterns raise the alert strip, because a lone 3 SD point is expected by "
        "chance from time to time.\n\n"
        "**Incidents, actions, and KPIs.** Incident, corrective action, KPI target, and assumption tables are "
        "hand-written in `reference_tables.py`. Owners are job roles, not people.\n\n"
        "**Privacy.** The data contains no patient information. Sample IDs are random and are not linked to any "
        "patient identifier. A real deployment would keep patient-level detail out of dashboards and exports, limit "
        "access to people who need it, and follow the organization's HIPAA policies.\n\n"
        "**Limits.** The data is synthetic, so findings illustrate the method and say nothing about any real lab.")
    st.download_button("Download filtered samples as CSV", samples.drop(columns="week").to_csv(index=False),
                       file_name="samples_filtered.csv", mime="text/csv")
