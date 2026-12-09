"""A gallery of consecutive slices: the current plane and the next ones beside it.

The viewer shows one plane of a stack; the gallery shows it as the first tile
and the planes after it as the following tiles, left to right, top to bottom.
Past the end of the stack the tiles stay empty (no wrap). Moving the slider
moves the whole gallery by one, so tile 1 is always the plane on screen -- the
one the Sorter sorts.

Only the visible planes are read (``extract_tiles`` indexes one plane per
tile), so a lazy stack stays lazy. The gallery is a view: the result and what
processors receive do not change.

Qt- and napari-free.
"""

from __future__ import annotations

from typing import Any, Sequence

import numpy as np

#: Tiles -> (columns, rows); the sizes the toolbar offers.
GALLERY_LAYOUTS: dict[int, tuple[int, int]] = {
    2: (2, 1),
    3: (3, 1),
    4: (2, 2),
    6: (3, 2),
    8: (4, 2),
    12: (4, 3),
    16: (4, 4),
    25: (5, 5),
}
GALLERY_SIZES: tuple[int, ...] = tuple(GALLERY_LAYOUTS)
#: Off: the ordinary single-plane view.
GALLERY_OFF = 1


def gallery_layout(tiles: int) -> tuple[int, int]:
    """``(columns, rows)`` for ``tiles`` (``(1, 1)`` when off)."""
    tiles = int(tiles)
    if tiles <= GALLERY_OFF:
        return (1, 1)
    try:
        return GALLERY_LAYOUTS[tiles]
    except KeyError as exc:
        raise ValueError(f"No gallery of {tiles} tiles; choose one of {GALLERY_SIZES}") from exc


def tile_planes(current: int, count: int, tiles: int) -> list[int | None]:
    """The plane each tile shows: ``current``, ``current + 1``, ... and None
    past the end of the stack."""
    return [
        index if 0 <= index < int(count) else None
        for index in range(int(current), int(current) + int(tiles))
    ]


def tile_origin(tile: int, plane_shape: Sequence[int], tiles: int) -> tuple[int, int]:
    """``(row, column)`` pixel offset of tile ``tile`` in the montage."""
    columns, _rows = gallery_layout(tiles)
    row, column = divmod(int(tile), columns)
    return (row * int(plane_shape[0]), column * int(plane_shape[1]))


def compose_montage(planes: Sequence[np.ndarray | None], tiles: int, plane_shape,
                    dtype=None, fill=0) -> np.ndarray:
    """Tile ``planes`` (None for an empty tile) into one array, left to right
    and top to bottom. Planes may carry trailing channel axes (RGB)."""
    columns, rows = gallery_layout(tiles)
    height, width = int(plane_shape[0]), int(plane_shape[1])
    first = next((plane for plane in planes if plane is not None), None)
    extra = tuple(first.shape[2:]) if first is not None else ()
    dtype = dtype if dtype is not None else (first.dtype if first is not None else np.float32)
    montage = np.full((rows * height, columns * width) + extra, fill, dtype=dtype)
    for tile, plane in enumerate(planes[: columns * rows]):
        if plane is None:
            continue
        top, left = tile_origin(tile, (height, width), tiles)
        montage[top:top + height, left:left + width] = plane
    return montage


def extract_tiles(data: Any, point: Sequence[int], axis: int, displayed: Sequence[int],
                  tiles: int, *, rgb: bool = False) -> tuple[list[np.ndarray | None], list[int | None]]:
    """Read the tile planes of ``data``, one plane per tile and nothing else.

    ``point`` is the data index on every (non-RGB) axis -- the displayed
    axes' entries are ignored -- ``axis`` the stack axis the gallery runs
    along and ``displayed`` the two displayed axes in (row, column) order.
    With ``rgb`` the last axis of ``data`` holds the colour and is kept whole.
    Returns the planes, each ``(rows, columns[, colour])``, and the plane
    index of each tile.
    """
    shape = tuple(int(size) for size in data.shape)
    ndim = len(shape) - (1 if rgb else 0)
    row_axis, column_axis = int(displayed[0]), int(displayed[1])
    indices = tile_planes(int(point[axis]), shape[axis], tiles)
    planes: list[np.ndarray | None] = []
    for index in indices:
        if index is None:
            planes.append(None)
            continue
        key = []
        for dim in range(ndim):
            if dim in (row_axis, column_axis):
                key.append(slice(None))
            elif dim == axis:
                key.append(index)
            else:
                key.append(int(np.clip(int(point[dim]), 0, shape[dim] - 1)))
        plane = np.asarray(data[tuple(key)])
        if row_axis > column_axis:  # a transposed view: rows are the later axis
            plane = np.swapaxes(plane, 0, 1)
        planes.append(plane)
    return planes, indices


__all__ = [
    "GALLERY_LAYOUTS",
    "GALLERY_OFF",
    "GALLERY_SIZES",
    "compose_montage",
    "extract_tiles",
    "gallery_layout",
    "tile_origin",
    "tile_planes",
]
