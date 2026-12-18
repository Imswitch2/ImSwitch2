"""Dynamic contrast: maps of temporal intensity fluctuations (Qt-free).

From a ``T x Y x X`` stack this computes, per pixel, the power spectrum of
the intensity fluctuations over time and a few moments of it, and combines
them into the colour map of dynamic full-field OCT (D-FFOCT): hue is the mean
frequency, saturation the narrowness of the spectrum, value the amplitude of
the fluctuations.

References
----------
- Scholler et al., Light Sci. Appl. 9, 140 (2020), doi:10.1038/s41377-020-00375-8.
- Apelian et al., Biomed. Opt. Express 7, 1511 (2016), doi:10.1364/BOE.7.001511.
- SOFI: Dertinger et al., PNAS 106, 22287 (2009), doi:10.1073/pnas.0907866106.
- Speckle contrast: Mariampillai et al., Opt. Lett. 33, 1530 (2008),
  doi:10.1364/OL.33.001530.

Only numpy and scipy are used. The stack is processed in blocks of rows so the
working memory stays bounded whatever the stack size.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import signal

from imswitch.imcommon.model.cancellation import checkpoint

DETREND_MODES = ("none", "linear")

#: Hue of the lowest frequency (blue) in HSV; the highest frequency is hue 0 (red).
HUE_LOW_FREQUENCY = 0.66

#: Spectral standard deviation of white noise over (0, fs/2], in units of fs/2:
#: a uniform spectrum has sigma = (fs/2)/sqrt(12). Saturation reaches 0 there.
WHITE_NOISE_SIGMA_FRACTION = 1.0 / np.sqrt(12.0)

#: Upper bound for the working memory of one block, in bytes.
_BLOCK_BYTES = 192 * 1024 * 1024

MAP_NAMES = ("std", "mean_frequency_hz", "bandwidth_hz", "sofi2", "speckle_contrast")


@dataclass(frozen=True)
class DynamicContrastMaps:
    """Per-pixel maps from one stack. Every array is ``(Y, X)`` float32.

    ``sofi2`` is signed (an anticorrelated pixel is negative); ``saturation``
    is the narrowness map before it is combined into colour.
    """

    std: np.ndarray
    mean_frequency_hz: np.ndarray
    bandwidth_hz: np.ndarray
    sofi2: np.ndarray
    speckle_contrast: np.ndarray
    saturation: np.ndarray
    frame_rate_hz: float
    nperseg: int
    frequency_resolution_hz: float
    metadata: dict = field(default_factory=dict)

    def named(self, name: str) -> np.ndarray:
        if name not in MAP_NAMES:
            raise ValueError(f"unknown map {name!r}; choose one of {MAP_NAMES}")
        return getattr(self, name)


def _detrend_block(block: np.ndarray, mode: str) -> np.ndarray:
    """``block`` is ``(n, T)``; remove the temporal mean, then optionally the line."""
    centered = block - block.mean(axis=1, keepdims=True)
    if mode == "linear":
        t = np.arange(block.shape[1], dtype=np.float64)
        t -= t.mean()
        denominator = float(np.sum(t * t))
        if denominator > 0:
            slope = (centered @ t) / denominator
            centered = centered - slope[:, None] * t[None, :]
    return centered


def dynamic_contrast_maps(
    stack: np.ndarray,
    frame_rate_hz: float,
    *,
    segment: int = 64,
    detrend: str = "linear",
    chunk_rows: int | None = None,
) -> DynamicContrastMaps:
    """Temporal-fluctuation maps of a ``(T, Y, X)`` stack sampled at ``frame_rate_hz``.

    The temporal mean is removed per pixel, optionally a linear trend too
    (``detrend="linear"``: slow bleaching is not dynamics). The Welch power
    spectral density is taken along time (Hann window, ``nperseg =
    min(T, segment)``, 50 % overlap, each segment's mean removed), the DC
    bin is dropped, and with
    ``f`` the remaining bins and ``P`` the PSD:

    - mean frequency ``f_mean = sum(f P) / sum(P)``;
    - bandwidth ``sigma = sqrt(sum(P (f - f_mean)^2) / sum(P))``;
    - saturation ``1 - sigma / (fs/2 * k)`` with ``k = 1/sqrt(12)``,
      clipped to 0..1 (white noise: 0; a pure tone: close to 1);
    - ``std`` the temporal standard deviation of the detrended signal;
    - ``sofi2`` the second-order SOFI auto-cumulant at lag 1,
      ``mean_t(dI(t) dI(t+1))``;
    - ``speckle_contrast`` ``std / mean``: the std of the detrended signal
      over the mean of the raw one.

    ``chunk_rows`` limits how many rows are processed at once (default: as
    many as fit a block of about 190 MB). The result does not depend on it.
    """
    # An array-like (a lazy recording) is read one block of rows at a time.
    data = stack if hasattr(stack, "shape") and hasattr(stack, "__getitem__") else np.asarray(stack)
    if len(data.shape) != 3:
        raise ValueError(f"expected a (T, Y, X) stack, got shape {data.shape}")
    if detrend not in DETREND_MODES:
        raise ValueError(f"detrend must be one of {DETREND_MODES}, got {detrend!r}")
    fs = float(frame_rate_hz)
    if not np.isfinite(fs) or fs <= 0:
        raise ValueError(f"frame rate must be positive, got {frame_rate_hz!r}")
    n_t, n_y, n_x = data.shape
    if n_t < 4:
        raise ValueError(f"need at least 4 frames, got {n_t}")
    nperseg = int(min(n_t, max(4, int(segment))))
    nyquist = fs / 2.0

    if chunk_rows is None:
        # a few float64 copies of the block live at once (input, centred, PSD)
        per_row = max(1, n_x * n_t * 8 * 5)
        chunk_rows = max(1, _BLOCK_BYTES // per_row)
    chunk_rows = int(max(1, min(chunk_rows, n_y)))

    out = {name: np.zeros((n_y, n_x), np.float32) for name in (*MAP_NAMES, "saturation")}
    for y0 in range(0, n_y, chunk_rows):
        checkpoint()
        y1 = min(n_y, y0 + chunk_rows)
        block = np.asarray(data[:, y0:y1, :], dtype=np.float64)
        block = np.moveaxis(block, 0, -1).reshape(-1, n_t)  # (pixels, T)
        raw_mean = block.mean(axis=1)
        centered = _detrend_block(block, detrend)
        del block

        std = centered.std(axis=1)
        sofi2 = np.mean(centered[:, :-1] * centered[:, 1:], axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            contrast = np.where(raw_mean > 0, std / raw_mean, 0.0)

        freqs, psd = signal.welch(
            centered, fs=fs, window="hann", nperseg=nperseg, detrend="constant",
            scaling="density", axis=-1,
        )
        freqs, psd = freqs[1:], psd[:, 1:]  # drop DC
        del centered
        total = psd.sum(axis=1)
        valid = total > 0
        safe = np.where(valid, total, 1.0)
        f_mean = np.where(valid, (psd @ freqs) / safe, 0.0)
        variance = np.where(valid, (psd * (freqs[None, :] - f_mean[:, None]) ** 2).sum(axis=1) / safe, 0.0)
        sigma = np.sqrt(np.maximum(variance, 0.0))
        saturation = np.where(
            valid, 1.0 - sigma / (nyquist * WHITE_NOISE_SIGMA_FRACTION), 0.0
        )

        shape = (y1 - y0, n_x)
        for name, values in (
            ("std", std), ("mean_frequency_hz", f_mean), ("bandwidth_hz", sigma),
            ("sofi2", sofi2), ("speckle_contrast", contrast),
            ("saturation", np.clip(saturation, 0.0, 1.0)),
        ):
            out[name][y0:y1] = values.reshape(shape)

    return DynamicContrastMaps(
        frame_rate_hz=fs,
        nperseg=nperseg,
        frequency_resolution_hz=fs / nperseg,
        metadata={"detrend": detrend, "segment": int(segment), "frames": int(n_t)},
        **out,
    )


def dynamic_contrast_hsv(
    maps: DynamicContrastMaps,
    *,
    f_low: float = 0.0,
    f_high: float | None = None,
    value_percentile: float = 99.5,
) -> np.ndarray:
    """HSV image ``(Y, X, 3)``, float32 in 0..1, in the D-FFOCT convention.

    Hue: mean frequency mapped linearly from ``f_low`` (blue, 0.66) to
    ``f_high`` (red, 0), clipped; defaults 0 and fs/2. Saturation: the
    ``saturation`` map. Value: ``std`` divided by its ``value_percentile``
    percentile, clipped to 0..1.
    """
    high = maps.frame_rate_hz / 2.0 if f_high is None else float(f_high)
    low = float(f_low)
    if not high > low:
        raise ValueError(f"f_high ({high}) must be above f_low ({low})")
    position = np.clip((maps.mean_frequency_hz - low) / (high - low), 0.0, 1.0)
    hue = HUE_LOW_FREQUENCY * (1.0 - position)
    reference = float(np.percentile(maps.std, float(value_percentile)))
    if reference > 0:
        value = np.clip(maps.std / reference, 0.0, 1.0)
    else:
        value = np.zeros_like(maps.std)
    return np.stack([hue, maps.saturation, value], axis=-1).astype(np.float32)


def dynamic_contrast_rgb(maps: DynamicContrastMaps, **kwargs) -> np.ndarray:
    """:func:`dynamic_contrast_hsv` converted to a ``(Y, X, 3)`` uint8 RGB image."""
    from matplotlib.colors import hsv_to_rgb

    rgb = hsv_to_rgb(dynamic_contrast_hsv(maps, **kwargs))
    return np.clip(np.rint(rgb * 255.0), 0, 255).astype(np.uint8)


def frame_rate_from_axis(scale: float | None) -> float | None:
    """Frame rate in Hz from a time-axis step in seconds, or ``None`` if the
    step says nothing (absent, non-positive, or exactly 1: a plain index)."""
    if scale is None:
        return None
    step = float(scale)
    if not np.isfinite(step) or step <= 0 or step == 1.0:
        return None
    return 1.0 / step


__all__ = [
    "DETREND_MODES", "MAP_NAMES", "DynamicContrastMaps", "dynamic_contrast_maps",
    "dynamic_contrast_hsv", "dynamic_contrast_rgb", "frame_rate_from_axis",
]
