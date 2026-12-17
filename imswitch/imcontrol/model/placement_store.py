"""Which calibration places each detector of a setup, and the placements.

The placement configuration of a setup is one small file in the user folder,
``<ImSwitchConfig>/calibrations/placement/<setup>.json``, next to the
calibration records it names (``calibrations/transforms/<id>.json``)::

    {"format": "imswitch.placement/1",
     "reference": "APD",
     "scannerAxes": ["ScanX", "ScanY"],
     "calibrations": {"Camera": "cam_to_scan"}}

* ``reference`` -- the detector whose native frame is the sample frame
  (:mod:`imswitch.imcommon.algorithms.transforms.placement`);
* ``scannerAxes`` -- the two scan devices of the scanner frame, as
  ``(Y device, X device)``: the sample's (y, x). Empty means automatic: the
  devices a scan of the reference moves, ordered by the physical axis each
  positioner declares (``PositionerInfo.axes``); when that does not say
  which is Y and which X, nothing scanner-related is placed until they are
  named;
* ``calibrations`` -- detector -> calibration id connecting it to the
  reference.

It lives here and not in the setup file because the setup file's hash is the
rig's identity in every recording (:func:`replay.computeSetupHash`): choosing
another calibration must not make the same rig look new.

:class:`PlacementResolver` turns the configuration, the saved records and a
frame's grid into a :class:`~imswitch.imcommon.algorithms.transforms.placement.Placement`.
It is Qt-free; the live view, recordings and the scripting API ask it.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np

from imswitch.imcommon.algorithms.transforms.placement import (
    Orientation,
    Placement,
    PlacementError,
    ScanGrid,
    place_detector,
)

FORMAT = "imswitch.placement/1"
PLACEMENT_DIRNAME = "placement"

__all__ = ["DetectorFacts", "FORMAT", "PLACEMENT_DIRNAME", "PlacementConfig", "PlacementConfigError", "PlacementResolver",
           "config_path", "load_config", "save_config"]


class PlacementConfigError(ValueError):
    """The placement file exists but cannot be read; the message names it."""


@dataclass
class PlacementConfig:
    reference: str = ""
    scanner_axes: tuple = ()
    calibrations: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"format": FORMAT, "reference": self.reference, "scannerAxes": list(self.scanner_axes),
                "calibrations": dict(sorted(self.calibrations.items()))}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PlacementConfig":
        if not isinstance(data, Mapping):
            raise PlacementConfigError("a placement file holds one JSON object")
        fmt = data.get("format", FORMAT)
        if fmt != FORMAT:
            raise PlacementConfigError(f"unknown placement format {fmt!r} (this version reads {FORMAT!r})")
        axes = tuple(str(a) for a in (data.get("scannerAxes") or ()))
        if axes and len(axes) != 2:
            raise PlacementConfigError(f"scannerAxes names two devices, got {list(axes)}")
        calibrations = data.get("calibrations") or {}
        if not isinstance(calibrations, Mapping):
            raise PlacementConfigError("calibrations maps detector names to calibration ids")
        return cls(reference=str(data.get("reference") or ""), scanner_axes=axes,
                   calibrations={str(k): str(v) for k, v in calibrations.items() if str(v)})


def _calibrations_root(folder=None) -> Path:
    from imswitch.imcontrol.model.transform_store import calibrations_root
    return calibrations_root(folder)


def _setup_key(setup_name) -> Path:
    """The setup file's name as the options hold it (relative to the setup
    folder, '/' separators) without its suffix, so ``rigA/setup.json`` and
    ``rigB/setup.json`` differ. An absolute path is keyed by its parent
    folder's name and stem. Never climbs out of the placement folder."""
    path = Path(str(setup_name or "setup").replace("\\", "/"))
    if path.is_absolute():
        path = Path(path.parent.name) / path.name
    parts = [p for p in path.with_suffix("").parts if p not in ("", ".", "..") and p != path.anchor]
    return Path(*parts) if parts else Path("setup")


def config_path(setup_name: str, folder=None) -> Path:
    """``calibrations/placement/<setup name>.json``: one per setup file, so two
    setups on one computer keep their own, even with the same file name in
    different subfolders (``rigA/setup.json`` -> ``placement/rigA/setup.json``)."""
    key = _setup_key(setup_name)
    return _calibrations_root(folder) / PLACEMENT_DIRNAME / key.parent / f"{key.name}.json"


def load_config(setup_name: str, folder=None) -> PlacementConfig:
    """The setup's configuration; an empty one when it has none yet."""
    path = config_path(setup_name, folder)
    if not path.exists():
        return PlacementConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PlacementConfigError(f"{path}: {error}") from error
    try:
        return PlacementConfig.from_dict(data)
    except PlacementConfigError as error:
        raise PlacementConfigError(f"{path}: {error}") from error


def save_config(config: PlacementConfig, setup_name: str, folder=None) -> Path:
    """Write atomically: a crash leaves the old file or the new one."""
    path = config_path(setup_name, folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(config.to_dict(), file, indent=2)
            file.write("\n")
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return path


@dataclass(frozen=True)
class DetectorFacts:
    """What the resolver needs to know of a detector, from its manager:
    whether it builds its image from a scan, its unbinned pixel size
    ``(y, x)`` in µm, and its full chip ``(rows, cols)``."""

    scan_driven: bool = False
    pixel_size_um: Optional[tuple] = None
    full_shape: Optional[tuple] = None


class _NativeGrid:
    """A grid that is the native frame itself (identity)."""

    def __init__(self, native_units: str):
        self.native_units = native_units

    def pixel_to_native(self, *, displayed: bool = False) -> np.ndarray:
        return np.eye(3)


class PlacementResolver:
    """Placements of a setup's detectors from its configuration.

    ``load_record(id)`` gives a saved calibration record (default: the
    calibrations store); records are loaded once and kept until
    :meth:`reload`. ``facts`` maps detector names to :class:`DetectorFacts`.
    """

    def __init__(self, config: PlacementConfig, facts: Mapping[str, DetectorFacts],
                 load_record: Optional[Callable[[str], Any]] = None,
                 physical_axes: Optional[Mapping[str, str]] = None):
        self.config = config
        self.facts = dict(facts)
        #: Scan device -> the physical axis it moves ("X", "Y", "Z"), from the setup.
        self.physical_axes = {str(k): str(v).upper() for k, v in (physical_axes or {}).items()}
        self._auto_axes: Optional[tuple] = None
        if load_record is None:
            from imswitch.imcontrol.model.transform_store import load_record as store_load

            load_record = store_load
        self._load_record = load_record
        self._records: dict = {}

    def reload(self, config: Optional[PlacementConfig] = None) -> None:
        if config is not None:
            self.config = config
        self._records.clear()
        self._auto_axes = None

    @property
    def reference(self) -> str:
        return self.config.reference

    def _record(self, calibration_id: str):
        if calibration_id not in self._records:
            try:
                self._records[calibration_id] = self._load_record(calibration_id)
            except (OSError, ValueError, KeyError) as error:
                raise PlacementError(f"calibration {calibration_id!r} cannot be read: {error}") from error
        return self._records[calibration_id]

    def scanner_axes(self, devices: Sequence[str] = ()) -> Optional[tuple]:
        """The setup's scanner frame, ``(Y device, X device)``: the
        configured one, else the one found from a scan of ``devices`` by
        their physical axes (kept for the session), else ``None``. One frame
        for every detector of the setup, never one per frame."""
        if self.config.scanner_axes:
            return tuple(self.config.scanner_axes)
        if self._auto_axes is None and len(devices) == 2:
            letters = {self.physical_axes.get(str(d), "?"): str(d) for d in devices}
            if set(letters) == {"Y", "X"}:
                self._auto_axes = (letters["Y"], letters["X"])
        return self._auto_axes

    def _required_scanner_axes(self, devices: Sequence[str]) -> tuple:
        axes = self.scanner_axes(devices)
        if axes is None:
            named = ", ".join(f"{d} ({self.physical_axes.get(str(d), '?')})" for d in devices) or "no scan yet"
            raise PlacementError(f"which scan device is Y and which is X is not known ({named}): name the "
                                 "scanner axes in the placement window")
        return axes

    def scan_grid(self, geometry: Mapping[str, Any], raw_shape=(0, 0),
                  orientation: Optional[Orientation] = None) -> ScanGrid:
        """A point-scan frame's grid in this setup's scanner frame."""
        axes = [str(a.get("device")) for a in (geometry or {}).get("axes") or ()]
        return ScanGrid.from_geometry(geometry, self._required_scanner_axes(axes), raw_shape, orientation)

    def reference_to_sample(self) -> np.ndarray:
        """The reference's native frame -> sample µm: the scanner's µm as
        they are; a camera's chip pixels times its unbinned pixel size."""
        reference = self.config.reference
        if not reference:
            raise PlacementError("no reference detector is chosen for this setup")
        facts = self.facts.get(reference)
        if facts is None:
            raise PlacementError(f"the reference detector {reference!r} is not in this setup")
        if facts.scan_driven:
            return np.eye(3)
        if not facts.pixel_size_um:
            raise PlacementError(f"the reference camera {reference!r} has no pixel size")
        y, x = (float(v) for v in tuple(facts.pixel_size_um)[-2:])
        return np.diag([y, x, 1.0])

    def place(self, detector: str, grid, *, displayed: bool = False) -> Placement:
        """``detector``'s placement for a frame on ``grid``."""
        facts = self.facts.get(detector, DetectorFacts())
        calibration_id = self.config.calibrations.get(detector)
        record = None if not calibration_id or detector == self.reference else self._record(calibration_id)
        return place_detector(
            detector, grid, reference=self.reference, reference_to_sample=self.reference_to_sample(),
            calibration=record, calibration_id=calibration_id, native_axes=self.scanner_axes(),
            native_pixel_size_um=facts.pixel_size_um, displayed=displayed,
            scan_detectors=[name for name, f in self.facts.items() if f.scan_driven],
            full_shapes={name: f.full_shape for name, f in self.facts.items() if f.full_shape},
        )

    def calibration_part(self, detector: str) -> Placement:
        """``detector``'s placement without a grid: its native frame (chip
        pixels; scanner µm in :meth:`scanner_axes` order) -> sample µm. What a
        recording stores for a point detector, whose grid is the recorded
        scan; it needs no frame shown."""
        facts = self.facts.get(detector, DetectorFacts())
        return self.place(detector, _NativeGrid("um" if facts.scan_driven else "px"))

    def relative(self, detector: Placement, reference: Placement) -> Optional[np.ndarray]:
        """3x3: ``detector``'s pixels -> ``reference``'s pixels, for showing
        one over the other in the reference's own world; ``None`` when either
        has no matrix (a polynomial calibration)."""
        a, b = detector.matrix(), reference.matrix()
        if a is None or b is None:
            return None
        return np.linalg.inv(b) @ a
