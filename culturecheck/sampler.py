"""Lightweight OpenCV/NumPy keyframe sampler for vidra.

Replaces `Uniform(every_n=1, max_per_chunk=6)` at 2 fps, which filled its frame
budget in the first 2.5 seconds of an 8-second shot and dropped end-cards,
reveals, and late supers.

This sampler inspects every decimated frame using cheap histogram + downscaled
pixel deltas and Laplacian sharpness (no PyTorch/CLIP required), keeping frames
only when the visual content meaningfully changes or after `force_after_s`.
"""

from __future__ import annotations

from typing import Any, Optional, Sequence

import cv2
import numpy as np

from vidra.video_rag.core.sampling.reader import Frame
from vidra.video_rag.samplers import Sampler


def _descriptor(image: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """(64x36 normalized gray, normalized 16x8 HS histogram, Laplacian sharpness)."""
    small = cv2.resize(image, (64, 36), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0

    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256])
    cv2.normalize(hist, hist, alpha=1.0, norm_type=cv2.NORM_L1)

    sharp_gray = cv2.cvtColor(
        cv2.resize(image, (160, 90), interpolation=cv2.INTER_AREA),
        cv2.COLOR_BGR2GRAY,
    )
    sharpness = float(cv2.Laplacian(sharp_gray, cv2.CV_64F).var())
    return gray, hist, sharpness


class KeyframeSampler(Sampler):
    """Keeps sharp frames where the shot visually changes, spanning the full chunk."""

    name = "keyframe"

    def __init__(
        self,
        change_threshold: float = 0.22,
        blur_min: float = 25.0,
        force_after_s: float = 2.5,
        min_interval_s: float = 0.75,
        max_per_chunk: Optional[int] = 5,
        sampler_id: Optional[str] = None,
        prompts: Optional[Sequence[str]] = None,
    ) -> None:
        super().__init__(min_interval_s, max_per_chunk, sampler_id, prompts)
        self.change_threshold = float(change_threshold)
        self.blur_min = float(blur_min)
        self.force_after_s = float(force_after_s)
        self._reference: Optional[tuple[np.ndarray, np.ndarray]] = None
        self._last_score: Optional[float] = None

    def on_reset(self, chunk_id: int) -> None:
        self._reference = None
        self._last_score = None

    def last_score(self) -> Optional[float]:
        return self._last_score

    def describe(self, frame: Frame) -> tuple[np.ndarray, np.ndarray, float]:
        return _descriptor(frame.image)

    def compare(self, current: tuple[np.ndarray, np.ndarray],
                reference: tuple[np.ndarray, np.ndarray]) -> float:
        """Visual similarity in [0, 1]; lower means more visually changed."""
        cur_gray, cur_hist = current
        ref_gray, ref_hist = reference
        l1 = float(np.mean(np.abs(cur_gray - ref_gray)))
        # Bhattacharyya distance is in [0, 1], 0 = identical, 1 = disjoint.
        hist_dist = float(cv2.compareHist(cur_hist, ref_hist, cv2.HISTCMP_BHATTACHARYYA))
        delta = min(1.0, max(0.0, 0.55 * (l1 * 2.5) + 0.45 * hist_dist))
        return round(1.0 - delta, 4)

    def propose(self, frame: Frame, chunk_local_index: int) -> bool:
        if frame.image is None:
            return chunk_local_index == 0
        gray, hist, sharpness = self.describe(frame)
        if self._reference is None:
            self._reference = (gray, hist)
            self._last_score = None
            return True

        sim = self.compare((gray, hist), self._reference)
        self._last_score = sim
        delta = 1.0 - sim
        elapsed = (frame.media_ts - self._last_kept_ts) if self._last_kept_ts is not None else 0.0

        changed = delta >= self.change_threshold
        overdue = elapsed >= self.force_after_s

        if (changed and sharpness >= self.blur_min) or overdue:
            self._reference = (gray, hist)
            return True
        return False

    def config(self) -> dict[str, Any]:
        return {
            **self._base_config(),
            "change_threshold": self.change_threshold,
            "blur_min": self.blur_min,
            "force_after_s": self.force_after_s,
        }
