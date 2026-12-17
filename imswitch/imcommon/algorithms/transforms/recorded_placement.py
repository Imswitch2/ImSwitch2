"""Where a recording's pixels are in the sample, read from the recording.

ImControl writes, for every detector of a setup with placements, the
attributes ``Placement:<detector>:*`` (:mod:`imswitch.imcontrol.controller.placement_service`):
the calibration part ``native_to_sample`` and, for a camera, the whole
``pixel_to_sample`` of the pixels as saved. This module reads them back into
a :class:`SamplePlacement` -- a 3x3 from the image's ``(row, col)`` to sample
µm ``(y, x)`` and the sample frame it is in -- so ImProcess can overlay
recordings of different detectors, resample one onto another and carry ROIs
between them.

Three ways in, each said in ``source``:

* ``recorded``: a camera's ``pixel_to_sample`` as written at acquisition;
* ``rebuilt from the scan``: a point detector (``native_frame`` ``scanner``),
  whose recording has no ``pixel_to_sample`` (its frame is the scan it recorded, not the live one):
  ``native_to_sample`` composed with the grid of the recording's own
  ``ScanStage:*`` metadata (:func:`~imswitch.imcommon.model.scan_geometry.scan_geometry_from_attributes`)
  in the setup's scanner frame (``sample_axes``);
* ``rebuilt from ROI and binning``: a camera recorded without
  ``pixel_to_sample`` but with ``native_to_sample``, ``Detector:<det>:ROI``
  and ``:Binning``.

A recording without placement attributes has no placement (``None`` and the
reason): nothing is guessed. Two placements are comparable only in the same
**sample frame**, which is the setup (``setup:hash``; a name is shared by many
rigs, so it is not enough) and its reference detector; the frame is the microscope's field, so recordings
at different stage positions overlay as if they were at the same position.

Pure Python and numpy; no Qt, napari or app package.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

from imswitch.imcommon.model.scan_geometry import ScanGeometryError, scan_geometry_from_attributes

from .placement import CameraGrid, PlacementError, ScanGrid

__all__ = [
    "SOURCE_RECORDED",
    "SOURCE_REBUILT_CAMERA",
    "SOURCE_REBUILT_SCAN",
    "SamplePlacement",
    "placement_from_attributes",
]

SOURCE_RECORDED = "recorded"
SOURCE_REBUILT_SCAN = "rebuilt from the scan"
SOURCE_REBUILT_CAMERA = "rebuilt from ROI and binning"

_JSON_PREFIX = "__imswitch_json__:"


@dataclass(frozen=True)
class SamplePlacement:
    """A 2-D pixel grid's place in a sample frame.

    ``matrix`` is the row-major 3x3 from pixel ``(row, col)`` of the image's
    last two axes (integer pixel centres) to sample ``(y, x)`` in µm.
    ``frame`` names the sample frame (setup and reference detector); placements
    in different frames, or with an empty frame, are never related.
    """

    matrix: tuple[float, ...]
    frame: str
    detector: str = ""
    status: str = ""
    source: str = SOURCE_RECORDED
    calibration: str = ""
    notes: tuple[str, ...] = ()

    def __post_init__(self):
        matrix = np.asarray(self.matrix, dtype=np.float64).reshape(3, 3)
        if not np.all(np.isfinite(matrix)) or not np.allclose(matrix[2], (0.0, 0.0, 1.0)):
            raise PlacementError("a placement must be a finite affine 3x3 (last row 0, 0, 1)")
        if abs(np.linalg.det(matrix[:2, :2])) < 1e-15:
            raise PlacementError("a placement must not collapse the image (singular matrix)")
        object.__setattr__(self, "matrix", tuple(float(v) for v in matrix.ravel()))
        object.__setattr__(self, "notes", tuple(str(n) for n in self.notes))

    # -- maths -----------------------------------------------------------------

    def as_array(self) -> np.ndarray:
        return np.asarray(self.matrix, dtype=np.float64).reshape(3, 3)

    def related_to(self, other: "SamplePlacement | None") -> bool:
        return other is not None and bool(self.frame) and self.frame == other.frame

    def pixels_to(self, other: "SamplePlacement") -> np.ndarray:
        """3x3 from this grid's pixels to ``other``'s pixels (same frame only)."""
        if not self.related_to(other):
            raise PlacementError(f"placements in different sample frames ({self.frame!r}, {other.frame!r}) "
                                 "cannot be related")
        return np.linalg.inv(other.as_array()) @ self.as_array()

    def through(self, pixel_map, *, note: str = "") -> "SamplePlacement":
        """The placement of a grid whose pixels map to this one's by ``pixel_map``
        (3x3, new ``(row, col)`` -> these pixels): a crop is a translation, a
        downsampling a scale."""
        matrix = self.as_array() @ np.asarray(pixel_map, dtype=np.float64).reshape(3, 3)
        notes = self.notes + ((note,) if note else ())
        return SamplePlacement(tuple(matrix.ravel()), self.frame, self.detector, self.status, self.source,
                               self.calibration, notes)

    # -- storage -----------------------------------------------------------------

    def to_dict(self) -> dict:
        return {"matrix": list(self.matrix), "frame": self.frame, "detector": self.detector,
                "status": self.status, "source": self.source, "calibration": self.calibration,
                "notes": list(self.notes), "units": "um", "axes": ["y", "x"]}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SamplePlacement":
        return cls(tuple(data["matrix"]), str(data.get("frame") or ""), str(data.get("detector") or ""),
                   str(data.get("status") or ""), str(data.get("source") or SOURCE_RECORDED),
                   str(data.get("calibration") or ""), tuple(data.get("notes") or ()))


# --------------------------------------------------------------------------
# reading a recording
# --------------------------------------------------------------------------

def _decode(value: Any) -> Any:
    """A recorded value as plain Python: JSON-prefixed and JSON strings decoded, arrays as lists."""
    if isinstance(value, bytes):
        value = value.decode()
    if isinstance(value, str):
        text = value[len(_JSON_PREFIX):] if value.startswith(_JSON_PREFIX) else value
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            return value
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _matrix(value: Any) -> np.ndarray | None:
    value = _decode(value)
    if value is None or (isinstance(value, (list, tuple)) and len(value) == 0) or value == "":
        return None
    try:
        array = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError):
        return None
    if array.size != 9:
        return None
    return array.reshape(3, 3)


def _text(value: Any) -> str:
    value = _decode(value)
    return "" if value is None else str(value)


def _detector_of(attrs: Mapping[str, Any]) -> str:
    for key in ("recording:detector_name", "detector_name"):
        name = _text(attrs.get(key))
        if name:
            return name
    placed = {str(key).split(":")[1] for key in attrs if str(key).startswith("Placement:") and str(key).count(":") >= 2}
    return placed.pop() if len(placed) == 1 else ""


def sample_frame_of(attrs: Mapping[str, Any], reference: str) -> str:
    """The sample frame a recording's placements are in: its setup and reference ("" when unknown)."""
    # The hash only: shipped setup names are shared by many rigs.
    setup = _text(attrs.get("setup:hash"))
    if not setup or not reference:
        return ""
    return f"{setup}/{reference}"


def placement_from_attributes(attrs: Mapping[str, Any], image_shape: Sequence[int], *,
                              detector: str | None = None,
                              fast_axis_swept: bool | None = None,
                              label: str = "the recording") -> tuple[SamplePlacement | None, str]:
    """The placement of a recorded image of ``image_shape`` (its last two axes
    are the rows and columns), or ``(None, why not)``. ``attrs`` are flat
    (``"Placement:<det>:<key>"``) as ImProcess reads them; ``detector``
    defaults to the recording's own (``recording:detector_name``)."""
    attrs = dict(attrs or {})
    detector = detector or _detector_of(attrs)
    if not detector:
        return None, f"{label} does not say which detector it is"

    def key(name):
        return attrs.get(f"Placement:{detector}:{name}")

    if not any(str(k).startswith(f"Placement:{detector}:") for k in attrs):
        return None, f"{label} has no placement for {detector!r} (recorded before placements, or none configured)"
    status = _text(key("status"))
    if status in ("", "unplaced"):
        error = _text(key("error"))
        return None, f"{detector!r} was not placed when {label} was recorded" + (f": {error}" if error else "")
    reference = _text(key("reference"))
    frame = sample_frame_of(attrs, reference)
    common = dict(frame=frame, detector=detector, status=status, calibration=_text(key("calibration")))
    notes = [n for n in _text(key("notes")).split("; ") if n]
    if not frame:
        notes.append(f"{label} records no setup hash, so it is not overlaid with other recordings")
    shape = tuple(int(n) for n in tuple(image_shape)[-2:])
    if len(shape) != 2:
        return None, f"{label}: a placement needs an image with rows and columns"

    pixel_to_sample = _matrix(key("pixel_to_sample"))
    native_to_sample = _matrix(key("native_to_sample"))
    try:
        if pixel_to_sample is not None:
            raw_shape = _decode(key("raw_shape"))
            if isinstance(raw_shape, (list, tuple)) and len(raw_shape) == 2 and \
                    tuple(int(n) for n in raw_shape) != shape:
                return None, (f"{label}: the placement was written for a {raw_shape[0]} x {raw_shape[1]} frame, "
                              f"this image is {shape[0]} x {shape[1]} (cropped, binned or derived); not placed")
            recorded_grid = _matrix(key("grid"))
            if recorded_grid is not None and attrs.get(f"Detector:{detector}:Binning") is not None:
                # The live frame the matrix was made for must be the frame recorded.
                expected = _camera_grid(attrs, detector, shape)
                if expected is not None and not np.allclose(expected.pixel_to_native(), recorded_grid, atol=1e-6):
                    return None, (f"{label}: the placement was written for another camera frame than the one "
                                  "recorded (ROI or binning changed while recording); not placed")
            return SamplePlacement(tuple(pixel_to_sample.ravel()), source=SOURCE_RECORDED,
                                   notes=tuple(notes), **common), ""
        if native_to_sample is None:
            return None, f"{label} has no usable placement matrix for {detector!r}"
        native_frame = _text(key("native_frame"))
        if native_frame not in ("scanner", "camera"):
            return None, f"{label} does not say whether {detector!r} is a camera or a scanned detector"
        if native_frame == "scanner":
            axes = [str(a) for a in (_decode(key("native_axes")) or _decode(key("sample_axes")) or [])]
            if len(axes) != 2:
                return None, f"{label} does not record the scanner axes, so the scan cannot be placed"
            swept = _decode(key("scanner_swept"))
            geometry, geometry_notes = scan_geometry_from_attributes(
                attrs, shape, fast_axis_swept=fast_axis_swept,
                swept_by_device=swept if isinstance(swept, dict) else None, label=label)
            grid = ScanGrid.from_geometry(geometry, axes, shape)
            matrix = native_to_sample @ grid.pixel_to_native()
            return SamplePlacement(tuple(matrix.ravel()), source=SOURCE_REBUILT_SCAN,
                                   notes=tuple(notes + geometry_notes), **common), ""
        grid = _camera_grid(attrs, detector, shape)
        if grid is None:
            return None, f"{label} has neither a recorded pixel placement nor the ROI and binning of {detector!r}"
        matrix = native_to_sample @ grid.pixel_to_native()
        return SamplePlacement(tuple(matrix.ravel()), source=SOURCE_REBUILT_CAMERA, notes=tuple(notes), **common), ""
    except (ScanGeometryError, PlacementError, ValueError, KeyError) as error:
        return None, f"{label}: {error}"


def _camera_grid(attrs: Mapping[str, Any], detector: str, shape: tuple[int, int]) -> CameraGrid | None:
    roi = _decode(attrs.get(f"Detector:{detector}:ROI"))
    binning = _decode(attrs.get(f"Detector:{detector}:Binning"))
    if roi is None or not isinstance(roi, (list, tuple)) or len(roi) != 4:
        return None
    try:
        return CameraGrid.from_roi([float(v) for v in roi], shape, int(binning or 1))
    except (TypeError, ValueError, PlacementError):
        return None
