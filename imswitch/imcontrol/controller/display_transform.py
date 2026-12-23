from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np


@dataclass(frozen=True)
class DisplayTransform:
    rotation: int = 0
    flip_x: bool = False
    flip_y: bool = False

    @property
    def is_identity(self) -> bool:
        return self.rotation == 0 and not self.flip_x and not self.flip_y


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _normalise_rotation(value: Any) -> int:
    try:
        rotation = int(float(value))
    except (TypeError, ValueError):
        return 0

    rotation %= 360
    if rotation not in {0, 90, 180, 270}:
        return 0
    return rotation


def display_transform_from_properties(
    manager_properties: Mapping[str, Any] | None,
) -> DisplayTransform:
    """Read the display-only detector orientation from managerProperties."""
    if not manager_properties:
        return DisplayTransform()

    nested = manager_properties.get("displayTransform")
    if isinstance(nested, Mapping):
        return DisplayTransform(
            rotation=_normalise_rotation(nested.get("rotation", 0)),
            flip_x=_as_bool(nested.get("flipX", nested.get("flip_x", False))),
            flip_y=_as_bool(nested.get("flipY", nested.get("flip_y", False))),
        )

    return DisplayTransform(
        rotation=_normalise_rotation(manager_properties.get("displayRotation", 0)),
        flip_x=_as_bool(manager_properties.get("displayFlipX", False)),
        flip_y=_as_bool(manager_properties.get("displayFlipY", False)),
    )


def sum_axes_for_display(im, scale, axes):
    """``(image, scale)`` with the leading dimensions ``axes`` (indices into
    the image's axes, all before the last two) summed away, in float so
    counts never saturate; the scale loses those entries when it has one per
    axis. Display only: the frame itself is not touched."""
    im = np.asarray(im)
    axes = tuple(sorted({int(a) for a in axes if 0 <= int(a) < max(0, im.ndim - 2)}))
    if not axes:
        return im, scale
    reduced = im.sum(axis=axes, dtype=np.float64)
    if scale is not None and len(scale) == im.ndim:
        scale = tuple(s for i, s in enumerate(scale) if i not in axes)
    return reduced, scale


def apply_display_transform(
    image: np.ndarray,
    scale: Sequence[float] | None,
    transform: DisplayTransform,
) -> tuple[np.ndarray, Sequence[float] | None]:
    """Apply a detector display transform over the last two image axes."""
    if transform.is_identity or image.ndim < 2:
        return image, scale

    display_image = image
    display_scale = list(scale) if scale is not None else None

    if transform.rotation:
        display_image = np.rot90(
            display_image, k=transform.rotation // 90, axes=(-2, -1)
        )
        if (
            transform.rotation in {90, 270}
            and display_scale is not None
            and len(display_scale) >= 2
        ):
            display_scale[-2], display_scale[-1] = display_scale[-1], display_scale[-2]

    if transform.flip_x:
        display_image = np.flip(display_image, axis=-1)
    if transform.flip_y:
        display_image = np.flip(display_image, axis=-2)

    return np.ascontiguousarray(display_image), display_scale


def raw_to_display_point(
    row: float,
    col: float,
    raw_shape: Sequence[int],
    transform: DisplayTransform,
) -> tuple[float, float]:
    """Where raw pixel ``(row, col)`` lands in the displayed image.

    Coordinates are continuous over the last two axes, with pixel centres at
    integers, so a point anywhere inside a pixel maps consistently. The steps
    are those of :func:`apply_display_transform`: rotate (``np.rot90``, one
    quarter turn sends ``(r, c)`` of an ``H x W`` image to ``(W-1-c, r)``),
    then flip X, then flip Y.
    """
    height, width = int(raw_shape[-2]), int(raw_shape[-1])
    r, c = float(row), float(col)
    for _ in range(transform.rotation // 90):
        r, c = width - 1 - c, r
        height, width = width, height
    if transform.flip_x:
        c = width - 1 - c
    if transform.flip_y:
        r = height - 1 - r
    return r, c


def display_to_raw_point(
    row: float,
    col: float,
    raw_shape: Sequence[int],
    transform: DisplayTransform,
) -> tuple[float, float]:
    """The raw pixel coordinate shown at displayed ``(row, col)``.

    The inverse of :func:`raw_to_display_point`, for the same ``raw_shape``
    (the image's shape *before* the transform).
    """
    height, width = int(raw_shape[-2]), int(raw_shape[-1])
    turns = transform.rotation // 90
    display_height, display_width = (
        (width, height) if turns % 2 else (height, width)
    )
    r, c = float(row), float(col)
    if transform.flip_y:
        r = display_height - 1 - r
    if transform.flip_x:
        c = display_width - 1 - c
    # Undo the quarter turns, last first: (r', c') of the turned image came
    # from (c', w - 1 - r') of the (h, w) image before that turn.
    shapes = []
    h, w = height, width
    for _ in range(turns):
        shapes.append((h, w))
        h, w = w, h
    for h, w in reversed(shapes):
        r, c = c, w - 1 - r
    return r, c


def display_rect_to_raw_rect(
    x: int,
    y: int,
    width: int,
    height: int,
    raw_shape: Sequence[int],
    transform: DisplayTransform,
) -> tuple[int, int, int, int]:
    """The raw-frame rectangle shown as a rectangle of the displayed image.

    ``(x, y)`` is the first displayed pixel (column, row) and ``width`` x
    ``height`` the number of displayed pixels; the result is the same in raw
    pixels of a frame of ``raw_shape`` (rows, columns), before the transform.
    A rectangle drawn on a rotated or flipped live image is not at the same
    offset in the frame the camera delivers -- with a flip it is mirrored
    about the frame centre, with a quarter turn width and height swap.
    """
    x, y, width, height = int(x), int(y), int(width), int(height)
    if transform.is_identity:
        return x, y, width, height
    # Map the first and the last pixel of the rectangle (inclusive), so the
    # mirrored rectangle keeps its exact pixel extent.
    r0, c0 = display_to_raw_point(y, x, raw_shape, transform)
    r1, c1 = display_to_raw_point(
        y + max(height, 1) - 1, x + max(width, 1) - 1, raw_shape, transform
    )
    raw_width = int(round(abs(c1 - c0))) + 1
    raw_height = int(round(abs(r1 - r0))) + 1
    if width < 1 or height < 1:
        turns = transform.rotation // 90
        raw_width, raw_height = (height, width) if turns % 2 else (width, height)
    return int(round(min(c0, c1))), int(round(min(r0, r1))), raw_width, raw_height


class TransformedVolume:
    """A detector's N-D frame with its display transform applied, updated
    plane by plane while a scan fills it.

    :func:`apply_display_transform` copies the whole frame (the rotated or
    flipped view made contiguous). A point-scan stack is published every
    line, so for a detector with a display rotation or flip that was a copy
    of the whole volume per line. Here the transformed volume is kept, and a
    frame of the same buffer, shape, dtype and transform only transforms the
    planes the scan wrote since the previous frame: from the plane of the
    previous frame (it may have been finished since) to the frame's
    ``plane``. Anything else -- another buffer, a new shape, the scan going
    back to an earlier plane, no plane -- transforms the whole frame once
    and starts over. 2-D frames and the identity transform pass straight to
    :func:`apply_display_transform`, as before.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self._key = None
        self._buffer = None
        self._scale = None
        self._lastFlat = None

    @staticmethod
    def _keyOf(image, transform):
        interface = image.__array_interface__
        return (interface['data'][0], image.shape, image.strides,
                image.dtype.str, transform)

    def apply(self, image, scale, transform, plane):
        image = np.asarray(image)
        if transform.is_identity or image.ndim <= 2:
            self.reset()
            return apply_display_transform(image, scale, transform)
        lead = image.shape[:-2]
        key = self._keyOf(image, transform)
        flat = None
        if plane is not None and len(plane) == len(lead):
            try:
                flat = int(np.ravel_multi_index(tuple(int(v) for v in plane), lead))
            except ValueError:
                flat = None
        if (key != self._key or self._buffer is None or flat is None
                or self._lastFlat is None or flat < self._lastFlat):
            self._buffer, self._scale = apply_display_transform(image, scale, transform)
            self._key = key if flat is not None else None
            self._lastFlat = flat
            return self._buffer, self._scale
        for index in range(self._lastFlat, flat + 1):
            planeIndex = np.unravel_index(index, lead)
            self._buffer[planeIndex] = apply_display_transform(
                image[planeIndex], None, transform)[0]
        self._lastFlat = flat
        return self._buffer, self._scale


def crop_displayed_roi(image, bounds, transform: DisplayTransform | None = None):
    """The part of a detector frame inside a ROI drawn on the displayed image.

    ``bounds`` is ``(x0, y0, x1, y1)`` in displayed pixels (x: column, y:
    row), as the viewer's ROI items give it; ``image`` is the raw frame, which
    is shown through ``transform``. The ROI is clipped to the image; one that
    does not overlap it gives an empty array.
    """
    from imswitch.imcommon.algorithms.bead_recognition import normalize_roi_bounds

    shown = np.asarray(image)
    if transform is not None:
        shown = apply_display_transform(shown, None, transform)[0]
    try:
        roi = normalize_roi_bounds(bounds, shown.shape[-2:])
    except ValueError:
        return shown[..., 0:0, 0:0]
    return shown[..., roi.y0:roi.y1, roi.x0:roi.x1]
