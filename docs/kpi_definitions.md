# KPI definitions

Every KPI on the Scorecard tab has one owner, one formula, and one data source, so two people calculating it get the same number. Targets live in the `kpi_targets` table. All values are synthetic.

Status rules: **On target** meets the target. **Watch** misses it by no more than 5% of the target. **Off target** misses it by more.

| KPI | Target | Owner | Formula | Source | Caveats |
|---|---|---|---|---|---|
| Lab turnaround within target | at least 95% | Lab operations manager | Samples that pass the run check within 192 h of receipt, divided by samples that completed | `samples.tat_hours` | Excludes samples stopped as Failed QC. The 192 h target can be changed in the sidebar |
| Report turnaround within target | at least 95% | Reporting manager | Cases signed out within 72 h of passing the run check, divided by completed samples | `samples.report_tat_hours` | Weekends have no review capacity, so a Friday afternoon case waits until Monday |
| Total turnaround within target | at least 95% | Lab operations manager | Cases signed out within 264 h of receipt, divided by completed samples | `samples.total_tat_hours` | Lab delay and reporting delay both count |
| Right first time | at least 92% | Lab operations manager | Samples with no repeated QC gate, divided by all samples | `samples.repeated_gates` | A sample that fails a gate twice counts as not right first time |
| Failed QC | at most 1% | Quality manager | Samples stopped after failing a gate twice, divided by all samples | `samples.final_status` | |
| Reporting backlog (average) | at most 40 hours | Reporting manager | Average over weekdays of the review hours waiting at the end of the day, summed across reporting teams | `reporting_daily.backlog_hours` | Uses the selected date range |
| Reporting utilization | at most 85% | Reporting manager | Review hours arriving divided by reviewer hours available | `reporting_daily` | Weekend arrivals add work but no capacity, so weekly figures run slightly high |
| Corrective actions closed on time | at least 80% | Process manager | Closed actions with a close date on or before the due date, divided by all closed actions | `actions` | Open overdue actions are not counted until they close, so also watch the overdue count |
| Median detection delay | at most 3 days | Quality manager | Median days from the first control signal to the date an incident was logged | `incidents`, control chart rules | The first signal is found by the same pattern rules as the alert strip |

## How the numbers are used

- **Weekly:** the scorecard feeds the weekly update drafted in the dashboard.
- **Monthly:** the owners review off-target KPIs and decide whether to open a corrective action.
- **Quarterly:** targets are reviewed against capacity and customer commitments.
