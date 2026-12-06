"""The ROI statistics panel: compact toolbar, same actions."""

import importlib
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy import QtWidgets

from imswitch.improcess.analysis.roi_stats import compute_roi_stats

# The package re-exports the class under the module's name.
roi_stats_module = importlib.import_module("imswitch.improcess.view.ROIStatsWidget")

#: A ROI statistics panel docked at its narrowest must not ask for more than this.
ROI_STATS_MAX_MINIMUM_WIDTH = 340


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def widget(qapp, monkeypatch):
    # The drawing tool needs a real napari viewer; the toolbar does not.
    service = MagicMock()
    monkeypatch.setattr(
        roi_stats_module,
        "ViewerToolService",
        SimpleNamespace(for_viewer=lambda _viewer: service),
    )
    viewer = SimpleNamespace(
        layers=[],
        dims=SimpleNamespace(current_step=(), events=SimpleNamespace(current_step=MagicMock())),
    )
    w = roi_stats_module.ROIStatsWidget(viewer)
    w.service = service
    return w


def test_toolbar_fits_a_narrow_dock(widget):
    widget._show_stats(compute_roi_stats(np.arange(25.0).reshape(5, 5)))
    assert widget.minimumSizeHint().width() <= ROI_STATS_MAX_MINIMUM_WIDTH


def test_icon_buttons_have_names_and_tooltips(widget):
    for button, name in (
        (widget.runButton, "Update"),
        (widget.clearButton, "Clear ROI"),
        (widget.pushButton, "Push to table"),
    ):
        assert not button.icon().isNull()
        assert button.accessibleName() == name
        assert button.toolTip()


def test_the_three_actions_still_work(widget):
    widget._show_stats(compute_roi_stats(np.arange(25.0).reshape(5, 5)))
    pushed = []
    widget.sigResultPushed.connect(lambda columns, records: pushed.append((columns, records)))
    widget.pushButton.click()
    assert pushed and pushed[0][1][0]["kind"] == "roi-stats"
    widget.clearButton.click()
    widget.service.clear.assert_called()
    widget.runButton.click()
    # No image layer in the fake viewer: the table says so.
    assert "No image layer" in widget.table.table.item(0, 1).text()
