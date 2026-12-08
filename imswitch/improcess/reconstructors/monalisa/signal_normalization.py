"""One MoNaLISA output-signal convention, independent of the Gaussian estimator.

Every production Gaussian extraction/placement uses peak-amplitude coefficients.
The selectable output convention changes only the reconstructed intensity
scale, not extraction, corrections, reassignment, background or pinholes.
The shared camera-space spot width supplies the global conversion factor.
"""

from __future__ import annotations

import numpy as np

OUTPUT_SIGNAL_INTEGRATED = "integrated"
OUTPUT_SIGNAL_AMPLITUDE = "amplitude"


def output_signal_factor(mode: str, sigma_px: float | None) -> float:
    """Peak-amplitude -> user-selected output units, for a 2D Gaussian."""
    if mode not in (OUTPUT_SIGNAL_INTEGRATED, OUTPUT_SIGNAL_AMPLITUDE):
        raise ValueError(f"Unknown MoNaLISA output signal {mode!r}")
    if mode == OUTPUT_SIGNAL_AMPLITUDE:
        return 1.0
    if sigma_px is None or not np.isfinite(sigma_px) or float(sigma_px) <= 0:
        raise ValueError("Integrated MoNaLISA output needs a resolved positive spot sigma")
    return float(2.0 * np.pi * float(sigma_px) ** 2)


def scaled_preview_image(image, mode: str, sigma_px: float | None):
    """Output-scale a *detached* live preview; never change the source buffer."""
    factor = output_signal_factor(str(mode), sigma_px)
    if factor == 1.0:
        return image
    return np.asarray(image, dtype=np.float32) * np.float32(factor)


def apply_result_output_signal(result, mode: str, sigma_px: float | None) -> float:
    """Scale a NEW result once, in place when writable to avoid volume copies.

    Reconstructed and sharpened planes are signal values. Raw pinholes and
    fitted backgrounds are distinct quantities, and retain their units.
    The result's initial display levels must also follow the selected scale.
    """
    mode = str(mode)
    factor = output_signal_factor(mode, sigma_px)
    previous = getattr(result, "_monalisa_output_signal_applied", None)
    if previous is not None:
        if previous != mode:
            raise ValueError("Cannot change normalization of an already normalized result")
        return factor
    if factor != 1.0:
        for attr in ("data", "sharpened"):
            plane = getattr(result, attr, None)
            if plane is None:
                continue
            if (isinstance(plane, np.ndarray) and plane.flags.writeable
                    and np.issubdtype(plane.dtype, np.floating)):
                np.multiply(plane, factor, out=plane, casting="unsafe")
            else:
                setattr(result, attr, np.asarray(plane, dtype=np.float32) * np.float32(factor))
        levels = getattr(result, "display_levels", None)
        if levels is not None:
            result.display_levels = tuple(float(level) * factor for level in levels)
    result._monalisa_output_signal_applied = mode
    return factor
