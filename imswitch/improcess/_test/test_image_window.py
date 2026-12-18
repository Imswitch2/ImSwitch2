"""ImageWindow with real pyqtgraph widgets (offscreen): one result, one window."""

from __future__ import annotations

import h5py
import numpy as np
import pytest
from qtpy import QtCore, QtGui, QtWidgets

from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.result import ViewMode
from imswitch.improcess.processors.make_composite.result import CompositeResult
from imswitch.improcess.view.image_window import (
    ImageWindow,
    lut_table,
    nice_length,
)


def _result(data, labels, **kwargs):
    return ArrayProcessingResult("res", data, list(labels), **kwargs)


def _window(qtbot, result):
    window = ImageWindow(result)
    qtbot.addWidget(window)
    return window


def _items(window):
    return [layer.item for layer in window._layers]


def test_a_2d_result_shows_one_item_with_the_persisted_levels(qtbot):
    data = np.arange(64 * 48, dtype=np.uint16).reshape(48, 64)
    result = _result(data, "YX")
    result.setDispLevels((100.0, 900.0))
    window = _window(qtbot, result)

    assert len(_items(window)) == 1
    assert tuple(_items(window)[0].getLevels()) == (100.0, 900.0)
    assert np.array_equal(_items(window)[0].image, data)
    assert window.windowTitle() == "res"
    assert window._sliders == []


def test_a_tzyx_result_gets_two_sliders_that_pick_the_plane(qtbot):
    data = np.random.default_rng(0).integers(0, 1000, (3, 4, 16, 20)).astype(np.uint16)
    window = _window(qtbot, _result(data, "TZYX"))

    assert len(window._sliders) == 2
    assert window.axis_labels == ["T", "Z", "Y", "X"]
    window._sliders[0][0].setValue(2)
    window._sliders[1][0].setValue(3)
    assert np.array_equal(_items(window)[0].image, data[2, 3])
    assert window.current_index() == (2, 3, None, None)

    window.set_current_index((1, 0, None, None))
    assert np.array_equal(_items(window)[0].image, data[1, 0])
    steps = []
    window.sigAxisStepChanged.connect(steps.append)
    window.moveDimStep(0, 99)  # clamped
    assert window.current_index()[0] == 2
    assert steps


def test_a_recording_stored_as_one_frame_of_a_z_stack_shows_a_z_slider_and_no_t_slider(qtbot):
    """HDF5 and Zarr keep the recorder's one-frame axis: ``(1, Nz, Y, X)`` labelled T, Z, Y, X."""
    data = np.random.default_rng(3).integers(0, 1000, (1, 5, 20, 20)).astype(np.uint16)
    window = _window(qtbot, _result(data, "TZYX"))

    assert window.sliderLabels() == ["Z"]
    time_slider, time_spin = window._sliders[0]
    assert not time_slider.isVisibleTo(window) and not time_spin.isVisibleTo(window)
    assert window._sliders[1][0].isVisibleTo(window)
    # The axis is still there for everything that addresses axes by number.
    assert window.axis_labels == ["T", "Z", "Y", "X"]
    assert window.current_index() == (0, 0, None, None)
    assert window.statusText() == "Z=1/5"

    steps = []
    window.sigAxisStepChanged.connect(steps.append)
    window.moveDimStep(1, 3)
    assert steps == [(0, 3, 0, 0)]
    assert np.array_equal(_items(window)[0].image, data[0, 3])
    window.moveDimStep(0, 4)  # nowhere to go on a one-position axis
    window.set_current_index((2, 1, None, None))
    assert window.current_index() == (0, 1, None, None)
    assert window.statusText() == "Z=2/5"


def test_a_live_result_gets_its_slider_when_a_second_frame_arrives(qtbot):
    """A live entry is replaced by a longer one; the window follows it the way the manager does."""
    from imswitch.improcess.view.result_windows import ResultWindowManager

    manager = ResultWindowManager(None)
    first = _result(np.zeros((1, 12, 12), np.uint16), "TYX")
    window = manager.show(first)
    qtbot.addWidget(window)
    assert window.sliderLabels() == [] and window.statusText() == ""

    data = np.arange(2 * 12 * 12, dtype=np.uint16).reshape(2, 12, 12)
    second = _result(data, "TYX")
    assert manager.replace(first, second)

    assert window.sliderLabels() == ["T"]
    assert window._sliders[0][0].isVisible() and window._sliders[0][0].maximum() == 1
    window.moveDimStep(window.axis_labels.index("T"), 1)  # what the live view does per timepoint
    assert np.array_equal(_items(window)[0].image, data[1])
    assert window.statusText() == "T=2/2"

    # A buffer that already has every timepoint keeps its slider from the first frame.
    assert manager.replace(second, _result(data + 1, "TYX"))
    assert window.sliderLabels() == ["T"] and window.current_index()[0] == 1
    manager.closeAll()


def test_a_composite_draws_channels_additively_with_their_own_luts(qtbot):
    data = np.random.default_rng(1).integers(0, 255, (3, 12, 12)).astype(np.uint16)
    result = CompositeResult(
        "comp", data, ["C", "Y", "X"], channel_axis=0,
        channel_colormaps=["red", "green", "blue"],
    )
    window = _window(qtbot, result)

    items = _items(window)
    assert len(items) == 3
    modes = [item.paintMode for item in items]
    assert modes[0] != QtGui.QPainter.CompositionMode_Plus
    assert modes[1:] == [QtGui.QPainter.CompositionMode_Plus] * 2
    for item, name in zip(items, ["red", "green", "blue"]):
        assert np.array_equal(item.lut, lut_table(name))
    assert window._sliders == []  # the channel axis is not a slider


def test_a_plain_result_with_a_c_axis_gets_a_slider(qtbot):
    window = _window(qtbot, _result(np.zeros((3, 8, 8), np.uint8), "CYX"))
    assert len(_items(window)) == 1
    assert len(window._sliders) == 1


def test_toolbar_api_persists_onto_the_result(qtbot):
    data = np.random.default_rng(2).integers(0, 255, (2, 10, 10)).astype(np.uint16)
    result = CompositeResult(
        "comp", data, ["C", "Y", "X"], channel_axis=0, channel_colormaps=["red", "green"],
    )
    window = _window(qtbot, result)

    window.setActiveImageDisplayLevels(5, 50)
    window.setActiveImageColormap("cyan")
    states = window.getImageLayerStates()
    assert [s["id"] for s in states] == ["C_0", "C_1"]
    assert window.getActiveImageDisplayLevels() == (5.0, 50.0)
    assert window.getActiveImageColormap() == "cyan"
    assert result.getDisplayLayerLevels("C_0") == (5.0, 50.0)
    assert result.getDisplayLayerColormap("C_0") == "cyan"

    window.setImageLayerColormap("C_1", "magenta")
    window.setImageLayerVisible("C_1", False)
    assert result.getDisplayLayerColormap("C_1") == "magenta"
    assert result.getDisplayLayerVisible("C_1") is False
    assert _items(window)[1].isVisible() is False
    assert [s["visible"] for s in window.getImageLayerStates()] == [True, False]

    # A new window on the same result starts from what was persisted.
    again = _window(qtbot, result)
    assert again.getActiveImageColormap() == "cyan"
    assert tuple(_items(again)[0].getLevels()) == (5.0, 50.0)
    assert [s["visible"] for s in again.getImageLayerStates()] == [True, False]


def test_levels_of_a_plain_result_land_on_the_whole_result(qtbot):
    result = _result(np.arange(100, dtype=np.uint16).reshape(10, 10), "YX")
    window = _window(qtbot, result)
    seen = []
    window.sigImageLevelsChanged.connect(lambda meta, levels: seen.append(levels))
    window.setActiveImageDisplayLevels(10, 90)
    window.setActiveImageColormap("hot")
    assert result.getDispLevels() == (10.0, 90.0)
    assert result.getDisplayColormap() == "hot"
    assert seen == [(10.0, 90.0)]
    assert window.getActiveImageDisplayLevelsRange() is not None


class _CountingDataset:
    """Wraps an h5py dataset and records the size of every read."""

    def __init__(self, dataset):
        self._dataset = dataset
        self.shape = dataset.shape
        self.dtype = dataset.dtype
        self.ndim = dataset.ndim
        self.reads: list[int] = []

    def __getitem__(self, key):
        out = np.asarray(self._dataset[key])
        self.reads.append(int(out.size))
        return out


def test_a_lazy_h5py_result_reads_one_plane_at_a_time(qtbot, tmp_path):
    data = np.random.default_rng(3).integers(0, 1000, (6, 40, 50)).astype(np.uint16)
    with h5py.File(tmp_path / "lazy.h5", "w") as handle:
        handle.create_dataset("d", data=data)
        counted = _CountingDataset(handle["d"])
        result = _result(counted, "TYX")
        result.setDispLevels((0.0, 1000.0))  # remembered, so no scan to scale it
        window = _window(qtbot, result)

        plane = 40 * 50
        assert counted.reads == [plane]
        window._sliders[0][0].setValue(4)
        assert np.array_equal(_items(window)[0].image, data[4])
        assert counted.reads == [plane, plane]
        assert max(counted.reads) < data.size


def test_a_lazy_subset_array_result_works(qtbot):
    from imswitch.improcess.model.lazy_array import identity_lazy_view

    data = np.random.default_rng(4).integers(0, 1000, (3, 20, 30)).astype(np.uint16)
    lazy = identity_lazy_view(data, source_shape=data.shape)
    window = _window(qtbot, _result(lazy, "TYX"))
    window._sliders[0][0].setValue(2)
    assert np.array_equal(_items(window)[0].image, data[2])


def test_cursor_readout_for_a_calibrated_result(qtbot):
    data = np.arange(10 * 20, dtype=np.float32).reshape(10, 20)
    result = _result(data, "YX", axis_scales=[0.5, 0.25], scale_unit="um")
    window = _window(qtbot, result)

    # x = 2.0 um is column 8, y = 1.0 um is row 2.
    text = window.readoutText(2.0, 1.0)
    assert "x=2 µm" in text and "y=1 µm" in text
    assert f"value={data[2, 8]:g}" in text


def test_cursor_readout_in_pixels_and_per_channel(qtbot):
    data = np.arange(2 * 6 * 6, dtype=np.uint16).reshape(2, 6, 6)
    result = CompositeResult(
        "comp", data, ["C", "Y", "X"], channel_axis=0, channel_colormaps=["red", "green"],
    )
    window = _window(qtbot, result)
    # The centre of pixel (row 1, column 3) is at world (x=3, y=1).
    text = window.readoutText(3.0, 1.0)
    assert "x=3  y=1" in text
    assert f"comp C_0={data[0, 1, 3]:g}" in text and f"comp C_1={data[1, 1, 3]:g}" in text
    # Outside the image only the position is given.
    assert "value" not in window.readoutText(99, 99)


def test_view_modes_switch_the_displayed_axes(qtbot):
    data = np.random.default_rng(5).integers(0, 255, (4, 6, 8)).astype(np.uint16)
    modes = [ViewMode("XY", (0, 1, 2)), ViewMode("XZ", (1, 0, 2))]
    window = _window(qtbot, _result(data, "ZYX", view_modes=modes))

    assert window._modeCombo.isVisibleTo(window)
    assert np.array_equal(_items(window)[0].image, data[0])
    changed = []
    window.sigViewChanged.connect(lambda: changed.append(1))
    window._modeCombo.setCurrentIndex(1)
    assert window.getViewName() == "XZ"
    assert changed
    assert window.axis_labels == ["Y", "Z", "X"]
    # Displayed (Y, Z, X) with a slider on Y: the plane is data[:, y, :] as (Z, X).
    assert np.array_equal(_items(window)[0].image, data[:, 0, :])
    window.moveDimStep(0, 3)
    assert np.array_equal(_items(window)[0].image, data[:, 3, :])


def test_a_single_view_mode_shows_no_combo(qtbot):
    window = _window(qtbot, _result(np.zeros((4, 4), np.uint8), "YX",
                                    view_modes=[ViewMode("Standard", (0, 1))]))
    assert not window._modeCombo.isVisibleTo(window)


def test_transposed_view_mode_transposes_the_plane(qtbot):
    data = np.arange(6 * 8, dtype=np.uint16).reshape(6, 8)
    window = _window(qtbot, _result(data, "YX", view_modes=[
        ViewMode("A", (0, 1)), ViewMode("B", (1, 0))]))
    window._modeCombo.setCurrentIndex(1)
    assert np.array_equal(_items(window)[0].image, data.T)


class _LayeredResult:
    """A result that supplies its display layers directly (as SegmentationResult does)."""

    def __init__(self, name, data, labels, specs):
        self.name = name
        self.data = data
        self.axis_labels = list(labels)
        self.axis_scales = [1.0] * data.ndim
        self.scale_unit = "px"
        self._specs = specs

    def display_layers(self):
        return list(self._specs)


def _spec(name, data, labels, **kwargs):
    from imswitch.improcess.model.result import DisplayLayerSpec

    return DisplayLayerSpec(name, data, list(labels), **kwargs)


def test_a_segmentation_like_result_shows_labels_over_its_image(qtbot):
    image = np.arange(16 * 16, dtype=np.uint16).reshape(16, 16)
    ids = np.zeros((16, 16), np.int32)
    ids[2:6, 2:6] = 1
    ids[8:12, 8:14] = 2
    specs = [
        _spec("img", image, "YX", role="context", component="source", colormap="gray"),
        _spec("lab", ids, "YX", kind="labels", role="primary", component="labels",
              layer_kwargs={"opacity": 0.6}),
    ]
    window = _window(qtbot, _LayeredResult("seg", ids, "YX", specs))

    assert [layer.kind for layer in window._layers] == ["image", "labels"]
    image_item, label_item = _items(window)
    assert label_item.zValue() > image_item.zValue()
    assert label_item.opacity() == pytest.approx(0.6)
    rgba = label_item.image
    assert rgba.shape == (16, 16, 4)
    assert (rgba[0, 0, 3] == 0) and (rgba[3, 3, 3] == 255)  # 0 transparent, ids opaque
    assert tuple(rgba[3, 3, :3]) != tuple(rgba[9, 9, :3])  # distinct ids, distinct colours
    assert tuple(rgba[3, 3, :3]) == tuple(rgba[5, 4, :3])  # one id, one colour
    # The contrast toolbar still addresses the image, not the labels.
    assert window.getActiveImage() is image
    assert [state["id"] for state in window.getImageLayerStates()] == ["source"]
    assert "later version" not in window.statusText()
    # Visibility goes through the same call as for an image layer.
    window.setImageLayerVisible("labels", False)
    assert not label_item.isVisible()


def test_labels_follow_the_sliders(qtbot):
    image = np.zeros((3, 10, 10), np.uint16)
    ids = np.zeros((3, 10, 10), np.int32)
    ids[1, 2:4, 2:4] = 7
    specs = [_spec("img", image, "ZYX", component="i"),
             _spec("lab", ids, "ZYX", kind="labels", component="l")]
    window = _window(qtbot, _LayeredResult("seg", image, "ZYX", specs))
    label_item = _items(window)[1]

    assert label_item.image[..., 3].max() == 0  # plane 0 has no label
    window.moveDimStep(0, 1)
    assert label_item.image[2, 2, 3] == 255
    window.moveDimStep(0, 2)
    assert label_item.image[..., 3].max() == 0


def test_a_labels_only_result_works(qtbot):
    ids = np.zeros((8, 8), np.int32)
    ids[1:3, 1:3] = 1
    window = _window(qtbot, _LayeredResult("seg", ids, "YX", [_spec("lab", ids, "YX", kind="labels")]))
    assert len(window._layers) == 1
    assert window.getActiveImageDisplayLevelsRange() is None
    window.setActiveImageDisplayLevels(0, 5)  # contrast does not apply to labels; no crash


def test_points_on_a_stack_show_only_the_current_plane(qtbot):
    image = np.zeros((4, 20, 30), np.uint16)
    points = np.array([
        [0, 5.0, 6.0],
        [1, 7.0, 8.0],
        [1, 9.0, 10.0],
        [3, 1.0, 2.0],
        [1.4, 3.0, 4.0],   # within half a plane of 1: shown on plane 1
        [1.6, 3.0, 4.0],   # nearer to plane 2
    ])
    specs = [_spec("img", image, "ZYX", component="i"),
             _spec("pts", points, "ZYX", kind="points", role="overlay", component="p",
                   layer_kwargs={"size": 4, "face_color": "red"})]
    window = _window(qtbot, _LayeredResult("res", image, "ZYX", specs))
    scatter = window._overlays[0].items[0]

    def shown():
        data = scatter.getData()
        return sorted(zip(data[0].tolist(), data[1].tolist()))  # (x=col, y=row)

    assert shown() == [(6.0, 5.0)]
    window.moveDimStep(0, 1)
    assert shown() == [(4.0, 3.0), (8.0, 7.0), (10.0, 9.0)]
    window.moveDimStep(0, 2)
    assert shown() == [(4.0, 3.0)]
    window.moveDimStep(0, 3)
    assert shown() == [(2.0, 1.0)]
    assert scatter.opts["size"] == pytest.approx(4.0)  # napari's data-unit size
    assert scatter.data["brush"][0].color().name() == "#ff0000"


def test_2d_points_always_show_and_hide_with_their_layer(qtbot):
    image = np.zeros((4, 20, 30), np.uint16)
    points = np.array([[2.0, 3.0], [4.0, 5.0]])
    specs = [_spec("img", image, "ZYX", component="i"),
             _spec("pts", points, "YX", kind="points", role="overlay", component="p")]
    window = _window(qtbot, _LayeredResult("res", image, "ZYX", specs))
    scatter = window._overlays[0].items[0]
    assert len(scatter.getData()[0]) == 2
    window.moveDimStep(0, 2)
    assert len(scatter.getData()[0]) == 2
    window.setImageLayerVisible("p", False)
    assert not scatter.isVisible()


def test_shapes_are_drawn_as_outlines_for_every_type(qtbot):
    image = np.zeros((40, 40), np.uint16)
    shapes = [
        np.array([[2, 2], [10, 12]]),                                   # rectangle by 2 corners
        np.array([[20, 20], [20, 30], [30, 30], [30, 20]]),             # ellipse by its box
        np.array([[5, 25], [5, 35], [12, 30]]),                         # polygon
        np.array([[30, 2], [35, 5], [38, 12]]),                         # path
        np.array([[0, 0], [39, 39]]),                                   # line
    ]
    kinds = ["rectangle", "ellipse", "polygon", "path", "line"]
    specs = [_spec("img", image, "YX", component="i"),
             _spec("shp", shapes, "YX", kind="shapes", role="overlay", component="s",
                   layer_kwargs={"shape_type": kinds, "edge_color": "yellow"})]
    window = _window(qtbot, _LayeredResult("res", image, "YX", specs))

    overlay = window._overlays[0]
    assert len(overlay.items) == 1  # one colour: one curve for all five outlines
    x, y = overlay.items[0].getData()
    assert np.isnan(x).sum() == 5  # a break after each of the five shapes
    assert np.nanmin(x) == 0 and np.nanmax(x) == 39
    finite = np.isfinite(x)
    pieces = np.split(np.column_stack([x, y]), np.flatnonzero(~finite))
    sizes = [len(p[np.isfinite(p[:, 0])]) for p in pieces if len(p[np.isfinite(p[:, 0])])]
    # rectangle closed (5), ellipse traced (ELLIPSE_SEGMENTS + 1), polygon closed (4), path (3), line (2)
    from imswitch.improcess.view.image_window import ELLIPSE_SEGMENTS

    assert sizes == [5, ELLIPSE_SEGMENTS + 1, 4, 3, 2]
    assert overlay.items[0].opts["pen"].color().name() == "#ffff00"


def test_nd_shapes_show_on_their_own_plane_only(qtbot):
    image = np.zeros((3, 20, 20), np.uint16)
    shapes = [np.array([[0, 2, 2], [0, 8, 8]]), np.array([[2, 3, 3], [2, 9, 9]])]
    specs = [_spec("img", image, "ZYX", component="i"),
             _spec("shp", shapes, "ZYX", kind="shapes", component="s",
                   layer_kwargs={"shape_type": "line"})]
    window = _window(qtbot, _LayeredResult("res", image, "ZYX", specs))
    curve = window._overlays[0].items[0]

    def finite_points():
        x, _y = curve.getData()
        return int(np.isfinite(x).sum()) if x is not None else 0

    assert finite_points() == 2
    window.moveDimStep(0, 1)
    assert finite_points() == 0
    window.moveDimStep(0, 2)
    assert finite_points() == 2


def test_a_3d_layer_is_reported_not_drawn(qtbot):
    image = np.zeros((8, 8), np.uint8)
    sphere = _spec("sphere", np.zeros((2, 3)), ["s1", "s2", "s3"], kind="points",
                   metadata={"ndisplay": 3}, component="s")
    window = _window(qtbot, _LayeredResult("res", image, "YX", [_spec("i", image, "YX"), sphere]))
    assert window._overlays == []
    assert "3D layer" in window.statusText()


def test_label_colours_are_distinct_and_deterministic():
    from imswitch.improcess.view.image_window import LABEL_COLOURS, label_rgba, label_table

    table = label_table()
    assert table.shape == (LABEL_COLOURS, 3)
    assert len({tuple(row) for row in table}) == LABEL_COLOURS
    plane = np.array([[0, 1], [2, LABEL_COLOURS + 1]])
    rgba = label_rgba(plane)
    assert rgba[0, 0, 3] == 0
    assert tuple(rgba[0, 1, :3]) == tuple(rgba[1, 1, :3])  # ids a table length apart share a colour
    assert tuple(rgba[0, 1, :3]) != tuple(rgba[1, 0, :3])


def test_the_window_closes_by_hiding_and_reports_it(qtbot):
    window = _window(qtbot, _result(np.zeros((8, 8), np.uint8), "YX"))
    window.show()
    closed = []
    window.sigClosed.connect(lambda: closed.append(1))
    window.close()
    assert not window.isVisible()
    assert closed == [1]


def test_activate_emits_sigActivated(qtbot):
    window = _window(qtbot, _result(np.zeros((8, 8), np.uint8), "YX"))
    with qtbot.waitSignal(window.sigActivated, timeout=1000):
        window.activate()


def test_scale_bar_only_for_calibrated_units(qtbot):
    calibrated = _window(qtbot, _result(np.zeros((20, 20), np.uint8), "YX",
                                        axis_scales=[0.1, 0.1], scale_unit="um"))
    calibrated.show()
    calibrated._updateScaleBar()
    assert calibrated.scaleBarVisible()
    plain = _window(qtbot, _result(np.zeros((20, 20), np.uint8), "YX"))
    plain.show()
    plain._updateScaleBar()
    assert not plain.scaleBarVisible()


@pytest.mark.parametrize("maximum, expected", [
    (7.3, 5.0), (2.0, 2.0), (1.0, 1.0), (0.26, 0.2), (130.0, 100.0), (0.0, 0.0), (-3.0, 0.0),
])
def test_nice_length(maximum, expected):
    assert nice_length(maximum) == pytest.approx(expected)


def test_lut_tables():
    assert lut_table("grayclip")[-1].tolist() == [255, 0, 0]
    assert lut_table("gray")[-1].tolist() == [255, 255, 255]
    assert lut_table("green")[-1].tolist() == [0, 255, 0]
    assert lut_table("viridis").shape == (256, 3)
    assert lut_table("no-such-map").tolist() == lut_table("gray").tolist()


#: Pixels skipped at each end of the bar's rectangle: the rectangle includes the
#: outline pen and its antialiased edge, which are not the bar's fill.
BAR_EDGE_INSET_PX = 3


def _scale_bar_pixels(window):
    """The grabbed window's pixels along the middle of the scale bar's rectangle."""
    window.show()
    window.resize(480, 360)
    QtWidgets.QApplication.processEvents()
    window._updateScaleBar()
    QtWidgets.QApplication.processEvents()
    canvas = window._canvas
    scene_rect = window._scalebar.bar.sceneBoundingRect()
    view_rect = canvas.mapFromScene(scene_rect).boundingRect()
    origin = canvas.mapTo(window, view_rect.topLeft())
    image = window.grab().toImage()
    y = origin.y() + view_rect.height() // 2
    return [image.pixelColor(x, y) for x in range(origin.x() + BAR_EDGE_INSET_PX, origin.x() + view_rect.width() - BAR_EDGE_INSET_PX)]


def test_the_scale_bar_draws_a_bright_bar_on_a_dark_image(qtbot):
    result = _result(np.zeros((60, 80), np.uint8), "YX", axis_scales=[0.1, 0.1], scale_unit="um")
    result.setDispLevels((0.0, 255.0))      # fixed, so the zeros are black and not stretched to grey
    window = _window(qtbot, result)

    pixels = _scale_bar_pixels(window)
    image_pixel = window.grab().toImage().pixelColor(window.width() // 2, window.height() // 3)

    assert image_pixel.lightness() < 20
    assert len(pixels) > 10, "the bar has no extent on the canvas"
    assert min(color.lightness() for color in pixels) > 200
    # ... and it lies inside the canvas, not below its edge where it is clipped.
    bar = window._canvas.mapFromScene(window._scalebar.bar.sceneBoundingRect()).boundingRect()
    assert window._canvas.rect().contains(bar)


def test_the_scale_bar_stays_visible_on_a_bright_image(qtbot):
    result = _result(np.full((60, 80), 240, np.uint8), "YX", axis_scales=[0.1, 0.1], scale_unit="um")
    result.setDispLevels((0.0, 255.0))
    window = _window(qtbot, result)

    pixels = _scale_bar_pixels(window)
    window_pixels = window.grab().toImage()

    bar = window._canvas.mapFromScene(window._scalebar.bar.sceneBoundingRect()).boundingRect()
    origin = window._canvas.mapTo(window, bar.topLeft())
    outline = window_pixels.pixelColor(origin.x() + bar.width() // 2, origin.y())
    assert min(color.lightness() for color in pixels) > 200
    assert outline.lightness() < 100, "no dark edge to tell the bar from a white image"


def _view_rect(window):
    return window.viewBox().viewRect()


def test_home_button_restores_the_whole_image_after_zooming(qtbot):
    window = _window(qtbot, _result(np.zeros((60, 80), np.uint8), "YX"))
    window.show()
    QtWidgets.QApplication.processEvents()
    window.resetView()
    whole = _view_rect(window)
    # The whole image (80 x 60 pixels) is in view; pixel centres are on the
    # integers, so the image spans [-0.5, 79.5] x [-0.5, 59.5].
    assert whole.left() <= -0.5 and whole.top() <= -0.5
    assert whole.right() >= 79.5 and whole.bottom() >= 59.5

    window.viewBox().scaleBy((0.25, 0.25), (10, 10))
    window.viewBox().translateBy((7, 5))
    assert _view_rect(window).width() < whole.width()

    window._homeButton.click()

    assert _view_rect(window).width() == pytest.approx(whole.width())
    assert _view_rect(window).height() == pytest.approx(whole.height())
    assert _view_rect(window).left() == pytest.approx(whole.left())
    assert _view_rect(window).top() == pytest.approx(whole.top())


def test_the_home_key_on_the_canvas_does_the_same_and_leaves_the_sliders_alone(qtbot):
    data = np.zeros((4, 60, 80), np.uint8)
    window = _window(qtbot, _result(data, "ZYX"))
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow, timeout=2000)     # shortcuts fire in the active window only
    window._canvas.setFocus()
    whole = _view_rect(window)
    window.viewBox().scaleBy((0.25, 0.25), (10, 10))

    qtbot.keyClick(window._canvas, QtCore.Qt.Key_Home)
    assert _view_rect(window).width() == pytest.approx(whole.width())

    slider = window._sliders[0][0]
    slider.setValue(2)
    window.viewBox().scaleBy((0.25, 0.25), (10, 10))
    slider.setFocus()
    qtbot.keyClick(slider, QtCore.Qt.Key_Home)
    assert slider.value() == 0                                   # the slider keeps its Home
    assert _view_rect(window).width() < whole.width()            # and the view was not reset


def test_the_home_button_sits_in_the_status_row_with_a_tooltip(qtbot):
    window = _window(qtbot, _result(np.zeros((8, 8), np.uint8), "YX"))
    assert window._homeButton.toolTip().startswith("Reset view")
    assert window._homeButton.parentWidget() is window
    assert window._status.isVisibleTo(window) and window._homeButton.isVisibleTo(window)


# --------------------------------------------------------------------------
# the coordinate convention: world (r, c) is the CENTRE of pixel (r, c), as in napari
# --------------------------------------------------------------------------

SCALE_Y, SCALE_X = 2.0, 3.0


def _scaled_window(qtbot, data=None):
    data = np.zeros((40, 50), np.float32) if data is None else data
    return _window(qtbot, _result(data, "YX", axis_scales=[SCALE_Y, SCALE_X], scale_unit="um"))


def _item_rect_in_view(window):
    item = window._layers[0].item
    return item.mapRectToParent(item.boundingRect())


def _pixel_centre_in_view(window, row, col):
    """Where the image item draws the centre of pixel (row, col), in view coordinates."""
    rect = _item_rect_in_view(window)
    shape = window._layers[0].plane.shape
    return (rect.left() + (col + 0.5) * rect.width() / shape[1],
            rect.top() + (row + 0.5) * rect.height() / shape[0])


def test_the_image_is_drawn_centred_on_its_pixel_coordinates(qtbot):
    window = _scaled_window(qtbot)
    rect = _item_rect_in_view(window)
    # Pixel (0, 0) is centred on the origin, so the image starts half a pixel before it.
    assert rect.left() == pytest.approx(-0.5 * SCALE_X)
    assert rect.top() == pytest.approx(-0.5 * SCALE_Y)
    assert rect.width() == pytest.approx(50 * SCALE_X)
    assert rect.height() == pytest.approx(40 * SCALE_Y)
    assert _pixel_centre_in_view(window, 0, 0) == pytest.approx((0.0, 0.0))
    assert _pixel_centre_in_view(window, 10, 12) == pytest.approx((12 * SCALE_X, 10 * SCALE_Y))


def test_a_point_is_drawn_on_the_centre_of_its_pixel(qtbot):
    image = np.zeros((40, 50), np.float32)
    points = np.array([[10.0, 12.0]])
    specs = [_spec("img", image, "YX", component="i", axis_scales=[SCALE_Y, SCALE_X]),
             _spec("pts", points, "YX", kind="points", role="overlay", component="p",
                   axis_scales=[SCALE_Y, SCALE_X])]
    window = _window(qtbot, _LayeredResult("res", image, "YX", specs))
    xs, ys = window._overlays[0].items[0].getData()

    assert (xs[0], ys[0]) == pytest.approx((12 * SCALE_X, 10 * SCALE_Y))
    # ... and that is the middle of the image item's pixel (10, 12).
    assert (xs[0], ys[0]) == pytest.approx(_pixel_centre_in_view(window, 10, 12))


def test_an_outline_through_pixel_centres_runs_through_the_item_pixel_centres(qtbot):
    image = np.zeros((40, 50), np.float32)
    shape = np.array([[[10.0, 12.0], [20.0, 30.0]]])
    specs = [_spec("img", image, "YX", component="i", axis_scales=[SCALE_Y, SCALE_X]),
             _spec("shp", shape, "YX", kind="shapes", role="overlay", component="s",
                   axis_scales=[SCALE_Y, SCALE_X], layer_kwargs={"shape_type": "rectangle"})]
    window = _window(qtbot, _LayeredResult("res", image, "YX", specs))
    x, y = window._overlays[0].items[0].getData()

    assert (x[0], y[0]) == pytest.approx(_pixel_centre_in_view(window, 10, 12))
    assert (np.nanmax(x), np.nanmax(y)) == pytest.approx(_pixel_centre_in_view(window, 20, 30))


def test_the_readout_names_the_nearest_pixel(qtbot):
    data = np.tile(np.arange(50, dtype=np.float32), (40, 1))   # value == column
    window = _scaled_window(qtbot, data)

    assert "value=12 " in window.readoutText(12.3 * SCALE_X, 5 * SCALE_Y) + " "
    assert "value=13 " in window.readoutText(12.6 * SCALE_X, 5 * SCALE_Y) + " "
    # A pixel's centre, and the whole pixel around it, name that pixel.
    for offset in (-0.49, 0.0, 0.49):
        assert "value=12 " in window.readoutText((12 + offset) * SCALE_X, 5 * SCALE_Y) + " "
    # Rows follow the same rule.
    rows = np.tile(np.arange(40, dtype=np.float32)[:, None], (1, 50))
    window = _scaled_window(qtbot, rows)
    assert "value=7 " in window.readoutText(3 * SCALE_X, 7.4 * SCALE_Y) + " "
    assert "value=8 " in window.readoutText(3 * SCALE_X, 7.6 * SCALE_Y) + " "
    # The half pixel before the first centre is still the image; the next is outside.
    assert "value=0 " in window.readoutText(-0.4 * SCALE_X, -0.4 * SCALE_Y) + " "
    assert "value" not in window.readoutText(-0.6 * SCALE_X, 3 * SCALE_Y)


def test_the_whole_image_is_in_view_after_reset(qtbot):
    window = _scaled_window(qtbot)
    window.show()
    QtWidgets.QApplication.processEvents()
    window.viewBox().scaleBy((0.25, 0.25), (10, 10))
    window.resetView()
    view = window.viewBox().viewRect()

    assert view.left() <= -0.5 * SCALE_X + 1e-9 and view.right() >= (50 - 0.5) * SCALE_X - 1e-9
    assert view.top() <= -0.5 * SCALE_Y + 1e-9 and view.bottom() >= (40 - 0.5) * SCALE_Y - 1e-9
    # padding=0: it is the image, not more than the aspect lock needs.
    assert view.left() == pytest.approx(-0.5 * SCALE_X) or view.top() == pytest.approx(-0.5 * SCALE_Y)



def test_component_volume_named_view_and_live_overlay_preserve_result_identity(qtbot):
    from imswitch.improcess.model.result import DisplayLayerSpec

    class ComponentVolume(ArrayProcessingResult):
        def display_layers(self):
            return [DisplayLayerSpec("signal", self.data[:, 0], ["T", "Z", "Y", "X"],
                                     display_levels=(0, 1000), metadata={"component": "signal"})]

        def display_layer_data(self):
            return [self.data[:, 0]]

    data = np.arange(2 * 1 * 3 * 4 * 5, dtype=np.float32).reshape(2, 1, 3, 4, 5)
    original = ComponentVolume("live", data, ["T", "Base", "Z", "Y", "X"])
    window = _window(qtbot, original)
    window.moveDimStep(0, 1)
    window.setNamedView("Left")
    assert window.axis_labels == ["T", "X", "Z", "Y"]
    assert window.current_index()[0] == 1
    assert np.array_equal(window.currentPlane(), data[1, 0, :, :, 0])

    overlay = ComponentVolume("preview", data + 100, list(original.axis_labels))
    assert window.tryFastLiveUpdate(overlay, None, display_only=True)
    assert window.result is original
    assert np.array_equal(window.currentPlane(), overlay.data[1, 0, :, :, 0])
    assert np.array_equal(original.data, data)
    window.setResult(overlay)
    assert window.getViewName() == "Left" and window.current_index()[0] == 1


def test_unscanned_pixels_are_gray_under_a_hotgray_layer_and_the_data_is_untouched(qtbot):
    data = np.linspace(1, 100, 16 * 20, dtype=np.float32).reshape(16, 20)
    data[:, :5] = np.nan
    before = data.copy()
    result = _result(data, "YX", axis_scales=[0.5, 0.5], scale_unit="um")
    window = _window(qtbot, result)
    layer = window._layers[0]
    assert layer.unscanned is not None
    window.setActiveImageColormap("hotgray")
    assert layer.unscanned.image.shape == (16, 20, 4)
    assert layer.unscanned.image[:, :5].tolist() == [[[128, 128, 128, 255]] * 5] * 16
    assert int(layer.unscanned.image[:, 5:, 3].max()) == 0          # measured pixels: nothing drawn
    assert layer.unscanned.boundingRect().isValid()
    assert np.array_equal(layer.item.image, before, equal_nan=True)  # NaN stays NaN
    assert lut_table("hotgray").tolist() == lut_table("hot").tolist()
    window.setActiveImageColormap("hot")                             # off with the map
    assert not layer.unscanned.isVisible()
    window.setActiveImageColormap("hotgray")
    layer.visible = False                                            # and with the layer
    window._refreshPlanes()
    assert not layer.unscanned.isVisible()
