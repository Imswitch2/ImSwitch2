"""Keep an :class:`AnnotationSet` and two napari Shapes layers in step.

The model is the source of truth. It is drawn into:

* **Annotations** -- an editable Shapes layer, one shape per annotation shown
  on the current plane, so napari's own tools draw, select, move, resize and
  delete them. A text annotation is an invisible box carrying the text as
  napari shape text (the box is what is grabbed; napari outlines it only
  while it is selected or under the mouse in select mode); a placed scale
  bar is a horizontal line.
* **Annotation details** -- a locked Shapes layer, rebuilt from the model,
  holding what napari cannot draw on its own: arrow shafts, heads and scale-bar
  labels.

Edits made in napari come back through the layer's ``data`` events and are
written into the model (geometry, new shapes, deletions); the layers are then
redrawn from the model.

What is approximate on screen (the export is exact): line widths and font
sizes are given in points of the exported figure and are shown as if the
image were printed :data:`SCREEN_REFERENCE_WIDTH_PT` wide, and scale with the
zoom like the image does; napari draws shape text at one size per layer (the
largest text annotation's), in its own font, centred on its box; arrowheads
are drawn as filled triangles; fill opacity is approximated by the face
colour's alpha.

Imports no Qt and no napari; ``pandas`` (a napari dependency) carries the
layer features.
"""

from __future__ import annotations

import copy
from typing import Callable

import numpy as np

from imswitch.improcess.model.annotations import (
    ARROW,
    ELLIPSE,
    LINE,
    POLYLINE,
    RECTANGLE,
    SCALEBAR,
    TEXT,
    DEFAULT_SCALEBAR_THICKNESS_PT,
    MAX_FONT_SIZE_PT,
    MIN_FONT_SIZE_PT,
    Annotation,
    AnnotationSet,
    AnnotationStyle,
    format_length,
)
from imswitch.improcess.model.figure_capture import (
    ANNOTATION_LAYER_ROLE_KEY,
    current_plane,
    displayed_axis_labels,
)
from imswitch.improcess.model.figure_export import (
    AUTO_SCALEBAR_FRACTION,
    DEFAULT_WIDTH_MM,
    MM_PER_INCH,
    POINTS_PER_INCH,
    SCALEBAR_LABEL_GAP_PT,
    TEXT_CENTER_BASELINE_EM,
    arrow_geometry,
    nice_length,
)

ITEMS_LAYER_NAME = "Annotations"
DETAILS_LAYER_NAME = "Annotation details"
ROLE_ITEMS = "items"
ROLE_DETAILS = "details"

#: On screen, sizes in points are shown as if the image were printed this wide.
SCREEN_REFERENCE_WIDTH_PT = DEFAULT_WIDTH_MM / MM_PER_INCH * POINTS_PER_INCH
#: Resolution napari's canvas is taken to have when it does not say.
DEFAULT_CANVAS_DPI = 96.0
#: napari's text size is the height of a capital letter, in points of the
#: screen; a font's size is its em. This is the capital's share of the em,
#: the one the export centres text with.
TEXT_CAP_HEIGHT_EM = 2.0 * TEXT_CENTER_BASELINE_EM
#: A text annotation's box, in em of its font: width per character and height.
TEXT_BOX_EM_PER_CHAR = 0.6
TEXT_BOX_HEIGHT_EM = 1.4
#: A line is never drawn thinner than this many screen pixels: napari drops
#: thinner ones, and a hairline of the export would vanish from the view.
MIN_SCREEN_LINE_PX = 1.0
#: Dragging a text's handle changes its font size once the box is this much
#: taller or shorter than the text (less is the rounding of a move).
TEXT_RESIZE_TOLERANCE = 0.02
#: Font sizes set by dragging are rounded to this many points.
TEXT_RESIZE_STEP_PT = 0.5
#: Most undo steps kept.
UNDO_DEPTH = 100
#: Significant digits a scale bar drawn by hand is rounded to.
SCALEBAR_DRAWN_DIGITS = 3
#: Duplicates are offset by this fraction of the visible width.
DUPLICATE_OFFSET_FRACTION = 0.03

#: napari drawing mode for each kind drawn with the mouse.
DRAW_MODES = {
    ARROW: "add_line",
    LINE: "add_line",
    RECTANGLE: "add_rectangle",
    ELLIPSE: "add_ellipse",
    POLYLINE: "add_path",
    SCALEBAR: "add_line",
}

PLANE_ALL = "all"
PLANE_THIS = "plane"


def _rgba(color: str, alpha: float = 1.0) -> np.ndarray:
    text = str(color or "#ffffff").lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    try:
        r, g, b = (int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        r = g = b = 1.0
    return np.array([r, g, b, float(alpha)])


def _round_significant(value: float, digits: int) -> float:
    if value == 0:
        return 0.0
    return float(f"{value:.{digits}g}")


class AnnotationLayerSync:
    """Draw an annotation set into a viewer and take edits back."""

    def __init__(self, viewer, *, schedule: Callable[[Callable[[], None]], None] | None = None):
        self._viewer = viewer
        #: Runs a callable later (the panel passes a zero-delay Qt timer, so a
        #: redraw never happens inside napari's own mouse handler).
        self._schedule = schedule or (lambda fn: fn())
        self.annotations: AnnotationSet | None = None
        self.default_style = AnnotationStyle()
        #: Thickness (pt) of the next scale bar.
        self.default_scalebar_thickness_pt = DEFAULT_SCALEBAR_THICKNESS_PT
        self.pending_kind = LINE
        self.plane_mode = PLANE_ALL
        self._items = None
        self._details = None
        self._displayed_ids: list[str] = []
        self._updating = False
        self._redraw_pending = False
        self._last_plane_key = None
        #: Thinnest line (world units) among those drawn, before the screen minimum.
        self._thinnest_line = None
        self._line_floor = 0.0
        self._undo: list[dict] = []
        self._redo: list[dict] = []
        self._listeners: list[Callable[[], None]] = []
        self._selection_listeners: list[Callable[[list[str]], None]] = []
        try:
            viewer.dims.events.current_step.connect(self._on_plane_changed)
            viewer.dims.events.order.connect(self._on_plane_changed)
            viewer.camera.events.zoom.connect(self._on_zoom_changed)
        except Exception:
            pass

    # -- listeners ------------------------------------------------------------

    def add_listener(self, callback: Callable[[], None]) -> None:
        """Called whenever the model changes (for the item list)."""
        self._listeners.append(callback)

    def add_selection_listener(self, callback: Callable[[list[str]], None]) -> None:
        """Called with the selected annotation ids when napari's selection changes."""
        self._selection_listeners.append(callback)

    def _changed(self) -> None:
        for callback in list(self._listeners):
            callback()

    # -- layers ---------------------------------------------------------------

    @property
    def items_layer(self):
        return self._items

    @property
    def details_layer(self):
        return self._details

    def _layer_alive(self, layer) -> bool:
        return layer is not None and layer in self._viewer.layers

    def _ensure_layers(self) -> None:
        if not self._layer_alive(self._details):
            self._details = self._viewer.add_shapes(
                ndim=2, name=DETAILS_LAYER_NAME,
                metadata={ANNOTATION_LAYER_ROLE_KEY: ROLE_DETAILS},
            )
            self._details.features = _empty_features()
            self._details.text = {"string": "{label}", "color": {"feature": "text_color"},
                                  "anchor": "center"}
            try:
                self._details.locked = True
            except Exception:
                pass
        if not self._layer_alive(self._items):
            previous = self._viewer.layers.selection.active
            self._items = self._viewer.add_shapes(
                ndim=2, name=ITEMS_LAYER_NAME,
                metadata={ANNOTATION_LAYER_ROLE_KEY: ROLE_ITEMS},
            )
            self._items.features = _empty_features()
            self._items.feature_defaults = _FEATURE_DEFAULTS
            self._items.text = {"string": "{label}", "color": {"feature": "text_color"},
                                "anchor": "center"}
            self._items.events.data.connect(self._on_layer_data)
            self._items.selected_data.events.items_changed.connect(self._on_layer_selection)
            # Adding a layer makes it the active one; the image stays active
            # until the user picks a drawing tool, so contrast tools keep
            # working on the image.
            if previous is not None and previous in self._viewer.layers:
                self._viewer.layers.selection.active = previous

    def bring_to_front(self) -> None:
        layers = self._viewer.layers
        for layer in (self._details, self._items):
            if self._layer_alive(layer):
                index = layers.index(layer)
                if index != len(layers) - 1:
                    layers.move(index, len(layers))

    def _set_visible(self, visible: bool) -> None:
        for layer in (self._items, self._details):
            if self._layer_alive(layer):
                layer.visible = visible

    # -- attaching ------------------------------------------------------------

    def attach(self, annotations: AnnotationSet | None) -> None:
        """Show ``annotations`` (``None`` hides the layers)."""
        if annotations is not self.annotations:
            self._undo.clear()
            self._redo.clear()
        self.annotations = annotations
        if annotations is None:
            self._set_visible(False)
            self._displayed_ids = []
            self._changed()
            return
        self._ensure_layers()
        self._set_visible(True)
        self.bring_to_front()
        self.redraw()
        self._changed()

    def axes_match(self) -> bool:
        """Whether the canvas shows the plane the annotations belong to."""
        if self.annotations is None:
            return False
        try:
            return tuple(self.annotations.plane_axes) == displayed_axis_labels(self._viewer)
        except Exception:
            return False

    def plane(self) -> dict[str, int]:
        try:
            return current_plane(self._viewer)
        except Exception:
            return {}

    # -- screen sizes ---------------------------------------------------------

    def world_per_pt(self) -> float:
        """World units per point of the exported figure, for the on-screen view."""
        width = None
        for layer in self._viewer.layers:
            if type(layer).__name__ == "Image" and layer.visible:
                try:
                    extent = np.asarray(layer.extent.world)
                    width = float(extent[1][-1] - extent[0][-1])
                except Exception:
                    width = None
                break
        if not width or width <= 0:
            if self.annotations is not None and self.annotations.pixel_size:
                width = float(self.annotations.pixel_size[1]) * SCREEN_REFERENCE_WIDTH_PT
            else:
                width = SCREEN_REFERENCE_WIDTH_PT
        return width / SCREEN_REFERENCE_WIDTH_PT

    def _canvas_dpi(self) -> float:
        """Resolution of napari's canvas (a viewer without a window has none)."""
        try:
            dpi = float(self._viewer.window._qt_viewer.canvas._scene_canvas.dpi)
        except Exception:
            return DEFAULT_CANVAS_DPI
        return dpi if dpi > 0 else DEFAULT_CANVAS_DPI

    def _set_text_size(self, layer, sizes_pt, k: float) -> None:
        """Draw ``layer``'s text at the largest of ``sizes_pt``, in world units.

        The text scales with the zoom, so it keeps its size against the image
        (and against its box) as in the exported figure.
        """
        font_pt = max(sizes_pt) if sizes_pt else self.default_style.font_size_pt
        cap_height_world = float(font_pt) * k * TEXT_CAP_HEIGHT_EM
        layer.text.scaling = True
        layer.text.size = max(cap_height_world * POINTS_PER_INCH / self._canvas_dpi(), 1e-9)
        layer.refresh_text()

    def _screen_line_floor(self) -> float:
        """World width of the thinnest line the screen shows at this zoom."""
        try:
            zoom = float(self._viewer.camera.zoom)
        except Exception:
            return 0.0
        return MIN_SCREEN_LINE_PX / zoom if zoom > 0 else 0.0

    def _line_width(self, width: float) -> float:
        """``width`` (world units) as drawn: at least one screen pixel."""
        if width <= 0:
            return 0.0
        if self._thinnest_line is None or width < self._thinnest_line:
            self._thinnest_line = width
        return max(width, self._line_floor)

    def _on_zoom_changed(self, _event=None) -> None:
        # Only lines held at the screen minimum change with the zoom.
        if self.annotations is None or self._updating or self._thinnest_line is None:
            return
        floor = self._screen_line_floor()
        if floor == self._line_floor:
            return
        if self._thinnest_line >= max(floor, self._line_floor):
            return
        layer = self._items
        if getattr(layer, "_is_creating", False) or getattr(layer, "_is_moving", False):
            return  # never redraw under a drag; the next redraw catches up
        self.schedule_redraw()

    def visible_rect(self) -> tuple[float, float, float, float]:
        """``(y0, x0, y1, x1)`` world rectangle on screen."""
        camera = self._viewer.camera
        center = list(camera.center)[-2:]
        zoom = float(camera.zoom) or 1.0
        height, width = getattr(self._viewer, "_canvas_size", (600, 800))
        half_h, half_w = height / 2.0 / zoom, width / 2.0 / zoom
        return center[0] - half_h, center[1] - half_w, center[0] + half_h, center[1] + half_w

    # -- drawing the model ----------------------------------------------------

    def schedule_redraw(self) -> None:
        if self._redraw_pending:
            return
        self._redraw_pending = True

        def run():
            try:
                self.redraw()
            finally:
                self._redraw_pending = False

        self._schedule(run)

    def _shape_of(self, item: Annotation, k: float):
        """``(vertices, napari shape type, edge rgba, face rgba, width, label, text colour)``."""
        style = item.style
        edge = _rgba(style.color, style.opacity)
        face = (_rgba(style.fill_color or style.color, style.fill_opacity * style.opacity)
                if style.fill else np.zeros(4))
        width = self._line_width(float(style.line_width_pt) * k)
        points = np.asarray(item.points, dtype=float)
        if item.kind == TEXT:
            y, x = points[0]
            size = float(style.font_size_pt) * k
            half_w = max(1, len(item.text)) * TEXT_BOX_EM_PER_CHAR * size / 2.0
            half_h = TEXT_BOX_HEIGHT_EM * size / 2.0
            box = np.array([[y - half_h, x - half_w], [y - half_h, x + half_w],
                            [y + half_h, x + half_w], [y + half_h, x - half_w]])
            # No outline and no fill: the box is only what napari grabs.
            return box, "rectangle", np.zeros(4), np.zeros(4), 0.0, item.text, style.color
        if item.kind == ARROW:
            # Keep the true endpoints for napari’s selection and resize handles.
            # The details layer paints the shorter shaft and the head together.
            return points[:2], "line", np.zeros(4), np.zeros(4), width, "", style.color
        if item.kind == LINE:
            return points[:2], "line", edge, np.zeros(4), width, "", style.color
        if item.kind == SCALEBAR:
            line = np.array([points[0], item.end_point()])
            return (line, "line", edge, np.zeros(4), self._line_width(float(item.thickness_pt) * k),
                    "", style.color)
        if item.kind == RECTANGLE:
            return points, "rectangle", edge, face, width, "", style.color
        if item.kind == ELLIPSE:
            return points, "ellipse", edge, face, width, "", style.color
        shape_type = "polygon" if item.closed else "path"
        return points, shape_type, edge, face if item.closed else np.zeros(4), width, "", style.color

    def shown_items(self) -> list[Annotation]:
        if self.annotations is None or not self.axes_match():
            return []
        return self.annotations.visible_on(self.plane())

    def redraw(self) -> None:
        if self.annotations is None:
            return
        self._ensure_layers()
        k = self.world_per_pt()
        items = self.shown_items()
        selected_ids = self.selected_ids()
        self._thinnest_line = None
        self._line_floor = self._screen_line_floor()
        shapes = [self._shape_of(item, k) for item in items]
        self._updating = True
        self._last_plane_key = self._plane_key()
        try:
            layer = self._items
            layer.selected_data = set()
            layer.data = []
            if shapes:
                layer.add(
                    [s[0] for s in shapes],
                    shape_type=[s[1] for s in shapes],
                    edge_color=[s[2] for s in shapes],
                    face_color=[s[3] for s in shapes],
                    edge_width=[s[4] for s in shapes],
                )
            layer.features = _features(
                [item.id for item in items], [s[5] for s in shapes], [s[6] for s in shapes]
            )
            sizes = [item.style.font_size_pt for item in items if item.kind == TEXT]
            self._set_text_size(layer, sizes, k)
            self._displayed_ids = [item.id for item in items]
            indices = {i for i, item in enumerate(items) if item.id in selected_ids}
            if indices:
                layer.selected_data = indices
            layer.feature_defaults = _FEATURE_DEFAULTS
            self._redraw_details(items, k)
        finally:
            self._updating = False

    def _redraw_details(self, items: list[Annotation], k: float) -> None:
        shapes, labels, colors, edge, face, widths = [], [], [], [], [], []
        for item in items:
            style = item.style
            if item.kind == ARROW and len(item.points) >= 2:
                tail, head = (np.asarray(p, dtype=float) for p in item.points[:2])
                if np.array_equal(tail, head):
                    continue
                base, triangle = arrow_geometry(
                    tail, head, style.line_width_pt, units_per_pt=k,
                    head_length_pt=style.head_length_pt, head_width_pt=style.head_width_pt)
                if not np.array_equal(base, tail):
                    shapes.append((np.array([tail, base]), "line"))
                    labels.append("")
                    colors.append(style.color)
                    edge.append(_rgba(style.color, style.opacity))
                    face.append(np.zeros(4))
                    widths.append(self._line_width(style.line_width_pt * k))
                shapes.append((np.asarray(triangle), "polygon"))
                labels.append("")
                colors.append(style.color)
                edge.append(_rgba(style.color, style.opacity))
                face.append(_rgba(style.color, style.opacity))
                widths.append(0.0)
            elif item.kind == SCALEBAR and item.show_label:
                y, x = item.points[0]
                size = float(style.font_size_pt) * k
                cy = y - float(item.thickness_pt) * k / 2.0 - SCALEBAR_LABEL_GAP_PT * k - size / 2.0
                x1 = x + float(item.length)
                box = np.array([[cy - size / 2, x], [cy - size / 2, x1],
                                [cy + size / 2, x1], [cy + size / 2, x]])
                shapes.append((box, "rectangle"))
                labels.append(item.text or format_length(item.length, self.annotations.unit))
                colors.append(style.color)
                edge.append(np.zeros(4))
                face.append(np.zeros(4))
                widths.append(0.0)
        layer = self._details
        try:
            layer.locked = False
        except Exception:
            pass
        layer.data = []
        if shapes:
            layer.add([s[0] for s in shapes], shape_type=[s[1] for s in shapes],
                      edge_color=edge, face_color=face, edge_width=widths)
        layer.features = _features([""] * len(shapes), labels, colors)
        sizes = [item.style.font_size_pt for item in items if item.kind == SCALEBAR]
        self._set_text_size(layer, sizes, k)
        try:
            layer.locked = True
        except Exception:
            pass

    # -- edits from napari ----------------------------------------------------

    def _on_plane_changed(self, _event=None) -> None:
        # Adding layers moves napari's dims too; only a real change of the
        # plane (or of the displayed axes) needs a redraw.
        if self.annotations is None or self._updating:
            return
        key = self._plane_key()
        if key != self._last_plane_key:
            self.schedule_redraw()

    def _plane_key(self):
        try:
            return (displayed_axis_labels(self._viewer), tuple(sorted(self.plane().items())))
        except Exception:
            return None

    def _on_layer_data(self, event) -> None:
        if self._updating or self.annotations is None:
            return
        action = str(getattr(getattr(event, "action", ""), "value", getattr(event, "action", "")))
        if action not in ("added", "changed", "removed"):
            return
        self.reconcile()

    def reconcile(self) -> None:
        """Write the items layer's shapes back into the model."""
        layer = self._items
        if layer is None or self.annotations is None:
            return
        before = self.annotations.to_dict()
        try:
            ids = [str(v) for v in layer.features["annotation_id"]]
        except Exception:
            ids = []
        data = list(layer.data)
        types = list(layer.shape_type)
        ids += [""] * (len(data) - len(ids))
        seen = set()
        changed = False
        for vertices, shape_type, item_id in zip(data, types, ids):
            vertices = np.asarray(vertices, dtype=float)[:, -2:]
            # napari copies the selected shape's features onto a new shape, so
            # an id seen twice means the second shape is a new one.
            item = self.annotations.find(item_id) if item_id and item_id not in seen else None
            if item is None:
                item = self._new_from_shape(vertices, str(shape_type))
                if item is None:
                    continue
                self.annotations.items.append(item)
                changed = True
            elif self._update_geometry(item, vertices, self.world_per_pt()):
                changed = True
            seen.add(item.id)
        removed = [item_id for item_id in self._displayed_ids if item_id not in seen]
        if removed:
            self.annotations.items = [i for i in self.annotations.items if i.id not in removed]
            changed = True
        if changed:
            self._push_undo(before)
            self._changed()
        self.schedule_redraw()

    def _new_from_shape(self, vertices: np.ndarray, shape_type: str) -> Annotation | None:
        style = copy.deepcopy(self.default_style)
        plane = self.plane() if self.plane_mode == PLANE_THIS else None
        points = [tuple(p) for p in vertices]
        if shape_type == "rectangle":
            return Annotation(RECTANGLE, points, style, plane=plane)
        if shape_type == "ellipse":
            return Annotation(ELLIPSE, points, style, plane=plane)
        if shape_type == "line":
            if self.pending_kind == SCALEBAR:
                left = min(points, key=lambda p: p[1])
                length = _round_significant(abs(points[1][1] - points[0][1]), SCALEBAR_DRAWN_DIGITS)
                if length <= 0:
                    return None
                return Annotation(SCALEBAR, [left], style, plane=plane, length=length,
                                  thickness_pt=self.default_scalebar_thickness_pt)
            kind = ARROW if self.pending_kind == ARROW else LINE
            return Annotation(kind, points[:2], style, plane=plane)
        if shape_type in ("path", "polyline"):
            return Annotation(POLYLINE, points, style, plane=plane)
        if shape_type == "polygon":
            return Annotation(POLYLINE, points, style, plane=plane, closed=True)
        return None

    @staticmethod
    def _update_geometry(item: Annotation, vertices: np.ndarray, k: float = 0.0) -> bool:
        old = (list(item.points), item.length, item.style.font_size_pt)
        if item.kind == TEXT:
            center = vertices.mean(axis=0)
            item.points = [(float(center[0]), float(center[1]))]
            # Resizing the box resizes the text: its height is the font's.
            if k > 0 and len(vertices) == 4:
                drawn = TEXT_BOX_HEIGHT_EM * float(item.style.font_size_pt) * k
                height = float(np.linalg.norm(vertices[3] - vertices[0]))
                if drawn > 0 and abs(height / drawn - 1.0) > TEXT_RESIZE_TOLERANCE:
                    size = height / (TEXT_BOX_HEIGHT_EM * k)
                    size = round(size / TEXT_RESIZE_STEP_PT) * TEXT_RESIZE_STEP_PT
                    item.style.font_size_pt = float(min(max(size, MIN_FONT_SIZE_PT), MAX_FONT_SIZE_PT))
        elif item.kind == SCALEBAR:
            left = vertices[np.argmin(vertices[:, 1])]
            right = vertices[np.argmax(vertices[:, 1])]
            item.points = [(float(left[0]), float(left[1]))]
            item.length = float(right[1] - left[1])
        else:
            item.points = [(float(y), float(x)) for y, x in vertices]
        if len(old[0]) != len(item.points) or old[2] != item.style.font_size_pt:
            return True
        same = np.allclose(np.asarray(old[0]), np.asarray(item.points)) and np.isclose(old[1], item.length)
        return not same

    # -- selection ------------------------------------------------------------

    def selected_ids(self) -> list[str]:
        layer = self._items
        if not self._layer_alive(layer):
            return []
        return [self._displayed_ids[i] for i in sorted(layer.selected_data)
                if 0 <= i < len(self._displayed_ids)]

    def select_ids(self, ids) -> None:
        layer = self._items
        if not self._layer_alive(layer):
            return
        wanted = set(ids)
        indices = {i for i, item_id in enumerate(self._displayed_ids) if item_id in wanted}
        if set(layer.selected_data) != indices:
            self._updating = True
            try:
                layer.selected_data = indices
                layer.refresh()
            finally:
                self._updating = False

    def _on_layer_selection(self, _event=None) -> None:
        if self._updating:
            return
        ids = self.selected_ids()
        for callback in list(self._selection_listeners):
            callback(ids)

    # -- tools ----------------------------------------------------------------

    def set_tool(self, kind: str | None) -> None:
        """Arm a drawing tool (``None`` = select/move)."""
        if self.annotations is None:
            return
        self._ensure_layers()
        layer = self._items
        self._viewer.layers.selection.active = layer
        if kind is None:
            layer.mode = "select"
            return
        self.pending_kind = kind
        mode = DRAW_MODES.get(kind)
        if mode is not None:
            layer.mode = mode
            # A selected arrow has a transparent editing line. Give the next
            # drag its own visible stroke without recolouring that arrow.
            with layer.block_update_properties():
                layer.current_edge_color = _rgba(self.default_style.color, self.default_style.opacity)
                layer.current_edge_width = self.default_style.line_width_pt * self.world_per_pt()

    def release_tool(self) -> None:
        if self._layer_alive(self._items):
            self._items.mode = "pan_zoom"

    # -- model edits (each one undoable) ----------------------------------------

    def _push_undo(self, state: dict) -> None:
        self._undo.append(state)
        del self._undo[:-UNDO_DEPTH]
        self._redo.clear()

    def _edit(self, function) -> None:
        if self.annotations is None:
            return
        before = self.annotations.to_dict()
        function(self.annotations)
        if self.annotations.to_dict() != before:
            self._push_undo(before)
            self.redraw()
            self._changed()

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def _restore(self, state: dict) -> None:
        restored = AnnotationSet.from_dict(state)
        self.annotations.items = restored.items
        self.redraw()
        self._changed()

    def undo(self) -> None:
        if self.annotations is None or not self._undo:
            return
        self._redo.append(self.annotations.to_dict())
        self._restore(self._undo.pop())

    def redo(self) -> None:
        if self.annotations is None or not self._redo:
            return
        self._undo.append(self.annotations.to_dict())
        self._restore(self._redo.pop())

    def add(self, item: Annotation) -> Annotation:
        self._edit(lambda s: s.items.append(item))
        return item

    def add_text(self, text: str = "Text") -> Annotation | None:
        if self.annotations is None:
            return None
        y0, x0, y1, x1 = self.visible_rect()
        plane = self.plane() if self.plane_mode == PLANE_THIS else None
        return self.add(Annotation(TEXT, [((y0 + y1) / 2, (x0 + x1) / 2)],
                                   copy.deepcopy(self.default_style), text=text, plane=plane))

    def add_scale_bar(self, length: float | None = None) -> Annotation | None:
        if self.annotations is None:
            return None
        y0, x0, y1, x1 = self.visible_rect()
        width = x1 - x0
        length = float(length or nice_length(width * AUTO_SCALEBAR_FRACTION) or width / 5.0)
        plane = self.plane() if self.plane_mode == PLANE_THIS else None
        margin = width * DUPLICATE_OFFSET_FRACTION * 2
        return self.add(Annotation(SCALEBAR, [(y1 - margin, x1 - margin - length)],
                                   copy.deepcopy(self.default_style), plane=plane, length=length,
                                   thickness_pt=self.default_scalebar_thickness_pt))

    def remove(self, ids) -> None:
        ids = set(ids)
        self._edit(lambda s: setattr(s, "items", [i for i in s.items if i.id not in ids]))

    def clear(self) -> None:
        self._edit(lambda s: s.items.clear())

    def duplicate(self, ids) -> list[str]:
        y0, x0, y1, x1 = self.visible_rect()
        offset = (x1 - x0) * DUPLICATE_OFFSET_FRACTION
        new_ids = []

        def run(s):
            for item_id in ids:
                item = s.find(item_id)
                if item is not None:
                    copy_ = item.duplicate((offset, offset))
                    s.items.append(copy_)
                    new_ids.append(copy_.id)

        self._edit(run)
        return new_ids

    def move(self, ids, step: int) -> None:
        """Move items ``step`` places up (+1, drawn later = on top) or down."""
        def run(s):
            order = list(s.items)
            chosen = [i for i, item in enumerate(order) if item.id in set(ids)]
            for index in (reversed(chosen) if step > 0 else chosen):
                target = index + step
                if 0 <= target < len(order):
                    order[index], order[target] = order[target], order[index]
            s.items = order

        self._edit(run)

    def set_visible(self, item_id: str, visible: bool) -> None:
        def run(s):
            item = s.find(item_id)
            if item is not None:
                item.visible = bool(visible)

        self._edit(run)

    def set_text(self, item_id: str, text: str) -> None:
        def run(s):
            item = s.find(item_id)
            if item is not None:
                item.text = str(text)

        self._edit(run)

    def set_length(self, item_id: str, length: float) -> None:
        def run(s):
            item = s.find(item_id)
            if item is not None and float(length) > 0:
                item.length = float(length)

        self._edit(run)

    def set_plane(self, ids, this_plane: bool) -> None:
        plane = self.plane() if this_plane else None

        def run(s):
            for item_id in ids:
                item = s.find(item_id)
                if item is not None:
                    item.plane = dict(plane) if plane is not None else None

        self._edit(run)

    def apply_style(self, ids, **changes) -> None:
        def run(s):
            for item_id in ids:
                item = s.find(item_id)
                if item is None:
                    continue
                for key, value in changes.items():
                    if key == "thickness_pt" and item.kind == SCALEBAR:
                        item.thickness_pt = float(value)
                    elif hasattr(item.style, key):
                        setattr(item.style, key, value)

        self._edit(run)

    def replace_all(self, annotations: AnnotationSet) -> None:
        def run(s):
            converted = annotations.converted(s.unit, s.pixel_size)
            s.items = converted.items

        self._edit(run)


#: Features of a shape drawn in napari: no annotation yet.
_FEATURE_DEFAULTS = {"annotation_id": "", "label": "", "text_color": "#ffffff"}


def _empty_features():
    return _features([], [], [])


def _features(ids, labels, colors):
    import pandas as pd

    return pd.DataFrame({
        "annotation_id": pd.Series(list(ids), dtype=object),
        "label": pd.Series(list(labels), dtype=object),
        "text_color": pd.Series(list(colors), dtype=object),
    })


__all__ = [
    "AnnotationLayerSync",
    "DETAILS_LAYER_NAME",
    "DRAW_MODES",
    "ITEMS_LAYER_NAME",
    "PLANE_ALL",
    "PLANE_THIS",
    "SCREEN_REFERENCE_WIDTH_PT",
]
