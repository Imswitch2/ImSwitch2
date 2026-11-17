"""Plot-control-row behaviour on the ResultsTableWidget.

Constructs the real Qt widget under an offscreen QApplication, but imports it
by path to avoid the view package's matplotlib/napari import chain (mirrors
``test_results_table.py``).
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

_view_path = Path(__file__).parent.parent / "view"
sys.path.insert(0, str(_view_path))
try:
    from ResultsTableWidget import ResultsTableWidget
finally:
    sys.path.pop(0)

from qtpy import QtWidgets


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


@pytest.fixture
def widget(qapp):
    w = ResultsTableWidget(show_filter=True, show_csv=True, show_plot=True)
    w.set_records(
        ["area", "ecc", "label"],
        [
            {"area": 1.0, "ecc": 0.1, "label": "a"},
            {"area": 2.0, "ecc": 0.2, "label": "b"},
            {"area": 3.0, "ecc": 0.3, "label": "c"},
        ],
    )
    return w


def _select_kind(widget, kind):
    for index, (_label, value) in enumerate(widget._PLOT_TYPES):
        if value == kind:
            widget.plotTypeCombo.setCurrentIndex(index)
            return
    raise AssertionError(f"kind {kind!r} not found")


def test_accessors_and_numeric_columns(widget):
    assert widget.get_columns() == ["area", "ecc", "label"]
    assert len(widget.get_records()) == 3
    # Text column 'label' is excluded.
    assert widget.numeric_columns() == ["area", "ecc"]


def test_plot_combos_only_offer_numeric_columns(widget):
    assert [widget.plotXCombo.itemText(i) for i in range(widget.plotXCombo.count())] == ["area", "ecc"]


def test_histogram_spec(widget):
    specs = []
    widget.sigPlotRequested.connect(specs.append)
    _select_kind(widget, "histogram")
    widget.plotXCombo.setCurrentText("area")
    widget._on_plot_clicked()
    assert specs == [{"kind": "histogram", "column": "area"}]


def test_line_spec_uses_x_and_y(widget):
    specs = []
    widget.sigPlotRequested.connect(specs.append)
    _select_kind(widget, "line")
    widget.plotXCombo.setCurrentText("area")
    widget.plotYCombo.setCurrentText("ecc")
    widget._on_plot_clicked()
    assert specs == [{"kind": "line", "x_column": "area", "y_column": "ecc"}]


def test_hist2d_spec(widget):
    specs = []
    widget.sigPlotRequested.connect(specs.append)
    _select_kind(widget, "hist2d")
    widget.plotXCombo.setCurrentText("ecc")
    widget.plotYCombo.setCurrentText("area")
    widget._on_plot_clicked()
    assert specs == [{"kind": "hist2d", "x_column": "ecc", "y_column": "area"}]


def test_y_combo_hidden_for_histogram_shown_for_xy(widget):
    # isVisibleTo reflects the intended visibility without showing the window.
    _select_kind(widget, "histogram")
    assert not widget.plotYCombo.isVisibleTo(widget)
    _select_kind(widget, "scatter")
    assert widget.plotYCombo.isVisibleTo(widget)


def test_plot_button_disabled_without_numeric_columns(qapp):
    w = ResultsTableWidget(show_plot=True)
    w.set_records(["label"], [{"label": "a"}, {"label": "b"}])
    assert not w.plotButton.isEnabled()


def _visible_column(widget, column):
    return [
        widget.table.item(row, column).text()
        for row in range(widget.table.rowCount())
    ]


def test_result_publication_never_enables_automatic_sorting(qapp):
    w = ResultsTableWidget(show_plot=False)
    try:
        assert not w.table.isSortingEnabled()
        w.set_records(["result", "quantity"], [
            {"result": "z", "quantity": "period"},
            {"result": "a", "quantity": "sigma"},
        ])
        w.append_records(["result", "quantity"], [
            {"result": "b", "quantity": "orientation"},
        ])
        assert not w.table.isSortingEnabled()
        assert _visible_column(w, 0) == ["z", "a", "b"]
    finally:
        w.close()


def test_explicit_header_sort_and_reverse_are_preserved_on_repaint(qapp):
    w = ResultsTableWidget(show_plot=False)
    try:
        w.set_records(["value"], [{"value": "b"}, {"value": "a"}])
        w.table.horizontalHeader().sectionClicked.emit(0)
        assert _visible_column(w, 0) == ["a", "b"]
        assert not w.table.isSortingEnabled()
        w.table.horizontalHeader().sectionClicked.emit(0)
        assert _visible_column(w, 0) == ["b", "a"]

        w.append_records(["value"], [{"value": "c"}])
        assert _visible_column(w, 0) == ["c", "b", "a"]
        assert w.get_records() == [
            {"value": "b"}, {"value": "a"}, {"value": "c"},
        ]
    finally:
        w.close()


def test_sort_column_survives_reordering_and_drops_when_removed(qapp):
    w = ResultsTableWidget(show_plot=False)
    try:
        w.set_records(["x", "y"], [{"x": "a", "y": "z"}, {"x": "b", "y": "a"}])
        w.table.horizontalHeader().sectionClicked.emit(1)
        assert _visible_column(w, 0) == ["b", "a"]
        w.set_records(["y", "x"], [{"x": "a", "y": "z"}, {"x": "b", "y": "a"}])
        assert _visible_column(w, 1) == ["b", "a"]
        w.set_records(["x"], [{"x": "a"}, {"x": "b"}])
        assert w._sort_column_name is None
        assert not w.table.horizontalHeader().isSortIndicatorShown()
    finally:
        w.close()


def test_same_schema_append_only_creates_new_rows(qapp, monkeypatch):
    w = ResultsTableWidget(show_plot=False)
    try:
        w.set_records(["result", "value"], [{"result": "scan0", "value": 1}])
        original_item = w.table.item(0, 0)
        monkeypatch.setattr(
            w, "_repaint_table",
            lambda: pytest.fail("append with stable columns must not rebuild the table"),
        )
        for index in range(1, 6):
            w.append_records(["result", "value"], [
                {"result": f"scan{index}", "value": index},
            ])
        assert w.table.rowCount() == 6
        assert w.table.item(0, 0) is original_item
        assert _visible_column(w, 0) == [f"scan{i}" for i in range(6)]
        assert not w.table.isSortingEnabled()
        assert [row["value"] for row in w.get_records()] == list(range(6))
    finally:
        w.close()


def test_new_columns_fall_back_to_repaint_without_losing_old_rows(qapp):
    w = ResultsTableWidget(show_plot=False)
    try:
        w.set_records(["result", "value"], [{"result": "old", "value": 1}])
        w.append_records(["result", "extra"], [{"result": "new", "extra": 9}])
        assert w.get_columns() == ["result", "value", "extra"]
        assert w.table.rowCount() == 2
        assert [w.table.item(0, i).text() for i in range(3)] == ["old", "1", ""]
        assert [w.table.item(1, i).text() for i in range(3)] == ["new", "", "9"]
    finally:
        w.close()


def test_incremental_append_respects_active_filter_and_csv(qapp, tmp_path):
    w = ResultsTableWidget(show_plot=False)
    try:
        w.set_records(["source", "value"], [{"source": "a", "value": 1}])
        w.apply_filter("match")
        w.append_records(["source", "value"], [
            {"source": "matching", "value": 2},
            {"source": "other", "value": 3},
        ])
        assert [w.table.isRowHidden(i) for i in range(3)] == [True, False, True]
        path = tmp_path / "results.csv"
        w.to_csv(path)
        from ResultsTableWidget import records_from_csv
        cols, rows = records_from_csv(path.read_text(encoding="utf-8"))
        assert cols == ["source", "value"]
        assert rows == w.get_records()
    finally:
        w.close()


def test_incremental_append_updates_plot_columns(qapp):
    w = ResultsTableWidget(show_plot=True)
    try:
        w.set_records(["signal"], [{"signal": "absent"}])
        assert not w.plotButton.isEnabled()
        w.append_records(["signal"], [{"signal": 2.5}])
        assert w.numeric_columns() == ["signal"]
        assert w.plotButton.isEnabled()
        assert w.plotXCombo.currentText() == "signal"
    finally:
        w.close()


def test_incremental_append_after_manual_sort_keeps_order_and_filter(qapp):
    w = ResultsTableWidget(show_plot=False)
    try:
        w.set_records(["value"], [{"value": "b"}, {"value": "a"}])
        w.table.horizontalHeader().sectionClicked.emit(0)
        w.apply_filter("a")
        w.append_records(["value"], [{"value": "c"}, {"value": "aa"}])
        assert _visible_column(w, 0) == ["a", "aa", "b", "c"]
        assert [w.table.isRowHidden(i) for i in range(4)] == [False, False, True, True]
        assert w.get_records() == [
            {"value": "b"}, {"value": "a"}, {"value": "c"}, {"value": "aa"},
        ]
    finally:
        w.close()
