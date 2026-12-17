"""Put results of different detectors on one pixel grid by their placements.

Each result knows where its YX pixels are in the sample
(:mod:`imswitch.improcess.model.result_placement`). Two results placed in the
same sample frame are related by ``pixels_to`` (moving pixels -> target
pixels); resampling the moving result through it puts it on the target's
grid, where it can be compared pixel by pixel, stacked as channels or
measured with the target's ROIs. Only affine placements exist (a polynomial
calibration is not recorded as a placement), so this is one exact affine
warp per plane.

Qt-free.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from imswitch.imcommon.algorithms.transforms import AffineTransform, transform_image
from imswitch.imcommon.algorithms.transforms.recorded_placement import SamplePlacement

__all__ = ["INTERPOLATION_ORDERS", "Resampled", "resample_onto"]

#: Interpolation name -> spline order (labels are always resampled nearest).
INTERPOLATION_ORDERS = {"nearest": 0, "linear": 1, "cubic": 3}


@dataclass(frozen=True)
class Resampled:
    """One input on the target grid: the pixels, the map used and how much of the grid it covers."""

    data: np.ndarray
    pixel_map: np.ndarray            # 3x3 moving (row, col) -> target (row, col)
    coverage: float                  # fraction of target YX pixels that have data from this input
    order: int


def resample_onto(moving: np.ndarray, moving_placement: SamplePlacement, target_yx: Sequence[int],
                  target_placement: SamplePlacement, *, interpolation: str = "linear",
                  outside: str = "nan", labels: bool = False) -> Resampled:
    """``moving`` (``(..., Y, X)``) on the target's ``(Y, X)`` grid.

    ``outside`` is what a target pixel with no moving pixel behind it gets:
    ``"nan"`` (the output is float32; "no data" stays visible as such) or
    ``"zero"``. ``labels=True`` keeps label ids: nearest neighbour, original
    dtype, 0 outside.
    """
    if interpolation not in INTERPOLATION_ORDERS:
        raise ValueError(f"interpolation must be one of {tuple(INTERPOLATION_ORDERS)}, got {interpolation!r}")
    if outside not in ("nan", "zero"):
        raise ValueError(f"outside must be 'nan' or 'zero', got {outside!r}")
    pixel_map = moving_placement.pixels_to(target_placement)
    target_yx = tuple(int(n) for n in target_yx)
    moving = np.asarray(moving)
    order = 0 if labels else INTERPOLATION_ORDERS[interpolation]
    if labels:
        data, cval = moving, 0
    else:
        data = moving.astype(np.float32, copy=False)
        cval = np.nan if outside == "nan" else 0.0
    out = transform_image(data, AffineTransform(pixel_map), out_shape=target_yx, order=order, cval=cval)
    # Coverage from the geometry, not the values (a moving image may hold NaN or 0 itself).
    footprint = transform_image(np.ones(moving.shape[-2:], np.float32), AffineTransform(pixel_map),
                                out_shape=target_yx, order=0, cval=0.0)
    coverage = float(np.count_nonzero(footprint)) / float(max(1, footprint.size))
    return Resampled(out, pixel_map, coverage, order)
