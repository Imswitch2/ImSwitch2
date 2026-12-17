"""Show every detector's live image over the reference detector's.

The reference keeps its own view (its world is its pixels times its pixel
size, as always); every other placed detector is drawn over it by the matrix
from its displayed pixels to the reference's displayed pixels
(:meth:`PlacementService.relativeToReference`), through the live view's one
registration path (``ImageWidget.setLiveSourceRegistration``). The matrix is
recomputed whenever a placement changes -- a new ROI, binning or scan of
either detector -- so the overlay holds across settings.

The live registration has one owner at a time. The Transform Calibration
panel can apply its own; when it has replaced a matrix this overlay set, the
overlay steps back (turns itself off for that detector and says so) instead
of fighting it on the next frame.

Viewer tools still work in the reference's world, as they do under the
panel's overlay; nothing changes what world coordinates mean.
"""

from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np

__all__ = ["PANEL_NOTE", "PlacementOverlay"]

#: Why a detector is not drawn: its live layer is registered by someone else.
PANEL_NOTE = ("not overlaid: the Transform Calibration panel applied its own overlay; clear it there to "
              "overlay this detector")


class PlacementOverlay:
    def __init__(self, service, imageWidget, logger=None):
        self._service = service
        self._widget = imageWidget
        self._logger = logger
        self._enabled = False
        self._set: Dict[str, np.ndarray] = {}      # detector -> matrix this overlay registered
        self._notes: Dict[str, str] = {}
        service.sigPlacementsChanged.connect(self.update)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def setEnabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled
        if enabled:
            self._notes.clear()
            self.update()
        else:
            self._clearAll()

    def notes(self) -> List[str]:
        """One line per detector that is not overlaid, saying why."""
        return [f"{name}: {text}" for name, text in sorted(self._notes.items())]

    def _clearAll(self) -> None:
        for name in list(self._set):
            if self._ownsRegistration(name):
                self._widget.clearLiveSourceRegistration(name)
        self._set.clear()

    def _ownsRegistration(self, name: str) -> bool:
        current = self._widget.liveSourceRegistration(name)
        mine = self._set.get(name)
        return current is not None and mine is not None and np.allclose(current, mine)

    def update(self) -> None:
        if not self._enabled:
            return
        reference = self._service.config.reference
        if not reference:
            self._notes = {"(setup)": "no reference detector is chosen"}
            self._clearAll()
            return
        if reference in self._set:
            # The reference changed to a detector this overlay had drawn:
            # it shows its own view again.
            if self._ownsRegistration(reference):
                self._widget.clearLiveSourceRegistration(reference)
            self._set.pop(reference, None)
        targetScale = self._widget.liveLayerScale(reference)
        for name in self._service.detectorNames():
            if name == reference:
                continue
            if name not in self._set and self._widget.liveSourceRegistration(name) is not None:
                # Registered by someone else before this overlay drew it.
                self._notes[name] = PANEL_NOTE
                continue
            if name in self._set and not self._ownsRegistration(name):
                # Someone else (the calibration panel) registered this layer.
                self._set.pop(name, None)
                self._notes[name] = PANEL_NOTE
                continue
            matrix, why = self._matrixFor(name, reference, targetScale)
            if matrix is None:
                if name in self._set and self._ownsRegistration(name):
                    self._widget.clearLiveSourceRegistration(name)
                self._set.pop(name, None)
                self._notes[name] = why
                continue
            previous = self._set.get(name)
            if previous is None or not np.allclose(previous, matrix):
                self._widget.setLiveSourceRegistration(name, matrix, target_scale=targetScale)
                self._set[name] = self._widget.liveSourceRegistration(name)
            self._notes.pop(name, None)

    def _matrixFor(self, name: str, reference: str, targetScale) -> tuple[Optional[np.ndarray], str]:
        if targetScale is None:
            return None, f"the reference {reference!r} shows no image yet"
        if self._service.placement(reference) is None:
            return None, f"the reference is not placed ({self._service.problem(reference)})"
        if self._service.placement(name) is None:
            return None, self._service.problem(name)
        matrix = self._service.relativeToReference(name)
        if matrix is None:
            return None, "its calibration is not an affine (a polynomial); the live view cannot draw it"
        return matrix, ""
