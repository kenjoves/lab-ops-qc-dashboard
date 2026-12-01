-- Analysis queries for labops.db (SQLite 3.25+, uses window functions).
-- Run them with:  sqlite3 labops.db < sql/analysis_queries.sql
-- or paste one at a time into DB Browser for SQLite.
--
-- Key idea: a QC gate row (extraction_check to run_check) has checks_event_id, which points to the event
-- it checked. Joining back to that event tells you which instrument and reagent lot
-- produced a failing result, instead of blaming the QC instrument.

.headers on
.mode column

-- 1. Weekly turnaround: median and 90th percentile (receipt to passing the run check).
--    SQLite has no PERCENTILE function, so rank the rows and pick the matching one.
WITH done AS (
    SELECT date(received_at, '-6 days', 'weekday 1') AS week_start,   -- Monday of the week
           tat_hours
    FROM samples
    WHERE final_status = 'Complete'
),
ranked AS (
    SELECT week_start, tat_hours,
           ROW_NUMBER() OVER (PARTITION BY week_start ORDER BY tat_hours) AS rn,
           COUNT(*)     OVER (PARTITION BY week_start)                    AS n
    FROM done
)
SELECT week_start,
       MAX(n)                                                            AS samples,
       MAX(CASE WHEN rn = CAST(0.5 * n + 0.5 AS INT) THEN tat_hours END) AS median_h,
       MAX(CASE WHEN rn = CAST(0.9 * n + 0.5 AS INT) THEN tat_hours END) AS p90_h
FROM ranked
GROUP BY week_start
ORDER BY week_start;

-- 2. First-pass yield at library check, grouped by the library prep reagent lot that was checked.
--    Attempt 1 only, so repeats do not hide a problem lot.
SELECT up.lot_id,
       COUNT(*)                                  AS first_attempts,
       SUM(q.outcome = 'fail')                   AS fails,
       ROUND(100.0 * AVG(q.outcome = 'pass'), 1) AS first_pass_yield_pct,
       ROUND(AVG(q.value), 2)                    AS mean_library_conc_nm
FROM stage_events AS q
JOIN stage_events AS up ON up.event_id = q.checks_event_id
WHERE q.stage = 'library_check' AND q.attempt = 1
GROUP BY up.lot_id
ORDER BY first_pass_yield_pct;

-- 3. Rolling 7-day capture check fail rate per capture instrument (window over daily totals).
--    Remove the LIMIT at the end to see every day.
WITH daily AS (
    SELECT up.instrument_id,
           date(q.started_at)       AS day,
           COUNT(*)                 AS checks,
           SUM(q.outcome = 'fail')  AS fails
    FROM stage_events AS q
    JOIN stage_events AS up ON up.event_id = q.checks_event_id
    WHERE q.stage = 'capture_check'
    GROUP BY up.instrument_id, date(q.started_at)
)
SELECT instrument_id, day, checks, fails,
       ROUND(100.0 * SUM(fails) OVER w / SUM(checks) OVER w, 2) AS fail_rate_7d_pct
FROM daily
WINDOW w AS (PARTITION BY instrument_id ORDER BY day ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)
ORDER BY fail_rate_7d_pct DESC
LIMIT 15;

-- 4. Streaks of 10+ days a sequencer ran below its own baseline Q30 at run check (gaps-and-islands).
--    Short streaks happen by chance because about half of all days fall below the mean;
--    a streak of many weeks is the one that matters.
WITH daily AS (
    SELECT instrument_id, date(started_at) AS day, AVG(value) AS mean_q30
    FROM stage_events
    WHERE stage = 'run_check'
    GROUP BY instrument_id, date(started_at)
    HAVING COUNT(*) >= 5
),
baseline AS (
    SELECT instrument_id, AVG(mean_q30) AS base_mean
    FROM (SELECT d.*, MIN(day) OVER (PARTITION BY instrument_id) AS first_day FROM daily d)
    WHERE day < date(first_day, '+56 days')
    GROUP BY instrument_id
),
flagged AS (
    SELECT d.instrument_id, d.day,
           d.mean_q30 < b.base_mean AS below,
           ROW_NUMBER() OVER (PARTITION BY d.instrument_id ORDER BY d.day)
         - ROW_NUMBER() OVER (PARTITION BY d.instrument_id, d.mean_q30 < b.base_mean ORDER BY d.day) AS grp
    FROM daily d JOIN baseline b USING (instrument_id)
)
SELECT instrument_id, MIN(day) AS streak_start, MAX(day) AS streak_end, COUNT(*) AS days_below_baseline
FROM flagged
WHERE below = 1
GROUP BY instrument_id, grp
HAVING COUNT(*) >= 10
ORDER BY days_below_baseline DESC;

-- 5. Where the time goes: average queue wait and processing hours per step, in workflow order.
SELECT stage,
       ROUND(AVG((julianday(started_at)   - julianday(queued_at))  * 24), 1) AS avg_wait_h,
       ROUND(AVG((julianday(completed_at) - julianday(started_at)) * 24), 1) AS avg_work_h
FROM stage_events
GROUP BY stage
ORDER BY CASE stage
    WHEN 'extraction' THEN 1 WHEN 'extraction_check' THEN 2 WHEN 'normalization' THEN 3
    WHEN 'library_prep' THEN 4 WHEN 'library_check' THEN 5 WHEN 'hybridization' THEN 6
    WHEN 'capture_pcr' THEN 7 WHEN 'capture_check' THEN 8 WHEN 'pooling' THEN 9
    WHEN 'sequencing' THEN 10 ELSE 11 END;

-- 6. Gate summary: first-pass yield at each QC gate, and samples stopped after a failed repeat.
SELECT e.stage AS gate,
       COUNT(*)                                   AS first_attempts,
       ROUND(100.0 * AVG(e.outcome = 'pass'), 1)  AS first_pass_yield_pct,
       (SELECT COUNT(*) FROM samples s WHERE s.failed_gate = e.stage) AS stopped_samples
FROM stage_events e
WHERE e.stage IN ('extraction_check', 'library_check', 'capture_check', 'run_check') AND e.attempt = 1
GROUP BY e.stage
ORDER BY e.stage;

-- 7. What a repeat costs: completed samples by number of repeated gates.
SELECT MIN(repeated_gates, 2)       AS repeated_gates,
       COUNT(*)                     AS samples,
       ROUND(AVG(tat_hours), 1)     AS avg_tat_h
FROM samples
WHERE final_status = 'Complete'
GROUP BY MIN(repeated_gates, 2)
ORDER BY repeated_gates;

-- 8. Corrective actions that are open and past due, oldest first.
--    Replace the date with the "as of" date you are reporting for.
SELECT action_id, title, owner, due_date,
       CAST(julianday('2026-11-11') - julianday(due_date) AS INT) AS days_overdue
FROM actions
WHERE closed_date IS NULL AND due_date < '2026-11-11'
ORDER BY days_overdue DESC;

-- 9. On-time closure rate by owner.
SELECT owner,
       COUNT(*)                                                    AS closed_actions,
       SUM(closed_date <= due_date)                                AS closed_on_time,
       ROUND(100.0 * AVG(closed_date <= due_date), 0)              AS on_time_pct,
       ROUND(AVG(julianday(closed_date) - julianday(opened_date)), 1) AS avg_days_to_close
FROM actions
WHERE closed_date IS NOT NULL
GROUP BY owner
ORDER BY on_time_pct, closed_actions DESC;

-- 10. Weekly reviewer utilization and staffing gap for each reporting team.
--     Required reviewers = work arriving / (5 days x productive hours x utilization ceiling).
WITH weekly AS (
    SELECT team,
           date(date, '-6 days', 'weekday 1')  AS week_start,
           COUNT(*)                            AS days,
           SUM(workload_hours_arrived)         AS workload_h,
           SUM(capacity_hours)                 AS capacity_h,
           AVG(scheduled_fte)                  AS scheduled_fte
    FROM reporting_daily
    GROUP BY team, date(date, '-6 days', 'weekday 1')
)
SELECT w.team, w.week_start,
       ROUND(100.0 * w.workload_h / w.capacity_h, 0)                                AS utilization_pct,
       ROUND(w.scheduled_fte, 1)                                                    AS scheduled_fte,
       ROUND(w.workload_h / (5 * p.value * u.value), 1)                             AS required_fte,
       ROUND(w.scheduled_fte - w.workload_h / (5 * p.value * u.value), 1)           AS gap_fte
FROM weekly w
JOIN assumptions p ON p.key = 'productive_hours_per_fte_day'
JOIN assumptions u ON u.key = 'target_utilization'
WHERE w.days = 7
ORDER BY gap_fte
LIMIT 10;   -- the ten weeks with the largest staffing shortfall
