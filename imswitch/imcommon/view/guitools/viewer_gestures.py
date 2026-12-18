"""Right-button gestures on a napari viewer: click, drag, Shift-drag.

Turns the raw mouse events into a :class:`GestureContext` and shows the menu
of the :class:`ViewerActionRegistry` (or runs the action the user bound
directly to the gesture). Left button, wheel and the 3D view are untouched;
napari's own right-drag zoom in 2D is switched off (:func:`stopRightDragZoom`),
as it moved the view under every right-drag gesture.
"""

from __future__ import annotations

import numpy as np
from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.viewer_actions import (
    LINE, POINT, RECT, GestureContext, ViewerActionRegistry, worldToData,
)

#: Screen pixels the pointer may move and still count as a click.
CLICK_TOLERANCE_PX = 4
RUBBER_BAND_NAME = 'Right-click gesture'
_RIGHT = 2


def classify(movedPx: float, shift: bool) -> str:
    """The gesture of a press-move-release of the right button."""
    if movedPx <= CLICK_TOLERANCE_PX:
        return POINT
    return LINE if shift else RECT


def _contains(layer, point, viewer) -> bool:
    """Whether the world ``point`` (row, col) falls on ``layer``'s data."""
    try:
        row, col = worldToData(layer, point, viewer)
        shape = tuple(getattr(layer, 'data').shape)
    except Exception:
        return True  # cannot tell: do not pass the layer over
    if len(shape) < 2:
        return True
    rows, cols = shape[-2], shape[-1]
    if getattr(layer, 'rgb', False) and len(shape) >= 3:
        rows, cols = shape[-3], shape[-2]
    return -0.5 <= row < rows - 0.5 and -0.5 <= col < cols - 0.5


def topImageLayer(viewer, point=None):
    """The topmost visible image layer under the world ``point`` (row, col);
    without a point, or when the point is on none, the topmost visible one."""
    images = [layer for layer in reversed(list(viewer.layers))
              if getattr(layer, 'visible', False) and layer.__class__.__name__ == 'Image']
    if point is not None:
        for layer in images:
            if _contains(layer, point, viewer):
                return layer
    return images[0] if images else None


def stopRightDragZoom(viewer) -> bool:
    """Make napari's 2D camera leave right-button drags alone.

    Its vispy pan-zoom camera zooms on a right-drag, which is the gesture
    ImSwitch uses for rectangles and lines (and the start of every
    right-click menu), so the view jumped while a rectangle was drawn. The
    wheel still zooms and the left button still pans. Done by giving that
    camera instance a subclass whose mouse handler skips right-button moves
    (vispy looks the handler up by name, so the swap takes effect at once
    and the camera can still be switched to 3D and back). Returns whether
    the camera was found."""
    try:
        camera = viewer.window._qt_viewer.canvas.camera._2D_camera
    except AttributeError:
        return False
    if getattr(camera, '_imswitchKeepsRightDrag', False):
        return True
    base = camera.__class__

    def viewbox_mouse_event(self, event):
        if event.type == 'mouse_move' and _RIGHT in (getattr(event, 'buttons', None) or ()):
            return
        return base.viewbox_mouse_event(self, event)

    camera.__class__ = type(base.__name__, (base,), {
        'viewbox_mouse_event': viewbox_mouse_event, '_imswitchKeepsRightDrag': True})
    return True


class ViewerGestureHandler(QtCore.QObject):
    """Attach to a napari viewer; ``contextExtra()`` supplies the owner's
    ``extra`` dict (for example the current detector) per gesture."""

    def __init__(self, viewer, registry: ViewerActionRegistry, contextExtra=None, parent=None):
        super().__init__(parent)
        self._viewer = viewer
        self._registry = registry
        self._contextExtra = contextExtra
        self._band = None
        self._savedSelection = None
        self._logger = initLogger(self)
        self._attached = False
        self.attach()

    def attach(self):
        if not self._attached:
            if not hasattr(self._viewer, 'mouse_drag_callbacks'):
                return  # a stand-in viewer without mouse callbacks
            self._viewer.mouse_drag_callbacks.append(self._onMouse)
            self._attached = True
            stopRightDragZoom(self._viewer)

    def detach(self):
        if self._attached:
            try:
                self._viewer.mouse_drag_callbacks.remove(self._onMouse)
            except ValueError:
                pass
            self._attached = False
        self._removeBand()

    # -- the drag ---------------------------------------------------------
    def _onMouse(self, viewer, event):
        if event.type != 'mouse_press' or event.button != _RIGHT:
            return
        if getattr(viewer.dims, 'ndisplay', 2) != 2:
            return  # right-drag belongs to napari's 3D camera
        start = self._rowCol(event.position)
        startPos = np.asarray(event.pos, dtype=float)
        shift = False
        moved = 0.0
        end = start
        yield
        while event.type == 'mouse_move':
            moved = max(moved, float(np.hypot(*(np.asarray(event.pos, dtype=float) - startPos))))
            shift = 'Shift' in event.modifiers
            end = self._rowCol(event.position)
            if moved > CLICK_TOLERANCE_PX:
                self._showBand(classify(moved, shift), start, end)
            yield
        self._removeBand()
        gesture = classify(moved, shift)
        points = [start] if gesture == POINT else [start, end]
        context = GestureContext(
            gesture=gesture, points=points, layer=topImageLayer(viewer, start), viewer=viewer,
            extra=dict(self._contextExtra()) if self._contextExtra else {})
        QtCore.QTimer.singleShot(0, lambda: self._finish(context))

    @staticmethod
    def _rowCol(position):
        values = [float(v) for v in position]
        return (values[-2], values[-1])

    def _finish(self, context: GestureContext):
        self._registry.refresh()
        direct = self._registry.directAction(context)
        if direct is not None:
            self._run(direct, context)
            return
        offered = self._registry.actionsFor(context)
        if not offered:
            return
        menu = self.buildMenu(context, offered)
        menu.exec_(QtGui.QCursor.pos())

    def buildMenu(self, context, offered=None) -> QtWidgets.QMenu:
        offered = self._registry.actionsFor(context) if offered is None else offered
        menu = QtWidgets.QMenu(self._viewer.window._qt_window
                               if hasattr(self._viewer, 'window') else None)
        title = {POINT: 'At this point', RECT: 'This rectangle', LINE: 'This line'}[context.gesture]
        menu.addSection(title) if hasattr(menu, 'addSection') else None
        lastGroup = None
        for action, ok, reason in offered:
            if lastGroup is not None and action.group != lastGroup:
                menu.addSeparator()
            lastGroup = action.group
            tip = reason if not ok and reason else action.tooltip
            if action.children is not None:
                self._addSubmenu(menu, action, context, ok, tip)
                continue
            entry = menu.addAction(action.labelIn(context))
            entry.setEnabled(ok)
            if tip:
                entry.setToolTip(tip)
                entry.setStatusTip(tip)
            entry.triggered.connect(
                lambda _checked=False, a=action: self._run(a, context))
        menu.setToolTipsVisible(True)
        return menu

    def _addSubmenu(self, menu, action, context, ok, tip):
        try:
            children = list(action.children(context)) if ok else []
        except Exception as err:  # a faulty child list must not break the menu
            self._logger.warning(f'{action.actionId}: children failed: {err}')
            children = []
        sub = menu.addMenu(action.labelIn(context))
        sub.setToolTipsVisible(True)
        sub.menuAction().setEnabled(ok and bool(children))
        if tip:
            sub.menuAction().setToolTip(tip)
        for child in children:
            label, call = child[0], child[1]
            entry = sub.addAction(label)
            if len(child) > 2 and child[2]:
                entry.setToolTip(child[2])
            entry.triggered.connect(
                lambda _checked=False, c=call, a=action: self._runChild(a, c, context))

    def _runChild(self, action, call, context):
        try:
            call(context)
        except Exception as err:
            self._logger.error(f'{action.actionId} failed: {err}', exc_info=True)
            try:
                self._viewer.status = f'{action.label}: not done (see the log)'
            except Exception:
                pass

    def _run(self, action, context):
        if not self._registry.run(action, context):
            try:
                self._viewer.status = f'{action.label}: not done (see the log)'
            except Exception:
                pass

    # -- the rubber band ----------------------------------------------------
    def _showBand(self, gesture, start, end):
        if gesture == LINE:
            data, shapeType = np.array([start, end]), 'line'
        else:
            data = np.array([[start[0], start[1]], [start[0], end[1]],
                             [end[0], end[1]], [end[0], start[1]]])
            shapeType = 'rectangle'
        if self._band is None or self._band not in self._viewer.layers:
            # napari selects a layer it adds; the user's selection (the live
            # layer the panels read) must be the same after the drag.
            self._savedSelection = self._saveSelection()
            self._band = self._viewer.add_shapes(
                [data], shape_type=shapeType, name=RUBBER_BAND_NAME,
                edge_color='yellow', face_color='transparent', edge_width=2,
                opacity=0.9)
            self._band.interactive = False
        else:
            self._band.data = []
            self._band.add([data], shape_type=shapeType)
        self._band.refresh()

    def _saveSelection(self):
        try:
            selection = self._viewer.layers.selection
            return (set(selection), selection.active)
        except Exception:
            return None

    def _restoreSelection(self):
        saved, self._savedSelection = self._savedSelection, None
        if saved is None:
            return
        chosen, active = saved
        try:
            layers = self._viewer.layers
            selection = layers.selection
            selection.clear()
            for layer in chosen:
                if layer in layers:
                    selection.add(layer)
            if active is not None and active in layers:
                selection.active = active
        except Exception:
            pass

    def _removeBand(self):
        if self._band is not None:
            try:
                if self._band in self._viewer.layers:
                    self._viewer.layers.remove(self._band)
            except Exception:
                pass
            self._band = None
            self._restoreSelection()
