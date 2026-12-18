"""From the user's answers to a score per proposal.

Two learners share one small interface, ``fit(X, y)`` and ``predict(X)``
(probability that the user wants the object):

- :class:`ForestLearner`: a random forest (scikit-learn, the optional
  ``autoroi`` extra). In the simulation behind the design it was the only
  learner that reached F1 0.9 on a rare, non-linear target (mitotic cells,
  7 % of proposals) in every run, within a median of 17 corrections; it
  refits in about 40 ms for up to 400 answers on a 2-core VM.
- :class:`LogisticLearner`: L2-regularised logistic regression in NumPy,
  the fallback when scikit-learn is missing. It learns simple targets
  (all cells: F1 0.9 after 29 corrections) but not rare, non-linear ones.

Both weight the classes equally, so a rare target is not swamped. Features
are standardised with the mean and spread of every proposal seen
(:class:`Scaler`), not only of the answered ones.
"""

from __future__ import annotations

import numpy as np


def scikit_learn_available() -> bool:
    try:
        import sklearn.ensemble  # noqa: F401
    except Exception:
        return False
    return True


class Scaler:
    """Running mean and spread of every feature vector seen."""

    def __init__(self):
        self.n = 0
        self._sum = None
        self._sum2 = None

    def update(self, X: np.ndarray) -> None:
        X = np.asarray(X, dtype=np.float64)
        if X.size == 0:
            return
        if self._sum is None:
            self._sum = np.zeros(X.shape[1])
            self._sum2 = np.zeros(X.shape[1])
        self.n += len(X)
        self._sum += X.sum(axis=0)
        self._sum2 += (X * X).sum(axis=0)

    def __call__(self, X: np.ndarray) -> np.ndarray:
        return self.frozen()(X)

    def frozen(self) -> "FrozenScaler":
        """This scaling as it is now. A model is fitted and applied with the
        same frozen scaling, so its scores do not drift as new frames are
        seen."""
        if self.n == 0:
            return FrozenScaler(None, None)
        mean = self._sum / self.n
        spread = np.sqrt(np.maximum(self._sum2 / self.n - mean * mean, 1e-12))
        return FrozenScaler(mean, spread)


class FrozenScaler:
    def __init__(self, mean, spread):
        self.mean, self.spread = mean, spread

    def __call__(self, X: np.ndarray) -> np.ndarray:
        X = np.asarray(X, dtype=np.float64)
        return X if self.mean is None else (X - self.mean) / self.spread


def _balanced_weights(y: np.ndarray) -> np.ndarray:
    positive = float(y.mean())
    return np.where(y == 1, 0.5 / max(positive, 1e-9), 0.5 / max(1 - positive, 1e-9))


class LogisticLearner:
    name = "logistic (NumPy)"

    def __init__(self, l2: float = 1.0, iterations: int = 15):
        self.l2 = float(l2)
        self.iterations = int(iterations)
        self.beta = None

    def fit(self, X: np.ndarray, y: np.ndarray, weights: np.ndarray | None = None) -> "LogisticLearner":
        X = np.asarray(X, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        w = _balanced_weights(y) if weights is None else np.asarray(weights, dtype=np.float64)
        design = np.column_stack([X, np.ones(len(X))])
        penalty = self.l2 * np.eye(design.shape[1])
        penalty[-1, -1] = 1e-6
        beta = np.zeros(design.shape[1])
        for _ in range(self.iterations):
            p = 1.0 / (1.0 + np.exp(-np.clip(design @ beta, -30, 30)))
            hessian = design.T @ ((w * p * (1 - p) + 1e-9)[:, None] * design) + penalty
            gradient = design.T @ (w * (p - y)) + penalty @ beta
            beta = beta - np.linalg.solve(hessian, gradient)
        self.beta = beta
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        X = np.asarray(X, dtype=np.float64)
        return 1.0 / (1.0 + np.exp(-np.clip(np.column_stack([X, np.ones(len(X))]) @ self.beta, -30, 30)))


class ForestLearner:
    name = "random forest (scikit-learn)"

    def __init__(self, trees: int = 40, seed: int = 0):
        from sklearn.ensemble import RandomForestClassifier

        self._model = RandomForestClassifier(n_estimators=int(trees), class_weight="balanced_subsample",
                                             random_state=int(seed), n_jobs=1)

    def fit(self, X: np.ndarray, y: np.ndarray, weights: np.ndarray | None = None) -> "ForestLearner":
        self._model.fit(np.asarray(X, dtype=np.float64), np.asarray(y).astype(int), sample_weight=weights)
        return self

    def predict(self, X: np.ndarray) -> np.ndarray:
        X = np.asarray(X, dtype=np.float64)
        classes = list(self._model.classes_)
        if 1 not in classes:
            return np.zeros(len(X))
        return self._model.predict_proba(X)[:, classes.index(1)]


LEARNERS = ("auto", "forest", "logistic")


def make_learner(kind: str = "auto"):
    """A fresh learner. ``auto`` is the forest when scikit-learn is
    installed, else logistic; ``forest`` without scikit-learn says how to
    install it."""
    if kind not in LEARNERS:
        raise ValueError(f"learner {kind!r} is not one of {', '.join(LEARNERS)}")
    if kind == "logistic" or (kind == "auto" and not scikit_learn_available()):
        return LogisticLearner()
    if not scikit_learn_available():
        raise RuntimeError("the forest learner needs scikit-learn: pip install \"imswitch2[autoroi]\" "
                           "(or choose the logistic learner)")
    return ForestLearner()
