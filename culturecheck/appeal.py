"""How much a video as a whole tends to appeal to each age group.

Made once per video for all six age groups, by a model that reads:
    - the video's cultural cues, their salience (talent, music and brand over
      background settings), and their estimated per-age affinity profiles;
    - what cues alone cannot carry: tone, humour, pacing, story, and format.

Every group's answer cites the cues that pull toward it and away from it.
"""

from __future__ import annotations

import json
from typing import Any

from . import fit as fitting
from .fit import AGES
from .models import NUM, STR, arr, complete, obj, strict

SYSTEM = (
    "You judge which age groups a video appeals to, as a seasoned media strategist would. "
    "Weigh the star talent, music, brand, tone, humour, and story far more heavily than "
    "background settings. Avoid positivity bias: distinguish clearly between groups the "
    "video is made for and groups it misses or alienates."
)

PROMPT = """The video: {read}
On screen: {cast}

Its cultural cues -- what is in it -- with how salient each is (weight 1-3, share of the
video's shots it appears in, and estimated age affinity -1..1):
{cues}

For each age group ({ages}), judge how much the video as a whole tends to appeal to that
group, from -1 (it pushes them away) through 0 (neither) to 1 (it is made for them).
- Weigh cues by salience: the talent, the music, the brand and what fills the screen count
  most. Never let background settings outweigh the star, soundtrack, or core premise.
- Also weigh what the cues cannot carry: tone, humour, pacing, story, format, and how
  references are used. List these as `factors`, each with the age group it pulls toward
  ("none" when it is broad).
- For each group, cite the cue ids that pull it toward the group (`toward`) and away
  (`away`), and give a one-line reason.
- summary: two sentences on who this video is really for."""

SCHEMA = strict("appeal", {
    "groups": arr(obj({"age": {"type": "string", "enum": AGES}, "appeal": NUM,
                       "reason": STR, "toward": arr(STR), "away": arr(STR)})),
    "factors": arr(obj({"factor": STR,
                        "toward": {"type": "string", "enum": [*AGES, "none"]},
                        "note": STR})),
    "summary": STR,
})


def _cues(report: dict[str, Any]) -> str:
    n = max(1, len(report["shots"]))
    lines = []
    for c in report["cues"]:
        entry: dict[str, Any] = {"id": c["id"], "label": c["label"], "kind": c["kind"],
                                 "source": c["source"], "weight": c.get("weight", 1),
                                 "screen": round(len(c["shots"]) / n, 2)}
        if c.get("profile"):
            entry["by_age"] = {fitting.AGE_LABELS[a]: round(v, 2)
                               for a, v in c["profile"]["age"].items()}
        lines.append(json.dumps(entry, ensure_ascii=False))
    return "\n".join(lines)


async def appeal(report: dict[str, Any]) -> dict[str, Any]:
    """{"by_age": {age: {appeal, reason, toward, away}}, "factors", "summary"}:
    every age group present, `appeal` None for one the model left out."""
    answer = await complete(PROMPT.format(
        read=report["read"], cast=report["cast"], cues=_cues(report),
        ages=", ".join(fitting.AGE_LABELS[a] for a in AGES)),
        schema=SCHEMA, system=SYSTEM)
    return tidy(answer, report)


def tidy(answer: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """The model's answer kept to known ages and cue ids, scores clamped."""
    known = {c["id"] for c in report["cues"]}
    by_age: dict[str, dict[str, Any]] = {a: {"appeal": None, "reason": "", "toward": [],
                                            "away": []} for a in AGES}
    for g in answer.get("groups") or []:
        if g.get("age") in by_age:
            by_age[g["age"]] = {
                "appeal": round(max(-1.0, min(1.0, float(g.get("appeal") or 0))), 2),
                "reason": g.get("reason", ""),
                "toward": [i for i in g.get("toward") or [] if i in known],
                "away": [i for i in g.get("away") or [] if i in known]}
    factors = [f for f in answer.get("factors") or []
               if f.get("toward") in (*AGES, "none")]
    return {"by_age": by_age, "factors": factors, "summary": answer.get("summary", "")}


def for_audience(judged: dict[str, Any], aud: dict[str, Any]) -> dict[str, Any]:
    """The judgement for one audience's age group, with its verdict."""
    got = judged["by_age"][aud["age"]]
    return {**got, "verdict": fitting.verdict(got["appeal"])}
