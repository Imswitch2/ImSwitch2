"""Points -> points: those that fall on the cell a scan image shows.

The gate of an event-triggered experiment that should only act on events in
a cell: the cell is segmented, once, from an overview recording of the scan
detector (a confocal image of the cell, recorded as HDF5 or Zarr by the
Recording panel, which carries its scan geometry), and the points -- in the
scan's micrometres, after the camera -> scan transform -- are kept where
they fall on it. Points columns map to scan axes as ``run-scan``'s do
(``axes``, default ``["Y", "X"]``).

The segmentation is made for a cell imaged as structure (filaments, not a
filled cytoplasm): the image is smoothed over ``smooth_um`` so the
structure merges into an area, thresholded (a fraction of its range, or
Otsu), holes filled, regions below ``min_area_um2`` dropped, and the rest
grown by ``dilate_um``. Isolated beads, small and far from the cell, fall
below the area. ``keep: outside`` inverts the gate.

No points in gives no points out. Without a recording the points are all
dropped (``missing: drop``) or all kept (``missing: keep``) -- and the
result says which.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

import numpy as np
from qtpy import QtWidgets

from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.model.points_result import UNKNOWN_FRAME, PointsResult
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.processors.base import Processor

_cache: dict = {}
_cacheLock = threading.Lock()
#: Reads a scan recording: ``reader(path, detector) -> (image, geometry,
#: detector)``, the geometry as ``{"axes": [...]}`` (fast axis first). Set by
#: ImControl, which owns the recording format and the scan geometry
#: (``imcontrol.model.smartpipeline``): ImProcess does not import ImControl.
_recording_reader = None


def set_recording_reader(reader) -> None:
    """Name the function that reads a scan recording (ImControl's)."""
    global _recording_reader
    _recording_reader = reader


def cell_mask(image: np.ndarray, step_um: float, *, smooth_um: float = 1.0,
              threshold: str = "fraction", fraction: float = 0.15, min_area_um2: float = 20.0,
              dilate_um: float = 0.5, fill_holes: bool = True) -> np.ndarray:
    """The cell area of a scan image of square pixels of ``step_um``: smoothed,
    thresholded (``fraction`` of the smoothed range up to its 99.5th
    percentile, or ``otsu``), holes
    filled, small regions dropped, grown by ``dilate_um``."""
    from scipy import ndimage

    image = np.nan_to_num(np.asarray(image, dtype=np.float64))
    step = float(step_um)
    if step <= 0:
        raise ValueError("the scan's step must be positive")
    smooth = ndimage.gaussian_filter(image, max(smooth_um / step, 0.0)) if smooth_um > 0 else image
    if threshold == "otsu":
        from imswitch.imcommon.algorithms.segmentation import otsu_threshold
        level = otsu_threshold(smooth)
    elif threshold == "fraction":
        # Of the range up to the 99.5th percentile: a few bright beads do
        # not set the scale.
        low, high = (float(v) for v in np.percentile(smooth, (1.0, 99.5)))
        level = low + float(fraction) * (high - low)
    else:
        raise ValueError(f"threshold is otsu or fraction, not {threshold!r}")
    mask = smooth > level
    if fill_holes:
        mask = ndimage.binary_fill_holes(mask)
    labels, count = ndimage.label(mask)
    if count:
        areas = ndimage.sum(np.ones_like(image), labels, index=np.arange(1, count + 1)) * step * step
        keep = np.flatnonzero(areas >= float(min_area_um2)) + 1
        mask = np.isin(labels, keep)
    if dilate_um > 0 and mask.any():
        radius = int(round(dilate_um / step))
        if radius > 0:
            yy, xx = np.mgrid[-radius:radius + 1, -radius:radius + 1]
            mask = ndimage.binary_dilation(mask, structure=(xx * xx + yy * yy) <= radius * radius)
    return mask


def _recording_mask(path: str, detector: str, params: dict):
    """(mask, geometry) of a recording, segmented once per file and setting."""
    if _recording_reader is None:
        raise RuntimeError('in-mask: no recording reader -- the step reads scan recordings '
                           'through ImControl (imswitch.imcontrol.model.smartpipeline)')
    file = Path(path).expanduser()
    stamp = file.stat().st_mtime_ns if file.exists() else None
    keys = ("smooth_um", "threshold", "fraction", "min_area_um2", "dilate_um")
    key = (str(file.resolve()) if file.exists() else str(file), stamp, detector,
           tuple(params.get(k) for k in keys))
    with _cacheLock:
        hit = _cache.get(key)
    if hit is not None:
        return hit
    image, geometry, detector = _recording_reader(file, detector or None)
    fast, slow = geometry["axes"][0], geometry["axes"][1]
    image = np.asarray(image)
    if image.shape != (int(slow["count"]), int(fast["count"])):
        image = image.T if image.T.shape == (int(slow["count"]), int(fast["count"])) else image
    mask = cell_mask(image, abs(float(fast["step_um"])),
                     smooth_um=float(params.get("smooth_um", 1.0)),
                     threshold=str(params.get("threshold", "fraction")),
                     fraction=float(params.get("fraction", 0.15)),
                     min_area_um2=float(params.get("min_area_um2", 20.0)),
                     dilate_um=float(params.get("dilate_um", 0.5)))
    value = (mask, geometry, detector)
    with _cacheLock:
        _cache.clear()                      # one recording at a time
        _cache[key] = value
    return value


def inside(mask: np.ndarray, geometry: dict, positions: dict) -> np.ndarray:
    """Whether points at ``positions`` (scan device -> µm arrays) fall on
    ``mask``, placed by the scan ``geometry`` (fast axis first)."""
    fast, slow = geometry["axes"][0], geometry["axes"][1]
    missing = [a["device"] for a in (fast, slow) if a["device"] not in positions]
    if missing:
        raise ValueError(f"the points have no {', '.join(missing)} coordinate "
                         f"(axes: {sorted(positions)})")
    col = np.rint((np.asarray(positions[fast["device"]], float) - float(fast["first_um"]))
                  / float(fast["step_um"])).astype(int)
    row = np.rint((np.asarray(positions[slow["device"]], float) - float(slow["first_um"]))
                  / float(slow["step_um"])).astype(int)
    ok = (row >= 0) & (row < mask.shape[0]) & (col >= 0) & (col < mask.shape[1])
    out = np.zeros(row.shape, dtype=bool)
    out[ok] = mask[row[ok], col[ok]]
    return out


class InMaskProcessor(Processor):
    """Keep the points on the cell a scan recording shows."""

    name = "Points in cell mask"
    id = "in-mask"
    category = "Spots and points"
    kinds = ("points",)
    output_kind = "points"

    @classmethod
    def default_params(cls) -> dict:
        return {"recording": "", "detector": "", "axes": ["Y", "X"], "smooth_um": 1.0,
                "threshold": "fraction", "fraction": 0.15, "min_area_um2": 20.0, "dilate_um": 0.5,
                "keep": "inside", "missing": "drop"}

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField("recording", "text", "", label="Overview recording",
                       help="An HDF5 or Zarr recording of the scan detector showing the cell "
                            "(a confocal overview); its scan geometry places the mask"),
            ParamField("detector", "text", "", label="Detector",
                       help="The recording's detector (empty: its scan detector)"),
            ParamField("axes", "json", ["Y", "X"], label="Axes",
                       help="The scan axis of each column of the points, as run-scan's axes "
                            "(after a camera -> scan transform: Y, X)"),
            ParamField("smooth_um", "float", 1.0, label="Smooth (µm)", decimals=2,
                       help="Gaussian smoothing before the threshold, so filaments merge into "
                            "the cell's area"),
            ParamField("threshold", "select", "fraction", label="Threshold",
                       options=("fraction", "otsu"),
                       help="a fraction of the smoothed image's range, or otsu (tighter: "
                            "where the structure is dense)"),
            ParamField("fraction", "float", 0.15, label="Fraction", decimals=2,
                       help="threshold: fraction -- the level between the 1st and the 99.5th "
                            "percentile of the smoothed image"),
            ParamField("min_area_um2", "float", 20.0, label="Min. area (µm²)", decimals=1,
                       help="Regions smaller than this are not the cell (beads, debris)"),
            ParamField("dilate_um", "float", 0.5, label="Grow (µm)", decimals=2,
                       help="Grow the mask by this much"),
            ParamField("keep", "select", "inside", label="Keep", options=("inside", "outside"),
                       help="Keep the points on the cell, or those off it"),
            ParamField("missing", "select", "drop", label="Without a recording",
                       options=("drop", "keep"),
                       help="No overview recording: drop every point (act on nothing) or keep "
                            "them all (act on every event)"),
        )

    @property
    def applies_to(self) -> Callable[[ProcessingResult], bool]:
        return lambda result: True

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        from imswitch.improcess.processors.psf_resolution._params import build_form

        spec = self.param_spec()
        widget = build_form(parent, [f for f in spec if f.type not in ("text", "json")])
        edits = {}
        form = QtWidgets.QFormLayout()
        for f in (f for f in spec if f.type in ("text", "json")):
            text = ", ".join(f.default) if f.type == "json" else str(f.default)
            edit = QtWidgets.QLineEdit(text)
            edit.setToolTip(f.help)
            form.addRow(f.label + ":", edit)
            edits[f.key] = (edit, f.type)
        widget.layout().insertLayout(0, form)
        values = widget.get_values

        def get_values():
            out = dict(values())
            for key, (edit, kind) in edits.items():
                text = edit.text().strip()
                out[key] = ([part.strip() for part in text.split(",") if part.strip()]
                            if kind == "json" else text)
            return out

        widget.get_values = get_values
        return widget

    def apply(self, result: ProcessingResult, params: dict) -> ProcessingResult:
        coordinates = np.asarray(getattr(result, "coordinates", result.data), dtype=np.float64)
        if coordinates.ndim != 2:
            raise ValueError(f"In mask needs (N, D) points, got shape {coordinates.shape}")
        properties = {str(k): np.asarray(v) for k, v in
                      (getattr(result, "properties", None) or {}).items()}
        metadata = {k: v for k, v in (getattr(result, "metadata", None) or {}).items()
                    if k not in ("frame", "frame_index")}
        recording = str(params.get("recording") or "").strip()
        keep_outside = str(params.get("keep", "inside")) == "outside"
        if not recording:
            keepAll = str(params.get("missing", "drop")) == "keep"
            rows = np.ones(coordinates.shape[0], bool) if keepAll else np.zeros(
                coordinates.shape[0], bool)
            metadata["in_mask"] = ("no overview recording: every point kept" if keepAll
                                   else "no overview recording: no point kept")
        else:
            mask, geometry, detector = _recording_mask(recording, str(params.get("detector") or ""),
                                                       params)
            axes = [str(a) for a in (params.get("axes") or ["Y", "X"])]
            if coordinates.shape[0] and coordinates.shape[1] < len(axes):
                raise ValueError(f"In mask: {len(axes)} axes {axes} for points of "
                                 f"{coordinates.shape[1]} columns")
            positions = {axis: coordinates[:, i] for i, axis in enumerate(axes)}
            hit = inside(mask, geometry, positions) if coordinates.shape[0] else np.zeros(0, bool)
            rows = ~hit if keep_outside else hit
            step = abs(float(geometry["axes"][0]["step_um"]))
            metadata["in_mask"] = (f"{int(rows.sum())} of {coordinates.shape[0]} points "
                                   f"{'off' if keep_outside else 'on'} the cell of "
                                   f"{Path(recording).name} ({detector}, "
                                   f"{mask.sum() * step * step:.0f} µm²)")
        kept = np.flatnonzero(rows)
        return PointsResult(
            f"{result.name} (in mask)",
            coordinates[kept] if coordinates.shape[0] else coordinates,
            frame=str(getattr(result, "frame", None) or UNKNOWN_FRAME),
            frame_index=getattr(result, "frame_index", None),
            axis_names=list(getattr(result, "axis_names", None) or []) or None,
            properties={k: v[kept] for k, v in properties.items()},
            coordinate_scale=list(getattr(result, "coordinate_scale", None) or []) or None,
            scale_unit=getattr(result, "scale_unit", "px"),
            metadata=metadata,
        )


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
