"""A video through vidra, one component at a time: the components rather than
`video_rag()`, because the grid, custom keyframe sampler, and soundtrack need
settings the default pipeline does not take (shots of 2-8 s; KeyframeSampler
spanning each shot; Whisper with no speaker model, so no torch).

    media -> audio (Whisper) -> scene cuts -> the grid -> keyframe sampling
          -> transcript -> single-pass `culture_v2` VLM description -> embeddings

Also reads vidra's free quantitative telemetry (`media.json`, `cuts.json`,
`raw_transcript.json`) for aspect ratio, raw cut cadence, first-3s hook cuts,
speech pace, and audio energy without any extra model calls.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Optional

from . import question
from .config import settings, start_vidra
from .models import models
from .sampler import KeyframeSampler

log = logging.getLogger("culturecheck.extract")

#: Shot lengths: adverts cut every 1-3 s, so short shots merge up to MIN_S and
#: long takes split at MAX_S.
MIN_S, MAX_S = 2.0, 8.0
#: Decimated stream rate inspected by KeyframeSampler, and max keyframes per shot.
PER_SECOND, MAX_FRAMES = 2.0, 5
WHISPER_MODEL = "small"

STEPS = ["media", "audio", "boundaries.evidence", "boundaries", "video", "cut",
         "describe", "embed"]


def extract(source: Path, video_id: str,
            on_step: Optional[Callable[[str], None]] = None) -> Path:
    from vidra.shared.config.paths import layout
    from vidra.video_rag.offline import (audio, boundaries, cut, describe, embed,
                                         media, video)

    say = on_step or (lambda _: None)
    start_vidra()
    question.register()
    m = models()

    say("media")
    first = media.media(source, settings().out, video_id=video_id, on_conflict="replace")
    folder = Path(first.stats["folder"])
    at = layout(folder)
    has_audio = "audio" not in set(first.skipped)

    if has_audio:
        say("audio")
        try:
            audio.audio(at["media"], at["raw_transcript"], transcriber="whisper",
                        diarizer="none", model=WHISPER_MODEL, device="cpu",
                        compute_type="int8")
        except Exception as exc:  # noqa: BLE001
            # faster-whisper can hit an alignment IndexError on music-only tracks;
            # continue without a speech transcript (gpt-audio-mini still hears the audio).
            log.warning("whisper transcription failed (%s); continuing without transcript", exc)
            has_audio = False

    say("boundaries.evidence")
    boundaries.evidence(at["cuts"], "scene", media=at["media"])
    say("boundaries")
    boundaries.boundaries(at["media"], at["timeline"], "scene", cuts=at["cuts"],
                          chunk_s=MAX_S, min_s=MIN_S, max_s=MAX_S)

    say("video")
    video.video(at["media"], at["timeline"], at["manifest"], store=at["store"],
                sampler=KeyframeSampler(max_per_chunk=MAX_FRAMES, prompts=[question.NAME]),
                per_second=PER_SECOND)
    if has_audio:
        say("cut")
        cut.cut(at["timeline"], at["raw_transcript"], at["transcript"])

    say("describe")
    describe.describe(at["manifest"], at["timeline"], at["store"], at["descriptions"],
                      previous=at["descriptions"] if at["descriptions"].exists() else None,
                      vlm=m.vlm)
    say("embed")
    embed.embed(at["embedded"], descriptions=at["descriptions"],
                transcript=at["transcript"] if has_audio else None,
                previous=at["embedded"] if at["embedded"].exists() else None,
                timeline=at["timeline"], embedder=m.embedder)
    return folder


def _aspect_label(width: int, height: int) -> str:
    if not width or not height:
        return "unknown"
    ratio = width / height
    if ratio <= 0.65:
        return "9:16 (vertical / Reels-Stories)"
    if ratio <= 0.88:
        return "4:5 (vertical portrait / Feed)"
    if ratio <= 1.15:
        return "1:1 (square / Feed)"
    return "16:9 (horizontal / TVC-landscape)"


def telemetry(folder: Path) -> dict[str, Any]:
    """Free quantitative media, pacing, and audio telemetry from vidra's artifacts."""
    from vidra.shared.config.paths import layout
    from vidra.shared.contracts.documents import Cuts, Media, RawTranscript
    from vidra.shared.storage.files import read

    at = layout(folder)
    out: dict[str, Any] = {}
    duration = 0.0

    if at["media"].exists():
        m = read(at["media"], Media)
        duration = float(m.duration_s or 0.0)
        out["duration_s"] = round(duration, 2)
        if m.video:
            out["width"] = m.video.width
            out["height"] = m.video.height
            out["aspect_ratio"] = _aspect_label(m.video.width, m.video.height)
            out["fps"] = round(float(m.video.rate), 2) if m.video.rate else None
        out["has_audio"] = m.has_audio

    if at["cuts"].exists():
        c = read(at["cuts"], Cuts)
        cuts = list(c.cuts or [])
        out["raw_cuts"] = len(cuts)
        out["cuts_per_sec"] = round(len(cuts) / duration, 2) if duration > 0 else 0.0
        out["first_3s_cuts"] = sum(1 for t in cuts if t <= 3.0)

    if at["raw_transcript"].exists():
        rt = read(at["raw_transcript"], RawTranscript)
        words = list(rt.words or [])
        track = rt.track or {}
        out["silent"] = bool(track.get("silent", False))
        if track.get("rms") is not None:
            out["audio_rms"] = round(float(track["rms"]), 4)
        out["words_count"] = len(words)
        out["words_per_sec"] = round(len(words) / duration, 2) if duration > 0 else 0.0
        out["first_word_ts"] = round(float(words[0]["start"]), 2) if words and "start" in words[0] else None
        speech_s = (rt.stats or {}).get("speech_seconds") or (rt.stats or {}).get("speech_s")
        if speech_s is None and rt.segments:
            speech_s = sum(max(0.0, float(s.get("end", 0)) - float(s.get("start", 0))) for s in rt.segments)
        if speech_s is not None:
            out["speech_seconds"] = round(float(speech_s), 2)
        lang = (rt.stats or {}).get("language") or (rt.model or {}).get("language")
        if lang:
            out["language"] = lang

    return out


def shots(folder: Path) -> list[dict[str, Any]]:
    """One entry per shot: its id, times, the `culture_v2` (or legacy `culture`)
    answer, what was said in it, and the frames shown to the model."""
    from vidra.shared.config.paths import layout
    from vidra.shared.contracts.documents import Descriptions, Manifest, Timeline, Transcript
    from vidra.shared.storage.files import read

    at = layout(folder)
    grid = read(at["timeline"], Timeline)
    described = read(at["descriptions"], Descriptions)
    manifest = read(at["manifest"], Manifest)
    told = read(at["transcript"], Transcript) if at["transcript"].exists() else None
    answer: dict[int, dict[str, Any]] = {}
    for chunk in described.chunks:
        for block in (chunk.get("samplers") or {}).values():
            if block.get("question") in (question.NAME, "culture"):
                answer[chunk["chunk_id"]] = {"summary": block.get("description", ""),
                                             **(block.get("structured") or {})}
    frames: dict[int, list[int]] = {}
    for chunk in manifest.chunks:
        for run in (chunk.get("samplers") or {}).values():
            frames.setdefault(chunk["chunk_id"], []).extend(
                f["index"] for f in run.get("frames", []))
    out = []
    for cid, (start, end) in enumerate(grid.spans):
        out.append({"shot": cid, "start": round(start, 2), "end": round(end, 2),
                    "seen": answer.get(cid, {}),
                    "said": told.text_of(cid).strip() if told else "",
                    "frames": sorted(set(frames.get(cid, [])))})
    return out
