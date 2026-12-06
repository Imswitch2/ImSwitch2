"""Read what a napari viewer shows into a :class:`~.figure_export.FigureSpec`.

Duck-typed against napari's layer API (``data``, ``scale``, ``translate``,
``visible``, ``colormap``, ``contrast_limits``, ``gamma``, ``opacity``,
``blending``, shapes' ``shape_type`` / ``edge_color`` ...) so it imports no
napari and works with a full ``Viewer`` or a headless ``ViewerModel``.

What is captured, bottom to top in layer order:

* every visible **Image** layer, as the plane on screen (the current slider
  position of every axis not displayed), with its colormap, limits, gamma,
  opacity and blending;
* every visible **Labels** layer, coloured by its own colormap (outlines only
  when napari draws contours), as a raster overlay;
* every visible **Shapes** layer (ROI outlines) and **Points** layer, as
  vectors -- except the annotation layers, whose source of truth is the
  :class:`~.annotations.AnnotationSet` handed in.

The first visible image (or labels) layer is the reference grid. A layer on
a different grid (another pixel size or offset) is resampled onto it with
nearest-neighbour sampling, which is exact when its pixels are a whole
multiple of the reference pixels; rotation, shear and affine transforms are
not applied.
"""

from __future__ import annotations

import math

import numpy as np

from imswitch.improcess.model.annotations import AnnotationSet, display_unit
from imswitch.improcess.model.figure_export import (
    BLEND_ADDITIVE,
    BLEND_MINIMUM,
    BLEND_OPAQUE,
    BLEND_TRANSLUCENT,
    ColormapSpec,
    FigureSpec,
    ImageLayerSpec,
    RasterOverlaySpec,
    VectorShape,
    hex_color,
)

#: Layer metadata key that marks the annotation layers (never captured as
#: overlays: the annotation model is drawn instead).
ANNOTATION_LAYER_ROLE_KEY = "improcess_annotation_role"


class CaptureError(ValueError):
    """The viewer shows nothing that can be exported as a 2-D figure."""


def _kind(layer) -> str:
    return type(layer).__name__


def _is_annotation_layer(layer) -> bool:
    return bool((getattr(layer, "metadata", None) or {}).get(ANNOTATION_LAYER_ROLE_KEY))


def _blending(layer) -> str:
    value = str(getattr(getattr(layer, "blending", ""), "value", getattr(layer, "blending", "")))
    if value == BLEND_ADDITIVE:
        return BLEND_ADDITIVE
    if value == BLEND_MINIMUM:
        return BLEND_MINIMUM
    if value == BLEND_OPAQUE:
        return BLEND_OPAQUE
    return BLEND_TRANSLUCENT


def displayed_axes(viewer) -> tuple[int, int]:
    """World indices of the (row, column) axes on the 2-D canvas."""
    dims = viewer.dims
    if int(dims.ndisplay) != 2:
        raise CaptureError("switch the viewer to 2-D to export a figure")
    order = [int(i) for i in dims.order]
    return order[-2], order[-1]


def current_plane(viewer) -> dict[str, int]:
    """``{axis label: slider index}`` of every axis not on the canvas."""
    dims = viewer.dims
    row, col = displayed_axes(viewer)
    labels = [str(label) for label in dims.axis_labels]
    steps = [int(step) for step in dims.current_step]
    return {labels[i]: steps[i] for i in range(len(labels)) if i not in (row, col)}


def displayed_axis_labels(viewer) -> tuple[str, str]:
    row, col = displayed_axes(viewer)
    labels = [str(label) for label in viewer.dims.axis_labels]
    return labels[row], labels[col]


def _layer_axes(layer, viewer) -> tuple[int, int, int]:
    """``(offset, row axis, col axis)`` of ``layer``'s data for the canvas axes."""
    ndim = int(layer.ndim)
    offset = int(viewer.dims.ndim) - ndim
    row, col = displayed_axes(viewer)
    return offset, row - offset, col - offset


def _plane(layer, viewer, data=None) -> np.ndarray:
    """The 2-D (or 2-D RGB) plane of ``layer`` at the current slider position."""
    data = layer.data if data is None else data
    offset, row, col = _layer_axes(layer, viewer)
    if row < 0 or col < 0:
        raise CaptureError(f"layer {layer.name!r} has no data on the displayed axes")
    point = list(viewer.dims.point)
    scale = list(layer.scale)
    translate = list(layer.translate)
    shape = list(data.shape)
    index = []
    for axis in range(int(layer.ndim)):
        if axis in (row, col):
            index.append(slice(None))
            continue
        position = (float(point[axis + offset]) - float(translate[axis])) / float(scale[axis])
        index.append(int(np.clip(round(position), 0, shape[axis] - 1)))
    plane = np.asarray(data[tuple(index)])
    if row > col:
        plane = np.swapaxes(plane, 0, 1)
    return plane


def _grid(layer, viewer) -> tuple[tuple[float, float], tuple[float, float]]:
    _offset, row, col = _layer_axes(layer, viewer)
    scale = list(layer.scale)
    translate = list(layer.translate)
    return (float(scale[row]), float(scale[col])), (float(translate[row]), float(translate[col]))


def _resample_indices(n_ref, ref_scale, ref_origin, scale, origin, size):
    """For each reference index, the layer index (or -1 outside it)."""
    world = ref_origin + np.arange(n_ref) * ref_scale
    index = np.round((world - origin) / scale).astype(int)
    index[(index < 0) | (index >= size)] = -1
    return index


def _on_reference(plane, grid, ref_grid, ref_shape, fill):
    """``plane`` resampled onto the reference grid (identity when grids match)."""
    (sy, sx), (oy, ox) = grid
    (ry, rx), (ry0, rx0) = ref_grid
    if plane.shape[:2] == tuple(ref_shape) and np.allclose((sy, sx, oy, ox), (ry, rx, ry0, rx0)):
        return plane
    rows = _resample_indices(ref_shape[0], ry, ry0, sy, oy, plane.shape[0])
    cols = _resample_indices(ref_shape[1], rx, rx0, sx, ox, plane.shape[1])
    out_shape = tuple(ref_shape) + plane.shape[2:]
    out = np.full(out_shape, fill, dtype=np.result_type(plane.dtype, type(fill)))
    valid_r = rows >= 0
    valid_c = cols >= 0
    out[np.ix_(valid_r, valid_c)] = plane[np.ix_(rows[valid_r], cols[valid_c])]
    return out


def _labels_rgba(layer, plane) -> np.ndarray:
    values = np.asarray(plane)
    try:
        rgba = np.asarray(layer.colormap.map(values), dtype=np.float64)
    except Exception:
        rng = np.random.default_rng(0)
        palette = rng.random((max(1, int(values.max()) + 1), 4))
        palette[:, 3] = 1.0
        palette[0] = 0.0
        rgba = palette[np.clip(values, 0, len(palette) - 1)]
    rgba = rgba.reshape(values.shape + (4,)).copy()
    rgba[values == 0] = 0.0
    contour = int(getattr(layer, "contour", 0) or 0)
    if contour > 0:
        edge = np.zeros(values.shape, dtype=bool)
        edge[1:, :] |= values[1:, :] != values[:-1, :]
        edge[:-1, :] |= values[:-1, :] != values[1:, :]
        edge[:, 1:] |= values[:, 1:] != values[:, :-1]
        edge[:, :-1] |= values[:, :-1] != values[:, 1:]
        rgba[~edge] = 0.0
    return rgba


def _rgba_row(colors, index) -> tuple[str, float]:
    colors = np.asarray(colors, dtype=float)
    if colors.ndim == 1:
        row = colors
    elif len(colors) == 0:
        return "#ffffff", 0.0
    else:
        row = colors[min(index, len(colors) - 1)]
    alpha = float(row[3]) if len(row) > 3 else 1.0
    return hex_color(row), alpha


def _in_slice(vertices, layer, viewer, tolerance=0.5) -> bool:
    """Whether an N-D shape/point lies in the displayed slice."""
    offset, row, col = _layer_axes(layer, viewer)
    point = list(viewer.dims.point)
    scale = list(layer.scale)
    translate = list(layer.translate)
    for axis in range(int(layer.ndim)):
        if axis in (row, col):
            continue
        wanted = (float(point[axis + offset]) - float(translate[axis])) / float(scale[axis])
        if np.any(np.abs(np.asarray(vertices)[:, axis] - wanted) > tolerance):
            return False
    return True


def _to_world_2d(vertices, layer, viewer) -> np.ndarray:
    _offset, row, col = _layer_axes(layer, viewer)
    scale = np.asarray(layer.scale, dtype=float)
    translate = np.asarray(layer.translate, dtype=float)
    vertices = np.asarray(vertices, dtype=float)
    world = vertices * scale + translate
    return world[:, [row, col]]


def _shapes(layer, viewer, reference_px: float) -> list[VectorShape]:
    out = []
    opacity = float(getattr(layer, "opacity", 1.0))
    scale = np.asarray(layer.scale, dtype=float)
    _offset, row, col = _layer_axes(layer, viewer)
    mean_scale = float(np.mean(scale[[row, col]]))
    for index, (vertices, shape_type) in enumerate(zip(layer.data, layer.shape_type)):
        vertices = np.asarray(vertices, dtype=float)
        if int(layer.ndim) > 2 and not _in_slice(vertices, layer, viewer):
            continue
        edge, edge_alpha = _rgba_row(layer.edge_color, index)
        face, face_alpha = _rgba_row(layer.face_color, index)
        widths = np.atleast_1d(np.asarray(layer.edge_width, dtype=float))
        width_world = float(widths[min(index, len(widths) - 1)]) * mean_scale
        kind = {"path": "path", "line": "line", "rectangle": "rectangle",
                "ellipse": "ellipse", "polygon": "polygon"}.get(str(shape_type), "polygon")
        out.append(VectorShape(
            kind=kind,
            vertices=_to_world_2d(vertices, layer, viewer),
            edge_color=edge, edge_opacity=edge_alpha * opacity,
            face_color=face if kind not in ("path", "line") else None,
            face_opacity=face_alpha * opacity,
            line_width_image_px=width_world / reference_px,
        ))
    return out


def _points(layer, viewer, reference_px: float) -> list[VectorShape]:
    out = []
    opacity = float(getattr(layer, "opacity", 1.0))
    scale = np.asarray(layer.scale, dtype=float)
    _offset, row, col = _layer_axes(layer, viewer)
    mean_scale = float(np.mean(scale[[row, col]]))
    data = np.asarray(layer.data, dtype=float)
    sizes = np.atleast_1d(np.asarray(getattr(layer, "size", 1.0), dtype=float))
    border = getattr(layer, "border_color", getattr(layer, "edge_color", None))
    border_widths = np.atleast_1d(np.asarray(getattr(layer, "border_width", 0.0), dtype=float))
    relative = bool(getattr(layer, "border_width_is_relative", False))
    for index, vertex in enumerate(data):
        if int(layer.ndim) > 2 and not _in_slice(vertex[None, :], layer, viewer):
            continue
        size = float(sizes[min(index, len(sizes) - 1)]) * mean_scale
        face, face_alpha = _rgba_row(layer.face_color, index)
        edge, edge_alpha = _rgba_row(border if border is not None else [[1, 1, 1, 1]], index)
        width = float(border_widths[min(index, len(border_widths) - 1)])
        width_world = width * size if relative else width * mean_scale
        out.append(VectorShape(
            kind="point", vertices=_to_world_2d(vertex[None, :], layer, viewer),
            edge_color=edge, edge_opacity=edge_alpha * opacity,
            face_color=face, face_opacity=face_alpha * opacity,
            size=size, line_width_image_px=width_world / reference_px,
        ))
    return out


def view_crop(viewer, spec: FigureSpec, canvas_size=None) -> tuple[int, int, int, int]:
    """The reference-grid pixels inside the current camera view."""
    camera = viewer.camera
    center = list(camera.center)[-2:]
    zoom = float(camera.zoom)
    height, width = canvas_size or getattr(viewer, "_canvas_size", (600, 800))
    half_h = float(height) / 2.0 / zoom
    half_w = float(width) / 2.0 / zoom
    (py, px), (oy, ox) = spec.pixel_size, spec.origin
    rows, cols = spec.full_shape()
    r0 = math.floor((center[0] - half_h - oy) / py + 0.5)
    r1 = math.ceil((center[0] + half_h - oy) / py + 0.5)
    c0 = math.floor((center[1] - half_w - ox) / px + 0.5)
    c1 = math.ceil((center[1] + half_w - ox) / px + 0.5)
    return max(0, r0), min(rows, r1), max(0, c0), min(cols, c1)


def capture_viewer(
    viewer,
    *,
    annotations: AnnotationSet | None = None,
    include_overlays: bool = True,
    include_annotations: bool = True,
    crop_to_view: bool = False,
    canvas_size=None,
    unit: str | None = None,
) -> FigureSpec:
    """A :class:`FigureSpec` of what ``viewer`` shows now (options left default)."""
    layers = [layer for layer in viewer.layers
              if getattr(layer, "visible", True) and not _is_annotation_layer(layer)]
    reference = next((layer for layer in layers if _kind(layer) == "Image"), None)
    if reference is None:
        reference = next((layer for layer in layers if _kind(layer) == "Labels"), None)
    if reference is None:
        raise CaptureError("no visible image to export")
    ref_grid = _grid(reference, viewer)
    ref_plane = _plane(reference, viewer)
    ref_shape = ref_plane.shape[:2]
    if min(ref_shape) < 1:
        raise CaptureError("the displayed plane is empty")
    metadata = getattr(reference, "metadata", None) or {}
    if unit is None:
        unit = metadata.get("scale_unit") or getattr(getattr(viewer, "scale_bar", None), "unit", None) or "px"
    spec = FigureSpec(
        pixel_size=ref_grid[0], origin=ref_grid[1], unit=display_unit(unit),
        grid_shape=tuple(int(v) for v in ref_shape),
        title=str(getattr(reference, "name", "")),
    )
    reference_px = float(np.mean(ref_grid[0]))
    for layer in layers:
        kind = _kind(layer)
        try:
            if kind == "Image":
                plane = _plane(layer, viewer)
                rgb = bool(getattr(layer, "rgb", False))
                plane = _on_reference(plane.astype(np.float64), _grid(layer, viewer),
                                      ref_grid, ref_shape, np.nan)
                spec.image_layers.append(ImageLayerSpec(
                    name=str(layer.name),
                    data=plane,
                    colormap=ColormapSpec.from_napari(layer.colormap),
                    contrast_limits=tuple(float(v) for v in layer.contrast_limits),
                    gamma=float(getattr(layer, "gamma", 1.0)),
                    opacity=float(getattr(layer, "opacity", 1.0)),
                    blending=_blending(layer),
                    rgb=rgb,
                ))
            elif kind == "Labels" and include_overlays:
                plane = _plane(layer, viewer)
                rgba = _labels_rgba(layer, plane)
                rgba = _on_reference(rgba, _grid(layer, viewer), ref_grid, ref_shape, 0.0)
                spec.raster_overlays.append(RasterOverlaySpec(
                    name=str(layer.name), rgba=rgba,
                    opacity=float(getattr(layer, "opacity", 1.0)),
                    blending=_blending(layer),
                ))
            elif kind == "Shapes" and include_overlays:
                spec.vector_overlays.extend(_shapes(layer, viewer, reference_px))
            elif kind == "Points" and include_overlays:
                spec.vector_overlays.extend(_points(layer, viewer, reference_px))
        except CaptureError:
            continue
    if annotations is not None and include_annotations:
        try:
            axes_match = tuple(annotations.plane_axes) == displayed_axis_labels(viewer)
        except Exception:
            axes_match = True
        if axes_match or len(viewer.dims.axis_labels) <= 2:
            converted = annotations.converted(spec.unit, spec.pixel_size)
            spec.annotations = converted.visible_on(current_plane(viewer))
    if crop_to_view:
        spec.crop = view_crop(viewer, spec, canvas_size)
    return spec


__all__ = [
    "ANNOTATION_LAYER_ROLE_KEY",
    "CaptureError",
    "capture_viewer",
    "current_plane",
    "displayed_axes",
    "displayed_axis_labels",
    "view_crop",
]
