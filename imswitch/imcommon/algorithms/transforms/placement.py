"""Where a detector's pixels are in the sample: grids, calibrations, placements.

One coordinate system per microscope, the **sample frame** (micrometres in the
sample plane), and for every detector a **placement**: the map from the pixels
of the frame it delivers *now* to the sample frame. A placement has two parts
that change at different rates and are therefore kept apart:

* the **grid** -- how this frame's pixels sit in the detector's *native* frame.
  It follows every setting and needs no calibration:

  - a camera's native frame is its chip, in unbinned chip pixels: an image
    pixel ``p`` of a frame with ROI offset ``o`` (unbinned chip pixels) and
    binning ``b`` has its centre at chip ``b * p + (b - 1) / 2 + o``, per axis;
  - a point detector's native frame is the scanner, in µm, in a fixed order of
    two scan devices: an image pixel ``j`` along an axis is at
    ``first_um + j * step_um`` of that axis' device;
  - either may be shown rotated or flipped (the detector's display
    transform), which is one more exact affine step in front of the above.

* the **calibration** -- how the native frame sits in the sample frame. It is
  measured once and changes only when the optics do. The reference detector's
  native frame *defines* the sample frame (a scanner: µm as they are; a
  camera: chip pixels times its pixel size); every other detector reaches it
  through a :class:`~.model.SpatialTransform` between it and the reference.

``pixel -> sample = calibration ∘ grid``. A new ROI, binning, scan centre or
range changes only the grid, so the placement stays right; what invalidates a
calibration is a change of its premise (objective, the native pixel size), not
of the settings.

Conventions are the module's: points are ``(row, col)`` with integer pixel
centres; matrices are homogeneous 3x3 in ``(y, x, 1)`` order, forward.

Calibrations measured on a cropped, binned or rotated image are brought into
the native frame with the grid their own record states
(:func:`grid_of_context`), so a calibration taken at one ROI holds at any.
How sure that conversion is, is part of the answer
(:class:`NativeCalibration`): ``exact`` when the record states its grid,
``assumed`` when it does not but the only reading that fits is the full chip
unbinned, and otherwise a :class:`PlacementError` that says to recalibrate.
Nothing is converted silently.

A scanner's native frame is that of one pair of devices in each device's own
µm, in the order the caller names them -- ``(Y device, X device)`` for the
sample's (y, x); a record in scanner µm is never placed without that order. Its premises -- which way a
device counts positive, its µm per volt, the swept axis' lag -- are not
modelled here; a calibration holds while they do.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np

from .base import TransformModel
from .model import AcquisitionContext, SpatialTransform
from .models.affine import AffineTransform
from .models.composed import ComposedTransform

__all__ = [
    "CONVERSION_ASSUMED",
    "CONVERSION_EXACT",
    "CameraGrid",
    "NativeCalibration",
    "Orientation",
    "Placement",
    "PlacementError",
    "ScanAxis",
    "ScanGrid",
    "STATUS_CALIBRATED",
    "STATUS_REFERENCE",
    "STATUS_UNCALIBRATED",
    "calibration_to_reference",
    "grid_of_context",
    "native_axes_of",
    "place_detector",
]

STATUS_REFERENCE = "reference"
STATUS_CALIBRATED = "calibrated"
STATUS_UNCALIBRATED = "uncalibrated"

CONVERSION_EXACT = "exact"
CONVERSION_ASSUMED = "assumed"


class PlacementError(ValueError):
    """A placement cannot be worked out; the message says what is missing."""


def native_axes_of(devices: Sequence[str]) -> tuple[str, str]:
    """A canonical order of a scan of ``devices``: the two device names,
    sorted, as (row, col), so which axis is fast does not change it. This is
    *not* physical (y, x); a caller that means the sample's (y, x) passes
    ``(Y device, X device)`` explicitly."""
    names = tuple(sorted(str(d) for d in devices))
    if len(names) != 2 or names[0] == names[1]:
        raise PlacementError(f"a scanner frame is two distinct devices, got {list(devices)}")
    return names


@dataclass(frozen=True)
class Orientation:
    """A display transform: quarter turns, then flip X, then flip Y.

    The steps and the pixel-centre convention are those of
    ``imcontrol.controller.display_transform.raw_to_display_point`` (one
    quarter turn sends ``(r, c)`` of an ``H x W`` frame to ``(W - 1 - c, r)``);
    a test keeps the two in agreement.
    """

    rotation: int = 0
    flip_x: bool = False
    flip_y: bool = False

    def __post_init__(self):
        rotation = int(self.rotation) % 360
        if rotation % 90:
            raise PlacementError(f"display rotation must be a multiple of 90 degrees, got {self.rotation}")
        object.__setattr__(self, "rotation", rotation)
        object.__setattr__(self, "flip_x", bool(self.flip_x))
        object.__setattr__(self, "flip_y", bool(self.flip_y))

    @property
    def is_identity(self) -> bool:
        return self.rotation == 0 and not self.flip_x and not self.flip_y

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> "Orientation":
        """From ``{"rotation", "flipX"/"flip_x", "flipY"/"flip_y"}`` (the
        ``displayTransform`` property and the calibration records' copy)."""
        data = dict(data or {})
        return cls(rotation=int(float(data.get("rotation", 0) or 0)),
                   flip_x=bool(data.get("flipX", data.get("flip_x", False))),
                   flip_y=bool(data.get("flipY", data.get("flip_y", False))))

    def to_dict(self) -> dict:
        return {"rotation": self.rotation, "flipX": self.flip_x, "flipY": self.flip_y}

    def displayed_shape(self, raw_shape: Sequence[int]) -> tuple[int, int]:
        rows, cols = int(raw_shape[-2]), int(raw_shape[-1])
        return (cols, rows) if (self.rotation // 90) % 2 else (rows, cols)

    def raw_to_display(self, raw_shape: Sequence[int]) -> np.ndarray:
        """3x3: raw ``(row, col)`` -> displayed ``(row, col)`` of a frame of
        ``raw_shape``."""
        height, width = int(raw_shape[-2]), int(raw_shape[-1])
        matrix = np.eye(3)
        for _ in range(self.rotation // 90):
            # (r, c) -> (width - 1 - c, r)
            turn = np.array([[0.0, -1.0, width - 1.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
            matrix = turn @ matrix
            height, width = width, height
        if self.flip_x:
            matrix = np.array([[1.0, 0.0, 0.0], [0.0, -1.0, width - 1.0], [0.0, 0.0, 1.0]]) @ matrix
        if self.flip_y:
            matrix = np.array([[-1.0, 0.0, height - 1.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]) @ matrix
        return matrix


@dataclass(frozen=True)
class CameraGrid:
    """A camera frame's pixels on its chip.

    ``raw_shape`` is the delivered frame (rows, cols) before any display
    transform; ``offset_yx`` the ROI origin in unbinned chip pixels (the
    manager's ``frameStart`` turned round, or ``(y0, x0)`` of a recorded
    ``Detector:<name>:ROI`` ``[x0, y0, w, h]``); ``binning`` per axis.
    """

    raw_shape: tuple[int, int]
    offset_yx: tuple[float, float] = (0.0, 0.0)
    binning: int = 1
    orientation: Orientation = field(default_factory=Orientation)

    native_units = "px"

    def __post_init__(self):
        object.__setattr__(self, "raw_shape", tuple(int(v) for v in tuple(self.raw_shape)[-2:]))
        object.__setattr__(self, "offset_yx", tuple(float(v) for v in self.offset_yx))
        if int(self.binning) < 1:
            raise PlacementError(f"binning must be >= 1, got {self.binning}")
        object.__setattr__(self, "binning", int(self.binning))

    def raw_to_native(self) -> np.ndarray:
        b = float(self.binning)
        y0, x0 = self.offset_yx
        return np.array([[b, 0.0, (b - 1.0) / 2.0 + y0], [0.0, b, (b - 1.0) / 2.0 + x0], [0.0, 0.0, 1.0]])

    def pixel_to_native(self, *, displayed: bool = False) -> np.ndarray:
        """3x3: pixel ``(row, col)`` of this frame -> chip pixels. With
        ``displayed`` the pixels are those of the frame as shown (after the
        display transform)."""
        matrix = self.raw_to_native()
        if displayed and not self.orientation.is_identity:
            matrix = matrix @ np.linalg.inv(self.orientation.raw_to_display(self.raw_shape))
        return matrix

    @classmethod
    def from_roi(cls, roi: Sequence[int] | None, raw_shape: Sequence[int], binning: int = 1,
                 orientation: Orientation | None = None) -> "CameraGrid":
        """From a ``[x0, y0, width, height]`` ROI (``Detector:<name>:ROI``)."""
        offset = (0.0, 0.0) if roi is None else (float(roi[1]), float(roi[0]))
        return cls(tuple(raw_shape), offset, int(binning or 1), orientation or Orientation())


@dataclass(frozen=True)
class ScanAxis:
    """One scanned axis of a frame: its device, the centre of its first pixel
    and the step, in µm (``scan_frame.AxisGeometry``)."""

    device: str
    first_um: float
    step_um: float


@dataclass(frozen=True)
class ScanGrid:
    """A point-scan frame's pixels in scanner µm.

    ``row_axis`` is the slow axis (image rows), ``col_axis`` the fast axis
    (image columns), as a live frame's ``FrameGeometry`` lists them fast axis
    first. ``native_axes`` is the fixed ``(row device, col device)`` order of
    the native frame; a scan with its fast and slow axes exchanged lands in
    the same native frame.
    """

    row_axis: ScanAxis
    col_axis: ScanAxis
    native_axes: tuple[str, str]
    raw_shape: tuple[int, int] = (0, 0)
    orientation: Orientation = field(default_factory=Orientation)

    native_units = "um"

    def __post_init__(self):
        object.__setattr__(self, "native_axes", tuple(str(v) for v in self.native_axes))
        object.__setattr__(self, "raw_shape", tuple(int(v) for v in tuple(self.raw_shape)[-2:]))
        devices = (self.row_axis.device, self.col_axis.device)
        if set(devices) != set(self.native_axes) or len(set(devices)) != 2:
            raise PlacementError(f"the scan moved {list(devices)}, the native frame is {list(self.native_axes)}: "
                                 "a placement needs a 2-D scan of exactly those two devices")
        for axis in (self.row_axis, self.col_axis):
            if "mock" in axis.device.lower():
                raise PlacementError(f"scan axis {axis.device!r} is virtual: its positions are re-zeroed for every "
                                     "scan, so it has no fixed frame to place")
            if not np.isfinite(axis.step_um) or axis.step_um == 0:
                raise PlacementError(f"scan axis {axis.device!r} has step {axis.step_um} µm")

    def raw_to_native(self) -> np.ndarray:
        r, c = self.row_axis, self.col_axis
        along = np.array([[r.step_um, 0.0, r.first_um], [0.0, c.step_um, c.first_um], [0.0, 0.0, 1.0]])
        if (r.device, c.device) == self.native_axes:
            return along
        swap = np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
        return swap @ along

    def pixel_to_native(self, *, displayed: bool = False) -> np.ndarray:
        matrix = self.raw_to_native()
        if displayed and not self.orientation.is_identity:
            if not all(self.raw_shape):
                raise PlacementError("a displayed scan frame needs its raw shape for the display transform")
            matrix = matrix @ np.linalg.inv(self.orientation.raw_to_display(self.raw_shape))
        return matrix

    @classmethod
    def from_geometry(cls, geometry: Mapping[str, Any], native_axes: Sequence[str] | None = None,
                      raw_shape=(0, 0), orientation: Orientation | None = None) -> "ScanGrid":
        """From a ``FrameGeometry`` dict (``{"axes": [fast, slow, ...]}``, each
        ``{"device", "step_um", "first_um"}``). Only 2-D frames: a third
        scanned axis is a stack of such frames and is refused here.
        ``native_axes`` defaults to :func:`native_axes_of` the two devices."""
        axes = list((geometry or {}).get("axes") or ())
        if len(axes) != 2:
            raise PlacementError(f"a placement needs a 2-D scan frame, the geometry has {len(axes)} axes")
        fast, slow = axes

        def axis(entry):
            return ScanAxis(str(entry["device"]), float(entry["first_um"]), float(entry["step_um"]))

        if native_axes is None:
            native_axes = native_axes_of((fast["device"], slow["device"]))
        return cls(axis(slow), axis(fast), tuple(native_axes), tuple(raw_shape), orientation or Orientation())


def grid_of_context(context: AcquisitionContext, *, native_axes: Sequence[str] | None = None):
    """The grid a calibration record's image was on, from its context, or
    ``None`` when the context does not say enough.

    A camera context needs ``image_shape``; ``roi`` (``[x0, y0, w, h]``) and
    ``binning`` default to the full chip, unbinned. A context made from a live
    snapshot carries ``extra["display_transform"]``: its ``image_shape`` and
    pixels are then those *as displayed*, and the raw shape is derived from
    it. A scan context carries ``extra["scan_geometry"]`` (a ``FrameGeometry``
    dict) and needs ``native_axes``.
    """
    extra = dict(context.extra or {})
    orientation = Orientation.from_mapping(extra.get("display_transform"))
    shape = context.image_shape
    geometry = extra.get("scan_geometry")
    if geometry:
        if native_axes is None:
            raise PlacementError("a scan calibration needs the native scanner axes")
        raw = orientation.displayed_shape(shape) if shape is not None else (0, 0)
        return ScanGrid.from_geometry(geometry, native_axes, raw, orientation)
    if shape is None:
        return None
    # Undo the quarter turns on the shape: displayed_shape is its own inverse.
    raw = orientation.displayed_shape(shape)
    return CameraGrid.from_roi(context.roi, raw, int(context.binning or 1), orientation)


@dataclass(frozen=True)
class NativeCalibration:
    """A calibration brought into native frames: ``model`` maps the
    detector's native frame to the reference's; ``conversion`` says how sure
    the conversion is (``exact`` or ``assumed``) and ``notes`` why."""

    model: TransformModel
    conversion: str = CONVERSION_EXACT
    notes: tuple[str, ...] = ()


def _side_to_native(context: AcquisitionContext, units: str, *, scan: bool, native_axes=None,
                    full_shape: Sequence[int] | None = None, axes: Sequence[str] | None = None):
    """``(3x3, conversion, notes)`` from one side of a record, as stored, to
    that detector's native frame."""
    who = context.detector or "the detector"
    extra = dict(context.extra or {})
    if units == "px":
        displayed = "display_transform" in extra
        if scan:
            if not extra.get("scan_geometry"):
                raise PlacementError(f"the calibration's image of {who!r} does not say which scan it was (no scan "
                                     "geometry): recalibrate from this version on, or from recordings")
            grid = grid_of_context(context, native_axes=native_axes)
            return grid.pixel_to_native(displayed=displayed), CONVERSION_EXACT, ()
        grid = grid_of_context(context)
        if grid is None:
            raise PlacementError(f"the calibration does not say which image of {who!r} it was measured on (no image "
                                 "shape): recalibrate, or calibrate from recordings")
        if context.roi is not None and context.binning is not None:
            return grid.pixel_to_native(displayed=displayed), CONVERSION_EXACT, ()
        full = None if full_shape is None else tuple(int(v) for v in tuple(full_shape)[-2:])
        if context.roi is None and context.binning in (None, 1) and full is not None and grid.raw_shape == full:
            return (grid.pixel_to_native(displayed=displayed), CONVERSION_ASSUMED,
                    (f"{who}: the calibration states no ROI or binning; its image is the full chip, so it is taken "
                     "as unbinned and uncropped",))
        raise PlacementError(f"the calibration of {who!r} was measured on a {grid.raw_shape[0]} x "
                             f"{grid.raw_shape[1]} image and does not say where on the chip (no ROI/binning): "
                             "recalibrate with this version, which records them")
    if units in ("um", "µm"):
        named = tuple(str(a) for a in (axes or ()))
        if native_axes is None:
            raise PlacementError("which scan device is Y and which is X is not known, so the calibration's scanner "
                                 "µm cannot be placed: name the scanner axes in the placement window")
        if not named:
            return np.eye(3), CONVERSION_ASSUMED, (f"{who}: the calibration does not name its scanner axes; "
                                                   f"taken as {list(native_axes or ())}",)
        if named == tuple(native_axes):
            return np.eye(3), CONVERSION_EXACT, ()
        if set(named) != set(native_axes):
            raise PlacementError(f"the calibration's axes {list(named)} are not the scanner axes "
                                 f"{list(native_axes)}")
        return np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]), CONVERSION_EXACT, ()
    raise PlacementError(f"a placement cannot use a calibration in {units!r}")


def calibration_to_reference(record: SpatialTransform, detector: str, reference: str, *,
                             native_axes: Sequence[str] | None = None, scan_detectors: Sequence[str] = (),
                             full_shapes: Mapping[str, Sequence[int]] | None = None) -> NativeCalibration:
    """``detector``'s native frame -> ``reference``'s native frame, from a
    calibration record connecting the two, stored either way round.

    The record's two sides are named by their contexts' ``detector``. A side
    in pixels is brought to its native frame with the grid it was measured on
    (``scan_detectors`` names the point detectors, whose pixels need the
    record's scan geometry; ``full_shapes`` the cameras' full chips, for the
    ``assumed`` reading); a side in µm is the scanner frame ``native_axes``.
    A non-affine record (a polynomial) stays a model chain and has no matrix.
    """
    source = record.source_context.detector
    target = record.target_context.detector
    if (source, target) == (reference, detector):
        record = record.inverse()
    elif (source, target) != (detector, reference):
        raise PlacementError(f"the calibration connects {source!r} and {target!r}, not {detector!r} and "
                             f"{reference!r}")
    scans = {str(d) for d in scan_detectors}
    shapes = dict(full_shapes or {})
    sides = []
    for context, units in ((record.source_context, record.source_units), (record.target_context, record.units)):
        sides.append(_side_to_native(context, units, scan=context.detector in scans, native_axes=native_axes,
                                     full_shape=shapes.get(context.detector),
                                     axes=dict(context.extra or {}).get("axes")))
    (into, into_conv, into_notes), (out, out_conv, out_notes) = sides
    conversion = CONVERSION_EXACT if into_conv == out_conv == CONVERSION_EXACT else CONVERSION_ASSUMED
    notes = tuple(into_notes) + tuple(out_notes)
    matrix = record.model.as_matrix()
    if matrix is not None:
        return NativeCalibration(AffineTransform(out @ matrix @ np.linalg.inv(into)), conversion, notes)
    model = ComposedTransform([AffineTransform(np.linalg.inv(into)), record.model, AffineTransform(out)])
    return NativeCalibration(model, conversion, notes)


@dataclass(frozen=True)
class Placement:
    """A detector's pixels -> sample µm, for one frame.

    ``grid`` maps pixels to the native frame; ``to_sample`` maps the native
    frame to the sample frame (an affine for the reference, a calibrated
    detector with an affine record and an uncalibrated detector; a chain for a
    polynomial). ``status`` is ``reference``, ``calibrated`` or
    ``uncalibrated`` -- the last is placed by its pixel size alone, at an
    arbitrary position, and must be shown as such.
    """

    detector: str
    status: str
    grid: np.ndarray
    to_sample: TransformModel
    calibration_id: str | None = None
    displayed: bool = False
    conversion: str = CONVERSION_EXACT
    notes: tuple[str, ...] = ()

    @property
    def model(self) -> TransformModel:
        native = self.to_sample.as_matrix()
        if native is not None:
            return AffineTransform(native @ self.grid)
        return ComposedTransform([AffineTransform(self.grid), self.to_sample])

    def matrix(self) -> np.ndarray | None:
        """3x3 pixel ``(row, col)`` -> sample ``(y, x)`` µm, or ``None`` for a
        non-affine calibration."""
        return self.model.as_matrix()

    def map_to_sample(self, points) -> np.ndarray:
        return self.model.map_points(points)

    def map_from_sample(self, points) -> np.ndarray:
        return self.model.inverse().map_points(points)

    def to_dict(self) -> dict:
        """What a recording stores: the affine on the pixels as delivered."""
        matrix = self.matrix()
        return {"detector": self.detector, "status": self.status, "calibration": self.calibration_id or "",
                "conversion": self.conversion, "notes": list(self.notes), "displayed": self.displayed, "units": "um",
                "pixel_to_sample": None if matrix is None else matrix.tolist()}


def place_detector(detector: str, grid, *, reference: str, reference_to_sample: np.ndarray,
                   calibration: SpatialTransform | None = None, calibration_id: str | None = None,
                   native_axes: Sequence[str] | None = None, native_pixel_size_um: Sequence[float] | None = None,
                   displayed: bool = False, scan_detectors: Sequence[str] = (),
                   full_shapes: Mapping[str, Sequence[int]] | None = None) -> Placement:
    """The placement of ``detector`` for a frame on ``grid``.

    ``reference_to_sample`` is the 3x3 from the reference's native frame to
    the sample frame (identity for a scanner reference; the pixel size for a
    camera reference). The reference itself needs no calibration. Another
    detector with ``calibration`` (a record connecting it and the reference)
    is calibrated; without one it is placed by ``native_pixel_size_um`` (µm
    per native unit, ``(y, x)``; a scanner's native unit is already µm) and
    marked uncalibrated.
    """
    pixel_to_native = grid.pixel_to_native(displayed=displayed)
    reference_to_sample = np.asarray(reference_to_sample, dtype=np.float64)
    if detector == reference:
        return Placement(detector, STATUS_REFERENCE, pixel_to_native, AffineTransform(reference_to_sample),
                         None, displayed)
    if calibration is not None:
        native = calibration_to_reference(calibration, detector, reference, native_axes=native_axes,
                                          scan_detectors=scan_detectors, full_shapes=full_shapes)
        matrix = native.model.as_matrix()
        if matrix is not None:
            to_sample: TransformModel = AffineTransform(reference_to_sample @ matrix)
        else:
            to_sample = ComposedTransform([native.model, AffineTransform(reference_to_sample)])
        return Placement(detector, STATUS_CALIBRATED, pixel_to_native, to_sample, calibration_id, displayed,
                         native.conversion, native.notes)
    if getattr(grid, "native_units", "px") == "um":
        size = (1.0, 1.0)
    elif native_pixel_size_um is not None:
        size = tuple(float(v) for v in tuple(native_pixel_size_um)[-2:])
    else:
        raise PlacementError(f"{detector!r} has no calibration and no pixel size: it cannot be placed")
    return Placement(detector, STATUS_UNCALIBRATED, pixel_to_native,
                     AffineTransform(np.diag([size[0], size[1], 1.0])), None, displayed)
