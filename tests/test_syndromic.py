import numpy as np
import pandas as pd
import pytest

from syndromic.classify import classify
from syndromic.detect import ears, farrington


@pytest.mark.parametrize("text, syndrome", [
    ("PT C/O N/V/D", "gi"), ("fevr and cough", "ili"), ("cough, denies fever", "resp"), ("fever", "other"),
    ("sore throat, no fever", "other"), ("SOB", "resp"), ("chest pain no sob", "other"), ("MVC", "injury"),
    ("flu sx", "ili"), ("headche", "neuro"), ("itchy rash all over", "rash"), ("abd pain w/ vomiting", "gi"),
    ("per ems AMS", "neuro"), ("fx wrist", "injury"),
])
def test_classifier_definitions(text, syndrome):
    assert classify(text) == syndrome


def _series(values, end="2024-03-01"):
    idx = pd.date_range(end=end, periods=len(values), freq="D")
    return pd.Series(values, index=idx, dtype=float)


def test_ears_flags_a_spike_and_c2_ignores_guard_days():
    base = [10, 11, 9, 10, 12, 10, 9, 11, 10, 10, 11]
    s = _series(base + [25])
    r = ears(s, s.index[-1])
    assert r["c1_alarm"] and r["c2_alarm"]
    # a rise in the 2 guard days does not move the C2 baseline
    s2 = _series(base[:-2] + [30, 30, 11])
    assert ears(s2, s2.index[-1])["c2"] == pytest.approx(ears(_series(base + [11]), s2.index[-1])["c2"])


def test_ears_uses_nothing_after_as_of():
    s = _series([10] * 20 + [100] * 5)
    day = s.index[-6]
    assert ears(s, day) == ears(s[:day], day)


def _seasonal(years=4, spike_at=None, spike=0, past_outbreak=False, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2020-01-01", periods=365 * years, freq="D")
    lam = 20 * (1 + 0.3 * np.cos(2 * np.pi * idx.dayofyear / 365.25))
    y = rng.poisson(lam).astype(float)
    if past_outbreak:
        y[365 + 200: 365 + 214] += 40
    s = pd.Series(y, index=idx)
    if spike_at is not None:
        s.iloc[spike_at - 6: spike_at + 1] += spike
    return s


def test_farrington_quiet_on_seasonal_baseline_and_alarms_on_outbreak():
    s = _seasonal()
    days = s.index[-200::10]
    assert sum(farrington(s, d)["alarm"] for d in days) <= 1
    hit = _seasonal(spike_at=len(s) - 1, spike=15)
    assert farrington(hit, hit.index[-1])["alarm"]


def test_farrington_downweights_past_outbreaks():
    day = pd.Timestamp("2020-01-01") + pd.Timedelta(days=365 * 3 + 200 + 7)
    clean, dirty = _seasonal(), _seasonal(past_outbreak=True)
    u_clean, u_dirty = farrington(clean, day)["upper"], farrington(dirty, day)["upper"]
    assert u_dirty < u_clean * 1.6       # without reweighting the past outbreak would inflate it far more


def test_as_of_counts_respect_received_dates_and_versions():
    from syndromic.bench import _counts, as_of_counts

    v = pd.DataFrame({
        "visit_id": ["a", "a", "b"], "version": [1, 2, 1], "facility_id": ["f", "f", "f"], "region": ["r"] * 3,
        "visit_date": pd.to_datetime(["2024-01-10"] * 3), "received_date": pd.to_datetime(["2024-01-10", "2024-01-13", "2024-01-12"]),
        "pred": ["other", "gi", "gi"]})
    final = _counts(v)

    def at(day):
        c = as_of_counts(v, final, pd.Timestamp(day))
        return dict(zip(c["syndrome"], c["visits"], strict=True))

    assert at("2024-01-10") == {"other": 1}
    assert at("2024-01-12") == {"gi": 1, "other": 1}
    assert at("2024-01-13") == {"gi": 2}


def test_iceberg_loads_are_idempotent_and_time_travel_by_tag(tmp_path):
    from syndromic import lake

    t = lake.table(lake.catalog(tmp_path / "wh"))
    rows = lambda d, n: pd.DataFrame({  # noqa: E731
        "visit_id": [f"{d}-{i}" for i in range(n)], "version": 1, "facility_id": "hhs1-f1", "region": "hhs1",
        "visit_date": pd.Timestamp(d), "received_date": pd.Timestamp(d), "age_band": "18-44", "chief_complaint": "fever"})
    s1 = lake.load_day(t, rows("2024-01-01", 3), pd.Timestamp("2024-01-01"))
    lake.load_day(t, rows("2024-01-02", 5), pd.Timestamp("2024-01-02"))
    assert lake.load_day(t, rows("2024-01-01", 3), pd.Timestamp("2024-01-01")) == s1     # re-run: no new snapshot
    assert lake.as_of(t, pd.Timestamp("2024-01-01")).num_rows == 3
    assert lake.as_of(t, pd.Timestamp("2024-01-02")).num_rows == 8
    assert len(t.refresh().snapshots()) == 2


def test_nowcast_inflates_partial_days_and_holds_back_weekly_reporters():
    from syndromic.nowcast import delay_curve, nowcast_series

    days = pd.date_range("2023-01-02", "2023-06-30")
    rows = []
    for d in days:            # f1 real-time, f2 nightly (all next day), f3 weekly: arrives the next Monday
        for _ in range(10):
            rows += [("r-f1", d, d), ("r-f2", d, d + pd.Timedelta(days=1)),
                     ("r-f3", d, d + pd.Timedelta(days=7 - d.dayofweek))]
    first = pd.DataFrame(rows, columns=["facility_id", "visit_date", "received_date"])
    curve = delay_curve(first)
    assert curve.loc[("r-f1", 2), 0] == 1.0 and curve.loc[("r-f2", 2), 0] == 0.0 and curve.loc[("r-f2", 2), 1] == 1.0

    day = pd.Timestamp("2023-07-05")                  # a Wednesday
    vis = pd.date_range("2023-06-01", day)
    counts = pd.DataFrame([(v, "r", fac, "gi", 10) for v in vis for fac in ("r-f1", "r-f2", "r-f3")],
                          columns=["visit_date", "region", "facility_id", "syndrome", "visits"])
    ser = nowcast_series(counts, day, curve, ("gi",))
    assert ser[("facility", "r-f1", "gi")][1] == day
    assert ser[("facility", "r-f2", "gi")][1] == day - pd.Timedelta(days=1)
    assert ser[("facility", "r-f3", "gi")][1] == pd.Timestamp("2023-07-02")      # Sunday: covered by Monday's batch
    region, end = ser[("region", "r", "gi")]
    assert end == pd.Timestamp("2023-07-02") and region.loc[end] == 30
