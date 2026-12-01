"""Same-role replacements for the cues that miss the audience.

One model call proposes concrete stand-ins a director could actually swap in
for each missing cue, estimates each replacement's fit (-1..1) for the target
audience, and keeps only replacements that meaningfully beat the original cue.
"""

from __future__ import annotations

import json
from typing import Any

from . import fit as fitting
from .models import NUM, STR, arr, complete, obj, strict

#: How many cues get swaps, and how many survive per cue.
MAX_TARGETS, KEEP = 5, 3
#: A candidate must beat the cue by this much to be worth proposing.
MARGIN = 0.15

SYSTEM = (
    "You are a creative director and brand strategist proposing same-role replacements for "
    "cultural cues in a video that miss its target audience. Every replacement must play the "
    "exact same part in the shot (an artist for an artist, a setting for a setting, a brand "
    "in the same category) and genuinely over-index with the target audience."
)

PROMPT = """Target audience: {audience}.
The video: {read}

These cues miss or underperform with that audience (fit is -1..1 for this audience):
{items}

For each cue, suggest up to {keep} concrete, same-role replacements that would fit {audience}
significantly better (at least +{margin:.2f} higher on the -1..1 scale):
- `name`: the specific replacement (a real artist, song, brand, place, style, or setting).
- `fit`: estimated fit for {audience} on -1.0..1.0.
- `how`: one short line on how the shot would read with it.
Never suggest something from a different category or something that changes what the scene is
about. If no realistic swap fits better, return an empty list for that cue."""

SCHEMA = strict("swaps", {
    "swaps": arr(obj({
        "cue": STR,
        "options": arr(obj({"name": STR, "fit": NUM, "how": STR})),
    })),
})


def advertised(cues: list[dict[str, Any]]) -> set[str]:
    """The ids of the brand the video is for: the top-weight brand in the most
    shots, never offered as a swap."""
    brands = [c for c in cues if c["kind"] == "brand" and c.get("weight") == 3]
    most = max((len(c["shots"]) for c in brands), default=0)
    return {c["id"] for c in brands if len(c["shots"]) == most}


def targets(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The cues worth replacing: profiled, not fitting and not the advertised
    brand, the most damaging (lowest fit times weight) first."""
    own = advertised(cues)
    misses = [c for c in cues if c.get("fit") is not None and c["verdict"] != "fits"
              and c["id"] not in own]
    misses.sort(key=lambda c: c["fit"] * c.get("weight", 1))
    return misses[:MAX_TARGETS]


async def swaps(cues: list[dict[str, Any]], aud: dict[str, Any],
                read: str = "") -> dict[str, list]:
    """{cue id: [candidate, ...]}, each candidate {kind, name, fit, how},
    best first. Empty for a cue nothing beat."""
    chosen = targets(cues)
    if not chosen:
        return {}
    by_id = {c["id"]: c for c in chosen}
    items = "\n".join(json.dumps({
        "cue": c["id"], "label": c["label"], "kind": c["kind"],
        "why": c["why"], "its_fit": c["fit"],
    }, ensure_ascii=False) for c in chosen)
    answer = await complete(PROMPT.format(
        audience=fitting.describe(aud), read=read or "(not given)",
        items=items, keep=KEEP, margin=MARGIN), schema=SCHEMA, system=SYSTEM)

    out: dict[str, list] = {c["id"]: [] for c in chosen}
    for row in answer.get("swaps") or []:
        cid = row.get("cue")
        if cid not in out:
            continue
        orig = by_id[cid]
        seen: set[str] = set()
        for opt in row.get("options") or []:
            name = (opt.get("name") or "").strip()
            if not name or name.lower() in seen:
                continue
            val = round(max(-1.0, min(1.0, float(opt.get("fit") or 0.0))), 2)
            if val < orig["fit"] + MARGIN:
                continue
            seen.add(name.lower())
            out[cid].append({"kind": orig["kind"], "name": name, "fit": val,
                             "how": (opt.get("how") or "").strip()})
            if len(out[cid]) >= KEEP:
                break
        out[cid].sort(key=lambda x: -x["fit"])
    return out
