"""Daily syndromic surveillance run: load the day's ED messages -> dbt build -> detect.

* catchup + max_active_runs=1 + depends_on_past: days run in order, because dbt staging is
  incremental and day D's detection must see exactly the messages received by day D.
* Every task is idempotent for its logical date: a retry or a cleared backfill re-runs safely
  (the Iceberg load is a no-op if that day's tag exists; alerts for the day are replaced).
* The task bodies live in the package (syndromic.pipeline), so they are unit-tested and the
  benchmark exercises the same code without Airflow.
"""

from __future__ import annotations

from datetime import datetime, timedelta

try:  # Airflow 3
    from airflow.sdk import dag, task
except ImportError:  # Airflow 2.x
    from airflow.decorators import dag, task


@dag(
    dag_id="syndromic_daily",
    schedule="@daily",
    start_date=datetime(2023, 7, 1),
    end_date=datetime(2024, 6, 30),
    catchup=True,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5), "depends_on_past": True},
    tags=["surveillance", "iceberg", "dbt"],
    doc_md=__doc__,
)
def syndromic_daily():
    @task
    def load(ds: str | None = None) -> int:
        from syndromic.pipeline import load as load_day

        return load_day(ds)

    @task
    def transform(snapshot_id: int, ds: str | None = None) -> dict:
        from syndromic.pipeline import transform as dbt_build

        return dbt_build(ds)

    @task
    def detect(_: dict, ds: str | None = None) -> int:
        from syndromic.pipeline import detect as run_detection

        return run_detection(ds)

    detect(transform(load()))


syndromic_daily()
