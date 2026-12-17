"""Where every detector's live pixels are in the sample, kept current.

The service holds the setup's placement configuration
(:mod:`imswitch.imcontrol.model.placement_store`) and works out each
detector's placement (:mod:`imswitch.imcommon.algorithms.transforms.placement`)
for the frame it shows now:

* a camera from its manager's ROI (``frameStart``), binning and display
  transform, and the shape of the frame it delivered (not the manager's
  ``shape``, which is unbinned);
* a point detector from the scan geometry of the frame shown
  (``sigScanGeometryShown``'s :class:`~imswitch.imcontrol.model.scan_frame.DisplayedScanGeometry`).
  A scan panel that publishes no geometry gives no placement, and says so.

It learns of changes from the image controller (:meth:`frameShown`, once per
new shape or geometry) and from the shared attributes (a camera's ROI,
binning or pixel size). Every change is published as shared attributes under
``Placement:<detector>:*`` -- so every recording, which carries the shared
attributes, says where each detector's pixels were -- and announced by
``sigPlacementsChanged``.

What a recording can trust: ``native_to_sample`` (3x3, the detector's native
frame -> sample µm; the calibration part, needing no frame) and
``sample_axes`` for every detector; ``pixel_to_sample`` (3x3, the pixels *as
delivered* -- raw orientation, as saved -- to sample µm) only for cameras,
whose ROI and binning are set before a recording starts. A point detector's
``pixel_to_sample`` is left empty: the recording's own scan geometry
(``ScanStage:*``) is its grid, while the live frame may be of the scan before
the one recorded.

Qt-free apart from the signal; the controller layer owns it on the
communication channel (``commChannel.placement``).
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Tuple

import numpy as np

from imswitch.imcommon.algorithms.transforms.placement import (
    CameraGrid,
    Orientation,
    Placement,
    PlacementError,
)
from imswitch.imcommon.framework import Signal, SignalInterface
from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.controller.display_transform import display_transform_from_properties
from imswitch.imcontrol.model.placement_store import (
    DetectorFacts,
    PlacementConfig,
    PlacementConfigError,
    PlacementResolver,
    load_config,
    save_config,
)

#: The shared-attribute category of placements: ``(PLACEMENT_CATEGORY, detector, key)``.
PLACEMENT_CATEGORY = "Placement"

__all__ = ["PLACEMENT_CATEGORY", "PlacementService"]


def _orientation_of(setupInfo, detector: str) -> Orientation:
    info = (getattr(setupInfo, "detectors", None) or {}).get(detector)
    transform = display_transform_from_properties(None if info is None else info.managerProperties)
    return Orientation(transform.rotation, transform.flip_x, transform.flip_y)


def _physical_axes_of(setupInfo) -> Dict[str, str]:
    """Scan device -> the one physical axis its positioner declares."""
    out = {}
    for name, info in (getattr(setupInfo, "positioners", None) or {}).items():
        axes = [str(a).upper() for a in (getattr(info, "axes", None) or ())]
        if len(axes) == 1 and axes[0] in ("X", "Y", "Z"):
            out[str(name)] = axes[0]
    return out


def _swept_of(setupInfo, devices) -> Dict[str, bool]:
    """Scan device -> whether the scan designer sweeps it when it is the fast
    axis (``smoothScan``, else the designer's name rule), for ``devices``."""
    from imswitch.imcontrol.model.signaldesigners.GalvoScanDesigner import is_smooth_scan_axis

    positioners = getattr(setupInfo, "positioners", None) or {}
    out = {}
    for device in devices or ():
        info = positioners.get(device)
        out[str(device)] = bool(is_smooth_scan_axis(device, getattr(info, "managerProperties", None)))
    return out


def _facts_of(manager) -> DetectorFacts:
    scan = bool(getattr(manager, "isScanDriven", False))
    size = None
    full = None
    try:
        values = [float(v) for v in getattr(manager, "pixelSizeUm", None) or ()]
        if len(values) >= 2 and all(v > 0 for v in values[-2:]):
            size = tuple(values[-2:])
    except (TypeError, ValueError):
        size = None
    try:
        width, height = (int(v) for v in tuple(getattr(manager, "fullShape", None) or ())[:2])
        full = (height, width)
    except (TypeError, ValueError):
        full = None
    return DetectorFacts(scan_driven=scan, pixel_size_um=None if scan else size, full_shape=None if scan else full)


class PlacementService(SignalInterface):
    """Placements of a running setup's detectors."""

    #: Emitted after any detector's placement or the configuration changed.
    sigPlacementsChanged = Signal()

    def __init__(self, setupInfo, detectorsManager, setupName: str, sharedAttrs=None, *, folder=None,
                 load_record=None):
        super().__init__()
        self.__logger = initLogger(self)
        self._setupInfo = setupInfo
        self._detectors = detectorsManager
        self._setupName = str(setupName or "setup")
        self._folder = folder
        self._sharedAttrs = sharedAttrs
        self._shown: Dict[str, Tuple[tuple, Any]] = {}   # detector -> (raw shape, DisplayedScanGeometry or None)
        self._placements: Dict[str, Placement] = {}
        self._errors: Dict[str, str] = {}
        self.configError: Optional[str] = None
        config = self._readConfig()
        self._resolver = PlacementResolver(config, self._facts(), load_record, _physical_axes_of(setupInfo))
        if sharedAttrs is not None:
            sharedAttrs.sigAttributeSet.connect(self._onSharedAttr)
        self._publishAll()

    # -- configuration -------------------------------------------------------

    def _readConfig(self) -> PlacementConfig:
        try:
            config = load_config(self._setupName, self._folder)
            self.configError = None
            return config
        except PlacementConfigError as error:
            self.configError = str(error)
            self.__logger.warning(f"Detector placement not loaded: {error}")
            return PlacementConfig()

    def _facts(self) -> Dict[str, DetectorFacts]:
        facts = {}
        for name in self.detectorNames():
            try:
                facts[name] = _facts_of(self._detectors[name])
            except (KeyError, AttributeError):
                continue
        return facts

    def detectorNames(self) -> list:
        try:
            return [str(name) for name in self._detectors.getAllDeviceNames()]
        except AttributeError:
            return [str(name) for name, _ in self._detectors]

    @property
    def config(self) -> PlacementConfig:
        return self._resolver.config

    def setConfig(self, config: PlacementConfig, *, save: bool = True) -> None:
        """Use ``config`` from now on (and write it to the user folder)."""
        if save:
            save_config(config, self._setupName, self._folder)
        self.configError = None
        self._resolver.reload(config)
        self._resolver.facts = self._facts()
        self._reresolveAxes()
        self.refresh()

    def reload(self) -> None:
        """Read the configuration and the calibration records again."""
        self._resolver.reload(self._readConfig())
        self._resolver.facts = self._facts()
        self._reresolveAxes()
        self.refresh()

    def _reresolveAxes(self) -> None:
        """After a reload: find the automatic scanner axes again from the
        reference's scan, if it showed one."""
        shown = self._shown.get(self.config.reference)
        geometry = getattr(shown[1], "geometry", None) if shown else None
        if geometry is not None:
            self._resolver.scanner_axes([a.device for a in geometry.axes])

    @property
    def sampleAxes(self) -> Optional[tuple]:
        """The sample frame's (y, x) when the reference is the scanner:
        ``(Y device, X device)``; ``None`` when a camera is the reference
        (rows, columns of its chip) or the axes are not known yet."""
        if self.isScanDriven(self.config.reference):
            return self._resolver.scanner_axes()
        return None

    def isScanDriven(self, detector: str) -> bool:
        facts = self._resolver.facts.get(detector)
        return bool(facts and facts.scan_driven)

    # -- what is shown -----------------------------------------------------

    def frameShown(self, detector: str, raw_shape, scanGeometry=None) -> None:
        """The image controller shows a frame of ``raw_shape`` (before the
        display transform) for ``detector``, with this scan geometry (a
        ``DisplayedScanGeometry``) or none. Cheap when nothing changed."""
        previous = self._shown.get(detector)
        if scanGeometry is None and previous is not None and previous[1] is not None and self.isScanDriven(detector):
            # A scan-driven manager withholds the geometry of a frame read
            # while its storage was swapped (a scan starting): keep the last.
            scanGeometry = previous[1]
        entry = (tuple(int(v) for v in tuple(raw_shape)[-2:]), scanGeometry)
        if previous == entry:
            return
        if detector == self.config.reference and getattr(scanGeometry, "geometry", None) is not None:
            known = self._resolver.scanner_axes()
            self._resolver.scanner_axes([a.device for a in scanGeometry.geometry.axes])
            if known is None and self._resolver.scanner_axes() is not None:
                self._shown[detector] = entry
                self._publishAll()
                self.sigPlacementsChanged.emit()
                return
        self._shown[detector] = entry
        if not self._update(detector):
            self._shown.pop(detector, None)      # tried again with the next frame
        self.sigPlacementsChanged.emit()

    def _onSharedAttr(self, key, _value) -> None:
        if not (isinstance(key, tuple) and len(key) == 3 and key[0] == "Detector"):
            return
        if key[2] == "Pixel size":
            self._resolver.facts = self._facts()
            self.refresh()
        elif key[2] in ("ROI", "Binning") and key[1] in self._shown:
            self._update(str(key[1]))
            self.sigPlacementsChanged.emit()

    def refresh(self) -> None:
        self._publishAll()
        self.sigPlacementsChanged.emit()

    def _publishAll(self) -> None:
        for detector in self.detectorNames():
            if detector in self._shown:
                self._update(detector)
            else:
                self._publish(detector, None, f"{detector!r} has shown no frame yet")

    # -- placements ----------------------------------------------------------

    def grid(self, detector: str):
        """The grid of the frame ``detector`` shows now (raises
        :class:`PlacementError` when it cannot be known)."""
        if detector not in self._shown:
            raise PlacementError(f"{detector!r} has shown no frame yet")
        raw_shape, shown = self._shown[detector]
        orientation = _orientation_of(self._setupInfo, detector)
        if self.isScanDriven(detector):
            geometry = getattr(shown, "geometry", None)
            if geometry is None:
                raise PlacementError(f"the scan panel that ran {detector!r} publishes no scan geometry, so where "
                                     "its pixels are is not known")
            return self._resolver.scan_grid(geometry.to_dict(), raw_shape, orientation)
        manager = self._detectors[detector]
        start = tuple(int(v) for v in manager.frameStart)
        return CameraGrid((raw_shape[0], raw_shape[1]), (float(start[1]), float(start[0])),
                          int(manager.binning or 1), orientation)

    def _update(self, detector: str) -> bool:
        """Place ``detector`` for its shown frame; False when something
        unexpected failed (the caller tries again with the next frame)."""
        try:
            placement = self._resolver.place(detector, self.grid(detector))
        except (PlacementError, KeyError, AttributeError, TypeError, ValueError) as error:
            self._placements.pop(detector, None)
            self._errors[detector] = str(error)
            self._publish(detector, None, str(error))
            return True
        except Exception as error:  # noqa: BLE001 - never into the live view
            self.__logger.warning(f"Placement of {detector} failed: {error}")
            self._placements.pop(detector, None)
            self._errors[detector] = f"failed: {error}"
            self._publish(detector, None, f"failed: {error}")
            return False
        self._placements[detector] = placement
        self._errors.pop(detector, None)
        self._publish(detector, placement, "")
        return True

    def placement(self, detector: str) -> Optional[Placement]:
        """The current placement (raw pixels as delivered), or ``None``;
        :meth:`problem` then says why."""
        return self._placements.get(detector)

    def problem(self, detector: str) -> str:
        return self._errors.get(detector, "" if detector in self._placements else f"{detector!r} has shown no "
                                "frame yet")

    def displayedPlacement(self, detector: str) -> Optional[Placement]:
        """The placement of the pixels as the live view shows them."""
        if detector not in self._placements:
            return None
        try:
            return self._resolver.place(detector, self.grid(detector), displayed=True)
        except PlacementError:
            return None

    def relativeToReference(self, detector: str) -> Optional[np.ndarray]:
        """3x3: ``detector``'s displayed pixels -> the reference's displayed
        pixels, for showing it over the reference; ``None`` when either is
        not placed or the calibration has no matrix."""
        reference = self.config.reference
        if not reference or detector == reference:
            return None
        mine, theirs = self.displayedPlacement(detector), self.displayedPlacement(reference)
        if mine is None or theirs is None:
            return None
        return self._resolver.relative(mine, theirs)

    def mapPoints(self, points, fromDetector: str, toDetector: Optional[str] = None) -> np.ndarray:
        """``(N, 2)`` ``(row, col)`` raw pixels of ``fromDetector`` -> raw
        pixels of ``toDetector``, or sample µm ``(y, x)`` when it is ``None``."""
        source = self._placements.get(fromDetector)
        if source is None:
            raise PlacementError(self.problem(fromDetector))
        sample = source.map_to_sample(np.asarray(points, dtype=np.float64))
        if toDetector is None:
            return sample
        target = self._placements.get(toDetector)
        if target is None:
            raise PlacementError(self.problem(toDetector))
        return target.map_from_sample(sample)

    # -- recordings ----------------------------------------------------------

    def _publish(self, detector: str, placement: Optional[Placement], error: str) -> None:
        if self._sharedAttrs is None:
            return
        scan = self.isScanDriven(detector)
        values: Dict[str, Any] = {"reference": self.config.reference, "error": error,
                                  "sample_axes": list(self.sampleAxes or ()),
                                  # Which grid a reader rebuilds when pixel_to_sample is empty:
                                  # the recording's scan (ScanStage:*) or the camera's ROI.
                                  "native_frame": "scanner" if scan else "camera"}
        if scan:
            # The scanner frame native_to_sample is written in, whatever the
            # reference is, and how each of its devices moves as the fast axis
            # (a recording's ScanStage keys do not say).
            axes = self._resolver.scanner_axes()
            values["native_axes"] = list(axes or ())
            values["scanner_swept"] = _swept_of(self._setupInfo, axes or ())
        try:
            native = self._resolver.calibration_part(detector)
        except Exception as problem:  # noqa: BLE001
            native = None
            values["error"] = values["error"] or str(problem)
        if native is None:
            values.update(status="unplaced", calibration="", conversion="", notes="", native_to_sample=[])
        else:
            data = native.to_dict()
            values.update(status=data["status"], calibration=data["calibration"], conversion=data["conversion"],
                          notes="; ".join(data["notes"]), native_to_sample=data["pixel_to_sample"] or [])
        if placement is not None and not scan:
            values["pixel_to_sample"] = placement.to_dict()["pixel_to_sample"] or []
            values["grid"] = np.asarray(placement.grid).tolist()
            # The frame the matrix is for: a reader refuses it for other pixels.
            shown = self._shown.get(detector)
            values["raw_shape"] = [int(n) for n in tuple(shown[0])[-2:]] if shown else []
        else:
            values["pixel_to_sample"] = []
            values["grid"] = []
            values["raw_shape"] = []
        for key, value in values.items():
            self._sharedAttrs[(PLACEMENT_CATEGORY, detector, key)] = value
