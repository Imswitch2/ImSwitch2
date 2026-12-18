"""The camera rule of the napari viewers (ImControl live view, ImProcess viewer).

Qt-free: everything here works on a napari ``ViewerModel`` (or the embedded
viewer, which is one), so it is tested without a canvas.

The rule, in one place so both viewers follow it:

* **Entering 3D** (``dims.ndisplay`` 2 -> 3) puts the camera in a defined
  state: looking down z, with the in-plane orientation the 2D view has.
  napari itself keeps whatever angles an earlier 3D visit left behind.
* **While in 3D** the user's rotations are kept.
* **No permutation leaks into 3D.** napari draws the *last three entries of
  ``dims.order``* in 3D. A transpose made for a 2D view (ImProcess's Bottom
  view ``(y, z, x)``, Left view ``(x, z, y)``) is an odd or a cyclic
  permutation of z, y, x, so drawn as it is the volume appears mirrored or
  rotated. On entering 3D the displayed axes are therefore set to the spatial
  z, y, x (found by axis label; without labels the natural order is kept), and
  the transposed 2D views become *camera directions* instead
  (:func:`plane_view`).
* **3D presets** (:class:`Preset3D`): how image layers are rendered in 3D
  (attenuated MIP by default), a movable slice plane, perspective, the axes
  overlay and the scale bar. Applied when the viewer is in 3D and handed back
  on the way to 2D, so 2D is exactly what it was.
* **Focus mode** (:mod:`napari_focus`, part of the preset): what lies further
  than a radius from the view's centre is faded, on the GPU, without touching
  the data.
* **A programmatic reset** (a new frame size, a first frame, a new result)
  re-centres and zooms but keeps the angles in 3D (:meth:`Viewer3D.reset_view`);
  in 2D it is ``viewer.reset_view()`` as before. The user's own reset (napari's
  button, the right-click menu) is napari's and resets everything.
"""
from __future__ import annotations

import re
import weakref
from dataclasses import asdict, dataclass
from typing import Optional, Sequence, Tuple

import numpy as np

from imswitch.imcommon.model.view_focus import DEFAULT_OUTSIDE_OPACITY

#: How the camera looks down z: depth towards the viewer, which with napari's
#: default in-plane orientation (y down, x right) is the 2D image orientation.
DEPTH_TOWARDS = 'towards'


def _orientation_with_depth(camera, depth=DEPTH_TOWARDS):
    """``camera.orientation`` with the depth axis set and the in-plane
    (vertical, horizontal) entries kept; None when napari has no such property."""
    if not hasattr(camera, 'orientation'):
        return None
    current = tuple(camera.orientation)
    return (depth,) + current[1:]


def look_down_z(viewer) -> None:
    """The defined 3D camera: no rotation, looking down z, 2D in-plane orientation.

    ``camera.orientation`` is set explicitly (napari >= 0.5.4); on a napari
    without it the zero angles alone are the default view.
    """
    camera = viewer.camera
    orientation = _orientation_with_depth(camera)
    if orientation is not None:
        try:
            camera.orientation = orientation
        except (TypeError, ValueError):
            pass
    camera.angles = (0.0, 0.0, 0.0)


def reset_view_keeping_angles(viewer) -> None:
    """``viewer.reset_view()`` that leaves the 3D camera angles alone."""
    camera = viewer.camera
    try:
        viewer.reset_view(reset_camera_angle=False)
        return
    except TypeError:
        pass                    # a napari without the keyword
    angles = tuple(camera.angles)
    viewer.reset_view()
    camera.angles = angles


_SPATIAL = re.compile(r'^\s*([xyzXYZ])(?![A-Za-z0-9_])')


def spatial_axis_name(label) -> Optional[str]:
    """``'z'``, ``'y'`` or ``'x'`` for an axis label that names a spatial axis
    (``'Z'``, ``'z (px)'``, ``'x [um]'``), else None (``'T'``, ``'-3'``, ``'Base'``)."""
    match = _SPATIAL.match(str(label))
    return match.group(1).lower() if match else None


def spatial_axes(labels: Sequence) -> Optional[dict]:
    """``{'z': index, 'y': index, 'x': index}`` when ``labels`` name each of
    the three spatial axes exactly once, else None."""
    found = {}
    for index, label in enumerate(labels):
        name = spatial_axis_name(label)
        if name is None:
            continue
        if name in found:
            return None
        found[name] = index
    return found if set(found) == {'z', 'y', 'x'} else None


def spatial_display_order(labels: Sequence, ndim: int) -> Tuple[int, ...]:
    """The ``dims.order`` that shows z, y, x as the last three axes in 3D: the
    other axes first in their natural order. Without the three labels, the
    natural order (the last three axes as they are)."""
    ndim = int(ndim)
    natural = tuple(range(ndim))
    if len(labels) != ndim:
        return natural
    axes = spatial_axes(labels)
    if axes is None:
        return natural
    spatial = (axes['z'], axes['y'], axes['x'])
    return tuple(i for i in natural if i not in spatial) + spatial


#: Rows of the (x, y, z) basis, to build and read directions.
_XYZ = {'x': np.array([1.0, 0.0, 0.0]), 'y': np.array([0.0, 1.0, 0.0]),
        'z': np.array([0.0, 0.0, 1.0])}


def plane_view(labels: Sequence):
    """The camera for looking at the plane a 2D view of ``labels`` shows.

    ``labels`` are the axis labels in the order the data is arranged for 2D
    (the last two are the plane on screen: rows, then columns). The 3D camera
    looks along the third spatial axis, with the plane's rows down and its
    columns right, and keeps the handedness of the default view so that the
    volume is not mirrored. Returns ``(view_direction, up_direction)`` in
    napari's displayed-axes order (z, y, x), or None when the labels do not name
    z, y and x or the plane is not made of two of them.

    Standard ``(z, y, x)``: along z (the default camera). Bottom
    ``(y, z, x)``: plane z-x, along y. Left ``(x, z, y)``: plane z-y, along x.
    """
    if spatial_axes(labels) is None:
        return None
    row, col = spatial_axis_name(labels[-2]), spatial_axis_name(labels[-1])
    if row is None or col is None or row == col:
        return None
    depth = ({'x', 'y', 'z'} - {row, col}).pop()
    # towards = s * e_depth, s fixed so that (right, down, towards) has the
    # handedness of the default view, (x, y, z).
    determinant = np.linalg.det(np.array([_XYZ[col], _XYZ[row], _XYZ[depth]]))
    sign = 1.0 if determinant > 0 else -1.0
    view = -sign * _XYZ[depth]
    up = -_XYZ[row]
    def to_zyx(vector):
        return tuple(float(c) for c in vector[::-1])
    return to_zyx(view), to_zyx(up)


def point_camera(viewer, labels: Sequence) -> bool:
    """Aim the 3D camera at the plane of ``labels`` (:func:`plane_view`); False
    when that is not possible (no such labels, or a napari without
    ``set_view_direction``)."""
    view = plane_view(labels)
    camera = viewer.camera
    if view is None or not hasattr(camera, 'set_view_direction'):
        return False
    camera.set_view_direction(view[0], up_direction=view[1])
    return True


#: The rendering image layers get in 3D unless the user picks another. The
#: maintainer's switch: set it to 'mip' to make napari's own default the
#: default again (the combo offers both either way).
DEFAULT_RENDERING = 'attenuated_mip'

#: (label in the combo, napari ``Image.rendering`` value)
RENDERINGS = (
    ('Attenuated MIP', 'attenuated_mip'),
    ('MIP', 'mip'),
    ('Iso', 'iso'),
    ('Translucent', 'translucent'),
    ('Average', 'average'),
)
PERSPECTIVE_ON = 45.0

#: What focus mode leaves of a structure far outside its radius (napari-storm's).
FOCUS_OUTSIDE_DEFAULT = DEFAULT_OUTSIDE_OPACITY


_OVERLAYS = ('axes', 'scale_bar')

#: The preset fields that are not focus mode's.
_NOT_FOCUS = ('rendering', 'slice_plane', 'perspective', 'axes', 'scale_bar')


@dataclass(frozen=True)
class Preset3D:
    """What the 3D view looks like. The defaults change nothing but the
    rendering (:data:`DEFAULT_RENDERING`); napari's was MIP."""

    rendering: str = DEFAULT_RENDERING
    slice_plane: bool = False
    perspective: bool = False
    axes: bool = False
    scale_bar: bool = True
    #: Focus mode (:mod:`napari_focus`): fade what lies further than
    #: ``focus_radius`` (world units; 0 = taken from the data) from the centre
    #: down to ``focus_outside`` (0..1).
    focus: bool = False
    focus_radius: float = 0.0
    focus_outside: float = FOCUS_OUTSIDE_DEFAULT

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data) -> 'Preset3D':
        """The preset a saved state describes; whatever is missing or not
        valid is the default."""
        default = cls()
        if not isinstance(data, dict):
            return default
        known = {value for _, value in RENDERINGS}
        rendering = data.get('rendering')
        return cls(
            rendering=rendering if rendering in known else default.rendering,
            slice_plane=_flag(data, 'slice_plane', default.slice_plane),
            perspective=_flag(data, 'perspective', default.perspective),
            axes=_flag(data, 'axes', default.axes),
            scale_bar=_flag(data, 'scale_bar', default.scale_bar),
            focus=_flag(data, 'focus', default.focus),
            focus_radius=_number(data, 'focus_radius', default.focus_radius, 0.0, None),
            focus_outside=_number(data, 'focus_outside', default.focus_outside, 0.0, 1.0),
        )


def _flag(data, key, default):
    value = data.get(key, default)
    return value if isinstance(value, bool) else default


def _number(data, key, default, low, high):
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    value = float(value)
    if not np.isfinite(value) or value < low or (high is not None and value > high):
        return default
    return value


def _is_volume_layer(layer) -> bool:
    return (type(layer).__name__ == 'Image' and not getattr(layer, 'rgb', False)
            and getattr(layer, 'ndim', 0) >= 3)


def apply_layer_preset(viewer, layer, preset: Preset3D) -> bool:
    """The rendering and slice plane of ``preset`` on one image layer. The
    plane's normal is the camera's view direction, through the middle of the
    layer; napari lets the user drag it (shift-drag, in pan/zoom mode)."""
    if not _is_volume_layer(layer):
        return False
    layer.rendering = preset.rendering
    if preset.slice_plane:
        layer.depiction = 'plane'
        try:
            # pointing at the viewer: (1, 0, 0) when looking down z
            direction = -np.asarray(viewer.camera.view_direction, dtype=float)
            norm = float(np.linalg.norm(direction))
            if norm > 0:
                layer.plane.normal = tuple(float(c) for c in direction / norm)
            # The layer's axes are the viewer's last ``layer.ndim``.
            offset = int(viewer.dims.ndim) - int(layer.ndim)
            displayed = [int(a) - offset for a in viewer.dims.displayed if int(a) >= offset]
            extent = np.asarray(layer.extent.data, dtype=float)[:, displayed]
            layer.plane.position = tuple(float(c) for c in extent.mean(axis=0))
        except (AttributeError, IndexError, TypeError, ValueError):
            pass          # the plane keeps napari's own placement
    elif layer.depiction == 'plane':
        layer.depiction = 'volume'
    return True


def is_3d(viewer) -> bool:
    try:
        return int(viewer.dims.ndisplay) == 3
    except (AttributeError, TypeError, ValueError):
        return False


class ThreeDLoan:
    """3D taken on a result's behalf, given back when the result goes.

    A result that is 3D geometry (the Poincare sphere, a localization cloud)
    switches the viewer to 3D. Without this the viewer stayed in 3D for every
    result after it, where an image is drawn as one slab. :meth:`take` switches
    only if the viewer is in 2D (a viewer the user turned to 3D is theirs),
    :meth:`give_back` switches back only what :meth:`take` switched, and not
    when the user changed the display mode in between.
    """

    def __init__(self, viewer):
        self.viewer = viewer
        self.active = False
        self._ours = False
        events = getattr(getattr(viewer, 'dims', None), 'events', None)
        ndisplay = getattr(events, 'ndisplay', None)
        if ndisplay is not None:
            ndisplay.connect(self._onNdisplay)

    def _onNdisplay(self, event=None) -> None:
        if not self._ours:                     # the user's switch, not ours
            self.active = False

    def take(self) -> None:
        if is_3d(self.viewer):
            return
        self._ours = True
        try:
            self.viewer.dims.ndisplay = 3
            self.active = True
        finally:
            self._ours = False

    def give_back(self) -> None:
        if not self.active:
            return
        self.active = False
        if is_3d(self.viewer):
            self._ours = True
            try:
                self.viewer.dims.ndisplay = 2
            finally:
                self._ours = False


class Viewer3D:
    """The 3D behaviour of one viewer: the camera rule above, applied when the
    viewer's ``ndisplay`` changes and by :meth:`reset_view`.

    One instance per viewer, made by the widget that owns it.
    """

    def __init__(self, viewer):
        self.viewer = viewer
        self._was3d = is_3d(viewer)
        #: ``dims.order`` of the 2D view, kept while 3D shows the spatial one.
        self._order2d = None
        #: The labels of the plane the camera was last aimed at.
        self._planeKey = None
        #: Results that need the 3D canvas take it here (see ThreeDLoan).
        self.loan = ThreeDLoan(viewer)
        self._preset = Preset3D()
        #: The overlays ('axes', 'scale_bar') the user picked in the preset:
        #: only those are set on the viewer, never a default over what the
        #: user set on it by hand.
        self._chosenOverlays = set()
        #: Called with the preset when it changes (a control follows it).
        self.onPresetChanged = []
        #: What the viewer had before the preset took over, for the way back.
        self._saved = None
        #: Layers the preset was applied to since it last changed: a layer
        #: gets it once, so what the user then sets on it by hand is theirs.
        self._applied = weakref.WeakSet()
        #: Focus mode; drawn only in 3D (it stops by itself in 2D).
        self.focus = None
        try:
            from .napari_focus import ViewFocus
            self.focus = ViewFocus(viewer)
        except Exception:           # a stub viewer, or no vispy
            import logging
            logging.getLogger(__name__).warning('Focus mode is not available in this viewer',
                                                exc_info=True)
            self.focus = None
        viewer.dims.events.ndisplay.connect(self._onNdisplay)
        try:
            viewer.layers.events.inserted.connect(self._onLayerInserted)
        except AttributeError:      # a stub layer list without events
            pass

    @property
    def in3d(self) -> bool:
        return is_3d(self.viewer)

    def _onNdisplay(self, event=None) -> None:
        now3d = self.in3d
        if now3d == self._was3d:
            return
        self._was3d = now3d
        if now3d:
            self.enter3d()
        else:
            self.leave3d()

    def labels(self) -> Tuple[str, ...]:
        return tuple(str(label) for label in self.viewer.dims.axis_labels)

    def enter3d(self) -> None:
        dims = self.viewer.dims
        self._order2d = tuple(int(i) for i in dims.order)
        self._planeKey = None
        look_down_z(self.viewer)
        self.refresh()
        self._save_viewer_state()
        self.apply_preset()
        self._apply_overlays(self._chosenOverlays)     # only what was picked

    def leave3d(self) -> None:
        """Back in 2D the order the 2D view had comes back (a Bottom view is
        data transposed for 2D, and shows its plane only in that order), and
        so do the overlays and the perspective the 3D preset changed."""
        order, self._order2d = self._order2d, None
        self._planeKey = None
        self._set_order(order)
        self._restore_viewer_state()
        self._applied = weakref.WeakSet()

    # -- the preset ---------------------------------------------------------

    @property
    def preset(self) -> Preset3D:
        return self._preset

    def set_preset(self, preset: Preset3D) -> None:
        """Take ``preset``; it is applied now when in 3D, else on entering 3D."""
        if preset == self._preset:
            return
        changed = {name for name in _OVERLAYS
                   if getattr(preset, name) != getattr(self._preset, name)}
        onlyFocus = all(getattr(preset, name) == getattr(self._preset, name)
                        for name in _NOT_FOCUS)
        self._chosenOverlays |= changed
        self._preset = preset
        if self.in3d and onlyFocus:
            # Focus alone changed: the layers keep what the user set on them
            # (a dragged slice plane, a rendering picked in napari).
            self._apply_focus()
        elif self.in3d:
            self.apply_preset()
            self._apply_overlays(changed)
        for callback in list(self.onPresetChanged):
            callback(preset)

    def _save_viewer_state(self) -> None:
        viewer = self.viewer
        self._saved = {
            'axes': getattr(getattr(viewer, 'axes', None), 'visible', None),
            'scale_bar': getattr(getattr(viewer, 'scale_bar', None), 'visible', None),
            'perspective': getattr(viewer.camera, 'perspective', None),
        }

    def _restore_viewer_state(self) -> None:
        saved, self._saved = self._saved, None
        if saved is None:
            return
        viewer = self.viewer
        for name in ('axes', 'scale_bar'):
            overlay = getattr(viewer, name, None)
            if saved[name] is not None and overlay is not None:
                overlay.visible = saved[name]
        if saved['perspective'] is not None:
            viewer.camera.perspective = saved['perspective']
        for layer in viewer.layers:
            if type(layer).__name__ == 'Image' and getattr(layer, 'depiction', 'volume') == 'plane':
                layer.depiction = 'volume'

    def apply_preset(self) -> None:
        """The preset on the viewer and its image layers. Only in 3D: in 2D
        nothing of it is touched."""
        if not self.in3d:
            return
        viewer, preset = self.viewer, self._preset
        viewer.camera.perspective = PERSPECTIVE_ON if preset.perspective else 0.0
        self._applied = weakref.WeakSet()
        self.apply_to_new_layers()
        self._apply_focus()

    def _apply_focus(self) -> None:
        if self.focus is None:
            return
        preset = self._preset
        try:
            self.focus.set_focus(enabled=preset.focus, radius=preset.focus_radius or None,
                                 outside_opacity=preset.focus_outside)
        except Exception:
            import logging
            logging.getLogger(__name__).exception('Focus mode could not be applied')

    def _apply_overlays(self, names) -> None:
        """The axes and scale bar the user picked in the preset (``names``)."""
        for name in names:
            overlay = getattr(self.viewer, name, None)
            if overlay is not None:
                overlay.visible = getattr(self._preset, name)

    def apply_to_new_layers(self) -> None:
        """The preset on the image layers that have not had it yet: a layer
        added in 3D, or a 2D one that became a volume (a new result)."""
        if not self.in3d:
            return
        for layer in self.viewer.layers:
            if layer not in self._applied and apply_layer_preset(
                    self.viewer, layer, self._preset):
                self._applied.add(layer)

    def _onLayerInserted(self, event=None) -> None:
        self.apply_to_new_layers()

    def refresh(self) -> None:
        """Re-apply the 3D axis order and camera direction for the labels the
        viewer has now. Call after a new result or new axis labels while in 3D.

        The order is applied every time (a data change can make napari fall
        back to the natural one); the camera is aimed only when the plane of
        the 2D view changed (a new mode), so the user's rotations stay.
        """
        if not self.in3d:
            return
        dims = self.viewer.dims
        labels = self.labels()
        order = spatial_display_order(labels, dims.ndim)
        if tuple(dims.order) != order:
            dims.order = order
        # The plane is the spatial axis names of the last two labels ('Y' and
        # 'y (px)' are the same plane). A result with no spatial labels does
        # not aim and does not forget the plane: the next labelled result of
        # the same plane keeps the user's rotation.
        if spatial_axes(labels):
            key = tuple(spatial_axis_name(label) for label in labels[-2:])
            if key != self._planeKey:
                self._planeKey = key
                point_camera(self.viewer, labels)
        self.apply_to_new_layers()

    def order_for_2d(self) -> Tuple[int, ...]:
        """``dims.order`` as the 2D view has it: while in 3D the one saved at
        entry (natural when the data has a different number of axes now)."""
        dims = self.viewer.dims
        if not self.in3d or self._order2d is None:
            return tuple(int(i) for i in dims.order)
        return self._checked(self._order2d, dims.ndim)

    def set_order_2d(self, order) -> None:
        """Set the 2D order: now in 2D, on leaving 3D otherwise."""
        if self.in3d:
            self._order2d = tuple(int(i) for i in order)
        else:
            self._set_order(order)

    @staticmethod
    def _checked(order, ndim) -> Tuple[int, ...]:
        natural = tuple(range(int(ndim)))
        if order is None:
            return natural
        order = tuple(int(i) for i in order)
        return order if sorted(order) == list(natural) else natural

    def _set_order(self, order) -> None:
        dims = self.viewer.dims
        order = self._checked(order, dims.ndim)
        if tuple(dims.order) != order:
            dims.order = order

    def reset_view(self) -> None:
        """Fit the view to the layers; in 3D without turning the volume."""
        if self.in3d:
            reset_view_keeping_angles(self.viewer)
        else:
            self.viewer.reset_view()
