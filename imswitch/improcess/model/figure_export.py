"""Publication figures of a displayed result: the model and its renderers.

A :class:`FigureSpec` is everything a figure shows, independent of Qt widgets
and of napari: the 2-D plane of each visible image layer with the colormap,
contrast limits, gamma, opacity and blending it is shown with; raster overlays
(label masks); vector overlays (ROI outlines, points); the annotations of
:mod:`imswitch.improcess.model.annotations`; a scale bar, a channel legend and
a colour bar; the physical pixel size and unit; and the crop.

Renderers
---------

* :func:`render_svg` writes SVG directly. All image layers are composited into
  **one** bitmap, embedded as a base64 PNG with one bitmap pixel per image
  pixel (no resampling; ``image-rendering: pixelated`` asks viewers not to
  smooth it when scaling). Everything else is a true vector element: text
  stays ``<text>`` with its size in points, shapes are paths.
* :func:`rasterize` (PNG/TIFF) and :func:`write_pdf` go through Qt's painter:
  the composited bitmap is drawn with nearest-neighbour scaling, and the
  vector part of the very same SVG is drawn on top with ``QSvgRenderer``. The
  PDF keeps the bitmap at its native size and the text as text.

Coordinates
-----------

The SVG user unit is the **point** (1/72 inch), so font sizes and line widths
given in pt are written as they are. Vectors in the spec are in **physical
units** (the result's ``scale_unit``; pixels when it has no calibration) in
napari's ``(y, x)`` order, the same world coordinates napari uses: the centre
of pixel ``(r, c)`` of the reference grid is at ``origin + (r, c) * pixel_size``
and the pixel covers half a pixel either side of it.

Colours
-------

:class:`ColormapSpec` reproduces ``napari.utils.Colormap.map`` (control points,
linear or zero-order interpolation), and :func:`composite_rgba` reproduces the
napari canvas: values are normalised by the contrast limits, clipped, raised
to ``gamma``, looked up, multiplied by the layer opacity and blended in layer
order onto the canvas colour (black) -- ``translucent`` as alpha blending,
``additive`` as a clipped sum, ``minimum`` as a per-channel minimum and
``opaque`` as replacement.
"""

from __future__ import annotations

import base64
import io
import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Sequence
from xml.sax.saxutils import escape

import numpy as np

from imswitch.imcommon.model.colormaps import NAN_COLORMAPS
from imswitch.improcess.model.annotations import (
    ARROW,
    ELLIPSE,
    LINE,
    POLYLINE,
    RECTANGLE,
    SCALEBAR,
    TEXT,
    Annotation,
    format_length,
    display_unit,
)

# ---------------------------------------------------------------------------
# constants (units in the names)
# ---------------------------------------------------------------------------

POINTS_PER_INCH = 72.0
MM_PER_INCH = 25.4

#: A journal single column; the default printed width of the image.
DEFAULT_WIDTH_MM = 85.0
DEFAULT_DPI = 300
MIN_DPI = 36
MAX_DPI = 2400
#: "1 image pixel = N output pixels" default and limits.
DEFAULT_PIXEL_SCALE = 4
MAX_PIXEL_SCALE = 64
#: Largest raster the exporter will allocate (pixels per side).
MAX_RASTER_SIDE_PX = 20000

DEFAULT_FONT_SIZE_PT = 8.0
DEFAULT_FONT_FAMILY = "Arial, Helvetica, 'DejaVu Sans', sans-serif"
#: Vertical offset of a baseline below the visual centre of a line of text,
#: as a fraction of the font size (half the cap height of common sans fonts).
TEXT_CENTER_BASELINE_EM = 0.35
#: Gap between the image edge and a corner item (scale bar, legend), in pt.
CORNER_MARGIN_PT = 6.0
#: Gap between a scale bar and its label, in pt.
SCALEBAR_LABEL_GAP_PT = 2.0
DEFAULT_SCALEBAR_THICKNESS_PT = 3.0
#: An automatic scale bar is the largest 1-2-5 length at most this fraction
#: of the visible image width.
AUTO_SCALEBAR_FRACTION = 0.2
NICE_MANTISSAS = (1.0, 2.0, 5.0)
#: Legend line spacing, as a multiple of its font size.
LEGEND_LINE_SPACING_EM = 1.3
#: Colour bar geometry, in pt.
COLORBAR_GAP_PT = 6.0
COLORBAR_WIDTH_PT = 8.0
COLORBAR_LABEL_GAP_PT = 3.0
#: Average glyph advance of a sans font, as a fraction of its size; used to
#: reserve room for the colour bar's numbers.
AVERAGE_GLYPH_EM = 0.6
COLORBAR_STEPS = 256
#: Automatic arrowhead size, in pt (an arrow whose head length or width is 0):
#: the larger of a minimum and a multiple of the arrow's line width; its
#: half-width is a fraction of its length.
ARROW_HEAD_MIN_LENGTH_PT = 4.0
ARROW_HEAD_LENGTH_PER_LINE_WIDTH = 4.0
ARROW_HEAD_HALF_WIDTH_FRACTION = 0.4
#: Points-layer markers smaller than this are drawn at this size, in pt.
MIN_MARKER_DIAMETER_PT = 1.0
MIN_OVERLAY_LINE_WIDTH_PT = 0.5
#: The colour a channel is named in, in the legend: its LUT near the top (the
#: very top of a "clip" LUT is the saturation colour, not the channel colour).
LEGEND_COLOR_POSITION = 0.99
#: Number of samples when a colormap is read from a function.
COLORMAP_SAMPLES = 256

BACKGROUNDS = {"black": "#000000", "white": "#ffffff", "transparent": None}
#: The napari canvas behind the image layers.
CANVAS_RGB = (0.0, 0.0, 0.0)

FORMATS = ("svg", "pdf", "png", "tiff")
FORMAT_SUFFIXES = {"svg": ".svg", "pdf": ".pdf", "png": ".png", "tiff": ".tif"}

CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")

BLEND_TRANSLUCENT = "translucent"
BLEND_ADDITIVE = "additive"
BLEND_MINIMUM = "minimum"
BLEND_OPAQUE = "opaque"


# ---------------------------------------------------------------------------
# colormaps
# ---------------------------------------------------------------------------


@dataclass
class ColormapSpec:
    """A colormap as napari applies it: ``map(t)`` for ``t`` in ``[0, 1]``."""

    name: str
    colors: np.ndarray  # (N, 4) RGBA floats in [0, 1]
    controls: np.ndarray  # (N,) for linear, (N + 1,) for zero-order
    interpolation: str = "linear"

    def map(self, values) -> np.ndarray:
        values = np.asarray(values, dtype=np.float64)
        colors = np.asarray(self.colors, dtype=np.float64)
        controls = np.asarray(self.controls, dtype=np.float64)
        if self.interpolation == "zero":
            indices = np.clip(
                np.searchsorted(controls, values, side="right") - 1,
                0, len(colors) - 1,
            )
            out = colors[indices]
        else:
            out = np.stack(
                [np.interp(values, controls, colors[:, i]) for i in range(4)],
                axis=-1,
            )
        return np.where(np.isnan(values)[..., None], 0.0, out)

    def color_at(self, position: float) -> tuple[float, float, float]:
        rgba = self.map(np.asarray([position]))[0]
        return float(rgba[0]), float(rgba[1]), float(rgba[2])

    @classmethod
    def from_napari(cls, colormap) -> "ColormapSpec":
        """Copy a napari ``Colormap`` (duck-typed: colors/controls/interpolation)."""
        colors = np.asarray(getattr(colormap, "colors"), dtype=np.float64)
        if colors.shape[-1] == 3:
            colors = np.concatenate([colors, np.ones((len(colors), 1))], axis=1)
        interpolation = str(getattr(getattr(colormap, "interpolation", "linear"), "value",
                                    getattr(colormap, "interpolation", "linear")))
        controls = getattr(colormap, "controls", None)
        if controls is None:
            controls = np.linspace(0.0, 1.0, len(colors) + (1 if interpolation == "zero" else 0))
        return cls(
            name=str(getattr(colormap, "name", "custom")),
            colors=colors,
            controls=np.asarray(controls, dtype=np.float64),
            interpolation="zero" if interpolation == "zero" else "linear",
        )


def _two_point(name: str, rgb) -> ColormapSpec:
    return ColormapSpec(
        name=name,
        colors=np.array([[0.0, 0.0, 0.0, 1.0], [*rgb, 1.0]]),
        controls=np.array([0.0, 1.0]),
    )


#: Grayclip as ImSwitch registers it in napari: a 255-step gray ramp whose
#: last colour is red (see ``naparitools.addNapariGrayclipColormap``).
GRAYCLIP_STEPS = 255


def _grayclip() -> ColormapSpec:
    colors = [[i / 255, i / 255, i / 255, 1.0] for i in range(GRAYCLIP_STEPS)]
    colors.append([1.0, 0.0, 0.0, 1.0])
    colors = np.asarray(colors)
    return ColormapSpec("grayclip", colors, np.linspace(0.0, 1.0, len(colors)))


_SIMPLE_COLORMAPS = {
    "gray": (1.0, 1.0, 1.0),
    "grey": (1.0, 1.0, 1.0),
    "red": (1.0, 0.0, 0.0),
    "green": (0.0, 1.0, 0.0),
    "blue": (0.0, 0.0, 1.0),
    "cyan": (0.0, 1.0, 1.0),
    "magenta": (1.0, 0.0, 1.0),
    "yellow": (1.0, 1.0, 0.0),
}


def colormap_from_name(name: str) -> ColormapSpec:
    """A colormap by its ImSwitch/napari name.

    The simple ramps and grayclip are built here, exactly as napari has them;
    anything else is asked of napari (which knows vispy's and matplotlib's
    maps) and, without napari, of matplotlib.
    """
    key = str(name or "gray").lower()
    key = NAN_COLORMAPS.get(key, key)  # the same map; NaN is not drawn in a figure
    if key == "grayclip":
        return _grayclip()
    if key in _SIMPLE_COLORMAPS:
        return _two_point(key, _SIMPLE_COLORMAPS[key])
    try:
        from napari.utils.colormaps import ensure_colormap

        return ColormapSpec.from_napari(ensure_colormap(key))
    except Exception:
        pass
    try:
        from matplotlib import colormaps

        cmap = colormaps[key]
        samples = np.linspace(0.0, 1.0, COLORMAP_SAMPLES)
        return ColormapSpec(key, np.asarray(cmap(samples)), samples)
    except Exception:
        return _two_point(key, (1.0, 1.0, 1.0))


# ---------------------------------------------------------------------------
# the model
# ---------------------------------------------------------------------------


@dataclass
class ImageLayerSpec:
    """One visible image layer, as its displayed plane on the reference grid."""

    name: str
    data: np.ndarray  # (H, W) values, or (H, W, 3|4) when rgb
    colormap: ColormapSpec = field(default_factory=lambda: colormap_from_name("gray"))
    contrast_limits: tuple[float, float] = (0.0, 1.0)
    gamma: float = 1.0
    opacity: float = 1.0
    blending: str = BLEND_TRANSLUCENT
    rgb: bool = False
    #: Shown in the channel legend.
    in_legend: bool = True


@dataclass
class RasterOverlaySpec:
    """A raster overlay already in colour (a label mask), on the reference grid."""

    name: str
    rgba: np.ndarray  # (H, W, 4) floats in [0, 1]
    opacity: float = 1.0
    blending: str = BLEND_TRANSLUCENT


@dataclass
class VectorShape:
    """A vector overlay element in physical ``(y, x)`` coordinates.

    ``kind`` is ``polygon``, ``path`` (open polyline), ``line``, ``rectangle``
    (4 vertices), ``ellipse`` (4 bounding-box vertices) or ``point``
    (one vertex, ``size`` is the diameter in physical units).
    """

    kind: str
    vertices: np.ndarray
    edge_color: str = "#ffff00"
    edge_opacity: float = 1.0
    face_color: str | None = None
    face_opacity: float = 0.0
    line_width_pt: float = 1.0
    #: When set, the line width in reference-grid pixels (a napari layer's
    #: edge width scales with the image); wins over ``line_width_pt``.
    line_width_image_px: float | None = None
    size: float = 0.0


@dataclass
class ScaleBarSpec:
    """The figure's own scale bar (independent of napari's on-screen one)."""

    length: float | None = None  # physical units; None = automatic
    position: str = "bottom-right"
    color: str = "#ffffff"
    thickness_pt: float = DEFAULT_SCALEBAR_THICKNESS_PT
    show_label: bool = True
    font_size_pt: float = DEFAULT_FONT_SIZE_PT


@dataclass
class LegendSpec:
    position: str = "top-left"
    font_size_pt: float = DEFAULT_FONT_SIZE_PT


@dataclass
class ColorBarSpec:
    font_size_pt: float = DEFAULT_FONT_SIZE_PT
    label: str = ""


@dataclass
class FigureSize:
    """How big the output is.

    ``mode == "width"``: the image is ``width_mm`` wide when printed at
    ``dpi``. ``mode == "pixel_scale"``: one image pixel becomes
    ``pixel_scale`` output pixels at ``dpi``.
    """

    mode: str = "width"
    width_mm: float = DEFAULT_WIDTH_MM
    dpi: float = DEFAULT_DPI
    pixel_scale: float = DEFAULT_PIXEL_SCALE


@dataclass
class FigureSpec:
    image_layers: list[ImageLayerSpec] = field(default_factory=list)
    raster_overlays: list[RasterOverlaySpec] = field(default_factory=list)
    vector_overlays: list[VectorShape] = field(default_factory=list)
    annotations: list[Annotation] = field(default_factory=list)
    #: ``(y, x)`` physical size of one reference-grid pixel.
    pixel_size: tuple[float, float] = (1.0, 1.0)
    #: ``(y, x)`` physical position of the centre of pixel (0, 0).
    origin: tuple[float, float] = (0.0, 0.0)
    unit: str = "px"
    #: ``(row0, row1, col0, col1)``, half-open, of the reference grid; None = all.
    crop: tuple[int, int, int, int] | None = None
    scale_bar: ScaleBarSpec | None = None
    legend: LegendSpec | None = None
    colorbar: ColorBarSpec | None = None
    background: str = "black"
    size: FigureSize = field(default_factory=FigureSize)
    font_family: str = DEFAULT_FONT_FAMILY
    title: str = ""
    #: Shape of the reference grid, when there are no image layers to read it from.
    grid_shape: tuple[int, int] | None = None

    # -- grid ---------------------------------------------------------------

    def full_shape(self) -> tuple[int, int]:
        for layer in self.image_layers:
            return int(layer.data.shape[0]), int(layer.data.shape[1])
        for overlay in self.raster_overlays:
            return int(overlay.rgba.shape[0]), int(overlay.rgba.shape[1])
        if self.grid_shape is not None:
            return int(self.grid_shape[0]), int(self.grid_shape[1])
        raise ValueError("the figure has no image to export")

    def crop_box(self) -> tuple[int, int, int, int]:
        rows, cols = self.full_shape()
        if self.crop is None:
            return 0, rows, 0, cols
        r0, r1, c0, c1 = (int(v) for v in self.crop)
        r0, r1 = max(0, min(r0, rows)), max(0, min(r1, rows))
        c0, c1 = max(0, min(c0, cols)), max(0, min(c1, cols))
        if r1 <= r0 or c1 <= c0:
            raise ValueError("the crop holds no pixels")
        return r0, r1, c0, c1

    def cropped_shape(self) -> tuple[int, int]:
        r0, r1, c0, c1 = self.crop_box()
        return r1 - r0, c1 - c0


# ---------------------------------------------------------------------------
# compositing
# ---------------------------------------------------------------------------


def layer_rgba(layer: ImageLayerSpec) -> np.ndarray:
    """``(H, W, 4)`` colour of one image layer before its opacity is applied."""
    data = np.asarray(layer.data)
    lo, hi = (float(v) for v in layer.contrast_limits)
    span = hi - lo if hi != lo else 1.0
    if layer.rgb:
        values = (data.astype(np.float64) - lo) / span
        values = np.clip(values, 0.0, 1.0)
        if layer.gamma != 1.0:
            values = values ** float(layer.gamma)
        if values.shape[-1] == 3:
            values = np.concatenate([values, np.ones(values.shape[:-1] + (1,))], axis=-1)
        missing = np.isnan(values).any(axis=-1)
        values = np.nan_to_num(values)
        values[missing] = 0.0
        return values
    values = (data.astype(np.float64) - lo) / span
    values = np.clip(values, 0.0, 1.0)
    if layer.gamma != 1.0:
        values = values ** float(layer.gamma)
    return layer.colormap.map(values)


def _blend(dst: np.ndarray, src_rgb: np.ndarray, alpha: np.ndarray, mode: str) -> np.ndarray:
    alpha = alpha[..., None]
    if mode == BLEND_ADDITIVE:
        return np.clip(dst + src_rgb * alpha, 0.0, 1.0)
    if mode == BLEND_MINIMUM:
        return np.minimum(dst, src_rgb * alpha + dst * (1.0 - alpha))
    if mode == BLEND_OPAQUE:
        return src_rgb.copy()
    # translucent, translucent_no_depth and anything unknown
    return src_rgb * alpha + dst * (1.0 - alpha)


def composite_rgba(spec: FigureSpec) -> np.ndarray:
    """The image the viewer shows, cropped: ``(h, w, 4)`` uint8, opaque.

    Raster overlays are blended after the image layers, in their order.
    """
    r0, r1, c0, c1 = spec.crop_box()
    h, w = r1 - r0, c1 - c0
    out = np.empty((h, w, 3), dtype=np.float64)
    out[...] = CANVAS_RGB
    for layer in spec.image_layers:
        cropped = replace(layer, data=np.asarray(layer.data)[r0:r1, c0:c1])
        rgba = layer_rgba(cropped)
        out = _blend(out, rgba[..., :3], rgba[..., 3] * float(layer.opacity), layer.blending)
    for overlay in spec.raster_overlays:
        rgba = np.asarray(overlay.rgba, dtype=np.float64)[r0:r1, c0:c1]
        out = _blend(out, rgba[..., :3], rgba[..., 3] * float(overlay.opacity), overlay.blending)
    rgb8 = np.round(np.clip(out, 0.0, 1.0) * 255.0).astype(np.uint8)
    alpha = np.full((h, w, 1), 255, dtype=np.uint8)
    return np.concatenate([rgb8, alpha], axis=-1)


def png_bytes(rgba: np.ndarray) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(rgba), mode="RGBA").save(buffer, format="PNG")
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------


def nice_length(maximum: float) -> float:
    """The largest 1-2-5 x 10^n not above ``maximum`` (> 0)."""
    if not maximum > 0 or not math.isfinite(maximum):
        return 0.0
    exponent = math.floor(math.log10(maximum))
    best = 0.0
    for power in (exponent - 1, exponent):
        for mantissa in NICE_MANTISSAS:
            candidate = mantissa * 10.0 ** power
            if candidate <= maximum * (1 + 1e-12):
                best = max(best, candidate)
    return best


@dataclass
class Layout:
    """Where everything goes, in points."""

    image_rows: int
    image_cols: int
    pt_per_px: float  # points per image pixel (square pixels on paper)
    image_x0_pt: float
    image_y0_pt: float
    image_w_pt: float
    image_h_pt: float
    width_pt: float
    height_pt: float
    dpi: float
    #: Image pixels per *physical* unit along x and y (for anisotropic grids
    #: the figure still draws square pixels).
    crop_r0: int
    crop_c0: int

    def raster_size(self, dpi: float | None = None) -> tuple[int, int]:
        dpi = float(dpi or self.dpi)
        return (
            max(1, int(round(self.width_pt / POINTS_PER_INCH * dpi))),
            max(1, int(round(self.height_pt / POINTS_PER_INCH * dpi))),
        )


def _number_text(value: float) -> str:
    return f"{value:.4g}"


def compute_layout(spec: FigureSpec) -> Layout:
    r0, r1, c0, c1 = spec.crop_box()
    rows, cols = r1 - r0, c1 - c0
    size = spec.size
    dpi = float(size.dpi)
    if size.mode == "pixel_scale":
        width_in = cols * float(size.pixel_scale) / dpi
    else:
        width_in = float(size.width_mm) / MM_PER_INCH
    image_w_pt = width_in * POINTS_PER_INCH
    pt_per_px = image_w_pt / cols
    image_h_pt = rows * pt_per_px
    right = 0.0
    if spec.colorbar is not None and _colorbar_layer(spec) is not None:
        layer = _colorbar_layer(spec)
        texts = [_number_text(v) for v in layer.contrast_limits]
        widest = max(len(text) for text in texts) * AVERAGE_GLYPH_EM * spec.colorbar.font_size_pt
        right = COLORBAR_GAP_PT + COLORBAR_WIDTH_PT + COLORBAR_LABEL_GAP_PT + widest
        if spec.colorbar.label:
            right += COLORBAR_LABEL_GAP_PT + spec.colorbar.font_size_pt * LEGEND_LINE_SPACING_EM
    return Layout(
        image_rows=rows, image_cols=cols, pt_per_px=pt_per_px,
        image_x0_pt=0.0, image_y0_pt=0.0,
        image_w_pt=image_w_pt, image_h_pt=image_h_pt,
        width_pt=image_w_pt + right, height_pt=image_h_pt,
        dpi=dpi, crop_r0=r0, crop_c0=c0,
    )


def _colorbar_layer(spec: FigureSpec) -> ImageLayerSpec | None:
    """The one single-channel layer a colour bar describes, or None."""
    layers = [layer for layer in spec.image_layers if not layer.rgb]
    if len(layers) != 1:
        return None
    return layers[0]


class _Mapper:
    """Physical ``(y, x)`` -> figure ``(x_pt, y_pt)``."""

    def __init__(self, spec: FigureSpec, layout: Layout):
        self.py, self.px = (float(v) for v in spec.pixel_size)
        self.oy, self.ox = (float(v) for v in spec.origin)
        self.layout = layout

    def __call__(self, y: float, x: float) -> tuple[float, float]:
        L = self.layout
        col = (x - self.ox) / self.px + 0.5 - L.crop_c0
        row = (y - self.oy) / self.py + 0.5 - L.crop_r0
        return L.image_x0_pt + col * L.pt_per_px, L.image_y0_pt + row * L.pt_per_px

    def points(self, vertices) -> list[tuple[float, float]]:
        return [self(float(v[0]), float(v[1])) for v in np.asarray(vertices, dtype=float)]

    def length_x(self, physical: float) -> float:
        return physical / self.px * self.layout.pt_per_px

    def length_y(self, physical: float) -> float:
        return physical / self.py * self.layout.pt_per_px


# ---------------------------------------------------------------------------
# SVG
# ---------------------------------------------------------------------------


def _f(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".") if value != 0 else "0"


def _points_attr(points) -> str:
    return " ".join(f"{_f(x)},{_f(y)}" for x, y in points)


def _stroke(color: str, width_pt: float, opacity: float = 1.0) -> str:
    text = f'stroke="{escape(color)}" stroke-width="{_f(width_pt)}"'
    if opacity < 1.0:
        text += f' stroke-opacity="{_f(opacity)}"'
    return text


def _fill(color: str | None, opacity: float) -> str:
    if not color or opacity <= 0:
        return 'fill="none"'
    text = f'fill="{escape(color)}"'
    if opacity < 1.0:
        text += f' fill-opacity="{_f(opacity)}"'
    return text


def _text(x, y, string, *, size_pt, color, family, anchor="start", weight=None) -> str:
    weight_attr = f' font-weight="{weight}"' if weight else ""
    return (
        f'<text x="{_f(x)}" y="{_f(y)}" font-family="{escape(family, {chr(34): "&quot;"})}" '
        f'font-size="{_f(size_pt)}" fill="{escape(color)}" text-anchor="{anchor}"'
        f'{weight_attr}>{escape(str(string))}</text>'
    )


def _ellipse_from_box(points) -> tuple[float, float, float, float, float]:
    """``(cx, cy, rx, ry, angle_deg)`` of the ellipse inscribed in a 4-vertex box."""
    p = np.asarray(points, dtype=float)
    center = p.mean(axis=0)
    a = p[1] - p[0]
    b = p[3] - p[0] if len(p) > 3 else p[2] - p[1]
    rx, ry = np.linalg.norm(a) / 2.0, np.linalg.norm(b) / 2.0
    angle = math.degrees(math.atan2(a[1], a[0]))
    return float(center[0]), float(center[1]), float(rx), float(ry), angle


def _ellipse_element(points, style_attrs: str) -> str:
    cx, cy, rx, ry, angle = _ellipse_from_box(points)
    transform = f' transform="rotate({_f(angle)} {_f(cx)} {_f(cy)})"' if abs(angle) > 1e-9 else ""
    return (f'<ellipse cx="{_f(cx)}" cy="{_f(cy)}" rx="{_f(rx)}" ry="{_f(ry)}"'
            f'{transform} {style_attrs}/>')


def _vector_overlay_svg(shape: VectorShape, mapper: _Mapper) -> str:
    width = float(shape.line_width_pt)
    if shape.line_width_image_px is not None:
        width = float(shape.line_width_image_px) * mapper.layout.pt_per_px
    width = max(MIN_OVERLAY_LINE_WIDTH_PT, width)
    stroke = _stroke(shape.edge_color, width, shape.edge_opacity)
    if shape.kind == "point":
        x, y = mapper(*np.asarray(shape.vertices, dtype=float).reshape(-1)[:2])
        radius = max(MIN_MARKER_DIAMETER_PT, mapper.length_x(float(shape.size))) / 2.0
        return (f'<circle cx="{_f(x)}" cy="{_f(y)}" r="{_f(radius)}" {stroke} '
                f'{_fill(shape.face_color, shape.face_opacity)}/>')
    points = mapper.points(shape.vertices)
    fill = _fill(shape.face_color, shape.face_opacity)
    if shape.kind == "ellipse" and len(points) >= 4:
        return _ellipse_element(points, f"{stroke} {fill}")
    if shape.kind in ("polygon", "rectangle"):
        return f'<polygon points="{_points_attr(points)}" {stroke} {fill} stroke-linejoin="miter"/>'
    return (f'<polyline points="{_points_attr(points)}" {stroke} fill="none" '
            f'stroke-linecap="round" stroke-linejoin="round"/>')


def arrow_head_size(line_width_pt: float, head_length_pt: float = 0.0,
                    head_width_pt: float = 0.0) -> tuple[float, float]:
    """``(length, width)`` of an arrowhead in pt.

    A length or width of 0 is automatic: the length follows the line width
    (never below :data:`ARROW_HEAD_MIN_LENGTH_PT`), the width follows the
    length. A value above 0 is taken as it is, however small.
    """
    length = float(head_length_pt or 0.0)
    if not length > 0:
        length = max(ARROW_HEAD_MIN_LENGTH_PT,
                     ARROW_HEAD_LENGTH_PER_LINE_WIDTH * float(line_width_pt))
    width = float(head_width_pt or 0.0)
    if not width > 0:
        width = 2.0 * ARROW_HEAD_HALF_WIDTH_FRACTION * length
    return length, width


def arrow_geometry(tail, head, line_width_pt: float, *, units_per_pt: float = 1.0,
                   head_length_pt: float = 0.0, head_width_pt: float = 0.0):
    """Shaft end and triangle in the input coordinates (figure points by default).

    The shaft stops where the head begins, so a thick line never pokes
    through the tip. Returns ``(shaft_end, triangle)``; ``triangle`` is three
    ``(x, y)`` points with the tip first. The head's size is
    :func:`arrow_head_size`; a head longer than the arrow is scaled down to
    the arrow's length, keeping its proportions.
    """
    tail = np.asarray(tail, dtype=float)
    head = np.asarray(head, dtype=float)
    direction = head - tail
    length = float(np.linalg.norm(direction))
    if length <= 0:
        return tuple(head), [tuple(head)] * 3
    head_length, head_width = arrow_head_size(line_width_pt, head_length_pt, head_width_pt)
    head_length *= units_per_pt
    head_width *= units_per_pt
    if head_length >= length:
        head_width *= length / head_length
        head_length = length
    unit = direction / length
    normal = np.array([-unit[1], unit[0]])
    base = tail if head_length == length else head - unit * head_length
    half = head_width / 2.0
    triangle = [tuple(head), tuple(base + normal * half), tuple(base - normal * half)]
    return tuple(base), triangle


def _annotation_svg(item: Annotation, mapper: _Mapper, spec: FigureSpec) -> list[str]:
    style = item.style
    lw = float(style.line_width_pt)
    color = style.color
    fill = _fill(style.fill_color or color, style.fill_opacity) if style.fill else 'fill="none"'
    opacity_attr = f' opacity="{_f(style.opacity)}"' if style.opacity < 1.0 else ""
    out = []
    kind = item.kind
    if kind == TEXT:
        x, y = mapper(*item.points[0])
        out.append(_text(
            x, y + TEXT_CENTER_BASELINE_EM * style.font_size_pt, item.text,
            size_pt=style.font_size_pt, color=color, family=spec.font_family,
            anchor="middle",
        ))
    elif kind in (LINE, POLYLINE):
        points = mapper.points(item.points)
        if kind == POLYLINE and item.closed:
            out.append(f'<polygon points="{_points_attr(points)}" {_stroke(color, lw)} {fill} '
                       f'stroke-linejoin="round"/>')
        else:
            out.append(f'<polyline points="{_points_attr(points)}" {_stroke(color, lw)} '
                       f'fill="none" stroke-linecap="round" stroke-linejoin="round"/>')
    elif kind == ARROW:
        tail, head = mapper.points(item.points[:2])
        shaft_end, triangle = arrow_geometry(
            tail, head, lw, head_length_pt=style.head_length_pt,
            head_width_pt=style.head_width_pt)
        out.append(f'<line x1="{_f(tail[0])}" y1="{_f(tail[1])}" x2="{_f(shaft_end[0])}" '
                   f'y2="{_f(shaft_end[1])}" {_stroke(color, lw)} stroke-linecap="butt"/>')
        out.append(f'<polygon points="{_points_attr(triangle)}" fill="{escape(color)}" stroke="none"/>')
    elif kind == RECTANGLE:
        points = mapper.points(item.points)
        out.append(f'<polygon points="{_points_attr(points)}" {_stroke(color, lw)} {fill} '
                   f'stroke-linejoin="miter"/>')
    elif kind == ELLIPSE:
        points = mapper.points(item.points)
        out.append(_ellipse_element(points, f"{_stroke(color, lw)} {fill}"))
    elif kind == SCALEBAR:
        start = item.points[0]
        x0, y0 = mapper(*start)
        x1, _ = mapper(start[0], start[1] + float(item.length))
        thickness = float(item.thickness_pt)
        out.append(f'<rect x="{_f(min(x0, x1))}" y="{_f(y0 - thickness / 2)}" '
                   f'width="{_f(abs(x1 - x0))}" height="{_f(thickness)}" '
                   f'fill="{escape(color)}" stroke="none"/>')
        if item.show_label:
            label = item.text or format_length(float(item.length), spec.unit)
            out.append(_text(
                (x0 + x1) / 2, y0 - thickness / 2 - SCALEBAR_LABEL_GAP_PT, label,
                size_pt=style.font_size_pt, color=color, family=spec.font_family,
                anchor="middle",
            ))
    if opacity_attr and out:
        return [f"<g{opacity_attr}>", *out, "</g>"]
    return out


def scale_bar_length(spec: FigureSpec) -> float:
    if spec.scale_bar is None:
        return 0.0
    if spec.scale_bar.length:
        return float(spec.scale_bar.length)
    _rows, cols = spec.cropped_shape()
    return nice_length(cols * float(spec.pixel_size[1]) * AUTO_SCALEBAR_FRACTION)


def _scale_bar_svg(spec: FigureSpec, layout: Layout, mapper: _Mapper) -> list[str]:
    bar = spec.scale_bar
    length = scale_bar_length(spec)
    if bar is None or length <= 0:
        return []
    width = mapper.length_x(length)
    thickness = float(bar.thickness_pt)
    label_h = bar.font_size_pt + SCALEBAR_LABEL_GAP_PT if bar.show_label else 0.0
    left_side = bar.position.endswith("left")
    top_side = bar.position.startswith("top")
    x = (layout.image_x0_pt + CORNER_MARGIN_PT if left_side
         else layout.image_x0_pt + layout.image_w_pt - CORNER_MARGIN_PT - width)
    if top_side:
        y = layout.image_y0_pt + CORNER_MARGIN_PT + label_h
    else:
        y = layout.image_y0_pt + layout.image_h_pt - CORNER_MARGIN_PT - thickness
    out = ['<g id="scale-bar">',
           f'<rect x="{_f(x)}" y="{_f(y)}" width="{_f(width)}" height="{_f(thickness)}" '
           f'fill="{escape(bar.color)}" stroke="none"/>']
    if bar.show_label:
        out.append(_text(
            x + width / 2, y - SCALEBAR_LABEL_GAP_PT,
            format_length(length, spec.unit), size_pt=bar.font_size_pt,
            color=bar.color, family=spec.font_family, anchor="middle",
        ))
    out.append("</g>")
    return out


def hex_color(rgb) -> str:
    r, g, b = (int(round(max(0.0, min(1.0, float(v))) * 255)) for v in rgb[:3])
    return f"#{r:02x}{g:02x}{b:02x}"


def legend_entries(spec: FigureSpec) -> list[tuple[str, str]]:
    entries = []
    for layer in spec.image_layers:
        if not layer.in_legend:
            continue
        color = "#ffffff" if layer.rgb else hex_color(layer.colormap.color_at(LEGEND_COLOR_POSITION))
        entries.append((layer.name, color))
    return entries


def _legend_svg(spec: FigureSpec, layout: Layout) -> list[str]:
    legend = spec.legend
    if legend is None:
        return []
    entries = legend_entries(spec)
    if not entries:
        return []
    size = legend.font_size_pt
    step = size * LEGEND_LINE_SPACING_EM
    left_side = legend.position.endswith("left")
    top_side = legend.position.startswith("top")
    x = (layout.image_x0_pt + CORNER_MARGIN_PT if left_side
         else layout.image_x0_pt + layout.image_w_pt - CORNER_MARGIN_PT)
    anchor = "start" if left_side else "end"
    if top_side:
        first_baseline = layout.image_y0_pt + CORNER_MARGIN_PT + size
    else:
        first_baseline = (layout.image_y0_pt + layout.image_h_pt - CORNER_MARGIN_PT
                          - step * (len(entries) - 1))
    out = ['<g id="legend">']
    for index, (name, color) in enumerate(entries):
        out.append(_text(x, first_baseline + index * step, name, size_pt=size,
                         color=color, family=spec.font_family, anchor=anchor,
                         weight="bold"))
    out.append("</g>")
    return out


def _foreground_color(spec: FigureSpec) -> str:
    return "#000000" if spec.background == "white" else "#ffffff"


def _colorbar_svg(spec: FigureSpec, layout: Layout) -> list[str]:
    if spec.colorbar is None:
        return []
    layer = _colorbar_layer(spec)
    if layer is None:
        return []
    steps = np.linspace(1.0, 0.0, COLORBAR_STEPS)
    if layer.gamma != 1.0:
        steps = steps ** float(layer.gamma)
    rgba = layer.colormap.map(steps)
    strip = np.round(np.clip(rgba, 0, 1) * 255).astype(np.uint8)[:, None, :]
    strip[..., 3] = 255
    data = base64.b64encode(png_bytes(strip)).decode("ascii")
    x = layout.image_x0_pt + layout.image_w_pt + COLORBAR_GAP_PT
    y, h = layout.image_y0_pt, layout.image_h_pt
    size = spec.colorbar.font_size_pt
    color = _foreground_color(spec)
    lo, hi = layer.contrast_limits
    label_x = x + COLORBAR_WIDTH_PT + COLORBAR_LABEL_GAP_PT
    # The frame is drawn inside the bar, so its stroke is not cut by the page edge.
    inset = MIN_OVERLAY_LINE_WIDTH_PT / 2.0
    out = [
        '<g id="colour-bar">',
        f'<image x="{_f(x)}" y="{_f(y)}" width="{_f(COLORBAR_WIDTH_PT)}" height="{_f(h)}" '
        f'preserveAspectRatio="none" xlink:href="data:image/png;base64,{data}"/>',
        f'<rect x="{_f(x + inset)}" y="{_f(y + inset)}" width="{_f(COLORBAR_WIDTH_PT - 2 * inset)}" '
        f'height="{_f(h - 2 * inset)}" fill="none" {_stroke(color, MIN_OVERLAY_LINE_WIDTH_PT)}/>',
        _text(label_x, y + size, _number_text(hi), size_pt=size, color=color, family=spec.font_family),
        _text(label_x, y + h, _number_text(lo), size_pt=size, color=color, family=spec.font_family),
    ]
    if spec.colorbar.label:
        cx = layout.width_pt - size * (LEGEND_LINE_SPACING_EM - TEXT_CENTER_BASELINE_EM)
        cy = y + h / 2
        out.append(
            f'<g transform="rotate(-90 {_f(cx)} {_f(cy)})">'
            + _text(cx, cy, spec.colorbar.label, size_pt=size, color=color,
                    family=spec.font_family, anchor="middle")
            + "</g>"
        )
    out.append("</g>")
    return out


#: Which parts :func:`render_svg` writes.
PART_BACKGROUND = "background"
PART_IMAGE = "image"
PART_INSIDE = "inside"  # overlays, annotations, scale bar, legend: clipped to the image
PART_OUTSIDE = "outside"  # colour bar
ALL_PARTS = (PART_BACKGROUND, PART_IMAGE, PART_INSIDE, PART_OUTSIDE)


def render_svg(spec: FigureSpec, parts: Sequence[str] = ALL_PARTS, *, rgba: np.ndarray | None = None) -> str:
    """The figure as an SVG document (text)."""
    layout = compute_layout(spec)
    mapper = _Mapper(spec, layout)
    W, H = layout.width_pt, layout.height_pt
    out = [
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'version="1.1" width="{_f(W)}pt" height="{_f(H)}pt" viewBox="0 0 {_f(W)} {_f(H)}">',
    ]
    if spec.title:
        out.append(f"<title>{escape(spec.title)}</title>")
    out.append(
        f'<defs><clipPath id="image-area"><rect x="{_f(layout.image_x0_pt)}" '
        f'y="{_f(layout.image_y0_pt)}" width="{_f(layout.image_w_pt)}" '
        f'height="{_f(layout.image_h_pt)}"/></clipPath></defs>'
    )
    background = BACKGROUNDS.get(spec.background, spec.background)
    if PART_BACKGROUND in parts and background:
        out.append(f'<rect id="background" x="0" y="0" width="{_f(W)}" height="{_f(H)}" '
                   f'fill="{escape(background)}"/>')
    if PART_IMAGE in parts:
        pixels = composite_rgba(spec) if rgba is None else rgba
        data = base64.b64encode(png_bytes(pixels)).decode("ascii")
        out.append(
            f'<image id="image" x="{_f(layout.image_x0_pt)}" y="{_f(layout.image_y0_pt)}" '
            f'width="{_f(layout.image_w_pt)}" height="{_f(layout.image_h_pt)}" '
            f'preserveAspectRatio="none" image-rendering="optimizeSpeed" '
            f'style="image-rendering:pixelated" '
            f'xlink:href="data:image/png;base64,{data}"/>'
        )
    if PART_INSIDE in parts:
        out.append('<g id="inside" clip-path="url(#image-area)">')
        if spec.vector_overlays:
            out.append('<g id="overlays">')
            out.extend(_vector_overlay_svg(shape, mapper) for shape in spec.vector_overlays)
            out.append("</g>")
        if spec.annotations:
            out.append('<g id="annotations">')
            for item in spec.annotations:
                out.extend(_annotation_svg(item, mapper, spec))
            out.append("</g>")
        out.extend(_scale_bar_svg(spec, layout, mapper))
        out.extend(_legend_svg(spec, layout))
        out.append("</g>")
    if PART_OUTSIDE in parts:
        out.extend(_colorbar_svg(spec, layout))
    out.append("</svg>")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Qt rendering: PNG / TIFF / PDF
# ---------------------------------------------------------------------------


def _qimage_from_rgba(rgba: np.ndarray):
    from qtpy import QtGui

    rgba = np.ascontiguousarray(rgba, dtype=np.uint8)
    h, w = rgba.shape[:2]
    image = QtGui.QImage(rgba.data, w, h, 4 * w, QtGui.QImage.Format_RGBA8888)
    return image.copy()  # own the bytes


_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_ROTATE_PATTERN = re.compile(
    r"rotate\(\s*([-+0-9.eE]+)(?:[\s,]+([-+0-9.eE]+)[\s,]+([-+0-9.eE]+))?\s*\)"
)


@dataclass(frozen=True)
class _TextRun:
    """One ``<text>`` element, lifted out of the SVG so Qt can draw it as text."""
    x: float
    y: float
    string: str
    size_pt: float
    color: str
    family: str
    anchor: str
    bold: bool
    opacity: float
    rotation: tuple[float, float, float] | None  # (degrees, cx, cy)


def _split_text(svg: str) -> tuple[str, list[_TextRun]]:
    """``svg`` without its ``<text>`` elements, and those elements as runs.

    Qt's SVG renderer turns text into outlines, which would make the text
    in a PDF unselectable. The runs are drawn with ``QPainter.drawText``
    instead, which keeps them as real text in the PDF.
    """
    import xml.etree.ElementTree as ET

    ET.register_namespace("", _SVG_NS)
    ET.register_namespace("xlink", _XLINK_NS)
    root = ET.fromstring(svg)
    runs: list[_TextRun] = []
    text_tag = f"{{{_SVG_NS}}}text"

    def walk(node, opacity, rotation):
        opacity *= float(node.get("opacity", 1.0))
        match = _ROTATE_PATTERN.search(node.get("transform", ""))
        if match:
            rotation = (float(match.group(1)), float(match.group(2) or 0.0),
                        float(match.group(3) or 0.0))
        for child in list(node):
            if child.tag == text_tag:
                runs.append(_TextRun(
                    x=float(child.get("x", 0.0)), y=float(child.get("y", 0.0)),
                    string=child.text or "", size_pt=float(child.get("font-size", 0.0)),
                    color=child.get("fill", "black"), family=child.get("font-family", ""),
                    anchor=child.get("text-anchor", "start"),
                    bold=child.get("font-weight", "") == "bold",
                    opacity=opacity * float(child.get("fill-opacity", 1.0)),
                    rotation=rotation,
                ))
                node.remove(child)
            else:
                walk(child, opacity, rotation)

    walk(root, 1.0, None)
    return ET.tostring(root, encoding="unicode"), runs


def _draw_text_runs(painter, runs: Sequence[_TextRun]) -> None:
    """Draw text runs in point coordinates with real fonts."""
    from qtpy import QtCore, QtGui

    # The painter maps 1 unit to 1 pt; a QFont point size is converted with
    # the device DPI on top of that, so divide it back out.
    device_points_per_unit = painter.device().logicalDpiY() / POINTS_PER_INCH
    for run in runs:
        if not run.string or run.size_pt <= 0:
            continue
        families = [f.strip().strip("'\"") for f in run.family.split(",") if f.strip()]
        font = QtGui.QFont(families[0] if families else "")
        if len(families) > 1 and hasattr(font, "setFamilies"):
            font.setFamilies(families)
        font.setPointSizeF(run.size_pt / device_points_per_unit)
        font.setBold(run.bold)
        width = QtGui.QFontMetricsF(font, painter.device()).horizontalAdvance(run.string)
        offset = {"middle": width / 2, "end": width}.get(run.anchor, 0.0)
        painter.save()
        if run.rotation is not None:
            angle, cx, cy = run.rotation
            painter.translate(cx, cy)
            painter.rotate(angle)
            painter.translate(-cx, -cy)
        color = QtGui.QColor(run.color)
        color.setAlphaF(color.alphaF() * run.opacity)
        painter.setPen(color)
        painter.setFont(font)
        painter.drawText(QtCore.QPointF(run.x - offset, run.y), run.string)
        painter.restore()


def _render_svg_part(painter, svg: str, bounds) -> None:
    """Shapes through Qt's SVG renderer, text through ``drawText``."""
    from qtpy import QtSvg

    shapes, runs = _split_text(svg)
    QtSvg.QSvgRenderer(shapes.encode("utf-8")).render(painter, bounds)
    _draw_text_runs(painter, runs)


def _paint(spec: FigureSpec, painter, layout: Layout, rgba: np.ndarray) -> None:
    """Paint the figure in point coordinates onto an active painter."""
    from qtpy import QtCore, QtGui

    background = BACKGROUNDS.get(spec.background, spec.background)
    if background:
        painter.fillRect(QtCore.QRectF(0, 0, layout.width_pt, layout.height_pt),
                         QtGui.QColor(background))
    image_rect = QtCore.QRectF(layout.image_x0_pt, layout.image_y0_pt,
                               layout.image_w_pt, layout.image_h_pt)
    painter.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, False)
    painter.drawImage(image_rect, _qimage_from_rgba(rgba))
    painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
    painter.setRenderHint(QtGui.QPainter.TextAntialiasing, True)
    bounds = QtCore.QRectF(0, 0, layout.width_pt, layout.height_pt)
    painter.save()
    painter.setClipRect(image_rect)
    _render_svg_part(painter, render_svg(spec, (PART_INSIDE,)), bounds)
    painter.restore()
    if spec.colorbar is not None:
        _render_svg_part(painter, render_svg(spec, (PART_OUTSIDE,)), bounds)


def rasterize(spec: FigureSpec, dpi: float | None = None) -> np.ndarray:
    """The figure as ``(H, W, 4)`` uint8 RGBA at ``dpi`` (default: the spec's)."""
    from qtpy import QtGui

    layout = compute_layout(spec)
    dpi = float(dpi or layout.dpi)
    width_px, height_px = layout.raster_size(dpi)
    if max(width_px, height_px) > MAX_RASTER_SIDE_PX:
        raise ValueError(
            f"the figure would be {width_px} x {height_px} pixels; lower the size or the DPI"
        )
    image = QtGui.QImage(width_px, height_px, QtGui.QImage.Format_RGBA8888)
    image.fill(0)
    rgba = composite_rgba(spec)
    painter = QtGui.QPainter(image)
    try:
        painter.scale(width_px / layout.width_pt, height_px / layout.height_pt)
        _paint(spec, painter, layout, rgba)
    finally:
        painter.end()
    pointer = image.constBits()
    pointer.setsize(image.sizeInBytes() if hasattr(image, "sizeInBytes") else image.byteCount())
    array = np.frombuffer(pointer, dtype=np.uint8).reshape(height_px, image.bytesPerLine())
    return array[:, : width_px * 4].reshape(height_px, width_px, 4).copy()


def write_raster(spec: FigureSpec, path, fmt: str = "png", dpi: float | None = None) -> Path:
    from PIL import Image

    dpi = float(dpi or spec.size.dpi)
    pixels = rasterize(spec, dpi)
    mode = "RGBA"
    if spec.background != "transparent":
        pixels = pixels[..., :3]
        mode = "RGB"
    path = Path(path)
    image = Image.fromarray(np.ascontiguousarray(pixels), mode=mode)
    if fmt == "tiff":
        image.save(str(path), format="TIFF", dpi=(dpi, dpi), compression="tiff_lzw")
    else:
        image.save(str(path), format="PNG", dpi=(dpi, dpi))
    return path


def write_pdf(spec: FigureSpec, path) -> Path:
    """A one-page PDF the size of the figure: bitmap embedded, vectors as vectors."""
    from qtpy import QtCore, QtGui

    layout = compute_layout(spec)
    path = Path(path)
    writer = QtGui.QPdfWriter(str(path))
    resolution = int(round(layout.dpi))
    writer.setResolution(resolution)
    page = QtGui.QPageSize(QtCore.QSizeF(layout.width_pt, layout.height_pt),
                           QtGui.QPageSize.Point, "figure", QtGui.QPageSize.ExactMatch)
    writer.setPageSize(page)
    writer.setPageMargins(QtCore.QMarginsF(0, 0, 0, 0))
    if spec.title:
        writer.setTitle(spec.title)
    writer.setCreator("ImSwitch ImProcess")
    painter = QtGui.QPainter(writer)
    try:
        painter.scale(resolution / POINTS_PER_INCH, resolution / POINTS_PER_INCH)
        _paint(spec, painter, layout, composite_rgba(spec))
    finally:
        painter.end()
    return path


def export_figure(spec: FigureSpec, path, fmt: str | None = None) -> Path:
    """Write ``spec`` to ``path`` as ``svg``, ``pdf``, ``png`` or ``tiff``."""
    path = Path(path)
    fmt = (fmt or format_for_path(path)).lower()
    if fmt not in FORMATS:
        raise ValueError(f"cannot export {fmt!r}; choose one of {', '.join(FORMATS)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "svg":
        path.write_text(render_svg(spec), encoding="utf-8")
        return path
    if fmt == "pdf":
        return write_pdf(spec, path)
    return write_raster(spec, path, fmt)


def format_for_path(path) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in (".tif", ".tiff"):
        return "tiff"
    if suffix in (".svg", ".pdf", ".png"):
        return suffix[1:]
    return "svg"


def physical_size_mm(spec: FigureSpec) -> tuple[float, float]:
    layout = compute_layout(spec)
    return (layout.width_pt / POINTS_PER_INCH * MM_PER_INCH,
            layout.height_pt / POINTS_PER_INCH * MM_PER_INCH)


def describe_unit(spec: FigureSpec) -> str:
    return display_unit(spec.unit)


__all__ = [
    "ALL_PARTS",
    "BACKGROUNDS",
    "ColorBarSpec",
    "ColormapSpec",
    "FigureSize",
    "FigureSpec",
    "FORMATS",
    "ImageLayerSpec",
    "LegendSpec",
    "RasterOverlaySpec",
    "ScaleBarSpec",
    "VectorShape",
    "arrow_geometry",
    "arrow_head_size",
    "colormap_from_name",
    "composite_rgba",
    "compute_layout",
    "export_figure",
    "format_for_path",
    "legend_entries",
    "nice_length",
    "physical_size_mm",
    "rasterize",
    "render_svg",
    "scale_bar_length",
    "write_pdf",
    "write_raster",
]
