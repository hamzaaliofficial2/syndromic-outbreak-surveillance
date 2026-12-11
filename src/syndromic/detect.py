"""Aberration detection on daily syndrome counts, as run each morning on what has arrived so far.

* EARS C1, C2, C3 (CDC Early Aberration Reporting System): the day's count against the mean and
  SD of a short recent baseline (7 days; C2/C3 skip 2 guard days; C3 sums C2 over 3 days).
  Cheap, no history needed, and noisy on sparse series.
* Farrington flexible (Farrington 1996, Noufaily 2013): the last 7 days against the same 7-day
  windows +-3 weeks in each of the previous 3 years; a quasi-Poisson GLM with optional trend,
  past outbreaks down-weighted, threshold from the 2/3-power transformed prediction interval.
  Needs years of history; handles seasonality and over-dispersion. Past outbreaks are
  down-weighted iteratively (up to 3 passes), because one pass misses windows next to a large one.

All functions take a count series indexed by date and the as-of date, and use nothing after it.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

SD_FLOOR = 0.5           # EARS: avoid infinite z on flat baselines
Z_EARS = 3.0
Z_FARRINGTON = 2.58      # 99% upper bound


def ears(counts: pd.Series, as_of: pd.Timestamp) -> dict[str, float]:
    """C1/C2/C3 statistics for ``as_of``. ``counts``: daily counts, missing days = 0."""
    s = counts.reindex(pd.date_range(as_of - pd.Timedelta(days=11), as_of), fill_value=0).to_numpy(float)
    x = s[-1]

    def c(base: np.ndarray, value: float) -> float:
        return (value - base.mean()) / max(base.std(ddof=1), SD_FLOOR)

    c1 = c(s[-8:-1], x)
    c2s = [c(s[-10 - k:-3 - k], s[-1 - k]) for k in range(3)]       # C2 for today, yesterday, day before
    c3 = sum(max(0.0, v - 1) for v in c2s)
    return {"count": x, "c1": c1, "c2": c2s[0], "c3": c3,
            "c1_alarm": c1 > Z_EARS, "c2_alarm": c2s[0] > Z_EARS, "c3_alarm": c3 > 2.0}


def farrington(counts: pd.Series, as_of: pd.Timestamp, years: int = 3, half_window_weeks: int = 3) -> dict[str, float]:
    """Farrington-flexible on 7-day sums ending at ``as_of``."""
    daily = counts.reindex(pd.date_range(as_of - pd.Timedelta(days=365 * years + 7 * (half_window_weeks + 1) + 7), as_of),
                           fill_value=0)
    week = daily.rolling(7).sum()
    y0 = float(week.loc[as_of])
    ys, ts = [], []
    for yr in range(1, years + 1):
        for k in range(-half_window_weeks, half_window_weeks + 1):
            d = as_of - pd.Timedelta(days=364 * yr) + pd.Timedelta(weeks=k)
            if d in week.index and not np.isnan(week.loc[d]):
                ys.append(float(week.loc[d]))
                ts.append(-364 * yr + 7 * k)
    y, t = np.array(ys), np.array(ts, dtype=float) / 364.0
    if len(y) < 10 or y.sum() == 0:
        return {"count": y0, "expected": float("nan"), "upper": float("nan"), "alarm": False}
    mu0, var_eta, phi = _qp_fit_predict(y, t)
    upper = (mu0 ** (2 / 3) + Z_FARRINGTON * np.sqrt((4 / 9) * phi * mu0 ** (1 / 3) + (4 / 9) * mu0 ** (4 / 3) * var_eta)) ** 1.5
    recent = float(daily.iloc[-28:].sum())
    return {"count": y0, "expected": mu0, "upper": float(upper), "alarm": bool(y0 > upper and recent >= 5)}


def _qp_fit_predict(y: np.ndarray, t: np.ndarray) -> tuple[float, float, float]:
    """Quasi-Poisson GLM log(mu) = a (+ b t), IRLS; drop the trend unless significant; one reweighting pass."""
    def irls(X: np.ndarray, w_prior: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
        beta = np.zeros(X.shape[1])
        beta[0] = np.log(max(y.mean(), 0.5))
        for _ in range(25):
            mu = np.exp(X @ beta)
            W = w_prior * mu
            z = X @ beta + (y - mu) / mu
            xtw = X.T * W
            beta_new = np.linalg.solve(xtw @ X + 1e-9 * np.eye(X.shape[1]), xtw @ z)
            if np.max(np.abs(beta_new - beta)) < 1e-8:
                beta = beta_new
                break
            beta = beta_new
        mu = np.exp(X @ beta)
        dof = max(len(y) - X.shape[1], 1)
        phi = max(1.0, float((w_prior * (y - mu) ** 2 / mu).sum() / dof))
        cov = phi * np.linalg.inv((X.T * (w_prior * mu)) @ X + 1e-9 * np.eye(X.shape[1]))
        return beta, cov, phi

    w = np.ones_like(y)
    X = np.column_stack([np.ones_like(t), t])
    beta, cov, phi = irls(X, w)
    if abs(beta[1]) / np.sqrt(cov[1, 1]) < 1.96:                         # trend not significant: drop it
        X = X[:, :1]
        beta, cov, phi = irls(X, w)
    # Down-weight past outbreaks. The first fit's dispersion is inflated by the outbreak itself, which
    # hides its neighbouring windows; iterating (refit -> new dispersion -> new residuals) finds them.
    for _ in range(3):
        mu = np.exp(X @ beta)
        anscombe = 1.5 * (y ** (2 / 3) - mu ** (2 / 3)) / (np.sqrt(phi) * mu ** (1 / 6))
        new_w = np.where(anscombe > 2.58, 1 / np.maximum(anscombe, 1e-9) ** 2, 1.0)
        new_w = new_w * len(new_w) / new_w.sum()
        if np.allclose(new_w, w):
            break
        w = new_w
        beta, cov, phi = irls(X, w)
    x0 = np.zeros(X.shape[1])
    x0[0] = 1.0                                                          # t = 0 is the current window
    eta = float(x0 @ beta)
    return float(np.exp(eta)), float(x0 @ cov @ x0), phi
