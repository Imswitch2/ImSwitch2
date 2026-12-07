import numpy as np
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.model import initLogger, shortcut
from imswitch.imcommon.model.colormaps import DEFAULT_LIVE_COLORMAP
from imswitch.imcommon.view.guitools import naparitools
from imswitch.imcontrol.model.scan_frame import (
    SCAN_GEOMETRY_METADATA_KEY,
    ScanFrame,
)
from imswitch.imcommon.view.guitools.viewer_tools import ViewerToolService


class ImageWidget(QtWidgets.QWidget):
    """ Widget containing viewbox that displays the new detector frames. """

    def __init__(self, *args, setupSummary=None, **kwargs):
        super().__init__(*args, **kwargs)

        self._logger = initLogger(self)
        naparitools.addNapariGrayclipColormap()
        self.napariViewer = naparitools.EmbeddedNapari(setupSummary=setupSummary)
        self.updateLevelsWidget = naparitools.NapariUpdateLevelsWidget.addToViewer(
            self.napariViewer
        )
        # Under the levels tool: a Sum checkbox per dimension the live frames
        # have beyond their image (line steps, z, t), shown only then.
        self.sumAxesWidget = naparitools.NapariSumAxesWidget.addToViewer(self.napariViewer)
        self.sigSumAxesChanged = self.sumAxesWidget.sigSumAxesChanged
        #LR: The next to widgets are etSTED specific and i.m.o. not needed --> at least for now commented
        #self.NapariResetViewWidget = naparitools.NapariResetViewWidget.addToViewer(self.napariViewer, 'right')
        #self.NapariSumImageWidget = naparitools.NapariSumImageWidget.addToViewer(self.napariViewer, 'right')
        self.imgLayers = {}

        # The viewer's tool broker, and the one ViewerToolManager behind it.
        # Viewer Tools draws through the manager and the Line Profile panel
        # through the broker; two managers on the one "Viewer Tools" layer
        # each reacted to the other's shapes — a crosshair counted as the
        # profile's line and was pruned as a duplicate.
        self.toolService = ViewerToolService.for_viewer(self.napariViewer)
        self.toolManager = self.toolService.manager

        # When the viewer switches to 3D display mode all live-view layers
        # must have at least 3 dimensions; otherwise napari's extent
        # computation (extent.data[:, displayed_axes]) raises IndexError for
        # 2D layers while the user slides through a 3D scan result.
        self.napariViewer.dims.events.ndisplay.connect(self._on_ndisplay_changed)

        self.viewCtrlLayout = QtWidgets.QVBoxLayout()
        self.viewCtrlLayout.setContentsMargins(0, 0, 0, 0)

        nw = self.napariViewer.get_widget()
        # Napari's _qt_window is a QMainWindow that restores its own saved size
        # from preferences and has a large minimumSizeHint() from its dock layout.
        # setMinimumSize(0, 0) only clears an *explicit* minimum -- Qt still
        # asks minimumSizeHint() afterwards -- so the hint itself has to go
        # (see minimumSizeHint() below), or the viewer forces the ImSwitch
        # window bigger than the screen.
        nw.setMinimumSize(0, 0)
        nw.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Expanding,
        )
        self.viewCtrlLayout.addWidget(nw)
        self.setLayout(self.viewCtrlLayout)

    #: The smallest viewer worth showing. Napari's embedded window adds up the
    #: minimums of its own docks, which on a populated viewer is larger than
    #: the space ImSwitch has left for it, and reporting that upwards is part
    #: of what makes the application window open taller than the screen.
    #: Capped rather than dropped to zero: a previous attempt to report no
    #: minimum at all collapsed the dock layout during startup, and this keeps
    #: the viewer weighing something while still fitting any screen.
    minimumViewerSize = (240, 180)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        width, height = self.minimumViewerSize
        return QtCore.QSize(min(hint.width(), width), min(hint.height(), height))

    def _removeProtectedLayer(self, layer):
        """Remove a layer from the viewer, bypassing the protected-layer guard.

        ``EmbeddedNapari`` monkey-patches the layer list's ``_delitem_indices``
        to filter out layers marked ``protected=True``.  Older napari versions
        accepted a ``force=True`` kwarg on ``LayerList.remove`` to override
        that, but the keyword no longer exists in current napari — passing it
        raises TypeError, and dropping it leaves protected layers in place
        forever (the next ``add_image`` then auto-suffixes the new layer to
        ``Live: Camera [1]``).  Clear the flag first instead.
        """
        try:
            layer.protected = False
        except AttributeError:
            pass
        try:
            self.napariViewer.layers.remove(layer)
        except ValueError:
            # Already gone from the layer list — fine.
            pass

    def setLiveViewLayers(self, names, colormaps=None):
        """Make one live layer per detector in ``names``.

        ``colormaps`` maps a detector name to the colormap its layer starts
        with (``colormap`` in the setup file); a detector without one, or with
        a name napari does not know, starts in ``grayclip``. The colormap is
        only the initial one: a layer that already exists is left alone, and
        recreating it keeps whatever colormap the layer has then.
        """
        colormaps = colormaps or {}
        for name, img in self.imgLayers.items():
            if name not in names:
                self._removeProtectedLayer(img)

        def addImage(name, colormap=None):
            self.imgLayers[name] = self.napariViewer.add_image(
                np.zeros((1, 1)), rgb=False, name=f'Live: {name}', blending='additive',
                colormap=colormap, protected=True
            )

        for name in names:
            if (name not in self.imgLayers
                    or self.imgLayers[name] not in self.napariViewer.layers):
                wanted = colormaps.get(name)
                wanted = wanted.strip() if isinstance(wanted, str) else ''
                if not wanted or wanted == DEFAULT_LIVE_COLORMAP:
                    addImage(name, DEFAULT_LIVE_COLORMAP)
                    continue
                try:
                    addImage(name, wanted)
                except (KeyError, ValueError):
                    # A typo in the setup file must not stop the viewer.
                    self._logger.warning(
                        f'Detector "{name}": unknown colormap "{wanted}" in the setup'
                        f' file; using "{DEFAULT_LIVE_COLORMAP}".'
                    )
                    addImage(name, DEFAULT_LIVE_COLORMAP)

    def _on_ndisplay_changed(self, event=None):
        """Pad all live-view layers to ndisplay dims when the viewer enters 3D mode."""
        ndisplay = self.napariViewer.dims.ndisplay
        for name, layer in list(self.imgLayers.items()):
            if layer.data.ndim >= ndisplay:
                continue
            data = layer.data
            scale = tuple(layer.scale)
            # Pad with the smallest existing scale so the new singleton axis
            # stays visually negligible — using 1.0 here would distort napari's
            # 3D bounding box when X/Y pixel pitch is << 1 µm and bloat the
            # rendered image.
            pad_scale = min(scale) if scale else 1.0
            while data.ndim < ndisplay:
                data = data[np.newaxis]
                scale = (pad_scale,) + scale
            # ndim change ⇒ must recreate; see comment in setImage().
            self._recreateLiveLayer(name, data, scale)

    def _recreateLiveLayer(self, name, im, scale):
        """Replace a live-view layer in place, preserving display properties.

        Mandatory when the layer's ndim has to change.  napari has no API to
        atomically grow/shrink a layer's ndim:

          * ``layer.scale = (longer_tuple)`` raises ValueError inside
            transform_utils.py — the scale setter materialises into
            ``np.ones(layer.ndim)`` and broadcasts the new tuple into it,
            so any scale longer than the current ndim fails immediately.
          * ``layer.data = different_ndim_array`` triggers ``_update_dims``,
            which fires ``events.set_data`` synchronously; downstream
            handlers index the still-mismatched affine and raise
            IndexError on ``_world_to_layer_units_scale[displayed_axes]``.

        Recreating preserves contrast limits, colormap, blending and
        list-position; the cost is losing gamma/opacity/visibility tweaks
        the user may have applied, and a brief flicker.  Both are
        acceptable for an ndim transition (rare event — happens once when
        the first 3D scan arrives after startup).
        """
        old = self.imgLayers[name]
        layers = self.napariViewer.layers
        try:
            index = layers.index(old)
        except ValueError:
            index = None

        properties = dict(
            name=old.name,
            blending=old.blending,
            colormap=old.colormap.name,
            contrast_limits=tuple(old.contrast_limits),
            rgb=False,
            scale=scale,
            protected=True,
        )

        self._removeProtectedLayer(old)
        new = self.napariViewer.add_image(im, **properties)
        try:
            new.visible = old.visible
        except AttributeError:
            pass
        if index is not None:
            try:
                new_index = layers.index(new)
                if new_index != index:
                    layers.move(new_index, index)
            except (ValueError, IndexError):
                pass
        self.imgLayers[name] = new

    def addStaticLayer(self, name, im, scale=None):
        kwargs = dict(rgb=False, name=name, blending='additive')
        if scale is not None:
            kwargs['scale'] = self._fitScale(scale, im.ndim)
        self.napariViewer.add_image(im, **kwargs)

    def setStaticLayer(self, name, im, scale=None):
        """Shows ``im`` in the layer called ``name``: replaces the data of
        that layer when there is one (keeping its colormap, blending and
        visibility, and fitting the contrast to the new data), and adds the
        layer when there is not. Returns whether the layer is new."""
        layers = self.napariViewer.layers
        existing = layers[name] if name in layers else None
        if existing is not None and (
            getattr(existing, 'protected', False)
            or getattr(existing, 'ndim', None) != im.ndim
            or not hasattr(existing, 'contrast_limits')
        ):
            # A live layer is never replaced; another kind of layer, or one of
            # another dimensionality (napari cannot change a layer's ndim in
            # place, see _recreateLiveLayer), is replaced by a new one.
            if getattr(existing, 'protected', False):
                raise ValueError(f'{name!r} is a live-view layer; use another name')
            self._removeProtectedLayer(existing)
            existing = None
        if existing is None:
            self.addStaticLayer(name, im, scale)
            return True
        existing.data = im
        if scale is not None:
            existing.scale = self._fitScale(scale, im.ndim)
        existing.reset_contrast_limits()
        return False

    @staticmethod
    def _fitScale(scale, ndim):
        """``scale`` with one value per axis: the last values given are the
        last axes', missing leading axes get 1."""
        sc = tuple(float(v) for v in scale)
        if len(sc) < ndim:
            sc = (1.0,) * (ndim - len(sc)) + sc
        elif len(sc) > ndim:
            sc = sc[-ndim:]
        return sc

    def upsertStaticLayer(self, name, im, scale=None, colormap=None, rgb=False,
                          contrast_limits=None):
        """Create the named layer, or update its data in place.

        ``addStaticLayer`` makes a *new* layer on every call (napari then
        suffixes ``[1]``, ``[2]``...); live products that arrive once a
        second need one stable layer per name instead. ``rgb`` layers take a
        ``(..., 3)`` image. A layer whose ndim or kind changed is recreated.
        """
        im = np.asarray(im)
        spatial_ndim = im.ndim - 1 if rgb else im.ndim
        sc = self._fitScale(scale, spatial_ndim) if scale is not None else None
        layer = self._findLayerByName(name)
        if layer is not None:
            kind_changed = bool(getattr(layer, 'rgb', False)) != bool(rgb)
            ndim_changed = getattr(layer.data, 'ndim', None) != im.ndim
            if kind_changed or ndim_changed:
                self._removeProtectedLayer(layer)
                layer = None
        if layer is None:
            kwargs = dict(rgb=bool(rgb), name=name,
                          blending='additive' if not rgb else 'translucent')
            if sc is not None:
                kwargs['scale'] = sc
            if colormap is not None and not rgb:
                kwargs['colormap'] = colormap
            if contrast_limits is not None and not rgb:
                kwargs['contrast_limits'] = tuple(float(v) for v in contrast_limits)
            return self.napariViewer.add_image(im, **kwargs)
        if sc is not None:
            try:
                layer.scale = sc
            except Exception:
                pass
        layer.data = im
        if not rgb:
            try:
                if colormap is not None:
                    layer.colormap = colormap
                if contrast_limits is not None:
                    layer.contrast_limits = tuple(float(v) for v in contrast_limits)
            except Exception:
                pass
        return layer

    def removeStaticLayer(self, name):
        """Remove the named layer; a missing one is not an error."""
        layer = self._findLayerByName(name)
        if layer is None:
            return False
        self._removeProtectedLayer(layer)
        return True

    def hasStaticLayer(self, name):
        return self._findLayerByName(name) is not None

    def getCurrentImageName(self):
        return self.napariViewer.active_layer.name

    def setSummableAxes(self, name, labels, summed=None):
        """The dimensions live layer ``name``'s frames have beyond their
        image, outermost first, and (when given) which dimensions the view
        sums, by name."""
        self.sumAxesWidget.setAxes(name, labels, summed)

    def getImage(self, name):
        return self.imgLayers[name].data

    def getScanGeometry(self, name):
        """Geometry of the scan pixels the live layer ``name`` shows, if any
        (a :class:`~imswitch.imcontrol.model.scan_frame.DisplayedScanGeometry`)."""
        layer = self.imgLayers.get(name)
        if layer is None:
            return None
        return layer.metadata.get(SCAN_GEOMETRY_METADATA_KEY)

    def _setScanGeometry(self, name, scanGeometry):
        # Filed in the same call that set the layer's pixels, so the layer's
        # geometry is always that of what it shows. A frame without one clears
        # it: the pixels on screen no longer belong to any scan geometry.
        metadata = self.imgLayers[name].metadata
        if scanGeometry is None:
            metadata.pop(SCAN_GEOMETRY_METADATA_KEY, None)
        else:
            metadata[SCAN_GEOMETRY_METADATA_KEY] = scanGeometry

    def setImage(self, name, im, scale, scanGeometry=None):
        layer = self.imgLayers[name]
        scale = tuple(scale)
        if isinstance(im, ScanFrame):
            # napari gets a plain view of the same pixels; the geometry is
            # filed on the layer below.
            im = im.view(np.ndarray)

        # Normalise scale length to match im.ndim.
        if len(scale) < im.ndim:
            scale = (1.0,) * (im.ndim - len(scale)) + scale
        elif len(scale) > im.ndim:
            scale = scale[-im.ndim:]

        # Every layer must have at least ndisplay dimensions, otherwise napari
        # indexes displayed_axes into extent.data[:, displayed_axes] (shape
        # (2, ndim)) and raises IndexError.  Pad with the smallest existing
        # scale so the new singleton axes stay visually negligible (using 1.0
        # distorts the 3D bounding box and bloats the rendered image when the
        # real X/Y pixel pitch is << 1 µm).
        ndisplay = self.napariViewer.dims.ndisplay
        if im.ndim < ndisplay:
            pad_scale = min(scale) if scale else 1.0
            while im.ndim < ndisplay:
                im = im[np.newaxis]
                scale = (pad_scale,) + scale

        # If the layer's current ndim differs from the incoming image, in-place
        # mutation is not possible in this napari version — see the docstring
        # of _recreateLiveLayer for the full explanation.  Briefly:
        #   * scale-first fails because the scale setter validates
        #     len(scale) <= layer.ndim and raises ValueError otherwise
        #     (transform_utils.py:138, "could not broadcast … into shape").
        #   * data-first fails because the data setter synchronously fires
        #     events.set_data with a still-mismatched affine.
        # Recreate is the only path that lets napari rebuild its dims from
        # scratch.  Only hits on the first frame of an ndim transition.
        if layer.data.ndim != im.ndim:
            self._recreateLiveLayer(name, im, scale)
            self._setScanGeometry(name, scanGeometry)
            return

        # Same-ndim update: scale-before-data is safe because the scale setter
        # accepts a tuple matching the current ndim, and the data setter then
        # uses the already-correct scale length when rebuilding the world↔layer
        # transform.
        layer.scale = scale
        layer.data = im
        self._setScanGeometry(name, scanGeometry)

    def clearImage(self, name):
        self.setImage(name, np.zeros((1, 1)))

    def getImageDisplayLevels(self, name):
        return self.imgLayers[name].contrast_limits

    def setImageDisplayLevels(self, name, minimum, maximum):
        self.imgLayers[name].contrast_limits = (minimum, maximum)

    def getCenterViewbox(self):
        """ Returns the center point of the viewbox in DATA-PIXEL coordinates,
        as an (x, y) tuple.

        ``camera.center`` is in world units (the image layer is drawn scaled by
        the detector pixel size), so divide by the current overlay pixel scale.
        Overlay ROIs keep their geometry in data pixels, so a center in the same
        units lands them correctly regardless of pixel size. """
        center = self.napariViewer.camera.center
        sx, sy = getattr(self, '_lastOverlayScale', (1.0, 1.0))
        return (center[2] / sx, center[1] / sy)

    def setOverlayPixelScale(self, scale):
        """ Push the current image layer's pixel scale to overlay ROIs so they
        render in data-pixel units aligned to the (scaled) image.

        ``scale`` is the layer scale in (..., row/Y, col/X) order; ROI axes are
        (x=col, y=row). Stored so a ROI added later (overlays attach on demand)
        picks up the right scale immediately. """
        if scale is None or len(scale) < 2:
            return
        sx, sy = float(scale[-1]), float(scale[-2])
        self._lastOverlayScale = (sx, sy)
        for item in getattr(self, '_overlayItems', []):
            setter = getattr(item, 'setPixelScale', None)
            if setter is not None:
                setter((sx, sy))

    def resetView(self):
        self.napariViewer.reset_view()

    def addItem(self, item):
        try:
            _canvas = self.napariViewer.window.qt_viewer.canvas
            _view = (getattr(_canvas, 'view', None)
                     or getattr(self.napariViewer.window.qt_viewer, 'view', None))
            _parent = _view.scene if _view else None
        except AttributeError:
            _canvas = None
            _view = None
            _parent = None
        item.attach(self.napariViewer,
                    canvas=_canvas,
                    view=_view,
                    parent=_parent,
                    order=1e6 + 8000)
        # Track overlays and apply the last known pixel scale right away, so a
        # ROI added after the image is already showing renders aligned without
        # waiting for the next frame.
        overlays = getattr(self, '_overlayItems', None)
        if overlays is None:
            overlays = self._overlayItems = []
        if item not in overlays:
            overlays.append(item)
        scale = getattr(self, '_lastOverlayScale', None)
        setter = getattr(item, 'setPixelScale', None)
        if scale is not None and setter is not None:
            setter(scale)

    def removeItem(self, item):
        item.detach()
        overlays = getattr(self, '_overlayItems', None)
        if overlays is not None and item in overlays:
            overlays.remove(item)

    def getLayerVisibilityState(self):
        """Snapshot live cameras once, separately from other Napari layers.

        The ``Live: CAM`` Napari layer is already represented by ``CAM`` in
        ``liveLayers``. Saving it again under ``layers`` duplicates controls
        and lets two independently stored booleans fight over one layer.
        """
        liveLayerIds = {id(layer) for layer in self.imgLayers.values()}
        layers = {}
        for layer in self.napariViewer.layers:
            name = getattr(layer, 'name', None)
            if name and id(layer) not in liveLayerIds:
                layers[name] = bool(getattr(layer, 'visible', True))

        liveLayers = {}
        for detectorName, layer in self.imgLayers.items():
            liveLayers[detectorName] = bool(getattr(layer, 'visible', True))

        selected = getattr(self.napariViewer.layers.selection, 'active', None)
        return {
            'layers': layers,
            'liveLayers': liveLayers,
            'activeLayer': getattr(selected, 'name', None),
        }

    def getSelectableLayerNames(self):
        """Return all actual Napari layer names, including live cameras.

        Live layers are excluded from generic visibility snapshots, but must
        remain selectable as the active layer in Setup Mode's editor.
        """
        return [str(layer.name) for layer in self.napariViewer.layers
                if getattr(layer, 'name', None)]

    def selectActiveLayer(self, name):
        """Select a layer by name without forcing its visibility or the detector."""
        layer = self._findLayerByName(name)
        if layer is None:
            return [f'Napari layer {name!r} is not available.']
        self.napariViewer.layers.selection.active = layer
        return []

    def applyLayerVisibilityState(self, state):
        """Apply saved napari visibility to layers that currently exist."""
        warnings = []
        if not isinstance(state, dict):
            return ['Layer visibility state is not a mapping; skipped.']

        liveLayers = state.get('liveLayers', {})
        # Old snapshots may still contain the same live layer in ``layers``.
        # When both forms exist the detector-keyed entry is authoritative.
        controlledLiveIds = set()
        if isinstance(liveLayers, dict):
            for detectorName, visible in liveLayers.items():
                layer = self.imgLayers.get(detectorName)
                if layer is not None:
                    controlledLiveIds.add(id(layer))
                    self._setLayerVisible(layer, visible)
        else:
            warnings.append('Saved live layer visibility is not a mapping; skipped.')

        layers = state.get('layers', {})
        if isinstance(layers, dict):
            for layerName, visible in layers.items():
                layer = self._findLayerByName(layerName)
                if layer is not None and id(layer) not in controlledLiveIds:
                    self._setLayerVisible(layer, visible)
        else:
            warnings.append('Saved layer visibility is not a mapping; skipped.')

        return warnings

    def setVisibleLayers(self, detectorNames):
        """Show only the named live detector layers."""
        visibleDetectorNames = set(detectorNames or ())
        for detectorName, layer in self.imgLayers.items():
            self._setLayerVisible(layer, detectorName in visibleDetectorNames)

    def _findLayerByName(self, layerName):
        for layer in self.napariViewer.layers:
            if getattr(layer, 'name', None) == layerName:
                return layer
        return None

    @staticmethod
    def _setLayerVisible(layer, visible):
        try:
            layer.visible = bool(visible)
        except AttributeError:
            pass

    @shortcut(actionId="image.updateLevels", defaultKey="Ctrl+U",
              displayName="Update levels", initiallyBound=True)
    def updateLevelsButton(self):
        self.updateLevelsWidget.updateLevelsButton.click()


# Copyright (C) 2020-2021 ImSwitch developers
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
