"""Real seasonal baseline: CDC ILINet weighted ILI % by HHS region, via the Delphi Epidata API.

The ED visit generator uses these curves to shape the influenza-like-illness share of visits per
region and week, so the baseline has real seasons (including the 2020 collapse and the early
2022 season) rather than a sine wave. Cached to data/ilinet.parquet after the first call.
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

import pandas as pd

API = "https://api.delphi.cmu.edu/epidata/fluview/"
REGIONS = [f"hhs{i}" for i in range(1, 11)]


def fetch(first: int = 201540, last: int = 202439, cache: str | Path = "data/ilinet.parquet") -> pd.DataFrame:
    cache = Path(cache)
    if cache.exists():
        return pd.read_parquet(cache)
    url = f"{API}?regions={','.join(REGIONS)}&epiweeks={first}-{last}"
    with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310 - fixed public https endpoint
        payload = json.load(r)
    if payload.get("result") != 1:
        raise RuntimeError(f"Delphi API: {payload.get('message')}")
    df = pd.DataFrame(payload["epidata"])[["region", "epiweek", "wili", "num_patients"]]
    df["week_start"] = df["epiweek"].map(_epiweek_start)
    cache.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(cache, index=False)
    return df


def _epiweek_start(epiweek: int) -> pd.Timestamp:
    """MMWR week -> its Sunday. Week 1 is the week containing Jan 4 (Sunday-start weeks)."""
    year, week = divmod(int(epiweek), 100)
    jan4 = pd.Timestamp(year=year, month=1, day=4)
    week1_sunday = jan4 - pd.Timedelta(days=(jan4.dayofweek + 1) % 7)
    return week1_sunday + pd.Timedelta(weeks=week - 1)


def daily_ili_share(df: pd.DataFrame) -> pd.DataFrame:
    """Weekly wILI % -> a daily share of ED visits per region (linear interpolation between weeks)."""
    out = []
    for region, g in df.groupby("region"):
        s = g.set_index("week_start")["wili"].sort_index() / 100.0
        s.index = s.index + pd.Timedelta(days=3)  # mid-week
        daily = s.resample("D").interpolate("linear")
        out.append(pd.DataFrame({"region": region, "date": daily.index, "ili_share": daily.to_numpy()}))
    return pd.concat(out, ignore_index=True)
