import weakref

import napari
import numpy as np
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.algorithms.transforms.conventions import (
    embed_affine_leading_axes,
    pad_leading,
    pixel_matrix_to_world,
    strip_affine_leading_axes,
)
from imswitch.imcommon.model import initLogger, shortcut
from imswitch.imcommon.model.colormaps import DEFAULT_LIVE_COLORMAP
from imswitch.imcommon.view.guitools import naparitools
from imswitch.imcommon.view.guitools.napari_3d_controls import Napari3DControls
from imswitch.imcommon.view.guitools.napari_camera import Viewer3D
from imswitch.imcontrol.model.scan_frame import (
    SCAN_GEOMETRY_METADATA_KEY,
    ScanFrame,
)
from imswitch.imcommon.view.guitools.viewer_tools import ViewerToolService
from imswitch.imcommon.model.viewer_actions import ViewerActionRegistry
from ._live_layer_controls import NapariLiveLayerControls
from ._napari_live_layers import NapariLiveLayers, selection_kept


class ImageWidget(QtWidgets.QWidget):
    sigTransformRegistrationTargetsChanged = QtCore.Signal()
    #: The user ticked or unticked Follow acquisition.
    sigFollowToggled = QtCore.Signal(bool)
    #: The user moved a slider the view was following.
    sigUserMovedSlider = QtCore.Signal()
    #: Lock image / Remove stale were pressed.
    sigLockRequested = QtCore.Signal()
    sigRemoveStaleRequested = QtCore.Signal()
    #: A locked image was made (dict) / left the viewer (its name).
    sigSnapshotAdded = QtCore.Signal(object)
    sigSnapshotRemoved = QtCore.Signal(str)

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
        # Lock image and Remove stale.
        self.liveLayerControls = NapariLiveLayerControls.addToViewer(self.napariViewer)
        # Rendering, slice plane, perspective, axes, scale bar: 3D view only.
        self.view3dControls = Napari3DControls.addToViewer(self.napariViewer)
        #LR: The next to widgets are etSTED specific and i.m.o. not needed --> at least for now commented
        #self.NapariResetViewWidget = naparitools.NapariResetViewWidget.addToViewer(self.napariViewer, 'right')
        #self.NapariSumImageWidget = naparitools.NapariSumImageWidget.addToViewer(self.napariViewer, 'right')
        self._initViewerModel()
        # Right-click, right-drag and Shift-right-drag on the live view: the
        # menu offers whatever the panels registered in ``viewerActions``.
        from imswitch.imcommon.view.guitools.viewer_gestures import ViewerGestureHandler
        self.gestureHandler = ViewerGestureHandler(
            self.napariViewer, self.viewerActions)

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

    def _initViewerModel(self):
        """Everything about the viewer that is not a Qt dock: the live and
        result layer bookkeeping and the viewer events this widget follows.

        Split from ``__init__`` so the headless tests can build the widget on
        a canvas-less ``napari.components.ViewerModel`` (no OpenGL needed)
        and run exactly this code; ``__init__`` sets ``napariViewer`` and the
        docked ``sumAxesWidget`` first.
        """
        self.sigSumAxesChanged = self.sumAxesWidget.sigSumAxesChanged
        #: The right-click actions of this viewer (see ``viewer_actions``);
        #: controllers register theirs here, owner-tagged.
        self.viewerActions = ViewerActionRegistry()
        self.gestureHandler = None
        self.imgLayers = {}
        # Result layers other controllers keep in this viewer, updated in
        # place: {jobName: {layerName: layer}} -- see setResultLayers -- and
        # the napari layer type each was created as, which decides whether
        # it is padded when the viewer enters 3D mode.
        self.resultLayers = {}
        self.resultLayerTypes = {}
        #: {(jobName, layerName): n} -- result layers that carry ``n`` leading
        #: axes only because they were padded for the 3D view; the padding is
        #: taken off again when the viewer returns to 2D.
        self._paddedResultLayers = {}
        self._liveSourceRegistrations = {}
        self._layerRegistrationBaselines = {}
        self._transformRegistrationOverlayConfigured = False
        # Napari emits layer-list events in the middle of live-layer
        # recreation. Suppress those transient events so a persistent logical
        # source registration is not mistaken for a real source deletion.
        self._suspendRegistrationTargetSignals = 0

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
        #: The camera rule of the 3D view (guitools.napari_camera).
        self.viewer3d = Viewer3D(self.napariViewer)
        view3dControls = self.__dict__.get('view3dControls')
        if view3dControls is not None:          # not in the headless tests
            view3dControls.bind(self.viewer3d)
        try:
            self.napariViewer.layers.events.inserted.connect(
                self._registrationTargetsChanged
            )
            self.napariViewer.layers.events.removed.connect(
                self._registrationTargetsChanged
            )
        except AttributeError:
            pass

        # The live layers: created, rebuilt, collapsed, dimmed, removed and
        # locked only by the adapter (which detectors have one is decided by
        # the image controller's LiveLayerModel).
        self._currentLiveName = None
        self._knownDetectors = []
        self._followChecked = True
        self.liveLayers = NapariLiveLayers(self)
        self.liveLayers.sigUserMovedSlider.connect(self.sigUserMovedSlider)
        self.liveLayers.sigSnapshotAdded.connect(self.sigSnapshotAdded)
        self.liveLayers.sigSnapshotRemoved.connect(self.sigSnapshotRemoved)
        followToggled = getattr(self.sumAxesWidget, 'sigFollowToggled', None)
        if followToggled is not None:
            followToggled.connect(self._onFollowToggled)
        controls = self.__dict__.get('liveLayerControls')
        if controls is not None:
            controls.sigLockRequested.connect(self.sigLockRequested)
            controls.sigRemoveStaleRequested.connect(self.sigRemoveStaleRequested)

    def detectorOfLayer(self, layer):
        """The detector whose live layer ``layer`` is, or None."""
        for name, live in self.imgLayers.items():
            if live is layer:
                return name
        return None

    def detachGestures(self):
        """Stop reacting to the right button (closing)."""
        if self.gestureHandler is not None:
            self.gestureHandler.detach()

    # -- live layers: thin delegations to the adapter --------------------------

    @property
    def followAcquisition(self):
        """Whether *Follow acquisition* is ticked (the controller decides)."""
        return self._followChecked

    def setFollowChecked(self, on):
        """Show the follow state; not reported back as the user's choice."""
        self._followChecked = bool(on)
        setter = getattr(self.sumAxesWidget, 'setFollowChecked', None)
        if setter is not None:
            setter(on)
        if on:
            self.liveLayers.resetFollowedAxes()

    def _onFollowToggled(self, on):
        self._followChecked = bool(on)
        self.sigFollowToggled.emit(bool(on))

    def followLivePlane(self, name, index):
        """Put the sliders of live layer ``name``'s leading axes on ``index``
        (the plane the scan is writing)."""
        self.liveLayers.showPlane(name, index)

    def collapseLiveLayerToShownPlane(self, name):
        """Reduce live layer ``name`` to the 2-D plane it shows now; returns
        ``(old shape, plane index)`` or None (see NapariLiveLayers.collapse)."""
        return self.liveLayers.collapse(name)

    def setKnownDetectors(self, names):
        """The acquisition detectors, layer or not: transform registration
        offers each as a live source, and visibility asked for one without a
        layer is kept for it."""
        self._knownDetectors = [str(name) for name in names]
        self._registrationTargetsChanged()

    def applyLayerActions(self, actions):
        """Apply a LiveLayerModel's actions; returns ``[(action, result)]``
        for the collapses (their ``(old shape, index)`` or None)."""
        results = []
        for action in actions or ():
            kind, name = action.kind, action.detector
            if kind == 'create':
                self.liveLayers.ensure(name)
            elif kind == 'collapse':
                results.append((action, self.liveLayers.collapse(name)))
            elif kind == 'mark_stale':
                self.liveLayers.markStale(name, True)
            elif kind == 'unmark_stale':
                self.liveLayers.markStale(name, False)
            elif kind == 'remove':
                self.liveLayers.remove(name)
        return results

    def setStaleCount(self, count):
        controls = self.__dict__.get('liveLayerControls')
        if controls is not None:
            controls.setStaleCount(count)

    def hasLiveLayer(self, name):
        layer = self.imgLayers.get(name)
        return layer is not None and any(item is layer for item in self.napariViewer.layers)

    def selectedLiveDetector(self):
        """The detector whose live layer is napari's active layer, or None."""
        active = getattr(self.napariViewer.layers.selection, 'active', None)
        for name, layer in self.imgLayers.items():
            if layer is active:
                return name
        return None

    def lockImage(self, name, *, partial=False):
        """Lock ``name``'s current image (see NapariLiveLayers.lock); returns
        the locked layer's name, or None without a live image."""
        layer = self.liveLayers.lock(name, partial=partial)
        return None if layer is None else layer.name

    def lockedImages(self):
        return self.liveLayers.snapshots()

    def removeLockedImage(self, name):
        return self.liveLayers.removeSnapshot(name)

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

    def setDefaultColormaps(self, colormaps):
        """The colormap each detector's live layer starts with (``colormap``
        in the setup file); none, or a name napari does not know: ``grayclip``.
        Only the initial one: a colormap chosen in the viewer is kept."""
        self.liveLayers.defaultColormaps = dict(colormaps or {})

    def setLiveViewLayers(self, names, colormaps=None):
        """Exactly these detectors have live layers: missing ones are created
        (empty), others removed. ``colormaps``: see setDefaultColormaps."""
        if colormaps is not None:
            self.setDefaultColormaps(colormaps)
        names = tuple(names)
        for name in list(self.imgLayers):
            if name not in names:
                self.liveLayers.remove(name)
        for name in names:
            self.liveLayers.ensure(name)

    def _registrationTargetsChanged(self, event=None):
        if self._suspendRegistrationTargetSignals:
            return
        self._updateTransformRegistrationOverlay()
        self.sigTransformRegistrationTargetsChanged.emit()

    def _on_ndisplay_changed(self, event=None):
        """Pad every layer of ours to ndisplay dims when the viewer enters 3D mode.

        Live-view layers and result layers alike: a result layer showing the
        latest plane of a reconstruction is 2D, and it used to be the one
        layer left out, so switching to 3D with a live reconstruction shown
        failed the way the live view once did.
        """
        ndisplay = self.napariViewer.dims.ndisplay
        if ndisplay < 3:
            self._unpadResultLayers()
        for name, layer in list(self.imgLayers.items()):
            if layer.data.ndim >= ndisplay:
                continue
            data, scale = self._padToNdisplay(layer.data, tuple(layer.scale), ndisplay)
            # ndim change ⇒ must recreate; see comment in setImage().
            self._recreateLiveLayer(name, data, scale)
        self._padResultLayersToNdisplay(ndisplay)

    @staticmethod
    def _padToNdisplay(data, scale, ndisplay):
        """``data`` with singleton axes prepended until it has ``ndisplay``
        dims, and ``scale`` (fitted to the data first) padded to match.

        The new axes take the smallest existing scale so they stay visually
        negligible: 1.0 would distort napari's 3D bounding box when the X/Y
        pixel pitch is << 1 µm and bloat the rendered image.
        """
        if not hasattr(data, 'ndim'):
            data = np.asarray(data)
        ndim = int(data.ndim)
        if scale is not None:
            scale = ImageWidget._fitScale(scale, ndim)
        if ndim >= int(ndisplay):
            return data, scale
        pad_scale = min(scale) if scale else 1.0
        while data.ndim < int(ndisplay):
            data = data[np.newaxis]
            if scale is not None:
                scale = (pad_scale,) + scale
        return data, scale

    def _recreateLiveLayer(self, name, im, scale):
        """Replace a live layer by one of ``im``'s dimensionality, keeping
        its display properties and the selection (NapariLiveLayers.rebuild)."""
        self.liveLayers.rebuild(name, im, scale)

    def _selectionKept(self, replaced):
        """Give the layer selection back after the block (selection_kept)."""
        return selection_kept(self.napariViewer, replaced)

    def addStaticLayer(self, name, im, scale=None):
        """Add one more image layer; every call adds a new one (a snap)."""
        kwargs = dict(rgb=False, name=name, blending='additive')
        if scale is not None:
            kwargs['scale'] = self._fitScale(scale, im.ndim)
        self.napariViewer.add_image(im, **kwargs)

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
        """See :meth:`_upsertStaticLayer`; a product arriving in the
        background (the Lifetime image, once a second) does not take the
        layer selection."""
        replaced = {}
        old = self._findLayerByName(name)
        with self._selectionKept(replaced):
            layer = self._upsertStaticLayer(name, im, scale, colormap, rgb,
                                            contrast_limits)
            if old is not None:
                replaced[id(old)] = layer
        return layer

    def _upsertStaticLayer(self, name, im, scale=None, colormap=None, rgb=False,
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

    def getActiveImageLayerSnapshot(self):
        """Snapshot the selected Napari Image layer for offline localization.

        Only the selected 2-D image is used: no detector, acquisition or
        image-display intensity transformations are involved.  The layer is
        returned as well so an overlay can be placed in its world coordinates.
        """
        viewer = self.napariViewer
        layer = getattr(viewer, 'active_layer', None)
        if layer is None:
            layer = viewer.layers.selection.active
        if not isinstance(layer, napari.layers.Image):
            raise ValueError('select an Image layer in Napari before localizing')
        if getattr(layer, 'rgb', False):
            raise ValueError('select a grayscale image layer, not an RGB image')
        image = np.asarray(layer.data)
        if image.ndim != 2:
            raise ValueError(
                f'active Napari layer {layer.name!r} must be 2-D '
                f'(got shape {image.shape})'
            )
        if not np.issubdtype(image.dtype, np.number):
            raise ValueError('active Napari image must have numeric pixel values')
        return np.array(image, copy=True), layer

    def getLiveLayerSnapshot(self, detectorName):
        layer = self.imgLayers.get(detectorName)
        if layer is None or layer not in self.napariViewer.layers:
            raise KeyError(f"detector {detectorName!r} has no live image yet")
        image = np.asarray(layer.data)
        if image.ndim != 2:
            raise ValueError(
                f"live detector {detectorName!r} is not a 2D image after squeeze "
                f"(shape {image.shape})"
            )
        return np.array(image, copy=True), tuple(layer.scale[-2:])

    def getTransformRegistrationTargets(self):
        targets = []
        names = [name for name, layer in self.imgLayers.items()
                 if layer in self.napariViewer.layers]
        # A detector without a layer yet is offered too: its registration is
        # kept and applied when its layer is created.
        names += [name for name in self.__dict__.get('_knownDetectors', ())
                  if name not in names]
        for detectorName in names:
            targets.append((
                f"Live source: {detectorName}",
                {"kind": "live_source", "name": str(detectorName)},
            ))

        live_layer_ids = {id(layer) for layer in self.imgLayers.values()}
        for layer in self.napariViewer.layers:
            if id(layer) in live_layer_ids:
                continue
            if not isinstance(layer, napari.layers.Image):
                continue
            name = getattr(layer, 'name', 'image')
            targets.append((
                f"Layer: {name}",
                {"kind": "layer", "name": str(name), "layer_id": id(layer)},
            ))
        return targets

    def applyTransformRegistration(self, target, pixel_matrix, target_scale=None):
        if not isinstance(target, dict):
            raise TypeError("registration target must be a mapping")
        kind = target.get("kind")
        name = target.get("name")
        if kind == "live_source":
            self.setLiveSourceRegistration(str(name), pixel_matrix, target_scale)
            return
        if kind == "layer":
            self._setLayerTargetRegistration(target, pixel_matrix, target_scale)
            return
        raise ValueError(f"unknown registration target kind {kind!r}")

    def clearTransformRegistration(self, target):
        if not isinstance(target, dict):
            return
        kind = target.get("kind")
        name = target.get("name")
        if kind == "live_source":
            self.clearLiveSourceRegistration(str(name))
        elif kind == "layer":
            self._clearLayerTargetRegistration(target)

    def setLiveSourceRegistration(self, detectorName, pixel_matrix, target_scale=None):
        self._liveSourceRegistrations[str(detectorName)] = (
            np.asarray(pixel_matrix, dtype=np.float64).copy(),
            None if target_scale is None else tuple(float(v) for v in target_scale),
        )
        self._applyLiveSourceRegistration(str(detectorName))
        self._updateTransformRegistrationOverlay()

    def liveSourceRegistration(self, detectorName):
        """The pixel matrix registered for ``detectorName``'s live layer, or
        None (a copy: changing it changes nothing)."""
        entry = self._liveSourceRegistrations.get(str(detectorName))
        return None if entry is None else entry[0].copy()

    def liveLayerScale(self, detectorName):
        """The (y, x) pixel scale of ``detectorName``'s live layer, or None
        when it has no layer in the viewer."""
        layer = self.imgLayers.get(str(detectorName))
        if layer is None or layer not in self.napariViewer.layers:
            return None
        return tuple(float(v) for v in tuple(layer.scale)[-2:])

    def clearLiveSourceRegistration(self, detectorName):
        detectorName = str(detectorName)
        self._liveSourceRegistrations.pop(detectorName, None)
        layer = self.imgLayers.get(detectorName)
        if layer is not None and layer in self.napariViewer.layers:
            layer.affine = np.eye(int(layer.ndim) + 1)
        self._updateTransformRegistrationOverlay()

    def _applyLiveSourceRegistration(self, detectorName):
        entry = self._liveSourceRegistrations.get(str(detectorName))
        layer = self.imgLayers.get(str(detectorName))
        if entry is None or layer is None or layer not in self.napariViewer.layers:
            return
        pixel_matrix, target_scale = entry
        world = pixel_matrix_to_world(
            self._asPlaneAffine(pixel_matrix), getattr(layer, 'scale', None), target_scale
        )
        layer.affine = self._embedPlaneAffine(world, int(layer.ndim))

    def setLayerRegistration(self, layerName, pixel_matrix, target_scale=None):
        """Compatibility helper for callers that only know a current layer name."""
        target = {"kind": "layer", "name": str(layerName)}
        self._setLayerTargetRegistration(target, pixel_matrix, target_scale)

    def clearLayerRegistration(self, layerName):
        """Compatibility helper for callers that only know a current layer name."""
        target = {"kind": "layer", "name": str(layerName)}
        self._clearLayerTargetRegistration(target)

    def _setLayerTargetRegistration(self, target, pixel_matrix, target_scale=None):
        layer = self._findLayerForRegistrationTarget(target)
        if layer is None:
            raise KeyError(f"napari layer {target.get('name')!r} no longer exists")
        key = id(layer)
        if key not in self._layerRegistrationBaselines:
            self._layerRegistrationBaselines[key] = (
                weakref.ref(layer),
                self._layerAffineMatrix(layer),
            )
        baseline = self._layerRegistrationBaselines[key][1]
        world = pixel_matrix_to_world(
            self._asPlaneAffine(pixel_matrix), getattr(layer, 'scale', None), target_scale
        )
        registration = self._embedPlaneAffine(world, int(layer.ndim))
        layer.affine = registration @ baseline
        self._updateTransformRegistrationOverlay()

    def _clearLayerTargetRegistration(self, target):
        layer = self._findLayerForRegistrationTarget(target)
        if layer is None:
            layer_id = target.get("layer_id") if isinstance(target, dict) else None
            if layer_id is not None:
                self._layerRegistrationBaselines.pop(int(layer_id), None)
            self._updateTransformRegistrationOverlay()
            return
        entry = self._layerRegistrationBaselines.pop(id(layer), None)
        if entry is not None:
            layer.affine = entry[1]
        self._updateTransformRegistrationOverlay()

    def hasTransformRegistration(self, target):
        """True if the layer ``target`` names carries a registration of ours."""
        layer = self._findLayerForRegistrationTarget(target)
        return layer is not None and id(layer) in self._layerRegistrationBaselines

    def _transformRegistrationTextOverlay(self):
        """Return napari's viewer-anchored text overlay when available.

        ImSwitch currently pins napari 0.7.x, where ``viewer.text_overlay`` is
        the public compatibility accessor.  Keep the newer canvas path as a
        harmless fallback so this warning does not become an upgrade blocker.
        """
        overlay = getattr(self.napariViewer, 'text_overlay', None)
        if overlay is not None:
            return overlay
        canvas = getattr(self.napariViewer, 'canvas', None)
        overlays = getattr(canvas, 'overlays', None)
        if overlays is None:
            return None
        try:
            return overlays.text
        except (AttributeError, KeyError):
            try:
                return overlays['text']
            except (KeyError, TypeError):
                return None

    def _activeTransformRegistrationLabels(self):
        """Return concise labels for registrations currently owned by this viewer."""
        labels = [
            f"Live: {name}"
            for name in sorted(self._liveSourceRegistrations)
        ]

        stale = []
        static_labels = []
        for layer_id, (layer_ref, _baseline) in self._layerRegistrationBaselines.items():
            layer = layer_ref()
            if layer is None or layer not in self.napariViewer.layers:
                stale.append(layer_id)
                continue
            static_labels.append(f"Layer: {getattr(layer, 'name', 'image')}")
        for layer_id in stale:
            self._layerRegistrationBaselines.pop(layer_id, None)
        labels.extend(sorted(static_labels))
        return labels

    @staticmethod
    def _formatTransformRegistrationOverlay(labels):
        labels = tuple(str(label) for label in labels if str(label))
        if not labels:
            return ""
        return "DISPLAY TRANSFORM ACTIVE\n" + "\n".join(labels)

    def _updateTransformRegistrationOverlay(self):
        """Keep an always-in-view warning synchronized with display registration.

        This is deliberately a *viewer canvas* warning rather than a layer or
        image annotation: it stays visible while panning/zooming, like napari's
        scale bar, and names the affected layer/source when only part of the
        viewer is transformed.  The warning follows the actual ImageWidget
        registration state, not the Transform Calibration checkbox.
        """
        overlay = self._transformRegistrationTextOverlay()
        if overlay is None:
            return
        text = self._formatTransformRegistrationOverlay(
            self._activeTransformRegistrationLabels()
        )
        if not self._transformRegistrationOverlayConfigured:
            try:
                overlay.position = 'top_left'
                overlay.color = 'yellow'
                overlay.font_size = 14
            except (AttributeError, TypeError, ValueError):
                # Text/visibility are the important compatibility contract;
                # styling differs slightly across napari releases.
                pass
            self._transformRegistrationOverlayConfigured = True
        overlay.text = text
        overlay.visible = bool(text)

    def _findLayerForRegistrationTarget(self, target):
        if not isinstance(target, dict):
            return None
        layer_id = target.get("layer_id")
        if layer_id is not None:
            for layer in self.napariViewer.layers:
                if id(layer) == int(layer_id):
                    return layer
            return None
        return self._findLayerByName(str(target.get("name", "")))

    @staticmethod
    def _asPlaneAffine(matrix):
        matrix = np.asarray(matrix, dtype=np.float64)
        if matrix.shape == (3, 3):
            return matrix
        if matrix.shape == (2, 3):
            result = np.eye(3, dtype=np.float64)
            result[:2, :] = matrix
            return result
        raise ValueError(f"expected a 2D affine matrix, got shape {matrix.shape}")

    @staticmethod
    def _embedPlaneAffine(plane, ndim):
        plane = ImageWidget._asPlaneAffine(plane)
        ndim = int(ndim)
        if ndim < 2:
            raise ValueError("image layer must have at least 2 dimensions")
        if ndim == 2:
            return plane.copy()
        result = np.eye(ndim + 1, dtype=np.float64)
        result[-3:-1, -3:-1] = plane[:2, :2]
        result[-3:-1, -1] = plane[:2, 2]
        return result

    @staticmethod
    def _layerTranslate(layer):
        translate = getattr(layer, 'translate', None)
        if translate is None:
            return (0.0,) * int(layer.ndim)
        return tuple(float(v) for v in translate)

    @staticmethod
    def _layerAffineMatrix(layer):
        affine = getattr(layer, 'affine', None)
        if affine is None:
            return np.eye(int(layer.ndim) + 1, dtype=np.float64)
        matrix = getattr(affine, 'affine_matrix', affine)
        return np.asarray(matrix, dtype=np.float64).copy()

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

    # -- result layers ---------------------------------------------------

    _RESULT_LAYER_ADDERS = {
        'image': 'add_image',
        'labels': 'add_labels',
        'points': 'add_points',
        'shapes': 'add_shapes',
    }
    #: Layer types whose data is an image array, padded to the displayed
    #: dims like the live view (points and shapes are coordinate lists).
    _PADDED_RESULT_LAYER_TYPES = ('image', 'labels')

    def _ndisplay(self):
        try:
            return int(self.napariViewer.dims.ndisplay)
        except AttributeError:
            return 2

    def setResultLayers(self, jobName, layerData):
        """See :meth:`_setResultLayers`; a result stream (live
        reconstruction) creating or rebuilding its layers does not take the
        layer selection."""
        replaced = {}
        before = dict(self.resultLayers.get(jobName, {}))
        with self._selectionKept(replaced):
            created = self._setResultLayers(jobName, layerData)
            for name, layer in self.resultLayers.get(jobName, {}).items():
                if name in before:
                    replaced[id(before[name])] = layer
        return created

    def _setResultLayers(self, jobName, layerData):
        """Create or update the result layers of ``jobName`` in place.

        ``layerData`` is a list of napari ``(data, kwargs, layerType)`` tuples
        in display order. A layer is created once, keyed by job and layer
        name, and afterwards only its data (and scale) are swapped, so a live
        update costs a copy rather than a layer rebuild and keeps whatever
        contrast, colormap and visibility the user set. A layer whose ndim
        changes is recreated (napari cannot grow a layer's dims in place, see
        :meth:`_recreateLiveLayer`), and one the user deleted from the layer
        list comes back on the next update. Layers of the job that are absent
        from ``layerData`` are removed. Image data is padded to the viewer's
        displayed dims (see :meth:`_on_ndisplay_changed`), so a 2D plane
        arriving while the viewer is in 3D mode keeps updating the padded
        layer in place. Returns whether any layer was created (rather than
        updated), so a caller can fit the view once.
        """
        existing = self.resultLayers.setdefault(jobName, {})
        types = self.resultLayerTypes.setdefault(jobName, {})
        ndisplay = self._ndisplay()
        seen = set()
        created = False
        for data, kwargs, layerType in layerData:
            kwargs = dict(kwargs or {})
            layerType = str(layerType or 'image')
            name = str(kwargs.get('name') or jobName)
            kwargs['name'] = name
            seen.add(name)
            padded = 0
            if layerType in self._PADDED_RESULT_LAYER_TYPES:
                before = int(getattr(data, 'ndim', np.ndim(data)))
                data, scale = self._padToNdisplay(data, kwargs.get('scale'), ndisplay)
                padded = int(getattr(data, 'ndim', np.ndim(data))) - before
                if scale is not None:
                    kwargs['scale'] = scale
            layer = existing.get(name)
            if layer is not None and layer not in self.napariViewer.layers:
                layer = None
            if layer is not None and self._canUpdateInPlace(layer, data, layerType):
                scale = kwargs.get('scale')
                if scale is not None:
                    layer.scale = self._fitScale(scale, layer.ndim)
                layer.data = data
                existing[name] = layer
                types[name] = layerType
                self._notePadding(jobName, name, padded)
                continue
            if layer is not None:
                self._removeResultLayer(layer)
            existing[name] = self._addResultLayer(data, kwargs, layerType)
            types[name] = layerType
            self._notePadding(jobName, name, padded)
            created = True
        for name in list(existing):
            if name not in seen:
                self._removeResultLayer(existing.pop(name))
                types.pop(name, None)
                self._paddedResultLayers.pop((jobName, name), None)
        return created

    def _notePadding(self, jobName, name, extra):
        if extra > 0:
            self._paddedResultLayers[(jobName, name)] = int(extra)
        else:
            self._paddedResultLayers.pop((jobName, name), None)

    def removeResultLayers(self, jobName):
        """Remove every layer :meth:`setResultLayers` created for ``jobName``."""
        self.resultLayerTypes.pop(jobName, None)
        for key in [key for key in self._paddedResultLayers if key[0] == jobName]:
            del self._paddedResultLayers[key]
        for layer in self.resultLayers.pop(jobName, {}).values():
            self._removeResultLayer(layer)

    def resultLayerNames(self, jobName):
        """The names of the layers currently held for ``jobName``."""
        return list(self.resultLayers.get(jobName, {}))

    def _padResultLayersToNdisplay(self, ndisplay):
        replaced = {}
        before = {(job, name): layer for job, layers in self.resultLayers.items()
                  for name, layer in layers.items()}
        # The rebuild removes and adds layers: the registration panel hears of
        # the result once, when the baselines follow the new layers.
        self._suspendRegistrationTargetSignals += 1
        try:
            with self._selectionKept(replaced):
                self._padResultLayersToNdisplayImpl(ndisplay)
                for job, layers in self.resultLayers.items():
                    for name, layer in layers.items():
                        if (job, name) in before:
                            replaced[id(before[(job, name)])] = layer
        finally:
            self._suspendRegistrationTargetSignals -= 1
        self._registrationTargetsChanged()

    def _padResultLayersToNdisplayImpl(self, ndisplay):
        """Recreate image-like result layers with fewer than ``ndisplay`` dims.

        Napari cannot grow a layer's dims in place (:meth:`_recreateLiveLayer`
        says why), so the layer is rebuilt with its display properties and
        its place in the layer list carried over, exactly as a live-view
        layer is.
        """
        for jobName, layers in self.resultLayers.items():
            types = self.resultLayerTypes.get(jobName, {})
            for name, layer in list(layers.items()):
                layerType = types.get(name, 'image')
                if layerType not in self._PADDED_RESULT_LAYER_TYPES:
                    continue
                if layer not in self.napariViewer.layers:
                    continue
                data = layer.data
                if int(getattr(data, 'ndim', np.ndim(data))) >= int(ndisplay):
                    continue
                before = int(getattr(data, 'ndim', np.ndim(data)))
                data, scale = self._padToNdisplay(data, tuple(layer.scale), ndisplay)
                extra = int(data.ndim) - before
                kwargs = self._carriedLayerProperties(layer, layerType)
                kwargs['scale'] = scale
                # The new leading axes get a zero translation and an identity
                # in the affine: the layer keeps its place and its registration.
                kwargs['translate'] = pad_leading(ImageWidget._layerTranslate(layer), extra, 0.0)
                kwargs['affine'] = embed_affine_leading_axes(
                    self._layerAffineMatrix(layer), extra)
                baseline = self._layerRegistrationBaselines.pop(id(layer), None)
                viewerLayers = self.napariViewer.layers
                try:
                    index = viewerLayers.index(layer)
                except ValueError:
                    index = None
                self._removeResultLayer(layer)
                new = self._addResultLayer(data, kwargs, layerType)
                if baseline is not None:
                    self._layerRegistrationBaselines[id(new)] = (
                        weakref.ref(new),
                        embed_affine_leading_axes(baseline[1], extra),
                    )
                if index is not None:
                    try:
                        newIndex = viewerLayers.index(new)
                        if newIndex != index:
                            viewerLayers.move(newIndex, index)
                    except (AttributeError, ValueError, IndexError):
                        pass
                layers[name] = new
                self._paddedResultLayers[(jobName, name)] = (
                    self._paddedResultLayers.get((jobName, name), 0) + extra)

    def _unpadResultLayers(self):
        """Take the padding off the result layers that got it for the 3D view.

        A layer of ``n`` extra leading axes is rebuilt without them, with its
        translate, scale and affine (and a registration baseline) cut back to
        the axes it had. Layers that no longer have singleton leading axes
        (a real stack arrived meanwhile) are left alone.
        """
        replaced = {}
        before = {(job, name): layer for job, layers in self.resultLayers.items()
                  for name, layer in layers.items()}
        # The rebuild removes and adds layers: the registration panel hears of
        # the result once, when the baselines follow the new layers.
        self._suspendRegistrationTargetSignals += 1
        try:
            with self._selectionKept(replaced):
                self._unpadResultLayersImpl()
                for job, layers in self.resultLayers.items():
                    for name, layer in layers.items():
                        if (job, name) in before:
                            replaced[id(before[(job, name)])] = layer
        finally:
            self._suspendRegistrationTargetSignals -= 1
        self._registrationTargetsChanged()

    def _unpadResultLayersImpl(self):
        for (jobName, name), extra in list(self._paddedResultLayers.items()):
            layers = self.resultLayers.get(jobName, {})
            layer = layers.get(name)
            if layer is None or layer not in self.napariViewer.layers:
                del self._paddedResultLayers[(jobName, name)]
                continue
            data = layer.data
            shape = tuple(getattr(data, 'shape', np.shape(data)))
            if len(shape) <= extra or any(n != 1 for n in shape[:extra]):
                del self._paddedResultLayers[(jobName, name)]
                continue
            layerType = self.resultLayerTypes.get(jobName, {}).get(name, 'image')
            kwargs = self._carriedLayerProperties(layer, layerType)
            kwargs['scale'] = tuple(layer.scale)[extra:]
            kwargs['translate'] = tuple(self._layerTranslate(layer))[extra:]
            matrix = self._layerAffineMatrix(layer)
            baseline = self._layerRegistrationBaselines.pop(id(layer), None)
            try:
                kwargs['affine'] = strip_affine_leading_axes(matrix, extra)
            except ValueError:
                kwargs['affine'] = np.eye(int(layer.ndim) - extra + 1)
            viewerLayers = self.napariViewer.layers
            try:
                index = viewerLayers.index(layer)
            except ValueError:
                index = None
            flat = data[(0,) * extra]
            self._removeResultLayer(layer)
            new = self._addResultLayer(flat, kwargs, layerType)
            if baseline is not None:
                try:
                    self._layerRegistrationBaselines[id(new)] = (
                        weakref.ref(new), strip_affine_leading_axes(baseline[1], extra))
                except ValueError:
                    pass
            if index is not None:
                try:
                    newIndex = viewerLayers.index(new)
                    if newIndex != index:
                        viewerLayers.move(newIndex, index)
                except (AttributeError, ValueError, IndexError):
                    pass
            layers[name] = new
            del self._paddedResultLayers[(jobName, name)]

    @staticmethod
    def _carriedLayerProperties(layer, layerType):
        """The display properties and the transform a rebuilt result layer keeps:
        translate, scale and affine are the layer's own, in its own number of
        axes (a rebuild that changes the axes embeds or cuts them, see
        ``_padResultLayersToNdisplayImpl``)."""
        props = {'name': layer.name}
        for key in ('translate', 'scale'):
            value = getattr(layer, key, None)
            if value is not None:
                props[key] = tuple(float(v) for v in value)
        props['affine'] = ImageWidget._layerAffineMatrix(layer)
        for key in ('blending', 'opacity', 'visible'):
            value = getattr(layer, key, None)
            if value is not None:
                props[key] = value
        if layerType == 'image':
            colormap = getattr(getattr(layer, 'colormap', None), 'name', None)
            if colormap:
                props['colormap'] = colormap
            limits = getattr(layer, 'contrast_limits', None)
            if limits is not None:
                props['contrast_limits'] = tuple(limits)
            gamma = getattr(layer, 'gamma', None)
            if gamma is not None:
                props['gamma'] = gamma
        return props

    @staticmethod
    def _canUpdateInPlace(layer, data, layerType):
        if layerType not in ('image', 'labels', 'points'):
            return False
        ndim = int(getattr(data, 'ndim', np.ndim(data)))
        if layerType == 'points':
            return ndim == 2 and int(data.shape[1]) == int(layer.ndim)
        return ndim == int(layer.data.ndim)

    def _addResultLayer(self, data, kwargs, layerType):
        adder = getattr(self.napariViewer, self._RESULT_LAYER_ADDERS.get(layerType, 'add_image'))
        if layerType == 'image':
            kwargs.setdefault('blending', 'additive')
            kwargs.setdefault('rgb', False)
        scale = kwargs.get('scale')
        if scale is not None and layerType != 'points':
            kwargs['scale'] = self._fitScale(scale, int(getattr(data, 'ndim', np.ndim(data))))
        return adder(data, **kwargs)

    def _removeResultLayer(self, layer):
        try:
            layer.protected = False
        except AttributeError:
            pass
        try:
            self.napariViewer.layers.remove(layer)
        except ValueError:
            pass

    def getCurrentImageName(self):
        return self.napariViewer.active_layer.name

    def setSummableAxes(self, name, labels, summed=None):
        """The dimensions live layer ``name``'s frames have beyond their
        image, outermost first, and (when given) which dimensions the view
        sums, by name."""
        self.sumAxesWidget.setAxes(name, labels, summed)

    def getImage(self, name):
        """The data of ``name``'s live layer, or None when it has none."""
        layer = self.imgLayers.get(name)
        return None if layer is None else layer.data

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

    def setImage(self, name, im, scale, scanGeometry=None, axisLabels=None):
        """Show ``im`` in ``name``'s live layer, created if it has none yet.
        napari moving the sliders while it takes the frame (a rebuild, a new
        range) is not the user moving them. ``axisLabels``: what the frame's
        axes are called (one per axis of ``im``), for the viewer's sliders and
        for finding z, y and x in 3D."""
        liveLayers = self.__dict__.get('liveLayers')
        if liveLayers is None:            # a bare widget (tests): no adapter
            self._setImage(name, im, scale, scanGeometry, axisLabels)
            return
        if name not in self.imgLayers:
            liveLayers.ensure(name)
        with liveLayers.programmatic():
            self._setImage(name, im, scale, scanGeometry, axisLabels)

    def _applyAxisLabels(self, axisLabels):
        """The viewer's axis labels, the last ones ours; leading ones other
        layers have (a padded 3D frame) keep what they are. Set only on a
        change: napari redraws its sliders for each."""
        if not axisLabels:
            return
        dims = self.napariViewer.dims
        if getattr(dims, 'ndim', None) is None:
            return                      # a stub viewer without named axes
        ndim = int(dims.ndim)
        labels = tuple(str(label) for label in axisLabels)[-ndim:]
        current = tuple(str(label) for label in dims.axis_labels)
        wanted = current[:ndim - len(labels)] + labels
        if wanted != current:
            dims.axis_labels = wanted
        # In 3D z, y, x are drawn whatever order the viewer had.
        viewer3d = self.__dict__.get('viewer3d')
        if viewer3d is not None:
            viewer3d.refresh()

    def _setImage(self, name, im, scale, scanGeometry=None, axisLabels=None):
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
            self._applyAxisLabels(axisLabels)
            self._followNotScanned(name, im)
            return

        # Same-ndim update: scale-before-data is safe because the scale setter
        # accepts a tuple matching the current ndim, and the data setter then
        # uses the already-correct scale length when rebuilding the world↔layer
        # transform.
        layer.scale = scale
        layer.data = im
        self._setScanGeometry(name, scanGeometry)
        self._applyLiveSourceRegistration(name)
        self._applyAxisLabels(axisLabels)
        self._followNotScanned(name, im)

    def setTrajectoryImage(self, name, isTrajectory):
        """Whether ``name`` shows gridded trajectory images (see
        NapariLiveLayers.setTrajectoryImage)."""
        liveLayers = self.__dict__.get('liveLayers')
        if liveLayers is not None:
            liveLayers.setTrajectoryImage(name, isTrajectory)

    def _followNotScanned(self, name, im):
        """Unscanned (NaN) pixels gray: see NapariLiveLayers.followNotScanned."""
        liveLayers = self.__dict__.get('liveLayers')
        if liveLayers is not None:
            liveLayers.followNotScanned(name, im)

    def clearImage(self, name):
        self.setImage(name, np.zeros((1, 1)))

    def getImageDisplayLevels(self, name):
        layer = self.imgLayers.get(name)
        return None if layer is None else layer.contrast_limits

    def setImageDisplayLevels(self, name, minimum, maximum):
        layer = self.imgLayers.get(name)
        if layer is not None:
            layer.contrast_limits = (minimum, maximum)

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

    def setOverlayPixelScale(self, scale, detectorName=None):
        """ Push the current image layer's pixel scale to overlay ROIs so they
        render in data-pixel units aligned to the (scaled) image.

        ``scale`` is the layer scale in (..., row/Y, col/X) order; ROI axes are
        (x=col, y=row). Stored so a ROI added later (overlays attach on demand)
        picks up the right scale immediately. """
        if detectorName is not None:
            self._currentLiveName = str(detectorName)
        if scale is None or len(scale) < 2:
            return
        sx, sy = float(scale[-1]), float(scale[-2])
        self._lastOverlayScale = (sx, sy)
        for item in getattr(self, '_overlayItems', []):
            setter = getattr(item, 'setPixelScale', None)
            if setter is not None:
                setter((sx, sy))

    def getViewPreset(self):
        """The 3D presets (rendering, slice plane, perspective, axes, scale
        bar) as a :class:`Preset3D`."""
        return self.viewer3d.preset

    def setViewPreset(self, preset):
        """Take a :class:`Preset3D`; it applies in the 3D view."""
        self.viewer3d.set_preset(preset)

    def resetView(self):
        """Fit the view to the layers. In 3D the camera angles are kept: this
        runs on every new frame size, and must not snap a rotated volume back."""
        viewer3d = self.__dict__.get('viewer3d')
        if viewer3d is None:
            self.napariViewer.reset_view()
        else:
            viewer3d.reset_view()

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
        # A detector without a layer yet keeps what was asked for it, so a
        # state saved before its first frame does not forget it.
        pending = getattr(self.__dict__.get('liveLayers'), 'pendingVisibility', {})
        for detectorName, visible in pending.items():
            liveLayers[detectorName] = bool(visible)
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
                    self._setPendingVisibility(detectorName, visible)
        else:
            warnings.append('Saved live layer visibility is not a mapping; skipped.')

        layers = state.get('layers', {})
        if isinstance(layers, dict):
            for layerName, visible in layers.items():
                layer = self._findLayerByName(layerName)
                if layer is not None:
                    if id(layer) not in controlledLiveIds:
                        self._setLayerVisible(layer, visible)
                elif str(layerName).startswith('Live: '):
                    detectorName = str(layerName)[len('Live: '):]
                    # The detector-keyed entry is authoritative here too.
                    if not (isinstance(liveLayers, dict) and detectorName in liveLayers):
                        self._setPendingVisibility(detectorName, visible)
        else:
            warnings.append('Saved layer visibility is not a mapping; skipped.')

        return warnings

    def setVisibleLayers(self, detectorNames):
        """Show only the named live detector layers; a known detector without
        a layer yet gets that visibility when its layer is created."""
        visibleDetectorNames = set(detectorNames or ())
        for detectorName, layer in self.imgLayers.items():
            self._setLayerVisible(layer, detectorName in visibleDetectorNames)
        for detectorName in self.__dict__.get('_knownDetectors', ()):
            if detectorName not in self.imgLayers:
                self._setPendingVisibility(detectorName,
                                           detectorName in visibleDetectorNames)

    def _setPendingVisibility(self, detectorName, visible):
        liveLayers = self.__dict__.get('liveLayers')
        if liveLayers is not None:
            liveLayers.pendingVisibility[str(detectorName)] = bool(visible)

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
