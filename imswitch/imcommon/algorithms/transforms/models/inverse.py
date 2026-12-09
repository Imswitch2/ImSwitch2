"""The exact inverse of a forward model that has no closed-form one.

A calibration is fitted once, in one direction; the other direction is the
same mapping solved backwards, not a second fitted model. For a polynomial
that means solving ``forward(p) = q`` for ``p`` by Newton's method on the
forward model itself, so ``A -> B -> A`` closes to solver precision and
there is one source of truth. (Why one fit and not two: see "Why one fit
and an exact inverse" in ``docs/image-transform-module-plan.md``.)

The solver, :func:`newton_solve`, is the one implementation used by this
module's :class:`InverseTransform` and by the smart pipeline's
``Polynomial3``:

* **Start**: an exactly invertible approximation -- by default the affine
  that best follows the forward model over its calibrated domain
  (:func:`affine_start`); a caller may pass a better guess.
* **Steps**: Newton with the analytic Jacobian when the forward model
  provides one (:meth:`TransformModel.jacobian`), else central finite
  differences; a step that does not reduce the residual is halved
  (backtracking), so a strongly curved map still converges.
* **Stop**: when a step is smaller than ``tolerance`` in the *source*
  frame's units (default ``1e-9`` of the domain's extent), after at most
  ``max_iterations`` steps.
* **Refuse**: a point whose solution lies outside the forward model's
  calibrated field, or that does not converge, raises
  :class:`~..base.OutsideCalibratedField` -- the same error and text as the
  forward model gives for a point outside its field (one rule for both
  directions); a singular or ill-conditioned Jacobian -- the mapping folds,
  so it is not invertible there -- raises :class:`InverseNotAvailable`
  (:func:`fold_problem` checks the whole field once, when the inverse is
  made).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

import numpy as np

from ..base import (
    OutsideCalibratedField,
    TransformModel,
    as_points,
    model_from_params,
    outside_field_mask,
    outside_field_message,
    register_model,
)

__all__ = [
    "InverseNotAvailable",
    "InverseTransform",
    "NewtonResult",
    "affine_start",
    "domain_grid",
    "finite_difference_jacobian",
    "fold_problem",
    "newton_solve",
]

#: Newton steps before a point counts as not converging.
MAX_ITERATIONS = 50
#: A Jacobian whose smaller singular value is below this fraction of its
#: larger one is ill-conditioned: the mapping folds (or nearly) there.
CONDITION_LIMIT = 1e-8
#: Points solved per chunk (bounds the memory of a dense resampling grid).
CHUNK = 1 << 18


class InverseNotAvailable(ValueError):
    """There is no inverse here: a mapping that folds, no calibrated domain
    to solve on, or a point that does not converge. (A point outside the
    calibrated field raises :class:`~..base.OutsideCalibratedField`, the
    same error, with the same text, as the forward direction.)"""


@dataclass(frozen=True)
class NewtonResult:
    """``points`` (the solutions), ``converged`` and ``singular`` (per
    point: the Jacobian was singular or ill-conditioned on the way), and the
    number of ``iterations`` used."""

    points: np.ndarray
    converged: np.ndarray
    singular: np.ndarray
    iterations: int


def finite_difference_jacobian(forward: Callable[[np.ndarray], np.ndarray], points: np.ndarray,
                               *, step: float | np.ndarray | None = None) -> np.ndarray:
    """``(N, out, in)`` central differences of ``forward`` at ``points``;
    ``step`` defaults to ``1e-6 * max(1, |p|)`` per coordinate."""
    points = np.asarray(points, dtype=np.float64)
    if step is None:
        step = 1e-6 * np.maximum(1.0, np.abs(points))
    step = np.broadcast_to(np.asarray(step, dtype=np.float64), points.shape)
    columns = []
    for axis in range(points.shape[1]):
        up, down = points.copy(), points.copy()
        up[:, axis] += step[:, axis]
        down[:, axis] -= step[:, axis]
        columns.append((np.asarray(forward(up)) - np.asarray(forward(down))) / (2.0 * step[:, axis, None]))
    return np.stack(columns, axis=2)


def _ill_conditioned(jacobian: np.ndarray) -> np.ndarray:
    """Per matrix: not finite, or smaller / larger singular value below
    :data:`CONDITION_LIMIT`."""
    finite = np.all(np.isfinite(jacobian), axis=(1, 2))
    safe = np.where(finite[:, None, None], jacobian, 0.0)
    if safe.shape[1:] == (2, 2):
        # Squared singular values: (F +- sqrt(F^2 - 4 det^2)) / 2, F the squared
        # Frobenius norm; their product is det^2, so small / large = |det| / large.
        a, b, c, d = safe[:, 0, 0], safe[:, 0, 1], safe[:, 1, 0], safe[:, 1, 1]
        frob = a * a + b * b + c * c + d * d
        det = a * d - b * c
        large = (frob + np.sqrt(np.maximum(frob * frob - 4.0 * det * det, 0.0))) / 2.0
        ratio = np.abs(det) / np.where(large > 0, large, np.inf)
    else:
        values = np.linalg.svd(safe, compute_uv=False)
        ratio = values[:, -1] / np.where(values[:, 0] > 0, values[:, 0], np.inf)
    return ~finite | (ratio < CONDITION_LIMIT)


def _solve_linear(jacobian: np.ndarray, rhs: np.ndarray) -> np.ndarray:
    if jacobian.shape[1:] == (2, 2):
        a, b, c, d = jacobian[:, 0, 0], jacobian[:, 0, 1], jacobian[:, 1, 0], jacobian[:, 1, 1]
        det = a * d - b * c
        return np.column_stack([(d * rhs[:, 0] - b * rhs[:, 1]) / det, (a * rhs[:, 1] - c * rhs[:, 0]) / det])
    return np.linalg.solve(jacobian, rhs[..., None])[..., 0]


def newton_solve(forward: Callable[[np.ndarray], np.ndarray], targets: Any, start: Any, *,
                 jacobian: Callable[[np.ndarray], np.ndarray] | None = None, tolerance: float = 1e-9,
                 max_iterations: int = MAX_ITERATIONS) -> NewtonResult:
    """Solve ``forward(p) = targets`` for ``p``, from ``start``, vectorised.

    ``forward`` maps ``(N, n)`` to ``(N, n)``; ``jacobian`` (optional) gives
    ``(N, n, n)`` -- without it central differences are used. A point has
    converged when its Newton step is below ``tolerance`` (source units); a
    step that raises the residual is halved up to 30 times. Points
    whose Jacobian is singular or ill-conditioned stop and are flagged
    ``singular``. Nothing is raised: the caller decides what a failure
    means (see :class:`InverseTransform`)."""
    targets = np.asarray(targets, dtype=np.float64)
    x = np.array(start, dtype=np.float64, copy=True)
    count = len(x)
    converged = np.zeros(count, dtype=bool)
    singular = np.zeros(count, dtype=bool)
    derivative = jacobian if jacobian is not None else (lambda p: finite_difference_jacobian(forward, p))
    active = np.arange(count)
    iterations = 0
    residual = np.asarray(forward(x), dtype=np.float64) - targets if count else np.empty_like(x)
    while len(active) and iterations < int(max_iterations):
        iterations += 1
        xa, ra = x[active], residual[active]
        jac = np.asarray(derivative(xa), dtype=np.float64)
        bad = _ill_conditioned(jac)
        if bad.any():
            singular[active[bad]] = True
            active, xa, ra, jac = active[~bad], xa[~bad], ra[~bad], jac[~bad]
            if not len(active):
                break
        step = _solve_linear(jac, -ra)
        # The residual may not grow (beyond rounding at the solution).
        norm = np.linalg.norm(ra, axis=1) + 1e-12 * (1.0 + np.max(np.abs(targets[active]), axis=1))
        factor = np.ones(len(active))
        trial = xa + step
        trial_residual = np.asarray(forward(trial), dtype=np.float64) - targets[active]
        worse = ~(np.linalg.norm(trial_residual, axis=1) <= norm)
        for _ in range(30):            # backtracking: halve a step that does not help
            idx = np.flatnonzero(worse)
            if not len(idx):
                break
            factor[idx] *= 0.5
            trial[idx] = xa[idx] + factor[idx, None] * step[idx]
            trial_residual[idx] = np.asarray(forward(trial[idx]), dtype=np.float64) - targets[active[idx]]
            worse[idx] = ~(np.linalg.norm(trial_residual[idx], axis=1) <= norm[idx])
        x[active], residual[active] = trial, trial_residual
        # Converged: the Newton step (before any halving) is below the tolerance.
        done = (np.linalg.norm(step, axis=1) <= tolerance) & np.all(np.isfinite(trial), axis=1)
        converged[active[done]] = True
        active = active[~done]
    return NewtonResult(points=x, converged=converged, singular=singular, iterations=iterations)


def domain_grid(low: Any, high: Any, samples: int = 9) -> np.ndarray:
    """A regular ``samples`` per axis grid over ``[low, high]``."""
    low, high = np.asarray(low, dtype=np.float64), np.asarray(high, dtype=np.float64)
    axes = [np.linspace(lo, hi, int(samples)) if hi > lo else np.array([lo]) for lo, hi in zip(low, high)]
    return np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, len(axes))


def affine_start(forward: Callable[[np.ndarray], np.ndarray], low: Any, high: Any) -> np.ndarray:
    """``(n+1, n+1)`` homogeneous matrix of the affine that best maps
    ``forward``'s output back to its input over ``[low, high]`` (least
    squares on a grid): the starting guess, exactly invertible."""
    grid = domain_grid(low, high, 9)
    mapped = np.asarray(forward(grid), dtype=np.float64)
    design = np.column_stack([mapped, np.ones(len(mapped))])
    solution, *_ = np.linalg.lstsq(design, grid, rcond=None)
    ndim = grid.shape[1]
    matrix = np.eye(ndim + 1)
    matrix[:ndim, :] = solution.T
    return matrix


def fold_problem(jacobian: Callable[[np.ndarray], np.ndarray], low: Any, high: Any, *,
                 samples: int = 65) -> str | None:
    """Why the mapping is not invertible over ``[low, high]``, or ``None``:
    its Jacobian is singular or ill-conditioned somewhere on a grid of the
    domain, or its determinant changes sign (the mapping folds back over
    itself, so two points land in the same place)."""
    grid = domain_grid(low, high, samples)
    jac = np.asarray(jacobian(grid), dtype=np.float64)
    bad = _ill_conditioned(jac)
    det = np.linalg.det(np.where(np.isfinite(jac), jac, 0.0))
    flips = bool(np.any(det > 0) and np.any(det < 0))
    if not bad.any() and not flips:
        return None
    where = grid[np.flatnonzero(bad)[0]] if bad.any() else grid[int(np.argmin(np.abs(det)))]
    at = ", ".join(f"{value:.4g}" for value in where)
    return (f"the mapping folds inside its calibrated field (its Jacobian is singular near ({at})), so it is not "
            "invertible there: fit a lower degree, or use beads that cover the field more evenly")


class InverseTransform(TransformModel):
    """The exact inverse of ``forward``: ``map_points(q)`` solves
    ``forward(p) = q`` (see the module docstring); :meth:`inverse` is
    ``forward`` itself.

    It is field-limited like its forward model, with the same rule and the
    same error: only points whose solution lies inside ``forward``'s
    calibrated field (``domain_min`` .. ``domain_max`` plus
    :data:`~..base.DOMAIN_MARGIN`) are answered; anything else raises
    :class:`~..base.OutsideCalibratedField`. :meth:`map_points_masked`
    gives the solutions with a validity mask instead. Making one checks the
    whole field for a fold and refuses a mapping that has one.
    """

    kind = "inverse"

    def __init__(self, forward: TransformModel, *, tolerance: float | None = None,
                 max_iterations: int = MAX_ITERATIONS) -> None:
        if not isinstance(forward, TransformModel):
            raise TypeError(f"forward must be a TransformModel, got {type(forward).__name__}")
        low = getattr(forward, "domain_min", None)
        high = getattr(forward, "domain_max", None)
        if low is None or high is None:
            raise InverseNotAvailable(
                f"a {forward.kind} model records no calibrated field to solve its inverse on")
        self._forward = forward
        self._low = np.asarray(low, dtype=np.float64)
        self._high = np.asarray(high, dtype=np.float64)
        extent = float(np.max(self._high - self._low, initial=0.0))
        self._tolerance = float(tolerance) if tolerance is not None else 1e-9 * max(1.0, extent)
        self._max_iterations = int(max_iterations)
        problem = fold_problem(forward.jacobian, self._low, self._high)
        if problem is not None:
            raise InverseNotAvailable(problem)
        self._start = affine_start(self._evaluate, self._low, self._high)

    def _evaluate(self, points: np.ndarray) -> np.ndarray:
        # The solver's iterates may step past the field on the way; the
        # forward model is evaluated there, the answer is checked afterwards.
        return self._forward.map_points_masked(points, extrapolate=True)[0]

    def __repr__(self) -> str:
        return f"InverseTransform({self._forward!r})"

    @property
    def forward(self) -> TransformModel:
        return self._forward

    @property
    def ndim(self) -> int:
        return self._forward.ndim

    @property
    def domain(self) -> tuple[np.ndarray, np.ndarray]:
        """``(low, high)`` of the *output*: the forward model's calibrated field."""
        return self._low.copy(), self._high.copy()

    @property
    def tolerance(self) -> float:
        return self._tolerance

    @property
    def field_limited(self) -> bool:
        return True

    @property
    def has_analytic_inverse(self) -> bool:
        return True        # its inverse is the forward model, in closed form

    @property
    def has_exact_inverse(self) -> bool:
        return True

    @property
    def solved_numerically(self) -> bool:
        return True

    def solve(self, points: Any, *, extrapolate: bool = False) -> tuple[np.ndarray, np.ndarray, Exception | None]:
        """``(solutions, valid, error)``: ``valid`` is False for a point
        that did not converge, met a singular Jacobian or (unless
        ``extrapolate``) lands outside the calibrated field; ``error`` is
        the exception :meth:`map_points` raises for them (``None`` when all
        are valid)."""
        targets = as_points(points, self.ndim)
        out = np.empty_like(targets)
        valid = np.zeros(len(targets), dtype=bool)
        counts = {"singular": 0, "converge": 0, "outside": 0}
        linear, offset = self._start[:-1, :-1], self._start[:-1, -1]
        for begin in range(0, len(targets), CHUNK):
            chunk = targets[begin:begin + CHUNK]
            result = newton_solve(self._evaluate, chunk, chunk @ linear.T + offset,
                                  jacobian=self._forward.jacobian, tolerance=self._tolerance,
                                  max_iterations=self._max_iterations)
            solved = result.converged & ~result.singular
            inside = np.ones(len(chunk), dtype=bool) if extrapolate else \
                ~outside_field_mask(result.points, self._low, self._high)
            counts["singular"] += int(np.count_nonzero(result.singular))
            counts["converge"] += int(np.count_nonzero(~result.converged & ~result.singular))
            counts["outside"] += int(np.count_nonzero(solved & ~inside))
            out[begin:begin + CHUNK] = result.points
            valid[begin:begin + CHUNK] = solved & inside
        total = len(targets)
        error: Exception | None = None
        if counts["outside"]:
            error = OutsideCalibratedField(outside_field_message(counts["outside"], total, self._low, self._high))
        elif counts["singular"]:
            error = InverseNotAvailable(f"{counts['singular']} of {total} point(s) meet a singular Jacobian: the "
                                        "mapping folds there and is not invertible")
        elif counts["converge"]:
            # Far outside the field Newton may wander off: that is the same refusal.
            error = OutsideCalibratedField(
                outside_field_message(counts["converge"], total, self._low, self._high)
                + f" (no solution within {self._max_iterations} Newton steps)")
        return out, valid, error

    def map_points(self, points: Any) -> np.ndarray:
        solutions, valid, error = self.solve(points)
        if not valid.all():
            raise error
        return solutions

    def map_points_masked(self, points: Any, *, extrapolate: bool = False) -> tuple[np.ndarray, np.ndarray]:
        solutions, valid, _error = self.solve(points, extrapolate=extrapolate)
        return solutions, valid

    def jacobian(self, points: Any) -> np.ndarray:
        """The inverse of the forward Jacobian at the solutions."""
        solutions, _valid = self.map_points_masked(points, extrapolate=True)
        return np.linalg.inv(np.asarray(self._forward.jacobian(solutions), dtype=np.float64))

    def inverse(self) -> TransformModel:
        return self._forward

    def to_params(self) -> dict[str, Any]:
        return {"forward": {"kind": self._forward.kind, "params": self._forward.to_params()}}

    @classmethod
    def from_params(cls, params: Mapping[str, Any]) -> "InverseTransform":
        forward = params.get("forward")
        if not isinstance(forward, Mapping) or "kind" not in forward:
            raise ValueError("an inverse transform needs its forward model ('forward': {kind, params})")
        return cls(model_from_params(str(forward["kind"]), forward.get("params", {})))


register_model(InverseTransform)
