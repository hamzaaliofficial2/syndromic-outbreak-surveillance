"""Read API for epidemiologists: the day's alerts, a series behind an alert, feed completeness.

Reads the DuckDB marts built by the daily dbt run (read-only), so it never blocks the pipeline.
"""

from __future__ import annotations

from typing import Any

import duckdb
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from .classify import classify, normalize
from .pipeline import DUCKDB

app = FastAPI(title="syndromic outbreak surveillance", version="0.1.0")


def _q(sql: str, params: list | None = None) -> list[dict[str, Any]]:
    if not DUCKDB.exists():
        raise HTTPException(503, "no marts yet: run the daily pipeline")
    with duckdb.connect(str(DUCKDB), read_only=True) as con:
        cur = con.execute(sql, params or [])
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


class Complaint(BaseModel):
    text: str = Field(min_length=1, max_length=500)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok", "marts": DUCKDB.exists()}


@app.post("/classify")
def classify_one(c: Complaint) -> dict:
    return {"syndrome": classify(c.text), "normalized": normalize(c.text)}


@app.get("/alerts")
def alerts(as_of: str | None = None, algorithm: str = Query("c2", pattern="^(c1|c2|c3|farrington)$"),
           level: str | None = Query(None, pattern="^(region|facility)$")) -> dict:
    day = as_of or _q("SELECT max(as_of) AS d FROM alerts")[0]["d"]
    rows = _q("SELECT level, unit, syndrome, algorithm, assessed_date, count, statistic FROM alerts WHERE as_of = ? AND algorithm = ? "
              "AND (? IS NULL OR level = ?) ORDER BY statistic DESC", [day, algorithm, level, level])
    return {"as_of": str(day), "count": len(rows), "alerts": rows}


@app.get("/series/{level}/{unit}/{syndrome}")
def series(level: str, unit: str, syndrome: str, days: int = Query(90, ge=7, le=1500)) -> dict:
    col = {"region": "region", "facility": "facility_id"}.get(level)
    if col is None:
        raise HTTPException(422, "level must be region or facility")
    rows = _q(f"SELECT visit_date, sum(visits) AS visits FROM fct_daily_syndrome_counts WHERE {col} = ? AND syndrome = ? "
              "AND visit_date > (SELECT max(as_of) FROM fct_daily_syndrome_counts) - ?::INTEGER "
              "GROUP BY visit_date ORDER BY visit_date", [unit, syndrome, days])
    if not rows:
        raise HTTPException(404, "no such series")
    return {"level": level, "unit": unit, "syndrome": syndrome, "series": rows}


@app.get("/completeness")
def completeness(below: float = Query(0.8, ge=0, le=2)) -> dict:
    rows = _q("SELECT facility_id, visit_date, visits_received, expected_visits, completeness FROM fct_facility_completeness "
              "WHERE visit_date = as_of AND (completeness IS NULL OR completeness < ?) ORDER BY completeness", [below])
    return {"incomplete_feeds_today": rows}
