"""Focus mode in the 3D view of a napari viewer (ImProcess, ImControl live).

What lies further than a radius from the view's centre (``camera.center``,
the point the 3D view rotates about) is faded to an outside opacity. Panning
moves the centre, and the faded region follows it. A double-click on a
structure in 3D makes it the centre.

How the fading is drawn: an image volume's ray caster reads every voxel
through one sampling function (vispy's ``$get_data``). :class:`ViewFocus`
wraps that function on the layer's volume visual, so each sample is weighted
by :func:`imcommon.model.view_focus.focus_weight` of its distance from the
centre, on the GPU. Nothing in the layer's data changes: saving, exports and
measurements see the data as it is. The weight pulls a value towards the low
contrast limit, so in MIP, attenuated MIP, average and translucent rendering
the structures outside the region dim towards the background. Values are
scaled, so what is seen also depends on gamma and the colormap (with gamma 2
an outside opacity of 15 % reads as about 2 %). Iso rendering removes what
falls below its threshold instead of fading it. Minimum projection and
additive rendering are left unfaded: a scaled value inverts the first and
the second sums the dimmed values back up.

Distances are in world units. The data-to-world map of the displayed axes
goes to the shader as a metric, so an anisotropic z step or an affine
counts.

What is not faded, by design or for now:

* label layers: their colours are looked up by value, so a faded value would
  be another label's colour;
* image layers drawn as a minimum projection or additively (see above);
* point, shape, vector and track layers;
* napari-storm's layers, which have storm's own focus mode;
* the 2D view.

The geometry is :mod:`imswitch.imcommon.model.view_focus` (after napari-storm
and smlm-view3d, BSD 3-Clause).
"""
from __future__ import annotations

import logging
import types
import weakref
from typing import Optional

import numpy as np

from imswitch.imcommon.model.view_focus import (
    DEFAULT_OUTSIDE_OPACITY,
    FOCUS_EDGE_FRACTION,
    brightest_along_ray,
    default_radius,
    world_offset_matrix,
)

_log = logging.getLogger(__name__)

#: How long the centre's dot stays after the camera stops, in milliseconds.
MARKER_LINGER_MS = 700

#: The sampler that replaces ``$get_data``: the original sample, its value
#: pulled towards the low contrast limit by the focus weight.
FOCUS_SAMPLER = """
vec4 focus_sample(vec3 loc) {
    vec4 color = $inner(loc);
    // Data index of this sample, (x, y, z), at full resolution: the texture
    // voxel, times the level's downsampling (napari's tile2data: i -> i * f).
    vec3 offset = (loc * $data_shape - 0.5) * $level - $center;
    float distance = sqrt(max(dot(offset, $metric * offset), 0.0));
    float over = (distance - $radius) / $edge;
    float weight = mix(1.0, $floor, smoothstep(0.0, 1.0, clamp(over, 0.0, 1.0)));
    color.r = $low + (color.r - $low) * weight;
    return color;
}
"""


#: Renderings in which a scaled value does not read as faded.
UNFADED_RENDERINGS = ('minip', 'additive')

try:
    from napari.components._viewer_mouse_bindings import double_click_to_zoom as _NAPARI_ZOOM
except ImportError:         # an older or newer napari: nothing to take over
    _NAPARI_ZOOM = None


def is_focusable(layer) -> bool:
    """A layer focus mode fades: an image volume, not RGB, not napari-storm's,
    not drawn as a minimum projection or additively."""
    if type(layer).__name__ != 'Image' or getattr(layer, 'rgb', False):
        return False
    if str(getattr(layer, 'rendering', '')) in UNFADED_RENDERINGS:
        return False
    if getattr(layer, 'ndim', 0) < 3:
        return False
    metadata = getattr(layer, 'metadata', None) or {}
    return not any(str(key).startswith('napari_storm') for key in metadata)


def _volume_node(viewer, layer):
    """The vispy volume visual that draws ``layer``, or None."""
    try:
        canvas = viewer.window._qt_viewer.canvas
        visual = canvas.layer_to_visual[layer]
    except (AttributeError, KeyError, TypeError):
        return None
    node = getattr(visual, 'node', None)
    if node is None or not hasattr(node, '_build_interpolation'):
        return None
    if not hasattr(node, 'shared_program'):
        return None
    return node


def center_world_full(viewer) -> Optional[np.ndarray]:
    """The camera centre as a full world point (all of the viewer's axes):
    the displayed axes from ``camera.center``, the others from the sliders."""
    try:
        point = np.asarray(viewer.dims.point, dtype=float).copy()
        displayed = [int(a) for a in viewer.dims.displayed]
        center = np.asarray(viewer.camera.center, dtype=float)[-len(displayed):]
    except (AttributeError, TypeError, ValueError):
        return None
    if len(center) != len(displayed):
        return None
    point[displayed] = center
    return point


class _LayerGeometry:
    """What the shader needs of one layer: the displayed axes, the shape of
    the texture drawn, the downsampling from that texture to full-resolution
    data indices, and the world metric of a data offset."""

    def __init__(self, layer, node=None):
        displayed = [int(a) for a in layer._slice_input.displayed]
        if len(displayed) != 3:
            raise ValueError('focus mode needs three displayed axes')
        self.displayed = displayed
        # The level shown (a multiscale volume shows a coarse level in 3D).
        level = np.ones(3)
        factors = getattr(layer, 'downsample_factors', None)
        if factors is not None and getattr(layer, 'multiscale', False):
            level = np.asarray(factors[int(layer.data_level)], dtype=float)[displayed]
        raw_shape = None
        try:
            raw_shape = np.asarray(np.shape(layer._slice.image.raw), dtype=float)
        except AttributeError:
            raw_shape = None
        texture_shape = None
        last = getattr(node, '_last_data', None) if node is not None else None
        if last is not None and np.ndim(last) >= 3:
            texture_shape = np.asarray(np.shape(last)[:3], dtype=float)
        if texture_shape is None:
            shapes = getattr(layer, 'level_shapes', None)
            full = np.asarray(shapes[0] if shapes is not None else layer.data.shape, dtype=float)
            texture_shape = full[displayed] / level
        # A texture smaller than the level (too large for the card) is a
        # strided copy of it: one more factor.
        if raw_shape is not None and len(raw_shape) == 3:
            level = level * np.maximum(np.round(raw_shape / texture_shape), 1.0)
        self.texture_shape_zyx = texture_shape
        self.level_zyx = level
        linear = np.asarray(layer._data_to_world.linear_matrix, dtype=float)[:, displayed]
        # dist^2 = v^T (M^T M) v for an offset v of the displayed data axes.
        self.metric_xyz = world_offset_matrix(linear.T @ linear)

    def center_data_zyx(self, layer, center_world) -> np.ndarray:
        data = np.asarray(layer.world_to_data(center_world), dtype=float)
        return data[self.displayed]


class ViewFocus:
    """Focus mode of one napari viewer.

    ``radius`` is in world units; None means :func:`default_radius` of the
    layers in view, taken when focus mode is switched on.
    """

    def __init__(self, viewer):
        self.viewer = viewer
        self.enabled = False
        self.radius: Optional[float] = None
        self.outside_opacity = DEFAULT_OUTSIDE_OPACITY
        self._effectiveRadius: Optional[float] = None
        #: Layer -> its focus sampler (a vispy Function); the layers faded now.
        self._samplers = weakref.WeakKeyDictionary()
        #: Layer -> the volume node its sampler was put on (to take it off).
        self._nodes = weakref.WeakKeyDictionary()
        self._pickWarned = False
        self._layerEvents = weakref.WeakSet()
        self._marker = None
        self._zoomRemoved = False
        self.onChanged = []
        try:
            viewer.camera.events.center.connect(self._onCamera)
            viewer.camera.events.angles.connect(self._onCameraMoved)
            viewer.camera.events.zoom.connect(self._onCameraMoved)
            viewer.dims.events.ndisplay.connect(self._onNdisplay)
            viewer.dims.events.point.connect(self._onCamera)
            viewer.layers.events.inserted.connect(self._onLayersChanged)
            viewer.layers.events.removed.connect(self._onLayersChanged)
        except AttributeError:          # a stub viewer without events
            pass

    # -- state ---------------------------------------------------------------

    @property
    def in3d(self) -> bool:
        try:
            return int(self.viewer.dims.ndisplay) == 3
        except (AttributeError, TypeError, ValueError):
            return False

    @property
    def effective_radius(self) -> Optional[float]:
        """The radius in use: the user's, or the one taken from the data."""
        return self.radius if self.radius else self._effectiveRadius

    def set_focus(self, enabled=None, radius=..., outside_opacity=None) -> None:
        """Change focus mode; anything not given keeps its value.
        ``radius=None`` means "from the data in view"."""
        if enabled is not None:
            self.enabled = bool(enabled)
        if radius is not ...:
            self.radius = float(radius) if radius else None
        if outside_opacity is not None:
            if not 0.0 <= float(outside_opacity) <= 1.0:
                raise ValueError('the outside opacity must lie between 0 and 1')
            self.outside_opacity = float(outside_opacity)
        self.apply()
        for callback in list(self.onChanged):
            callback(self)

    def _extent_world(self):
        """The world extent of the focusable layers, displayed axes only."""
        lows, highs = [], []
        # The axes the 3D view shows (or would show, from 2D).
        displayed = [int(a) for a in tuple(getattr(self.viewer.dims, 'order', ()))[-3:]]
        for layer in self._layers():
            try:
                extent = np.asarray(layer.extent.world, dtype=float)
            except (AttributeError, TypeError, ValueError):
                continue
            offset = int(self.viewer.dims.ndim) - extent.shape[1]
            cols = [a - offset for a in displayed if a - offset >= 0]
            if len(cols) != 3:
                continue
            lows.append(extent[0, cols])
            highs.append(extent[1, cols])
        if not lows:
            return None
        return [np.min(lows, axis=0), np.max(highs, axis=0)]

    def _layers(self):
        return [layer for layer in getattr(self.viewer, 'layers', ())
                if is_focusable(layer) and getattr(layer, 'visible', True)]

    # -- drawing -------------------------------------------------------------

    def apply(self) -> None:
        """Fade the focusable layers now (focus on, in 3D), or stop."""
        if self.enabled and not self.radius:
            # From the data in view, again each time: a first layer may come
            # after focus was switched on, or a much larger one replace it.
            self._effectiveRadius = default_radius(self._extent_world())
        want = self.enabled and self.in3d and bool(self.effective_radius)
        if not want:
            for layer in list(self._samplers.keys()):
                self._uninstall(layer)
            self._restore_zoom()
            return
        self._take_double_click()
        current = set(self._layers())
        for layer in list(self._samplers.keys()):
            if layer not in current:
                self._uninstall(layer)
        center = center_world_full(self.viewer)
        for layer in current:
            self._follow_layer(layer)
            try:
                self._install(layer)
                self._update(layer, center)
            except Exception:       # a napari internal changed: no fading,
                _log.exception('Focus mode cannot fade layer %r', getattr(layer, 'name', layer))
                self._uninstall(layer)

    def _install(self, layer) -> None:
        if layer in self._samplers:
            return
        node = _volume_node(self.viewer, layer)
        if node is None:
            return
        from vispy.visuals.shaders import Function, Variable

        sampler = Function(FOCUS_SAMPLER)
        for name, glsl in (('data_shape', 'vec3'), ('level', 'vec3'), ('center', 'vec3'),
                           ('metric', 'mat3'),
                           ('radius', 'float'), ('edge', 'float'), ('floor', 'float'),
                           ('low', 'float')):
            sampler[name] = Variable(f'uniform {glsl} u_focus_{name}')
        self._samplers[layer] = sampler

        # vispy rebuilds $get_data when the rendering or the interpolation
        # changes; the sampler goes back around the new lookup each time.
        original = type(node)._build_interpolation
        focus = self

        def _build_interpolation(visual):
            original(visual)
            wrapper = focus._samplers.get(layer)
            if wrapper is not None:
                wrapper['inner'] = visual._data_lookup_fn
                visual.shared_program.frag['get_data'] = wrapper

        node.unfreeze()
        node._build_interpolation = types.MethodType(_build_interpolation, node)
        node.freeze()
        self._nodes[layer] = weakref.ref(node)
        node._need_interpolation_update = True
        node.update()

    def _uninstall(self, layer) -> None:
        self._samplers.pop(layer, None)
        ref = self._nodes.pop(layer, None)
        # The node the sampler was put on: napari may have swapped the
        # layer's visual (2D) or dropped the layer since.
        node = ref() if ref is not None else _volume_node(self.viewer, layer)
        if node is None:
            return
        if '_build_interpolation' in getattr(node, '__dict__', {}):
            node.unfreeze()
            del node._build_interpolation
            node.freeze()
        node._need_interpolation_update = True
        node.update()

    def _update(self, layer, center_world) -> None:
        sampler = self._samplers.get(layer)
        node = _volume_node(self.viewer, layer)
        if sampler is None or node is None or center_world is None:
            return
        geometry = _LayerGeometry(layer, node)
        radius = float(self.effective_radius)
        center_xyz = geometry.center_data_zyx(layer, center_world)[::-1]
        try:
            low = float(node._texture.clim_normalized[0])
        except (AttributeError, IndexError, TypeError):
            low = 0.0
        sampler['data_shape'].value = tuple(float(v) for v in geometry.texture_shape_zyx[::-1])
        sampler['level'].value = tuple(float(v) for v in geometry.level_zyx[::-1])
        sampler['center'].value = tuple(float(v) for v in center_xyz)
        sampler['metric'].value = geometry.metric_xyz.astype(np.float32)
        sampler['radius'].value = radius
        sampler['edge'].value = max(radius * FOCUS_EDGE_FRACTION, 1e-9)
        sampler['floor'].value = float(self.outside_opacity)
        sampler['low'].value = low
        node.update()

    def _follow_layer(self, layer) -> None:
        """Layer changes that move or rescale it, or change its contrast."""
        if layer in self._layerEvents:
            return
        self._layerEvents.add(layer)
        for name in ('contrast_limits', 'scale', 'translate', 'affine', 'rotate',
                     'data', 'visible', 'rendering', 'interpolation3d'):
            emitter = getattr(layer.events, name, None)
            if emitter is not None:
                emitter.connect(self._onLayerChanged)

    # -- events --------------------------------------------------------------

    def _onCamera(self, event=None) -> None:
        if self.enabled and self.in3d:
            center = center_world_full(self.viewer)
            for layer in list(self._samplers.keys()):
                try:
                    self._update(layer, center)
                except Exception:
                    _log.exception('Focus mode update failed')
            self._onCameraMoved()

    def _onCameraMoved(self, event=None) -> None:
        if self.enabled and self.in3d:
            marker = self._get_marker()
            if marker is not None:
                marker.flash()

    def _onNdisplay(self, event=None) -> None:
        self.apply()

    def _onLayersChanged(self, event=None) -> None:
        if self.enabled:
            self.apply()

    def _onLayerChanged(self, event=None) -> None:
        if self.enabled:
            self.apply()

    # -- picking the centre --------------------------------------------------

    def pick_center(self, position_world, view_direction_world) -> Optional[tuple]:
        """The world point of the brightest voxel along the line through
        ``position_world`` (a full world point) along ``view_direction_world``
        (full world vector), over the focusable layers; None if none is hit."""
        best, best_value = None, -np.inf
        for layer in self._layers():
            try:
                hit = self._pick_in_layer(layer, position_world, view_direction_world)
            except Exception:
                if not self._pickWarned:
                    self._pickWarned = True
                    _log.warning('Focus mode cannot pick in %r; double-click does nothing there',
                                 getattr(layer, 'name', layer), exc_info=True)
                continue
            if hit is not None and hit[1] > best_value:
                best, best_value = hit[0], hit[1]
        return best

    def _pick_in_layer(self, layer, position_world, direction_world):
        geometry = _LayerGeometry(layer)
        volume = np.asarray(layer._slice.image.raw)
        if volume.ndim != 3:
            return None
        level = np.ones(3)
        factors = getattr(layer, 'downsample_factors', None)
        if factors is not None and getattr(layer, 'multiscale', False):
            level = np.asarray(factors[layer.data_level], dtype=float)[geometry.displayed]
        origin = np.asarray(layer.world_to_data(position_world), dtype=float)[geometry.displayed]
        direction = layer._world_to_displayed_data_ray(direction_world, geometry.displayed)
        hit = brightest_along_ray(volume, origin / level, np.asarray(direction) / level)
        if hit is None:
            return None
        lo, hi = (float(c) for c in layer.contrast_limits)
        value = float(volume[tuple(int(c) for c in hit)])
        score = (value - lo) / (hi - lo) if hi > lo else value
        data = np.asarray(layer.world_to_data(position_world), dtype=float)
        data[geometry.displayed] = np.asarray(hit) * level
        world = np.asarray(layer.data_to_world(data), dtype=float)
        return world, score

    def _double_click(self, viewer, event) -> None:
        if not (self.enabled and self.in3d):
            return
        view_direction = getattr(event, 'view_direction', None)
        if view_direction is None:
            return
        hit = self.pick_center(np.asarray(event.position, dtype=float),
                               np.asarray(view_direction, dtype=float))
        if hit is None:
            return
        displayed = [int(a) for a in viewer.dims.displayed]
        viewer.camera.center = tuple(float(hit[a]) for a in displayed)

    def _take_double_click(self) -> None:
        """In 3D with focus on, a double-click sets the centre; napari's own
        double-click zoom is kept for 2D and comes back when focus is off."""
        callbacks = getattr(self.viewer, 'mouse_double_click_callbacks', None)
        if callbacks is None:
            return
        if self._double_click not in callbacks:
            callbacks.append(self._double_click)
        if _NAPARI_ZOOM is not None and _NAPARI_ZOOM in callbacks:
            callbacks.remove(_NAPARI_ZOOM)
            self._zoomRemoved = True

    def _restore_zoom(self) -> None:
        callbacks = getattr(self.viewer, 'mouse_double_click_callbacks', None)
        if callbacks is None:
            return
        if self._double_click in callbacks:
            callbacks.remove(self._double_click)
        if self._zoomRemoved:
            if _NAPARI_ZOOM is not None and _NAPARI_ZOOM not in callbacks:
                callbacks.append(_NAPARI_ZOOM)
            self._zoomRemoved = False

    # -- the centre's dot ----------------------------------------------------

    def _get_marker(self):
        if self._marker is None:
            try:
                self._marker = CenterMarker(self.viewer)
            except Exception:       # no canvas (a model viewer, a stub)
                self._marker = False
        return self._marker or None


class CenterMarker:
    """A grey dot on the centre of rotation, shown while the camera moves.

    A vispy marker in the viewer's scene, not a napari layer: it is an
    indicator, not data. Fixed size on screen, drawn over everything, hidden
    once the camera has been still for :data:`MARKER_LINGER_MS`. After
    napari-storm's pivot marker.
    """

    def __init__(self, viewer):
        from qtpy.QtCore import QTimer
        from vispy.scene.visuals import Markers

        class _CentreDot(Markers):
            def _compute_bounds(self, axis, view):
                return None         # an indicator does not stretch the view

        self.viewer = viewer
        view = viewer.window._qt_viewer.canvas.view
        self.node = _CentreDot(parent=view.scene)
        self.node.set_gl_state('translucent', depth_test=False)
        self.node.order = 1_000_000
        self.node.visible = False
        self._timer = QTimer(viewer.window._qt_viewer)
        self._timer.setSingleShot(True)
        self._timer.setInterval(MARKER_LINGER_MS)
        self._timer.timeout.connect(self.hide)

    def flash(self) -> None:
        center = np.asarray(self.viewer.camera.center, dtype=float)[-3:]
        self.node.set_data(pos=center[::-1][None, :], size=9.0, edge_width=1.0,
                           face_color=(0.62, 0.62, 0.62, 0.9),
                           edge_color=(1.0, 1.0, 1.0, 0.8))
        self.node.visible = True
        self._timer.start()

    def hide(self) -> None:
        self.node.visible = False
