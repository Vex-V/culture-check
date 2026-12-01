"""How well each cue fits an audience, estimated by an LLM across Meta's six
standard adult age groups (18-24, 25-34, 35-44, 45-54, 55-64, 65+) and two
genders, plus a Meta delivery reach predictor built on platform age priors.

Every cue gets a demographic profile (`age` across six brackets and `gender`
for male/female, each on -1..1 representing relative over-/under-indexing).
That profile does not depend on the selected audience, so it is estimated once
per video (averaged across two independent draws to reduce noise), and scoring
any other audience is pure arithmetic (`score`, mirrored in the page's script).

When a location is given, one additional call estimates each cue's local
relevance in that city/region on 0..1.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from typing import Any, Optional

from .models import NUM, STR, arr, complete, obj, strict

#: Meta's standard 6 adult age brackets, enabling 1-to-1 calibration against
#: Meta EU Ad Library delivery tables.
AGES = ["18_to_24", "25_to_34", "35_to_44", "45_to_54", "55_to_64", "65_and_older"]
GENDERS = ["male", "female"]

AGE_LABELS = {
    "18_to_24": "18-24",
    "25_to_34": "25-34",
    "35_to_44": "35-44",
    "45_to_54": "45-54",
    "55_to_64": "55-64",
    "65_and_older": "65+",
}

#: Midpoints and numeric bounds for each Meta bucket (matching Meta Ad Library).
AGE_BOUNDS = {
    "18_to_24": (18, 24, 21.0),
    "25_to_34": (25, 34, 29.5),
    "35_to_44": (35, 44, 39.5),
    "45_to_54": (45, 54, 49.5),
    "55_to_64": (55, 64, 59.5),
    "65_and_older": (65, 99, 70.0),
}

#: Baseline EU Meta broad-targeting (18-65+) delivery share prior across ages.
META_PRIOR = {
    "18_to_24": 0.17,
    "25_to_34": 0.33,
    "35_to_44": 0.22,
    "45_to_54": 0.14,
    "55_to_64": 0.09,
    "65_and_older": 0.05,
}

#: Temperature controlling how strongly creative appeal (-1..1) shifts delivery
#: away from Meta's baseline population prior within a targeting window.
REACH_BETA = 0.75

#: Graceful mapping for legacy Qloo-era age keys in URLs or scripts.
LEGACY_AGES = {
    "24_and_younger": "18_to_24",
    "25_to_29": "25_to_34",
    "30_to_34": "25_to_34",
    "55_and_older": "55_to_64",
}

#: How much the gender lean counts against the age one, when a gender is given.
GENDER_SHARE = 0.35
#: Above this a cue fits the audience; below its negative it works against it.
FITS, OFF = 0.2, -0.2
#: A cue "reaches" an age group when that group over-indexes on it by this much.
REACHES = 0.2
#: Independent draws averaged per video to stabilize numeric estimates.
PROFILE_DRAWS = 2

PROFILE_SYSTEM = (
    "You are a cultural research strategist estimating demographic affinity indices for "
    "cultural cues in a video. Scores measure RELATIVE over- or under-indexing versus the "
    "general adult population (-1 to +1), not whether a cue is merely acceptable. Avoid "
    "positivity bias: if a cue skews strongly toward one generation or gender, the opposite "
    "groups must be negative."
)

PROFILE_PROMPT = """The video: {read}
On screen: {cast}

Cues to profile:
{items}

For each cue, estimate its relative demographic affinity (-1.0 to +1.0) in the context of
how it is used in this video:
- `age`: a score for each of the six adult age brackets (18-24, 25-34, 35-44, 45-54,
  55-64, 65+):
  - +0.7 to +1.0: defining cultural touchstone for this age group
  - +0.2 to +0.6: clearly over-indexes with this age group
  - -0.15 to +0.15: age-agnostic / broad mainstream
  - -0.6 to -0.2: under-indexes, feels dated, or outside this group's taste
  - -1.0 to -0.7: strongly disconnected from or actively alienating to this group
  Keep each cue's six age scores roughly zero-centered when the cue has an age skew
  (only truly universal cues should sit near 0 across all brackets).
- `gender`: `male` and `female` on -1.0 to +1.0, symmetric (`male` ≈ -`female`, or both
  near 0.0 when gender-neutral).
- `reason`: one short line explaining who the cue naturally skews toward and why."""

PROFILE_SCHEMA = strict("profiles", {
    "profiles": arr(obj({
        "cue": STR,
        "age": obj({a: NUM for a in AGES}),
        "gender": obj({g: NUM for g in GENDERS}),
        "reason": STR,
    })),
})

LOCAL_SYSTEM = (
    "You are a cultural strategist estimating how well-known or culturally resonant each "
    "cue is in a specific city or region, on a 0.0 to 1.0 scale."
)

LOCAL_PROMPT = """Location: {location}
The video: {read}

Cues:
{items}

For each cue, estimate `local` from 0.0 to 1.0 in {location}:
- 0.0: unfamiliar, irrelevant, or no real following there
- 0.3–0.5: moderate or ordinary mainstream presence
- 0.7–1.0: strong local following, iconic, or culturally native to {location}"""

LOCAL_SCHEMA = strict("local", {
    "local": arr(obj({"cue": STR, "local": NUM})),
})


def _clamp(value: Any, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(value or 0.0)))


def normalize_age(age: str) -> str:
    return LEGACY_AGES.get(age, age)


def audience(age: str, gender: Optional[str] = None,
             location: Optional[str] = None) -> dict[str, Any]:
    age = normalize_age(age)
    if age not in AGES:
        raise ValueError(f"age must be one of {', '.join(AGES)}")
    if gender not in (None, "", *GENDERS):
        raise ValueError(f"gender must be one of {', '.join(GENDERS)}, or left out")
    return {"age": age, "gender": gender or None,
            "location": (location or "").strip() or None}


def describe(aud: dict[str, Any]) -> str:
    age = normalize_age(aud["age"])
    parts = [AGE_LABELS.get(age, age)]
    if aud.get("gender"):
        parts.append("women" if aud["gender"] == "female" else "men")
    text = " ".join(parts) if len(parts) == 1 else f"{parts[1]} {parts[0]}"
    return f"{text} in {aud['location']}" if aud.get("location") else text


def key(aud: dict[str, Any]) -> str:
    """A file-safe name for one audience."""
    loc = "".join(ch if ch.isalnum() else "-" for ch in (aud.get("location") or "").lower())
    return "_".join(p for p in (normalize_age(aud["age"]), aud.get("gender") or "any",
                                loc.strip("-")) if p)


def _age_value(age_map_dict: dict[str, Any], age: str) -> float:
    """Read an age score, with graceful fallback if a cached report uses legacy keys."""
    if age in age_map_dict:
        return float(age_map_dict[age])
    if age == "18_to_24" and "24_and_younger" in age_map_dict:
        return float(age_map_dict["24_and_younger"])
    if age == "25_to_34" and ("25_to_29" in age_map_dict or "30_to_34" in age_map_dict):
        vals = [float(age_map_dict[k]) for k in ("25_to_29", "30_to_34") if k in age_map_dict]
        return sum(vals) / len(vals)
    if age in ("55_to_64", "65_and_older") and "55_and_older" in age_map_dict:
        return float(age_map_dict["55_and_older"])
    return 0.0


def score(profile: Optional[dict[str, Any]], aud: dict[str, Any]) -> Optional[float]:
    """A cue's fit, -1..1: its affinity with the audience's age group, leaned by
    its gender affinity when a gender is given. None with no profile."""
    if not profile:
        return None
    fit = _age_value(profile.get("age") or {}, normalize_age(aud["age"]))
    if aud.get("gender"):
        fit = (1 - GENDER_SHARE) * fit + GENDER_SHARE * float(
            (profile.get("gender") or {}).get(aud["gender"], 0.0))
    return round(fit, 3)


def verdict(fit: Optional[float]) -> str:
    if fit is None:
        return "unknown"
    return "fits" if fit >= FITS else "off" if fit <= OFF else "neutral"


def best_age(profile: dict[str, Any]) -> str:
    ages = profile.get("age") or {}
    return max(AGES, key=lambda a: _age_value(ages, a))


def parse_target_window(target: Optional[str]) -> list[str]:
    """Parse a Meta targeting string like '18–44', '25–65+', or '18-65+' into
    the subset of `AGES` included in that window."""
    if not target:
        return list(AGES)
    m = re.search(r"(\d+)\s*[–\-to]+\s*(\d+)(\+?)", target)
    if not m:
        return list(AGES)
    lo = int(m.group(1))
    hi = 99 if m.group(3) == "+" else int(m.group(2))
    chosen = [a for a in AGES if AGE_BOUNDS[a][0] >= lo and AGE_BOUNDS[a][1] <= hi]
    return chosen or list(AGES)


def predict_reach(by_age: dict[str, Any], target: Optional[str] = None,
                  beta: float = REACH_BETA) -> dict[str, Any]:
    """Predict Meta EU delivery reach shares (%) and reach-weighted mean age
    from per-age appeal scores (-1..1), combining Meta's baseline platform prior
    with exponential lift masked to `target`."""
    window = parse_target_window(target)
    scores: dict[str, float] = {}
    for a in window:
        raw = by_age.get(a)
        if isinstance(raw, dict):
            val = raw.get("appeal")
        elif raw is not None:
            val = raw
        else:
            # Fallback for legacy cached appeal dicts
            flat = {k: (v.get("appeal") if isinstance(v, dict) else v)
                    for k, v in by_age.items() if (v.get("appeal") if isinstance(v, dict) else v) is not None}
            val = _age_value(flat, a)
        scores[a] = _clamp(val) if val is not None else 0.0

    weights = {a: META_PRIOR[a] * math.exp(beta * scores[a]) for a in window}
    total = sum(weights.values()) or 1.0
    by_key = {a: round(100.0 * weights[a] / total, 1) for a in window}
    shares = {AGE_LABELS[a]: by_key[a] for a in window}
    mean_age = round(sum((weights[a] / total) * AGE_BOUNDS[a][2] for a in window), 2)
    return {"target": target or "18–65+", "shares": shares, "by_key": by_key,
            "mean_age": mean_age}


async def profiles(cues: list[dict[str, Any]], read: str = "", cast: str = "",
                   draws: int = PROFILE_DRAWS) -> None:
    """Sets `profile` (and `profile_note`) on every cue by averaging `draws`
    independent LLM estimates across all 6 Meta age groups and 2 genders."""
    if not cues:
        return
    items = "\n".join(json.dumps({"cue": c["id"], "label": c["label"], "kind": c["kind"],
                                  "why": c["why"], "weight": c.get("weight", 1)},
                                 ensure_ascii=False) for c in cues)
    prompt = PROFILE_PROMPT.format(read=read or "(not given)", cast=cast or "(not given)",
                                   items=items)
    answers = await asyncio.gather(*(complete(prompt, schema=PROFILE_SCHEMA,
                                              system=PROFILE_SYSTEM)
                                     for _ in range(max(1, draws))))

    by_cue: dict[str, list[dict[str, Any]]] = {c["id"]: [] for c in cues}
    for ans in answers:
        for row in ans.get("profiles") or []:
            cid = row.get("cue")
            if cid in by_cue:
                by_cue[cid].append(row)

    for c in cues:
        rows = by_cue.get(c["id"]) or []
        if not rows:
            c["profile"] = None
            continue
        n = len(rows)
        ages = {a: round(sum(_clamp((r.get("age") or {}).get(a)) for r in rows) / n, 3)
                for a in AGES}
        genders = {g: round(sum(_clamp((r.get("gender") or {}).get(g)) for r in rows) / n, 3)
                   for g in GENDERS}
        c["profile"] = {"age": ages, "gender": genders}
        c["profile_note"] = next((r.get("reason", "").strip() for r in rows if r.get("reason")), "")


async def local(cues: list[dict[str, Any]], location: Optional[str], read: str = "") -> None:
    """Sets `local` on every cue: its estimated relevance in `location` (0..1),
    or None when no location is given."""
    for c in cues:
        c["local"] = None
    if not location or not cues:
        return
    items = "\n".join(json.dumps({"cue": c["id"], "label": c["label"], "kind": c["kind"],
                                  "why": c["why"]}, ensure_ascii=False) for c in cues)
    answer = await complete(LOCAL_PROMPT.format(location=location, read=read or "(not given)",
                                                items=items),
                            schema=LOCAL_SCHEMA, system=LOCAL_SYSTEM)
    found = {r["cue"]: round(_clamp(r.get("local"), 0.0, 1.0), 2)
             for r in answer.get("local") or [] if r.get("cue")}
    for c in cues:
        if c["id"] in found:
            c["local"] = found[c["id"]]


def rate(cues: list[dict[str, Any]], aud: dict[str, Any]) -> dict[str, Any]:
    """Sets `fit` and `verdict` on each cue; returns the video's overall fit
    (the cues' fits weighted by `weight`) and the counts."""
    total = weights = 0.0
    counts = {"fits": 0, "neutral": 0, "off": 0, "unknown": 0}
    for c in cues:
        c["fit"] = score(c.get("profile"), aud)
        c["verdict"] = verdict(c["fit"])
        counts[c["verdict"]] += 1
        if c["fit"] is not None:
            total += c["fit"] * c.get("weight", 1)
            weights += c.get("weight", 1)
    overall = round(total / weights, 3) if weights else None
    return {"fit": overall, "verdict": verdict(overall), "counts": counts}


def age_map(cues: list[dict[str, Any]], top: int = 8) -> dict[str, list[dict[str, Any]]]:
    """For each age group, the cues it over-indexes on most: {age: [{id, label,
    value}]}, strongest first. Derived from the cue profiles, so the same for
    every audience."""
    out: dict[str, list[dict[str, Any]]] = {a: [] for a in AGES}
    for c in cues:
        ages = (c.get("profile") or {}).get("age") or {}
        if not ages:
            continue
        for age in AGES:
            value = _age_value(ages, age)
            if value >= REACHES:
                out[age].append({"id": c["id"], "label": c["label"], "value": round(value, 2),
                                 "weight": c.get("weight", 1)})
    for age in out:
        out[age].sort(key=lambda x: (-x["value"] * x["weight"], -x["value"]))
        out[age] = out[age][:top]
    return out


def shot_ages(cues: list[dict[str, Any]], shots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Which moments reach which age group: for each shot, the weighted mean of
    the affinities of the profiled cues in it, by age group, and how many cues
    that rests on."""
    out = []
    for s in shots:
        here = [c for c in cues if s["shot"] in c["shots"] and c.get("profile")]
        weights = sum(c.get("weight", 1) for c in here)
        ages = {a: (round(sum(_age_value(c["profile"]["age"], a) * c.get("weight", 1)
                              for c in here) / weights, 3) if weights else None)
                for a in AGES}
        out.append({"shot": s["shot"], "ages": ages, "cues": len(here)})
    return out
