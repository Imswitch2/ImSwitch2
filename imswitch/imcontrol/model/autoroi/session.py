"""One live stream's Auto ROI state: propose, track, score, ask, learn.

The controller feeds frames (:meth:`AutoRoiSession.process`, on a worker
thread) and the user's answers (:meth:`AutoRoiSession.answer`, from the GUI
thread); a lock guards the shared state. What it returns is plain data
(:class:`ProposalView`) for the overlay to draw.

States of a proposal as the user sees it:

- ``accepted``: the user said yes (or auto-accept did; ``auto`` tells);
- ``rejected``: the user said no (not drawn by default);
- ``likely``: the model thinks yes (score >= 0.8), not yet answered;
- ``unsure``: neither. One proposal at a time carries a "?" (``asked``):
  the open question stays until it is answered, its object leaves, or
  ``QUESTION_FRAMES`` frames passed; a proposal is never asked twice;
- ``unlikely``: the model thinks no (score <= 0.2); drawn thin and grey.

Before the model has answers of both kinds, every proposal is ``unsure``.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import numpy as np

from imswitch.imcontrol.model.autoroi.learner import Scaler, make_learner
from imswitch.imcontrol.model.autoroi.profiles import Answer, TargetProfile
from imswitch.imcontrol.model.autoroi.proposer import FEATURE_NAMES, ProposerSettings, propose
from imswitch.imcontrol.model.autoroi.teacher import SURE, AgreementMeter, AutoAcceptGate, pick_questions
from imswitch.imcontrol.model.autoroi.tracker import Tracker

#: Frames an unanswered question stays before the next proposal is asked about.
QUESTION_FRAMES = 20


@dataclass(frozen=True)
class ProposalView:
    id: int
    box: tuple              # (row0, col0, row1, col1), full-frame pixel edges, smoothed
    centroid: tuple
    score: float | None
    state: str
    asked: bool
    auto: bool


@dataclass(frozen=True)
class FrameResult:
    proposals: tuple
    frame_shape: tuple
    seconds: float
    newly_auto_accepted: tuple = ()
    message: str | None = None
    frame: np.ndarray | None = None      # the frame these proposals were made on
    timestamp: float = 0.0               # time.monotonic() when it was processed


class AutoRoiSession:
    def __init__(self, settings: ProposerSettings | None = None, *, learner: str = "auto",
                 questions_per_frame: int = 1, profile: TargetProfile | None = None):
        self._lock = threading.RLock()
        self.settings = settings or (profile.settings if profile else ProposerSettings())
        self.learner_kind = learner
        self.questions_per_frame = int(questions_per_frame)
        self.tracker = Tracker()
        self.scaler = Scaler()
        self.meter = AgreementMeter()
        self.gate = AutoAcceptGate()
        self.profile = profile or TargetProfile(name="unsaved", settings=self.settings)
        self._model = None
        self._learner_name = make_learner(learner).name
        self._history: list[tuple] = []                  # (track id, answer, replaced answer, counted) for undo
        self._answer_of: dict[int, Answer] = {}           # track id -> its current answer
        self._frozen = None                               # the scaling the model was fitted with
        self._scores: dict[int, float] = {}
        self._asked_at: dict[int, int] = {}              # track id -> frame its question was put
        self._frames = 0
        self._shape = None
        if self.profile.answers:
            self.scaler.update(self.profile.arrays()[0])
            self._refit()

    # -- settings -----------------------------------------------------------------

    def set_settings(self, settings: ProposerSettings) -> None:
        """New proposer settings; tracks restart (their features change),
        the answers stay."""
        with self._lock:
            self.settings = settings
            self.profile.settings = settings
            self.tracker.reset()
            self._scores.clear()
            self._answer_of.clear()

    @property
    def learner_name(self) -> str:
        return self._learner_name

    # -- frames -------------------------------------------------------------------

    def process(self, frame: np.ndarray) -> FrameResult:
        start = time.perf_counter()
        with self._lock:
            settings = self.settings
        candidates = propose(frame, settings)
        with self._lock:
            self._shape = tuple(np.shape(frame))
            tracks = self.tracker.update(candidates)
            X = (np.array([t.candidate.features for t in tracks], dtype=np.float64) if tracks
                 else np.zeros((0, len(FEATURE_NAMES))))
            if len(X):
                self.scaler.update(X)
            Z = self.scaler(X) if len(X) else X
            scores = (self._model.predict(self._frozen(X)) if (self._model is not None and len(X))
                      else None)
            for i, track in enumerate(tracks):
                if scores is not None:
                    self._scores[track.id] = float(scores[i])
            eligible = np.array([t.answer is None and not t.asked for t in tracks], dtype=bool)
            asked_now: list[int] = []
            # One question at a time: an open question stays until it is
            # answered, its object leaves, or it waited QUESTION_FRAMES frames.
            open_questions = [t for t in tracks if t.asked and t.answer is None
                              and self._asked_at.get(t.id, self._frames) > self._frames - QUESTION_FRAMES]
            self._frames += 1
            if len(tracks) and len(open_questions) < self.questions_per_frame:
                labelled = self.scaler(self.profile.arrays()[0]) if self.profile.answers else None
                asked_now = pick_questions(scores, Z, eligible, positives=self.profile.positives,
                                           negatives=self.profile.negatives,
                                           per_frame=self.questions_per_frame - len(open_questions),
                                           labelled=labelled)
            for i in asked_now:
                tracks[i].asked = True
                self._asked_at[tracks[i].id] = self._frames
            open_ids = {t.id for t in open_questions} | {tracks[i].id for i in asked_now}
            newly_auto = []
            if self.gate.active and scores is not None:
                for i, track in enumerate(tracks):
                    if track.answer is None and scores[i] >= SURE:
                        track.answer, track.auto = True, True
                        newly_auto.append(track.id)
            views = tuple(self._view(t, scores[i] if scores is not None else None, t.id in open_ids)
                          for i, t in enumerate(tracks))
        return FrameResult(views, self._shape, time.perf_counter() - start, tuple(newly_auto),
                           frame=frame, timestamp=time.monotonic())

    def _view(self, track, score, asking: bool) -> ProposalView:
        if track.answer is True:
            state = "accepted"
        elif track.answer is False:
            state = "rejected"
        elif score is None:
            state = "unsure"
        elif score >= SURE:
            state = "likely"
        elif score <= 1 - SURE:
            state = "unlikely"
        else:
            state = "unsure"
        box = tuple(float(v) for v in track.box)
        return ProposalView(track.id, box, tuple(float(v) for v in track.candidate.centroid),
                            None if score is None else float(score), state,
                            bool(asking and track.answer is None), bool(track.auto))

    # -- answers ------------------------------------------------------------------

    def answer(self, track_id: int, accepted: bool) -> str | None:
        """The user's yes/no about a proposal; returns a message for the
        status line when the auto-accept gate changed (else None). Raises
        KeyError for a proposal no longer tracked."""
        with self._lock:
            track = self.tracker.tracks[int(track_id)]
            if track.candidate is None:
                raise KeyError(track_id)
            features = np.array(track.candidate.features, dtype=np.float64)
            replaced = self._answer_of.get(track.id)
            # a changed mind replaces the earlier answer: it is not scored again
            counted = replaced is None and self.meter.record(self._scores.get(track.id), bool(accepted))
            track.answer, track.auto = bool(accepted), False
            entry = Answer(features, bool(accepted))
            self.profile.answers = [a for a in self.profile.answers if a is not replaced] + [entry]
            self._answer_of[track.id] = entry
            self._history.append((track.id, entry, replaced, counted))
            self._refit()
            return self.gate.update(self.meter)

    def undo(self) -> int | None:
        """Take back the last answer; returns its proposal's id (None: nothing to undo)."""
        with self._lock:
            if not self._history:
                return None
            track_id, entry, replaced, counted = self._history.pop()
            self.profile.answers = [a for a in self.profile.answers if a is not entry]
            if replaced is not None:
                self.profile.answers.append(replaced)
                self._answer_of[track_id] = replaced
            else:
                self._answer_of.pop(track_id, None)
            if counted:
                self.meter.take_back()
            track = self.tracker.tracks.get(track_id)
            if track is not None:
                track.answer = None if replaced is None else replaced.accepted
                track.auto = False
            self._refit()
            return track_id

    def _refit(self) -> None:
        X, y = self.profile.arrays()
        if len(y) < 2 or y.all() or not y.any():
            self._model = None
            return
        self._frozen = self.scaler.frozen()
        self._model = make_learner(self.learner_kind).fit(self._frozen(X), y.astype(float))

    # -- auto-accept and what was accepted ------------------------------------------

    def set_auto_accept(self, enabled: bool) -> None:
        with self._lock:
            self.gate.enabled = bool(enabled)

    def accepted_mask(self, track_id: int) -> np.ndarray | None:
        """The accepted object's pixels on the full frame (None when the
        proposal is gone)."""
        with self._lock:
            track = self.tracker.tracks.get(int(track_id))
            if track is None or track.candidate is None or self._shape is None:
                return None
            return track.candidate.full_mask(self._shape)

    def status(self) -> dict:
        with self._lock:
            return {"answers": len(self.profile.answers), "positives": self.profile.positives,
                    "negatives": self.profile.negatives, "agreement": self.meter.text(),
                    "agreed": self.meter.agreed, "scored": self.meter.answers,
                    "learner": self._learner_name, "trained": self._model is not None,
                    "auto_accept_available": self.gate.open, "auto_accept_on": self.gate.active,
                    "profile": self.profile.name}

    def reset_tracks(self) -> None:
        """The view moved to another field: tracks restart; answers, the
        model and the agreement meter stay."""
        with self._lock:
            self.tracker.reset()
            self._scores.clear()
            self._answer_of.clear()

    def new_sample(self) -> None:
        """A new sample or field: tracks and the agreement meter restart,
        the answers stay (they are the profile)."""
        with self._lock:
            self.tracker.reset()
            self.meter.reset()
            self.gate.open = False
            self._scores.clear()
            self._answer_of.clear()

    def forget_answers(self) -> None:
        with self._lock:
            self.profile.answers = []
            self._history.clear()
            self._answer_of.clear()
            self._model = None
            self.meter.reset()
            self.gate.open = False
            for track in self.tracker.tracks.values():
                track.answer, track.auto, track.asked = None, False, False
