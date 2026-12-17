"""Polarisation maths shared by acquisition mocks, live display and analysis.

Conventions (stated once, used everywhere):

- azimuth ψ ∈ [−π/2, π/2] and ellipticity angle χ ∈ [−π/4, π/4], in radians;
- normalised Stokes direction of the polarised part
  ``s = (cos2χ·cos2ψ, cos2χ·sin2ψ, sin2χ)`` on the Poincaré sphere;
- full Stokes vector ``S = P·(1, d·s)`` with power ``P`` and degree of
  polarisation ``d``;
- handedness: ``s3 > 0`` is called **right circular** by default
  (``RCP_SIGN = +1``). Whether that matches the instrument's own convention
  must be verified on the rig with a known quarter-wave plate
  (``docs/design/plans/transient-instruments-step-scans.md`` §9.3); the
  convention is a parameter, never implicit.

Angles are never averaged arithmetically: ψ = −89° and ψ = +89° describe
nearly the same orientation. Points are aggregated as Stokes vectors.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import numpy as np

#: Sign of s3 that is called right circular.
RCP_SIGN = 1.0


# ----------------------------------------------------------- conversions
def direction_from_angles(azimuth, ellipticity) -> np.ndarray:
    """(…, 3) unit Stokes direction from azimuth and ellipticity (rad)."""
    psi = np.asarray(azimuth, dtype=float)
    chi = np.asarray(ellipticity, dtype=float)
    c2chi = np.cos(2 * chi)
    return np.stack(
        [c2chi * np.cos(2 * psi), c2chi * np.sin(2 * psi), np.sin(2 * chi)],
        axis=-1,
    )


def angles_from_direction(direction) -> Tuple[np.ndarray, np.ndarray]:
    """Azimuth and ellipticity (rad) of a (…, 3) Stokes direction."""
    s = np.asarray(direction, dtype=float)
    norm = np.linalg.norm(s, axis=-1)
    with np.errstate(invalid='ignore', divide='ignore'):
        unit = s / norm[..., None]
    chi = 0.5 * np.arcsin(np.clip(unit[..., 2], -1.0, 1.0))
    psi = 0.5 * np.arctan2(unit[..., 1], unit[..., 0])
    return psi, chi


def stokes_from_samples(azimuth, ellipticity, dop=None, power=None) -> np.ndarray:
    """(N, 4) Stokes vectors; unit power / full polarisation if absent."""
    direction = direction_from_angles(azimuth, ellipticity)
    n = direction.shape[0]
    d = np.ones(n) if dop is None else np.asarray(dop, dtype=float)
    p = np.ones(n) if power is None else np.asarray(power, dtype=float)
    return np.column_stack([p, (p * d)[:, None] * direction])


def angular_distance_deg(a, b) -> np.ndarray:
    """Angle on the Poincaré sphere between unit directions, in degrees."""
    dot = np.sum(np.asarray(a, float) * np.asarray(b, float), axis=-1)
    return np.degrees(np.arccos(np.clip(dot, -1.0, 1.0)))


# -------------------------------------------------------------- Mueller model
def retarder_mueller(retardance: float, fast_axis: float) -> np.ndarray:
    """Mueller matrix of a linear retarder (radians)."""
    c, s = math.cos(2 * fast_axis), math.sin(2 * fast_axis)
    cd, sd = math.cos(retardance), math.sin(retardance)
    return np.array([
        [1.0, 0.0, 0.0, 0.0],
        [0.0, c * c + s * s * cd, c * s * (1 - cd), -s * sd],
        [0.0, c * s * (1 - cd), s * s + c * c * cd, c * sd],
        [0.0, s * sd, -c * sd, cd],
    ])


@dataclass(frozen=True)
class TwoPlateModel:
    """Input state → plate 1 → plate 2. Angles of the plates in degrees.

    ``offset*_deg`` are the fast-axis angles at a rotator reading of 0°.
    """

    retardance1: float = math.pi / 2       # quarter-wave
    retardance2: float = math.pi            # half-wave
    offset1_deg: float = 0.0
    offset2_deg: float = 0.0
    input_stokes: Tuple[float, float, float, float] = (1.0, 1.0, 0.0, 0.0)

    def output(self, angle1_deg: float, angle2_deg: float) -> np.ndarray:
        m1 = retarder_mueller(self.retardance1, math.radians(angle1_deg + self.offset1_deg))
        m2 = retarder_mueller(self.retardance2, math.radians(angle2_deg + self.offset2_deg))
        return m2 @ m1 @ np.asarray(self.input_stokes, dtype=float)


# ---------------------------------------------------------------- aggregation
@dataclass(frozen=True)
class PolarisationAggregate:
    """One point's polarisation, from its raw paired samples."""

    n: int
    #: False when the mean polarised vector has no direction (zero power or
    #: a vanishing mean vector): such a point is never matched.
    defined: bool
    direction: np.ndarray        # unit (3,), NaN if undefined
    azimuth: float               # rad, from the mean direction
    ellipticity: float           # rad
    #: Mean of the instrument-reported DOP of each sample (light within a read).
    dop_instrument: float
    #: |mean polarised Stokes| / mean S0 — also falls when the state wanders.
    dop_aggregate: float
    #: RMS angle (deg) of the samples' directions from the mean direction.
    dispersion_deg: float
    power_mean: float
    power_std: float


def aggregate_polarisation(azimuth, ellipticity, dop=None, power=None) -> PolarisationAggregate:
    psi = np.asarray(azimuth, dtype=float)
    n = int(psi.size)
    nan3 = np.full(3, np.nan)
    if n == 0:
        return PolarisationAggregate(0, False, nan3, math.nan, math.nan,
                                     math.nan, math.nan, math.nan, math.nan, math.nan)
    stokes = stokes_from_samples(azimuth, ellipticity, dop, power)
    s0 = float(np.mean(stokes[:, 0]))
    pol = np.mean(stokes[:, 1:], axis=0)
    pol_norm = float(np.linalg.norm(pol))
    dop_instrument = float(np.mean(dop)) if dop is not None else math.nan
    power_values = np.asarray(power, dtype=float) if power is not None else None
    power_mean = float(np.mean(power_values)) if power_values is not None else math.nan
    power_std = float(np.std(power_values, ddof=1)) if power_values is not None and n > 1 else (
        0.0 if power_values is not None else math.nan)
    if not (s0 > 0.0) or not (pol_norm > 1e-12):
        return PolarisationAggregate(n, False, nan3, math.nan, math.nan, dop_instrument,
                                     0.0 if s0 > 0 else math.nan, math.nan,
                                     power_mean, power_std)
    direction = pol / pol_norm
    sample_dirs = direction_from_angles(psi, ellipticity)
    spread = angular_distance_deg(sample_dirs, direction[None, :])
    psi_mean, chi_mean = angles_from_direction(direction)
    return PolarisationAggregate(
        n=n, defined=True, direction=direction,
        azimuth=float(psi_mean), ellipticity=float(chi_mean),
        dop_instrument=dop_instrument, dop_aggregate=pol_norm / s0,
        dispersion_deg=float(np.sqrt(np.mean(spread ** 2))),
        power_mean=power_mean, power_std=power_std,
    )


# ------------------------------------------------------------------ targets
@dataclass(frozen=True)
class Target:
    name: str
    direction: np.ndarray


def default_targets(linear_step_deg: float = 10.0, *, rcp_sign: float = RCP_SIGN) -> List[Target]:
    """Right and left circular, and linear states every ``linear_step_deg``."""
    targets = [
        Target('RCP', np.array([0.0, 0.0, rcp_sign])),
        Target('LCP', np.array([0.0, 0.0, -rcp_sign])),
    ]
    count = int(round(180.0 / linear_step_deg))
    for k in range(count):
        theta = k * linear_step_deg
        rad = math.radians(theta)
        targets.append(Target(
            f'linear {theta:g}°',
            np.array([math.cos(2 * rad), math.sin(2 * rad), 0.0]),
        ))
    return targets


# ----------------------------------------------------------------- matching
PASS = 'pass'
FAILED = 'failed'
UNQUALIFIED = 'unqualified'


@dataclass(frozen=True)
class Match:
    target: str
    #: Index into the candidate points, or ``None`` if no point is eligible.
    index: Optional[int]
    distance_deg: float
    status: str


def match_targets(
    targets: Sequence[Target],
    directions: np.ndarray,
    eligible: np.ndarray,
    verified: np.ndarray,
    threshold_deg: float,
) -> List[Match]:
    """Per target, a qualifying VERIFIED point first; eligibility is decided first.

    ``eligible`` must already combine committed status, a defined direction
    and the DOP criteria — a closer ineligible point never hides an eligible
    one. Among eligible points:

    1. the nearest verified point within the threshold → ``pass``;
    2. else the nearest unverified point within the threshold →
       ``unqualified`` (exploratory: it may reach the target, timing not
       verified);
    3. else the nearest verified point → ``failed``;
    4. only unverified points, none within the threshold → ``unqualified``
       (unverified data can establish neither a pass nor a failure).

    An unverified point never hides a qualifying verified one.
    """
    directions = np.asarray(directions, dtype=float)
    eligible = np.asarray(eligible, dtype=bool)
    verified = np.asarray(verified, dtype=bool)
    sure = np.flatnonzero(eligible & verified)
    unsure = np.flatnonzero(eligible & ~verified)
    matches = []
    for target in targets:
        best_sure = _nearest(directions, sure, target.direction)
        best_unsure = _nearest(directions, unsure, target.direction)
        if best_sure is not None and best_sure[1] <= threshold_deg:
            matches.append(Match(target.name, best_sure[0], best_sure[1], PASS))
        elif best_unsure is not None and best_unsure[1] <= threshold_deg:
            matches.append(Match(target.name, best_unsure[0], best_unsure[1], UNQUALIFIED))
        elif best_sure is not None:
            matches.append(Match(target.name, best_sure[0], best_sure[1], FAILED))
        elif best_unsure is not None:
            matches.append(Match(target.name, best_unsure[0], best_unsure[1], UNQUALIFIED))
        else:
            matches.append(Match(target.name, None, math.nan, FAILED))
    return matches


def _nearest(directions, candidates, direction):
    if candidates.size == 0:
        return None
    distance = angular_distance_deg(directions[candidates], direction[None, :])
    best = int(np.argmin(distance))
    return int(candidates[best]), float(distance[best])


# ------------------------------------------------- fitting and inverting a model
def _retarder_stack(retardance: float, fast_axis) -> np.ndarray:
    """(N, 4, 4) Mueller matrices of one retarder at N fast-axis angles (rad)."""
    axis = np.atleast_1d(np.asarray(fast_axis, dtype=float))
    c, s = np.cos(2 * axis), np.sin(2 * axis)
    cd, sd = math.cos(retardance), math.sin(retardance)
    m = np.zeros((axis.size, 4, 4))
    m[:, 0, 0] = 1.0
    m[:, 1, 1] = c * c + s * s * cd
    m[:, 1, 2] = m[:, 2, 1] = c * s * (1 - cd)
    m[:, 1, 3] = -s * sd
    m[:, 2, 2] = s * s + c * c * cd
    m[:, 2, 3] = c * sd
    m[:, 3, 1] = s * sd
    m[:, 3, 2] = -c * sd
    m[:, 3, 3] = cd
    return m


def model_directions(model: 'TwoPlateModel', angle1_deg, angle2_deg) -> np.ndarray:
    """(N, 3) unit direction of the output polarised part, for N angle pairs."""
    a1 = np.atleast_1d(np.asarray(angle1_deg, dtype=float))
    a2 = np.atleast_1d(np.asarray(angle2_deg, dtype=float))
    a1, a2 = np.broadcast_arrays(a1, a2)
    m1 = _retarder_stack(model.retardance1, np.radians(a1 + model.offset1_deg))
    m2 = _retarder_stack(model.retardance2, np.radians(a2 + model.offset2_deg))
    out = np.einsum('nij,njk,k->ni', m2, m1, np.asarray(model.input_stokes, dtype=float))
    vec = out[:, 1:]
    norm = np.linalg.norm(vec, axis=1, keepdims=True)
    return vec / np.where(norm > 1e-12, norm, 1.0)


@dataclass(frozen=True)
class ModelFit:
    model: 'TwoPlateModel'
    #: RMS angle on the Poincaré sphere between measured and fitted states (deg).
    rms_deg: float
    max_deg: float
    n_points: int


def _model_from_params(p) -> 'TwoPlateModel':
    psi, chi = float(p[4]), float(p[5])
    s = direction_from_angles(psi, chi)
    return TwoPlateModel(retardance1=float(p[0]), retardance2=float(p[1]),
                         offset1_deg=float(p[2]), offset2_deg=float(p[3]),
                         input_stokes=(1.0, float(s[0]), float(s[1]), float(s[2])))


def fit_two_plate_model(angle1_deg, angle2_deg, directions) -> ModelFit:
    """Fit a two-retarder model (retardances, zero offsets, input polarisation)
    to measured output directions. Plate 1 is the first in the beam.

    Offsets are only known modulo 180° (a waveplate looks the same turned by
    180°) and the plates' zero positions are not known beforehand, so the fit
    starts from a coarse grid of offsets and keeps the best result.
    """
    from scipy.optimize import least_squares

    a1 = np.asarray(angle1_deg, dtype=float)
    a2 = np.asarray(angle2_deg, dtype=float)
    meas = np.asarray(directions, dtype=float)
    ok = np.all(np.isfinite(meas), axis=1) & np.isfinite(a1) & np.isfinite(a2)
    a1, a2, meas = a1[ok], a2[ok], meas[ok]
    if len(a1) < 8:
        raise ValueError(f'a polarisation model needs at least 8 measured states, got {len(a1)}')

    def residual(p):
        return (model_directions(_model_from_params(p), a1, a2) - meas).ravel()

    best = None
    for off1 in range(0, 180, 30):
        for off2 in range(0, 180, 30):
            start = [math.pi / 2, math.pi, off1, off2, 0.0, 0.0]
            sol = least_squares(residual, start, max_nfev=60)
            if best is None or sol.cost < best.cost:
                best = sol
    sol = least_squares(residual, best.x, max_nfev=400)
    model = _model_from_params(sol.x)
    err = angular_distance_deg(model_directions(model, a1, a2), meas)
    model = TwoPlateModel(model.retardance1, model.retardance2,
                          model.offset1_deg % 180.0, model.offset2_deg % 180.0,
                          model.input_stokes)
    return ModelFit(model, float(np.sqrt(np.mean(err ** 2))), float(np.max(err)), int(len(a1)))


@dataclass(frozen=True)
class AngleSolution:
    angle1_deg: float
    angle2_deg: float
    #: Distance (deg on the Poincaré sphere) between the requested state and
    #: what the model predicts at these angles.
    predicted_error_deg: float


def solve_angles(model: 'TwoPlateModel', target_direction, *, step_deg: float = 3.0,
                 candidates=None) -> AngleSolution:
    """Plate angles (each in [0, 180)) that make ``target_direction``.

    ``candidates`` is an optional list of ``(angle1, angle2)`` pairs to prefer
    (e.g. the measured points): the search starts from the best of the grid and
    of those, then refines. A target no pair of plates can reach (the model
    covers only part of the sphere) returns the closest reachable state, with
    its ``predicted_error_deg`` saying how far that is.
    """
    from scipy.optimize import least_squares

    target = np.asarray(target_direction, dtype=float)
    target = target / np.linalg.norm(target)
    axis = np.arange(0.0, 180.0, step_deg)
    g1, g2 = np.meshgrid(axis, axis, indexing='ij')
    g1, g2 = g1.ravel(), g2.ravel()
    if candidates is not None and len(candidates):
        extra = np.asarray(candidates, dtype=float).reshape(-1, 2)
        g1 = np.concatenate([g1, extra[:, 0]])
        g2 = np.concatenate([g2, extra[:, 1]])
    dist = angular_distance_deg(model_directions(model, g1, g2), target[None, :])
    order = np.argsort(dist)[:5]
    best = None
    for i in order:
        sol = least_squares(
            lambda p: model_directions(model, p[0], p[1])[0] - target,
            [g1[i], g2[i]], max_nfev=100)
        if best is None or sol.cost < best.cost:
            best = sol
    a1, a2 = float(best.x[0] % 180.0), float(best.x[1] % 180.0)
    err = float(angular_distance_deg(model_directions(model, a1, a2)[0], target))
    return AngleSolution(a1, a2, err)
