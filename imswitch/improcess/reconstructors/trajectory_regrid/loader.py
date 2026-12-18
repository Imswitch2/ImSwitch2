"""Reading a recorded trajectory's per-window measurements.

A point detector that recorded a trajectory with *record measurements* on
stores, beside the gridded image, ``measurement:reduction`` (the JSON
provenance: grid, measurement rule, optionally ``active_windows``), the
arrays ``measurement_seconds`` (per window) and ``measurement_centre_um``
(windows x devices, the commanded centre), and the stream ``measurements``
(one row per recorded frame, one value per window; counts, or mean volts).
They sit in the detector's group next to the image, in HDF5 and in Zarr.
Everything else the recorder wrote is left alone.
"""

from __future__ import annotations

import json
import posixpath
from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

from imswitch.improcess.analysis.trajectory_regrid import (
    COUNTS, MEAN, RegridError, RegridGrid,
)

REDUCTION_ATTR = "measurement:reduction"
UNIT_ATTR = "measurement:unit"
NOT_RECORDED = (
    "This trajectory was recorded without its per-window measurements, so there is "
    "nothing to re-grid: switch on 'Record measurements' in the trajectory settings and "
    "scan again.")


class TrajectoryRegridError(RegridError):
    """The input cannot be re-gridded; the message says why and what to do."""


@dataclass
class TrajectoryRecording:
    """What a re-grid needs from a recording."""

    values: np.ndarray                  # (frames, windows)
    seconds: np.ndarray                 # (windows,)
    centres_um: np.ndarray              # (windows, devices)
    grid: RegridGrid
    measurement: str                    # 'counts' or 'mean'
    active: Optional[list]              # [[first, stop), ...] or None
    reduction: dict = field(default_factory=dict)
    unit: str = ""

    @property
    def frames(self) -> int:
        return int(self.values.shape[0])

    def frame_values(self, frame: int) -> np.ndarray:
        """One recorded frame's values (``frame`` >= 0), or ``-1``: the mean
        over the frames that arrived."""
        if frame < 0:
            arrived = self.values[np.isfinite(self.values).any(axis=1)]
            if not len(arrived):
                raise TrajectoryRegridError(
                    "None of the recorded frames has its measurements (they did not arrive).")
            with np.errstate(invalid="ignore"):
                return np.nanmean(arrived, axis=0)
        if frame >= self.frames:
            raise TrajectoryRegridError(
                f"Frame {frame} was asked for, but the recording has {self.frames} "
                f"frame{'s' if self.frames != 1 else ''} (0 to {self.frames - 1}).")
        row = self.values[frame]
        if not np.isfinite(row).any():
            raise TrajectoryRegridError(
                f"The measurements of frame {frame} did not arrive.")
        return row


def _json(value: Any) -> Any:
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def measurement_rule(reduction: dict) -> str:
    """'counts' or 'mean' from the recording's provenance (its unit)."""
    unit = str(reduction.get("unit", ""))
    if unit == "counts/s":
        return COUNTS
    if unit == "V":
        return MEAN
    raise TrajectoryRegridError(
        f"The recording's measurement unit {unit!r} is neither counts/s nor V, so how its "
        "windows are weighted is unknown.")


def _group_of(data_obj):
    """The detector's group, next to the image, and a closer for it."""
    from imswitch.improcess.model.image_sources import is_structured_detector_group, is_zarr_group

    file, opened = getattr(data_obj, "_file", None), None
    try:
        usable = file is not None and (bool(file) if hasattr(file, "id") else True)
    except Exception:
        usable = False
    if not usable:
        path = getattr(data_obj, "dataPath", None)
        if not path:
            raise TrajectoryRegridError("The recording's file cannot be reached.")
        from imswitch.improcess.model.DataObj import DataObj
        file, _ = DataObj._open(path, data_obj.datasetName)
        opened = file
    node = file[data_obj.datasetName]
    if is_zarr_group(node) or is_structured_detector_group(node):
        group = node
    else:
        parent = posixpath.dirname(str(getattr(node, "path", None) or node.name).strip("/"))
        group = file[parent] if parent else file
    return group, opened


def read_trajectory_recording(data_obj) -> TrajectoryRecording:
    """The per-window measurements of ``data_obj``, or
    :class:`TrajectoryRegridError` saying what is missing."""
    attrs = dict(data_obj.attrs or {})
    reduction = _json(attrs.get(REDUCTION_ATTR))
    if not isinstance(reduction, dict) or "grid" not in reduction:
        raise TrajectoryRegridError(
            "This is not a gridded trajectory: the recording has no "
            f"'{REDUCTION_ATTR}' (it came from a different scan).")
    group, opened = _group_of(data_obj)
    try:
        names = set(group.keys())
        missing = [name for name in ("measurements", "measurement_seconds",
                                     "measurement_centre_um") if name not in names]
        if missing:
            raise TrajectoryRegridError(NOT_RECORDED)
        values = np.asarray(group["measurements"][...], dtype=float)
        seconds = np.asarray(group["measurement_seconds"][...], dtype=float)
        centres = np.asarray(group["measurement_centre_um"][...], dtype=float)
    finally:
        if opened is not None and hasattr(opened, "close"):
            opened.close()
    if values.ndim == 1:
        values = values[None, :]
    if values.shape[0] == 0:
        raise TrajectoryRegridError(
            "The recording holds no frame yet (its measurement stream is empty).")
    if values.ndim != 2 or values.shape[1] != len(seconds) or centres.shape != (len(seconds), 2):
        raise TrajectoryRegridError(
            f"The stored measurements do not agree: {values.shape} values, "
            f"{len(seconds)} window times, {centres.shape} centres.")
    grid = RegridGrid.from_dict(reduction["grid"])
    active = reduction.get("active_windows")
    if active is not None:
        active = [[int(a), int(b)] for a, b in active]
    return TrajectoryRecording(values, seconds, centres, grid, measurement_rule(reduction),
                               active, reduction, str(attrs.get(UNIT_ATTR, reduction.get("unit", ""))))
