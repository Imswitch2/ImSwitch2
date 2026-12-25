"""The last overview frame, kept in the viewer while the acquisition runs.

When the Simple point scan panel leaves its overview for an acquisition, the
live layer is about to show the acquired region instead. The overview is the
map the region was chosen on, so a copy of its last frame stays as an ordinary
image layer, "Overview (frozen)", lying where it was scanned: both scans' pixel
positions are in scanner micrometres, so the matrix that places it in the
live layer's world needs no calibration
(:func:`~imswitch.imcontrol.controller.scan_region_mapping.registration_affine`).

This only reads the live layer and adds one layer of its own. It does not touch
what a detector records or publishes, and it never runs from the scan
controller. The layer is the user's to hide or delete; it is replaced by the
next overview.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

from imswitch.imcontrol.controller.scan_region_mapping import (
    FROZEN_OVERVIEW_LAYER,
    FROZEN_OVERVIEW_OF_KEY,
    displayed_devices,
    registration_affine,
    scan_placement,
)
from imswitch.imcontrol.model.scan_frame import SCAN_GEOMETRY_METADATA_KEY


@dataclass
class _Captured:
    detector: str
    data: np.ndarray
    shown: Any
    colormap: Any
    contrastLimits: Any


class FrozenOverview:
    """Copies a live layer's frame and shows it, registered, as a static layer.

    ``viewer`` is the napari viewer (or its canvas-less model). The three
    steps: :meth:`capture` the frame while it is on screen, :meth:`update` on
    a timer or after a frame (it creates the layer once the live layer shows a
    scan on other pixels, and re-registers it when that changes again), and
    :meth:`discard` when the next overview starts.
    """

    LAYER_NAME = FROZEN_OVERVIEW_LAYER

    def __init__(self, viewer):
        self._viewer = viewer
        self._pending: Optional[_Captured] = None
        self._layer = None
        self._placed = None        # the placement the layer is registered to
        self._source = None        # the geometry of the frame the layer shows
        self._liveAffine = None    # the live layer's own affine the layer was registered under

    # -- queries -----------------------------------------------------------
    @property
    def layer(self):
        """The frozen layer, or None (never made, discarded, or deleted by the user)."""
        if self._layer is not None and self._layer not in self._viewer.layers:
            self._layer = None
        return self._layer

    @property
    def pending(self) -> bool:
        return self._pending is not None

    def _liveLayer(self, detector):
        for layer in self._viewer.layers:
            if layer.name == f'Live: {detector}':
                return layer
        return None

    @staticmethod
    def _affineOf(layer) -> np.ndarray:
        """The 3 x 3 plane part of a layer's affine (identity if it has none).
        ImageWidget sets it on the live layer when a registration targets it."""
        try:
            full = np.asarray(layer.affine.affine_matrix, dtype=float)
            return full[np.ix_((-3, -2, -1), (-3, -2, -1))]
        except Exception:
            return np.eye(3)

    @staticmethod
    def _geometryOf(layer):
        return layer.metadata.get(SCAN_GEOMETRY_METADATA_KEY) if layer is not None else None

    # -- the three steps ---------------------------------------------------
    def capture(self, detector) -> bool:
        """Copy what ``detector``'s live layer shows now, if it is a 2-D scan
        image with a geometry. Whether a frame was kept."""
        live = self._liveLayer(detector)
        shown = self._geometryOf(live)
        if live is None or shown is None or np.ndim(live.data) != 2 or np.size(live.data) <= 1:
            return False
        self._pending = _Captured(
            detector, np.array(live.data, copy=True), shown, live.colormap,
            tuple(live.contrast_limits))
        return True

    def update(self, detector) -> str:
        """Make or re-register the layer; the reason it cannot be, else ''."""
        live = self._liveLayer(detector)
        shown = self._geometryOf(live)
        if shown is None:
            return ''
        pending = self._pending
        if pending is not None:
            if scan_placement(shown) == scan_placement(pending.shown):
                return ''                      # still the overview itself
            self._pending = None
            matrix = registration_affine(pending.shown, shown)
            if matrix is None:
                return ('The overview is not kept: the acquisition shows other axes '
                        f'({self._axesText(shown)}) than the overview ({self._axesText(pending.shown)}).')
            self._create(pending, live, matrix)
            self._placed = scan_placement(shown)
            return ''
        layer = self.layer
        if layer is None:
            return ''
        # The live layer's own affine (a registration set on it) moves its world:
        # the frozen layer follows it, so both keep lying over the same scanners.
        liveAffine = self._affineOf(live)
        if scan_placement(shown) != self._placed or not np.allclose(liveAffine, self._liveAffine):
            matrix = registration_affine(self._source, shown)
            if matrix is not None:
                layer.affine = liveAffine @ matrix
            self._placed = scan_placement(shown)
            self._liveAffine = liveAffine
            self._fitView()
        return ''

    @staticmethod
    def _axesText(shown) -> str:
        return ' and '.join(displayed_devices(shown))

    def discard(self):
        """Forget the frame and take the layer off the viewer (a new overview
        starts and will replace it)."""
        self._pending = None
        layer, self._layer = self.layer, None
        self._placed = None
        self._source = None
        self._liveAffine = None
        if layer is not None:
            self._viewer.layers.remove(layer)

    # -- the layer ---------------------------------------------------------
    def _create(self, captured: _Captured, live, matrix):
        layers = self._viewer.layers
        self.discard()
        active = layers.selection.active
        # napari applies a layer's scale first, then its affine, so the live
        # layer's pixel p lies at live.affine @ (scale * p). ``matrix`` ends in
        # that scaled (scanner micrometre) space, so the frozen layer (scale 1)
        # takes live.affine after it.
        liveAffine = self._affineOf(live)
        layer = self._viewer.add_image(
            captured.data, name=self.LAYER_NAME, scale=(1.0, 1.0), affine=liveAffine @ matrix,
            colormap=captured.colormap, contrast_limits=captured.contrastLimits,
            blending='translucent_no_depth', opacity=0.5, metadata={FROZEN_OVERVIEW_OF_KEY: captured.detector},
        )
        # At the bottom of the stack: the acquisition is drawn over the map it
        # was chosen on. The live layer is additive (napari/GL adds it to what
        # is below, whatever is there), so it cannot cover the map; a
        # translucent base layer is only added to, never added to itself with
        # other additive layers, so overlapping images keep their contrast.
        layers.move(layers.index(layer), 0)
        if active is not None and active in layers:
            layers.selection.active = active     # showing it must not take the selection
        self._layer = layer
        self._source = captured.shown
        self._liveAffine = liveAffine
        self._fitView()

    def _fitView(self):
        """Show the whole map with the acquisition on it. The acquisition is
        drawn from the world origin and the map lies around it, partly at
        negative coordinates; a point-scan frame never re-fits the view by
        itself, so the view stayed on the overview's old place: the map cut
        off at the top left, the acquisition in a corner. Only in 2D: in 3D
        the camera is the user's."""
        try:
            if int(self._viewer.dims.ndisplay) == 2:
                self._viewer.reset_view()
        except Exception:  # noqa: BLE001 - a view that cannot be fitted stays as it is
            pass
