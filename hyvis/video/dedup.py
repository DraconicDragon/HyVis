"""
dedup.py — Fast perceptual frame deduplication for videos and animated images.

Uses downscaled RGB thumbnails (default 64x64) mapped through a black-floored perceptual
tone-curve LUT (boosting sensitivity on dark scenes without amplifying near-black codec
blocking noise) and a 2-cue comparison inspired by FFmpeg's mpdecimate:
  1. Global mean difference: preserves slow camera pans and smooth lighting shifts.
  2. Local max-block difference (grid of pixel tiles): preserves small localized changes
     (facial expressions, blinks, corner props) that global averaging would wash out.

Compares against all kept frames for the current file (checking most-recent first) so both
static holds and A->B->A loops are collapsed cleanly.
"""

from __future__ import annotations

import numpy as np
from PIL import Image

#: Black-floor toe for perceptual tone-curve mapping (prevents near-black codec noise blowup).
_TONE_TOE = 0.05


def _build_tone_lut(toe: float = _TONE_TOE) -> np.ndarray:
    """Precompute a 256-entry [0.0, 1.0] perceptual LUT over uint8 RGB channel values."""
    x = np.arange(256, dtype=np.float32) / 255.0
    lo = float(np.sqrt(toe))
    hi = float(np.sqrt(1.0 + toe))
    lut = ((np.sqrt(x + toe) - lo) / (hi - lo)).astype(np.float32)
    lut[0] = 0.0
    lut[255] = 1.0
    return lut


_TONE_LUT = _build_tone_lut()


class FrameDeduplicator:
    """Tracks kept unique frames for one video/animation and filters near-duplicates."""

    def __init__(
        self,
        *,
        threshold: float = 0.04,
        size: int = 64,
    ) -> None:
        if not (0.0 <= threshold <= 1.0):
            raise ValueError(f"dedup_threshold must be in [0.0, 1.0], got {threshold}")
        if size < 16 or size > 256:
            raise ValueError(f"dedup_size must be in [16, 256], got {size}")

        self.threshold = float(threshold)
        self.size = int(size)
        self.local_limit = self.threshold
        self.global_limit = self.threshold * 0.45

        # Partition into an ~8x8 tile grid (4x4 when size < 32) for local spike sensitivity
        target_grid = 8 if self.size >= 32 else 4
        self._block = max(2, self.size // target_grid)
        self._grid = self.size // self._block
        self._crop_s = self._grid * self._block

        self._kept: list[np.ndarray] = []

    @property
    def kept_count(self) -> int:
        return len(self._kept)

    def _compute_signature(self, img: Image.Image) -> np.ndarray:
        rgb = img if img.mode == "RGB" else img.convert("RGB")
        thumb = rgb.resize((self.size, self.size), Image.Resampling.BILINEAR)
        return np.asarray(thumb, dtype=np.uint8)

    def is_duplicate_of(self, cand: np.ndarray, ref: np.ndarray) -> bool:
        """Return True if `cand` is below both global drift and local block spike limits vs `ref`."""
        diff = np.abs(_TONE_LUT[cand] - _TONE_LUT[ref])
        if float(diff.mean()) > self.global_limit:
            return False

        cropped = diff[: self._crop_s, : self._crop_s, :]
        blocks = cropped.reshape(self._grid, self._block, self._grid, self._block, 3)
        max_block_diff = float(blocks.mean(axis=(1, 3, 4)).max())
        return max_block_diff <= self.local_limit

    def check_and_keep(self, img: Image.Image) -> bool:
        """
        Evaluate `img` against previously kept frames.
        Returns True if `img` is unique (and records it), or False if it is a near-duplicate.
        """
        sig = self._compute_signature(img)
        # Check most recent kept frame first (consecutive duplicates match on step 1)
        for ref in reversed(self._kept):
            if self.is_duplicate_of(sig, ref):
                return False

        self._kept.append(sig)
        return True
