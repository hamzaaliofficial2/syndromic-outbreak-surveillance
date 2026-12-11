"""dbt-duckdb plugin: registers the chief-complaint classifier as a vectorised DuckDB UDF.

dbt models stay SQL (``classify_cc(chief_complaint)``) while the classifier stays one tested
Python function shared with the benchmark. The UDF receives Arrow arrays and classifies each
distinct complaint once.
"""

from __future__ import annotations

import pyarrow as pa
from dbt.adapters.duckdb.plugins import BasePlugin

from .classify import classify


def _classify_arrow(texts: pa.Array) -> pa.Array:
    values = texts.to_pylist()
    labels = {t: classify(t) for t in set(values) if t is not None}
    return pa.array([labels.get(t, "other") if t is not None else None for t in values], type=pa.string())


class Plugin(BasePlugin):
    def configure_connection(self, conn):
        conn.create_function("classify_cc", _classify_arrow, ["VARCHAR"], "VARCHAR", type="arrow",
                             side_effects=False)
