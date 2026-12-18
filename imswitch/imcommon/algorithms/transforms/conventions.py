"""Named adapters between this module's convention and everyone else's.

The tree currently has at least three live conventions -- ``(row, col)`` in
``detector_transform``, ``(z, y, x)`` in the multicolor aligner, and
pystackreg's transposed ``(x, y)``. That is exactly why the conversions live
here, named, tested and in one place, instead of being open-coded wherever two
libraries meet.

This module's internal convention is row-major ``(..., y, x)`` with integer
coordinates naming pixel centres. Everything below converts *to or from* that.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np

__all__ = [
    "axis_swap_matrix",
    "xy_matrix_to_yx",
    "yx_matrix_to_xy",
    "points_xy_to_yx",
    "points_yx_to_xy",
    "pixel_matrix_to_world",
    "world_matrix_to_pixel",
    "matrix_to_ndimage",
    "embed_affine_leading_axes",
    "strip_affine_leading_axes",
    "pad_leading",
]


def _as_homogeneous(matrix: Any, ndim: int = 2) -> np.ndarray:
    """Accept ``(ndim, ndim+1)`` or ``(ndim+1, ndim+1)``, return the latter."""
    array = np.asarray(matrix, dtype=np.float64)
    if array.shape == (ndim, ndim + 1):
        homogeneous = np.eye(ndim + 1, dtype=np.float64)
        homogeneous[:ndim, :] = array
        return homogeneous
    if array.shape == (ndim + 1, ndim + 1):
        return array.copy()
    raise ValueError(
        f"expected matrix of shape ({ndim}, {ndim + 1}) or "
        f"({ndim + 1}, {ndim + 1}), got {tuple(array.shape)}"
    )


def axis_swap_matrix() -> np.ndarray:
    """The 2-D homogeneous matrix exchanging the two spatial axes."""
    return np.array(
        [[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64
    )


def xy_matrix_to_yx(matrix: Any) -> np.ndarray:
    """Convert an ``(x, y)``-ordered affine into ``(y, x)`` order.

    Conjugation by the swap: ``S @ H @ S`` (``S`` is its own inverse).
    """
    swap = axis_swap_matrix()
    return swap @ _as_homogeneous(matrix) @ swap


def yx_matrix_to_xy(matrix: Any) -> np.ndarray:
    """Convert a ``(y, x)``-ordered affine into ``(x, y)`` order."""
    # The swap is an involution, so this is the same operation; both names
    # exist so call sites read in the direction they mean.
    return xy_matrix_to_yx(matrix)


def points_xy_to_yx(points: Any) -> np.ndarray:
    """Reorder an ``(N, 2)`` point array from ``(x, y)`` to ``(y, x)``."""
    array = np.asarray(points, dtype=np.float64)
    if array.ndim != 2 or array.shape[1] != 2:
        raise ValueError(f"expected points of shape (N, 2), got {tuple(array.shape)}")
    return array[:, ::-1].copy()


def points_yx_to_xy(points: Any) -> np.ndarray:
    """Reorder an ``(N, 2)`` point array from ``(y, x)`` to ``(x, y)``."""
    return points_xy_to_yx(points)


def pixel_matrix_to_world(
    matrix: Any,
    scale: Sequence[float] | None,
    target_scale: Sequence[float] | None = None,
) -> np.ndarray:
    """Convert a pixel-space affine into the world-space affine napari stores.

    A pixel-space matrix and a physical-space matrix are different objects.
    ``scale`` is the moving/source pixel scale and ``target_scale`` is the
    reference/target scale.  The conversion is
    ``S_target @ H @ S_source^-1``.  Omitting ``target_scale`` preserves the
    historical same-scale conjugation ``S @ H @ S^-1``.
    """
    homogeneous = _as_homogeneous(matrix)
    values = (
        np.ones(2, dtype=np.float64)
        if scale is None
        else np.asarray(scale, dtype=np.float64).reshape(-1)
    )
    if values.size < 2:
        values = np.ones(2, dtype=np.float64)
    else:
        values = values[-2:]
    if np.any(values == 0):
        raise ValueError(f"scale entries must be non-zero, got {values.tolist()}")

    source_scaling = np.diag([values[0], values[1], 1.0])

    target_values = (
        values
        if target_scale is None
        else np.asarray(target_scale, dtype=np.float64).reshape(-1)
    )
    if target_values.size < 2:
        target_values = np.ones(2, dtype=np.float64)
    else:
        target_values = target_values[-2:]
    if np.any(target_values == 0):
        raise ValueError(
            f"target scale entries must be non-zero, got {target_values.tolist()}"
        )
    target_scaling = np.diag([target_values[0], target_values[1], 1.0])
    return target_scaling @ homogeneous @ np.linalg.inv(source_scaling)


def world_matrix_to_pixel(
    matrix: Any,
    scale: Sequence[float] | None,
    target_scale: Sequence[float] | None = None,
) -> np.ndarray:
    """Inverse of :func:`pixel_matrix_to_world` for the same two scales."""
    homogeneous = _as_homogeneous(matrix)
    source_values = (
        np.ones(2, dtype=np.float64)
        if scale is None
        else np.asarray(scale, dtype=np.float64).reshape(-1)
    )
    if source_values.size < 2:
        source_values = np.ones(2, dtype=np.float64)
    else:
        source_values = source_values[-2:]
    if np.any(source_values == 0):
        raise ValueError(
            f"scale entries must be non-zero, got {source_values.tolist()}"
        )
    target_values = (
        source_values
        if target_scale is None
        else np.asarray(target_scale, dtype=np.float64).reshape(-1)
    )
    if target_values.size < 2:
        target_values = np.ones(2, dtype=np.float64)
    else:
        target_values = target_values[-2:]
    if np.any(target_values == 0):
        raise ValueError(
            f"target scale entries must be non-zero, got {target_values.tolist()}"
        )

    source_scaling = np.diag([source_values[0], source_values[1], 1.0])
    target_scaling = np.diag([target_values[0], target_values[1], 1.0])
    return np.linalg.inv(target_scaling) @ homogeneous @ source_scaling


def matrix_to_ndimage(matrix: Any) -> tuple[np.ndarray, np.ndarray]:
    """Split a *forward* affine into the ``(matrix, offset)`` ndimage wants.

    ``scipy.ndimage`` computes ``output[o] = input[matrix @ o + offset]``, i.e.
    it consumes the *inverse* (target -> source) mapping. Callers of this
    module store forward transforms and never see this; the conversion is here
    so that when it is needed it is named rather than open-coded.
    """
    homogeneous = _as_homogeneous(matrix)
    ndim = homogeneous.shape[0] - 1
    inverse = np.linalg.inv(homogeneous)
    return inverse[:ndim, :ndim].copy(), inverse[:ndim, ndim].copy()


def embed_affine_leading_axes(matrix: Any, extra: int = 1) -> np.ndarray:
    """An ``(N+1, N+1)`` homogeneous matrix as an ``(N+extra+1, N+extra+1)`` one
    that leaves the ``extra`` new leading axes alone.

    The new leading rows and columns are those of the identity; the translation
    column is extended by zeros at the front. A layer that gained leading axes
    (a 2D plane padded to 3D for the 3D view) keeps the same transform of its
    last axes.
    """
    matrix = np.asarray(matrix, dtype=np.float64)
    if matrix.ndim != 2 or matrix.shape[0] != matrix.shape[1] or matrix.shape[0] < 2:
        raise ValueError(f"expected a square homogeneous matrix, got shape {matrix.shape}")
    extra = int(extra)
    if extra < 0:
        raise ValueError("extra must not be negative")
    size = matrix.shape[0] + extra
    result = np.eye(size, dtype=np.float64)
    result[extra:, extra:] = matrix
    return result


def strip_affine_leading_axes(matrix: Any, extra: int = 1, *, atol: float = 1e-9) -> np.ndarray:
    """The inverse of :func:`embed_affine_leading_axes`: drop ``extra`` leading axes.

    Raises ``ValueError`` when the transform couples the leading axes to the
    others (a rotation through the padded axis, a translation along it), for
    which there is no lower-dimensional matrix; the caller decides what to
    restore instead.
    """
    matrix = np.asarray(matrix, dtype=np.float64)
    extra = int(extra)
    if matrix.ndim != 2 or matrix.shape[0] != matrix.shape[1] or matrix.shape[0] <= extra + 1:
        raise ValueError(f"cannot drop {extra} axes from a matrix of shape {matrix.shape}")
    keep = matrix[extra:, extra:]
    expected = np.eye(matrix.shape[0], dtype=np.float64)
    expected[extra:, extra:] = keep
    if not np.allclose(matrix, expected, atol=atol):
        raise ValueError("the transform couples the leading axes to the others")
    return keep.copy()


def pad_leading(values: Any, extra: int, fill: float) -> tuple:
    """``values`` with ``extra`` leading entries of ``fill``: the ``translate``
    (fill 0) or ``scale`` (fill 1) of a layer that gained leading axes."""
    return (float(fill),) * int(extra) + tuple(float(v) for v in values)
