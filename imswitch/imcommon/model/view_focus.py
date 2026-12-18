"""Focus mode of the 3D view: what lies further than a radius from the view's
centre is faded, so the structure being looked at stands out of the rest.

The view's centre is napari's ``camera.center``, the point the 3D view
rotates about. Panning moves it, so the faded region follows the camera.

This module is the geometry, Qt-free and GPU-free, so it can be tested and
documented without a display:

* :class:`FocusState`: the centre (world coordinates), the radius, and what
  is left of a structure far outside it.
* :func:`focus_weight`: the falloff. It is 1 inside the radius and eases
  down to the outside opacity across an edge a quarter of the radius wide.
  The 3D view draws the same smoothstep on the GPU
  (``imcommon.view.guitools.napari_focus``).
* :func:`brightest_along_ray`: the structure under a double-click in a
  volume. :func:`point_under_ray` does the same among points (napari-storm's
  rule); the viewer does not fade or pick point layers yet.
* :func:`default_radius`: a radius that suits the data in view.

Points and directions are in napari's order, ``(z, y, x)`` for the displayed
axes, in world units.

After napari-storm and smlm-view3d by Lenny Reinkensmeier (BSD 3-Clause),
whose focus mode for localizations this follows: the same falloff, defaults
and picking.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

import numpy as np

__all__ = [
    "DEFAULT_OUTSIDE_OPACITY",
    "DEFAULT_RADIUS_FRACTION",
    "FOCUS_EDGE_FRACTION",
    "FocusState",
    "brightest_along_ray",
    "default_radius",
    "focus_weight",
    "point_under_ray",
]

#: What is left of a structure far outside the focus region.
DEFAULT_OUTSIDE_OPACITY = 0.15

#: The fade from full to the outside opacity takes this fraction of the radius.
FOCUS_EDGE_FRACTION = 0.25

#: The default radius, as a fraction of the largest side of the data in view.
DEFAULT_RADIUS_FRACTION = 0.15


@dataclass(frozen=True)
class FocusState:
    """A focus region: a sphere about ``center_world`` (displayed axes,
    world units)."""

    center_world: Tuple[float, ...]
    radius: float
    outside_opacity: float = DEFAULT_OUTSIDE_OPACITY

    def __post_init__(self):
        if not np.isfinite(self.radius) or self.radius <= 0:
            raise ValueError("the focus radius must be a positive number")
        if not 0.0 <= self.outside_opacity <= 1.0:
            raise ValueError("the outside opacity must lie between 0 and 1")
        if len(self.center_world) != 3 or not np.all(np.isfinite(self.center_world)):
            raise ValueError("the focus centre is three finite world coordinates")

    @property
    def edge(self) -> float:
        """Width of the fade, beyond the radius."""
        return max(self.radius * FOCUS_EDGE_FRACTION, 1e-9)


def focus_weight(points_world, focus: FocusState) -> np.ndarray:
    """What each point keeps of its opacity: 1 inside the radius, easing to
    the outside opacity across the edge (a smoothstep)."""
    points = np.atleast_2d(np.asarray(points_world, dtype=np.float64))
    delta = points - np.asarray(focus.center_world, dtype=np.float64)
    distance = np.linalg.norm(delta, axis=1)
    t = np.clip((distance - focus.radius) / focus.edge, 0.0, 1.0)
    smooth = t * t * (3.0 - 2.0 * t)
    return 1.0 + (focus.outside_opacity - 1.0) * smooth


def default_radius(extent_world) -> Optional[float]:
    """A radius for the data in view: :data:`DEFAULT_RADIUS_FRACTION` of its
    largest side. ``extent_world`` is ``[[min z, min y, min x], [max ...]]``;
    None when there is nothing with a size."""
    extent = np.asarray(extent_world, dtype=np.float64)
    if extent.shape != (2, 3) or not np.all(np.isfinite(extent)):
        return None
    side = float(np.max(extent[1] - extent[0]))
    return side * DEFAULT_RADIUS_FRACTION if side > 0 else None


def _unit(direction) -> np.ndarray:
    direction = np.asarray(direction, dtype=np.float64)
    norm = float(np.linalg.norm(direction))
    if not np.isfinite(norm) or norm == 0:
        raise ValueError("the view direction must be a non-zero vector")
    return direction / norm


def point_under_ray(points, origin, direction, reach) -> Optional[Tuple[float, ...]]:
    """The middle of the points within ``reach`` of the line through
    ``origin`` along ``direction``, or None: the structure pointed at, at its
    depth. The median of each coordinate, robust to a stray point."""
    points = np.asarray(points, dtype=np.float64)
    if not len(points):
        return None
    unit = _unit(direction)
    relative = points - np.asarray(origin, dtype=np.float64)
    depth = relative @ unit
    lateral = np.einsum("ij,ij->i", relative, relative) - depth * depth
    near = lateral <= float(reach) ** 2
    if not near.any():
        return None
    return tuple(float(c) for c in np.median(points[near], axis=0))


def _box_crossing(origin, unit, shape) -> Optional[Tuple[float, float]]:
    """Where the ray enters and leaves the voxel box ``[-0.5, n - 0.5]``."""
    lo = -0.5 * np.ones(3)
    hi = np.asarray(shape, dtype=np.float64) - 0.5
    t0, t1 = -np.inf, np.inf
    for axis in range(3):
        if abs(unit[axis]) < 1e-12:
            if not lo[axis] <= origin[axis] <= hi[axis]:
                return None
            continue
        a = (lo[axis] - origin[axis]) / unit[axis]
        b = (hi[axis] - origin[axis]) / unit[axis]
        t0, t1 = max(t0, min(a, b)), min(t1, max(a, b))
    return (t0, t1) if t1 >= t0 else None


def brightest_along_ray(volume, origin_data, direction_data,
                        step: float = 0.5) -> Optional[Tuple[float, ...]]:
    """The voxel (data index, ``(z, y, x)``) of the largest value on the line
    through ``origin_data`` along ``direction_data``, both in the volume's
    own index space: what a maximum projection shows at that pixel. None
    when the line misses the volume or crosses only NaN."""
    volume = np.asarray(volume)
    if volume.ndim != 3:
        raise ValueError("a volume has three axes")
    origin = np.asarray(origin_data, dtype=np.float64)
    unit = _unit(direction_data)
    crossing = _box_crossing(origin, unit, volume.shape)
    if crossing is None:
        return None
    t = np.arange(crossing[0], crossing[1] + step, step)
    samples = origin[None, :] + t[:, None] * unit[None, :]
    index = np.rint(samples).astype(np.int64)
    inside = np.all((index >= 0) & (index < np.asarray(volume.shape)), axis=1)
    index = index[inside]
    if not len(index):
        return None
    values = volume[index[:, 0], index[:, 1], index[:, 2]].astype(np.float64)
    if not np.isfinite(values).any():
        return None
    best = int(np.nanargmax(values))
    return tuple(float(c) for c in index[best])


def world_offset_matrix(linear_zyx: Sequence[Sequence[float]]) -> np.ndarray:
    """The data-to-world linear map of the three displayed axes, reordered
    from ``(z, y, x)`` to the ``(x, y, z)`` order of a volume texture: the
    GPU measures distances with it, so an anisotropic z step or an affine
    counts in world units."""
    m = np.asarray(linear_zyx, dtype=np.float64)
    if m.shape != (3, 3):
        raise ValueError("the linear map of three axes is 3 x 3")
    return m[::-1, ::-1]
