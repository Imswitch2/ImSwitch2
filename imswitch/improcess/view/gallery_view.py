"""The slice gallery on the napari viewer: one montage layer of consecutive planes.

napari's own grid mode puts *layers* side by side; this shows consecutive
*slices* of one image layer instead (:mod:`~imswitch.improcess.model.gallery`).
The tiles are composed into one 2-D image layer, recomputed whenever the
slider moves, so tile 1 is always the plane on screen. Tile 1 sits exactly
where the image itself would be, so the cursor coordinates, ROIs, annotations
and other overlays are right on it (and only on it); the other tiles are
offset copies to look at. While the gallery is on, the image layers it stands
in for are hidden; it follows the contrast, colormap and gamma of the layer it
shows (the active image layer), and switching it off restores the layers and
the camera as they were.

Works on a napari ``ViewerModel``; nothing here needs a canvas.
"""

from __future__ import annotations

import numpy as np

from imswitch.imcommon.model import initLogger
from imswitch.improcess.model.gallery import (
    GALLERY_OFF,
    compose_montage,
    extract_tiles,
    gallery_layout,
    tile_origin,
)

GALLERY_LAYER_NAME = "Gallery"
TILES_LAYER_NAME = "Gallery tiles"
#: Metadata flag on the gallery's own layers.
GALLERY_TAG = "slice_gallery"
_SYNCED = ("colormap", "contrast_limits", "gamma", "blending")
TILE_EDGE = "#3a3f4b"
CURRENT_TILE_EDGE = "#7ee0b8"


def is_gallery_layer(layer) -> bool:
    return bool((getattr(layer, "metadata", None) or {}).get(GALLERY_TAG))


class GalleryView:
    """Show ``tiles`` consecutive planes of the active image layer side by side."""

    def __init__(self, viewer, sourceLayer=None):
        self._logger = initLogger(self, tryInheritParent=False)
        self._viewer = viewer
        self._sourceLayer = sourceLayer or self._defaultSource
        self._tiles = GALLERY_OFF
        self._layer = None
        self._frames = None
        self._source = None
        self._hidden: list = []
        self._camera = None
        self._busy = False
        #: The plane index of each tile, as last drawn (None: empty tile).
        self.tilePlanes: list = []
        viewer.dims.events.current_step.connect(self._onStep)
        viewer.dims.events.ndisplay.connect(self._onNdisplay)

    @property
    def tiles(self) -> int:
        return self._tiles

    @property
    def layer(self):
        return self._layer

    @property
    def source(self):
        return self._source

    def setTiles(self, tiles: int) -> None:
        """Show a gallery of ``tiles`` (2..25), or the single plane (1, off)."""
        tiles = int(tiles)
        gallery_layout(tiles)  # validates
        if tiles <= GALLERY_OFF:
            self._tiles = GALLERY_OFF
            self._teardown(restoreCamera=True)
            return
        if self._tiles <= GALLERY_OFF:
            camera = self._viewer.camera
            self._camera = (tuple(camera.center), float(camera.zoom))
        self._tiles = tiles
        self.refresh(fit=True)

    # -- drawing -----------------------------------------------------------------

    def _defaultSource(self):
        layer = self._viewer.layers.selection.active
        if layer is not None and not is_gallery_layer(layer) and _isImage(layer):
            return layer
        for layer in reversed(list(self._viewer.layers)):
            if _isImage(layer) and not is_gallery_layer(layer) and layer.visible:
                return layer
        return None

    def _onStep(self, _event=None) -> None:
        if self._tiles > GALLERY_OFF and not self._busy:
            self.refresh()

    def _onNdisplay(self, _event=None) -> None:
        """The gallery is a 2D montage: it goes away when the viewer turns to
        3D (the setting stays) and is drawn again, fitted, on the way back."""
        if self._tiles <= GALLERY_OFF or self._busy:
            return
        if self._viewer.dims.ndisplay == 2:
            self.refresh(fit=True)
        else:
            self._teardown(restoreCamera=False)

    def refresh(self, fit: bool = False) -> None:
        """Redraw for the plane on screen (after a slider move or a new result)."""
        if self._tiles <= GALLERY_OFF or self._busy:
            return
        self._busy = True
        try:
            self._draw(fit)
        except Exception:
            self._logger.exception("Could not draw the slice gallery")
            self._teardown(restoreCamera=False)
        finally:
            self._busy = False

    def _draw(self, fit: bool) -> None:
        if self._source is not None and self._source not in self._viewer.layers:
            self._source = None
        source = self._source if self._source is not None else self._pickSource()
        plan = self._plan(source)
        if plan is None:
            self._teardown(restoreCamera=False)
            return
        if source is not self._source:
            self._disconnect()
            self._source = source
            for name in _SYNCED:
                getattr(source.events, name).connect(self._syncLook)
        axis, displayed, point, offset = plan
        planes, indices = extract_tiles(
            source.data, point, axis, displayed, self._tiles, rgb=bool(source.rgb)
        )
        shape = np.shape(source.data)
        planeShape = (shape[displayed[0]], shape[displayed[1]])
        if displayed[0] > displayed[1]:
            planeShape = planeShape[::-1]
        montage = compose_montage(planes, self._tiles, planeShape, dtype=planes[0].dtype)
        self.tilePlanes = indices
        scale = (source.scale[displayed[0]], source.scale[displayed[1]])
        translate = (source.translate[displayed[0]], source.translate[displayed[1]])
        if self._layer is None or self._layer not in self._viewer.layers:
            self._layer = self._viewer.add_image(
                montage, name=GALLERY_LAYER_NAME, rgb=bool(source.rgb),
                scale=scale, translate=translate, metadata={GALLERY_TAG: True},
            )
        else:
            self._layer.data = montage
            self._layer.scale = scale
            self._layer.translate = translate
        self._syncLook()
        self._drawFrames(indices, planeShape, scale, translate, source, axis)
        self._hideOthers()
        if self._viewer.layers.selection.active is not source:
            self._viewer.layers.selection.active = source
        if fit:
            self._viewer.reset_view()

    def _pickSource(self):
        source = self._sourceLayer()
        return None if source is None or is_gallery_layer(source) else source

    def _plan(self, source):
        """``(stack axis, displayed axes, data point, world offset)`` of
        ``source``, or None when it has no stack to show as a gallery."""
        if source is None or not _isImage(source):
            return None
        dims = self._viewer.dims
        if dims.ndisplay != 2:
            return None
        layerNdim = int(source.ndim)
        offset = dims.ndim - layerNdim
        displayedWorld = list(dims.displayed)
        # The montage is a 2-D layer, which napari puts on the last two world
        # axes: a view showing other axes (a transposed order) has no gallery.
        if displayedWorld != [dims.ndim - 2, dims.ndim - 1]:
            return None
        displayed = [axis - offset for axis in displayedWorld]
        if min(displayed) < 0:
            return None
        shape = np.shape(source.data)
        candidates = [
            axis for axis in range(layerNdim)
            if axis not in displayed and shape[axis] > 1
        ]
        if not candidates:
            return None
        lastUsed = int(getattr(dims, "last_used", -1)) - offset
        axis = lastUsed if lastUsed in candidates else candidates[0]
        point = np.round(np.asarray(source.world_to_data(dims.point))).astype(int)
        point = [int(np.clip(value, 0, shape[index] - 1)) for index, value in enumerate(point[:layerNdim])]
        return axis, displayed, point, offset

    def _syncLook(self, _event=None) -> None:
        if self._layer is None or self._source is None:
            return
        for name in _SYNCED:
            try:
                setattr(self._layer, name, getattr(self._source, name))
            except Exception:
                self._logger.debug("Gallery: could not copy %s", name, exc_info=True)

    def _drawFrames(self, indices, planeShape, scale, translate, source, axis) -> None:
        """A thin frame around each tile, the current one highlighted, with
        its plane number."""
        label = _axisLabel(source, axis)
        rectangles, texts, edges = [], [], []
        for tile, plane in enumerate(indices):
            if plane is None:
                continue
            top, left = tile_origin(tile, planeShape, self._tiles)
            corners = np.array([
                [top - 0.5, left - 0.5],
                [top + planeShape[0] - 0.5, left + planeShape[1] - 0.5],
            ])
            rectangles.append(corners * np.asarray(scale) + np.asarray(translate))
            texts.append(f"{label} {plane}")
            edges.append(CURRENT_TILE_EDGE if tile == 0 else TILE_EDGE)
        if self._frames is not None and self._frames in self._viewer.layers:
            self._viewer.layers.remove(self._frames)
        self._frames = self._viewer.add_shapes(
            rectangles, shape_type="rectangle", name=TILES_LAYER_NAME,
            edge_color=edges, face_color="transparent", edge_width=max(scale) * 2,
            features={"plane": texts},
            text={"string": "{plane}", "anchor": "upper_left", "color": "white", "size": 9},
            metadata={GALLERY_TAG: True},
        ) if rectangles else None

    def _hideOthers(self) -> None:
        for layer in list(self._viewer.layers):
            if is_gallery_layer(layer) or not _isImage(layer) or not layer.visible:
                continue
            layer.visible = False
            self._hidden.append(layer)

    def _disconnect(self) -> None:
        if self._source is None:
            return
        for name in _SYNCED:
            try:
                getattr(self._source.events, name).disconnect(self._syncLook)
            except Exception:
                pass

    def _teardown(self, restoreCamera: bool) -> None:
        self._busy = True
        try:
            self._disconnect()
            self._source = None
            for layer in (self._frames, self._layer):
                if layer is not None and layer in self._viewer.layers:
                    self._viewer.layers.remove(layer)
            self._frames = self._layer = None
            for layer in self._hidden:
                if layer in self._viewer.layers:
                    layer.visible = True
            self._hidden = []
            self.tilePlanes = []
            if restoreCamera and self._camera is not None:
                center, zoom = self._camera
                self._viewer.camera.center = center
                self._viewer.camera.zoom = zoom
            if restoreCamera:
                self._camera = None
        finally:
            self._busy = False

    def pause(self) -> None:
        """Remove the gallery's layers and show the hidden ones again, keeping
        the setting: the viewer is about to rebuild its layers."""
        if self._tiles > GALLERY_OFF:
            self._teardown(restoreCamera=False)

    def resume(self) -> None:
        """Draw again after the viewer rebuilt its layers (a new result)."""
        if self._tiles > GALLERY_OFF:
            self.refresh()


def _isImage(layer) -> bool:
    return type(layer).__name__ == "Image" and np.ndim(getattr(layer, "data", None)) >= 2


def _axisLabel(layer, axis: int) -> str:
    labels = list((getattr(layer, "metadata", None) or {}).get("axis_labels") or [])
    return str(labels[axis]) if axis < len(labels) else f"axis {axis}"


__all__ = [
    "GALLERY_LAYER_NAME",
    "GALLERY_TAG",
    "GalleryView",
    "TILES_LAYER_NAME",
    "is_gallery_layer",
]
