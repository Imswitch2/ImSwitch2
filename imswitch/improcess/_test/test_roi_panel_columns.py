"""Hidden columns and column widths survive a restart."""

import numpy as np
import pytest

pytest.importorskip("qtpy")
from qtpy import QtWidgets  # noqa: E402

from imswitch.improcess.view.ROIManagerWidget import ROIManagerWidget  # noqa: E402

from .test_roi_manager_widget_p0 import _Viewer  # noqa: E402

DRAGGED_WIDTH = 123


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


def _panel():
    return ROIManagerWidget(_Viewer(np.ones((16, 16), dtype=float)))


def _col(panel, label):
    return panel.column_index(label)


def test_hidden_columns_and_widths_round_trip(qapp):
    first = _panel()
    first.set_column_shown("Type", False)
    first.table.setColumnWidth(_col(first, "Name"), DRAGGED_WIDTH)
    state = first.roiState()
    assert "Type" in state["options"]["hidden_columns"]
    assert state["options"]["column_widths"]["Name"] == DRAGGED_WIDTH

    second = _panel()
    second.setRoiState(state)
    assert second.table.isColumnHidden(_col(second, "Type"))
    assert not second.table.isColumnHidden(_col(second, "Name"))
    assert second.table.columnWidth(_col(second, "Name")) == DRAGGED_WIDTH


def test_show_all_columns_is_remembered(qapp):
    panel = _panel()
    panel.set_column_shown("Type", False)
    panel.show_all_columns()
    assert panel.roiState()["options"]["hidden_columns"] == []


def test_state_without_the_new_options_still_loads(qapp):
    panel = _panel()
    state = panel.roiState()
    state["options"].pop("hidden_columns")
    state["options"].pop("column_widths")
    panel.setRoiState(state)
    assert not panel.table.isColumnHidden(_col(panel, "Type"))
