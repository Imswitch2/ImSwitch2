"""Re-gridding a point-detector trajectory from its per-window measurements.

A trajectory scan moves the devices along a path (circle, spiral, Lissajous,
serpentine, ...) and a point detector (APD, PMT) measures window after window.
The recorder bins the windows at their *commanded* centre. A galvo lags its
command by tens of microseconds, so the window was really measured where the
path was a little earlier, and passes in opposite directions land shifted
against each other. This module bins the recorded windows again, with:

- a lag per axis: a window's position is the commanded path at ``t - lag``
  (:func:`window_positions`, :func:`regrid`);
- the lag found from the data (:func:`fit_lag`): the image of the windows
  moving in the ``+`` direction along an axis must equal the image of those
  moving in the ``-`` direction, and the lag that makes them equal is the
  galvo's;
- a small gap fill (:func:`fill_gaps`): normalized convolution into holes
  that are surrounded by measured pixels, never into unscanned areas.

Frames are as the recorder defines them: the grid's first device is the
fastest axis (image columns), the last the slowest (rows); positions in µm,
times and lags in seconds. The binning rule is the one of
``imswitch.imcontrol.model.scan_program.trajectory.GridAccumulator``
(photon counts: Σ counts / Σ seconds; analog mean: Σ value·seconds /
Σ seconds; NaN where no window; coverage = seconds per bin). It is
reimplemented here because ImProcess does not import ImControl
(``AGENTS.md``, layering); ``test_trajectory_regrid`` pins that the two give
the same image.

Qt-free.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

import numpy as np
from scipy.ndimage import convolve

COUNTS = "counts"
MEAN = "mean"
MEASUREMENTS = (COUNTS, MEAN)

#: A window moves "in the + (-) direction" when its speed along the axis is
#: above this fraction of the fastest window's speed.
DIRECTION_SPEED_FRACTION = 0.5
#: Fewest pixels both directions must have covered for a lag to be fitted.
MIN_COMPARED_PIXELS = 25
#: Fewest windows per direction.
MIN_DIRECTION_WINDOWS = 20


class RegridError(ValueError):
    """The recording cannot be re-gridded; the message says why."""


@dataclass(frozen=True)
class RegridGrid:
    """The recorder's grid: bins of ``pixel_um`` centred on
    ``first_um[d] + k * pixel_um`` along device ``d``; ``shape`` is the number
    of bins per device (first device fastest). Read it from the recording's
    ``measurement:reduction`` attribute with :meth:`from_dict`."""

    devices: Tuple[str, ...]
    first_um: Tuple[float, ...]
    pixel_um: float
    shape: Tuple[int, ...]

    @classmethod
    def from_dict(cls, grid) -> "RegridGrid":
        try:
            out = cls(tuple(str(d) for d in grid["devices"]),
                      tuple(float(v) for v in grid["first_um"]),
                      float(grid["pixel_um"]), tuple(int(n) for n in grid["shape"]))
        except (KeyError, TypeError, ValueError) as error:
            raise RegridError(f"The recording's grid is incomplete or malformed ({error!r}).") \
                from error
        if len(out.devices) != 2 or len(out.first_um) != 2 or len(out.shape) != 2:
            raise RegridError(
                f"Re-gridding handles a trajectory of two devices; this one has "
                f"{len(out.devices)} ({', '.join(out.devices) or 'none'}).")
        if not out.pixel_um > 0 or min(out.shape) < 1:
            raise RegridError("The recording's grid has no pixels.")
        return out

    @property
    def image_shape(self) -> Tuple[int, int]:
        """Rows (the last device) by columns (the first)."""
        return (self.shape[1], self.shape[0])


@dataclass(frozen=True)
class LagFit:
    """What :func:`fit_lag` found. ``lag_s`` is 0.0 when ``refused``.

    ``residual`` is the normalised squared difference between the images of
    the two directions at the fitted lag, ``residual_at_zero`` at lag 0;
    ``pixels`` is how many pixels both directions covered."""

    axis: int
    lag_s: float
    refused: Optional[str]
    pixels: int = 0
    residual: float = float("nan")
    residual_at_zero: float = float("nan")
    windows_plus: int = 0
    windows_minus: int = 0

    @property
    def ok(self) -> bool:
        return self.refused is None


# ---------------------------------------------------------------------------
# Positions
# ---------------------------------------------------------------------------

def window_times(seconds) -> np.ndarray:
    """The time of each window's centre, s from the first window's start.
    Windows follow one another, so it is the running sum of their lengths."""
    seconds = np.asarray(seconds, dtype=float)
    return np.cumsum(seconds) - seconds / 2.0


def window_positions(seconds, centres_um, lag_s=(0.0, 0.0)) -> np.ndarray:
    """Where each window was measured: the commanded path at ``t - lag``.

    ``centres_um`` is (windows, devices), the commanded position at each
    window's centre (at ``window_times(seconds)``); between centres the path
    is interpolated linearly, outside the first and last it stays at them.
    ``lag_s`` is per device: a positive lag means the device is behind its
    command."""
    centres = np.asarray(centres_um, dtype=float)
    t = window_times(seconds)
    lag = np.broadcast_to(np.asarray(lag_s, dtype=float), (centres.shape[1],))
    out = np.empty_like(centres)
    for axis in range(centres.shape[1]):
        out[:, axis] = np.interp(t - lag[axis], t, centres[:, axis])
    return out


def _active_mask(count: int, active) -> np.ndarray:
    """``[first, stop)`` window-index pairs to a mask; ``None`` = all."""
    if active is None:
        return np.ones(count, dtype=bool)
    mask = np.zeros(count, dtype=bool)
    for first, stop in active:
        mask[max(int(first), 0):max(int(stop), 0)] = True
    return mask


# ---------------------------------------------------------------------------
# Binning
# ---------------------------------------------------------------------------

def _check(values, seconds, centres_um, measurement):
    if measurement not in MEASUREMENTS:
        raise RegridError(f"A measurement is {' or '.join(MEASUREMENTS)}, not {measurement!r}.")
    values = np.asarray(values, dtype=float)
    seconds = np.asarray(seconds, dtype=float)
    centres = np.asarray(centres_um, dtype=float)
    if values.ndim != 1 or seconds.shape != values.shape or centres.shape != (len(values), 2):
        raise RegridError(
            f"{len(values)} values, {len(seconds)} window times and {centres.shape} centres "
            "do not describe the same windows.")
    return values, seconds, centres


def _bin(grid: RegridGrid, measurement, values, seconds, positions, usable, bilinear=False):
    """Σ and Σ seconds per bin, flat, first device fastest. ``bilinear``
    shares a window between the four bins around it (a smooth objective for
    the lag fit); otherwise it goes to the nearest, as the recorder does."""
    nx, ny = grid.shape
    total = np.zeros(nx * ny)
    time = np.zeros(nx * ny)
    index = (positions[usable] - np.asarray(grid.first_um)) / grid.pixel_um
    v, s = values[usable], seconds[usable]
    weighted = v if measurement == COUNTS else v * s
    if not bilinear:
        cell = np.rint(index).astype(int)
        inside = (cell[:, 0] >= 0) & (cell[:, 0] < nx) & (cell[:, 1] >= 0) & (cell[:, 1] < ny)
        flat = cell[inside, 0] + cell[inside, 1] * nx
        np.add.at(total, flat, weighted[inside])
        np.add.at(time, flat, s[inside])
    else:
        low = np.floor(index).astype(int)
        frac = index - low
        for dx in (0, 1):
            for dy in (0, 1):
                cx, cy = low[:, 0] + dx, low[:, 1] + dy
                weight = (frac[:, 0] if dx else 1 - frac[:, 0]) * \
                         (frac[:, 1] if dy else 1 - frac[:, 1])
                inside = (cx >= 0) & (cx < nx) & (cy >= 0) & (cy < ny) & (weight > 0)
                flat = cx[inside] + cy[inside] * nx
                np.add.at(total, flat, (weighted * weight)[inside])
                np.add.at(time, flat, (s * weight)[inside])
    image = np.full(nx * ny, np.nan)
    hit = time > 0
    image[hit] = total[hit] / time[hit]
    return image.reshape(grid.image_shape), time.reshape(grid.image_shape)


def regrid(values, seconds, centres_um, grid: RegridGrid, measurement: str,
           active=None, lag_s=(0.0, 0.0), fill_px: int = 1):
    """The windows binned again: ``(image, coverage, filled)``.

    ``values`` is one number per window (counts, or the window's mean volts
    for ``measurement`` ``'mean'``), ``seconds`` each window's integration
    time, ``centres_um`` (windows, 2) the commanded centres. ``active`` is a
    list of ``[first, stop)`` window-index pairs; windows outside them were
    turnarounds or jumps and are never binned (``None``: all active).
    A window with a NaN value (a frame that did not arrive) is skipped, one
    that lands outside the grid is dropped. ``lag_s`` is per axis, see
    :func:`window_positions`.

    Returns the image (counts/s or volts, NaN where no window), the coverage
    (seconds per bin), and the mask of pixels :func:`fill_gaps` filled
    (``fill_px`` 0: none)."""
    values, seconds, centres = _check(values, seconds, centres_um, measurement)
    positions = window_positions(seconds, centres, lag_s)
    usable = _active_mask(len(values), active) & np.isfinite(values) & (seconds > 0)
    image, coverage = _bin(grid, measurement, values, seconds, positions, usable)
    image, filled = fill_gaps(image, coverage, fill_px)
    return image, coverage, filled


# ---------------------------------------------------------------------------
# Gap fill
# ---------------------------------------------------------------------------

def _shifted_any(mask: np.ndarray, step: Tuple[int, int], reach: int) -> np.ndarray:
    """True where a measured pixel lies 1..``reach`` steps along ``step``."""
    out = np.zeros_like(mask)
    rows, cols = mask.shape
    for k in range(1, reach + 1):
        dy, dx = step[0] * k, step[1] * k
        src = mask[max(dy, 0):rows + min(dy, 0), max(dx, 0):cols + min(dx, 0)]
        out[max(-dy, 0):rows + min(-dy, 0), max(-dx, 0):cols + min(-dx, 0)] |= src
    return out


def fill_gaps(image: np.ndarray, coverage: np.ndarray, fill_px: int):
    """Fill the NaN pixels that are enclosed by measured ones.

    A NaN pixel is filled when, along the row or the column through it, a
    measured pixel lies within ``fill_px`` on both sides (so a hole at most
    ``fill_px`` thick in one direction): a hole in the scanned region, not its edge or
    an area nothing scanned. The value is the normalized convolution of a
    ``(2 fill_px + 1)`` square: Σ(image · coverage) / Σ coverage over the
    measured pixels in it. Everything else stays NaN; measured pixels are
    never changed. Returns ``(image, filled)``, ``filled`` a bool mask."""
    fill_px = int(fill_px)
    if not 0 <= fill_px <= 3:
        raise RegridError(f"The gap fill reaches 0 to 3 pixels, not {fill_px}.")
    filled = np.zeros(image.shape, dtype=bool)
    if fill_px == 0:
        return image, filled
    measured = np.isfinite(image) & (coverage > 0)
    enclosed = np.zeros_like(measured)
    for step in ((0, 1), (1, 0)):
        enclosed |= (_shifted_any(measured, step, fill_px)
                     & _shifted_any(measured, (-step[0], -step[1]), fill_px))
    kernel = np.ones((2 * fill_px + 1, 2 * fill_px + 1))
    weight = np.where(measured, coverage, 0.0)
    numerator = convolve(np.where(measured, image, 0.0) * weight, kernel, mode="constant")
    denominator = convolve(weight, kernel, mode="constant")
    target = ~measured & enclosed & (denominator > 0)
    out = image.copy()
    out[target] = numerator[target] / denominator[target]
    return out, target


# ---------------------------------------------------------------------------
# Lag fit
# ---------------------------------------------------------------------------

def _directions(seconds, centres, axis, usable):
    """Masks of the active windows moving along +axis and -axis."""
    t = window_times(seconds)
    if len(t) < 3:
        return usable & False, usable & False
    velocity = np.gradient(centres[:, axis], t)
    speed = np.abs(velocity[usable]).max() if usable.any() else 0.0
    if speed <= 0:
        return usable & False, usable & False
    threshold = DIRECTION_SPEED_FRACTION * speed
    return usable & (velocity > threshold), usable & (velocity < -threshold)


def _mismatch(grid, measurement, values, seconds, centres, plus, minus, lag):
    positions = window_positions(seconds, centres, lag)
    a, ca = _bin(grid, measurement, values, seconds, positions, plus, bilinear=True)
    b, cb = _bin(grid, measurement, values, seconds, positions, minus, bilinear=True)
    both = (ca > 0) & (cb > 0)
    count = int(both.sum())
    if count == 0:
        return float("nan"), 0
    a, b = a[both], b[both]
    scale = 0.5 * (np.sum(a * a) + np.sum(b * b))
    if not scale > 0:
        return float("nan"), count
    return float(np.sum((a - b) ** 2) / scale), count


def fit_lag(values, seconds, centres_um, grid: RegridGrid, measurement: str,
            active=None, max_lag_s: float = 200e-6, axis: int = 0) -> LagFit:
    """The lag of device ``axis`` (0: the first, the fast one) that makes the
    image of the windows moving in its ``+`` direction equal the image of those
    moving in its ``-`` direction.

    Only windows above a speed threshold (half the fastest) count. The two
    images are binned bilinearly (so the objective is smooth in the lag) and
    compared where both have data; the objective is Σ(a-b)² divided by the
    mean of Σa² and Σb². The lag is searched in ``[-max_lag_s, max_lag_s]``:
    a 41-point scan, then golden-section inside the best bracket. The other
    axis is held at lag 0.

    Refused, with the reason in ``.refused`` and lag 0, when too few windows
    move each way, when the two directions share fewer than
    ``MIN_COMPARED_PIXELS`` pixels, or when the objective does not improve on
    lag 0 (nothing to fit)."""
    values, seconds, centres = _check(values, seconds, centres_um, measurement)
    if axis not in (0, 1):
        raise RegridError(f"The axis is 0 or 1, not {axis!r}.")
    if not max_lag_s > 0:
        raise RegridError("The largest lag to try must be positive.")
    usable = _active_mask(len(values), active) & np.isfinite(values) & (seconds > 0)
    plus, minus = _directions(seconds, centres, axis, usable)
    name = grid.devices[axis]
    n_plus, n_minus = int(plus.sum()), int(minus.sum())

    def refuse(reason, **kw):
        return LagFit(axis, 0.0, reason, windows_plus=n_plus, windows_minus=n_minus, **kw)

    if min(n_plus, n_minus) < MIN_DIRECTION_WINDOWS:
        return refuse(
            f"No bidirectional motion along {name}: {n_plus} windows move one way and "
            f"{n_minus} the other (at least {MIN_DIRECTION_WINDOWS} each are needed), "
            "so the lag cannot be told from the sample.")

    def objective(lag):
        lags = [0.0, 0.0]
        lags[axis] = lag
        return _mismatch(grid, measurement, values, seconds, centres, plus, minus, lags)

    zero, pixels = objective(0.0)
    if pixels < MIN_COMPARED_PIXELS or not np.isfinite(zero):
        return refuse(
            f"The two directions along {name} share only {pixels} pixels "
            f"(at least {MIN_COMPARED_PIXELS} are needed): the path does not revisit its "
            "pixels in the opposite direction.", pixels=pixels)

    grid_lags = np.linspace(-max_lag_s, max_lag_s, 41)
    scores = np.array([objective(lag)[0] for lag in grid_lags])
    if not np.isfinite(scores).any():
        return refuse("No lag in range gives a comparable pair of images.", pixels=pixels)
    best = int(np.nanargmin(scores))
    lo = grid_lags[max(best - 1, 0)]
    hi = grid_lags[min(best + 1, len(grid_lags) - 1)]
    inv = (np.sqrt(5.0) - 1.0) / 2.0
    c, d = hi - inv * (hi - lo), lo + inv * (hi - lo)
    fc, fd = objective(c)[0], objective(d)[0]
    for _ in range(40):
        if abs(hi - lo) < max_lag_s * 1e-4:
            break
        if fc < fd:
            hi, d, fd = d, c, fc
            c = hi - inv * (hi - lo)
            fc = objective(c)[0]
        else:
            lo, c, fc = c, d, fd
            d = lo + inv * (hi - lo)
            fd = objective(d)[0]
    lag = 0.5 * (lo + hi)
    residual, pixels = objective(lag)
    if not residual < zero:
        return refuse(
            f"Lag along {name}: no lag in ±{max_lag_s * 1e6:g} µs reduces the mismatch "
            "between the two directions.", pixels=pixels, residual=residual,
            residual_at_zero=zero)
    return LagFit(axis, float(lag), None, pixels, residual, zero, n_plus, n_minus)


def fit_lags(values, seconds, centres_um, grid, measurement, active=None,
             max_lag_s: float = 200e-6) -> Sequence[LagFit]:
    """:func:`fit_lag` for both axes."""
    return [fit_lag(values, seconds, centres_um, grid, measurement, active, max_lag_s, axis)
            for axis in (0, 1)]
