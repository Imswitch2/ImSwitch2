"""Auto ROI proposals on the live view, and the user's answers.

View only, like :mod:`._roi_overlay`: it draws what the controller gives it
(outlines in *displayed* pixels, a state and an id each) in a napari shapes
layer that takes the live layer's scale and translation, and reports a
click on an outline: left click = yes, right click = no. A click is a
press and release without moving (a pan that starts on an outline is not
an answer), on a visible layer.

Colours: amber for proposals the model thinks you want (thick) or is unsure
about (thin, with "?" where it asks), green for accepted, grey for
"unlikely" when those are shown. Rejected proposals are not drawn.
"""

from __future__ import annotations

import numpy as np
from qtpy import QtCore

STATE_STYLE = {                      # (edge colour, edge width)
    "accepted": ("#3ddc84", 2.5),
    "likely": ("#ffb000", 2.5),
    "unsure": ("#ffb000", 1.0),
    "unlikely": ("#9a9a9a", 1.0),
}


def point_in_polygon(point, polygon) -> bool:
    """Ray casting; ``point`` (row, col), ``polygon`` [[row, col], ...]."""
    y, x = float(point[0]), float(point[1])
    inside = False
    n = len(polygon)
    for i in range(n):
        y1, x1 = polygon[i]
        y2, x2 = polygon[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            cross = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < cross:
                inside = not inside
    return inside


class AutoRoiOverlay(QtCore.QObject):
    sigProposalAnswered = QtCore.Signal(int, bool)    # (proposal id, accepted)

    LAYER_NAME = 'Auto ROI proposals'

    def __init__(self, viewer, parent=None):
        super().__init__(parent)
        self._viewer = viewer
        self._layer = None
        self._liveName = None
        self._polygons = []
        self._ids = []
        self._clickable = False
        try:
            viewer.mouse_drag_callbacks.append(self._onClick)
        except AttributeError:
            pass

    def detach(self) -> None:
        """Remove the click callback and the layer from the viewer."""
        try:
            self._viewer.mouse_drag_callbacks.remove(self._onClick)
        except (AttributeError, ValueError):
            pass
        if self._layer is not None and self._layer in self._viewer.layers:
            self._viewer.layers.remove(self._layer)
        self._layer = None

    def _placement(self):
        layers = getattr(self._viewer, 'layers', [])
        present = [getattr(lay, 'name', None) for lay in layers]
        for name in (f'Live: {self._liveName}', self._liveName):
            if self._liveName is not None and name in present:
                layer = layers[name]
                return (tuple(float(v) for v in tuple(layer.scale)[-2:]),
                        tuple(float(v) for v in tuple(layer.translate)[-2:]))
        return None

    def show(self, liveLayerName, polygons, states, ids, asked) -> None:
        """``polygons``: one [[row, col], ...] per proposal, displayed pixels."""
        self._liveName = liveLayerName
        keep = [i for i, s in enumerate(states) if s in STATE_STYLE]
        self._polygons = [np.asarray(polygons[i], dtype=float) for i in keep]
        self._ids = [int(ids[i]) for i in keep]
        self._clickable = True
        colours = [STATE_STYLE[states[i]][0] for i in keep]
        widths = [STATE_STYLE[states[i]][1] for i in keep]
        labels = ['?' if asked[i] and states[i] in ('unsure', 'likely', 'unlikely') else '' for i in keep]
        if not self._polygons:
            self.hide(clickable=True)
            return
        if self._layer is None or self._layer not in self._viewer.layers:
            selection = getattr(self._viewer.layers, 'selection', None)
            previous = getattr(selection, 'active', None)
            self._layer = self._viewer.add_shapes(
                self._polygons, shape_type='polygon', edge_color=colours, edge_width=widths,
                face_color='transparent', name=self.LAYER_NAME, features={'label': labels},
                text={'string': '{label}', 'color': '#ffb000', 'size': 14, 'anchor': 'upper_left'})
            # adding a layer makes it the active one; the user's tools stay where they were
            try:
                if previous is not None:
                    selection.active = previous
                else:
                    selection.discard(self._layer)
            except Exception:
                pass
        else:
            layer = self._layer
            layer.data = self._polygons
            layer.shape_type = ['polygon'] * len(self._polygons)
            layer.features = {'label': labels}
            layer.edge_color = colours
            layer.edge_width = widths
            layer.visible = True
        placement = self._placement()
        if placement is not None:
            self._layer.scale, self._layer.translate = placement

    def hide(self, clickable: bool = False) -> None:
        self._clickable = clickable
        if not clickable:
            self._polygons, self._ids = [], []
        if self._layer is not None and self._layer in self._viewer.layers:
            self._layer.visible = False

    def proposal_at(self, point_rc) -> int:
        """The id of the proposal whose outline holds the displayed point (0: none;
        the smallest when outlines nest)."""
        hits = [(abs(np.ptp(p[:, 0]) * np.ptp(p[:, 1])), i) for i, p in zip(self._ids, self._polygons)
                if point_in_polygon(point_rc, p)]
        return min(hits)[1] if hits else 0

    #: Movement (in canvas/world units of the press position) beyond which a press is a drag.
    CLICK_TOLERANCE = 3.0

    def _onClick(self, viewer, event):
        """napari drag callback (a generator): answer on release, only if the
        mouse did not move -- a pan or a drawing that starts on an outline is
        not an answer."""
        if not self._clickable or self._layer is None or not getattr(self._layer, 'visible', True):
            return
        button = getattr(event, 'button', 1)
        if button not in (1, 2):
            return
        start = np.asarray(event.position, dtype=float)
        moved = False
        yield
        while getattr(event, 'type', None) == 'mouse_move':
            if np.abs(np.asarray(event.position, dtype=float) - start).max() > self.CLICK_TOLERANCE:
                moved = True
            yield
        if moved:
            return
        self._answerAt(start, button == 1)

    def _answerAt(self, world_position, accepted: bool) -> None:
        try:
            point = self._layer.world_to_data(world_position)[-2:]
        except Exception:
            return
        proposal = self.proposal_at(point)
        if proposal:
            self.sigProposalAnswered.emit(proposal, accepted)
