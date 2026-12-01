#!/usr/bin/env python3
"""Generate a synthetic hybrid-capture NGS lab dataset (labops.db).

Everything here is simulated. The step order follows Illumina's public guides to
the NGS workflow and hybrid-capture target enrichment (see README). The QC gates,
thresholds, failure rates, and timings are invented design choices. No real
patient, employer, or lab data is used.

Workflow (11 steps, four of them QC gates):

  extraction > extraction_check > normalization > library_prep > library_check > hybridization >
  capture_pcr > capture_check > pooling > sequencing > run_check

A QC gate checks the step before it. If a sample fails a gate, the step it
checks is repeated once (for capture_check that means hybridization and capture together).
A second failure ends the sample as "Failed QC".

After run_check, each completed sample goes to a reporting team for review and sign-out. The two
reporting teams work from a daily capacity (reviewers x productive hours), so a staffing
shortfall builds a backlog.

Five problems are planted for the dashboard to find:

  1. Aug 10-21   EXT-01 is down, so extraction queues build and turnaround rises.
  2. Jul 6-Aug 2 Library prep reagent lot LOT-LP-0719 gives low library concentration (caught at library_check).
  3. Sep 14-Oct 2 CAP-02 captures poorly, so post-capture concentration drops (caught at capture_check).
  4. From Sep 1  Sequencer SEQ-03 slowly loses Q30 quality (caught at run_check).
  5. Oct 5-23    Solid tumor reporting runs short of reviewers, so sign-out backs up.

The reporting stage uses its own random stream, so the lab results above do not change.
Hand-written incident, action, KPI target, and assumption tables come from reference_tables.py.

    python generate_data.py                 # writes labops.db
    python generate_data.py --csv           # also writes CSVs to data/ (for Tableau or Power BI)
"""
import argparse
import heapq
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

import reference_tables

SEED = 42
FIRST_DAY = pd.Timestamp("2026-05-04")
LAST_RECEIPT = pd.Timestamp("2026-10-30")

# specimen: (share of volume, assay, median DNA yield in ng)
SPECIMENS = {
    "Blood": (0.30, "Heme panel", 800),
    "Bone marrow": (0.10, "Heme panel", 500),
    "FFPE": (0.45, "Solid tumor panel", 120),
    "Fresh tissue": (0.15, "Solid tumor panel", 400),
}

# step: (instruments, mean hands-on hours, median queue wait in hours)
STEPS = {
    "extraction": (["EXT-01", "EXT-02"], 5, 6),
    "extraction_check": (["QC-01", "QC-02"], 1.5, 3),
    "normalization": (["NORM-01", "NORM-02"], 2, 4),
    "library_prep": (["LP-01", "LP-02", "LP-03"], 9, 8),
    "library_check": (["QC-01", "QC-02"], 1.5, 3),
    "hybridization": (["HYB-01", "HYB-02"], 16, 4),
    "capture_pcr": (["CAP-01", "CAP-02"], 6, 3),
    "capture_check": (["QC-01", "QC-02"], 1.5, 3),
    "pooling": (["POOL-01"], 2, 6),
    "sequencing": (["SEQ-01", "SEQ-02", "SEQ-03", "SEQ-04"], 28, 12),
    "run_check": (None, 2, 2),  # reads the sequencer's own metrics, so it reuses that instrument
}

# gate: (step it checks, metric, minimum spec)
GATES = {
    "extraction_check": ("extraction", "dna_yield_ng", 50.0),
    "library_check": ("library_prep", "library_conc_nm", 5.0),
    "capture_check": ("capture_pcr", "capture_conc_nm", 3.0),
    "run_check": ("sequencing", "q30_pct", 85.0),
}

# (steps that run together, gate that checks them or None)
WORKFLOW = [
    (["extraction"], "extraction_check"),
    (["normalization"], None),
    (["library_prep"], "library_check"),
    (["hybridization", "capture_pcr"], "capture_check"),
    (["pooling"], None),
    (["sequencing"], "run_check"),
]

INCIDENT = (pd.Timestamp("2026-08-10"), pd.Timestamp("2026-08-21"))      # EXT-01 down
BAD_LOT = "LOT-LP-0719"
LP_LOTS = [
    (pd.Timestamp("2026-05-04"), "LOT-LP-0612"),
    (pd.Timestamp("2026-07-06"), BAD_LOT),
    (pd.Timestamp("2026-08-03"), "LOT-LP-0803"),
    (pd.Timestamp("2026-09-21"), "LOT-LP-0921"),
]
CAP02_FAULT = (pd.Timestamp("2026-09-14"), pd.Timestamp("2026-10-03"))   # CAP-02 captures poorly
DRIFT_START, DRIFT_END = pd.Timestamp("2026-09-01"), pd.Timestamp("2026-10-31")
DRIFT_POINTS = 6.0  # Q30 points SEQ-03 loses by the end of the drift

# reporting teams: assay they review, planned reviewers, average review minutes per case
REPORT_TEAMS = {
    "Solid tumor reporting": {"assay": "Solid tumor panel", "fte": 8.0, "minutes": 70},
    "Heme reporting": {"assay": "Heme panel", "fte": 3.5, "minutes": 45},
}
PRODUCTIVE_HOURS = 6.0                                                    # productive review hours per reviewer-day
SHORTFALL = (pd.Timestamp("2026-10-05"), pd.Timestamp("2026-10-24"))      # solid tumor team short-staffed
SHORTFALL_FTE = 5.0


def hours(h):
    return pd.Timedelta(hours=float(h))


def lot_for(step, ts):
    if step == "library_prep":
        lot = LP_LOTS[0][1]
        for start, name in LP_LOTS:
            if ts >= start:
                lot = name
        return lot
    prefix = {"extraction": "EX", "capture_pcr": "CP", "sequencing": "FC"}.get(step)
    return f"LOT-{prefix}-{ts:%Y%m}" if prefix else None


def measure(gate, specimen, up, rng):
    """One QC measurement, driven by the step the gate checks (up)."""
    ts = up["started_at"]
    if gate == "extraction_check":
        v = rng.lognormal(np.log(SPECIMENS[specimen][2]), 0.6)
    elif gate == "library_check":
        bad = up["lot_id"] == BAD_LOT
        mean = 8.5 if bad else (11.0 if specimen == "FFPE" else 12.0)
        v = rng.normal(mean, 3.5 if bad else 3.0)
    elif gate == "capture_check":
        faulty = up["instrument_id"] == "CAP-02" and CAP02_FAULT[0] <= ts < CAP02_FAULT[1]
        v = rng.normal(5.0 if faulty else 8.0, 2.2)
    else:  # run_check
        mean = 92.0
        if up["instrument_id"] == "SEQ-03":
            frac = float(np.clip((ts - DRIFT_START) / (DRIFT_END - DRIFT_START), 0, 1))
            mean -= DRIFT_POINTS * frac
        v = min(rng.normal(mean, 1.2), 99.5)
    return max(float(v), 0.1)


def build(seed=SEED):
    rng = np.random.default_rng(seed)
    names = list(SPECIMENS)
    shares = [SPECIMENS[s][0] for s in names]
    samples, events = [], []
    counters = {"sid": 0, "eid": 0}

    def step(stage, sample_id, t, specimen, wmult, attempt, up=None):
        insts, hands, med_wait = STEPS[stage]
        wait = rng.lognormal(np.log(med_wait * wmult), 0.5)
        if stage == "sequencing":
            wait += rng.uniform(0, 24)  # waiting for a full run
        down = stage == "extraction" and INCIDENT[0] <= t < INCIDENT[1]
        if down:
            wait += max(rng.normal(30, 6), 0) * wmult
        start = t + hours(wait)
        done = start + hours(rng.lognormal(np.log(hands), 0.2))
        if stage == "run_check":
            inst = up["instrument_id"]
        elif down:
            inst = "EXT-02"
        else:
            inst = str(rng.choice(insts))
        counters["eid"] += 1
        ev = {"event_id": counters["eid"], "sample_id": sample_id, "stage": stage,
              "attempt": attempt, "instrument_id": inst, "lot_id": lot_for(stage, start),
              "queued_at": t, "started_at": start, "completed_at": done,
              "metric": None, "value": None, "spec_min": None, "outcome": "pass",
              "checks_event_id": None, "team": None}
        if stage in GATES:
            _, metric, spec = GATES[stage]
            value = measure(stage, specimen, up, rng)
            ev.update(metric=metric, value=round(value, 2), spec_min=spec,
                      outcome="pass" if value >= spec else "fail",
                      checks_event_id=up["event_id"])
        events.append(ev)
        return ev

    for day in pd.date_range(FIRST_DAY, LAST_RECEIPT, freq="B"):
        for _ in range(rng.poisson(55)):
            counters["sid"] += 1
            sample_id = f"S-{counters['sid']:06d}"
            specimen = str(rng.choice(names, p=shares))
            stat = rng.random() < 0.15
            wmult = 0.4 if stat else 1.0
            received = day + hours(rng.uniform(7, 18))
            t, status, failed_gate, repeats = received, "Complete", None, 0

            for steps, gate in WORKFLOW:
                for attempt in (1, 2):
                    up = None
                    for stage in steps:
                        up = step(stage, sample_id, t, specimen, wmult, attempt)
                        t = up["completed_at"]
                    if gate is None:
                        break
                    ev = step(gate, sample_id, t, specimen, wmult, attempt, up)
                    t = ev["completed_at"]
                    if ev["outcome"] == "pass":
                        break
                    if attempt == 1:
                        repeats += 1
                else:  # failed the gate twice
                    status, failed_gate = "Failed QC", gate
                if status != "Complete":
                    break

            done = t if status == "Complete" else None
            samples.append({
                "sample_id": sample_id, "received_at": received, "specimen_type": specimen,
                "assay": SPECIMENS[specimen][1], "priority": "STAT" if stat else "Routine",
                "final_status": status, "failed_gate": failed_gate, "repeated_gates": repeats,
                "completed_at": done,
                "tat_hours": None if done is None else round((done - received).total_seconds() / 3600, 1),
            })

    events = pd.DataFrame(events)
    samples = pd.DataFrame(samples)
    report_events, reporting_daily = simulate_reporting(
        samples, events, np.random.default_rng(seed + 1), counters["eid"] + 1)
    events = pd.concat([events, report_events], ignore_index=True)
    events["checks_event_id"] = events["checks_event_id"].astype("Int64")

    signed = report_events.set_index("sample_id").completed_at
    qc4_done = samples.set_index("sample_id").completed_at
    samples["report_signed_at"] = samples.sample_id.map(signed)
    samples["report_tat_hours"] = ((samples.report_signed_at - samples.completed_at)
                                   .dt.total_seconds() / 3600).round(1)
    samples["total_tat_hours"] = ((samples.report_signed_at - samples.received_at)
                                  .dt.total_seconds() / 3600).round(1)
    # Whole-second timestamps keep every stored string in one format, so readers parse them reliably.
    for frame, cols in ((samples, ["received_at", "completed_at", "report_signed_at"]),
                        (events, ["queued_at", "started_at", "completed_at"])):
        for col in cols:
            frame[col] = frame[col].dt.round("s")
    return samples, events, reporting_daily


def simulate_reporting(samples, events, rng, next_event_id):
    """Daily-capacity review queue: each team works through its cases, STAT first, until the
    day's reviewer hours run out. Weekends have no review capacity. A case that reaches the
    queue after 14:00 waits for the next day."""
    run_check = events[(events.stage == "run_check") & (events.outcome == "pass")][["sample_id", "completed_at"]]
    cases = (samples.loc[samples.final_status == "Complete", ["sample_id", "assay", "priority"]]
             .merge(run_check, on="sample_id"))
    rows, daily, eid = [], [], next_event_id

    for team, cfg in REPORT_TEAMS.items():
        c = cases[cases.assay == cfg["assay"]].sort_values("completed_at").reset_index(drop=True)
        minutes = rng.lognormal(np.log(cfg["minutes"]), 0.3, len(c))
        arrivals = c.completed_at.tolist()
        rank = (c.priority != "STAT").astype(int).tolist()
        arrived = c.assign(minutes=minutes, day=c.completed_at.dt.normalize()).groupby("day").minutes.agg(["size", "sum"])

        first = arrivals[0].normalize()
        weeks = pd.date_range(first - pd.Timedelta(days=first.dayofweek), first + pd.Timedelta(days=400), freq="7D")
        fte_by_week = {}
        for w in weeks:
            fte = cfg["fte"] - (0.5 if rng.random() < 0.15 else 0.0)   # occasional leave
            if team == "Solid tumor reporting" and SHORTFALL[0] <= w < SHORTFALL[1]:
                fte = SHORTFALL_FTE
            fte_by_week[w] = fte

        heap, ptr, day, backlog_min = [], 0, first, 0.0
        while ptr < len(c) or heap:
            cutoff = day + hours(14)
            while ptr < len(c) and arrivals[ptr] < cutoff:
                heapq.heappush(heap, (rank[ptr], arrivals[ptr], ptr))
                backlog_min += minutes[ptr]
                ptr += 1
            fte = fte_by_week[day - pd.Timedelta(days=day.dayofweek)]
            cap = 0.0 if day.dayofweek >= 5 else fte * PRODUCTIVE_HOURS * 60
            used, done_n = 0.0, 0
            while heap and used < cap:
                _, arr, i = heapq.heappop(heap)
                start = max(day + hours(8 + 9 * used / cap), arr)
                used += minutes[i]
                backlog_min -= minutes[i]
                done_n += 1
                eid += 1
                rows.append({"event_id": eid, "sample_id": c.sample_id[i], "stage": "report_review", "attempt": 1,
                             "instrument_id": None, "lot_id": None, "queued_at": arr, "started_at": start,
                             "completed_at": start + pd.Timedelta(minutes=float(minutes[i])),
                             "metric": None, "value": None, "spec_min": None, "outcome": "pass",
                             "checks_event_id": None, "team": team})
            arr_n, arr_min = (arrived.loc[day, "size"], arrived.loc[day, "sum"]) if day in arrived.index else (0, 0.0)
            daily.append({"date": day, "team": team, "scheduled_fte": fte, "capacity_hours": round(cap / 60, 2),
                          "cases_arrived": int(arr_n), "workload_hours_arrived": round(float(arr_min) / 60, 2),
                          "cases_completed": done_n, "backlog_cases": len(heap),
                          "backlog_hours": round(max(backlog_min, 0.0) / 60, 2)})
            day += pd.Timedelta(days=1)

    return pd.DataFrame(rows), pd.DataFrame(daily)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=str(Path(__file__).parent / "labops.db"))
    p.add_argument("--csv", action="store_true", help="also write CSV files to data/")
    args = p.parse_args()

    samples, events, reporting_daily = build()
    con = sqlite3.connect(args.db)
    samples.to_sql("samples", con, if_exists="replace", index=False)
    events.to_sql("stage_events", con, if_exists="replace", index=False)
    reporting_daily.to_sql("reporting_daily", con, if_exists="replace", index=False)
    reference = {"incidents": reference_tables.incidents(), "actions": reference_tables.actions(),
                 "kpi_targets": reference_tables.kpi_targets(), "assumptions": reference_tables.assumptions()}
    for name, frame in reference.items():
        frame.to_sql(name, con, if_exists="replace", index=False)
    con.executescript("""
        CREATE INDEX IF NOT EXISTS ix_events_sample ON stage_events(sample_id);
        CREATE INDEX IF NOT EXISTS ix_events_stage ON stage_events(stage, started_at);
        CREATE INDEX IF NOT EXISTS ix_events_checks ON stage_events(checks_event_id);
    """)
    con.commit()
    con.close()
    print(f"{len(samples):,} samples, {len(events):,} stage events, and {len(reporting_daily):,} "
          f"reporting-team days written to {args.db}")

    if args.csv:
        out = Path(__file__).parent / "data"
        out.mkdir(exist_ok=True)
        samples.to_csv(out / "samples.csv", index=False)
        events.to_csv(out / "stage_events.csv", index=False)
        reporting_daily.to_csv(out / "reporting_daily.csv", index=False)
        for name, frame in reference.items():
            frame.to_csv(out / f"{name}.csv", index=False)
        print(f"CSV files written to {out}")


if __name__ == "__main__":
    main()
