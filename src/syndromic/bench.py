"""Benchmark: a year of daily detection, replayed as-of each morning. Writes reports/bench.json.

For each day of the evaluation year (2023-07-01 .. 2024-06-30), counts are rebuilt from the
messages received *by that day* (latest version per visit as known then). Running dbt 366 times
would take ~45 minutes, so the replay computes the same as-of counts in pandas. ``pipeline_parity``
proves the two agree cell for cell on days run through the real pipeline (Iceberg time travel +
dbt).

Detection strategies:
* ``final``          - complete, retrospective counts: the number papers report, unavailable live;
* ``as_of``          - what had arrived by the morning: recent days are missing late facilities;
* ``as_of_complete`` - as_of, but series only include facilities whose feed for the day is
                       >= 80% complete (completeness measured from data, as the dbt mart does);
* ``nowcast``        - as_of, with recent counts divided by each facility's learned reporting-delay
                       curve, each series assessed on its last day with >= 50% expected arrival
                       (``nowcast.py``). The curve is learned from history before the evaluation year.

Scoring per injected outbreak: detected if an alarm for its syndrome fires on its region series
or on one of its facilities' series between its start and end; days to detection from start.
False alarms: alarms on series and days with no outbreak of that syndrome in that region (within
7 days of one), per 100 series-weeks, plus the number of alarms an epidemiologist triages per day.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .classify import classify
from .detect import ears, farrington
from .nowcast import delay_curve, nowcast_series
from .pipeline import COMPLETE, DATA, DETECT_SYNDROMES, DUCKDB, series

EVAL = ("2023-07-01", "2024-06-30")
ALGOS = ("c1", "c2", "c3", "farrington")
WINDOW_DAYS = 40          # recent visit dates rebuilt as-of; older dates are complete by then


def _versions() -> pd.DataFrame:
    v = pd.read_parquet(DATA / "visits.parquet")
    labels = {t: classify(t) for t in v["chief_complaint"].unique()}
    v["pred"] = v["chief_complaint"].map(labels)
    return v[["visit_id", "version", "facility_id", "region", "visit_date", "received_date", "pred"]]


def _counts(v: pd.DataFrame) -> pd.DataFrame:
    latest = v.sort_values("version").drop_duplicates("visit_id", keep="last")
    return (latest.groupby(["visit_date", "region", "facility_id", "pred"]).size()
            .rename("visits").reset_index().rename(columns={"pred": "syndrome"}))


def as_of_counts(v: pd.DataFrame, final_old: pd.DataFrame, day: pd.Timestamp) -> pd.DataFrame:
    lo = day - pd.Timedelta(days=WINDOW_DAYS)
    recent = _counts(v[(v["visit_date"] >= lo) & (v["received_date"] <= day)])
    return pd.concat([final_old[final_old["visit_date"] < lo], recent], ignore_index=True)


def completeness(c: pd.DataFrame, day: pd.Timestamp) -> pd.DataFrame:
    """Same definition as dbt's fct_facility_completeness, for the run date only."""
    daily = c.groupby(["facility_id", "visit_date"])["visits"].sum().reset_index()
    base = daily[(daily["visit_date"] >= day - pd.Timedelta(days=77)) & (daily["visit_date"] <= day - pd.Timedelta(days=21))
                 & (daily["visit_date"].dt.dayofweek == day.dayofweek)]
    exp = base.groupby("facility_id")["visits"].median()
    got = daily[daily["visit_date"] == day].set_index("facility_id")["visits"]
    return pd.DataFrame({"facility_id": exp.index, "completeness": (got.reindex(exp.index).fillna(0) / exp).to_numpy()})


def _alarms(ser: dict, day: pd.Timestamp) -> list[tuple]:
    out = []
    for (level, unit, syn), s in ser.items():
        e = ears(s, day)
        f = farrington(s, day)
        for algo, hit in (("c1", e["c1_alarm"]), ("c2", e["c2_alarm"]), ("c3", e["c3_alarm"]), ("farrington", f["alarm"])):
            if hit:
                out.append((day, level, unit, syn, algo))
    return out


def _alarms_at(ser: dict, day: pd.Timestamp) -> list[tuple]:
    """Each series assessed on its own last reliable day; the alarm is raised on the run day."""
    out = []
    for (level, unit, syn), (s, end) in ser.items():
        e = ears(s, end)
        f = farrington(s, end)
        for algo, hit in (("c1", e["c1_alarm"]), ("c2", e["c2_alarm"]), ("c3", e["c3_alarm"]), ("farrington", f["alarm"])):
            if hit:
                out.append((day, level, unit, syn, algo))
    return out


def _false_alarms(a: pd.DataFrame, obs: pd.DataFrame) -> int:
    if a.empty:
        return 0
    a = a.reset_index(drop=True).assign(
        region=lambda d: np.where(d["level"] == "region", d["unit"], d["unit"].str.rsplit("-", n=1).str[0]), aid=lambda d: d.index)
    m = a.merge(obs[["syndrome", "region", "start", "end"]], on=["syndrome", "region"], how="inner")
    near = m[(m["start"] - pd.Timedelta(days=7) <= m["day"]) & (m["end"] + pd.Timedelta(days=7) >= m["day"])]["aid"].unique()
    return int(len(a) - len(near))


def score(alarms: pd.DataFrame, obs: pd.DataFrame, n_series: int, n_days: int, with_fa: bool = True) -> dict:
    res = {}
    ev = obs[obs["in_evaluation"]]
    for algo in ALGOS:
        a = alarms[alarms["algorithm"] == algo]
        detected, delays = 0, []
        for ob in ev.itertuples():
            local = isinstance(ob.facility_id, str)          # region-wide outbreaks have facility_id NaN
            units = {("region", ob.region)} | ({("facility", ob.facility_id)} if local else
                                               {("facility", f"{ob.region}-f{k}") for k in (1, 2, 3)})
            in_unit = np.array([(lv, u) in units for lv, u in zip(a["level"], a["unit"], strict=True)], dtype=bool)
            hit = a[(a["syndrome"] == ob.syndrome) & (a["day"] >= ob.start) & (a["day"] <= ob.end) & in_unit]
            if len(hit):
                detected += 1
                delays.append(int((hit["day"].min() - ob.start).days))
        # false alarms: no outbreak of that syndrome in that region within 7 days
        fa = _false_alarms(a, obs) if with_fa else 0
        res[algo] = {"outbreaks_detected": f"{detected}/{len(ev)}", "sensitivity": round(detected / len(ev), 3),
                     "median_days_to_detect": float(np.median(delays)) if delays else None,
                     "false_alarms_per_100_series_weeks": round(100 * fa / (n_series * n_days / 7), 2),
                     "alarms_to_triage_per_day": round(len(a) / n_days, 1)}
    return res


def parity(v: pd.DataFrame, final_old: pd.DataFrame) -> dict:
    """Compare the replay's as-of counts with the dbt mart built from Iceberg time travel."""
    if not DUCKDB.exists():
        return {"checked": False}
    with duckdb.connect(str(DUCKDB), read_only=True) as con:
        mart = con.execute("SELECT visit_date, facility_id, syndrome, visits, as_of FROM fct_daily_syndrome_counts").df()
    day = pd.Timestamp(mart["as_of"].iloc[0])
    mine = as_of_counts(v, final_old, day)
    a = mart.assign(visit_date=pd.to_datetime(mart["visit_date"])).set_index(["visit_date", "facility_id", "syndrome"])["visits"]
    b = mine.set_index(["visit_date", "facility_id", "syndrome"])["visits"]
    j = pd.concat([a.rename("dbt"), b.rename("replay")], axis=1).fillna(0)
    out = {"checked": True, "as_of": str(day.date()), "cells": len(j), "mismatched_cells": int((j["dbt"] != j["replay"]).sum())}
    # the dbt delay-curve mart (production nowcast) vs the pandas curve, same window
    from .pipeline import delay_curve_from_mart

    with duckdb.connect(str(DUCKDB), read_only=True) as con:
        mart_curve = delay_curve_from_mart(con)
    f = v.groupby(["visit_id", "facility_id", "visit_date"], as_index=False)["received_date"].min()
    f = f[(f["visit_date"] >= day - pd.Timedelta(days=400)) & (f["visit_date"] <= day - pd.Timedelta(days=30))]
    mine_curve = delay_curve(f).reindex(index=mart_curve.index, columns=mart_curve.columns)
    out["delay_curve_max_abs_diff"] = round(float(np.abs(mart_curve.to_numpy() - mine_curve.to_numpy()).max()), 6)
    return out


def main(out: str = "reports/bench.json") -> dict:
    t0 = time.perf_counter()
    v = _versions()
    obs = pd.read_parquet(DATA / "outbreaks.parquet")
    final = _counts(v)
    days = pd.date_range(*EVAL, freq="D")
    alarms = {k: [] for k in ("final", "as_of", "as_of_complete", "nowcast")}
    first = v[(v["version"] == 1) & (v["visit_date"] < pd.Timestamp(EVAL[0]) - pd.Timedelta(days=30))]
    curve = delay_curve(first)
    n_series = 0
    final_series = series(final)
    for s in final_series.values():
        s.index = pd.to_datetime(s.index)
    for day in days:
        cur = as_of_counts(v, final, day)
        comp = completeness(cur, day)
        variants = {"final": final_series, "as_of": series(cur),
                    "as_of_complete": series(cur, comp.assign(completeness=comp["completeness"]))}
        n_series = max(n_series, len(variants["final"]))
        for k, ser in variants.items():
            for s in ser.values():
                s.index = pd.to_datetime(s.index)
            alarms[k] += _alarms(ser, day)
        alarms["nowcast"] += _alarms_at(nowcast_series(cur, day, curve, DETECT_SYNDROMES), day)
    cols = ["day", "level", "unit", "syndrome", "algorithm"]
    report = {"evaluation": {"days": len(days), "series": n_series, "outbreaks": int(obs["in_evaluation"].sum()),
                             "syndromes": list(DETECT_SYNDROMES), "complete_threshold": COMPLETE},
              "classifier": _classifier_report(v),
              "reporting_delay": _delay_report(v),
              "strategies": {k: score(pd.DataFrame(a, columns=cols), obs, n_series, len(days)) for k, a in alarms.items()},
              "pipeline_parity": parity(v, final)}
    report["by_outbreak_size"] = {k: _by_size(pd.DataFrame(alarms[k], columns=cols), obs) for k in ("final", "as_of_complete", "nowcast")}
    pd.concat([pd.DataFrame(a, columns=cols).assign(strategy=k) for k, a in alarms.items()]).to_parquet(
        Path(out).parent / "alarms.parquet")
    report["bench_seconds"] = round(time.perf_counter() - t0, 1)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(report, indent=2, default=str))
    return report


def _classifier_report(v: pd.DataFrame) -> dict:
    truth = pd.read_parquet(DATA / "visits.parquet", columns=["visit_id", "version", "syndrome"])
    m = v.merge(truth, on=["visit_id", "version"])
    per = {}
    for s in ("ili", "gi", "resp", "rash", "neuro", "injury", "other"):
        tp = int(((m["pred"] == s) & (m["syndrome"] == s)).sum())
        per[s] = {"precision": round(tp / max(int((m["pred"] == s).sum()), 1), 4),
                  "recall": round(tp / max(int((m["syndrome"] == s).sum()), 1), 4)}
    return {"messages": len(m),
            "accuracy": round(float((m["pred"] == m["syndrome"]).mean()), 4), "per_syndrome": per}


def _delay_report(v: pd.DataFrame) -> dict:
    first = v[v["version"] == 1]
    d = (first["received_date"] - first["visit_date"]).dt.days
    return {"same_day": round(float((d == 0).mean()), 3), "next_day": round(float((d == 1).mean()), 3),
            "over_3_days": round(float((d > 3).mean()), 3), "max_days": int(d.max()),
            "resent_versions": int((v["version"] == 2).sum())}


def _by_size(alarms: pd.DataFrame, obs: pd.DataFrame) -> dict:
    ev = obs[obs["in_evaluation"]].copy()
    ev["excess_ratio"] = ev["extra_cases"] / (ev["baseline_per_day"] * ev["days"])
    ev["size"] = pd.cut(ev["excess_ratio"], [0, 0.5, 1.0, np.inf], labels=["small", "medium", "large"])
    out = {}
    for algo in ALGOS:
        a = alarms[alarms["algorithm"] == algo]
        out[algo] = {}
        for size, g in ev.groupby("size", observed=True):
            sub = score(a, g.assign(in_evaluation=True), 1, 1, with_fa=False)[algo]
            out[algo][str(size)] = sub["outbreaks_detected"]
    return out
