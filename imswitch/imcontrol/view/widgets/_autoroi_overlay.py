"""Auto ROI proposals on the live view, and the user's answers.

View only, like :mod:`._roi_overlay`: it draws what the controller gives it
(outlines in *displayed* pixels, a state and an id each) in a napari shapes
layer that takes the live layer's scale and translation, and reports a
click on an outline: left click = yes, right click = no.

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

    def _onClick(self, viewer, event):
        if not self._clickable or self._layer is None:
            return
        button = getattr(event, 'button', 1)
        if button not in (1, 2):
            return
        try:
            point = self._layer.world_to_data(event.position)[-2:]
        except Exception:
            return
        proposal = self.proposal_at(point)
        if proposal:
            self.sigProposalAnswered.emit(proposal, button == 1)
