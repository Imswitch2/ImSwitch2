"""Sensorless adaptive optics: correct aberrations from images alone.

A modal search over Zernike modes, after Booth et al., PNAS 99, 5788 (2002),
doi:10.1073/pnas.082544799, and Hall et al., Opt. Express 28, 28987 (2020),
doi:10.1364/OE.401117. No wavefront sensor: an image-quality metric is
measured with each mode biased by -b, 0 and +b around the current
correction. When an outer trial is the best, the three trials move that
way until the middle one is (one more image each move). Near the optimum
the metric falls off roughly like a Gaussian of the residual, so a parabola
through the logs of the three values puts the mode at its vertex. One mode
at a time, over one to a few rounds.

The search is pure logic over two callables, ``apply(coeffs_nm)`` (put this
correction on the corrector: an SLM, a deformable mirror, a simulation) and
``measure()`` (take an image, return its metric). It knows no device and no
thread, so it can be tested without either and driven from a script, a
controller or the virtual microscope.

Coefficients are nm RMS of the Noll-normalised basis
(:mod:`imswitch.imcommon.model.zernike`) and describe the phase the
corrector *adds*: correcting an aberration ``a`` means reaching ``-a``.

Metrics (:func:`fourier_band_metric`, :func:`sharpness_metric`,
:func:`intensity_metric`) take one image; which one suits depends on the
microscope: a band of spatial frequencies for widefield and structured
specimens, the summed intensity for confocal and two-photon point scans,
where aberrations lower the signal through the pinhole.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from imswitch.imcommon.model.zernike import MODE_NAMES

#: Astigmatism, coma, trefoil and primary spherical: the modes that blur an
#: image without moving it (tip, tilt and defocus move it, and a metric
#: cannot tell a moved image from a corrected one).
DEFAULT_MODES = (5, 6, 7, 8, 9, 10, 11)


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def _plane(image) -> np.ndarray:
    a = np.asarray(image, dtype=np.float64)
    if a.ndim != 2:
        raise ValueError(f"a metric takes one 2-D image, not shape {a.shape}")
    return a


def fourier_band_metric(image, low: float = 0.05, high: float = 0.5,
                        background: Optional[float] = None) -> float:
    """Power in a band of spatial frequencies over the total power.

    ``low`` and ``high`` are fractions of the Nyquist frequency of the
    pixel grid. Choose ``high`` below the optical cut-off (2 NA / lambda)
    expressed the same way, so that noise above it does not dominate.
    Dividing by the zero-frequency power makes it insensitive to the
    brightness (bleaching, laser drift). A Hann window suppresses the edge.
    """
    a = _plane(image)
    a = a - (np.percentile(a, 1) if background is None else background)
    window = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1]))
    power = np.abs(np.fft.fft2(a * window)) ** 2
    fy = np.fft.fftfreq(a.shape[0]) * 2.0
    fx = np.fft.fftfreq(a.shape[1]) * 2.0
    f = np.hypot(fy[:, None], fx[None, :])
    band = (f >= low) & (f <= high)
    total = power[0, 0]
    if total <= 0:
        return 0.0
    return float(power[band].sum() / total)


def sharpness_metric(image, background: Optional[float] = None) -> float:
    """Normalised variance: ``sum(I^2) / sum(I)^2`` after the background."""
    a = _plane(image)
    a = np.clip(a - (np.percentile(a, 1) if background is None else background), 0, None)
    s = a.sum()
    return float((a * a).sum() / (s * s)) if s > 0 else 0.0


def intensity_metric(image, background: float = 0.0) -> float:
    """Total signal: for point scans behind a pinhole."""
    return float((_plane(image) - background).sum())


METRICS: Dict[str, Callable[..., float]] = {
    "fourier": fourier_band_metric,
    "sharpness": sharpness_metric,
    "intensity": intensity_metric,
}


# --------------------------------------------------------------------------- #
# The search
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ModalSearch:
    """How to search.

    ``bias_nm`` is the trial amplitude, about 0.5 to 1 rad of phase at the
    detection wavelength (lambda/12 to lambda/6 RMS; 60 nm at 520 nm is
    0.7 rad). Too small and noise decides, too large and the metric is no
    longer Gaussian over the trials (Booth 2002).
    ``max_step_nm`` caps how far one mode moves in one step, bracketing
    included (default ``(max_shifts + 1) * bias_nm``, as far as the trials
    can walk).
    """

    modes: Tuple[int, ...] = DEFAULT_MODES
    bias_nm: float = 60.0
    rounds: int = 2
    max_step_nm: Optional[float] = None
    #: Repeat each measurement and average (noise).
    repeats: int = 1
    #: How far the trials may walk to bracket the maximum, in biases.
    max_shifts: int = 3

    def __post_init__(self):
        if not self.modes or any(int(j) < 1 for j in self.modes):
            raise ValueError("modes are Noll indices, 1 or more")
        if self.bias_nm <= 0 or self.rounds < 1 or self.repeats < 1 or self.max_shifts < 0:
            raise ValueError("bias_nm must be positive; rounds and repeats at least 1; "
                             "max_shifts not negative")
        if self.max_step_nm is not None and self.max_step_nm <= 0:
            raise ValueError("max_step_nm must be positive")

    @property
    def step_limit_nm(self) -> float:
        if self.max_step_nm is not None:
            return self.max_step_nm
        return (self.max_shifts + 1) * self.bias_nm

    @property
    def measurements(self) -> int:
        """Images the search takes at least: three per mode per round, plus
        one at the start and one at the end (each move adds one)."""
        return (3 * len(self.modes) * self.rounds + 2) * self.repeats


@dataclass(frozen=True)
class ModeStep:
    """One mode's three trials and what the search made of them."""

    round: int
    mode: int
    centre_nm: float
    metrics: Tuple[float, float, float]
    new_nm: float
    #: ``vertex`` (fitted), ``shifted <n>`` (fitted after the trials moved
    #: ``n`` biases to bracket the maximum), ``clamped`` (beyond the step
    #: limit), ``best`` (no maximum bracketed: the best trial was taken),
    #: ``flat`` (all three trials scored the same: the mode is kept).
    #: ``metrics`` are the last three trials, centred on the final bracket.
    how: str

    @property
    def name(self) -> str:
        return MODE_NAMES.get(self.mode, f"Z{self.mode}")


@dataclass
class SearchResult:
    correction_nm: Dict[int, float]
    steps: List[ModeStep] = field(default_factory=list)
    start_metric: float = float("nan")
    final_metric: float = float("nan")
    cancelled: bool = False

    @property
    def rms_nm(self) -> float:
        return math.sqrt(sum(c * c for c in self.correction_nm.values()))


def parabola_vertex(bias: float, minus: float, centre: float, plus: float,
                    log: bool = True) -> Tuple[Optional[float], str]:
    """Offset of the maximum through (-b, minus), (0, centre), (b, plus).

    With ``log`` the parabola goes through the logs (a Gaussian through the
    values). Returns ``(offset, "vertex")``, or ``(None, "best")`` when the
    three values have no maximum between them (flat, a minimum, or a value
    not above zero for the log).
    """
    values = (minus, centre, plus)
    if log:
        if min(values) <= 0:
            return None, "best"
        minus, centre, plus = (math.log(v) for v in values)
    curvature = minus + plus - 2.0 * centre
    if not curvature < 0:
        return None, "best"
    return bias * (minus - plus) / (2.0 * curvature), "vertex"


def run_modal_search(apply: Callable[[Mapping[int, float]], None],
                     measure: Callable[[], float],
                     search: ModalSearch = ModalSearch(),
                     start_nm: Optional[Mapping[int, float]] = None,
                     should_stop: Callable[[], bool] = lambda: False,
                     on_step: Optional[Callable[[ModeStep], None]] = None) -> SearchResult:
    """Run the search and leave the corrector at the best correction found.

    ``start_nm`` is the correction to start from (e.g. the last one saved for
    this objective); modes not searched keep their start value. If
    ``should_stop`` turns true the search applies the correction it has and
    returns with ``cancelled`` set.
    """
    correction = {int(j): float(c) for j, c in (start_nm or {}).items()}
    for j in search.modes:
        correction.setdefault(int(j), 0.0)
    result = SearchResult(correction_nm=dict(correction))

    def metric_at(trial: Mapping[int, float]) -> float:
        apply(dict(trial))
        return float(np.mean([measure() for _ in range(search.repeats)]))

    try:
        result.start_metric = metric_at(correction)
        for r in range(search.rounds):
            for j in search.modes:
                if should_stop():
                    result.cancelled = True
                    return result
                centre, how = correction[j], "vertex"
                measured = {}

                def at(offset, j=j, centre=correction[j]):
                    if offset not in measured:
                        trial = dict(correction)
                        trial[j] = centre + offset
                        measured[offset] = metric_at(trial)
                    return measured[offset]

                # Bracket the maximum: while an outer trial beats the
                # centre, move the triple that way (one new image a move).
                # Only a maximum between the trials is interpolated; the
                # metric falls off more slowly than a Gaussian far from the
                # optimum, so a vertex extrapolated from one side overshoots.
                b, k, shifts = search.bias_nm, 0, 0
                while True:
                    trials = [at((k - 1) * b), at(k * b), at((k + 1) * b)]
                    # The middle trial wins ties: a flat or saturated metric
                    # (a dark frame, a shut shutter) must not walk the
                    # corrector.
                    if trials[1] >= max(trials):
                        best = 1
                    else:
                        best = 0 if trials[0] > trials[2] else 2
                    if best == 1 or shifts >= search.max_shifts:
                        break
                    k += 1 if best == 2 else -1
                    shifts += 1
                    how = f"shifted {shifts}"
                if trials[0] == trials[1] == trials[2]:
                    offset, how = 0.0, "flat"
                else:
                    offset, _ = parabola_vertex(b, *trials)
                    if offset is None or best != 1:
                        offset, how = (best - 1) * b, "best"
                offset += k * b
                if abs(offset) > search.step_limit_nm:
                    offset, how = math.copysign(search.step_limit_nm, offset), "clamped"
                centre = correction[j]
                correction[j] = centre + offset
                step = ModeStep(round=r, mode=j, centre_nm=centre,
                                metrics=(trials[0], trials[1], trials[2]),
                                new_nm=correction[j], how=how)
                result.steps.append(step)
                result.correction_nm = dict(correction)
                if on_step is not None:
                    on_step(step)
        result.final_metric = metric_at(correction)
    finally:
        # Whatever happens, the corrector ends at the correction reported.
        apply(dict(result.correction_nm))
    return result


def describe(result: SearchResult, modes: Sequence[int] = ()) -> str:
    """A few lines for a log or a script's output."""
    lines = [f"metric {result.start_metric:.4g} -> {result.final_metric:.4g}"
             + (" (cancelled)" if result.cancelled else "")]
    for j in modes or sorted(result.correction_nm):
        lines.append(f"  Z{j} {MODE_NAMES.get(j, '')}: {result.correction_nm.get(j, 0.0):+.1f} nm")
    return "\n".join(lines)
