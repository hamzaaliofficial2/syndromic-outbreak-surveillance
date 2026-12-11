"""Nowcasting the reporting lag instead of gating on completeness.

Each facility reports on its own rhythm: real-time, a nightly batch, a weekly batch, plus stragglers.
The share of a day's visits that has arrived ``lag`` days later is stable per facility and weekday,
so it can be learned from history:

    F[facility, weekday of visit, lag] = P(first message received within ``lag`` days)

On a run day, a recent count that has had ``lag`` days to arrive is divided by F. A day with
``F < MIN_F`` is too incomplete to inflate reliably (a weekly reporter on day 0 has F = 0), so it is
left out, and that series is assessed on its last day with ``F >= MIN_F``. The alarm is still
dated on the run day. Days to detection therefore include the reporting lag the system really has.

Region series sum the nowcast of their facilities, up to the last date that every facility covers.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

MAX_LAG = 21
MIN_F = 0.5


def delay_curve(first_messages: pd.DataFrame) -> pd.DataFrame:
    """``first_messages``: one row per visit (version 1) with facility_id, visit_date, received_date.

    Returns F indexed by (facility_id, dow) with columns 0..MAX_LAG (cumulative share received).
    """
    m = first_messages
    lag = (m["received_date"] - m["visit_date"]).dt.days.clip(upper=MAX_LAG + 1)
    df = pd.DataFrame({"facility_id": m["facility_id"].to_numpy(), "dow": m["visit_date"].dt.dayofweek.to_numpy(),
                       "lag": lag.to_numpy()})
    pmf = df.groupby(["facility_id", "dow"])["lag"].value_counts(normalize=True).unstack(fill_value=0.0)
    pmf = pmf.reindex(columns=range(MAX_LAG + 2), fill_value=0.0)
    return pmf.cumsum(axis=1).loc[:, list(range(MAX_LAG + 1))]


def nowcast_series(counts: pd.DataFrame, day: pd.Timestamp, curve: pd.DataFrame, syndromes: tuple[str, ...]
                   ) -> dict[tuple[str, str, str], tuple[pd.Series, pd.Timestamp]]:
    """Series per (level, unit, syndrome), each with the day it can be assessed on."""
    c = counts[counts["syndrome"].isin(syndromes)].copy()
    c["visit_date"] = pd.to_datetime(c["visit_date"])
    c["lag"] = (day - c["visit_date"]).dt.days
    recent = c["lag"] <= MAX_LAG
    f = np.ones(len(c))
    idx = pd.MultiIndex.from_arrays([c.loc[recent, "facility_id"], c.loc[recent, "visit_date"].dt.dayofweek])
    f_rec = curve.reindex(idx).to_numpy()
    f[recent.to_numpy()] = f_rec[np.arange(len(f_rec)), c.loc[recent, "lag"].to_numpy()] if len(f_rec) else []
    c["f"] = np.nan_to_num(f, nan=1.0)
    c["est"] = c["visits"] / c["f"].clip(lower=MIN_F)

    # last assessable date per facility: the latest date whose F (for that weekday) is >= MIN_F
    ends = {}
    for fac, g in curve.groupby(level="facility_id"):
        ok = [day - pd.Timedelta(days=lag) for lag in range(MAX_LAG + 1)
              if g.loc[(fac, (day - pd.Timedelta(days=lag)).dayofweek)][lag] >= MIN_F]
        ends[fac] = max(ok) if ok else day - pd.Timedelta(days=MAX_LAG)

    out: dict[tuple[str, str, str], tuple[pd.Series, pd.Timestamp]] = {}
    c = c[c["visit_date"] <= c["facility_id"].map(ends)]
    for (fac, syn), g in c.groupby(["facility_id", "syndrome"]):
        out[("facility", fac, syn)] = (g.set_index("visit_date")["est"].sort_index(), ends[fac])
    region_end = c.groupby("region")["facility_id"].agg(lambda s: min(ends[x] for x in set(s)))
    for (reg, syn), g in c.groupby(["region", "syndrome"]):
        end = region_end[reg]
        s = g[g["visit_date"] <= end].groupby("visit_date")["est"].sum().sort_index()
        out[("region", reg, syn)] = (s, end)
    return out
