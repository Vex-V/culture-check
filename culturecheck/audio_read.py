"""Audio analysis beyond speech-to-text:

  1. Pure-NumPy DSP telemetry (zero ML, ~20 ms on CPU): loudness/RMS, dynamic
     range (crest factor), active sound ratio, spectral brightness (centroid),
     rhythmic onset rate, and speech-to-duration ratio.
  2. One native audio-LLM call (`gpt-audio-mini` by default) listening directly
     to the soundtrack to extract music genre/era/vibe, perceived speaker
     register & delivery style, social-native SFX, and cultural audio summary.

Gracefully returns `(dsp, None)` for silent tracks or if the audio model call
fails, so audio analysis can enrich the pipeline without ever breaking a run.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import math
import time
import wave
from pathlib import Path
from typing import Any, Optional

import av
import numpy as np

from .config import settings

log = logging.getLogger("culturecheck.audio_read")

SAMPLE_RATE = 16000
MAX_AUDIO_SECONDS = 90.0

VOICE_STYLES = [
    "none", "ugc_conversational", "urgent_retail", "warm_narrator",
    "comedic_deadpan", "corporate_announcer", "singing_only", "dialogue",
]

AUDIO_SYSTEM = (
    "You are an audio creative strategist analysing a short video ad's soundtrack "
    "(music, voiceover, and sound design) for audience and cultural signals. "
    "Return ONLY a single valid JSON object matching the requested keys—no markdown "
    "fences or extra text."
)

AUDIO_PROMPT = """Listen to this video's soundtrack and return a JSON object with these exact keys:
- "music_present": boolean (true if music is audible)
- "music_genre_era": string (specific genre, production era, or vibe, e.g. "sped-up Y2K R&B pop", "minimalist Nordic ambient synth", "classic 80s rock", "royalty-free corporate ukulele", or "none")
- "music_vibe": string (emotional/cultural energy, e.g. "TikTok-native energetic", "warm nostalgic", "cinematic luxury", or "none")
- "voice_present": boolean (true if speech or singing is audible)
- "voice_profile": string (perceived speaker age band, gender, language/accent, and vocal energy, e.g. "20s female German casual creator", "40s male warm British narrator", or "none"; never guess identity)
- "voice_style": one of ["none", "ugc_conversational", "urgent_retail", "warm_narrator", "comedic_deadpan", "corporate_announcer", "singing_only", "dialogue"]
- "sound_design": string (notable SFX or audio editing cues, e.g. "whoosh/pop social transitions, cash ching", "ASMR foley", "cinematic sub-bass risers", or "minimal")
- "audio_summary": string (1-2 crisp sentences on how the music, voice, and sound design position this video culturally and generationally)"""

AUDIO_SCHEMA = {
    "name": "audio_profile",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "music_present", "music_genre_era", "music_vibe",
            "voice_present", "voice_profile", "voice_style",
            "sound_design", "audio_summary",
        ],
        "properties": {
            "music_present": {"type": "boolean"},
            "music_genre_era": {"type": "string"},
            "music_vibe": {"type": "string"},
            "voice_present": {"type": "boolean"},
            "voice_profile": {"type": "string"},
            "voice_style": {"type": "string", "enum": VOICE_STYLES},
            "sound_design": {"type": "string"},
            "audio_summary": {"type": "string"},
        },
    },
}


def decode_mono_pcm(video: Path, rate: int = SAMPLE_RATE,
                    max_seconds: float = MAX_AUDIO_SECONDS) -> Optional[np.ndarray]:
    """Decode the first audio stream of `video` into 1D int16 mono PCM."""
    max_samples = int(rate * max_seconds)
    chunks: list[np.ndarray] = []
    total = 0
    try:
        with av.open(str(video)) as container:
            if not container.streams.audio:
                return None
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
            for frame in container.decode(stream):
                for resampled in resampler.resample(frame):
                    arr = resampled.to_ndarray().reshape(-1).astype(np.int16, copy=False)
                    if arr.size == 0:
                        continue
                    need = max_samples - total
                    if arr.size > need:
                        chunks.append(arr[:need].copy())
                        total += need
                        break
                    chunks.append(arr.copy())
                    total += arr.size
                if total >= max_samples:
                    break
    except Exception as exc:  # noqa: BLE001
        log.warning("audio decode failed for %s: %s", video.name, exc)
        return None
    if not chunks:
        return None
    return np.concatenate(chunks)


def dsp_telemetry(samples: np.ndarray, rate: int = SAMPLE_RATE,
                  speech_seconds: Optional[float] = None) -> dict[str, Any]:
    """Pure-NumPy DSP features: loudness, dynamic range, brightness, rhythmic pulse."""
    x = samples.astype(np.float32) / 32768.0
    n = x.size
    dur = n / rate if rate else 0.0
    if n == 0 or dur <= 0:
        return {}

    rms = float(np.sqrt(np.mean(x * x)))
    peak = float(np.max(np.abs(x)))
    rms_db = round(20.0 * math.log10(max(rms, 1e-6)), 1)
    crest_db = round(20.0 * math.log10(max(peak, 1e-6) / max(rms, 1e-6)), 1)

    # Frame-level energy (50 ms hop, 100 ms window)
    hop = max(1, int(rate * 0.05))
    win = max(hop, int(rate * 0.10))
    if n >= win:
        starts = np.arange(0, n - win + 1, hop)
        frames = np.lib.stride_tricks.sliding_window_view(x, win)[::hop]
        frame_rms = np.sqrt(np.mean(frames * frames, axis=1))
        active_mask = frame_rms > 0.0178  # ~ -35 dBFS
        active_ratio = float(np.mean(active_mask))

        # Rhythmic onset rate from positive energy flux spikes
        flux = np.maximum(0.0, np.diff(frame_rms, prepend=frame_rms[0]))
        thresh = float(np.mean(flux) + 1.2 * np.std(flux))
        if thresh > 1e-4:
            # Local maxima above threshold
            left = np.roll(flux, 1)
            right = np.roll(flux, -1)
            peaks = (flux > thresh) & (flux >= left) & (flux >= right)
            peaks[0] = peaks[-1] = False
            onset_rate = float(np.sum(peaks)) / dur
        else:
            onset_rate = 0.0
    else:
        active_ratio = 1.0 if rms > 0.0178 else 0.0
        onset_rate = 0.0

    # Spectral brightness (centroid in Hz) over up to 64 evenly-spaced 2048-sample windows
    fft_n = 2048
    centroid_hz: Optional[float] = None
    if n >= fft_n and active_ratio > 0.02:
        step = max(fft_n // 2, (n - fft_n) // 64)
        freqs = np.fft.rfftfreq(fft_n, d=1.0 / rate)
        window = np.hanning(fft_n).astype(np.float32)
        centroids = []
        for s in range(0, n - fft_n + 1, step):
            seg = x[s:s + fft_n]
            if float(np.sqrt(np.mean(seg * seg))) < 0.015:
                continue
            mag = np.abs(np.fft.rfft(seg * window))
            denom = float(np.sum(mag))
            if denom > 1e-6:
                centroids.append(float(np.sum(freqs * mag) / denom))
        if centroids:
            centroid_hz = round(float(np.mean(centroids)), 0)

    tempo_feel = ("static_ambient" if onset_rate < 0.8
                  else "moderate_groove" if onset_rate < 2.2
                  else "high_energy_fast")
    brightness = ("none" if centroid_hz is None
                  else "warm_mellow" if centroid_hz < 1400
                  else "balanced" if centroid_hz < 2500
                  else "bright_crisp")

    out: dict[str, Any] = {
        "audio_rms_db": rms_db,
        "dynamic_range_db": crest_db,
        "active_audio_ratio": round(active_ratio, 2),
        "onset_rate_hz": round(onset_rate, 2),
        "tempo_feel": tempo_feel,
        "spectral_centroid_hz": int(centroid_hz) if centroid_hz is not None else None,
        "audio_brightness": brightness,
    }
    if speech_seconds is not None and dur > 0:
        out["speech_ratio"] = round(min(1.0, max(0.0, speech_seconds / dur)), 2)
    return out


def _encode_wav_b64(samples: np.ndarray, rate: int = SAMPLE_RATE) -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _parse_json(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        text = text[start:end + 1]
    return json.loads(text)


async def _ask_audio_llm(samples: np.ndarray, rate: int = SAMPLE_RATE) -> Optional[dict[str, Any]]:
    model = settings().audio_model
    if not model:
        return None
    from openai import AsyncOpenAI

    b64 = _encode_wav_b64(samples, rate=rate)
    t0 = time.perf_counter()
    messages = [
        {"role": "system", "content": AUDIO_SYSTEM},
        {"role": "user", "content": [
            {"type": "text", "text": AUDIO_PROMPT},
            {"type": "input_audio", "input_audio": {"data": b64, "format": "wav"}},
        ]},
    ]
    async with AsyncOpenAI(timeout=60.0) as client:
        try:
            resp = await client.chat.completions.create(
                model=model,
                modalities=["text"],
                messages=messages,
                response_format={"type": "json_schema", "json_schema": AUDIO_SCHEMA},
                max_tokens=800,
            )
        except Exception as exc:  # noqa: BLE001
            # Fallback if model/endpoint rejects json_schema on audio input
            if "response_format" in str(exc).lower() or "json_schema" in str(exc).lower():
                resp = await client.chat.completions.create(
                    model=model,
                    modalities=["text"],
                    messages=messages,
                    max_tokens=800,
                )
            else:
                raise
    raw = (resp.choices[0].message.content or "").strip() if resp.choices else ""
    parsed = _parse_json(raw)
    if parsed.get("voice_style") not in VOICE_STYLES:
        parsed["voice_style"] = "none" if not parsed.get("voice_present") else "ugc_conversational"
    log.info("audio_llm %s: %.1fs", model, time.perf_counter() - t0)
    return parsed


async def analyse_audio(video: Path, speech_seconds: Optional[float] = None
                        ) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """Decode audio once, compute DSP telemetry, and run `gpt-audio-mini` when
    audible sound exists. Never raises on audio-model failures."""
    samples = decode_mono_pcm(video)
    if samples is None:
        return {}, None
    dsp = dsp_telemetry(samples, rate=SAMPLE_RATE, speech_seconds=speech_seconds)
    if dsp.get("active_audio_ratio", 0.0) < 0.02:
        return dsp, None
    try:
        profile = await _ask_audio_llm(samples, rate=SAMPLE_RATE)
    except Exception as exc:  # noqa: BLE001
        log.warning("audio model failed (%s); keeping DSP telemetry only", exc)
        profile = None
    return dsp, profile
