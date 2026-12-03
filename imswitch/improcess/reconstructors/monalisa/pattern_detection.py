"""Automatic detection of the MoNaLISA focus pattern, fast or general.

Two detectors share one entry point, :func:`detect_pattern`:

``general``
    :func:`.lattice.detect_lattice` on the 2D spectrum. Finds any Bravais
    lattice (rotated, sheared, staggered, hexagonal) without a period guess,
    followed by :func:`refine_lattice`. It is the robust choice, and costs
    about a second on a 2048 x 2048 frame.

``axis_aligned``
    :func:`detect_axis_aligned_grid`: the classic MoNaLISA assumption of a
    rectangular grid along the camera axes, read from the two 1D projections
    of the frame. Tens of milliseconds on a 2048 x 2048 frame, for live and
    quick processing. The projections are checked for what they cannot
    represent (a tilted, sheared or staggered pattern); when the check fails,
    :func:`detect_pattern` falls back to the general detector and says so.

Both report positions in the pixel-index convention of :class:`.lattice.Lattice`
(``x`` = column, ``y`` = row, pixel centres at integers).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np
from scipy.ndimage import gaussian_filter1d

from .lattice import Lattice, detect_lattice
from .localization_common_adapter import detect_lattice_shared
from .localization_settings import (
    DETECTION_AXIS_ALIGNED,
    DETECTION_GENERAL,
    DETECTION_LABELS,
    DETECTIONS,
    normalize_detection,
)

#: The axis-aligned model is refused, and the general detector used, when it
#: puts a focus this far from where the frame shows it, in pixels.
AXIS_ALIGNED_MAX_ERROR_PX = 0.3

#: A strip of the frame is projected on its own to see whether the pattern is
#: tilted; strips are at least this many periods high.
_MIN_STRIP_PERIODS = 3.0
_MAX_STRIPS = 8

#: Zero padding of the 1D spectra, for the coarse peak search.
_OVERSAMPLE = 8

#: The half of a basis vector, or of a sum of two, is a lattice peak of a
#: coarser or staggered pattern when it is at least this fraction of the
#: weaker basis peak.
_HALF_VECTOR_RATIO = 0.5


class AxisAlignedGridError(ValueError):
    """The frame does not show an axis-aligned rectangular grid."""


@dataclass(frozen=True)
class PatternDetection:
    """A detected lattice, and how it was found."""

    lattice: Lattice
    method: str
    """The detector that produced ``lattice``: one of :data:`DETECTIONS`."""
    requested: str
    """The detector that was asked for."""
    note: str = ""
    """Why ``method`` differs from ``requested``, when it does."""
    diagnostics: dict = field(default_factory=dict, compare=False)

    @property
    def fell_back(self) -> bool:
        return self.method != self.requested

    def describe(self) -> str:
        label = "axis-aligned" if self.method == DETECTION_AXIS_ALIGNED else "general"
        text = f"{label} detection"
        if self.fell_back:
            text += f" (fast detection refused: {self.note})"
        return text


# ----------------------------------------------------------------- 1D tools
def _window(n: int) -> np.ndarray:
    return np.hanning(n) if n > 2 else np.ones(n)


def _component(signal: np.ndarray, weights: np.ndarray, freq: float) -> complex:
    """Windowed DFT of ``signal`` at ``freq`` cycles/px, phase at its centre."""
    n = signal.shape[-1]
    x = np.arange(n) - 0.5 * (n - 1)
    return complex(np.sum(weights * signal * np.exp(-2j * np.pi * freq * x)))


def _refine_frequency(signal: np.ndarray, weights: np.ndarray, freq: float,
                      half_width: float, iterations: int = 40) -> float:
    """The frequency of the largest windowed DFT magnitude near ``freq``.

    Golden-section search over ``freq +/- half_width``; the windowed main
    lobe is unimodal there.
    """
    n = signal.shape[-1]
    x = np.arange(n) - 0.5 * (n - 1)
    weighted = weights * signal

    def magnitude(f: float) -> float:
        return -abs(np.sum(weighted * np.exp(-2j * np.pi * f * x)))

    lo, hi = freq - half_width, freq + half_width
    ratio = (np.sqrt(5.0) - 1.0) / 2.0
    c = hi - ratio * (hi - lo)
    d = lo + ratio * (hi - lo)
    fc, fd = magnitude(c), magnitude(d)
    for _ in range(iterations):
        if fc < fd:
            hi, d, fd = d, c, fc
            c = hi - ratio * (hi - lo)
            fc = magnitude(c)
        else:
            lo, c, fc = c, d, fd
            d = lo + ratio * (hi - lo)
            fd = magnitude(d)
    return 0.5 * (lo + hi)


def _axis_frequency(profile: np.ndarray, min_period: float, max_period: float,
                    significance: float, axis: str) -> float:
    """Fundamental frequency of the foci along one axis, from its projection."""
    n = profile.size
    if n < 2 * min_period:
        raise AxisAlignedGridError(f"The frame is too small along {axis} to see a period")
    weights = _window(n)
    nfft = int(2 ** np.ceil(np.log2(max(_OVERSAMPLE * n, 64))))
    spectrum = np.abs(np.fft.rfft(weights * profile, nfft))
    freqs = np.fft.rfftfreq(nfft)
    low = 1.0 / max_period
    high = 1.0 / min_period
    band = (freqs >= low) & (freqs <= high)
    if band.sum() < 3:
        raise AxisAlignedGridError(f"No usable period band along {axis}")
    floor = float(np.median(spectrum[band]))
    if not np.isfinite(floor) or floor <= 0:
        raise AxisAlignedGridError(f"The projection along {axis} is flat")
    banded = np.where(band, spectrum, 0.0)
    # Local maxima only, so that the skirt of a peak just outside the band
    # is not taken for one inside it.
    interior = np.zeros_like(band)
    interior[1:-1] = (banded[1:-1] >= banded[:-2]) & (banded[1:-1] >= banded[2:])
    candidates = np.flatnonzero(interior & band)
    if candidates.size == 0:
        raise AxisAlignedGridError(f"No periodic structure along {axis}")
    peak = int(candidates[np.argmax(spectrum[candidates])])
    if spectrum[peak] < significance * floor:
        raise AxisAlignedGridError(
            f"no significant period along {axis} "
            f"(peak {spectrum[peak] / floor:.1f}x the spectral floor, "
            f"{significance:g}x needed); a pattern rotated against the camera "
            "axes shows none in projection"
        )
    # The strongest peak of a lattice of spots is its fundamental. A peak at
    # a half or a third of it that is about as strong is the fundamental of
    # a coarser pattern whose own harmonics the strongest one is.
    search = max(1, nfft // n)
    for divisor in (2, 3):
        target = freqs[peak] / divisor
        if target < low:
            continue
        index = int(np.rint(target * nfft))
        lo, hi = max(index - search, 1), min(index + search + 1, spectrum.size - 1)
        local = lo + int(np.argmax(spectrum[lo:hi]))
        if (spectrum[local] >= _HALF_VECTOR_RATIO * spectrum[peak]
                and spectrum[local] >= 0.5 * significance * floor):
            peak = local
            break
    return _refine_frequency(profile, weights, float(freqs[peak]), 1.0 / nfft)


def _detrend(profile: np.ndarray, max_period: float) -> np.ndarray:
    """Remove the background and specimen structure coarser than the pattern."""
    profile = np.asarray(profile, dtype=float)
    if profile.size > 4:
        profile = profile - gaussian_filter1d(profile, max(float(max_period), 1.0), mode="nearest")
    return profile - profile.mean()


def _strips(length: int, period: float) -> list[slice]:
    count = int(np.clip(length // (_MIN_STRIP_PERIODS * period), 1, _MAX_STRIPS))
    edges = np.linspace(0, length, count + 1).round().astype(int)
    return [slice(int(a), int(b)) for a, b in zip(edges[:-1], edges[1:]) if b > a]


def _strip_positions(image_axis_first: np.ndarray, freq: float, max_period: float,
                     strips: list[slice]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Focus position nearest each strip's profile centre, with its weight.

    ``image_axis_first`` has the strip axis first and the measured axis last.
    Returns ``(centres, positions, magnitudes)``: each strip's centre along
    the strip axis, the position along the measured axis of the focus column
    nearest the profile centre (unwrapped across strips), and the strength
    of the strip's component.
    """
    n = image_axis_first.shape[-1]
    weights = _window(n)
    centre = 0.5 * (n - 1)
    period = 1.0 / freq
    phases, magnitudes, centres = [], [], []
    for part in strips:
        profile = _detrend(image_axis_first[part].mean(axis=0), max_period)
        z = _component(profile, weights, freq)
        phases.append(np.angle(z))
        magnitudes.append(abs(z))
        centres.append(0.5 * (part.start + part.stop - 1))
    phases = np.unwrap(np.asarray(phases))
    positions = centre - phases / (2.0 * np.pi) * period
    return np.asarray(centres), positions, np.asarray(magnitudes)


def _crop_component(crop: np.ndarray, freq: np.ndarray) -> float:
    """Magnitude of the windowed 2D DFT of ``crop`` at ``freq`` = (fx, fy)."""
    rows, cols = crop.shape
    ex = np.exp(-2j * np.pi * freq[0] * np.arange(cols))
    ey = np.exp(-2j * np.pi * freq[1] * np.arange(rows))
    return float(abs(ey @ crop @ ex))


def detect_axis_aligned_grid(
    image: np.ndarray,
    min_period: float = 3.0,
    max_period: float | None = None,
    min_peak_significance: float = 8.0,
    max_error_px: float = AXIS_ALIGNED_MAX_ERROR_PX,
) -> Lattice:
    """Detect a rectangular focus grid along the camera axes — fast.

    Reads the period along x from the column profile (the frame averaged
    over its rows) and along y from the row profile: the strongest peak of
    each 1D spectrum in the period band, refined to the maximum of the
    windowed DFT, and the offset from that component's phase at the profile
    centre. One pass over the frame, then only 1D work.

    The model is checked, at the cost of a second pass over the frame:
    profiles of horizontal and vertical strips show a tilt or shear of the
    pattern as a drift of the offset from strip to strip, and a few 2D
    Fourier components of the frame centre show a staggered (centred
    rectangular, hexagonal) arrangement.

    Raises:
        AxisAlignedGridError: The frame shows no periodic pattern along an
            axis, or one that the axis-aligned model would misplace by more
            than ``max_error_px`` anywhere in the frame.
    """
    image = np.asarray(image, dtype=float)
    if image.ndim != 2:
        raise ValueError(f"Expected a 2D image, got {image.ndim}D")
    rows, cols = image.shape
    if max_period is None:
        max_period = min(rows, cols) / 3.0
    if not (0 < min_period < max_period):
        raise ValueError("Need 0 < min_period < max_period")
    significance = float(min_peak_significance)

    profile_x = _detrend(image.mean(axis=0), max_period)
    profile_y = _detrend(image.mean(axis=1), max_period)
    fx = _axis_frequency(profile_x, min_period, max_period, significance, "x")
    fy = _axis_frequency(profile_y, min_period, max_period, significance, "y")
    px, py = 1.0 / fx, 1.0 / fy

    # Offsets and tilt from strips: x positions per band of rows, y
    # positions per band of columns. A drift is a shear of the pattern.
    ys, x_at, wx = _strip_positions(image, fx, max_period, _strips(rows, py))
    xs, y_at, wy = _strip_positions(image.T, fy, max_period, _strips(cols, px))

    def line(centres, positions, weights, extent):
        """Intercept at the middle, slope, drift to the edge, worst residual."""
        if centres.size < 2:
            return float(positions[0]), 0.0, 0.0, 0.0
        w = np.maximum(weights, 1e-12)
        mid = 0.5 * (extent - 1)
        design = np.column_stack([np.ones_like(centres), centres - mid])
        root = np.sqrt(w)[:, None]
        coef, *_ = np.linalg.lstsq(design * root, positions * root[:, 0], rcond=None)
        residual = positions - design @ coef
        return (float(coef[0]), float(coef[1]), abs(float(coef[1])) * extent / 2.0,
                float(np.max(np.abs(residual))))

    x_mid, x_slope, x_drift, x_scatter = line(ys, x_at, wx, rows)
    y_mid, y_slope, y_drift, y_scatter = line(xs, y_at, wy, cols)
    worst = max(x_drift, y_drift, x_scatter, y_scatter)
    if worst > max_error_px:
        if max(x_scatter, y_scatter) <= max_error_px:
            tilt = np.degrees(np.arctan(max(abs(x_slope), abs(y_slope))))
            detail = (f"tilted by about {tilt:.2f} deg, which puts foci up to "
                      f"{worst:.2f} px off an axis-aligned grid")
        else:
            detail = "its position along an axis varies across the frame"
        raise AxisAlignedGridError(f"the pattern is not aligned with the camera axes ({detail})")

    # A staggered pattern projects onto a grid of half its period along one
    # axis. Its true lattice has a peak at half the sum (or difference) of
    # the two axis frequencies; an axis-aligned one does not.
    size = 512
    r0 = max(0, rows // 2 - size // 2)
    c0 = max(0, cols // 2 - size // 2)
    crop = image[r0:r0 + size, c0:c0 + size]
    crop = (crop - crop.mean()) * np.outer(_window(crop.shape[0]), _window(crop.shape[1]))
    base = min(_crop_component(crop, np.array([fx, 0.0])),
               _crop_component(crop, np.array([0.0, fy])))
    for sign in (1.0, -1.0):
        half = _crop_component(crop, np.array([0.5 * fx, 0.5 * sign * fy]))
        if base > 0 and half >= _HALF_VECTOR_RATIO * base:
            raise AxisAlignedGridError(
                "the pattern is staggered (alternate rows or columns are shifted)"
            )

    # (x_mid, y_mid) are a focus column at the frame's middle row and a
    # focus row at its middle column. Their crossing is a focus.
    return Lattice.rectangular(px, py, x_mid, y_mid)


# --------------------------------------------------------- 2D refinement
class _Periodogram:
    """The windowed 2D DFT of a frame near a frequency, with its derivatives.

    ``Z(q) = sum_r a(r) exp(-2 pi i q . (r - c))`` with ``a`` the windowed,
    mean-free frame and ``c`` its centre. The first and second moments of
    the same sum give the gradient and Hessian of ``|Z|^2``: one matrix
    product over the frame per evaluation.
    """

    def __init__(self, image: np.ndarray):
        rows, cols = image.shape
        self.centre = np.array([0.5 * (cols - 1), 0.5 * (rows - 1)])
        self.x = np.arange(cols) - self.centre[0]
        self.y = np.arange(rows) - self.centre[1]
        a = image - image.mean()
        self.a = a * np.outer(_window(rows), _window(cols))

    def moments(self, q: np.ndarray):
        """``Z``, ``(M_x, M_y)`` and ``[[M_xx, M_xy], [M_xy, M_yy]]`` at ``q``."""
        phase_x = 2 * np.pi * q[0] * self.x
        cos_x, sin_x = np.cos(phase_x), np.sin(phase_x)
        basis = np.stack([cos_x, sin_x, self.x * cos_x, self.x * sin_x,
                          self.x ** 2 * cos_x, self.x ** 2 * sin_x], axis=1)
        partial = self.a @ basis  # (rows, 6), real
        # exp(-i phase) = cos - i sin, per power of x.
        px = [partial[:, 2 * k] - 1j * partial[:, 2 * k + 1] for k in range(3)]
        ey = np.exp(-2j * np.pi * q[1] * self.y)
        y, y2 = self.y, self.y ** 2
        z = ey @ px[0]
        mx, my = ey @ px[1], (ey * y) @ px[0]
        mxx, mxy, myy = ey @ px[2], (ey * y) @ px[1], (ey * y2) @ px[0]
        return z, np.array([mx, my]), np.array([[mxx, mxy], [mxy, myy]])

    def component(self, q: np.ndarray) -> complex:
        """``Z(q)``, with real products over the frame only."""
        phase_x = 2 * np.pi * q[0] * self.x
        partial = self.a @ np.stack([np.cos(phase_x), np.sin(phase_x)], axis=1)
        ey = np.exp(-2j * np.pi * q[1] * self.y)
        return complex(ey @ (partial[:, 0] - 1j * partial[:, 1]))

    def power(self, q: np.ndarray) -> float:
        return abs(self.component(q)) ** 2

    def maximize(self, q: np.ndarray, max_step: float, iterations: int = 6) -> np.ndarray:
        """Newton ascent of ``|Z(q)|^2`` from ``q``, steps of at most ``max_step``."""
        q = np.asarray(q, dtype=float).copy()
        current = None
        for _ in range(iterations):
            z, m, mm = self.moments(q)
            current = abs(z) ** 2 if current is None else current
            gradient = 4 * np.pi * np.imag(np.conj(z) * m)
            hessian = 8 * np.pi ** 2 * np.real(
                np.conj(m)[None, :] * m[:, None] - np.conj(z) * mm
            )
            hessian = 0.5 * (hessian + hessian.T)
            try:
                step = -np.linalg.solve(hessian, gradient)
            except np.linalg.LinAlgError:
                break
            if np.any(np.linalg.eigvalsh(hessian) >= 0) or not np.all(np.isfinite(step)):
                # Not inside the main lobe of a maximum: climb the gradient.
                norm = np.linalg.norm(gradient)
                if norm == 0:
                    break
                step = gradient / norm * max_step * 0.25
            length = np.linalg.norm(step)
            if length > max_step:
                step *= max_step / length
            for _ in range(8):
                trial = self.power(q + step)
                if trial > current:
                    break
                step *= 0.5
            else:
                break
            q = q + step
            current = trial
            if np.linalg.norm(step) < 1e-9:
                break
        return q

    def zoom(self, q: np.ndarray, half_width: tuple[float, float], points: int = 13) -> np.ndarray:
        """The grid point of largest ``|Z|`` within ``q +/- half_width``.

        A matrix DFT on a ``points x points`` grid: separable, so it costs
        ``points`` products over the frame. Sparse foci make the periodogram
        ripple next to its peak; the grid finds the main maximum before the
        Newton steps polish it.
        """
        qx = q[0] + np.linspace(-half_width[0], half_width[0], points)
        qy = q[1] + np.linspace(-half_width[1], half_width[1], points)
        phase_x = 2 * np.pi * np.outer(self.x, qx)
        partial = (self.a @ np.cos(phase_x)) - 1j * (self.a @ np.sin(phase_x))
        ey = np.exp(-2j * np.pi * np.outer(qy, self.y))
        grid = np.abs(ey @ partial)  # (qy, qx)
        iy, ix = np.unravel_index(int(np.argmax(grid)), grid.shape)
        return np.array([qx[ix], qy[iy]])

    def phase(self, q: np.ndarray) -> float:
        """Phase of ``Z(q)``, referred to the frame centre."""
        return float(np.angle(self.component(q)))


def refine_lattice(image: np.ndarray, lattice: Lattice) -> Lattice:
    """Refine a detected lattice to well below the spectral bin.

    The spectrum of a frame resolves the frequency of the pattern only to a
    fraction of a bin, which over a frame of a hundred periods puts the foci
    at its edges a sizeable fraction of a pixel off. Each reciprocal basis
    vector is moved to the maximum of the windowed periodogram,
    ``|sum_r a(r) exp(-2 pi i q . r)|``, by Newton steps computed from
    the spatial moments of the frame. For foci of positive amplitude that
    maximum is the lattice frequency however the specimen distributes them
    over the frame. The offset follows from the phases there, referred to
    the frame centre, where the refined lattice is most exact.

    Returns ``lattice`` unchanged when the refinement does not stay on the
    same lattice (a frame with too few periods to say more).
    """
    image = np.asarray(image, dtype=float)
    rows, cols = image.shape
    lattice = lattice.reduced()
    periodogram = _Periodogram(image)
    bins = (1.0 / cols, 1.0 / rows)
    max_step = max(bins)
    reciprocal = np.linalg.inv(lattice.matrix)  # rows are the basis frequencies
    refined = np.array([
        periodogram.maximize(
            periodogram.zoom(q, (1.5 * bins[0], 1.5 * bins[1])), 0.25 * max_step
        )
        for q in reciprocal
    ])
    if np.any(np.linalg.norm(refined - reciprocal, axis=1) > 3.0 * max_step):
        return lattice
    basis = np.linalg.inv(refined)
    phases = np.array([periodogram.phase(q) for q in refined])
    # q_i . (o - centre) = -phase_i / 2 pi, for a lattice point o near the centre.
    fracs = -phases / (2 * np.pi)
    fracs -= np.rint(fracs)
    offset = periodogram.centre + basis @ fracs
    # Keep the reduced basis of ``lattice`` (order and signs): the refined
    # vectors are a small perturbation of it, while reducing them again would
    # let rounding noise in an axis vector flip it to the opposite direction.
    offset = basis @ (np.linalg.solve(basis, offset) % 1.0)
    return Lattice(
        a1=(float(basis[0, 0]), float(basis[1, 0])),
        a2=(float(basis[0, 1]), float(basis[1, 1])),
        offset=(float(offset[0]), float(offset[1])),
    )


# ------------------------------------------------------------- dispatcher
def detect_pattern(
    image: np.ndarray,
    *,
    detection: str = DETECTION_GENERAL,
    min_period: float = 3.0,
    max_period: float | None = None,
    num_candidate_peaks: int = 12,
    min_peak_significance: float = 8.0,
    refine: bool = True,
    general_detector: Callable[[np.ndarray], Lattice] | None = None,
) -> PatternDetection:
    """Detect the focus lattice of ``image`` with the requested detector.

    ``axis_aligned`` falls back to ``general`` when the frame does not show
    an axis-aligned rectangular grid; the returned :class:`PatternDetection`
    says so. ``general`` raises when it finds no lattice.

    ``general_detector`` replaces the direct :func:`detect_lattice` call (for
    example with the shared ImCommon localization facade); its lattice is
    still refined.
    """
    requested = normalize_detection(detection)
    image = np.asarray(image, dtype=float)
    note = ""
    if requested == DETECTION_AXIS_ALIGNED:
        try:
            lattice = detect_axis_aligned_grid(
                image, min_period=min_period, max_period=max_period,
                min_peak_significance=min_peak_significance,
            )
            return PatternDetection(lattice, DETECTION_AXIS_ALIGNED, requested)
        except AxisAlignedGridError as exc:
            note = str(exc)
    if general_detector is not None:
        lattice = general_detector(image)
    else:
        lattice = detect_lattice(
            image, min_period=min_period, max_period=max_period,
            num_candidate_peaks=int(num_candidate_peaks),
            min_peak_significance=float(min_peak_significance),
        )
    if refine:
        lattice = refine_lattice(image, lattice)
    return PatternDetection(lattice, DETECTION_GENERAL, requested, note)


def detect_pattern_with_settings(image: np.ndarray, settings, band) -> PatternDetection:
    """:func:`detect_pattern` with :class:`.localization_settings.LocalizationSettings`.

    ``band`` is the resolved ``(shortest, longest)`` period search band. The
    general detector runs through the shared ImCommon localization facade.
    """
    return detect_pattern(
        image,
        detection=getattr(settings, "detection", DETECTION_GENERAL),
        min_period=band[0], max_period=band[1],
        num_candidate_peaks=int(settings.num_candidate_peaks),
        min_peak_significance=float(settings.min_peak_significance),
        general_detector=lambda frame: detect_lattice_shared(
            frame, settings=settings, band=band,
        ),
    )


__all__ = [
    "AXIS_ALIGNED_MAX_ERROR_PX",
    "AxisAlignedGridError",
    "DETECTIONS",
    "DETECTION_AXIS_ALIGNED",
    "DETECTION_GENERAL",
    "DETECTION_LABELS",
    "PatternDetection",
    "detect_axis_aligned_grid",
    "detect_pattern",
    "detect_pattern_with_settings",
    "normalize_detection",
    "refine_lattice",
]


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
