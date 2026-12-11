"""Iceberg lake for ED visit messages: one append (snapshot) per daily load, tagged by load date.

Each morning's load is a new snapshot tagged ``load-YYYY-MM-DD``. That makes "what did we know on
day D" a time-travel read of tag D. It is how the benchmark evaluates detection as it would have
run, not on the complete data that only exists weeks later. Late visits and re-sent visit
versions are ordinary appends. ``stg_ed_visits`` in dbt keeps the latest version per visit.

Catalog: pyiceberg's SQL catalog on SQLite with a local warehouse directory. The same code works
against a REST/Glue catalog and S3 by changing the catalog properties.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pyarrow as pa
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.table import Table
from pyiceberg.transforms import MonthTransform

NS = "raw"
TABLE = f"{NS}.ed_visits"
SCHEMA = pa.schema([
    pa.field("visit_id", pa.string(), nullable=False),
    pa.field("version", pa.int32(), nullable=False),
    pa.field("facility_id", pa.string(), nullable=False),
    pa.field("region", pa.string(), nullable=False),
    pa.field("visit_date", pa.date32(), nullable=False),
    pa.field("received_date", pa.date32(), nullable=False),
    pa.field("age_band", pa.string()),
    pa.field("chief_complaint", pa.string()),
])


def catalog(warehouse: str | Path = "data/warehouse") -> SqlCatalog:
    wh = Path(warehouse).resolve()
    wh.mkdir(parents=True, exist_ok=True)
    return SqlCatalog("syndromic", uri=f"sqlite:///{wh}/catalog.db", warehouse=f"file://{wh}")


def table(cat: SqlCatalog, recreate: bool = False) -> Table:
    cat.create_namespace_if_not_exists(NS)
    if recreate and cat.table_exists(TABLE):
        cat.drop_table(TABLE)
    if cat.table_exists(TABLE):
        return cat.load_table(TABLE)
    t = cat.create_table(TABLE, schema=SCHEMA)
    with t.update_spec() as spec:
        spec.add_field("visit_date", MonthTransform(), "visit_month")
    return cat.load_table(TABLE)


def _arrow(df: pd.DataFrame) -> pa.Table:
    d = df.assign(visit_date=pd.to_datetime(df["visit_date"]).dt.date,
                  received_date=pd.to_datetime(df["received_date"]).dt.date,
                  version=df["version"].astype("int32"))
    return pa.Table.from_pandas(d[[f.name for f in SCHEMA]], schema=SCHEMA, preserve_index=False)


def load_day(t: Table, batch: pd.DataFrame, load_date: pd.Timestamp) -> int:
    """Append one day's received messages as a snapshot and tag it. Idempotent per load date."""
    tag = f"load-{load_date.date()}"
    if t.metadata.refs.get(tag):
        return t.metadata.refs[tag].snapshot_id          # already loaded: re-runs are no-ops
    t.append(_arrow(batch), snapshot_properties={"load_date": str(load_date.date()), "rows": str(len(batch))})
    t = t.refresh()
    sid = t.current_snapshot().snapshot_id
    t.manage_snapshots().create_tag(sid, tag).commit()
    return sid


def as_of(t: Table, load_date: pd.Timestamp) -> pa.Table:
    """Everything that had arrived by the end of ``load_date`` (time travel to that day's tag)."""
    ref = t.refresh().metadata.refs.get(f"load-{load_date.date()}")
    if ref is None:
        raise KeyError(f"no load tagged for {load_date.date()}")
    return t.scan(snapshot_id=ref.snapshot_id).to_arrow()
