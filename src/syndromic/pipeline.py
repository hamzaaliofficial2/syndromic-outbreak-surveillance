"""The daily pipeline, one function per Airflow task: load -> dbt build -> detect.

``load(day)``      append the messages received that day to Iceberg (tagged snapshot)
``transform(day)`` dbt build against that snapshot: incremental staging + classification, marts, tests
``detect(day)``    EARS and Farrington on the day's counts -> alerts table (idempotent per day)

Each step is idempotent for its day, so an Airflow retry or a backfill re-run is safe.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import duckdb
import pandas as pd

from . import lake
from .detect import ears, farrington

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("SYNDROMIC_DATA", ROOT / "data"))
DBT_DIR = ROOT / "dbt"
DUCKDB = Path(os.environ.get("SYNDROMIC_DUCKDB", DATA / "syndromic.duckdb"))
DETECT_SYNDROMES = ("ili", "gi", "resp", "rash", "neuro", "injury")
COMPLETE = 0.8


def _messages() -> pd.DataFrame:
    return pd.read_parquet(DATA / "visits.parquet")


def load(day: str | pd.Timestamp) -> int:
    """Append messages received on ``day``. On an empty table, bulk-load everything received
    earlier first (the history the detectors need), as one snapshot tagged the day before."""
    day = pd.Timestamp(day)
    t = lake.table(lake.catalog(DATA / "warehouse"))
    msgs = _messages()
    if not any(name.startswith("load-") for name in t.metadata.refs):
        lake.load_day(t, msgs[msgs["received_date"] < day], day - pd.Timedelta(days=1))
        t = t.refresh()
    return lake.load_day(t, msgs[msgs["received_date"] == day], day)


def transform(day: str | pd.Timestamp, full_refresh: bool = False) -> dict:
    from dbt.cli.main import dbtRunner

    day = pd.Timestamp(day)
    t = lake.table(lake.catalog(DATA / "warehouse"))
    ref = t.metadata.refs[f"load-{day.date()}"]
    dbt_vars = {"as_of": str(day.date()), "iceberg_metadata": t.metadata_location.removeprefix("file://"),
                "snapshot_id": ref.snapshot_id}
    os.environ["SYNDROMIC_DUCKDB"] = str(DUCKDB)
    args = ["build", "--project-dir", str(DBT_DIR), "--profiles-dir", str(DBT_DIR), "--vars", json.dumps(dbt_vars),
            "--quiet"]
    if full_refresh:
        args.append("--full-refresh")
    res = dbtRunner().invoke(args)
    if not res.success:
        raise RuntimeError(f"dbt build failed for {day.date()}: {res.exception}")
    return {"as_of": str(day.date()), "nodes": len(res.result), "snapshot_id": ref.snapshot_id}


def series(counts: pd.DataFrame, completeness: pd.DataFrame | None = None) -> dict[tuple[str, str, str], pd.Series]:
    """Daily count series per (level, unit, syndrome). With ``completeness``, region series sum only
    facilities whose feed is complete for the run date, and incomplete facilities are skipped."""
    c = counts[counts["syndrome"].isin(DETECT_SYNDROMES)]
    if completeness is not None:
        ok = set(completeness.loc[completeness["completeness"] >= COMPLETE, "facility_id"])
        c = c[c["facility_id"].isin(ok)]
    out = {}
    for (fac, syn), g in c.groupby(["facility_id", "syndrome"]):
        out[("facility", fac, syn)] = g.set_index("visit_date")["visits"].sort_index()
    for (reg, syn), g in c.groupby(["region", "syndrome"]):
        out[("region", reg, syn)] = g.groupby("visit_date")["visits"].sum().sort_index()
    return out


def run_detectors(ser: dict, day: pd.Timestamp) -> pd.DataFrame:
    """``ser`` values are a series (assessed on ``day``) or (series, day it can be assessed on)."""
    rows = []
    for (level, unit, syn), item in ser.items():
        s, at = item if isinstance(item, tuple) else (item, day)
        s.index = pd.to_datetime(s.index)
        e = ears(s, at)
        f = farrington(s, at)
        for algo, alarm, stat in (("c1", e["c1_alarm"], e["c1"]), ("c2", e["c2_alarm"], e["c2"]),
                                  ("c3", e["c3_alarm"], e["c3"]), ("farrington", f["alarm"], f["count"] - f["upper"])):
            if alarm:
                rows.append({"as_of": day, "assessed_date": at, "level": level, "unit": unit, "syndrome": syn, "algorithm": algo,
                             "count": e["count"] if algo != "farrington" else f["count"], "statistic": round(float(stat), 3)})
    return pd.DataFrame(rows, columns=["as_of", "assessed_date", "level", "unit", "syndrome", "algorithm", "count", "statistic"])


def delay_curve_from_mart(con) -> pd.DataFrame:
    d = con.execute("SELECT facility_id, dow, lag, share_received FROM fct_reporting_delay").df()
    return d.pivot_table(index=["facility_id", "dow"], columns="lag", values="share_received").sort_index()


def detect(day: str | pd.Timestamp, strategy: str = "nowcast") -> int:
    """Run the detectors for ``day`` and replace that day's rows in ``alerts``.

    ``nowcast`` (default): recent counts divided by each facility's learned reporting-delay curve,
    each series assessed on its last day with >= 50% of visits expected in (see nowcast.py and
    the benchmark: it detects as many outbreaks live as the retrospective counts do).
    ``complete``: the earlier completeness gate, kept for comparison. ``raw``: counts as they are.
    """
    from .nowcast import nowcast_series

    day = pd.Timestamp(day)
    with duckdb.connect(str(DUCKDB)) as con:
        counts = con.execute("SELECT visit_date, region, facility_id, syndrome, visits FROM fct_daily_syndrome_counts").df()
        if strategy == "nowcast":
            ser = nowcast_series(counts, day, delay_curve_from_mart(con), DETECT_SYNDROMES)
        elif strategy == "complete":
            comp = con.execute("SELECT facility_id, completeness FROM fct_facility_completeness WHERE visit_date = ?",
                               [day.date()]).df()
            ser = series(counts, comp)
        elif strategy == "raw":
            ser = series(counts)
        else:
            raise ValueError(strategy)
        alerts = run_detectors(ser, day)
        con.execute("CREATE TABLE IF NOT EXISTS alerts (as_of DATE, assessed_date DATE, level VARCHAR, unit VARCHAR, "
                    "syndrome VARCHAR, algorithm VARCHAR, count DOUBLE, statistic DOUBLE)")
        con.execute("DELETE FROM alerts WHERE as_of = ?", [day.date()])          # idempotent re-run
        if len(alerts):
            con.register("new_alerts", alerts)
            con.execute("INSERT INTO alerts SELECT CAST(as_of AS DATE), CAST(assessed_date AS DATE), level, unit, syndrome, "
                        "algorithm, count, statistic FROM new_alerts")
    return len(alerts)
