"""The napari side of the image viewer's live layers.

The only code that creates, rebuilds, collapses, dims, removes and reorders
``Live: <detector>`` layers, and the one that keeps what napari would otherwise
take on such a change: the layer selection, the display properties, the
slider position. Also where layers napari's own buttons add are adjusted (new
points/shapes, Duplicate Layer) and where locked images are made.

*Which* detectors have a layer, and when one is stale, is decided by
:class:`~imswitch.imcontrol.model.live_layers.LiveLayerModel`; the image
controller applies its actions here through :class:`ImageWidget`, whose
public methods delegate to this class.
"""
from __future__ import annotations

import contextlib
import re
import time
import weakref

import napari
import numpy as np
from qtpy import QtCore

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.colormaps import DEFAULT_LIVE_COLORMAP, NAN_COLORMAPS
from imswitch.imcommon.view.guitools import naparitools
from imswitch.imcontrol.model.scan_frame import SCAN_GEOMETRY_METADATA_KEY

_logger = initLogger('NapariLiveLayers')

#: Layer metadata of a locked image (see :meth:`NapariLiveLayers.lock`).
LOCK_METADATA_KEY = 'imswitch_lock'
#: Layer metadata a stale live layer keeps its own opacity under.
STALE_METADATA_KEY = 'imswitch_stale_opacity'
#: Layer metadata of a live layer that was switched to a not-scanned-gray map
#: because its image has NaN: the colormap it had before.
NOT_SCANNED_METADATA_KEY = 'imswitch_not_scanned_from'
#: How much of its opacity a stale live layer keeps.
STALE_OPACITY_FACTOR = 0.5
#: Display properties carried across a rebuild, and remembered across a
#: removal, of a live layer.
DISPLAY_PROPERTIES = ('colormap', 'contrast_limits', 'gamma', 'opacity',
                      'blending', 'visible')


def _present(viewer, layer):
    return layer is not None and any(item is layer for item in viewer.layers)


@contextlib.contextmanager
def selection_kept(viewer, replaced):
    """Give the layer selection back after layers are rebuilt in the block.

    napari makes every layer it adds the selected, active one. A rebuild is
    not the user choosing a layer, so whatever was selected and active before
    stays so afterwards; a rebuilt layer is followed to its replacement
    through ``replaced`` (``id(old) -> new``, filled by the block). A layer in
    an add mode keeps its mode and, being active again, keeps the clicks.
    """
    selection = getattr(getattr(viewer, 'layers', None), 'selection', None)
    if selection is None or not hasattr(selection, 'active'):
        yield               # no napari selection to keep (a stand-in viewer)
        return
    before = list(selection)
    active = selection.active
    current = getattr(selection, '_current', None)
    try:
        yield
    finally:
        def follow(layer):
            if layer is None:
                return None
            layer = replaced.get(id(layer), layer)
            return layer if _present(viewer, layer) else None

        try:
            if active is not None and follow(active) is not None:
                selection.active = follow(active)
            else:
                selection.clear()
                selection.update(
                    layer for layer in map(follow, before) if layer is not None
                )
                if follow(current) is not None:
                    selection._current = follow(current)
        except Exception:
            pass      # a selection napari refuses is not worth a frame


def display_of(layer) -> dict:
    """The display properties of ``layer`` worth carrying to a new one."""
    props = {}
    for key in DISPLAY_PROPERTIES:
        value = getattr(layer, key, None)
        if value is None:
            continue
        if key == 'colormap':
            value = getattr(value, 'name', value)
        elif key == 'contrast_limits':
            value = tuple(float(v) for v in value)
        props[key] = value
    stale = (getattr(layer, 'metadata', None) or {}).get(STALE_METADATA_KEY)
    if stale is not None:
        props['opacity'] = stale          # its own opacity, not the dimmed one
    return props


class NapariLiveLayers(QtCore.QObject):
    """Live layers of one napari viewer (see the module docstring)."""

    #: A slider this class follows was moved by someone else (the user).
    sigUserMovedSlider = QtCore.Signal()
    #: A locked image was made: a dict with ``name``, ``detector``,
    #: ``shape``, ``nbytes`` and ``partial``.
    sigSnapshotAdded = QtCore.Signal(object)
    #: A locked image left the viewer (its name).
    sigSnapshotRemoved = QtCore.Signal(str)

    #: Names napari gives the layers of its "new points" / "new shapes"
    #: buttons (``Points``, ``Shapes [1]``, ...).
    NAPARI_NEW_LAYER_NAME = re.compile(r'(Points|Shapes)( \[\d+\])?')

    def __init__(self, host):
        """``host``: the :class:`ImageWidget` -- its viewer, its ``imgLayers``
        dict (shared, by reference) and its transform-registration hooks."""
        super().__init__()
        self._host = host
        self.viewer = host.napariViewer
        self.layers = host.imgLayers
        #: Visibility asked for a detector that has no layer yet (saved state,
        #: setVisibleLayers): applied when its layer is created.
        self.pendingVisibility = {}
        #: Display properties to give a detector's layer when it is created
        #: again (remembered at removal).
        self.rememberedDisplay = {}
        #: The colormap a detector's layer starts with (``colormap`` in the
        #: setup file); none: grayclip. A remembered colormap wins over it.
        self.defaultColormaps = {}
        #: Who decides whether a lock taken now is partial: a callable
        #: ``detector -> bool`` (the controller's model); none: never.
        self.partialOf = None
        self._snapshots = {}              # layer name -> weakref to layer
        self._programmaticDims = 0
        self._followedAxes = set()
        self._seeded = {}                 # layer name -> (layer, shape) its fast axes were put at 0 for
        self._lastDims = None
        self._adoptingMarkers = 0
        self._markerSizes = naparitools.ScreenSizedPoints(self.viewer)
        try:
            self.viewer.dims.events.current_step.connect(self._onDimsStepChanged)
        except AttributeError:
            pass
        try:
            self.viewer.layers.events.inserted.connect(self._onLayerInserted)
            self.viewer.layers.events.removed.connect(self._onLayerRemoved)
        except AttributeError:
            pass

    # -- create, rebuild, collapse, dim, remove ---------------------------------

    def ensure(self, name):
        """The live layer of ``name``, created (empty, protected) if missing,
        with its remembered display, pending visibility and registration."""
        layer = self.layers.get(name)
        if _present(self.viewer, layer):
            return layer
        props = dict(self.rememberedDisplay.pop(name, {}))
        colormap = props.pop('colormap', None)
        kwargs = dict(rgb=False, name=f'Live: {name}', blending='additive',
                      protected=True)
        for key in ('contrast_limits', 'gamma', 'opacity', 'blending'):
            if key in props:
                kwargs[key] = props[key]
        visible = self.pendingVisibility.pop(name, props.get('visible'))
        host = self._host
        host._suspendRegistrationTargetSignals += 1
        replaced = {}
        try:
            with selection_kept(self.viewer, replaced), self.programmatic():
                configured = self.defaultColormaps.get(name)
                configured = configured.strip() if isinstance(configured, str) else ''
                for candidate in (colormap, configured or None, DEFAULT_LIVE_COLORMAP):
                    if candidate is None:
                        continue
                    try:
                        layer = self.viewer.add_image(np.zeros((1, 1)),
                                                      colormap=candidate, **kwargs)
                        break
                    except (KeyError, ValueError):
                        if candidate == configured:
                            # A typo in the setup file must not stop the viewer.
                            _logger.warning(
                                f'Detector "{name}": unknown colormap "{configured}" in '
                                f'the setup file; using "{DEFAULT_LIVE_COLORMAP}".')
                        continue
                if visible is not None:
                    try:
                        layer.visible = bool(visible)
                    except AttributeError:
                        pass
                self.layers[name] = layer
                host._applyLiveSourceRegistration(name)
        finally:
            host._suspendRegistrationTargetSignals -= 1
        host._registrationTargetsChanged()
        return layer

    def setTrajectoryImage(self, name, isTrajectory):
        """Whether ``name``'s frames are gridded trajectory images (the
        detector says so): only those switch to the not-scanned-gray map."""
        names = self.__dict__.setdefault('trajectoryNames', set())
        if isTrajectory:
            names.add(name)
        else:
            names.discard(name)

    def followNotScanned(self, name, im):
        """Show pixels nothing was measured in (NaN, as in a trajectory image
        gridded onto a whole field) gray: a trajectory image's live layer on its
        default colormap (or ``hot``) whose image has NaN is switched to the map
        that is the same with NaN gray, and back when a frame without NaN, or
        one that is no trajectory's, arrives. Other images (a TTL-gated raster
        has NaN too) keep their map. A colormap the user chose is left alone,
        and the data never changes."""
        layer = self.layers.get(name)
        if not _present(self.viewer, layer) or not isinstance(im, np.ndarray) \
                or im.dtype.kind != 'f':
            return
        current = getattr(getattr(layer, 'colormap', None), 'name', None)
        metadata = getattr(layer, 'metadata', None)
        if metadata is None:
            return
        previous = metadata.get(NOT_SCANNED_METADATA_KEY)
        hasNan = (name in self.__dict__.get('trajectoryNames', ())
                  and bool(np.isnan(im).any()))
        try:
            if hasNan and current in self._plainColormaps(name):
                target = next((n for n, base in NAN_COLORMAPS.items() if base == 'hot'), None)
                if target:
                    metadata[NOT_SCANNED_METADATA_KEY] = current
                    with self.programmatic():
                        layer.colormap = target
            elif not hasNan and previous is not None:
                metadata.pop(NOT_SCANNED_METADATA_KEY, None)
                if current in NAN_COLORMAPS:
                    with self.programmatic():
                        layer.colormap = previous
        except (KeyError, ValueError):
            metadata.pop(NOT_SCANNED_METADATA_KEY, None)  # map unknown here: keep what is shown

    def _plainColormaps(self, name):
        configured = self.defaultColormaps.get(name)
        configured = configured.strip() if isinstance(configured, str) else ''
        return {DEFAULT_LIVE_COLORMAP, 'hot', configured} - {''}

    def rebuild(self, name, im, scale):
        """Replace ``name``'s layer by one of ``im``'s dimensionality.

        napari cannot change a layer's ndim in place (the scale setter
        refuses a longer tuple; the data setter fires events against the old
        affine). The new layer keeps the display properties, the place in the
        layer list, the stale mark and the layer selection.
        """
        old = self.layers[name]
        viewerLayers = self.viewer.layers
        try:
            index = viewerLayers.index(old)
        except ValueError:
            index = None
        props = display_of(old)
        kwargs = dict(name=old.name, rgb=False, scale=scale, protected=True,
                      colormap=props.get('colormap'),
                      contrast_limits=props.get('contrast_limits'),
                      blending=props.get('blending', 'additive'))
        for key in ('gamma',):
            if key in props:
                kwargs[key] = props[key]
        if getattr(old, 'opacity', None) is not None:
            kwargs['opacity'] = old.opacity
        stale = (getattr(old, 'metadata', None) or {}).get(STALE_METADATA_KEY)
        notScannedFrom = (getattr(old, 'metadata', None) or {}).get(NOT_SCANNED_METADATA_KEY)
        host = self._host
        host._suspendRegistrationTargetSignals += 1
        replaced = {}
        try:
            with selection_kept(self.viewer, replaced), self.programmatic():
                host._removeProtectedLayer(old)
                new = self.viewer.add_image(im, **{k: v for k, v in kwargs.items()
                                                    if v is not None})
                replaced[id(old)] = new
                try:
                    new.visible = old.visible
                except AttributeError:
                    pass
                if stale is not None:
                    new.metadata[STALE_METADATA_KEY] = stale
                if notScannedFrom is not None:
                    new.metadata[NOT_SCANNED_METADATA_KEY] = notScannedFrom
                if index is not None:
                    self._moveTo(new, index)
                self.layers[name] = new
                host._applyLiveSourceRegistration(name)
        finally:
            host._suspendRegistrationTargetSignals -= 1
        host._registrationTargetsChanged()
        return new

    def collapse(self, name):
        """Reduce ``name``'s layer to the 2-D plane it shows now.

        For a detector left out of a scan: its stack from an earlier scan
        would otherwise stay, and keep the viewer's slider. The plane's pixels
        are copied (the detector may reuse its buffer), the layer is rebuilt
        at 2-D with its display settings, and its scan geometry is cleared.
        Returns ``(old shape, plane index)``, or None when there is no stack.
        """
        layer = self.layers.get(name)
        if not _present(self.viewer, layer):
            return None
        data = layer.data
        shape = tuple(np.shape(data))
        lead = len(shape) - 2
        if lead <= 0 or all(size == 1 for size in shape[:lead]):
            return None
        index = self.shownIndex(layer)
        plane = np.array(np.asarray(data)[tuple(index)], copy=True)
        scale = tuple(float(v) for v in layer.scale)
        self._host.setImage(name, plane, scale[-2:], scanGeometry=None)
        return shape, tuple(index)

    def shownIndex(self, layer):
        """The index of the plane ``layer`` shows, in its leading axes."""
        data = layer.data
        shape = tuple(np.shape(data))
        lead = len(shape) - 2
        dims = self.viewer.dims
        offset = int(dims.ndim) - len(shape)
        scale = tuple(float(v) for v in layer.scale)
        translate = tuple(float(v) for v in getattr(layer, 'translate', (0.0,) * len(shape)))
        index = []
        for k in range(max(0, lead)):
            axis = offset + k
            try:
                position = (float(dims.point[axis]) - translate[k]) / (scale[k] or 1.0)
            except (IndexError, TypeError):
                position = 0.0
            index.append(int(min(max(round(position), 0), shape[k] - 1)))
        return tuple(index)

    def markStale(self, name, stale=True):
        """Dim ``name``'s layer to :data:`STALE_OPACITY_FACTOR` of its opacity
        (stale), or give it its opacity back. The name stays ``Live: <det>``:
        everything that finds the layer does so by that name."""
        layer = self.layers.get(name)
        if not _present(self.viewer, layer) or getattr(layer, 'metadata', None) is None:
            return
        own = layer.metadata.get(STALE_METADATA_KEY)
        if stale and own is None:
            layer.metadata[STALE_METADATA_KEY] = float(layer.opacity)
            layer.opacity = float(layer.opacity) * STALE_OPACITY_FACTOR
        elif not stale and own is not None:
            layer.metadata.pop(STALE_METADATA_KEY, None)
            layer.opacity = float(own)

    def isStale(self, name):
        layer = self.layers.get(name)
        return layer is not None and STALE_METADATA_KEY in (getattr(layer, 'metadata', None) or {})

    def remove(self, name):
        """Delete ``name``'s live layer; its display properties are
        remembered for when it is created again. Returns them."""
        layer = self.layers.pop(name, None)
        self._seeded.pop(name, None)
        if layer is None:
            return {}
        props = display_of(layer)
        self.rememberedDisplay[name] = props
        host = self._host
        host._suspendRegistrationTargetSignals += 1
        try:
            with self.programmatic():
                host._removeProtectedLayer(layer)
        finally:
            host._suspendRegistrationTargetSignals -= 1
        host._registrationTargetsChanged()
        return props

    def _moveTo(self, layer, index):
        viewerLayers = self.viewer.layers
        try:
            current = viewerLayers.index(layer)
            if current != index:
                viewerLayers.move(current, index)
        except (ValueError, IndexError):
            pass

    # -- the slider position -------------------------------------------------------

    @contextlib.contextmanager
    def programmatic(self):
        """Slider changes inside the block are not the user's."""
        self._programmaticDims += 1
        try:
            yield
        finally:
            self._programmaticDims -= 1
            self._lastDims = self._dimsState()

    def _dimsState(self):
        dims = self.viewer.dims
        try:
            return tuple(dims.nsteps), tuple(dims.current_step)
        except (AttributeError, TypeError):
            return None

    def resetFollowedAxes(self):
        self._followedAxes = set()

    def _onDimsStepChanged(self, event=None):
        """A followed slider moved by the user: :attr:`sigUserMovedSlider`.

        A change that comes with a change of the axes' ranges (a layer added,
        rebuilt or reshaped) is napari placing the sliders, and a change made
        in :meth:`programmatic` is ours."""
        state = self._dimsState()
        previous, self._lastDims = self._lastDims, state
        if self._programmaticDims or previous is None or state is None:
            return
        if previous[0] != state[0]:
            return
        moved = {axis for axis, (a, b) in enumerate(zip(previous[1], state[1])) if a != b}
        if moved & self._followedAxes:
            self.sigUserMovedSlider.emit()

    def showPlane(self, name, index):
        """Put the sliders of ``name``'s leading axes on ``index``.

        An entry that is None is an axis that advances faster than an image
        is completed (line steps): it is never followed. Its slider goes to
        the first step once per layer and shape (napari opens a new axis on
        its middle) and is the user's after that. A slider already on its
        plane is not set again."""
        if index is None:
            return
        layer = self.layers.get(name)
        if not _present(self.viewer, layer):
            return
        ndim = int(np.ndim(layer.data))
        lead = ndim - 2
        index = tuple(None if i is None else int(i) for i in index)
        if len(index) > lead:
            return
        index = (0,) * (lead - len(index)) + index          # padded for 3D display
        dims = self.viewer.dims
        if not hasattr(dims, 'set_point'):
            return                    # a stand-in viewer without sliders
        offset = int(dims.ndim) - ndim
        scale = tuple(float(v) for v in layer.scale)
        translate = tuple(float(v) for v in getattr(layer, 'translate', (0.0,) * ndim))
        displayed = set(dims.displayed)
        seedKey = (layer, tuple(np.shape(layer.data)))
        seed = self._seeded.get(name)
        seeding = seed is None or seed[0] is not seedKey[0] or seed[1] != seedKey[1]
        self._seeded[name] = seedKey
        with self.programmatic():
            for k, i in enumerate(index):
                axis = offset + k
                if axis < 0 or axis in displayed:
                    continue
                if i is None:
                    if seeding and not np.isclose(dims.point[axis], translate[k]):
                        dims.set_point(axis, translate[k])
                    continue
                self._followedAxes.add(axis)
                world = translate[k] + i * scale[k]
                if not np.isclose(dims.point[axis], world):
                    dims.set_point(axis, world)

    # -- locked images ------------------------------------------------------------

    def lock(self, name, *, partial=False):
        """Keep a copy of ``name``'s live image as a layer of its own.

        Named ``<det> (locked HH:MM:SS)``; scale, translate, scan geometry,
        colormap, levels and gamma copied; placed just under the live layer,
        hidden and translucent (shown together with the live layer, the live
        image is added over it -- live layers blend additively), the
        selection left where it was. ``partial``: the image was still being
        filled by a scan; the metadata says so. Unprotected: delete it like
        any layer. Returns the new layer, or None without a live image.
        """
        live = self.layers.get(name)
        if not _present(self.viewer, live):
            return None
        data = np.array(np.asarray(live.data), copy=True)
        if data.size <= 1:
            return None
        props = display_of(live)
        stamp = time.strftime('%H:%M:%S')
        metadata = {
            LOCK_METADATA_KEY: {
                'detector': str(name), 'taken': time.strftime('%Y-%m-%dT%H:%M:%S'),
                'partial': bool(partial), 'shape': tuple(data.shape),
            },
        }
        geometry = (getattr(live, 'metadata', None) or {}).get(SCAN_GEOMETRY_METADATA_KEY)
        if geometry is not None:
            metadata[SCAN_GEOMETRY_METADATA_KEY] = geometry
        replaced = {}
        with selection_kept(self.viewer, replaced), self.programmatic():
            layer = self.viewer.add_image(
                data, name=f'{name} (locked {stamp})', rgb=False,
                scale=tuple(live.scale), translate=tuple(live.translate),
                colormap=props.get('colormap'),
                contrast_limits=props.get('contrast_limits'),
                gamma=props.get('gamma', 1.0), blending='translucent',
                metadata=metadata, visible=False,
            )
            layer.protected = False
            self._placeUnder(layer, live)
        self._registerSnapshot(layer, name, data, partial)
        return layer

    def _registerSnapshot(self, layer, detector, data, partial):
        self._snapshots[layer.name] = weakref.ref(layer)
        self.sigSnapshotAdded.emit({
            'name': layer.name, 'detector': str(detector),
            'shape': tuple(np.shape(data)), 'nbytes': int(np.asarray(data).nbytes),
            'partial': bool(partial),
        })

    def _placeUnder(self, layer, live):
        viewerLayers = self.viewer.layers
        try:
            index, liveIndex = viewerLayers.index(layer), viewerLayers.index(live)
            if index > liveIndex:
                viewerLayers.move(index, liveIndex)
        except (ValueError, IndexError):
            pass

    def snapshots(self):
        """The locked images in the viewer: one dict each, oldest first."""
        out = []
        for name, ref in list(self._snapshots.items()):
            layer = ref()
            if not _present(self.viewer, layer):
                continue
            info = dict(layer.metadata.get(LOCK_METADATA_KEY, {}))
            info['name'] = layer.name
            out.append(info)
        return out

    def removeSnapshot(self, name):
        ref = self._snapshots.get(str(name))
        layer = ref() if ref is not None else None
        if not _present(self.viewer, layer):
            return False
        self.viewer.layers.remove(layer)
        return True

    def _onLayerRemoved(self, event):
        layer = getattr(event, 'value', None)
        for name, ref in list(self._snapshots.items()):
            if ref() is layer:
                del self._snapshots[name]
                self.sigSnapshotRemoved.emit(name)

    # -- layers napari's own buttons add ----------------------------------------------

    def _onLayerInserted(self, event):
        layer = getattr(event, 'value', None)
        if layer is None or self._adoptingMarkers:
            return
        if self._isNewMarkersLayer(layer):
            self._fitMarkersLayer(layer)
            return
        liveName = self._duplicatedLiveName(layer)
        if liveName is not None:
            self._lockDuplicate(layer, liveName)

    def _duplicatedLiveName(self, layer):
        """The detector whose live layer ``layer`` is napari's duplicate of,
        else None (napari records the original as ``source.parent`` and names
        the copy ``<name> copy``)."""
        if not isinstance(layer, napari.layers.Image):
            return None
        parent = getattr(getattr(layer, 'source', None), 'parent', None)
        if callable(parent):
            parent = parent()
        if parent is None:
            return None
        for name, live in self.layers.items():
            if live is parent:
                if str(layer.name).startswith(f'{live.name} copy'):
                    return name
                return None
        return None

    def _lockDuplicate(self, layer, liveName):
        """napari's Duplicate Layer on a live layer makes a locked image, as
        Lock image does: napari's copy sat on top of the live layer with its
        additive blending and took the selection."""
        selection = self.viewer.layers.selection
        before = [item for item in selection if item is not layer]
        active = selection.active if selection.active is not layer else None
        partial = bool(self.partialOf(liveName)) if callable(self.partialOf) else False
        try:
            layer.name = f'{liveName} (locked {time.strftime("%H:%M:%S")})'
            layer.protected = False
            layer.blending = 'translucent'
            layer.visible = False
            layer.metadata[LOCK_METADATA_KEY] = {
                'detector': str(liveName), 'taken': time.strftime('%Y-%m-%dT%H:%M:%S'),
                'partial': partial, 'shape': tuple(np.shape(layer.data)),
            }
        except Exception:
            pass
        self._registerSnapshot(layer, liveName, layer.data, partial)
        ref = weakref.ref(layer)
        QtCore.QTimer.singleShot(
            0, lambda: self._placeDuplicate(ref, liveName, before, active)
        )

    def _placeDuplicate(self, ref, liveName, before, active):
        layer = ref()
        live = self.layers.get(liveName)
        if not _present(self.viewer, layer):
            return
        try:
            if _present(self.viewer, live):
                self._placeUnder(layer, live)
            selection = self.viewer.layers.selection
            if active is not None and _present(self.viewer, active):
                selection.active = active
            elif before:
                selection.clear()
                selection.update(item for item in before if _present(self.viewer, item))
        except Exception:
            pass

    def _isNewMarkersLayer(self, layer):
        """An empty Points or Shapes layer under napari's default name, made
        from nothing (a duplicate or a conversion has a source parent)."""
        if not isinstance(layer, (napari.layers.Points, napari.layers.Shapes)):
            return False
        if not self.NAPARI_NEW_LAYER_NAME.fullmatch(str(getattr(layer, 'name', ''))):
            return False
        try:
            if len(layer.data):
                return False
        except TypeError:
            return False
        parent = getattr(getattr(layer, 'source', None), 'parent', None)
        return parent is None

    def _markersReference(self):
        """The image a new markers layer is drawn on: the image layer that was
        active when it was added (what napari's button took its scale from),
        else the current detector's live layer, else the first visible live
        layer with an image in it."""
        layers = self.viewer.layers

        def hasImage(layer):
            return int(np.prod(np.shape(getattr(layer, 'data', ())))) > 1

        active = getattr(layers.selection, 'active', None)
        if isinstance(active, napari.layers.Image) and _present(self.viewer, active):
            return active
        current = self.layers.get(getattr(self._host, '_currentLiveName', None))
        if _present(self.viewer, current) and hasImage(current):
            return current
        for layer in self.layers.values():
            if _present(self.viewer, layer) and getattr(layer, 'visible', True) and hasImage(layer):
                return layer
        return None

    def _markersPlacement(self):
        """``(ndim, scale, translate)`` for a new markers layer: the displayed
        plane's dimensionality, at the reference image's scale and offset."""
        ndim = max(2, self._host._ndisplay())
        reference = self._markersReference()
        scale, translate = [1.0] * ndim, [0.0] * ndim
        if reference is not None:
            refScale = [float(v) for v in tuple(reference.scale)]
            refTranslate = [float(v) for v in tuple(reference.translate)]
            for k in range(1, min(ndim, len(refScale)) + 1):
                scale[-k] = refScale[-k]
                translate[-k] = refTranslate[-k]
        return ndim, tuple(scale), tuple(translate)

    def _fitMarkersLayer(self, layer):
        """Fit an empty layer from napari's new points/shapes button to the
        image it is drawn on: the displayed plane's dimensionality, the
        image's scale, points a few screen pixels across (kept so on zoom).
        A layer of the wrong dimensionality is replaced, on the next event-
        loop turn, by an equal empty layer under the same name and place
        (napari fixes ``ndim`` at creation); a script holding the original
        object of an unnamed empty layer would be left with a removed one."""
        ndim, scale, translate = self._markersPlacement()
        if int(layer.ndim) == ndim:
            self._styleMarkersLayer(layer, scale, translate)
            return
        ref = weakref.ref(layer)
        placement = (ndim, scale, translate)
        QtCore.QTimer.singleShot(0, lambda: self._replaceMarkersLayer(ref, placement))

    def _styleMarkersLayer(self, layer, scale, translate):
        try:
            layer.scale = scale
            layer.translate = translate
        except Exception:
            pass
        if isinstance(layer, napari.layers.Points):
            self._markerSizes.add(layer)
        else:
            try:
                layer.current_edge_width = naparitools.screenPointSize(self.viewer, layer, 2)
            except Exception:
                pass

    def _replaceMarkersLayer(self, ref, placement):
        layer = ref()
        layers = self.viewer.layers
        if not _present(self.viewer, layer):
            return
        try:
            if len(layer.data):
                return             # something was drawn already: leave it
        except TypeError:
            return
        ndim, scale, translate = placement
        selection = layers.selection
        wasActive = selection.active is layer
        index = layers.index(layer)
        mode = getattr(layer, 'mode', None)
        add = (self.viewer.add_points if isinstance(layer, napari.layers.Points)
               else self.viewer.add_shapes)
        self._adoptingMarkers += 1
        try:
            layers.remove(layer)
            new = add(ndim=ndim, scale=scale, translate=translate, name=layer.name)
            self._moveTo(new, index)
        finally:
            self._adoptingMarkers -= 1
        self._styleMarkersLayer(new, scale, translate)
        if mode is not None:
            try:
                new.mode = mode
            except Exception:
                pass
        if wasActive:
            selection.active = new
