"""Hand-written reference tables for the lab operations project.

Everything here is invented. Owners are job roles, not people. The incident dates
line up with the problems planted in generate_data.py, and the logged detection
dates are deliberately later than the first control signal, so the dashboard can
measure detection delay.
"""
import pandas as pd

LAB_TAT_TARGET_H = 192      # receipt to passing the run check
REPORT_TAT_TARGET_H = 72    # passing the run check to report sign-out
TOTAL_TAT_TARGET_H = 264    # receipt to report sign-out


def assumptions():
    rows = [
        ("lab_tat_target_h", LAB_TAT_TARGET_H, "Lab turnaround target in hours, receipt to passing the run check"),
        ("report_tat_target_h", REPORT_TAT_TARGET_H, "Reporting turnaround target in hours, passing the run check to sign-out"),
        ("total_tat_target_h", TOTAL_TAT_TARGET_H, "Total turnaround target in hours, receipt to sign-out"),
        ("productive_hours_per_fte_day", 6.0, "Productive review hours per full-time reviewer per working day"),
        ("target_utilization", 0.85, "Planning ceiling for reviewer utilization"),
        ("baseline_days", 56, "Days at the start of the data used for control limits and baselines"),
    ]
    return pd.DataFrame(rows, columns=["key", "value", "note"])


def kpi_targets():
    rows = [
        ("lab_within_target_pct", "Lab turnaround within target", 95.0, "min", "%", "Lab operations manager",
         "Share of completed samples that pass the run check within the lab turnaround target, measured from receipt."),
        ("report_within_target_pct", "Report turnaround within target", 95.0, "min", "%", "Reporting manager",
         "Share of cases signed out within the reporting target, measured from passing the run check."),
        ("total_within_target_pct", "Total turnaround within target", 95.0, "min", "%", "Lab operations manager",
         "Share of cases signed out within the total target, measured from receipt."),
        ("right_first_time_pct", "Right first time", 92.0, "min", "%", "Lab operations manager",
         "Share of samples that pass every QC gate without repeating a step."),
        ("failed_qc_pct", "Failed QC", 1.0, "max", "%", "Quality manager",
         "Share of samples stopped after failing a QC gate twice."),
        ("report_backlog_hours", "Reporting backlog (average)", 40.0, "max", "hours", "Reporting manager",
         "Average daily hours of review work waiting, across reporting teams."),
        ("reporting_utilization_pct", "Reporting utilization", 85.0, "max", "%", "Reporting manager",
         "Review work arriving divided by reviewer hours available."),
        ("action_on_time_pct", "Corrective actions closed on time", 80.0, "min", "%", "Process manager",
         "Share of closed corrective actions closed on or before their due date."),
        ("detection_delay_days", "Median detection delay", 3.0, "max", "days", "Quality manager",
         "Median days between the first control signal and the date an incident was logged."),
    ]
    return pd.DataFrame(rows, columns=["kpi", "label", "target", "direction", "unit", "owner", "definition"])


def incidents():
    cols = ["incident_id", "title", "category", "step", "scope_type", "scope_value", "start_date", "end_date",
            "detected_on", "status", "impact_kind", "impact_stage", "tail_days", "root_cause", "five_whys"]
    rows = [
        ("INC-001", "EXT-01 outage", "Equipment", "extraction", "none", None,
         "2026-08-10", "2026-08-21", "2026-08-11", "Resolved", "wait", "extraction", 5,
         "Single extractor failed with no documented backup procedure.",
         "1. Why did extraction queues grow? Only EXT-02 was available.\n"
         "2. Why only EXT-02? EXT-01 stopped with a hardware fault.\n"
         "3. Why did the lab not absorb the load? The EXT-02 runbook assumed the second extractor was in use.\n"
         "4. Why was there no alert? Queue length was not shown on any dashboard.\n"
         "5. Why? Queue monitoring was never part of the daily review."),
        ("INC-002", "Low library concentration from LOT-LP-0719", "Reagent / material", "library_prep", "lot",
         "LOT-LP-0719", "2026-07-06", "2026-08-03", "2026-07-20", "Resolved", "fail", "library_check", 0,
         "Reagent lot below specification, not caught before use.",
         "1. Why did the library check fail more often? Library concentration was low across all three instruments.\n"
         "2. Why across all instruments? They shared the same reagent lot.\n"
         "3. Why was the lot used? There is no acceptance test for incoming lots.\n"
         "4. Why did it run for two weeks? Control charts were reviewed monthly, not daily.\n"
         "5. Why? No one owned routine review of QC trends."),
        ("INC-003", "CAP-02 poor capture yield", "Equipment", "capture_pcr", "instrument", "CAP-02",
         "2026-09-14", "2026-10-03", "2026-10-01", "Resolved", "fail", "capture_check", 0,
         "Thermal cycler out of calibration.",
         "1. Why did the capture check fail more often? Post-capture concentration dropped on CAP-02 only.\n"
         "2. Why only CAP-02? Its thermal profile had drifted.\n"
         "3. Why was drift missed? Thermal verification is not on the maintenance schedule.\n"
         "4. Why was it found late? The signal sat in a chart nobody was assigned to review.\n"
         "5. Why? Alerts were not routed to an owner."),
        ("INC-004", "SEQ-03 Q30 decline", "Equipment", "sequencing", "instrument", "SEQ-03",
         "2026-09-01", None, "2026-10-16", "Open", "fail", "run_check", 0,
         "Suspected optics degradation. Service visit not yet completed.",
         "1. Why are run checks failing on SEQ-03? Q30 has fallen steadily since September.\n"
         "2. Why did it fall? Suspected optics or fluidics wear.\n"
         "3. Why was it not acted on sooner? The decline stayed above the pass limit for weeks.\n"
         "4. Why was the service visit not booked? The corrective action has no confirmed vendor date.\n"
         "5. Why? Ownership between lab and vendor management is unclear."),
        ("INC-005", "Solid tumor reporting short-staffed", "People / staffing", "report_review", "team",
         "Solid tumor reporting", "2026-10-05", "2026-10-23", "2026-10-12", "Resolved", "wait", "report_review", 21,
         "Reviewer capacity fell below incoming volume during leave and open roles.",
         "1. Why did sign-out slow down? A backlog built in solid tumor reporting.\n"
         "2. Why a backlog? Reviewer hours fell below the work arriving.\n"
         "3. Why did hours fall? Leave and open roles overlapped.\n"
         "4. Why was it not planned for? Staffing was not compared with forecast volume.\n"
         "5. Why? There is no regular capacity review."),
    ]
    return pd.DataFrame(rows, columns=cols)


def actions():
    cols = ["action_id", "incident_id", "title", "owner", "priority", "opened_date", "due_date", "closed_date",
            "status", "kpi_type", "kpi_stage", "kpi_scope_type", "kpi_scope_value"]
    rows = [
        ("A-101", "INC-001", "Cross-train analysts on the single-extractor runbook", "Extraction lead", "High",
         "2026-08-12", "2026-09-15", "2026-09-10", "Closed", None, None, None, None),
        ("A-102", "INC-001", "Add an instrument-down alert to the queue dashboard", "Process manager", "Medium",
         "2026-08-14", "2026-09-30", "2026-10-08", "Closed", None, None, None, None),
        ("A-201", "INC-002", "Quarantine LOT-LP-0719 and switch to the next lot", "Library prep lead", "High",
         "2026-07-20", "2026-07-24", "2026-08-03", "Closed", "fail_rate", "library_check", None, None),
        ("A-202", "INC-002", "Add an incoming-lot acceptance test on reference samples", "Quality manager", "High",
         "2026-07-22", "2026-09-01", "2026-08-28", "Closed", None, None, None, None),
        ("A-203", "INC-002", "Get root cause and replacement credit from the vendor", "Supply chain lead", "Medium",
         "2026-07-22", "2026-08-15", None, "Open", None, None, None, None),
        ("A-301", "INC-003", "Service and recalibrate CAP-02", "Equipment engineer", "High",
         "2026-10-01", "2026-10-05", "2026-10-03", "Closed", "fail_rate", "capture_check", "instrument", "CAP-02"),
        ("A-302", "INC-003", "Add thermal verification to the preventive maintenance schedule", "Equipment engineer",
         "Medium", "2026-10-03", "2026-11-30", None, "In progress", None, None, None, None),
        ("A-401", "INC-004", "Schedule a service visit and optics check for SEQ-03", "Sequencing lead", "High",
         "2026-10-16", "2026-10-23", None, "Open", "mean_value", "run_check", "instrument", "SEQ-03"),
        ("A-402", "INC-004", "Add Q30 control chart review to the daily lab huddle", "Lab operations manager",
         "Medium", "2026-10-16", "2026-10-30", "2026-10-28", "Closed", None, None, None, None),
        ("A-501", "INC-005", "Arrange temporary coverage for solid tumor reporting", "Reporting manager", "High",
         "2026-10-12", "2026-10-19", "2026-10-23", "Closed", "mean_wait", "report_review", "team",
         "Solid tumor reporting"),
        ("A-502", "INC-005", "Cross-train heme reporters on solid tumor panels", "Reporting manager", "Medium",
         "2026-10-14", "2026-12-15", None, "In progress", None, None, None, None),
        ("A-503", "INC-005", "Add the capacity forecast to the monthly planning review", "Process manager", "Medium",
         "2026-10-20", "2026-11-30", None, "Open", None, None, None, None),
        ("A-601", None, "Publish the weekly KPI report to lab and reporting leads", "Process manager", "Medium",
         "2026-09-01", "2026-09-15", "2026-09-14", "Closed", None, None, None, None),
    ]
    return pd.DataFrame(rows, columns=cols)
