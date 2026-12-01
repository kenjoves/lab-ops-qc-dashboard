# Project charter: SEQ-03 sequencer remediation

Synthetic example based on incident INC-004 in the dashboard. Names are roles, and the figures come from the simulated data as of 11 Nov 2026.

## Problem

SEQ-03's Q30 base quality has fallen steadily since September. The daily mean was 91.9% in the baseline period (SD 0.42) and 85.8% on 5 Nov. The run check pass limit is 85%, so the instrument is close to failing every run it handles. SEQ-03 performs about 26% of all run checks.

A sustained control signal first appeared on 13 Sep. The incident was logged on 16 Oct, 33 days later. The service visit (action A-401) was due on 23 Oct and is 19 days overdue.

## Why it matters

- Since the first signal, 588 run checks ran on SEQ-03 and 24 failed. In the week of 2 Nov, 12 of 62 checks failed (about 19%).
- Each failed check repeats sequencing, which adds about 24 hours of turnaround per sample.
- Estimated delay so far is about 580 sample-hours, and it grows each week the fault continues.
- At the recent decline of roughly 0.6 points a week, the weekly mean could reach the pass limit within about two weeks. This is an estimate and should be rechecked as new data arrives.

## Objectives and success measures

| Objective | Measure | Target |
|---|---|---|
| Restore SEQ-03 quality | Daily mean Q30, 14 days after repair | Within 2 SD of the baseline (about 91.1% or higher) |
| Stop the failures | Run check fail rate on SEQ-03, 28 days after repair | At or below the other sequencers' rate |
| Catch the next drift sooner | Median detection delay across incidents | At most 3 days |

## Scope

In scope: SEQ-03 diagnosis and service, interim routing of samples to other sequencers, and a daily review of control charts.

Out of scope: replacing the sequencer fleet, changing the run check pass limit, and re-running data from completed samples.

## Deliverables

1. Confirmed root cause from the vendor field-service report.
2. Completed service visit and a passing verification run.
3. Interim plan for moving samples off SEQ-03, with a check that the other three sequencers can absorb the volume.
4. Daily control chart review in the lab huddle (action A-402, closed).
5. Effectiveness check at 14 and 28 days, reported in the weekly update.

## Roles

| Role | Responsibility |
|---|---|
| Sequencing lead | Accountable for the service visit and the repair outcome |
| Equipment engineer | Coordinates with the vendor and verifies the repair |
| Lab operations manager | Decides on routing samples away from SEQ-03 |
| Quality manager | Signs off the effectiveness check |
| Process manager | Runs the project plan, tracks actions to closure, and sends stakeholder updates |
| Reporting manager | Informed, because repeats delay sign-out |

## Plan

| When | Milestone |
|---|---|
| Day 0 | Charter agreed. Vendor visit date confirmed or escalated |
| By day 5 | Interim routing decision made |
| Visit date | Service completed and verification run passed |
| Visit + 14 days | First effectiveness check |
| Visit + 28 days | Final check and incident closed |

## Communication

- Weekly update to lab and reporting leads, drafted from the dashboard, covering status, risk, and the next actions due.
- Escalation to the lab director if the vendor visit is not confirmed within 5 days or if the daily mean falls below 85.5%.
- Action owners are contacted before each due date, not after it.

## Risks

| Risk | Response |
|---|---|
| Repair is delayed again | Escalate through vendor management and keep interim routing in place |
| Other sequencers cannot absorb the volume | Check capacity first, and prioritize STAT samples |
| The fault returns after repair | Keep the control chart rules active and extend monitoring to 8 weeks |
| Rerouting slows turnaround | Track lab turnaround daily during rerouting |

## Assumptions

Vendor service can be scheduled within two weeks. The Q30 decline is a hardware issue and not a reagent or sample problem, which the vendor report should confirm.
