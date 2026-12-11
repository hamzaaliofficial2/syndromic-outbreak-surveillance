# syndromic-outbreak-surveillance

A syndromic surveillance pipeline of the kind health departments run on emergency-department data (CDC's NSSP, ESSENCE). Every ED visit arrives as a message with a free-text chief complaint such as "n/v/d x2 days" or "fvr/cough, denies sob". Each day the pipeline:

1. lands the day's messages in an Iceberg table;
2. classifies the complaints into syndromes;
3. counts visits per facility, region and syndrome;
4. runs outbreak detection.

The question it answers is a practical one. Detection algorithms are published with sensitivity measured on complete, retrospective counts. **On the morning they run, the counts are not complete.** Half the hospitals send their messages in nightly or weekly batches. How much detection does that cost, and what gets it back?

## Data

| | source |
|---|---|
| ILI seasonality | **Real:** CDC ILINet weighted ILI % for the 10 HHS regions, 2015–2024, via the Delphi Epidata API (`ilinet.py`). Includes the 2020 collapse and the early 2022 season. |
| ED visits | **Generated** (line-level ED data is PHI): 30 facilities, 3 per region, with ILI share following the real curves. Complaints are messy free text: abbreviations, misspellings, negations ("denies fever"), multi-symptom. |
| outbreaks | 55 injected (GI, respiratory, ILI, rash, neuro; facility-level or region-wide) with known start, end and size. 30 fall in the evaluation year (2023-07-01 → 2024-06-30). |
| late data | Each facility reports real-time, nightly or weekly. 3% of messages straggle 2–10 days. 6% of visits are re-sent with the discharge complaint. |

In total there are 4,595,322 messages. 49.6% arrive the same day, 40.2% the next day, 7.4% more than 3 days late, and the latest after 17 days.

## Pipeline

```
messages ─load(day)─> Iceberg (pyiceberg, SQLite catalog; one snapshot per day, tagged load-YYYY-MM-DD)
           ─dbt build(day)─> DuckDB reads that snapshot in place (iceberg_scan, time travel by snapshot id)
               stg_ed_visits            incremental: latest version per visit received so far
               int_visits_classified    classify_cc(): a Python UDF registered by a dbt-duckdb plugin
               fct_daily_syndrome_counts, fct_facility_completeness, fct_reporting_delay, dim_facility
               + tests: uniqueness, ranges, counts reconcile to visits
           ─detect(day)─> EARS C1/C2/C3 + Farrington-flexible -> alerts (idempotent per day)
Airflow DAG (dags/syndromic_daily.py): catchup, depends_on_past, max_active_runs=1
```

- **Each step is idempotent for its day.** The load is a no-op when the day's tag exists, dbt staging is incremental by received date, and detect replaces the day's alerts. A retry or backfill re-runs safely.
- **Timing.** The first build takes about 20 s. Each following day takes about 7 s.
- **Time travel is real time travel.** Day D's dbt run reads Iceberg *as of* the snapshot tagged for day D. Re-running an old day sees exactly the messages it saw then, not what arrived later.

### Classifier (`classify.py`)

The classifier is rule-based, with abbreviation expansion, boilerplate stripping, fuzzy spelling correction and a 3-word negation scope. It runs on 4.6 M messages with accuracy 0.982. Precision is ≥ 0.997 for every syndrome. Recall is ≥ 0.994 everywhere except injury (0.916). Most injury misses are "back pain after lifting", which genuinely sits between injury and other.

### Detectors (`detect.py`)

- **EARS C1, C2, C3.** CDC's short-baseline z-scores: 7-day baselines, C2 and C3 with a 2-day guard band.
- **Farrington-flexible.** A quasi-Poisson GLM on 7-day sums, using the same weeks of the previous 3 years, with outbreak down-weighting iterated to convergence. A single pass let a past outbreak inflate the dispersion: on the test series, the threshold was 286, against 166 after iteration and 132 when the outbreak was removed.

## Results (`reports/bench.json`)

The bench replays the evaluation year one morning at a time, with each day's counts rebuilt from the messages received *by that morning*. The pandas replay is checked against the real Iceberg + dbt pipeline in two ways:

- 0 mismatched cells out of 275,946 counts;
- the dbt delay-curve mart equals the pandas curve to 1e-6.

An outbreak counts as detected if an alarm for its syndrome fires on its region or one of its facilities between its start and end.

| strategy | C1 | C2 | C3 | Farrington | false alarms / 100 series-weeks (C2) |
|---|---|---|---|---|---|
| `final`: complete retrospective counts (what papers report; not available live) | 22/30 | **27/30** | 29/30 | 16/30 | 17.7 |
| `as_of`: counts as they stand that morning | 15/30 | **13/30** | 29/30 | 14/30 | 6.6 |
| `as_of_complete`: drop facilities whose feed is < 80% complete today | 16/30 | **16/30** | 21/30 | 9/30 | 9.8 |
| `nowcast`: divide recent counts by each facility's learned delay curve | 24/30 | **27/30** | 29/30 | 16/30 | 19.9 |

1. **Late data halves live sensitivity.** C2 goes from 27 outbreaks on retrospective counts to 13 on the counts that actually exist each morning. A batch-reporting facility's last days look like a sudden *drop*, so the rise that should trigger an alarm is not there yet. False alarms fall too, for the same reason: there is less signal of any kind.
2. **The obvious fix makes it worse for some detectors.** Gating on completeness (leave out facilities whose feed for today is under 80% of normal) recovers a little for C1 and C2, but costs C3 8 outbreaks and Farrington 5. Nightly and weekly reporters are *never* complete on the day, so the gate silently removes them from surveillance altogether.
3. **Nowcasting recovers retrospective performance, live.** The dbt mart `fct_reporting_delay` learns each facility's reporting curve per weekday from its own history: share of visits in after 0, 1, 2… days. Detection divides recent counts by that share. Days with less than half the data expected in are held back, and each series is assessed on its last trustworthy day. C2 detects 27/30 live, the same as on complete data, and C1 does slightly better (24 vs 22). The cost is the honest one: false alarms return to the retrospective level, and the alarm is raised on the run day, so detection delay includes the facility's reporting lag ([ADR 0001](docs/adr/0001-nowcast-reporting-lag-instead-of-gating.md)).
4. **C3 sees everything and floods the analyst.** It detected 29/30 in every setting, but at ~23 alarms a day for an epidemiologist to triage. Farrington is the opposite: 2 alarms a day, about half the outbreaks, median 5.5 days to detect. With nowcasting, C2 is the operating point that keeps both sensitivity and workload reasonable: 27/30 outbreaks, 7 alarms a day, median 4 days to detect ([ADR 0002](docs/adr/0002-c2-as-the-primary-alarm.md)).

By outbreak size (excess over baseline: small < 50%, medium 50–100%, large > 100%), C2 with nowcasting detects 9/9 small, 16/19 medium and 2/2 large outbreaks. With the completeness gate it detects 5/9, 10/19 and 1/2.

The first version of the bench under-counted detections. Region-wide outbreaks have no facility id (NaN), NaN is truthy in Python, and facility-level alarms were never credited to them. It is fixed in `bench.py` and noted here because it changed the conclusions: with the bug, the completeness gate looked like it helped.

## API (`api.py`, port 8610)

| endpoint | |
|---|---|
| `POST /classify` | chief complaint → syndrome |
| `GET /alerts?as_of=&algorithm=` | the day's alarms, with the date each series was assessed on |
| `GET /series/{level}/{unit}/{syndrome}` | the counts behind an alarm |
| `GET /completeness?below=0.8` | feeds that are behind today |

## Run it

```bash
uv venv -p 3.12 .venv && uv pip install -e ".[dev]"
syndromic generate                        # ILINet (cached) + 4.6 M messages -> data/
syndromic run 2023-07-01 2023-07-10       # Iceberg load -> dbt build -> detect, one day at a time
syndromic bench                           # the year-long replay above, ~12 min
syndromic serve
pytest                                    # 21 tests: classifier, detectors, as-of counts, Iceberg idempotency + time travel, nowcast
```

## Limitations

- **Synthetic visits.** The visit stream is generated. Real ED feeds have more varied complaint text and facility onboarding gaps, and some hospitals reroute their feeds.
- **Stable reporting patterns.** The delay curve assumes each facility's reporting pattern is stable over the 400-day learning window. A facility that switches from weekly to real-time needs its curve reset, and the mart has no change-point detection.
- **No spatial detection.** There are no spatial scan statistics such as SaTScan. Detection is per facility and per region only.
