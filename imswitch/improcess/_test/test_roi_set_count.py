"""The set chooser's "(n)" is the live number of ROIs in that set."""

import numpy as np
import pytest

pytest.importorskip("qtpy")
from qtpy import QtWidgets  # noqa: E402

from imswitch.imcommon.algorithms.roi import ROIRecord  # noqa: E402
from imswitch.improcess.view.ROIManagerWidget import ROIManagerWidget  # noqa: E402

from .test_roi_manager_widget_p0 import _Viewer  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


@pytest.fixture(params=["image", "no_image"])
def panel(qapp, request):
    viewer = _Viewer(np.ones((16, 16), dtype=float))
    if request.param == "no_image":
        # With no image the table is refreshed through a shorter path.
        viewer.layers.selection.active = None
        viewer.layers.clear()
    widget = ROIManagerWidget(viewer)
    yield widget
    widget.deleteLater()


def _rois(n, start=0):
    return [
        ROIRecord(f"r{i}", "rectangle", (i, i + 2, 0, 2), uid=f"u{i}")
        for i in range(start, start + n)
    ]


def _labels(panel):
    return [panel.setCombo.itemText(i) for i in range(panel.setCombo.count())]


def _assert_counts_match(panel):
    expected = [
        f"{s.name} ({len(panel._model.rois if i == panel._activeIndex else s.rois)})"
        for i, s in enumerate(panel._sets)
    ]
    assert _labels(panel) == expected


def test_add_updates_count(panel):
    panel.add_rois(_rois(3))
    assert _labels(panel) == ["ROIs (3)"]
    _assert_counts_match(panel)


def test_delete_clear_undo_redo_update_count(panel):
    panel.add_rois(_rois(4))
    panel._commands.run(__import__(
        "imswitch.improcess.analysis.roi_commands", fromlist=["DeleteROI"]
    ).DeleteROI("r0"))
    panel.refresh_stats()
    assert _labels(panel) == ["ROIs (3)"]
    panel.undo()
    assert _labels(panel) == ["ROIs (4)"]
    panel.redo()
    assert _labels(panel) == ["ROIs (3)"]
    panel.clear_rois()
    assert _labels(panel) == ["ROIs (0)"]
    panel.undo()
    assert _labels(panel) == ["ROIs (3)"]


def test_delete_selected_and_duplicate_selected(panel):
    panel.add_rois(_rois(2))
    panel.table.selectRow(0)
    panel.duplicate_selected()
    assert _labels(panel) == ["ROIs (3)"]
    panel.table.selectRow(0)
    panel.delete_selected()
    assert _labels(panel) == ["ROIs (2)"]
    _assert_counts_match(panel)


def test_switching_sets_keeps_each_count(panel):
    panel.add_rois(_rois(2))
    panel.new_set("B")
    panel.add_rois(_rois(5, start=10))
    assert _labels(panel) == ["ROIs (2)", "B (5)"]
    panel.setCombo.setCurrentIndex(0)
    assert _labels(panel) == ["ROIs (2)", "B (5)"]
    panel.add_rois(_rois(1, start=20))
    assert _labels(panel) == ["ROIs (3)", "B (5)"]
    panel.duplicate_set()
    _assert_counts_match(panel)
    assert _labels(panel)[-1].endswith("(3)")


def test_restoring_state_shows_counts(panel):
    panel.add_rois(_rois(3))
    state = panel.roiState()
    panel.clear_rois()
    assert _labels(panel) == ["ROIs (0)"]
    panel.setRoiState(state)
    assert _labels(panel) == ["ROIs (3)"]
