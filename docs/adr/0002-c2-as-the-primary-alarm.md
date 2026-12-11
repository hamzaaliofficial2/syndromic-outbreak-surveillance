# 0002: EARS C2 is the alarm an analyst triages; C3 and Farrington are context

## Status
Accepted

## Context
All four detectors run on every series every day. Their operating points with nowcasting, over the evaluation year (240 series, 30 outbreaks):

| detector | outbreaks detected | median days to detect | alarms per day to triage |
|---|---|---|---|
| C1 | 24 | 3 | 6.9 |
| C2 | 27 | 4 | 7.3 |
| C3 | 29 | 2 | 23.1 |
| Farrington | 16 | 5.5 | 2.1 |

A county epidemiologist can follow up a handful of signals a day. C3 is the most sensitive and fastest, but at 23 alarms a day most of them get ignored, and that is the same as not having them. Farrington is quiet and well-calibrated for seasonal series but slow, and it misses about half of the outbreaks. Its strength is long seasonal baselines, which short facility-level outbreaks do not need.

## Decision
- **C2 alarms go to the triage queue.** `/alerts` returns C2 by default.
- **C3 and Farrington are shown as context on the same series.** "C3 has been elevated for 3 days" or "Farrington agrees" raise or lower the priority of a C2 alarm. They do not page anyone on their own.

## Consequences
- 27 of 30 outbreaks reach the queue, at about 7 alarms a day.
- The 3 outbreaks C2 misses are all medium-sized (excess 50–100% over baseline). Combining "C2 or a Farrington alarm on a region series" is the next thing to evaluate.
- The thresholds are CDC's defaults. Tuning them per syndrome against the analyst's real follow-up capacity needs real outcome data, not a simulation.
