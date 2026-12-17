"""Figure export: SVG structure and geometry, raster colours and sizes, crop, PDF."""

import base64
import io
import os
import xml.etree.ElementTree as ET

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image  # noqa: E402

from imswitch.improcess.model.annotations import (  # noqa: E402
    ARROW,
    LINE,
    SCALEBAR,
    TEXT,
    Annotation,
    AnnotationStyle,
)
from imswitch.improcess.model.figure_export import (  # noqa: E402
    ColorBarSpec,
    FigureSize,
    FigureSpec,
    ImageLayerSpec,
    LegendSpec,
    ScaleBarSpec,
    VectorShape,
    colormap_from_name,
    composite_rgba,
    compute_layout,
    export_figure,
    nice_length,
    rasterize,
    render_svg,
    scale_bar_length,
)

SVG = "{http://www.w3.org/2000/svg}"
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
PIXEL_UM = 0.5
#: One image pixel = 2 output pixels at 72 dpi, i.e. 2 pt per image pixel.
PT_PER_PX = 2.0
SIZE = FigureSize(mode="pixel_scale", pixel_scale=PT_PER_PX, dpi=72)


def _ramp(rows=20, cols=40):
    return np.arange(rows * cols, dtype=float).reshape(rows, cols)


def _spec(**kwargs):
    defaults = dict(
        image_layers=[ImageLayerSpec("ramp", _ramp(), colormap_from_name("gray"), (0.0, 799.0))],
        pixel_size=(PIXEL_UM, PIXEL_UM),
        unit="um",
        size=SIZE,
    )
    defaults.update(kwargs)
    return FigureSpec(**defaults)


def _root(spec):
    return ET.fromstring(render_svg(spec).encode("utf-8"))


def _embedded_png(root):
    image = root.find(f".//{SVG}image[@id='image']")
    href = image.get(XLINK_HREF)
    assert href.startswith("data:image/png;base64,")
    return image, Image.open(io.BytesIO(base64.b64decode(href.split(",", 1)[1])))


def test_svg_is_well_formed_and_embeds_the_image_at_native_size():
    root = _root(_spec())
    assert root.tag == f"{SVG}svg"
    image, png = _embedded_png(root)
    assert png.size == (40, 20)  # one bitmap pixel per image pixel
    assert float(image.get("width")) == pytest.approx(40 * PT_PER_PX)
    assert float(image.get("height")) == pytest.approx(20 * PT_PER_PX)
    assert root.get("width") == f"{40 * PT_PER_PX:g}pt"
    assert "pixelated" in image.get("style")


def test_text_stays_text_with_its_size_in_points():
    spec = _spec(annotations=[
        Annotation(TEXT, [(2.0, 4.0)], AnnotationStyle(font_size_pt=11, color="#ff0000"), text="Cell <1>"),
    ])
    root = _root(spec)
    texts = root.findall(f".//{SVG}text")
    assert [t.text for t in texts] == ["Cell <1>"]
    assert float(texts[0].get("font-size")) == 11
    assert texts[0].get("fill") == "#ff0000"
    # centred on the annotation point: x = (4 / 0.5 + 0.5) px * 2 pt/px
    assert float(texts[0].get("x")) == pytest.approx((4 / PIXEL_UM + 0.5) * PT_PER_PX)


def test_shapes_land_at_their_physical_positions():
    spec = _spec(annotations=[
        Annotation(LINE, [(1.0, 2.0), (3.0, 6.0)], AnnotationStyle(line_width_pt=1.25)),
    ])
    polyline = _root(spec).find(f".//{SVG}g[@id='annotations']/{SVG}polyline")
    points = [tuple(float(v) for v in pair.split(",")) for pair in polyline.get("points").split()]

    def expected(y, x):
        return (x / PIXEL_UM + 0.5) * PT_PER_PX, (y / PIXEL_UM + 0.5) * PT_PER_PX

    assert points[0] == pytest.approx(expected(1.0, 2.0))
    assert points[1] == pytest.approx(expected(3.0, 6.0))
    assert float(polyline.get("stroke-width")) == 1.25


def test_arrow_has_a_shaft_and_a_filled_head_ending_at_the_tip():
    spec = _spec(annotations=[Annotation(ARROW, [(5.0, 2.0), (5.0, 12.0)])])
    group = _root(spec).find(f".//{SVG}g[@id='annotations']")
    line = group.find(f"{SVG}line")
    head = group.find(f"{SVG}polygon")
    tip_x = (12.0 / PIXEL_UM + 0.5) * PT_PER_PX
    tip = [float(v) for v in head.get("points").split()[0].split(",")]
    assert tip[0] == pytest.approx(tip_x)
    assert float(line.get("x2")) < tip_x  # the shaft stops at the head


def _head_size(style):
    spec = _spec(annotations=[Annotation(ARROW, [(5.0, 2.0), (5.0, 12.0)], style)])
    head = _root(spec).find(f".//{SVG}g[@id='annotations']").find(f"{SVG}polygon")
    tip, left, right = ([float(v) for v in point.split(",")] for point in head.get("points").split())
    return tip[0] - left[0], abs(left[1] - right[1])


def test_arrowhead_takes_a_fractional_length_and_width_in_points():
    from imswitch.improcess.model.annotations import AnnotationStyle

    length, width = _head_size(AnnotationStyle(head_length_pt=2.25, head_width_pt=0.75))
    assert length == pytest.approx(2.25)
    assert width == pytest.approx(0.75)


def test_a_set_arrowhead_is_not_held_at_the_automatic_minimum():
    from imswitch.improcess.model.annotations import AnnotationStyle
    from imswitch.improcess.model.figure_export import ARROW_HEAD_MIN_LENGTH_PT

    automatic, _ = _head_size(AnnotationStyle(line_width_pt=0.25))
    assert automatic == pytest.approx(ARROW_HEAD_MIN_LENGTH_PT)
    length, width = _head_size(AnnotationStyle(line_width_pt=0.25, head_length_pt=1.5))
    assert length == pytest.approx(1.5)
    assert width == pytest.approx(1.2)  # the width follows the length when it is automatic


def test_arrowhead_longer_than_its_arrow_keeps_its_proportions():
    from imswitch.improcess.model.figure_export import arrow_geometry

    base, triangle = arrow_geometry((0.0, 0.0), (5.0, 0.0), 1.0, head_length_pt=10.0, head_width_pt=4.0)
    assert base == pytest.approx((0.0, 0.0))
    assert abs(triangle[1][1] - triangle[2][1]) == pytest.approx(2.0)


def test_scale_bar_length_is_exact():
    spec = _spec(scale_bar=ScaleBarSpec(length=5.0, position="bottom-left"))
    bar = _root(spec).find(f".//{SVG}g[@id='scale-bar']/{SVG}rect")
    assert float(bar.get("width")) == pytest.approx(5.0 / PIXEL_UM * PT_PER_PX)
    label = _root(spec).find(f".//{SVG}g[@id='scale-bar']/{SVG}text")
    assert label.text == "5 µm"


def test_placed_scale_bar_annotation_is_exact():
    spec = _spec(annotations=[Annotation(SCALEBAR, [(8.0, 1.0)], length=3.0)])
    rect = _root(spec).find(f".//{SVG}g[@id='annotations']/{SVG}rect")
    assert float(rect.get("width")) == pytest.approx(3.0 / PIXEL_UM * PT_PER_PX)
    assert float(rect.get("x")) == pytest.approx((1.0 / PIXEL_UM + 0.5) * PT_PER_PX)


def test_placed_scale_bar_height_is_its_own_thickness():
    # a thick line width does not make a thick bar: the bar's thickness decides
    thin = Annotation(SCALEBAR, [(8.0, 1.0)], AnnotationStyle(line_width_pt=6.0), length=3.0,
                      thickness_pt=2.0)
    thick = Annotation(SCALEBAR, [(4.0, 1.0)], length=3.0, thickness_pt=9.0)
    rects = _root(_spec(annotations=[thin, thick])).findall(f".//{SVG}g[@id='annotations']/{SVG}rect")
    assert [float(r.get("height")) for r in rects] == [pytest.approx(2.0), pytest.approx(9.0)]


def test_automatic_scale_bar_is_a_nice_length():
    assert nice_length(3.7) == 2.0
    assert nice_length(10.0) == 10.0
    assert nice_length(0.07) == pytest.approx(0.05)
    spec = _spec(scale_bar=ScaleBarSpec())
    # 40 px * 0.5 µm = 20 µm wide; a fifth is 4 µm -> 2 µm
    assert scale_bar_length(spec) == 2.0


def test_legend_names_channels_in_their_colours():
    spec = _spec(
        image_layers=[
            ImageLayerSpec("DAPI", _ramp(), colormap_from_name("cyan"), (0, 1)),
            ImageLayerSpec("GFP", _ramp(), colormap_from_name("green"), (0, 1), blending="additive"),
        ],
        legend=LegendSpec(),
    )
    texts = _root(spec).findall(f".//{SVG}g[@id='legend']/{SVG}text")
    assert [(t.text, t.get("fill")) for t in texts] == [("DAPI", "#00fcfc"), ("GFP", "#00fc00")]


def test_colour_bar_only_for_one_channel_and_widens_the_figure():
    single = _spec(colorbar=ColorBarSpec(label="counts"))
    assert compute_layout(single).width_pt > 40 * PT_PER_PX
    assert _root(single).find(f".//{SVG}g[@id='colour-bar']") is not None
    double = _spec(
        image_layers=[ImageLayerSpec("a", _ramp()), ImageLayerSpec("b", _ramp())],
        colorbar=ColorBarSpec(),
    )
    assert _root(double).find(f".//{SVG}g[@id='colour-bar']") is None


def test_vector_overlay_line_width_follows_the_image():
    spec = _spec(vector_overlays=[
        VectorShape("polygon", np.array([[0, 0], [0, 4], [4, 4], [4, 0]]), line_width_image_px=1.5),
    ])
    polygon = _root(spec).find(f".//{SVG}g[@id='overlays']/{SVG}polygon")
    assert float(polygon.get("stroke-width")) == pytest.approx(1.5 * PT_PER_PX)


# --- colours ---------------------------------------------------------------


def test_lut_and_limits_reproduce_the_viewer_colours():
    data = np.array([[0.0, 50.0, 100.0, 200.0]])
    spec = _spec(image_layers=[ImageLayerSpec("g", data, colormap_from_name("grayclip"), (0.0, 100.0))])
    rgba = composite_rgba(spec)
    assert rgba[0, 0, :3].tolist() == [0, 0, 0]
    assert rgba[0, 1, :3].tolist() == [127, 127, 127] or rgba[0, 1, :3].tolist() == [128, 128, 128]
    assert rgba[0, 2, :3].tolist() == [255, 0, 0]  # grayclip's saturation colour
    assert rgba[0, 3, :3].tolist() == [255, 0, 0]


def test_napari_colormaps_are_copied_exactly():
    napari = pytest.importorskip("napari")
    from imswitch.improcess.model.figure_export import ColormapSpec

    values = np.linspace(0, 1, 97)
    for name in ("hot", "viridis", "magma", "green"):
        napari_map = napari.utils.colormaps.ensure_colormap(name)
        ours = ColormapSpec.from_napari(napari_map)
        assert np.allclose(ours.map(values), napari_map.map(values))
        assert np.allclose(colormap_from_name(name).map(values), napari_map.map(values))


def test_two_channels_blend_additively(qapp):
    a = np.full((2, 3), 10.0)
    b = np.full((2, 3), 5.0)
    spec = _spec(
        image_layers=[
            ImageLayerSpec("a", a, colormap_from_name("green"), (0.0, 10.0)),
            ImageLayerSpec("b", b, colormap_from_name("magenta"), (0.0, 10.0), blending="additive"),
        ],
        size=FigureSize(mode="pixel_scale", pixel_scale=10, dpi=72),
    )
    expected = [128, 255, 128]
    assert composite_rgba(spec)[0, 0, :3].tolist() == expected
    pixels = rasterize(spec)
    assert pixels.shape == (20, 30, 4)
    # every output pixel of every image pixel has the blended colour
    assert np.all(pixels[..., :3] == np.array(expected, dtype=np.uint8))


def test_translucent_layer_opacity(qapp):
    spec = _spec(image_layers=[
        ImageLayerSpec("a", np.full((1, 1), 1.0), colormap_from_name("red"), (0.0, 1.0)),
        ImageLayerSpec("b", np.full((1, 1), 1.0), colormap_from_name("blue"), (0.0, 1.0), opacity=0.5),
    ])
    assert composite_rgba(spec)[0, 0, :3].tolist() == [128, 0, 128]


def test_png_has_the_requested_pixel_size_and_dpi(qapp, tmp_path):
    spec = _spec(size=FigureSize(mode="width", width_mm=50.8, dpi=150))  # 2 inches
    path = export_figure(spec, tmp_path / "figure.png")
    with Image.open(path) as image:
        assert image.size == (300, 150)
        # PNG stores pixels per metre, so the DPI comes back rounded
        assert image.info["dpi"][0] == pytest.approx(150, abs=0.05)
        assert image.mode == "RGB"


def test_png_image_pixels_have_the_lut_colours(qapp, tmp_path):
    data = np.array([[0.0, 25.0], [75.0, 100.0]])
    spec = _spec(
        image_layers=[ImageLayerSpec("g", data, colormap_from_name("gray"), (0.0, 100.0))],
        size=FigureSize(mode="pixel_scale", pixel_scale=8, dpi=96),
    )
    path = export_figure(spec, tmp_path / "figure.png")
    pixels = np.asarray(Image.open(path))
    assert pixels.shape == (16, 16, 3)
    for (row, col), value in np.ndenumerate(data):
        block = pixels[row * 8:(row + 1) * 8, col * 8:(col + 1) * 8]
        assert np.all(block == round(value / 100 * 255))


def test_transparent_background_keeps_alpha(qapp, tmp_path):
    spec = _spec(background="transparent", colorbar=ColorBarSpec())
    path = export_figure(spec, tmp_path / "figure.png")
    with Image.open(path) as image:
        assert image.mode == "RGBA"
        pixels = np.asarray(image)
    assert pixels[0, 0, 3] == 255  # the image is opaque
    assert pixels[pixels.shape[0] // 2, -1, 3] == 0  # beside the colour bar labels


def test_tiff_is_written_at_size(qapp, tmp_path):
    spec = _spec(size=FigureSize(mode="pixel_scale", pixel_scale=3, dpi=300))
    path = export_figure(spec, tmp_path / "figure.tif")
    with Image.open(path) as image:
        assert image.size == (120, 60)
        assert image.format == "TIFF"


# --- crop ------------------------------------------------------------------


def test_crop_selects_pixels_and_shifts_vectors():
    data = _ramp()
    spec = _spec(
        crop=(2, 5, 3, 7),
        annotations=[Annotation(LINE, [(1.0, 1.5), (2.0, 3.0)])],
    )
    rgba = composite_rgba(spec)
    assert rgba.shape == (3, 4, 4)
    assert rgba[0, 0, 0] == round(data[2, 3] / 799 * 255)
    root = _root(spec)
    _image, png = _embedded_png(root)
    assert png.size == (4, 3)
    polyline = root.find(f".//{SVG}g[@id='annotations']/{SVG}polyline")
    first = [float(v) for v in polyline.get("points").split()[0].split(",")]
    # x = 1.5 µm -> column 3.5 of the full image; the crop starts at column 3
    assert first[0] == pytest.approx((1.5 / PIXEL_UM + 0.5 - 3) * PT_PER_PX)
    assert first[1] == pytest.approx((1.0 / PIXEL_UM + 0.5 - 2) * PT_PER_PX)


def test_empty_crop_is_refused():
    with pytest.raises(ValueError):
        composite_rgba(_spec(crop=(5, 5, 0, 3)))


# --- PDF -------------------------------------------------------------------


def test_pdf_is_written_and_not_empty(qapp, tmp_path):
    spec = _spec(
        scale_bar=ScaleBarSpec(),
        annotations=[Annotation(TEXT, [(2.0, 2.0)], text="label")],
    )
    path = export_figure(spec, tmp_path / "figure.pdf")
    content = path.read_bytes()
    assert content.startswith(b"%PDF")
    assert len(content) > 1000
    # Text is drawn as text with an embedded font, not as outlines.
    assert b"/FontFile2" in content or b"/FontFile" in content


def test_text_is_lifted_out_of_the_svg_for_qt():
    from imswitch.improcess.model.figure_export import _split_text

    spec = _spec(annotations=[Annotation(TEXT, [(2.0, 2.0)], text="label")],
                 colorbar=ColorBarSpec(label="intensity"))
    shapes, runs = _split_text(render_svg(spec))
    assert "<text" not in shapes and "label" not in shapes
    by_text = {run.string: run for run in runs}
    assert by_text["label"].anchor == "middle"
    assert by_text["label"].size_pt == pytest.approx(10.0)
    assert by_text["intensity"].rotation[0] == pytest.approx(-90.0)
