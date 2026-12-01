"""How much a video as a whole tends to appeal to each of Meta's six adult age
groups (18-24, 25-34, 35-44, 45-54, 55-64, 65+).

Stays text-only (zero second VLM call) by consuming the full single-pass
structured output from vidra:
  1. Video-level telemetry (aspect ratio, duration, raw cut cadence, first-3s
     hook cuts, speech pace, time-to-first-word, audio energy)
  2. Full shot-by-shot structured readout (format, caption style, tone,
     structured cast age/role, value proposition, hook device, on-screen text,
     and verbatim transcript)
  3. Deduplicated cultural cues and their estimated per-age profiles

Scores each age group across four orthogonal axes (`product_life_stage`,
`cast_mirror`, `format_pacing`, `cultural_cues`), aggregates them
deterministically into `appeal` (-1..1), and computes `predicted_reach` (%)
against Meta's baseline EU age prior.
"""

from __future__ import annotations

import json
from typing import Any

from . import fit as fitting
from .fit import AGES
from .models import NUM, STR, arr, complete, obj, strict

#: Axis weights for combining the four decomposed sub-scores into whole-video appeal.
AXIS_WEIGHTS = {
    "product_life_stage": 0.35,
    "cast_mirror": 0.25,
    "format_pacing": 0.20,
    "cultural_cues": 0.20,
}

SYSTEM = (
    "You are a senior performance media strategist and cultural analyst judging which "
    "adult age groups a video ad appeals to and engages on social/video feeds. "
    "Decompose each age group into four independent axes (-1 to +1): "
    "(1) product & life-stage demand (who actually needs, can afford, or buys the "
    "advertised product or offer in real life), "
    "(2) cast mirror (how closely featured people's perceived age and vibe match the viewer), "
    "(3) format & pacing (how well aspect ratio, cut cadence, captions, and UGC vs. studio "
    "polish hold this group's attention), and "
    "(4) cultural cues (talent, music, brands, aesthetics, references). "
    "Avoid positivity bias and cliché stereotypes: calibrate each axis across all six "
    "brackets (18-24, 25-34, 35-44, 45-54, 55-64, 65+)."
)

PROMPT = """Video summary: {read}
On screen: {cast}

Quantitative media, pacing & DSP audio telemetry:
{telemetry}

Soundtrack & voiceover analysis (music genre/era, voice register, sound design):
{audio_profile}

Shot-by-shot creative & transcript readout:
{shots}

Cultural cues (weight 1-3, screen share, and estimated age affinity -1..1):
{cues}

For each of the six age groups ({ages}), score the four axes from -1.0 (works against /
irrelevant / alienating) through 0.0 (neutral) to +1.0 (strongly made for and engaging to
this group):
- `product_life_stage`: real-world product need, purchase power, and value-prop relevance
- `cast_mirror`: perceived age/relatability match of who is on screen (0.0 if nobody appears)
- `format_pacing`: fit of aspect ratio, cut speed, caption style, and production format
- `cultural_cues`: resonance of the talent, music, brands, settings, and aesthetic cues

Also provide:
- `toward` / `away`: cue ids that pull this age group in or push them away
- `reason`: one crisp sentence explaining why this age group engages or drops off
- `factors`: non-cue creative drivers (tone, humour, offer, format, hook, pacing), each
  with the age group it pulls toward ("none" if broad) and a brief `note`
- `summary`: two sentences on who this video is really for and what drives its reach."""

SCHEMA = strict("appeal", {
    "groups": arr(obj({
        "age": {"type": "string", "enum": AGES},
        "product_life_stage": NUM,
        "cast_mirror": NUM,
        "format_pacing": NUM,
        "cultural_cues": NUM,
        "reason": STR,
        "toward": arr(STR),
        "away": arr(STR),
    })),
    "factors": arr(obj({
        "factor": STR,
        "toward": {"type": "string", "enum": [*AGES, "none"]},
        "note": STR,
    })),
    "summary": STR,
})


def _clamp(v: Any) -> float:
    return round(max(-1.0, min(1.0, float(v or 0.0))), 2)


def _cues(report: dict[str, Any]) -> str:
    n = max(1, len(report.get("shots") or []))
    lines = []
    for c in report.get("cues") or []:
        entry: dict[str, Any] = {
            "id": c["id"], "label": c["label"], "kind": c["kind"],
            "source": c["source"], "weight": c.get("weight", 1),
            "screen": round(len(c.get("shots") or []) / n, 2),
        }
        if c.get("profile"):
            entry["by_age"] = {fitting.AGE_LABELS[a]: round(fitting._age_value(c["profile"]["age"], a), 2)
                               for a in AGES}
        lines.append(json.dumps(entry, ensure_ascii=False))
    return "\n".join(lines) or "(none)"


def _shots(report: dict[str, Any]) -> str:
    lines = []
    for s in report.get("shots") or []:
        seen = s.get("seen") or {}
        keep = {}
        for k in ("format", "caption_style", "tone", "value_prop", "hook_device",
                  "cast", "on_screen_text", "aesthetic", "setting"):
            v = seen.get(k)
            if v not in ("", [], None, "none"):
                keep[k] = v
        if not keep and seen.get("summary"):
            keep["summary"] = seen["summary"][:220]
        entry: dict[str, Any] = {"shot": s["shot"], "t": f"{s['start']:.1f}-{s['end']:.1f}s"}
        if keep:
            entry["seen"] = keep
        if s.get("said"):
            entry["said"] = s["said"]
        lines.append(json.dumps(entry, ensure_ascii=False))
    return "\n".join(lines) or "(none)"


def _telemetry(report: dict[str, Any]) -> str:
    tel = report.get("telemetry")
    if not tel:
        return json.dumps({"duration_s": report.get("duration"), "shots": len(report.get("shots") or [])})
    return json.dumps(tel, ensure_ascii=False)


def _audio_profile(report: dict[str, Any]) -> str:
    ap = report.get("audio_profile")
    return json.dumps(ap, ensure_ascii=False) if ap else "(silent or unavailable)"


async def appeal(report: dict[str, Any]) -> dict[str, Any]:
    """{"by_age": {age: {appeal, axes, reason, toward, away}}, "factors",
    "summary", "predicted_reach"}: every age group present."""
    answer = await complete(PROMPT.format(
        read=report.get("read", ""),
        cast=report.get("cast", ""),
        telemetry=_telemetry(report),
        audio_profile=_audio_profile(report),
        shots=_shots(report),
        cues=_cues(report),
        ages=", ".join(fitting.AGE_LABELS[a] for a in AGES),
    ), schema=SCHEMA, system=SYSTEM)
    return tidy(answer, report)


def tidy(answer: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Clamp sub-axes, compute weighted `appeal`, filter cue ids, and attach
    broad Meta reach prediction."""
    known = {c["id"] for c in report.get("cues") or []}
    by_age: dict[str, dict[str, Any]] = {
        a: {"appeal": None, "axes": {}, "reason": "", "toward": [], "away": []}
        for a in AGES
    }
    for g in answer.get("groups") or []:
        age = g.get("age")
        if age in by_age:
            axes = {k: _clamp(g.get(k)) for k in AXIS_WEIGHTS}
            weighted = round(sum(axes[k] * w for k, w in AXIS_WEIGHTS.items()), 2)
            by_age[age] = {
                "appeal": max(-1.0, min(1.0, weighted)),
                "axes": axes,
                "reason": g.get("reason", ""),
                "toward": [i for i in g.get("toward") or [] if i in known],
                "away": [i for i in g.get("away") or [] if i in known],
            }
    factors = [f for f in answer.get("factors") or []
               if f.get("toward") in (*AGES, "none")]
    return {
        "by_age": by_age,
        "factors": factors,
        "summary": answer.get("summary", ""),
        "predicted_reach": fitting.predict_reach(by_age),
    }


def for_audience(judged: dict[str, Any], aud: dict[str, Any]) -> dict[str, Any]:
    """The judgement for one audience's age group, with its verdict."""
    age = fitting.normalize_age(aud["age"])
    by_age = judged.get("by_age") or {}
    got = by_age.get(age)
    if got is None:
        # Graceful fallback for any legacy cached report
        val = fitting._age_value(
            {k: v.get("appeal") for k, v in by_age.items() if isinstance(v, dict) and v.get("appeal") is not None},
            age,
        )
        got = {"appeal": round(val, 2), "axes": {}, "reason": "", "toward": [], "away": []}
    return {**got, "verdict": fitting.verdict(got["appeal"])}
