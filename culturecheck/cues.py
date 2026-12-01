"""Every shot's answer and what was said, merged into one list of cultural cues.

A cue is one thing that signals taste -- a brand, a setting, a style, a song,
a value proposition or cultural reference -- with the shots it appears in and
where it came from (seen, said, or given by the user).

One model call merges duplicates across shots ("the Nike swoosh" in shot 2 and
"Nike trainers" in shot 5 are one cue). The model never invents a name: a cue
only names a specific person, brand, or place when the reading or user named it.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from .models import INT, STR, arr, complete, obj, strict

KINDS = ["music", "brand", "place", "setting", "wardrobe", "food_drink", "activity",
         "reference", "aesthetic"]

SYSTEM = (
    "You turn a shot-by-shot structured reading of a video into the list of cultural "
    "cues a brand strategist would assess: what in it signals taste, lifestyle, and who "
    "it speaks to. You never add a cue the reading does not support, and never invent "
    "or guess a name.")

PROMPT = """The video, shot by shot (seen: structured visual reading; said: the soundtrack's words):

{shots}
{given}
Merge this into cultural cues.
- One cue per distinct thing; merge the same thing across shots and list every shot it is in.
- kind: one of {kinds}.
- source: "seen", "said" or "given" (given: supplied by the user, below).
- label: how the report should name it ("1950s chrome diner", "Nike trainers", "Sabrina Carpenter").
- why: one short line on what it signals culturally or demographically.
- weight: 3 when it is central to the video (on screen long, or the product, or the
  soundtrack, or featured talent), 2 when clearly noticeable, 1 when incidental.
Leave out generic things with no taste signal (a table, a street, a phone), and the
advertised brand's own product only if it carries no style of its own. Never make a cue of
a colour, a camera or editing technique, or production polish ("red looks", "glossy ad
look", "fast cuts"): an aesthetic or wardrobe cue must name a recognisable style, era or
subculture ("Y2K", "mid-century modern", "streetwear", "cottagecore").
Also write `cast`: who appears, by perceived age bands, roles, and look across the video
(one line), and `read`: two sentences on the video's overall cultural register, format,
and core offer/value proposition, before any audience scoring."""

SCHEMA = strict("cues", {
    "cues": arr(obj({
        "kind": {"type": "string", "enum": KINDS},
        "label": STR,
        "source": {"type": "string", "enum": ["seen", "said", "given"]},
        "shots": arr(INT),
        "weight": {"type": "integer", "enum": [1, 2, 3]},
        "why": STR,
    })),
    "cast": STR,
    "read": STR,
})


def _compact(shots: list[dict[str, Any]]) -> str:
    """The shots as short JSON lines: empty fields dropped, times kept."""
    lines = []
    for s in shots:
        seen = {k: v for k, v in (s.get("seen") or {}).items()
                if v not in ("", [], None, "none")}
        entry = {"shot": s["shot"], "t": f"{s['start']:.1f}-{s['end']:.1f}s", "seen": seen}
        if s.get("said"):
            entry["said"] = s["said"]
        lines.append(json.dumps(entry, ensure_ascii=False))
    return "\n".join(lines)


async def merge(shots: list[dict[str, Any]], music: Optional[str] = None,
                cast: Optional[str] = None,
                audio_profile: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """{"cues": [...], "cast": str, "read": str}; each cue gets an `id`.

    `music` and `cast` are what the user says is in the video: the soundtrack, and
    who appears (the frames are never asked to name a person from their face)."""
    given = ""
    if audio_profile:
        given += (f"\nHeard on the soundtrack (from audio analysis): "
                  f"{json.dumps(audio_profile, ensure_ascii=False)}. "
                  "If music is present and no user soundtrack was given, include a music cue "
                  "capturing its genre/era/vibe across the shots it plays in (source said, "
                  "weight 2-3).\n")
    if music:
        given += (f"\nGiven by the user -- the soundtrack: {music}. Make it a music cue in "
                  "every shot, source given, weight 3.\n")
    if cast:
        given += (f"\nGiven by the user -- who appears: {cast}. Make each named person a cue, "
                  "kind reference, source given, weight 3, in the shots where the reading "
                  "shows someone who could be them (every shot with a featured person, when "
                  "it cannot tell).\n")
    answer = await complete(PROMPT.format(shots=_compact(shots), given=given,
                                          kinds=", ".join(KINDS)),
                            schema=SCHEMA, system=SYSTEM)
    known = {s["shot"] for s in shots}
    cues = []
    for i, cue in enumerate(answer.get("cues") or []):
        cue["shots"] = sorted({s for s in cue.get("shots") or [] if s in known})
        cue["id"] = f"c{i}"
        cues.append(cue)
    return {"cues": cues, "cast": answer.get("cast", ""), "read": answer.get("read", "")}
