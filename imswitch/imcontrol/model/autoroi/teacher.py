"""Which proposals to ask about, how well the model agrees with the user,
and when it may accept on its own.

**Questions.** Asking after every label annoyed users and lowered their
sense of control, while asking only now and then learned as fast
(Cakmak 2010, doi:10.1109/tamd.2010.2051030). So at most
``questions_per_frame`` proposals get a "?", never the same track twice.
With few answers the question goes to a *typical* proposal (the one nearest
to the others in feature space: diverse, representative first picks,
Hacohen 2022, doi:10.48550/arXiv.2202.02794); once both answers have been
given ``cold_start`` times, it goes to the least certain one. A proposal the
model is sure about is never asked.

**Agreement.** Each answer is compared with what the model said about that
proposal just before; the share of agreements over the last ``window``
answers is an honest estimate of how well the model does on the current
sample (it is scored before the answer is learned).

**Auto-accept.** Allowed once the meter reaches ``on_at`` of the last
``window`` answers (default 18 of 20) and withdrawn when more than
``window - off_below`` of the last ``window`` answers disagree (default: 6,
i.e. below 15 of 20): act alone only when confident, hand back
control when not (Horvitz 1999, doi:10.1145/302979.303030).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

#: Score above which the model is "sure yes", below 1 - it "sure no".
SURE = 0.8


class AgreementMeter:
    def __init__(self, window: int = 20):
        self.window = int(window)
        self._record: deque = deque(maxlen=self.window)

    def record(self, predicted: float | None, answer: bool) -> bool:
        """``predicted`` is the model's score before the answer (None: no
        model yet, not counted). Returns whether it was counted."""
        if predicted is None:
            return False
        self._record.append(bool(predicted >= 0.5) == bool(answer))
        return True

    def take_back(self) -> None:
        """Remove the last counted answer (it was undone)."""
        if self._record:
            self._record.pop()

    def reset(self) -> None:
        self._record.clear()

    @property
    def answers(self) -> int:
        return len(self._record)

    @property
    def agreed(self) -> int:
        return int(sum(self._record))

    def text(self) -> str:
        if not self._record:
            return "no answers scored yet"
        return f"agrees {self.agreed}/{self.answers}"


@dataclass
class AutoAcceptGate:
    on_at: int = 18
    off_below: int = 15
    window: int = 20
    enabled: bool = False      # the user's switch
    open: bool = False         # allowed now (agreement high enough)

    def __post_init__(self):
        if not 0 <= self.off_below <= self.on_at <= self.window:
            raise ValueError(f"auto-accept thresholds need 0 <= off ({self.off_below}) <= on ({self.on_at}) "
                             f"<= window ({self.window})")

    def update(self, meter: AgreementMeter) -> str | None:
        """Open or close the gate from the meter; returns a message when the
        state changed."""
        if not self.open and meter.answers >= self.window and meter.agreed >= self.on_at:
            self.open = True
            return f"auto-accept is available: the model agrees with you on {meter.agreed} of {meter.answers}"
        if self.open and meter.answers - meter.agreed > self.window - self.off_below:
            self.open = False
            return (f"auto-accept paused: the model agrees with you on only {meter.agreed} of the last "
                    f"{meter.answers} answers")
        return None

    @property
    def active(self) -> bool:
        return self.enabled and self.open


def pick_questions(scores: np.ndarray | None, features: np.ndarray, eligible: np.ndarray, *,
                   positives: int, negatives: int, per_frame: int = 1, cold_start: int = 10,
                   sure: float = SURE, labelled: np.ndarray | None = None) -> list[int]:
    """Indices of the proposals to ask about. ``features`` standardised
    (``labelled``: the answered ones, standardised the same way),
    ``eligible`` marks proposals not answered and not asked before."""
    candidates = np.flatnonzero(np.asarray(eligible, dtype=bool))
    if per_frame <= 0 or candidates.size == 0:
        return []
    if scores is not None and min(positives, negatives) >= cold_start:
        margin = np.abs(np.asarray(scores)[candidates] - 0.5)
        unsure = candidates[margin < (sure - 0.5)]
        order = unsure[np.argsort(margin[margin < (sure - 0.5)], kind="stable")]
        return [int(i) for i in order[:per_frame]]
    if scores is not None:
        s = np.asarray(scores)[candidates]
        candidates = candidates[(s > 1 - sure) & (s < sure)]       # a proposal the model is sure about is not asked
        if candidates.size == 0:
            return []
    X = np.asarray(features, dtype=np.float64)
    if len(X) < 2:
        return [int(i) for i in candidates[:per_frame]]
    distances = np.sqrt(((X[candidates, None, :] - X[None, :, :]) ** 2).sum(-1))
    cost = distances.mean(axis=1)                       # low: typical of this frame
    if labelled is not None and len(labelled):
        L = np.asarray(labelled, dtype=np.float64)
        novelty = np.sqrt(((X[candidates, None, :] - L[None, :, :]) ** 2).sum(-1)).min(axis=1)
        cost = cost - novelty                           # and unlike what was already answered
    order = candidates[np.argsort(cost, kind="stable")]
    return [int(i) for i in order[:per_frame]]
