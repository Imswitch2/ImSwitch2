"""Interactive horizontal-distance measurements in the shared Graph panel."""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.model import PlotPayload, PlotSeries
from imswitch.improcess.model.plotting import build_graph_delta_x_record


@pytest.fixture(scope="module")
def qapp():
    from qtpy import QtWidgets

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


def _payload(title="Peaks", x=None):
    if x is None:
        x = np.array([10.0, 20.0, 30.0, 40.0])
    return PlotPayload(
        title=title,
        x_label="Distance (µm)",
        y_label="Intensity",
        series=[
            PlotSeries(
                name="profile",
                x=np.asarray(x, dtype=float),
                y=np.array([0.0, 4.0, 1.0, 3.0]),
                kind="line",
            )
        ],
    )


def test_graph_delta_x_record_sorts_endpoints():
    record = build_graph_delta_x_record(_payload(), 8.5, 2.0)

    assert record == {
        "kind": "graph-delta-x",
        "plot": "Peaks",
        "x_axis": "Distance (µm)",
        "x_1": 2.0,
        "x_2": 8.5,
        "delta_x": 6.5,
    }


@pytest.mark.usefixtures("qapp")
def test_measurement_region_updates_readout_and_pushes_table_record():
    from imswitch.improcess.view.GraphWidget import GraphWidget

    widget = GraphWidget()
    pushed = []
    widget.sigResultPushed.connect(
        lambda columns, records: pushed.append((list(columns), list(records)))
    )
    widget.setPlotPayloads([_payload()])

    widget.measureButton.setChecked(True)
    assert widget._measurementRegion is not None
    widget._measurementRegion.setRegion((12.5, 37.5))

    assert "Δx=25" in widget.measurementLabel.text()
    assert widget.pushMeasurementButton.isEnabled()

    widget.pushMeasurementButton.click()
    assert len(pushed) == 1
    columns, records = pushed[0]
    # The plot's own curves are reported alongside the manual measurement:
    # pushing used to send the Δx row and nothing else, so a plot carrying fit
    # parameters put none of them in the table.
    kinds = [record["kind"] for record in records]
    assert kinds.count("graph-series") == len(_payload().series)
    assert kinds[-1] == "graph-delta-x"
    assert records[-1] == {
        "kind": "graph-delta-x",
        "plot": "Peaks",
        "x_axis": "Distance (µm)",
        "x_1": 12.5,
        "x_2": 37.5,
        "delta_x": 25.0,
    }
    assert all(key in columns for key in records[-1])
    assert all(key in columns for key in records[0])


@pytest.mark.usefixtures("qapp")
def test_push_reports_the_plot_without_any_measurement():
    """The button used to require Δx markers and silently do nothing without
    them — which is what made pressing it on a fit plot look broken."""
    from imswitch.improcess.view.GraphWidget import GraphWidget

    widget = GraphWidget()
    pushed = []
    widget.sigResultPushed.connect(
        lambda columns, records: pushed.append((list(columns), list(records)))
    )
    widget.setPlotPayloads([_payload()])

    assert widget.pushMeasurementButton.isEnabled()
    widget.pushMeasurementButton.click()

    assert len(pushed) == 1
    _columns, records = pushed[0]
    assert records and all(record["kind"] == "graph-series" for record in records)


@pytest.mark.usefixtures("qapp")
def test_push_carries_the_payload_parameters():
    """A fit's coefficients ride in PlotPayload.metadata, which nothing else
    renders; every pushed row has to carry them or they stay invisible."""
    from imswitch.improcess.model.plotting import PlotPayload, PlotSeries
    from imswitch.improcess.view.GraphWidget import GraphWidget

    widget = GraphWidget()
    pushed = []
    widget.sigResultPushed.connect(
        lambda columns, records: pushed.append((list(columns), list(records)))
    )
    widget.setPlotPayloads([
        PlotPayload(
            title="Off-switching kinetics",
            x_label="time (ms)",
            series=[PlotSeries(name="decay", y=np.array([1.0, 0.5, 0.25]))],
            metadata={"t_half_ms": 12.5, "fit1_r2": 0.998},
        )
    ])

    widget.pushMeasurementButton.click()

    _columns, records = pushed[0]
    assert records[0]["t_half_ms"] == 12.5
    assert records[0]["fit1_r2"] == 0.998


@pytest.mark.usefixtures("qapp")
def test_selecting_another_plot_recreates_measurement_for_its_x_range():
    from imswitch.improcess.view.GraphWidget import GraphWidget

    widget = GraphWidget()
    widget.setPlotPayloads([
        _payload("First"),
        _payload("Second", x=np.array([100.0, 200.0, 300.0, 400.0])),
    ])
    widget.measureButton.setChecked(True)
    first_region = widget._measurementRegion

    widget.plotSelector.setCurrentIndex(1)

    assert widget._measurementRegion is not None
    assert widget._measurementRegion is not first_region
    assert widget._measurementRegion.getRegion() == pytest.approx((200.0, 300.0))

    widget.clear()
    assert not widget.measureButton.isEnabled()
    assert not widget.measureButton.isChecked()
    assert widget._measurementRegion is None
    assert not widget.pushMeasurementButton.isEnabled()


def test_the_plot_is_exported_as_png_and_svg(qapp, tmp_path, monkeypatch):
    from qtpy import QtGui, QtWidgets

    from imswitch.improcess.view.GraphWidget import PNG_EXPORT_SCALE, GraphWidget

    widget = GraphWidget()
    toolbar = QtWidgets.QToolBar()
    toolbar.addAction(widget.exportImageAction)
    toolbar_button = toolbar.widgetForAction(widget.exportImageAction)
    assert not toolbar_button.isEnabled()
    assert not widget.exportImageButton.isEnabled()
    widget.resize(600, 400)
    widget.setPlotPayloads([_payload()])
    widget.show()
    qapp.processEvents()
    assert widget.exportImageButton.isEnabled()

    png = str(tmp_path / "curve.png")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName",
                        lambda *args: (png, "PNG picture (*.png)"))
    toolbar_button.click()
    image = QtGui.QImage(png)
    assert not image.isNull()
    assert image.width() == int(widget.plot.plotItem.width() * PNG_EXPORT_SCALE)

    svg = widget.exportImage(tmp_path / "curve.svg")
    text = open(svg, encoding="utf-8").read()
    assert "<svg" in text and "<path" in text

    # A name without an ending is a PNG.
    assert widget.exportImage(tmp_path / "bare").endswith("bare.png")
    widget.close()


#: A Graph panel docked at its narrowest must not ask for more than this.
GRAPH_MAX_MINIMUM_WIDTH = 340


def test_the_graph_panel_fits_a_narrow_dock(qapp):
    from imswitch.improcess.view.GraphWidget import GraphWidget

    widget = GraphWidget()
    widget.setPlotPayloads([_payload()])
    assert widget.minimumSizeHint().width() <= GRAPH_MAX_MINIMUM_WIDTH
    for button in (
        widget.overlayButton,
        widget.unpinButton,
        widget.measureButton,
        widget.pushMeasurementButton,
        widget.exportImageButton,
        widget.exportWhiteButton,
        widget.logYButton,
    ):
        assert button.toolTip() and button.accessibleName()


def test_the_vertical_axis_can_be_logarithmic(qapp):
    from imswitch.improcess.view.GraphWidget import GraphWidget

    widget = GraphWidget()
    assert not widget.logYButton.isEnabled()
    widget.setPlotPayloads([_payload()])
    assert widget.logYButton.isEnabled() and not widget.isLogY()
    widget.logYButton.setChecked(True)
    assert widget.isLogY()
    assert widget.plot.plotItem.ctrl.logYCheck.isChecked()
    assert not widget.plot.plotItem.ctrl.logXCheck.isChecked()
    # It stays on when another plot is drawn.
    widget.setPlotPayloads([_payload("Other")])
    assert widget.plot.plotItem.ctrl.logYCheck.isChecked()
    widget.logYButton.setChecked(False)
    assert not widget.plot.plotItem.ctrl.logYCheck.isChecked()


def _corner_pixel(path):
    from qtpy import QtGui

    image = QtGui.QImage(str(path))
    return QtGui.QColor(image.pixel(1, 1))


def test_export_on_white_restores_the_screen_look(qapp, tmp_path):
    from imswitch.improcess.view.GraphWidget import GraphWidget

    widget = GraphWidget()
    widget.resize(600, 400)
    widget.setPlotPayloads([_payload()])
    widget.show()
    qapp.processEvents()
    brush_before = widget.plot.backgroundBrush().color().name()
    axis_pen_before = widget.plot.plotItem.getAxis("left").pen().color().name()

    default = widget.exportImage(tmp_path / "default.png")
    white = widget.exportImage(tmp_path / "white.png", white_background=True)
    assert _corner_pixel(white).name() == "#ffffff"
    # The default export is unchanged: it keeps the on-screen background.
    assert _corner_pixel(default).name() == brush_before

    assert widget.plot.backgroundBrush().color().name() == brush_before
    assert widget.plot.plotItem.getAxis("left").pen().color().name() == axis_pen_before

    # The button turns it on for the plain call too.
    widget.exportWhiteButton.setChecked(True)
    again = widget.exportImage(tmp_path / "again.png")
    assert _corner_pixel(again).name() == "#ffffff"
    assert widget.plot.backgroundBrush().color().name() == brush_before

    svg = widget.exportImage(tmp_path / "white.svg", white_background=True)
    assert "<svg" in open(svg, encoding="utf-8").read()
    widget.close()


def test_save_data_writes_the_curves_shown_and_they_reopen(qapp, tmp_path):
    from imswitch.improcess.model.measurement_result import MeasurementResult
    from imswitch.improcess.model.saved_result import load_saved_result
    from imswitch.improcess.view.GraphWidget import GraphWidget

    widget = GraphWidget()
    assert not widget.saveDataButton.isEnabled()
    widget.setPlotPayloads([_payload("Profile A"), _payload("Profile B", x=[1.0, 2.0, 3.0, 4.0])])
    assert widget.saveDataButton.isEnabled()

    # One plot is shown, so one is saved; under Overlay both are.
    widget.saveData(tmp_path / "one.h5")
    widget.overlayButton.setChecked(True)
    widget.saveData(tmp_path / "both.zarr")
    widget.saveData(tmp_path / "both.csv")

    one = load_saved_result(tmp_path / "one.h5")
    both = load_saved_result(tmp_path / "both.zarr")
    assert isinstance(one, MeasurementResult) and one.name == "Profile A" and one.kind == "curve"
    assert [plot.title for plot in one.plot_payloads()] == ["Profile A"]
    assert [plot.title for plot in both.plot_payloads()] == ["Profile A", "Profile B"]
    series = both.plot_payloads()[1].series[0]
    assert series.x.tolist() == [1.0, 2.0, 3.0, 4.0] and series.y.tolist() == [0.0, 4.0, 1.0, 3.0]
    assert both.plot_payloads()[0].x_label == "Distance (µm)"
    lines = (tmp_path / "both.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "profile x [Distance (µm)],profile,profile x [Distance (µm)],profile"
    assert lines[1] == "10.0,0.0,1.0,0.0"
    widget.close()


def test_save_data_with_nothing_shown_is_refused(qapp, tmp_path):
    from imswitch.improcess.view.GraphWidget import GraphWidget

    widget = GraphWidget()
    with pytest.raises(ValueError, match="no plot to save"):
        widget.saveData(tmp_path / "none.h5")
    assert not (tmp_path / "none.h5").exists()
    widget.close()
