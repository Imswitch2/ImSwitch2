"""The ROI manager fits a narrow dock: its toolbar wraps instead of forcing
the panel wide, every button says what it does, and every action is still
reachable from a button or a menu."""

import numpy as np
import pytest

pytest.importorskip("qtpy")
from qtpy import QtCore, QtWidgets  # noqa: E402

from imswitch.imcommon.algorithms.roi import ROIRecord  # noqa: E402
from imswitch.improcess.view.ROIManagerWidget import ROIManagerWidget  # noqa: E402
from imswitch.improcess.view.toolbar_tools import FlowLayout  # noqa: E402

from .test_roi_manager_widget_p0 import _Viewer  # noqa: E402

#: The narrowest dock the panel must work in, with nothing clipped.
NARROW_DOCK_WIDTH = 340
#: A panel height that leaves room for the toolbar and a few table rows.
PANEL_HEIGHT = 320


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


@pytest.fixture
def panel(qapp):
    widget = ROIManagerWidget(_Viewer(np.arange(4096, dtype=float).reshape(64, 64)))
    widget.add_rois([
        ROIRecord(f"roi{i}", "rectangle", (5 + i * 10, 15 + i * 10, 5, 20))
        for i in range(3)
    ])
    yield widget
    widget.close()
    widget.deleteLater()


def _toolbarButtons(panel):
    """The panel's own buttons: those placed in a toolbar group (a line
    edit's clear button or a combo's arrow is not one)."""
    return [
        button for button in panel.toolbar.findChildren(QtWidgets.QAbstractButton)
        if button.parentWidget().parentWidget() is panel.toolbar
    ]


def test_the_panel_fits_a_narrow_dock(panel, qapp):
    assert panel.minimumSizeHint().width() <= NARROW_DOCK_WIDTH


def test_nothing_is_clipped_or_overlapping_at_the_narrow_width(panel, qapp):
    panel.resize(NARROW_DOCK_WIDTH, PANEL_HEIGHT)
    panel.show()
    qapp.processEvents()
    try:
        widgets = [
            panel.shapeCombo, panel.setCombo, panel.filterEdit,
            *(b for b in _toolbarButtons(panel) if b.isVisible()),
        ]
        rects = []
        for widget in widgets:
            assert widget.isVisible(), widget
            topLeft = widget.mapTo(panel, QtCore.QPoint(0, 0))
            rect = QtCore.QRect(topLeft, widget.size())
            assert panel.rect().contains(rect), (widget, rect)
            # Squeezed below its size hint is what made labels overlap before.
            wanted = widget.sizeHint().boundedTo(widget.maximumSize())
            assert widget.width() >= wanted.width(), widget
            rects.append((widget, rect))
        for i, (a, ra) in enumerate(rects):
            for b, rb in rects[i + 1:]:
                assert not ra.intersects(rb), (a, b)
        # The toolbar sits above the table, not on it.
        tableTop = panel.table.mapTo(panel, QtCore.QPoint(0, 0)).y()
        assert all(rect.bottom() < tableTop for _w, rect in rects)
    finally:
        panel.hide()


def test_every_button_has_a_tooltip(panel):
    buttons = _toolbarButtons(panel)
    assert len(buttons) >= 10
    for button in buttons:
        assert button.toolTip().strip(), button.text() or button
    for widget in (panel.shapeCombo, panel.setCombo, panel.filterEdit):
        assert widget.toolTip().strip()


def test_every_action_is_still_reachable(panel):
    def texts(menu):
        found = set()
        for action in menu.actions():
            if action.menu() is not None:
                found |= texts(action.menu())
            elif action.text():
                found.add(action.text())
        return found

    inMenus = set()
    for button in (panel.editButton, panel.measureMenuButton,
                   panel.fileButton, panel.setsButton):
        inMenus |= texts(button.menu())
    for label in ("Rename…", "Properties…", "Specify…", "Duplicate", "Clear",
                  "Deselect", "Sort", "Associate with slices",
                  "Remove Slice Info", "AND (intersection)", "Create Mask",
                  "Measurements…", "Refresh Stats", "Multi Measure",
                  "Multi Plot", "Across Results", "Save ROI set…",
                  "Open ROI set…", "Import ImageJ ROIs…", "Export CSV…",
                  "Export JSON…", "New set…", "Default appearance…"):
        assert label in inMenus, label
    for button in (panel.drawButton, panel.captureButton, panel.updateButton,
                   panel.deleteButton, panel.undoButton, panel.redoButton,
                   panel.measureButton, panel.showAllCheck, panel.labelsCheck):
        assert isinstance(button, QtWidgets.QAbstractButton)


def test_menu_entries_call_their_slot_without_arguments(panel):
    # triggered(bool) must not reach a slot whose first parameter is optional,
    # such as multi_measure(axis_label=None).
    calls = []
    menu = QtWidgets.QMenu()
    action = panel._menuAction(menu, "Probe", lambda *args: calls.append(args), "tip")
    action.trigger()
    assert calls == [()] and action.toolTip() == "tip"


def test_the_view_toggles_round_trip_through_the_saved_state(panel, qapp):
    panel.labelsCheck.setChecked(True)
    panel.associateSlicesCheck.setChecked(True)
    panel.showAllCheck.setChecked(False)
    state = panel.roiState()
    other = ROIManagerWidget(_Viewer(np.zeros((8, 8))))
    try:
        other.setRoiState(state)
        assert other.labelsCheck.isChecked()
        assert other.associateSlicesCheck.isChecked()
        assert not other.showAllCheck.isChecked()
    finally:
        other.close()
        other.deleteLater()


def test_columns_can_be_hidden_and_stay_hidden_across_a_rebuild(panel):
    column = panel.column_index("Type")
    assert column >= 0 and not panel.table.isColumnHidden(column)
    panel.set_column_shown("Type", False)
    assert panel.table.isColumnHidden(column)
    panel._applyColumns("um")  # a calibrated image rebuilds the header
    assert panel.table.isColumnHidden(panel.column_index("Type"))
    panel.show_all_columns()
    assert not panel.table.isColumnHidden(panel.column_index("Type"))


def test_the_flow_layout_wraps_instead_of_widening(qapp):
    host = QtWidgets.QWidget()
    flow = FlowLayout(host)
    buttons = [QtWidgets.QPushButton(f"Button {i}") for i in range(6)]
    for button in buttons:
        flow.addWidget(button)
    widest = max(button.sizeHint().width() for button in buttons)
    assert flow.minimumSize().width() == widest
    oneLine = flow.heightForWidth(flow.sizeHint().width())
    assert oneLine == max(button.sizeHint().height() for button in buttons)
    assert flow.heightForWidth(widest) > oneLine
    buttons[0].hide()
    assert flow.sizeHint().width() < sum(b.sizeHint().width() for b in buttons)
