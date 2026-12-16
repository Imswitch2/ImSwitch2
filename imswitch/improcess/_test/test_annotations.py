"""Annotations: the model, its JSON and HDF5 round trips, the napari sync, the panel."""

import json
import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.model.annotations import (  # noqa: E402
    ANNOTATIONS_KEY,
    ARROW,
    ELLIPSE,
    LINE,
    POLYLINE,
    RECTANGLE,
    SCALEBAR,
    TEXT,
    Annotation,
    AnnotationSet,
    AnnotationStyle,
    annotations_of,
    annotations_payload,
)

PIXEL_UM = 0.5


def _one_of_each():
    style = AnnotationStyle(color="#ff00ff", line_width_pt=2.0, font_size_pt=12.0,
                            fill=True, fill_opacity=0.4)
    return AnnotationSet(
        items=[
            Annotation(TEXT, [(1.0, 2.0)], style, text="Mitochondrion"),
            Annotation(ARROW, [(1.0, 1.0), (4.0, 5.0)], plane={"Z": 3}),
            Annotation(LINE, [(0.0, 0.0), (2.0, 2.0)], visible=False),
            Annotation(RECTANGLE, [(1, 1), (1, 3), (2, 3), (2, 1)]),
            Annotation(ELLIPSE, [(1, 1), (1, 3), (2, 3), (2, 1)], style),
            Annotation(POLYLINE, [(0, 0), (1, 2), (3, 1)], closed=True),
            Annotation(SCALEBAR, [(9.0, 1.0)], length=5.0, thickness_pt=4.0, show_label=False),
        ],
        unit="um", pixel_size=(PIXEL_UM, PIXEL_UM), plane_axes=("Y", "X"),
    )


# --- model -----------------------------------------------------------------


def test_json_round_trip_keeps_everything():
    original = _one_of_each()
    restored = AnnotationSet.from_json(original.to_json())
    assert restored.to_dict() == original.to_dict()
    assert restored.unit == "µm"
    assert restored.items[1].plane == {"Z": 3}
    assert restored.items[6].length == 5.0


def test_scale_bar_thickness_is_its_own_and_survives_json():
    bar = Annotation(SCALEBAR, [(1.0, 1.0)], AnnotationStyle(line_width_pt=2.0), length=4.0,
                     thickness_pt=7.5)
    restored = Annotation.from_dict(json.loads(json.dumps(bar.to_dict())))
    assert restored.thickness_pt == 7.5


def test_a_scale_bar_saved_without_thickness_gets_twice_its_line_width():
    from imswitch.improcess.model.annotations import LEGACY_SCALEBAR_THICKNESS_PER_LINE_WIDTH

    data = Annotation(SCALEBAR, [(1.0, 1.0)], AnnotationStyle(line_width_pt=2.5), length=4.0).to_dict()
    del data["thickness_pt"]
    old = Annotation.from_dict(data)
    assert old.thickness_pt == 2.5 * LEGACY_SCALEBAR_THICKNESS_PER_LINE_WIDTH == 5.0
    # a bar that does carry the field keeps it, whatever its line width
    data["thickness_pt"] = 1.0
    assert Annotation.from_dict(data).thickness_pt == 1.0


def test_arrowhead_size_is_fractional_and_survives_json():
    arrow = Annotation(ARROW, [(1, 1), (5, 9)], AnnotationStyle(head_length_pt=2.25, head_width_pt=0.75))
    back = AnnotationSet.from_json(AnnotationSet(items=[arrow]).to_json()).items[0]
    assert (back.style.head_length_pt, back.style.head_width_pt) == (2.25, 0.75)


def test_an_arrow_saved_without_a_head_size_keeps_the_automatic_head():
    data = AnnotationSet(items=[Annotation(ARROW, [(1, 1), (5, 9)])]).to_dict()
    del data["items"][0]["style"]["head_length_pt"]
    del data["items"][0]["style"]["head_width_pt"]
    style = AnnotationSet.from_dict(data).items[0].style
    assert (style.head_length_pt, style.head_width_pt) == (0.0, 0.0)


def test_unknown_schema_is_refused():
    with pytest.raises(ValueError):
        AnnotationSet.from_dict({"schema": "something else", "items": []})


def test_plane_filter():
    annotations = _one_of_each()
    assert len(annotations.visible_on({"Z": 0})) == 5  # hidden line and Z=3 arrow out
    assert len(annotations.visible_on({"Z": 3})) == 6


def test_unit_conversion():
    annotations = AnnotationSet([Annotation(SCALEBAR, [(1.0, 2.0)], length=3.0)], unit="µm",
                                pixel_size=(0.5, 0.5))
    in_nm = annotations.converted("nm", (500.0, 500.0))
    assert in_nm.items[0].points[0] == pytest.approx((1000.0, 2000.0))
    assert in_nm.items[0].length == pytest.approx(3000.0)
    in_px = annotations.converted("px", None)
    assert in_px.items[0].points[0] == pytest.approx((2.0, 4.0))
    back = in_px.converted("um", (0.25, 0.25))
    assert back.items[0].points[0] == pytest.approx((0.5, 1.0))


# --- persistence with the result ---------------------------------------------


def _result():
    from imswitch.improcess.model.array_result import ArrayProcessingResult

    data = np.arange(3 * 20 * 30, dtype=np.uint16).reshape(3, 20, 30)
    return ArrayProcessingResult("cells", data, ["Z", "Y", "X"],
                                 axis_scales=[1.0, PIXEL_UM, PIXEL_UM], scale_unit="um")


def test_a_new_result_gets_an_empty_set_in_its_unit():
    annotations = annotations_of(_result())
    assert len(annotations) == 0
    assert annotations.unit == "µm"
    assert annotations.pixel_size == (PIXEL_UM, PIXEL_UM)
    assert annotations.plane_axes == ("Y", "X")


def test_hdf5_round_trip(tmp_path):
    from imswitch.improcess.model.DataObj import DataObj
    from imswitch.improcess.reconstructors.view_only.reconstructor import ViewOnlyReconstructor

    result = _result()
    original = annotations_of(result)
    original.items.extend(_one_of_each().items)
    path = tmp_path / "cells.h5"
    result.save(path, "hdf5")

    import h5py

    with h5py.File(path, "r") as handle:
        stored = json.loads(handle.attrs[ANNOTATIONS_KEY])
    assert len(stored["items"]) == 7

    data_obj = DataObj("cells.h5", "data", path=str(path))
    loaded = ViewOnlyReconstructor().process(data_obj, {})
    restored = annotations_of(loaded)
    assert [item.to_dict() for item in restored.items] == [item.to_dict() for item in original.items]


def _load(path):
    from imswitch.improcess.model.DataObj import DataObj
    from imswitch.improcess.reconstructors.view_only.reconstructor import ViewOnlyReconstructor

    return ViewOnlyReconstructor().process(DataObj(path.name, "data", path=str(path)), {})


@pytest.mark.parametrize("name", ["cells.ome.tif", "cells.tif"])
def test_tiff_round_trip(tmp_path, name):
    result = _result()
    original = annotations_of(result)
    original.items.extend(_one_of_each().items)
    path = tmp_path / name
    result.save(path, "tiff")

    restored = annotations_of(_load(path))
    assert [item.to_dict() for item in restored.items] == [item.to_dict() for item in original.items]


def test_tiff_without_annotations_loads_without(tmp_path):
    import tifffile

    path = tmp_path / "foreign.tif"
    tifffile.imwrite(str(path), np.zeros((3, 20, 30), np.uint16), description="a camera wrote this")
    assert len(annotations_of(_load(path))) == 0


def test_tiff_with_corrupt_annotations_loads_without_and_warns(tmp_path, caplog):
    import logging

    import tifffile

    path = tmp_path / "corrupt.tif"
    broken = '{"%s": {"schema": "imswitch.improcess.annotations", "items": [{"kind": "ban' % ANNOTATIONS_KEY
    tifffile.imwrite(str(path), np.zeros((3, 20, 30), np.uint16), description=broken)
    with caplog.at_level(logging.WARNING):
        loaded = _load(path)
    assert len(annotations_of(loaded)) == 0
    assert len([r for r in caplog.records if "annotations" in r.getMessage()]) == 1


def test_an_empty_set_writes_nothing():
    result = _result()
    annotations_of(result)
    assert annotations_payload(result) is None


def test_annotations_are_not_provenance():
    from imswitch.improcess.model.footprint import history_of

    result = _result()
    before = history_of(result)
    annotations_of(result).items.append(Annotation(TEXT, [(0, 0)], text="x"))
    assert history_of(result) == before


# --- napari sync ---------------------------------------------------------------

napari = pytest.importorskip("napari")
from napari.components import ViewerModel  # noqa: E402

from imswitch.improcess.controller.AnnotationLayerSync import (  # noqa: E402
    DETAILS_LAYER_NAME,
    ITEMS_LAYER_NAME,
    PLANE_THIS,
    AnnotationLayerSync,
)


def _viewer():
    viewer = ViewerModel()
    viewer.add_image(np.zeros((4, 20, 30)), scale=(1.0, PIXEL_UM, PIXEL_UM), name="cells")
    viewer.dims.axis_labels = ("Z", "Y", "X")
    return viewer


@pytest.fixture
def synced():
    viewer = _viewer()
    sync = AnnotationLayerSync(viewer)
    annotations = _one_of_each()
    sync.attach(annotations)
    return viewer, sync, annotations


def test_model_is_drawn_into_the_shapes_layer(synced):
    viewer, sync, annotations = synced
    layer = viewer.layers[ITEMS_LAYER_NAME]
    # Z=0: the hidden line and the Z=3 arrow are not drawn
    assert list(layer.shape_type) == ["rectangle", "rectangle", "ellipse", "polygon", "line"]
    assert list(layer.features["label"])[0] == "Mitochondrion"
    assert list(layer.features["annotation_id"]) == [
        item.id for item in annotations.visible_on({"Z": 0})]
    # the scale bar is drawn at its exact length, in world units
    bar = np.asarray(layer.data[-1])
    assert bar[1, 1] - bar[0, 1] == pytest.approx(5.0)
    viewer.dims.set_current_step(0, 3)
    assert "line" in list(layer.shape_type)
    details = viewer.layers[DETAILS_LAYER_NAME]
    assert list(details.shape_type) == ["line", "polygon"]
    shaft, head = details.data
    tail, tip = annotations.items[1].points
    np.testing.assert_allclose(shaft[0], tail)
    np.testing.assert_allclose(shaft[1], head[1:].mean(axis=0))
    np.testing.assert_allclose(head[0], tip)
    arrow_index = list(layer.features["annotation_id"]).index(annotations.items[1].id)
    assert layer.edge_color[arrow_index, 3] == 0
    np.testing.assert_allclose(layer.data[arrow_index], [tail, tip])


def test_text_has_no_outline_and_no_fill_but_can_still_be_grabbed(synced):
    viewer, sync, annotations = synced
    layer = sync.items_layer
    alone = sync.add(Annotation(TEXT, [(6.0, 11.0)], text="Nucleus"))  # under no other shape
    index = list(layer.features["annotation_id"]).index(alone.id)
    for text_index in (0, index):
        assert layer.edge_width[text_index] == 0
        assert layer.edge_color[text_index, 3] == 0 and layer.face_color[text_index, 3] == 0
    assert layer.get_value((6.0, 11.0))[0] == index


def test_text_keeps_its_size_against_the_image_when_zooming(synced):
    from imswitch.improcess.controller.AnnotationLayerSync import (
        DEFAULT_CANVAS_DPI, TEXT_CAP_HEIGHT_EM)

    viewer, sync, annotations = synced
    for layer in (sync.items_layer, sync.details_layer):
        assert layer.text.scaling
    # napari's size is a capital's height in screen points per world unit
    cap_height = annotations.items[0].style.font_size_pt * sync.world_per_pt() * TEXT_CAP_HEIGHT_EM
    assert sync.items_layer.text.size == pytest.approx(cap_height * 72.0 / DEFAULT_CANVAS_DPI)


def test_the_screen_arrowhead_has_the_size_set_on_the_arrow(synced):
    viewer, sync, annotations = synced
    arrow = annotations.items[1]
    viewer.dims.set_current_step(0, 3)
    sync.apply_style([arrow.id], head_length_pt=2.5, head_width_pt=0.75)
    k = sync.world_per_pt()
    shaft, head = sync.details_layer.data
    np.testing.assert_allclose(np.linalg.norm(head[0] - head[1:].mean(axis=0)), 2.5 * k, rtol=1e-5)
    np.testing.assert_allclose(np.linalg.norm(head[1] - head[2]), 0.75 * k, rtol=1e-5)


def test_a_hairline_is_drawn_at_least_one_screen_pixel_wide(synced):
    viewer, sync, annotations = synced
    layer = sync.items_layer
    rectangle = annotations.items[3]
    index = list(layer.features["annotation_id"]).index(rectangle.id)
    sync.apply_style([rectangle.id], line_width_pt=0.25)
    true_width = 0.25 * sync.world_per_pt()
    viewer.camera.zoom = 0.5 / true_width  # the line would be half a pixel
    assert layer.edge_width[index] == pytest.approx(1.0 / viewer.camera.zoom)
    viewer.camera.zoom = 8.0 / true_width  # zoomed in, it has its own width
    assert layer.edge_width[index] == pytest.approx(true_width)
    assert rectangle.style.line_width_pt == 0.25  # the model never changes


def test_drawing_in_napari_adds_to_the_model(synced):
    viewer, sync, annotations = synced
    layer = sync.items_layer
    count = len(annotations)
    sync.pending_kind = ARROW
    layer.add_lines([np.array([[1.0, 1.0], [5.0, 9.0]])])
    assert len(annotations) == count + 1
    added = annotations.items[-1]
    assert added.kind == ARROW
    assert added.points == [(1.0, 1.0), (5.0, 9.0)]
    assert added.plane is None


def test_drawing_on_this_plane_records_the_plane(synced):
    viewer, sync, annotations = synced
    viewer.dims.set_current_step(0, 2)
    sync.plane_mode = PLANE_THIS
    sync.pending_kind = RECTANGLE
    sync.items_layer.add_rectangles([np.array([[1.0, 1.0], [3.0, 4.0]])])
    assert annotations.items[-1].plane == {"Z": 2}


def test_moving_and_deleting_in_napari_updates_the_model(synced):
    viewer, sync, annotations = synced
    layer = sync.items_layer
    text_id = annotations.items[0].id
    data = list(layer.data)
    data[0] = data[0] + np.array([1.0, 2.0])
    layer.data = data
    assert annotations.find(text_id).points[0] == pytest.approx((2.0, 4.0))
    layer.selected_data = {0}
    layer.remove_selected()
    assert annotations.find(text_id) is None
    sync.undo()
    assert annotations.find(text_id) is not None


def test_resizing_a_text_box_changes_its_font_size_and_moving_it_does_not(synced):
    viewer, sync, annotations = synced
    layer = sync.items_layer
    text = annotations.items[0]
    data = list(layer.data)
    data[0] = data[0] + np.array([0.5, 0.25])
    layer.data = data
    assert text.style.font_size_pt == 12.0
    centre = np.asarray(layer.data[0]).mean(axis=0)
    data = list(layer.data)
    data[0] = centre + (data[0] - centre) * 1.5
    layer.data = data
    assert text.style.font_size_pt == 18.0
    assert text.points[0] == pytest.approx(tuple(centre))
    data = list(layer.data)
    data[0] = centre + (data[0] - centre) * 100.0
    layer.data = data
    assert text.style.font_size_pt == 72.0  # the panel's largest
    sync.undo()
    assert annotations.find(text.id).style.font_size_pt == 18.0


def test_resizing_a_scale_bar_changes_its_length(synced):
    viewer, sync, annotations = synced
    layer = sync.items_layer
    bar = annotations.items[-1]
    index = list(layer.features["annotation_id"]).index(bar.id)
    data = list(layer.data)
    data[index] = np.array([[9.0, 1.0], [9.0, 8.5]])
    layer.data = data
    assert bar.length == pytest.approx(7.5)


def test_selection_follows_both_ways(synced):
    viewer, sync, annotations = synced
    seen = []
    sync.add_selection_listener(seen.append)
    sync.items_layer.selected_data = {1}
    assert seen[-1] == [annotations.visible_on({"Z": 0})[1].id]
    sync.select_ids([annotations.items[0].id])
    assert set(sync.items_layer.selected_data) == {0}


def test_clear_all_can_be_undone(synced):
    viewer, sync, annotations = synced
    sync.clear()
    assert len(annotations) == 0 and len(sync.items_layer.data) == 0
    sync.undo()
    assert len(annotations) == 7
    sync.redo()
    assert len(annotations) == 0


def test_annotations_never_become_rois(qtbot, synced):
    viewer, sync, annotations = synced
    from imswitch.improcess.view.ROIManagerWidget import ROIManagerWidget

    manager = ROIManagerWidget(viewer)
    qtbot.addWidget(manager)
    sync.pending_kind = RECTANGLE
    sync.items_layer.add_rectangles([np.array([[1.0, 1.0], [3.0, 4.0]])])
    # Pressing "Add" in the ROI manager picks up only its own drawn shapes.
    manager.add_current_rectangle()
    state = manager.roiState()
    assert all(not item["roi_set"].get("rois") for item in state["sets"])
    assert ITEMS_LAYER_NAME not in [layer.name for layer in viewer.layers
                                    if layer.name == "Viewer Tools"]


# --- panel -----------------------------------------------------------------------


@pytest.fixture
def panel(qtbot):
    from imswitch.improcess.view.AnnotationWidget import AnnotationWidget

    viewer = _viewer()
    widget = AnnotationWidget(viewer, schedule=lambda fn: fn())
    qtbot.addWidget(widget)
    result = _result()
    widget.setCurrentResult(result)
    return viewer, widget, result


@pytest.mark.parametrize("kind", [LINE, ARROW, RECTANGLE, ELLIPSE])
def test_panel_drag_tracks_the_mouse(panel, kind):
    from types import SimpleNamespace
    from napari.layers.shapes import _shapes_mouse_bindings as mouse

    _, widget, result = panel
    widget.toolButtons[kind].click()
    layer = widget.sync.items_layer
    event = SimpleNamespace(type="mouse_press", position=(10., 20.))
    drag = getattr(mouse, layer.mode)(layer, event)
    next(drag)
    assert set(layer.selected_data) == {0}
    event.type = "mouse_move"
    for position in [(12., 22.), (45., 110.)]:
        event.position = position
        next(drag)
    expected = np.asarray(layer.data[0]).copy()
    assert np.ptp(expected[:, 1]) > 2 * np.ptp(expected[:, 0]) > 40
    event.type = "mouse_release"
    with pytest.raises(StopIteration):
        next(drag)
    item, = annotations_of(result).items
    assert item.kind == kind
    np.testing.assert_allclose(item.points, expected)


def test_panel_fits_a_340_px_dock(panel):
    from imswitch.improcess.view.AnnotationWidget import PANEL_WIDTH_PX

    _viewer_, widget, _result_ = panel
    assert widget.minimumSizeHint().width() <= PANEL_WIDTH_PX


def test_icon_buttons_have_tooltips_and_names(panel):
    from qtpy import QtWidgets

    _viewer_, widget, _result_ = panel
    for button in widget.findChildren(QtWidgets.QToolButton):
        if button.toolButtonStyle() == 0:  # Qt.ToolButtonIconOnly
            assert button.toolTip() and button.accessibleName()


def test_panel_adds_text_and_edits_it(panel):
    viewer, widget, result = panel
    widget.toolButtons[TEXT].click()
    annotations = annotations_of(result)
    assert [item.kind for item in annotations] == [TEXT]
    assert widget.itemList.topLevelItemCount() == 1
    widget.editField.setText("Golgi")
    widget._applyEdit()
    assert annotations.items[0].text == "Golgi"
    assert list(widget.sync.items_layer.features["label"]) == ["Golgi"]


def test_panel_scale_bar_length_edit(panel):
    viewer, widget, result = panel
    widget.toolButtons[SCALEBAR].click()
    bar = annotations_of(result).items[0]
    widget.editField.setText("2.5")
    widget._applyEdit()
    assert bar.length == 2.5


def test_panel_scale_bar_thickness_is_separate_from_line_width(panel):
    from imswitch.improcess.model.annotations import DEFAULT_SCALEBAR_THICKNESS_PT

    viewer, widget, result = panel
    widget.toolButtons[SCALEBAR].click()
    bar = annotations_of(result).items[0]
    assert bar.thickness_pt == DEFAULT_SCALEBAR_THICKNESS_PT
    widget.lineWidthSpin.setValue(6.0)
    assert bar.thickness_pt == DEFAULT_SCALEBAR_THICKNESS_PT  # the line width no longer moves it
    widget.barThicknessSpin.setValue(8.0)
    assert bar.thickness_pt == 8.0
    # the next bar starts from the value last set
    widget.toolButtons[SCALEBAR].click()
    assert annotations_of(result).items[-1].thickness_pt == 8.0
    # selecting a bar shows its own thickness
    bar.thickness_pt = 5.0
    widget._selectRows([bar.id])
    assert widget.barThicknessSpin.value() == 5.0


def test_panel_style_applies_to_selection_and_defaults(panel):
    viewer, widget, result = panel
    widget.toolButtons[TEXT].click()
    widget.colorButton.setColor("#00ff00")
    assert annotations_of(result).items[0].style.color == "#00ff00"
    assert widget.sync.default_style.color == "#00ff00"


def test_panel_sizes_take_hundredths_of_a_point(panel):
    viewer, widget, result = panel
    widget.lineWidthSpin.setValue(0.25)
    assert widget.lineWidthSpin.value() == 0.25
    assert widget.sync.default_style.line_width_pt == 0.25


def test_panel_arrowhead_size_applies_to_the_selected_arrow_and_the_next(panel):
    viewer, widget, result = panel
    annotations = annotations_of(result)
    widget.sync.add(Annotation(ARROW, [(1, 1), (5, 9)]))
    arrow = annotations.items[0]
    assert widget.headLengthSpin.text() == "Auto" and widget.headWidthSpin.text() == "Auto"
    widget._selectRows([arrow.id])
    widget.headLengthSpin.setValue(2.25)
    widget.headWidthSpin.setValue(0.75)
    assert (arrow.style.head_length_pt, arrow.style.head_width_pt) == (2.25, 0.75)
    assert widget.sync.default_style.head_width_pt == 0.75
    widget.headWidthSpin.setValue(0.0)
    assert arrow.style.head_width_pt == 0.0 and widget.headWidthSpin.text() == "Auto"


def test_panel_arrowhead_steps_from_the_automatic_size(panel):
    viewer, widget, result = panel
    widget.lineWidthSpin.setValue(2.0)  # automatic head: 8 pt long, 6.4 pt wide
    widget.headLengthSpin.stepBy(-1)
    assert widget.headLengthSpin.value() == pytest.approx(7.5)
    widget.headWidthSpin.stepBy(1)
    assert widget.headWidthSpin.value() == pytest.approx(6.5)  # 0.8 x 7.5, one step up
    widget.headWidthSpin.setValue(0.5)
    widget.headWidthSpin.stepBy(-1)
    assert widget.headWidthSpin.value() == 0.5  # stepping down never lands on automatic


def test_panel_shows_the_style_of_the_selected_item_without_editing_it(panel):
    viewer, widget, result = panel
    annotations = annotations_of(result)
    widget.sync.add(Annotation(ARROW, [(1, 1), (5, 9)], AnnotationStyle(
        color="#ff0000", line_width_pt=0.75, head_length_pt=3.5)))
    widget.sync.add(Annotation(LINE, [(2, 1), (6, 9)]))
    arrow, line = annotations.items
    before = annotations.to_dict()
    widget._selectRows([arrow.id])
    assert widget.lineWidthSpin.value() == 0.75
    assert widget.headLengthSpin.value() == 3.5
    assert widget.colorButton.color() == "#ff0000"
    widget._selectRows([line.id])
    assert widget.lineWidthSpin.value() == line.style.line_width_pt
    assert annotations.to_dict() == before
    assert not widget.sync.can_undo() or len(widget.sync._undo) == 2  # only the two adds
    # the bar is what the next item gets
    assert widget.sync.default_style.color == line.style.color


def test_panel_hide_duplicate_reorder_delete(panel):
    from qtpy import QtCore

    viewer, widget, result = panel
    widget.toolButtons[TEXT].click()
    annotations = annotations_of(result)
    widget._duplicate()
    assert len(annotations) == 2
    duplicate_id = annotations.items[1].id
    widget._selectRows([duplicate_id])
    widget._move(-1)
    assert annotations.items[0].id == duplicate_id
    row = widget.itemList.topLevelItem(1)  # the list shows the top item first
    row.setCheckState(0, QtCore.Qt.Unchecked)
    assert annotations.find(str(row.data(0, QtCore.Qt.UserRole))).visible is False
    widget._selectRows([duplicate_id])
    widget._delete()
    assert annotations.find(duplicate_id) is None


def test_panel_saves_and_loads_json(panel, tmp_path):
    viewer, widget, result = panel
    widget.attachAnnotationSet(_one_of_each())
    path = widget.saveAnnotations(tmp_path / "set")
    assert path.suffix == ".json"
    widget.sync.clear()
    widget.loadAnnotations(path)
    assert len(annotations_of(result)) == 7


def test_panel_offers_annotations_of_a_result_on_the_same_grid(panel):
    viewer, widget, result = panel
    other = _result()
    other.coordinate_space_uid = result.coordinate_space_uid
    annotations_of(other).items.append(Annotation(TEXT, [(1, 1)], text="from other"))
    widget.setAvailableResults([("a", result), ("b", other)])
    assert not widget._hintHost.isHidden()
    widget.copyButton.click()
    assert [item.text for item in annotations_of(result)] == ["from other"]


def test_panel_without_a_result_is_inert(qtbot):
    from imswitch.improcess.view.AnnotationWidget import AnnotationWidget

    widget = AnnotationWidget(_viewer(), schedule=lambda fn: fn())
    qtbot.addWidget(widget)
    widget.setCurrentResult(None)
    assert not widget.toolButtons[TEXT].isEnabled()
