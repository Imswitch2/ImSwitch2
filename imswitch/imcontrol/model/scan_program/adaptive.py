"""Adaptive rescanning: each frame scans only what is likely to have changed.

Qt-free. A script's loop of regions scans (``plan_regions`` → run → image) keeps an
:class:`AdaptiveRescan`: it merges each new partial image into the last known
full image, keeps each pixel's age (frames since it was last measured) and a
change score, and says which pixels the next frame scans:

- every pixel of the region of interest whose last change was large compared
  with its counting noise (the change score at or above ``threshold``);
- every pixel not measured for ``max_age`` frames, so nothing goes stale;
- a seeded random ``revisit`` fraction of the rest, in square blocks of
  ``block_px``, so a change that starts where nothing moved yet is found
  (Draelos et al., Optica 9, 1276 (2022), revisit stale pixels by a
  probability; here the age bound makes it a guarantee as well).

Gaps of up to ``close_px`` pixels between the chosen pixels are filled, so
the next path has few regions: every region costs moves, and scattered
single pixels can take longer than the whole field. :meth:`choose` keeps a
mask only if its planned path is quicker than the whole region of interest's.

The planner is unchanged: the next mask goes to ``plan_regions`` like any
other. The first frame scans the whole region of interest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np


class AdaptiveError(ValueError):
    """The images or settings do not allow an adaptive rescan; the message says why."""


@dataclass
class AdaptiveRescan:
    """Merges partial frames and picks the next frame's pixels.

    ``roi``: the pixels that may be scanned at all (2-D bool; all when None
    at the first :meth:`merge`). ``threshold``: the change above which a
    pixel is rescanned, in standard deviations of the counting noise (or, for
    frames merged with ``counts=False``, in the frame's own unit).
    ``max_age``: the frames after which a pixel is rescanned anyway (0 = never
    by age). ``revisit``: the fraction of the remaining pixels rescanned at
    random. ``margin_px``: the rescanned pixels' neighbours (8-connected) are
    rescanned too, since a moving edge enters the next pixel. ``seed``: the
    random revisits' seed, so a run can be repeated."""

    shape: tuple
    roi: Optional[np.ndarray] = None
    threshold: float = 3.0
    max_age: int = 10
    revisit: float = 0.02
    margin_px: int = 1
    block_px: int = 4
    close_px: int = 2
    seed: int = 0
    image: np.ndarray = field(init=False)
    age: np.ndarray = field(init=False)
    score: np.ndarray = field(init=False)
    frames: int = field(init=False, default=0)

    def __post_init__(self):
        self.shape = tuple(int(n) for n in self.shape)
        if len(self.shape) != 2 or min(self.shape) < 1:
            raise AdaptiveError(f'An adaptive rescan needs a 2-D field, not {self.shape}.')
        if self.roi is None:
            self.roi = np.ones(self.shape, bool)
        self.roi = np.asarray(self.roi, bool)
        if self.roi.shape != self.shape:
            raise AdaptiveError(f'The region of interest is {self.roi.shape}, the field {self.shape}.')
        if not self.roi.any():
            raise AdaptiveError('The region of interest is empty.')
        if not (np.isfinite(self.threshold) and self.threshold > 0):
            raise AdaptiveError(f'The threshold is {self.threshold}; it is a positive number of '
                                'standard deviations.')
        if not (0.0 <= self.revisit <= 1.0):
            raise AdaptiveError(f'revisit is {self.revisit}; it is a fraction from 0 to 1.')
        if min(int(self.max_age), int(self.margin_px), int(self.close_px)) < 0 \
                or int(self.block_px) < 1:
            raise AdaptiveError('max_age, margin_px and close_px are 0 or more, block_px 1 or more.')
        self.image = np.full(self.shape, np.nan)
        self.age = np.full(self.shape, np.iinfo(np.int32).max // 2, dtype=np.int64)
        self.score = np.full(self.shape, np.inf)       # unknown: scan it
        self._rng = np.random.default_rng(int(self.seed))

    def next_mask(self) -> np.ndarray:
        """The pixels the next frame scans (a subset of ``roi``)."""
        due = self.roi & (self.score >= self.threshold)
        if self.max_age:
            due |= self.roi & (self.age >= int(self.max_age))
        from scipy import ndimage
        rest = self.roi & ~due
        if self.revisit and rest.any():
            block = int(self.block_px)
            blocks = [-(-n // block) for n in self.shape]
            chosen = self._rng.random(blocks) < float(self.revisit)
            tiles = np.kron(chosen, np.ones((block, block), bool))[:self.shape[0], :self.shape[1]]
            due |= rest & tiles
        if self.margin_px and due.any():
            due = ndimage.binary_dilation(due, structure=np.ones((3, 3), bool),
                                          iterations=int(self.margin_px))
        if self.close_px and due.any():
            # pad so the closing does not erode at the field's edge
            pad = int(self.close_px)
            padded = np.pad(due, pad)
            padded = ndimage.binary_closing(padded, structure=np.ones((3, 3), bool),
                                            iterations=pad)
            due = padded[pad:-pad, pad:-pad]
        return due & self.roi

    def choose(self, mask: np.ndarray, duration_s) -> np.ndarray:
        """``mask``, or the whole region of interest when that is no slower:
        ``duration_s(mask)`` is the planned path's duration (for instance
        ``lambda m: plan_regions(m, ...).duration_s``)."""
        mask = np.asarray(mask, bool)
        if not mask.any() or np.array_equal(mask, self.roi):
            return mask
        return mask if duration_s(mask) < duration_s(self.roi) else self.roi.copy()

    def merge(self, frame: np.ndarray, coverage_s: Optional[np.ndarray] = None,
              counts: bool = True) -> np.ndarray:
        """Take a frame (NaN where it did not measure) into the full image.

        With ``counts`` (the default) a change is scored against Poisson noise,
        which needs counts per pixel: give ``coverage_s``, each pixel's
        integration time in seconds (a detector's coverage), and the frame is
        a count rate, as a detector grids it (counts/s); without it, the frame
        must already be counts per pixel -- a rate or anything else scaled
        would be scored as if far noisier or quieter than it is. The noise is
        the square root of the larger count of the two frames (at least 1).
        ``counts=False``: the score is the change itself, in the frame's unit.
        The merged image keeps the frames as given. Returns it (a copy)."""
        frame = np.asarray(frame, dtype=float)
        if frame.shape != self.shape:
            raise AdaptiveError(f'The frame is {frame.shape}, the field {self.shape}.')
        scale = None
        if coverage_s is not None:
            if not counts:
                raise AdaptiveError('A coverage scores counts; it has no use with counts=False.')
            scale = np.asarray(coverage_s, dtype=float)
            if scale.shape != self.shape:
                raise AdaptiveError(f'The coverage is {scale.shape}, the field {self.shape}.')
        measured = np.isfinite(frame) & self.roi
        if scale is not None:
            measured &= scale > 0
        known = measured & np.isfinite(self.image)
        change = np.abs(frame[known] - self.image[known])
        if counts:
            if scale is not None:
                # this frame's counts, and the last ones at this frame's time
                new, old = frame[known] * scale[known], self.image[known] * scale[known]
                change = change * scale[known]
            else:
                new, old = frame[known], self.image[known]
            noise = np.sqrt(np.maximum(np.maximum(new, old), 1.0))
            change = change / noise
        self.score[known] = change
        # a pixel seen for the first time: scored low, so only age or a
        # neighbour's change brings it back
        self.score[measured & ~known] = 0.0
        self.image[measured] = frame[measured]
        self.age[measured] = 0
        self.age[~measured] += 1
        self.frames += 1
        return self.image.copy()

    def summary(self, mask: np.ndarray) -> dict:
        """What a mask from :meth:`next_mask` scans, for the record."""
        mask = np.asarray(mask, bool)
        return {'frame': int(self.frames), 'pixels': int(mask.sum()),
                'roi_pixels': int(self.roi.sum()),
                'fraction': float(mask.sum() / self.roi.sum()),
                'threshold_sd': float(self.threshold), 'max_age': int(self.max_age),
                'revisit': float(self.revisit), 'seed': int(self.seed)}


__all__ = ['AdaptiveError', 'AdaptiveRescan']
