"""Points in the napari viewer <-> scanner positions (plan §5.5, D1).

A live point-scan layer shows its pixels at ``scale`` with no ``translate``:
a world coordinate is micrometres from the centre of the displayed image's
first pixel. The frame's :class:`~imswitch.imcontrol.model.scan_frame.
DisplayedScanGeometry` (filed on the layer with the pixels) says which scan
those pixels came from and which display transform turned them. With it, a
point drawn on the layer maps to the scanner positions under it, and back.

Pure functions over the last two image axes: rows are the second scanned
axis, columns the first (fast) axis.
"""

from __future__ import annotations

import math
from typing import Dict, Mapping, Optional, Sequence, Tuple

import numpy as np

from imswitch.imcontrol.model.scan_frame import AxisGeometry, DisplayedScanGeometry
from imswitch.imcontrol.model.simple_scan import quantize_step_um
from .display_transform import display_to_raw_point, raw_to_display_point


def _axes(shown: DisplayedScanGeometry) -> Tuple[AxisGeometry, Optional[AxisGeometry]]:
    axes = shown.geometry.axes
    return axes[0], (axes[1] if len(axes) > 1 else None)


def _displayScale(shown: DisplayedScanGeometry) -> Tuple[float, float]:
    """World units per displayed pixel, (row, column)."""
    column, row = _axes(shown)
    rawRow = row.step_um if row is not None else column.step_um
    rawColumn = column.step_um
    if (shown.display_transform.rotation // 90) % 2:
        return rawColumn, rawRow
    return rawRow, rawColumn


def world_to_scanner(point: Sequence[float], shown: DisplayedScanGeometry) -> Dict[str, float]:
    """Scanner positions (µm per device) under a world point [..., row, col]."""
    column, row = _axes(shown)
    rowScale, columnScale = _displayScale(shown)
    rawRow, rawColumn = display_to_raw_point(
        float(point[-2]) / rowScale, float(point[-1]) / columnScale,
        shown.raw_shape, shown.display_transform,
    )
    positions = {column.device: column.position_um(rawColumn)}
    if row is not None:
        positions[row.device] = row.position_um(rawRow)
    return positions


def scanner_to_world(positions: Mapping[str, float],
                     shown: DisplayedScanGeometry) -> Tuple[float, float]:
    """The world point [row, col] over scanner positions (µm per device)."""
    column, row = _axes(shown)
    rawColumn = (positions[column.device] - column.first_um) / column.step_um
    rawRow = 0.0
    if row is not None:
        rawRow = (positions[row.device] - row.first_um) / row.step_um
    displayRow, displayColumn = raw_to_display_point(
        rawRow, rawColumn, shown.raw_shape, shown.display_transform
    )
    rowScale, columnScale = _displayScale(shown)
    return displayRow * rowScale, displayColumn * columnScale


def rectangle_to_extents(vertices: Sequence[Sequence[float]],
                         shown: DisplayedScanGeometry) -> Dict[str, Tuple[float, float]]:
    """Per scanned device, the (low, high) positions a drawn shape spans."""
    extents: Dict[str, Tuple[float, float]] = {}
    for vertex in vertices:
        for device, position in world_to_scanner(vertex, shown).items():
            low, high = extents.get(device, (position, position))
            extents[device] = (min(low, position), max(high, position))
    return extents


def extents_to_rectangle(extents: Mapping[str, Tuple[float, float]],
                         shown: DisplayedScanGeometry) -> list:
    """The four world corners [row, col] of a region given per device.

    A shown axis missing from ``extents`` is not part of the region (an XZ
    scan drawn on an XY overview parks Y); pass it as a zero-width extent.
    """
    column, row = _axes(shown)
    columnLow, columnHigh = extents[column.device]
    if row is None:
        corners = [{column.device: columnLow}, {column.device: columnHigh}]
        points = [scanner_to_world(c, shown) for c in corners]
        (r0, c0), (r1, c1) = points
        return [[r0, c0], [r0, c1], [r1, c1], [r1, c0]]
    rowLow, rowHigh = extents[row.device]
    corners = [
        {column.device: columnLow, row.device: rowLow},
        {column.device: columnHigh, row.device: rowLow},
        {column.device: columnHigh, row.device: rowHigh},
        {column.device: columnLow, row.device: rowHigh},
    ]
    return [list(scanner_to_world(corner, shown)) for corner in corners]


#: Name of the viewer layer that keeps the last overview frame, and the key of
#: its ``metadata`` that names the detector whose scan geometry places it.
FROZEN_OVERVIEW_LAYER = 'Overview (frozen)'
FROZEN_OVERVIEW_OF_KEY = 'imswitch.frozenOverviewOf'


def scan_placement(shown: Optional[DisplayedScanGeometry]):
    """Where a shown image's pixels are, without which run or iteration it
    came from (None for no geometry). Equal placements need no re-registration."""
    if shown is None:
        return None
    return shown.geometry.axes, shown.display_transform, tuple(shown.raw_shape)


def registration_affine(source: DisplayedScanGeometry,
                        target: DisplayedScanGeometry) -> Optional[np.ndarray]:
    """The 3 x 3 matrix that puts ``source``'s image into ``target``'s world.

    It maps the *displayed data pixel* ``(row, col, 1)`` of the source image
    to the *world* point ``(row, col, 1)`` the target's live layer uses, so a
    layer with scale 1 and this ``affine`` lies exactly over the scanner
    positions it was scanned at: (target grid)^-1 after (source grid). Both
    grids are in scanner micrometres, so no calibration enters; an offset, a
    different pixel size, a rotation or a flip of either display all land in
    the matrix.

    Only the two axes each image *shows* count (an XYZ acquisition shows its
    X and Y plane): None if those are not the same two devices (an XY image
    cannot be placed in an XZ one).
    """
    sourceAxes = displayed_devices(source)
    if len(sourceAxes) != 2 or set(sourceAxes) != set(displayed_devices(target)):
        return None
    rowScale, columnScale = _displayScale(source)

    def toTargetWorld(row, column):
        positions = world_to_scanner((row * rowScale, column * columnScale), source)
        return scanner_to_world(positions, target)

    origin = np.array(toTargetWorld(0.0, 0.0))
    down = np.array(toTargetWorld(1.0, 0.0)) - origin
    right = np.array(toTargetWorld(0.0, 1.0)) - origin
    matrix = np.eye(3)
    matrix[:2, 0], matrix[:2, 1], matrix[:2, 2] = down, right, origin
    return matrix


def displayed_devices(shown: DisplayedScanGeometry) -> Tuple[str, ...]:
    """The devices of the two axes the displayed image is drawn over, column
    (fast) axis first: the first two scanned axes, as :func:`world_to_scanner`
    and :func:`_displayScale` use them. A third scanned axis (Z, time) is the
    stack the viewer slices through, not a position in the image."""
    column, row = _axes(shown)
    return (column.device,) if row is None else (column.device, row.device)


def shown_devices(shown: DisplayedScanGeometry) -> Tuple[str, ...]:
    """The devices a shown image's axes were scanned by, fast axis first."""
    return tuple(axis.device for axis in shown.geometry.axes)


def centred_extents(extents: Mapping[str, Tuple[float, float]],
                    positions: Mapping[str, float]) -> Dict[str, Tuple[float, float]]:
    """``extents`` (per device, (low, high)) moved so each device named in
    ``positions`` is centred on its position; the sizes stay. Devices not in
    ``positions`` keep their extent."""
    moved: Dict[str, Tuple[float, float]] = {}
    for device, (low, high) in extents.items():
        if device in positions:
            half = (high - low) / 2.0
            moved[device] = (positions[device] - half, positions[device] + half)
        else:
            moved[device] = (low, high)
    return moved


def zoomed_step_um(lengths_um: Sequence[float], pixels: int,
                   finest_um: Optional[float] = None) -> float:
    """The pixel size that gives the longest of ``lengths_um`` ``pixels``
    pixels, on the 1 nm grid the panel keeps its steps on (``Zoom here``:
    the region shrinks, the pixel count stays). With ``finest_um`` (the
    panel's finest useful pixel, the Nyquist end of its slider) the step is
    never finer than that, rounded up to the grid."""
    longest = max(float(length) for length in lengths_um)
    step = quantize_step_um(longest / max(1, int(pixels)))
    if finest_um is not None and step < finest_um:
        step = quantize_step_um(math.ceil(float(finest_um) * 1000.0 - 1e-6) / 1000.0)
    return step


def covering_pixels(length_um: float, step_um: float) -> int:
    """The fewest whole pixels of ``step_um`` that cover ``length_um``."""
    return max(1, int(math.ceil(float(length_um) / float(step_um) - 1e-6)))


__all__ = [
    'FROZEN_OVERVIEW_LAYER',
    'FROZEN_OVERVIEW_OF_KEY',
    'centred_extents',
    'covering_pixels',
    'displayed_devices',
    'extents_to_rectangle',
    'rectangle_to_extents',
    'registration_affine',
    'scan_placement',
    'scanner_to_world',
    'shown_devices',
    'world_to_scanner',
    'zoomed_step_um',
]
