# 0001: Nowcast each facility's reporting lag instead of gating on completeness

## Status
Accepted. This replaces the completeness gate that `detect()` used first.

## Context
On the morning detection runs, half of the region's hospitals have not reported yesterday yet: nightly batches arrive the next day, weekly batches up to a week later. Run on those counts, C2 caught 13 of 30 outbreaks, against 27 of 30 on the complete counts. The tail of every batch reporter's series looks like a collapse.

The first fix was a completeness gate. `fct_facility_completeness` compares today's received volume with the same weekday's median, and facilities below 80% are left out. In the year-long replay, the gate was worse than doing nothing for C3 (21 vs 29 outbreaks) and Farrington (9 vs 14). Nightly and weekly reporters are below 80% *every* morning, so the gate removed them from surveillance permanently. A region with one real-time hospital was being watched through that one hospital.

## Decision
Learn how each facility reports and correct for it:

- **The curve.** `fct_reporting_delay` (dbt) gives, per facility and weekday of the visit, the share of visits whose first message had arrived within `lag` days. It uses the facility's own visits from 30–400 days before the run date. Weekday matters: a weekly batch makes the lag depend on the day of the visit.
- **The correction.** Recent counts are divided by that share (`nowcast.py`). Days where less than 50% is expected to be in are too thin to inflate. They are held back, and the series is assessed on its last day that clears 50%. Region series are assessed on the last day all their facilities clear.
- **The alarm is still raised on the run day**, and the alert records the date the series was assessed on (`assessed_date`).

## Consequences
- **C2 detects 27/30 live**, the same as on complete retrospective counts, and C1 24/30 (22 retrospective). Detection is back to what the algorithms can do. The false-alarm rate returns to its retrospective level too: 19.9 per 100 series-weeks for C2, against 17.7.
- **Days to detection include the reporting lag.** A weekly reporter's outbreak cannot be seen before its batch arrives. Nowcasting does not pretend otherwise: it holds those days back rather than inflating an empty count.
- **The curve assumes stable reporting.** A facility that changes its feed (weekly → real-time) is mis-corrected until 30 days of the new pattern are in the window. Detecting that change point is future work. Until then, onboarding changes must reset the facility's window.
- The dbt mart and the benchmark's pandas implementation agree to 1e-6 (`pipeline_parity.delay_curve_max_abs_diff`).
