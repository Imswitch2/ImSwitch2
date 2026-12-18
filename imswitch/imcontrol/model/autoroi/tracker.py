"""Frame-to-frame identity of proposals, so they do not flicker.

Candidates are linked to existing tracks by box overlap (IoU) with an
optimal one-to-one assignment (``scipy.optimize.linear_sum_assignment``).
A track is *shown* once it was found in ``show_after`` of the last
``window`` frames, and stays shown for ``linger`` frames after it was last
found; its box is smoothed (exponential moving average) so outlines do not
jitter. The user's answer about a proposal is stored on its track, so one
click holds for as long as the object is tracked.

Measured on simulated streams (design doc, v1): births plus deaths per frame
fell 4.5 to 14 times for under 0.4 ms per frame.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

from imswitch.imcontrol.model.autoroi.proposer import Candidate


@dataclass
class Track:
    id: int
    box: np.ndarray
    candidate: Candidate | None
    hits: deque = field(default_factory=deque)
    missed: int = 0
    shown: bool = False
    answer: bool | None = None          # the user's: True accepted, False rejected, None not answered
    auto: bool = False                  # accepted by auto-accept, not by the user
    asked: bool = False                 # was shown with a question mark once

    @property
    def visible(self) -> bool:
        return self.shown and self.candidate is not None


def _iou_matrix(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if len(a) == 0 or len(b) == 0:
        return np.zeros((len(a), len(b)))
    r0 = np.maximum(a[:, None, 0], b[None, :, 0])
    c0 = np.maximum(a[:, None, 1], b[None, :, 1])
    r1 = np.minimum(a[:, None, 2], b[None, :, 2])
    c1 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(r1 - r0, 0, None) * np.clip(c1 - c0, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    union = area_a[:, None] + area_b[None, :] - inter
    return np.where(union > 0, inter / np.maximum(union, 1e-12), 0.0)


class Tracker:
    def __init__(self, *, iou_min: float = 0.3, show_after: int = 3, window: int = 5, linger: int = 5,
                 smoothing: float = 0.5):
        if not 1 <= show_after <= window:
            raise ValueError(f"show_after ({show_after}) must be between 1 and window ({window})")
        self.iou_min = float(iou_min)
        self.show_after = int(show_after)
        self.window = int(window)
        self.linger = int(linger)
        self.smoothing = float(smoothing)
        self.tracks: dict[int, Track] = {}
        self._next_id = 1

    def reset(self) -> None:
        self.tracks.clear()

    def update(self, candidates: list[Candidate]) -> list[Track]:
        """Link this frame's candidates; returns the tracks to show. A track
        not found in this frame keeps its last candidate (shown where it was)
        until it lingered ``linger`` frames."""
        ids = list(self.tracks)
        old = np.array([self.tracks[i].box for i in ids], dtype=np.float64).reshape(-1, 4)
        new = np.array([c.box for c in candidates], dtype=np.float64).reshape(-1, 4)
        iou = _iou_matrix(old, new)
        matched_tracks, matched_cands = set(), set()
        if iou.size:
            rows, cols = linear_sum_assignment(-iou)
            for r, c in zip(rows, cols):
                if iou[r, c] >= self.iou_min:
                    track = self.tracks[ids[r]]
                    track.box = self.smoothing * track.box + (1 - self.smoothing) * new[c]
                    track.candidate = candidates[c]
                    track.missed = 0
                    self._hit(track, True)
                    matched_tracks.add(ids[r])
                    matched_cands.add(c)
        for track_id in ids:
            if track_id in matched_tracks:
                continue
            track = self.tracks[track_id]
            track.missed += 1
            self._hit(track, False)
            if track.missed > self.linger or (not track.shown and not any(track.hits)):
                del self.tracks[track_id]
        for c, candidate in enumerate(candidates):
            if c in matched_cands:
                continue
            track = Track(id=self._next_id, box=new[c].copy(), candidate=candidate)
            self._next_id += 1
            self._hit(track, True)
            self.tracks[track.id] = track
        return [t for t in self.tracks.values() if t.visible]

    def _hit(self, track: Track, found: bool) -> None:
        track.hits.append(bool(found))
        while len(track.hits) > self.window:
            track.hits.popleft()
        if sum(track.hits) >= self.show_after:
            track.shown = True
