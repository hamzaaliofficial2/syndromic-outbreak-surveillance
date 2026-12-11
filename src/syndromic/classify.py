"""Chief complaint -> syndrome, in the style of ESSENCE syndrome definitions.

Steps: lower-case and strip boilerplate ("pt c/o", "per ems"); expand ED abbreviations (n/v/d,
sob, ams, mvc, fx, abd, w/); correct misspelled tokens against the syndrome vocabulary (edit
distance, cached per token, so ~5M complaints cost a few thousand corrections); drop terms that
follow a negation ("denies fever", "no vomiting"); then apply ordered rules, first match wins.

ILI needs fever *and* a respiratory symptom (or "flu"/"influenza"), as in the CDC ILI case
definition; fever alone is not ILI, and a cough with no fever is respiratory.
"""

from __future__ import annotations

import difflib
import re
from functools import lru_cache

ABBREV = {
    r"\bn/v/d\b": "nausea vomiting diarrhea", r"\bn/v\b": "nausea vomiting", r"\bsob\b": "shortness of breath",
    r"\bams\b": "altered mental status", r"\bmvc\b": "motor vehicle crash", r"\bfx\b": "fracture",
    r"\bsx\b": "symptoms", r"\babd\b": "abdominal", r"\bw/": "with ", r"\bfvr\b": "fever", r"\betoh\b": "alcohol",
    r"\bcopd\b": "copd", r"\b\(dc\)": "", r"\bx\d+\b": "", r"\+": " and ", r"/": " ",
}
BOILERPLATE = re.compile(r"^(pt c/o|pt states|c/o|per ems|complains of)\s+")
NEGATORS = {"denies", "no", "without", "negative"}

RULES: list[tuple[str, list[list[str]]]] = [
    # syndrome, list of alternatives; each alternative is a list of terms that must all be present
    ("ili", [["flu"], ["influenza"], ["fever", "cough"], ["fever", "sore throat"], ["fever", "aches"],
             ["febrile", "cough"], ["chills", "cough"], ["chills", "fever"]]),
    ("gi", [["vomiting"], ["diarrhea"], ["emesis"], ["gastroenteritis"], ["stomach bug"], ["throwing up"],
            ["nausea"]]),
    ("resp", [["shortness of breath"], ["wheezing"], ["difficulty breathing"], ["trouble breathing"], ["asthma"],
              ["copd"], ["congestion"], ["cough"]]),
    ("rash", [["rash"], ["hives"], ["blisters"], ["vesicular"], ["red spots"]]),
    ("neuro", [["headache"], ["dizziness"], ["altered mental status"], ["seizure"], ["numbness"], ["confusion"],
               ["syncope"], ["migraine"], ["weakness"]]),
    ("injury", [["fall"], ["fell"], ["motor vehicle crash"], ["laceration"], ["injury"], ["bite"], ["fracture"],
                ["burn"], ["sprained"], ["sprain"]]),
]
VOCAB = sorted({w for _, alts in RULES for alt in alts for term in alt for w in term.split()}
               | {"pain", "abdominal", "chest", "back", "symptoms", "body", "throat", "sore", "after", "hand",
                  "arm", "ankle", "knee", "face", "itchy", "itching", "skin", "productive", "exacerbation", "since",
                  "night", "last", "days", "cramping", "breath", "shortness", "breathing", "mental", "status"})


@lru_cache(maxsize=200_000)
def _correct(token: str) -> str:
    if len(token) < 4 or token in VOCAB or not token.isalpha():
        return token
    m = difflib.get_close_matches(token, VOCAB, n=1, cutoff=0.8)
    return m[0] if m else token


@lru_cache(maxsize=500_000)
def normalize(text: str) -> str:
    t = text.lower().strip()
    t = BOILERPLATE.sub("", t)
    for pat, rep in ABBREV.items():
        t = re.sub(pat, rep, t)
    tokens = [_correct(w) for w in re.findall(r"[a-z]+", t)]
    out, skip = [], 0
    for w in tokens:
        if w in NEGATORS:
            skip = 3            # negation scope: the next three words ("no shortness of breath")
            continue
        if skip:
            skip -= 1
            continue
        out.append(w)
    return " ".join(out)


@lru_cache(maxsize=500_000)
def classify(text: str) -> str:
    t = " " + normalize(text) + " "
    for syndrome, alts in RULES:
        for alt in alts:
            if all(f" {term} " in t for term in alt):
                return syndrome
    return "other"
