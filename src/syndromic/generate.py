"""Synthetic ED visits with free-text chief complaints, real ILI seasonality, outbreaks and late data.

Line-level ED data is PHI and not public, so visits are generated, with three things kept honest:
* the ILI share of visits follows real CDC ILINet curves per HHS region (``ilinet.py``);
* chief complaints are messy free text: abbreviations (N/V/D, SOB, c/o), misspellings, negations
  ("denies fever"), and multi-symptom complaints, with the true syndrome kept as a label;
* records arrive late and change: each facility has a reporting pattern (real-time, nightly
  batch, weekly batch) and some visits are re-sent days later with the discharge complaint.

Outbreaks are injected on top of the baseline with known start, end, location and size: the
ground truth that detection is scored against.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

SYNDROMES = ("ili", "gi", "resp", "rash", "neuro", "injury", "other")
BASE_SHARE = {"gi": 0.065, "resp": 0.085, "rash": 0.012, "neuro": 0.035, "injury": 0.21}

PHRASES: dict[str, list[str]] = {
    "ili": ["fever and cough", "flu like symptoms", "fever body aches", "cough fever chills", "flu sx", "fvr/cough",
            "sore throat and fever", "body aches + fever", "fever, sore throat, cough", "influenza symptoms",
            "chills fever cough x2 days", "febrile w/ cough"],
    "gi": ["nausea vomiting", "n/v/d", "vomiting and diarrhea", "abd pain w/ vomiting", "diarrhea x3 days",
           "stomach bug", "emesis", "n/v", "vomiting since last night", "diarrhea and cramping",
           "gastroenteritis", "throwing up"],
    "resp": ["sob", "shortness of breath", "wheezing", "difficulty breathing", "asthma exacerbation",
             "chest congestion", "cough", "copd exacerbation", "trouble breathing", "productive cough"],
    "rash": ["rash", "itchy rash all over", "hives", "blisters on hands", "red spots on body", "rash to face",
             "skin rash w/ itching", "vesicular rash"],
    "neuro": ["headache", "dizziness", "altered mental status", "ams", "seizure", "numbness left arm", "confusion",
              "syncope", "migraine", "weakness one side"],
    "injury": ["fall", "mvc", "laceration to hand", "ankle injury", "back pain after lifting", "dog bite", "fx wrist",
               "head injury", "knee pain after fall", "burn to arm", "fell off ladder", "sprained ankle"],
    "other": ["chest pain", "abd pain", "uti sx", "medication refill", "dental pain", "anxiety", "back pain",
              "eye redness", "pregnancy check", "etoh", "abdominal pain", "hypertension", "flank pain",
              "palpitations", "psych eval", "foreign body in ear", "fever"],
}
# phrases that mention a symptom but deny it: the classifier has to read the negation
# (keyed by the TRUE syndrome: "cough, denies fever" is respiratory, not ILI)
NEGATED = {"resp": ["cough, denies fever", "cough no fever"],
           "other": ["abd pain, denies vomiting", "sore throat, no fever", "chest pain no sob"]}
PREFIX = ["", "", "", "c/o ", "pt states ", "pt c/o ", "per ems ", "complains of "]


def _misspell(rng: np.random.Generator, s: str) -> str:
    if len(s) < 5:
        return s
    i = int(rng.integers(1, len(s) - 2))
    op = rng.integers(0, 3)
    if op == 0:
        return s[:i] + s[i + 1:]                           # drop a letter
    if op == 1:
        return s[:i] + s[i + 1] + s[i] + s[i + 2:]         # swap neighbours
    return s[:i] + s[i] + s[i:]                            # double a letter


def complaint(rng: np.random.Generator, syndrome: str, p_misspell: float = 0.12, p_negated: float = 0.04) -> str:
    if syndrome in NEGATED and rng.random() < p_negated:
        syndrome_text = str(rng.choice(NEGATED[syndrome]))
    else:
        syndrome_text = str(rng.choice(PHRASES[syndrome]))
    text = str(rng.choice(PREFIX)) + syndrome_text
    if rng.random() < p_misspell:
        words = text.split(" ")
        j = int(rng.integers(0, len(words)))
        words[j] = _misspell(rng, words[j])
        text = " ".join(words)
    return text.upper() if rng.random() < 0.3 else text


@dataclass
class Facility:
    facility_id: str
    region: str
    volume: float            # mean visits per day
    reporting: str           # realtime | nightly | weekly


@dataclass
class Outbreak:
    outbreak_id: str
    syndrome: str
    region: str
    facility_id: str | None  # None = region-wide (spread over the region's facilities)
    start: pd.Timestamp
    days: int
    extra_cases: int


def facilities(regions: list[str], seed: int = 3) -> list[Facility]:
    rng = np.random.default_rng(seed)
    out = []
    for r in regions:
        for k in range(3):
            rep = rng.choice(["realtime", "nightly", "weekly"], p=[0.5, 0.35, 0.15])
            out.append(Facility(f"{r}-f{k + 1}", r, float(rng.uniform(50, 110)), str(rep)))
    return out


def outbreaks(regions: list[str], facs: list[Facility], start: str, end: str, n: int = 30, seed: int = 4) -> list[Outbreak]:
    """Outbreaks with a range of difficulty: 1-3x of the expected daily count for that unit, spread over days."""
    rng = np.random.default_rng(seed)
    days = pd.date_range(start, end, freq="D")
    out = []
    for i in range(n):
        syn = str(rng.choice(["gi", "ili", "resp", "rash", "neuro"], p=[0.35, 0.2, 0.2, 0.15, 0.1]))
        region = str(rng.choice(regions))
        local = rng.random() < 0.6
        fac = str(rng.choice([f.facility_id for f in facs if f.region == region])) if local else None
        dur = int(rng.integers(5, 22))
        s = days[int(rng.integers(0, len(days) - dur))]
        out.append(Outbreak(f"OB{i + 1:03d}", syn, region, fac, s, dur, 0))
    return out


def _outbreak_curve(rng: np.random.Generator, days: int) -> np.ndarray:
    x = np.arange(days) + 0.5
    peak = max(1.0, days * rng.uniform(0.3, 0.5))
    w = np.exp(-0.5 * ((np.log(x) - np.log(peak)) / 0.45) ** 2)
    return w / w.sum()


def generate(ili: pd.DataFrame, start: str = "2019-07-01", end: str = "2024-06-30", eval_start: str = "2023-07-01",
             seed: int = 5) -> dict[str, pd.DataFrame]:
    """Return visits (one row per visit version), outbreak truth and the facility list."""
    rng = np.random.default_rng(seed)
    regions = sorted(ili["region"].unique())
    facs = facilities(regions)
    obs = outbreaks(regions, facs, eval_start, end, n=30) + outbreaks(regions, facs, start, eval_start, n=25, seed=9)
    dates = pd.date_range(start, end, freq="D")
    ili_d = ili.set_index(["region", "date"])["ili_share"]
    dow = np.array([1.12, 1.04, 1.0, 0.98, 1.0, 0.93, 0.93])         # Mon..Sun
    season = {"gi": lambda d: 1 + 0.35 * np.cos(2 * np.pi * (d.dayofyear - 20) / 365.25),
              "resp": lambda d: 1 + 0.30 * np.cos(2 * np.pi * (d.dayofyear - 15) / 365.25),
              "rash": lambda d: 1 + 0.25 * np.cos(2 * np.pi * (d.dayofyear - 150) / 365.25),
              "neuro": lambda d: 1.0, "injury": lambda d: 1 + 0.12 * np.cos(2 * np.pi * (d.dayofyear - 190) / 365.25)}
    # outbreak cases by (facility, date, syndrome)
    extra: dict[tuple[str, pd.Timestamp, str], int] = {}
    truth = []
    for ob in obs:
        units = [f for f in facs if (f.facility_id == ob.facility_id if ob.facility_id else f.region == ob.region)]
        base = sum(f.volume for f in units) * BASE_SHARE.get(ob.syndrome, 0.02)
        size = int(round(rng.uniform(1.0, 3.0) * base * np.sqrt(ob.days)))   # harder ones are smaller
        curve = _outbreak_curve(rng, ob.days)
        per_day = rng.multinomial(size, curve)
        for k, n in enumerate(per_day):
            d = ob.start + pd.Timedelta(days=k)
            for _ in range(int(n)):
                f = units[int(rng.integers(0, len(units)))]
                extra[(f.facility_id, d, ob.syndrome)] = extra.get((f.facility_id, d, ob.syndrome), 0) + 1
        truth.append({**ob.__dict__, "extra_cases": size, "end": ob.start + pd.Timedelta(days=ob.days - 1),
                      "baseline_per_day": round(base, 1), "in_evaluation": ob.start >= pd.Timestamp(eval_start)})

    rows = {k: [] for k in ("visit_id", "facility_id", "region", "visit_date", "syndrome", "outbreak")}
    for f in facs:
        for d in dates:
            n = rng.poisson(f.volume * dow[d.dayofweek])
            ili_share = float(ili_d.get((f.region, d), 0.02)) * 1.3
            shares = {"ili": ili_share} | {s: BASE_SHARE[s] * season[s](d) for s in BASE_SHARE}
            p = np.array([shares[s] for s in SYNDROMES[:-1]])
            p = np.append(p, max(0.0, 1 - p.sum()))
            counts = rng.multinomial(n, p / p.sum())
            for s, c in zip(SYNDROMES, counts, strict=True):
                e = extra.get((f.facility_id, d, s), 0)
                total = int(c) + e
                if total:
                    rows["facility_id"] += [f.facility_id] * total
                    rows["region"] += [f.region] * total
                    rows["visit_date"] += [d] * total
                    rows["syndrome"] += [s] * total
                    rows["outbreak"] += [False] * int(c) + [True] * e
    v = pd.DataFrame({k: val for k, val in rows.items() if k != "visit_id"})
    v["visit_id"] = [f"V{i:08d}" for i in range(len(v))]
    v["chief_complaint"] = [complaint(rng, s) for s in v["syndrome"]]
    v["age_band"] = rng.choice(["0-4", "5-17", "18-44", "45-64", "65+"], len(v), p=[0.1, 0.12, 0.38, 0.24, 0.16])
    v = _reporting(rng, v, {f.facility_id: f.reporting for f in facs})
    fac_df = pd.DataFrame([f.__dict__ for f in facs])
    return {"visits": v, "outbreaks": pd.DataFrame(truth), "facilities": fac_df}


def _reporting(rng: np.random.Generator, v: pd.DataFrame, mode: dict[str, str]) -> pd.DataFrame:
    """Add received_date per visit version; ~6% of visits get a second version days later."""
    m = v["facility_id"].map(mode).to_numpy()
    d = v["visit_date"]
    delay = np.zeros(len(v), dtype=int)
    delay[m == "nightly"] = 1
    weekly = m == "weekly"
    delay[weekly] = (7 - d[weekly].dt.dayofweek.to_numpy()) % 7 + 1            # next Monday's batch
    slow = rng.random(len(v)) < 0.03
    delay[slow] += rng.integers(2, 11, slow.sum())                             # stragglers
    v = v.assign(received_date=d + pd.to_timedelta(delay, unit="D"), version=1)
    upd = v[rng.random(len(v)) < 0.06].copy()
    upd["received_date"] = upd["received_date"] + pd.to_timedelta(rng.integers(1, 6, len(upd)), unit="D")
    upd["version"] = 2
    # the discharge complaint: more specific text for the same syndrome
    upd["chief_complaint"] = [complaint(rng, s, p_misspell=0.03, p_negated=0.0) + " (dc)" for s in upd["syndrome"]]
    return pd.concat([v, upd], ignore_index=True).sort_values(["received_date", "visit_id", "version"]).reset_index(drop=True)
