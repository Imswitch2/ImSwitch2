"""The transform slot: points from one frame of reference into another.

A :class:`CoordinateTransform` knows the frame it reads (``source_frame``)
and the one it writes (``target_frame``) and maps ``(N, D)`` coordinates
between them. Two are shipped: :class:`Identity` (the same frame, for a
pipeline whose detection already measures in the frame the action takes --
it is *one click away*, never implicit: a points result reaches an action
only through a ``transform`` step) and :class:`ScaleFlip` (pixels into
micrometres with a pixel size, an optional swap of the two axes, inversions
and an offset: what ``EtSTEDInfo`` holds). Calibrated transforms -- the
polynomial of EtSTED, an affine from a click calibration -- implement the
same protocol and are registered by id; the file format
(:func:`transform_from_dict`) keeps ``type`` for the class and the rest for
its fields, so a calibration file is one of these dicts.
:class:`SpatialTransformRef` (``spatial-transform``) wraps a record of the
shared transform module (``imswitch.imcommon.algorithms.transforms``), such
as the camera -> scanner bead calibration.

Both directions: every transform has :meth:`inverse` (exact, except a
polynomial's, which is fitted over the grid it was calibrated on and refuses
points outside it) and ``inverse_quality()``; :func:`oriented` decides, from
the frame the points are in and the frame the next step takes, whether a
step uses a calibration as stored or inverted -- validation, preflight and
the engine all ask it, so they cannot disagree.

Column order: a points result's columns are in the order its frame's
``axis_order`` says (``yx`` for an image: row, column). A transform keeps the
column order of its source frame unless it says otherwise (``ScaleFlip`` with
``swap_xy``); the action's axis map then says which column drives which
positioner axis.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Protocol, runtime_checkable

import numpy as np

from imswitch.imcommon.model.smartpipeline.frames import CoordinateError, FrameTag, frame_of, points_of


@runtime_checkable
class CoordinateTransform(Protocol):
    id: str
    source_frame: str
    target_frame: str

    def apply(self, points: np.ndarray, context: Mapping[str, Any]) -> np.ndarray:
        """``(N, D)`` in the source frame -> ``(N, D)`` in the target frame.
        ``context`` carries what the tick knows (the frame envelope, the
        step's params); a transform that needs nothing ignores it."""

    def to_dict(self) -> dict: ...


@dataclass(frozen=True)
class Identity:
    """The same coordinates, declared to be in the frame they already are in."""

    id: str
    source_frame: str
    target_frame: str = ""

    def __post_init__(self):
        object.__setattr__(self, "source_frame", str(FrameTag.parse(self.source_frame)))
        target = self.target_frame or self.source_frame
        if str(FrameTag.parse(target)) != self.source_frame:
            raise CoordinateError(
                f"identity transform {self.id!r} cannot relabel {self.source_frame!r} as {target!r}: "
                "a change of frame needs a calibrated transform"
            )
        object.__setattr__(self, "target_frame", self.source_frame)

    def apply(self, points, context=None) -> np.ndarray:
        return np.array(points, dtype=np.float64, copy=True)

    def inverse(self) -> "Identity":
        return self

    def inverse_quality(self) -> dict:
        return {"kind": "exact"}

    def to_dict(self) -> dict:
        return {"type": "identity", "id": self.id, "source_frame": self.source_frame,
                "target_frame": self.target_frame}

    @classmethod
    def from_dict(cls, payload: dict) -> "Identity":
        return cls(id=str(payload.get("id") or "identity"), source_frame=payload["source_frame"],
                   target_frame=payload.get("target_frame", ""))


#: The frame of a transform that reads whatever it is given.
ANY_FRAME = "any"


@dataclass(frozen=True)
class OneToOne:
    """The numbers as they are, 1:1, from any frame into the frame the next
    step takes: camera pixel (row, col) 120, 80 becomes 120, 80 in the units
    of the action. No calibration -- for demonstrations and for points that
    are already where the action wants them. Every pipeline has it as
    ``identity``."""

    id: str = "identity"
    source_frame: str = ANY_FRAME
    target_frame: str = ANY_FRAME

    def apply(self, points, context=None) -> np.ndarray:
        return np.array(points, dtype=np.float64, copy=True)

    def inverse(self) -> "OneToOne":
        return self

    def inverse_quality(self) -> dict:
        return {"kind": "exact"}

    def to_dict(self) -> dict:
        return {"type": "one-to-one", "id": self.id}

    @classmethod
    def from_dict(cls, payload: dict) -> "OneToOne":
        return cls(id=str(payload.get("id") or "identity"))


def reads_any_frame(transform) -> bool:
    return str(getattr(transform, "source_frame", "")) == ANY_FRAME


def writes_any_frame(transform) -> bool:
    return str(getattr(transform, "target_frame", "")) == ANY_FRAME


@dataclass(frozen=True)
class ScaleFlip:
    """Pixels of a detector into the units of a stage or scanner.

    ``out = (p - origin) * pixel_size`` per column, then the two columns
    swapped when ``swap_xy``, then each column negated when ``invert``
    says so, then ``offset`` added. ``origin`` is in source pixels
    (``(0, 0)`` for the corner; the frame centre for a displacement from
    where the field is), ``pixel_size`` in target units per source pixel
    per column, ``offset`` in target units. With ``relative`` true the result
    is a *displacement* (the action moves by it); otherwise it is an absolute
    position in the target frame (the action moves to it).

    :meth:`inverse` is exact and a ``ScaleFlip`` again (offset, inversions,
    swap and scale undone in reverse order). The inverse of a ``relative``
    one reads displacements -- "this far from where the field is", as the
    forward one writes them -- and writes the pixel they point at
    (``origin`` + the displacement in pixels): ``source_relative`` says its
    *input* is a displacement, and inverting again gives ``relative`` back.
    ``calibrated_on`` is the grid of the source pixels; the inverse carries
    it as ``target_calibrated_on`` (its output is those pixels).
    """

    id: str
    source_frame: str
    target_frame: str
    pixel_size: tuple[float, ...] = (1.0, 1.0)
    origin: tuple[float, ...] = (0.0, 0.0)
    swap_xy: bool = False
    invert: tuple[bool, ...] = (False, False)
    offset: tuple[float, ...] = (0.0, 0.0)
    relative: bool = False
    calibrated_on: dict | None = None
    source_relative: bool = False
    target_calibrated_on: dict | None = None

    def __post_init__(self):
        object.__setattr__(self, "source_frame", str(FrameTag.parse(self.source_frame)))
        object.__setattr__(self, "target_frame", str(FrameTag.parse(self.target_frame)))
        for name in ("pixel_size", "origin", "offset"):
            object.__setattr__(self, name, tuple(float(v) for v in getattr(self, name)))
        object.__setattr__(self, "invert", tuple(bool(v) for v in self.invert))
        if any(v == 0 for v in self.pixel_size):
            raise CoordinateError(f"transform {self.id!r}: a pixel size of 0")

    def apply(self, points, context=None) -> np.ndarray:
        array = np.array(points, dtype=np.float64, copy=True)
        if array.size == 0:
            return array
        columns = array.shape[1]
        origin = np.asarray(_padded(self.origin, columns, 0.0))
        scale = np.asarray(_padded(self.pixel_size, columns, 1.0))
        out = (array - origin) * scale
        if self.swap_xy and columns >= 2:
            out[:, [0, 1]] = out[:, [1, 0]]
        for column, flip in enumerate(_padded(self.invert, columns, False)):
            if flip:
                out[:, column] = -out[:, column]
        out += np.asarray(_padded(self.offset, columns, 0.0))
        return out

    def inverse(self) -> "ScaleFlip":
        """Exact: ``p = unscale(unswap(uninvert(q - offset))) + origin``,
        written as a ``ScaleFlip`` (its origin is this offset, its pixel size
        ``1 / pixel_size`` of the column each input lands in, its inversions
        those of the swapped columns, its offset this origin)."""
        n = max(2, len(self.pixel_size), len(self.origin), len(self.offset), len(self.invert))
        scale = _padded(self.pixel_size, n, 1.0)
        invert = _padded(self.invert, n, False)
        order = list(range(n))
        if self.swap_xy:
            order[0], order[1] = 1, 0
        return ScaleFlip(
            id=self.id, source_frame=self.target_frame, target_frame=self.source_frame,
            pixel_size=tuple(1.0 / scale[order[j]] for j in range(n)),
            origin=tuple(_padded(self.offset, n, 0.0)), swap_xy=self.swap_xy,
            invert=tuple(invert[order[j]] for j in range(n)), offset=tuple(_padded(self.origin, n, 0.0)),
            relative=self.source_relative, source_relative=self.relative,
            calibrated_on=self.target_calibrated_on, target_calibrated_on=self.calibrated_on,
        )

    def inverse_quality(self) -> dict:
        return {"kind": "exact"}

    def to_dict(self) -> dict:
        payload = {"type": "scale-flip", "id": self.id, "source_frame": self.source_frame,
                   "target_frame": self.target_frame, "pixel_size": list(self.pixel_size),
                   "origin": list(self.origin), "swap_xy": self.swap_xy, "invert": list(self.invert),
                   "offset": list(self.offset), "relative": self.relative}
        if self.source_relative:
            payload["source_relative"] = True
        if self.calibrated_on:
            payload["calibrated_on"] = dict(self.calibrated_on)
        if self.target_calibrated_on:
            payload["target_calibrated_on"] = dict(self.target_calibrated_on)
        return payload

    @classmethod
    def from_dict(cls, payload: dict) -> "ScaleFlip":
        return cls(
            id=str(payload["id"]), source_frame=payload["source_frame"], target_frame=payload["target_frame"],
            pixel_size=tuple(payload.get("pixel_size", (1.0, 1.0))), origin=tuple(payload.get("origin", (0.0, 0.0))),
            swap_xy=bool(payload.get("swap_xy", False)), invert=tuple(payload.get("invert", (False, False))),
            offset=tuple(payload.get("offset", (0.0, 0.0))), relative=bool(payload.get("relative", False)),
            calibrated_on=payload.get("calibrated_on"), source_relative=bool(payload.get("source_relative", False)),
            target_calibrated_on=payload.get("target_calibrated_on"),
        )


def _padded(values, length: int, fill):
    values = list(values)
    return (values + [fill] * length)[:length]


#: The 20 coefficients of EtSTED's third-order polynomial, in its order.
POLYNOMIAL3_COEFFICIENTS = 20


def polynomial3_apply(coefficients, c1, c2):
    """EtSTED's third-order polynomial: ``(c1, c2) -> (out1, out2)``, vectorised."""
    a = coefficients
    out1 = (a[0] * c1**3 + a[1] * c2**3 + a[2] * c2 * c1**2 + a[3] * c1 * c2**2
            + a[4] * c1**2 + a[5] * c2**2 + a[6] * c1 * c2 + a[7] * c1 + a[8] * c2 + a[9])
    out2 = (a[10] * c1**3 + a[11] * c2**3 + a[12] * c2 * c1**2 + a[13] * c1 * c2**2
            + a[14] * c1**2 + a[15] * c2**2 + a[16] * c1 * c2 + a[17] * c1 + a[18] * c2 + a[19])
    return out1, out2


@dataclass(frozen=True)
class Polynomial3:
    """EtSTED's calibrated transform: a third-order polynomial from one
    detector's pixels to the scan (or stage) coordinates, with the setup's
    ``swapXY`` / ``invertX`` / ``invertY`` applied before it, as
    ``EtSTEDTransformService.prepare_input_coords`` does.

    The polynomial reads a point as ``(c1, c2)`` -- EtSTED's ``(x, y)`` --
    while a points result's columns are ``(row, col)`` = ``(y, x)``; the
    transform takes the columns in the order ``columns`` says (``"yx"``:
    column 1 is x) and writes its two outputs back in the same places.
    ``calibrated_on`` is the pixel grid the calibration was made on
    (:class:`~.frames.FrameIdentity` as a dict); a run on another grid is
    refused at arm.

    :meth:`inverse` is numerical: a third-order polynomial (no swap or
    inversion: they are folded in) fitted by least squares to the forward
    map sampled over ``calibrated_on``'s grid, so it exists only when that
    grid is recorded, then refined by Newton steps on the forward map. The
    inverse keeps the forward one in ``inverse_of``
    (inverting it again gives the forward one back exactly), carries the
    grid as ``target_calibrated_on`` and refuses points that land outside
    it (it is not extrapolated).
    """

    id: str
    source_frame: str
    target_frame: str
    coefficients: tuple[float, ...]
    swap_xy: bool = False
    invert_x: bool = False
    invert_y: bool = False
    columns: str = "yx"
    calibrated_on: dict | None = None
    target_calibrated_on: dict | None = None
    inverse_of: dict | None = field(default=None, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "source_frame", str(FrameTag.parse(self.source_frame)))
        object.__setattr__(self, "target_frame", str(FrameTag.parse(self.target_frame)))
        coefficients = tuple(float(c) for c in np.asarray(self.coefficients, dtype=float).reshape(-1))
        if len(coefficients) != POLYNOMIAL3_COEFFICIENTS:
            raise CoordinateError(f"transform {self.id!r}: a third-order polynomial has "
                                  f"{POLYNOMIAL3_COEFFICIENTS} coefficients, got {len(coefficients)}")
        object.__setattr__(self, "coefficients", coefficients)
        if self.columns not in ("yx", "xy"):
            raise CoordinateError(f"transform {self.id!r}: columns must be 'yx' or 'xy'")

    def apply(self, points, context=None) -> np.ndarray:
        array = np.array(points, dtype=np.float64, copy=True)
        if array.size == 0:
            return array
        if array.shape[1] < 2:
            raise CoordinateError(f"transform {self.id!r} needs two coordinate columns")
        x_col, y_col = (1, 0) if self.columns == "yx" else (0, 1)
        x, y = array[:, x_col].copy(), array[:, y_col].copy()
        if self.swap_xy:
            x, y = y, x
        if self.invert_x:
            x = -x
        if self.invert_y:
            y = -y
        out1, out2 = polynomial3_apply(self.coefficients, x, y)
        out = array.copy()
        out[:, x_col], out[:, y_col] = out1, out2
        if self.inverse_of is not None:
            out = self._refine(out, array, (x_col, y_col))
        if self.inverse_of is not None and self.target_calibrated_on:
            outside = _outside_grid(out, self.target_calibrated_on, self.columns)
            if outside.any():
                raise CoordinateError(
                    f"transform {self.id!r} (used inverted: a fitted polynomial) is not extrapolated: "
                    f"{int(outside.sum())} of {len(out)} point(s) land outside the calibrated grid "
                    f"{_grid_text(self.target_calibrated_on)}")
        return out

    def _refine(self, guess: np.ndarray, wanted: np.ndarray, cols: tuple[int, int]) -> np.ndarray:
        """Newton steps on the forward polynomial from the fitted cubic's
        guess, so the inverse is limited by the forward map, not by how well
        a cubic follows its inverse (a few steps; finite-difference
        Jacobian)."""
        forward = Polynomial3.from_dict(self.inverse_of)
        x = guess.copy()
        for _ in range(8):
            residual = forward.apply(x)[:, cols] - wanted[:, cols]
            if not np.all(np.isfinite(residual)) or np.max(np.abs(residual), initial=0.0) < 1e-12:
                break
            jacobian = np.empty((len(x), 2, 2))
            for k, col in enumerate(cols):
                step = 1e-4 * np.maximum(1.0, np.abs(x[:, col]))
                moved = x.copy()
                moved[:, col] += step
                jacobian[:, :, k] = (forward.apply(moved)[:, cols] - forward.apply(x)[:, cols]) / step[:, None]
            try:
                delta = np.linalg.solve(jacobian, -residual[..., None])[..., 0]
            except np.linalg.LinAlgError:
                break
            x[:, cols[0]] += delta[:, 0]
            x[:, cols[1]] += delta[:, 1]
        return x

    def _grid_points(self, grid: dict, samples: int = 41) -> np.ndarray:
        rows, cols = (int(v) for v in grid["shape"][-2:])
        r = np.linspace(0.0, rows - 1.0, samples)
        c = np.linspace(0.0, cols - 1.0, samples)
        rr, cc = np.meshgrid(r, c, indexing="ij")
        first, second = (rr.ravel(), cc.ravel()) if self.columns == "yx" else (cc.ravel(), rr.ravel())
        return np.column_stack([first, second])

    def inverse(self) -> "Polynomial3":
        """The numerical inverse (see the class docstring); raises
        :class:`CoordinateError` without ``calibrated_on`` -- there is no
        domain to fit it on, and one is not guessed."""
        if self.inverse_of is not None:
            return Polynomial3.from_dict(self.inverse_of)
        if not self.calibrated_on or not (self.calibrated_on or {}).get("shape"):
            raise CoordinateError(
                f"transform {self.id!r} cannot be inverted safely: a polynomial's inverse is fitted over the grid "
                "it was calibrated on, and this one records none (calibrated_on)")
        grid = self._grid_points(self.calibrated_on)
        mapped = self.apply(grid)
        x_col, y_col = (1, 0) if self.columns == "yx" else (0, 1)
        c1, c2 = mapped[:, x_col], mapped[:, y_col]
        design = np.column_stack([c1**3, c2**3, c2 * c1**2, c1 * c2**2, c1**2, c2**2, c1 * c2, c1, c2,
                                  np.ones_like(c1)])
        norm = np.linalg.norm(design, axis=0)
        norm[norm == 0] = 1.0
        solution, _res, rank, _sv = np.linalg.lstsq(design / norm, np.column_stack([grid[:, x_col], grid[:, y_col]]),
                                                    rcond=None)
        if int(rank) < design.shape[1]:
            raise CoordinateError(f"transform {self.id!r} cannot be inverted: the forward map is degenerate")
        solution = solution / norm[:, None]
        return Polynomial3(
            id=self.id, source_frame=self.target_frame, target_frame=self.source_frame,
            coefficients=tuple(solution[:, 0]) + tuple(solution[:, 1]), columns=self.columns,
            calibrated_on=self.target_calibrated_on, target_calibrated_on=dict(self.calibrated_on),
            inverse_of=self.to_dict(),
        )

    def inverse_quality(self) -> dict:
        """``{"kind": "numerical", "worst_round_trip": px, "worst_round_trip_target": <target units>, ...}``
        over the calibrated grid, or ``{"kind": "none", "reason": ...}``."""
        forward = Polynomial3.from_dict(self.inverse_of) if self.inverse_of is not None else self
        try:
            inverse = forward.inverse()
        except CoordinateError as error:
            return {"kind": "none", "reason": str(error)}
        grid = forward._grid_points(forward.calibrated_on)
        mapped = forward.apply(grid)
        back = replace(inverse, target_calibrated_on=None).apply(mapped)   # measured, not refused
        again = forward.apply(back)
        return {"kind": "numerical", "samples": 41, "unit": "px",
                "worst_round_trip": float(np.max(np.linalg.norm(back - grid, axis=1))),
                "worst_round_trip_target": float(np.max(np.linalg.norm(again - mapped, axis=1))),
                "target_unit": "", "domain": _grid_text(forward.calibrated_on)}

    def to_dict(self) -> dict:
        payload = {"type": "polynomial3", "id": self.id, "source_frame": self.source_frame,
                   "target_frame": self.target_frame, "coefficients": list(self.coefficients),
                   "swap_xy": self.swap_xy, "invert_x": self.invert_x, "invert_y": self.invert_y,
                   "columns": self.columns}
        if self.calibrated_on:
            payload["calibrated_on"] = dict(self.calibrated_on)
        if self.target_calibrated_on:
            payload["target_calibrated_on"] = dict(self.target_calibrated_on)
        if self.inverse_of is not None:
            payload["inverse_of"] = dict(self.inverse_of)
        return payload

    @classmethod
    def from_dict(cls, payload: dict) -> "Polynomial3":
        return cls(
            id=str(payload["id"]), source_frame=payload["source_frame"], target_frame=payload["target_frame"],
            coefficients=tuple(payload["coefficients"]), swap_xy=bool(payload.get("swap_xy", False)),
            invert_x=bool(payload.get("invert_x", False)), invert_y=bool(payload.get("invert_y", False)),
            columns=str(payload.get("columns", "yx")), calibrated_on=payload.get("calibrated_on"),
            target_calibrated_on=payload.get("target_calibrated_on"), inverse_of=payload.get("inverse_of"),
        )


def _grid_text(grid: dict | None) -> str:
    grid = dict(grid or {})
    shape = list(grid.get("shape") or [])
    text = " x ".join(str(int(v)) for v in shape) + " px" if shape else "?"
    if grid.get("offset"):
        text += f" at offset {list(grid['offset'])}"
    return text


def _outside_grid(points: np.ndarray, grid: dict, columns: str = "yx") -> np.ndarray:
    """Rows of ``points`` (pixels, in ``columns`` order) outside the grid's
    pixels (a pixel reaches half a pixel beyond its centre)."""
    rows, cols = (int(v) for v in grid["shape"][-2:])
    r, c = (points[:, 0], points[:, 1]) if columns == "yx" else (points[:, 1], points[:, 0])
    return (r < -0.5) | (r > rows - 0.5) | (c < -0.5) | (c > cols - 0.5)


@dataclass(frozen=True)
class ScanGeometry:
    """Pixels of a scan-driven detector into the scanner's micrometres, by
    the geometry of the scan that made the frame.

    No calibration numbers: the scan itself says where each pixel was
    (``frame_geometry_from_scan``; the frame carries it under
    ``metadata["geometry"]`` as ``{"axes": [{"device", "step_um", "count",
    "first_um"}, ...]}``, fast axis first, so rows are the second axis and
    columns the first). Column 0 of the points (rows) becomes the second
    axis's position, column 1 (columns) the first axis's -- ``(Y_um, X_um)``
    for an X-fast scan, which is the ``["Y", "X"]`` axis order the actions
    take by default.

    With ``inverted`` it maps the other way, scanner micrometres into the
    pixels of the frame whose geometry is in the context (exact; it needs
    that same geometry when it is applied). :meth:`inverse` flips it.
    """

    id: str
    source_frame: str
    target_frame: str
    inverted: bool = False

    def __post_init__(self):
        object.__setattr__(self, "source_frame", str(FrameTag.parse(self.source_frame)))
        object.__setattr__(self, "target_frame", str(FrameTag.parse(self.target_frame)))

    def apply(self, points, context=None) -> np.ndarray:
        array = np.array(points, dtype=np.float64, copy=True)
        if array.size == 0:
            return array
        frame = (context or {}).get("frame")
        geometry = getattr(frame, "metadata", {}).get("geometry") if frame is not None else None
        axes = list((geometry or {}).get("axes") or [])
        if len(axes) < 2:
            raise CoordinateError(f"transform {self.id!r}: this frame carries no scan geometry")
        fast, slow = axes[0], axes[1]
        out = array.copy()
        if self.inverted:
            steps = float(slow["step_um"]), float(fast["step_um"])
            if 0.0 in steps:
                raise CoordinateError(f"transform {self.id!r}: the scan geometry has a step of 0")
            out[:, 0] = (array[:, 0] - float(slow["first_um"])) / steps[0]
            out[:, 1] = (array[:, 1] - float(fast["first_um"])) / steps[1]
            return out
        out[:, 0] = float(slow["first_um"]) + array[:, 0] * float(slow["step_um"])
        out[:, 1] = float(fast["first_um"]) + array[:, 1] * float(fast["step_um"])
        return out

    def inverse(self) -> "ScanGeometry":
        return ScanGeometry(self.id, self.target_frame, self.source_frame, inverted=not self.inverted)

    def inverse_quality(self) -> dict:
        return {"kind": "exact"}

    def to_dict(self) -> dict:
        payload = {"type": "scan-geometry", "id": self.id, "source_frame": self.source_frame,
                   "target_frame": self.target_frame}
        if self.inverted:
            payload["inverted"] = True
        return payload

    @classmethod
    def from_dict(cls, payload: dict) -> "ScanGeometry":
        return cls(id=str(payload["id"]), source_frame=payload["source_frame"], target_frame=payload["target_frame"],
                   inverted=bool(payload.get("inverted", False)))


@dataclass(frozen=True)
class SpatialTransformRef:
    """A record of the shared transform module
    (:mod:`imswitch.imcommon.algorithms.transforms`, ``imswitch.transform/1``)
    used as a pipeline transform: the bead calibration's camera -> scanner
    map, or anything the Transform Calibration panel saved.

    The record is named by ``path`` (relative to the calibrations folder,
    which :func:`~imswitch.imcontrol.model.smartpipeline.calibrations.load_calibrations`
    passes as ``base``; or absolute) or embedded as ``record``.

    Conventions: the module's points are ``(row, col)`` -- ``(..., y, x)``,
    pixel centres -- which is a points result's ``yx`` column order, so
    points go to ``map_points`` as they are. Its output columns are in the
    order ``target_axes`` names (the record's
    ``target_context.extra["axes"]``; positioner names, e.g. ``["Y", "X"]``),
    in the record's ``units`` (``um`` for a bead calibration: Advanced scan
    centres); a ``run-scan`` step after it takes ``axes`` in that order.
    ``calibrated_on`` comes from the record's ``source_context`` (image
    shape, binning, ROI ``[x0, y0, w, h]`` -> offset ``(y0, x0)``), so arming
    on another camera grid is refused.

    Both directions: with ``inverted`` the reference applies the record's
    :meth:`~imswitch.imcommon.algorithms.transforms.SpatialTransform.inverse`
    (frames and contexts swapped; ``record``/``path`` still name the record
    as fitted, which stays in :attr:`forward`). Units, ``target_axes`` and
    the grids follow the side they belong to: a grid (``calibrated_on``)
    belongs to the *pixel* side, so after inversion it constrains the output
    (:attr:`target_calibrated_on`), not the input. A fitted (numerical)
    inverse refuses points whose result lies outside the calibrated domain
    rather than extrapolate it.
    """

    id: str
    source_frame: str
    target_frame: str
    path: str = ""
    record: dict | None = None
    base: Any = field(default=None, compare=False, repr=False)
    transform: Any = field(default=None, compare=False, repr=False)
    inverted: bool = False

    def __post_init__(self):
        object.__setattr__(self, "source_frame", str(FrameTag.parse(self.source_frame)))
        object.__setattr__(self, "target_frame", str(FrameTag.parse(self.target_frame)))
        forward = self.transform if self.transform is not None else self._load()
        if getattr(forward, "ndim", 2) != 2:
            raise CoordinateError(f"transform {self.id!r}: the record is {forward.ndim}-D, a pipeline maps 2-D points")
        object.__setattr__(self, "forward", forward)
        if self.inverted:
            try:
                oriented_record = forward.inverse()
            except (ValueError, ArithmeticError, np.linalg.LinAlgError) as exc:
                raise CoordinateError(f"transform {self.id!r} cannot be inverted: {exc}") from exc
            object.__setattr__(self, "transform", oriented_record)
        else:
            object.__setattr__(self, "transform", forward)

    def _load(self):
        from imswitch.imcommon.algorithms.transforms import io as transform_io

        try:
            if self.record is not None:
                return transform_io.from_dict(self.record)
            if not self.path:
                raise CoordinateError(f"transform {self.id!r}: a spatial-transform needs 'path' or 'record'")
            from pathlib import Path

            path = Path(self.path)
            if not path.is_absolute():
                if self.base is None:
                    raise CoordinateError(f"transform {self.id!r}: the relative path {self.path!r} needs the "
                                          "calibrations folder")
                path = Path(self.base) / path
            return transform_io.load_json(path)
        except CoordinateError:
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CoordinateError(f"transform {self.id!r}: cannot read the transform record: {exc}") from exc

    @classmethod
    def of(cls, transform, transform_id: str, source_frame: str | None = None, target_frame: str | None = None):
        """An embedded reference to an in-memory ``SpatialTransform``."""
        from imswitch.imcommon.algorithms.transforms import io as transform_io

        return cls(id=transform_id, source_frame=source_frame or transform.source_frame,
                   target_frame=target_frame or transform.target_frame, record=transform_io.to_dict(transform),
                   transform=transform)

    def inverse(self) -> "SpatialTransformRef":
        """The same record used the other way round (see the class docstring)."""
        return SpatialTransformRef(id=self.id, source_frame=self.target_frame, target_frame=self.source_frame,
                                   path=self.path, record=self.record, base=self.base, transform=self.forward,
                                   inverted=not self.inverted)

    def inverse_quality(self) -> dict:
        """The record's :meth:`~imswitch.imcommon.algorithms.transforms.SpatialTransform.inverse_quality`
        (stored at save time; measured now for an older record)."""
        return self.forward.inverse_quality()

    @property
    def target_axes(self) -> tuple[str, ...]:
        return tuple(str(a) for a in (self.transform.target_context.extra.get("axes") or ()))

    @property
    def units(self) -> str:
        """The unit of the output (target side)."""
        return str(self.transform.units)

    @property
    def source_units(self) -> str:
        return str(self.transform.source_units)

    @staticmethod
    def _grid(context) -> dict | None:
        if context.image_shape is None:
            return None
        binning = int(context.binning or 1)
        offset = [int(context.roi[1]), int(context.roi[0])] if context.roi else [0, 0]
        identity = {"shape": [int(v) for v in context.image_shape[-2:]], "binning": [binning, binning],
                    "offset": offset, "axis_order": "yx"}
        if context.pixel_size_um:
            identity["pixel_size_um"] = [float(v) for v in context.pixel_size_um]
        return identity

    @property
    def calibrated_on(self) -> dict | None:
        """The pixel grid of the input side (when the input is pixels)."""
        if self.source_units != "px":
            return None
        return self._grid(self.transform.source_context)

    @property
    def target_calibrated_on(self) -> dict | None:
        """The pixel grid of the output side (when the output is pixels:
        an inverted camera -> scanner calibration writes camera pixels)."""
        if self.units != "px":
            return None
        return self._grid(self.transform.target_context)

    def apply(self, points, context=None) -> np.ndarray:
        array = np.array(points, dtype=np.float64, copy=True)
        if array.size == 0:
            return array
        if array.ndim != 2 or array.shape[1] != 2:
            raise CoordinateError(f"transform {self.id!r} maps (row, col) points, got shape {array.shape}")
        out = np.asarray(self.transform.map_points(array), dtype=np.float64)
        if self.inverted and not self.forward.model.has_analytic_inverse:
            from imswitch.imcommon.algorithms.transforms import calibrated_domain

            domain = calibrated_domain(self.forward)
            if domain is None:
                raise CoordinateError(f"transform {self.id!r} cannot be used inverted: its inverse is fitted "
                                      "numerically and no calibrated domain is recorded")
            low, high = domain
            margin = np.maximum(1e-3 * (high - low), 1e-9)
            outside = np.any((out < low - margin) | (out > high + margin), axis=1)
            if outside.any():
                raise CoordinateError(
                    f"transform {self.id!r} (used inverted: a fitted inverse) is not extrapolated: "
                    f"{int(outside.sum())} of {len(out)} point(s) land outside the calibrated field "
                    f"(rows {low[0]:.1f}..{high[0]:.1f}, columns {low[1]:.1f}..{high[1]:.1f} "
                    f"{self.forward.source_units})")
        return out

    def to_dict(self) -> dict:
        payload = {"type": "spatial-transform", "id": self.id, "source_frame": self.source_frame,
                   "target_frame": self.target_frame}
        if self.path:
            payload["path"] = self.path
        else:
            payload["record"] = self.record
        if self.inverted:
            payload["inverted"] = True
        if self.target_axes:
            payload["target_axes"] = list(self.target_axes)
        # The fit quality, for the record and for the pipeline log (boxes.transform_record).
        payload.update(self.quality())
        return payload

    def quality(self) -> dict:
        """``residual_rms_um``, ``residual_max_um`` and ``n_beads`` (pairs
        used) when the record states them."""
        out = {}
        residuals = self.transform.residuals
        provenance = dict(self.transform.provenance or {})
        if residuals is not None and str(residuals.unit) in ("um", "µm"):
            out["residual_rms_um"] = float(provenance.get("residual_rms_um", residuals.rms))
            out["residual_max_um"] = float(provenance.get("residual_max_um", residuals.max))
            out["n_beads"] = int(provenance.get("beads_used", residuals.n_inliers))
        return out

    @classmethod
    def from_dict(cls, payload: dict) -> "SpatialTransformRef":
        ref = cls(id=str(payload["id"]), source_frame=payload["source_frame"], target_frame=payload["target_frame"],
                  path=str(payload.get("path") or ""), record=payload.get("record"), base=payload.get("_base"),
                  inverted=bool(payload.get("inverted", False)))
        expected = payload.get("target_axes")
        if expected and ref.target_axes and list(expected) != list(ref.target_axes):
            raise CoordinateError(f"transform {ref.id!r}: target_axes {list(expected)} disagree with the record's "
                                  f"{list(ref.target_axes)}")
        return ref


_TYPES = {"identity": Identity, "one-to-one": OneToOne, "scale-flip": ScaleFlip, "polynomial3": Polynomial3, "scan-geometry": ScanGeometry,
          "spatial-transform": SpatialTransformRef}


def transform_from_dict(payload: dict):
    """A transform from its ``to_dict`` form (``type`` picks the class)."""
    if not isinstance(payload, dict):
        raise CoordinateError(f"a transform must be an object, got {payload!r}")
    kind = str(payload.get("type") or "")
    cls = _TYPES.get(kind)
    if cls is None:
        raise CoordinateError(f"unknown transform type {kind!r} (known: {', '.join(_TYPES)})")
    try:
        return cls.from_dict(payload)
    except KeyError as exc:
        raise CoordinateError(f"transform of type {kind!r} needs {exc.args[0]!r}") from None


class TransformRegistry:
    """The transforms a pipeline may name, by id."""

    def __init__(self, transforms=()):
        self._by_id: dict[str, Any] = {}
        for transform in transforms:
            self.register(transform)

    def register(self, transform) -> None:
        self._by_id[str(transform.id)] = transform

    def get(self, transform_id: str):
        return self._by_id.get(str(transform_id))

    def ids(self) -> tuple[str, ...]:
        return tuple(self._by_id)

    def __contains__(self, transform_id) -> bool:
        return str(transform_id) in self._by_id

    @classmethod
    def from_dicts(cls, payloads) -> "TransformRegistry":
        return cls(transform_from_dict(payload) for payload in payloads)

    def to_dicts(self) -> list[dict]:
        return [transform.to_dict() for transform in self._by_id.values()]


def apply_transform(obj, transform, context: Mapping[str, Any] | None = None, *, name: str | None = None):
    """``obj``'s points in ``transform.target_frame``, keeping the class of
    ``obj`` when it has ``in_frame`` (ImProcess's ``PointsResult``), else as
    :class:`~.values.Points`. The frame tag of ``obj`` must be the one the
    transform reads."""
    from imswitch.imcommon.model.smartpipeline.values import Points

    coordinates = points_of(obj)
    if coordinates is None:
        raise CoordinateError(f"transform {transform.id!r}: no coordinates in {type(obj).__name__}")
    have = frame_of(obj)
    target = transform.target_frame
    if writes_any_frame(transform):   # 1:1: into the frame the consumer takes, else where the points are
        target = str((context or {}).get("target_frame") or have)
    if not reads_any_frame(transform) and have != transform.source_frame:
        raise CoordinateError(
            f"transform {transform.id!r} reads {transform.source_frame!r}, but the points are in {have!r}"
        )
    moved = np.asarray(transform.apply(coordinates, dict(context or {})), dtype=np.float64)
    if moved.shape != coordinates.shape:
        raise CoordinateError(f"transform {transform.id!r} returned shape {moved.shape} for {coordinates.shape}")
    in_frame = getattr(obj, "in_frame", None)
    if callable(in_frame):
        return in_frame(target, moved, name=name)
    return Points(moved, frame=target, frame_index=getattr(obj, "frame_index", None),
                  name=name or getattr(obj, "name", "points"))


def inverse_quality(transform) -> dict:
    """``{"kind": "exact" | "numerical" | "none", ...}`` for any pipeline
    transform: whether it can be used the other way round, and how well
    (``worst_round_trip`` for a numerical one; ``reason`` when it cannot)."""
    method = getattr(transform, "inverse_quality", None)
    if callable(method):
        return dict(method())
    if callable(getattr(transform, "inverse", None)):
        return {"kind": "exact"}
    return {"kind": "none", "reason": f"a {type(transform).__name__} has no inverse"}


def frames_text(transform) -> str:
    """``"detector:Camera ⇄ scanner:galvo"``: the two frames a calibration
    connects, in either direction."""
    return f"{transform.source_frame} ⇄ {transform.target_frame}"


def _known_frame(frame) -> str | None:
    text = str(frame or "").strip()
    if not text or text in (ANY_FRAME, "unknown"):
        return None
    try:
        return str(FrameTag.parse(text))
    except CoordinateError:
        return text


@dataclass(frozen=True)
class Orientation:
    """What :func:`oriented` decided for one step: ``transform`` to apply
    (the stored one, or its inverse when ``inverted``), or -- when no
    direction fits -- ``error`` (why), ``side`` (``"source"``: the points'
    frame is neither end of the calibration; ``"target"``: the frame the
    next step takes is not where it would write) and ``writes`` (the frame
    it would have written)."""

    stored: Any
    transform: Any = None
    inverted: bool = False
    error: str = ""
    side: str = ""
    writes: str = ""

    @property
    def ok(self) -> bool:
        return self.transform is not None

    @property
    def direction(self) -> str:
        applied = self.transform if self.transform is not None else self.stored
        return f"{applied.source_frame} → {applied.target_frame}"

    def note(self, step: str | None = None) -> str:
        """``"'tf' uses 'cam_to_scan' inverted (scanner:galvo → detector:Camera)"``
        (plus the inverse's quality when it is fitted); "" when not inverted."""
        if not self.inverted:
            return ""
        who = f"{step!r} uses " if step else "uses "
        text = f"{who}{str(self.stored.id)!r} inverted ({self.direction})"
        quality = inverse_quality(self.stored)
        if quality.get("kind") == "numerical":
            from imswitch.imcommon.algorithms.transforms import inverse_quality_text

            text += "; numerical inverse, " + inverse_quality_text(quality).split(", ", 1)[1]
        return text


def oriented(transform, have=None, want=None) -> Orientation:
    """The one decision of which way a step uses ``transform``.

    ``have`` is the frame the step's points are in, ``want`` the frame the
    step after it takes (either may be unknown: ``None``, ``""``,
    ``"unknown"``). As stored when its source frame fits ``have`` and its
    target frame fits ``want`` (``any`` fits everything) -- also when both
    directions would fit (a source frame equal to the target frame, or
    nothing known): today's behaviour. Else inverted when its *target*
    frame fits ``have`` and its source frame fits ``want`` and it can be
    inverted. Else an error naming the frames the calibration connects and
    the ones the step needs. Validation, preflight, the designer and the
    engine all ask this function, so they cannot disagree.
    """
    have, want = _known_frame(have), _known_frame(want)
    source, target = str(transform.source_frame), str(transform.target_frame)
    tid = str(getattr(transform, "id", "?"))

    def fits(frame, need):
        return need is None or frame in (need, ANY_FRAME)

    if fits(source, have) and fits(target, want):
        return Orientation(transform, transform)
    reversible = ANY_FRAME not in (source, target) and source != target and (have is not None or want is not None)
    needs = f"{have or '?'} → {want or '?'}"
    connects = f"{tid!r} connects {source!r} ⇄ {target!r}, the step needs {needs}"
    if reversible and fits(target, have) and fits(source, want):
        reason = ""
        if not callable(getattr(transform, "inverse", None)):
            reason = f"a {type(transform).__name__} cannot be inverted"
        else:
            try:
                return Orientation(transform, transform.inverse(), inverted=True)
            except (CoordinateError, ValueError, ArithmeticError, np.linalg.LinAlgError) as exc:
                reason = str(exc)
        return Orientation(transform, error=f"{connects}, which is its inverse, but it cannot be used inverted: "
                                            f"{reason}", side="source", writes=source)
    in_target = have is not None and have == target
    side = "source" if have is not None and not fits(source, have) and not in_target else "target"
    return Orientation(transform, error=connects, side=side, writes=source if in_target else target)


__all__ = [
    "Orientation",
    "frames_text",
    "inverse_quality",
    "oriented",
    "POLYNOMIAL3_COEFFICIENTS",
    "CoordinateTransform",
    "ANY_FRAME",
    "Identity",
    "OneToOne",
    "reads_any_frame",
    "writes_any_frame",
    "Polynomial3",
    "ScaleFlip",
    "ScanGeometry",
    "SpatialTransformRef",
    "polynomial3_apply",
    "TransformRegistry",
    "apply_transform",
    "transform_from_dict",
]


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
