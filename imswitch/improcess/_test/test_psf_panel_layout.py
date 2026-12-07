"""PSF panel: narrow-dock layout and the one-line data banner."""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("qtpy.QtWidgets")

from qtpy import QtCore, QtWidgets  # noqa: E402

from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.view.PSFResolutionWidget import PSFResolutionWidget  # noqa: E402

#: A narrow dock, in pixels, and the longest warning the panel shows.
_NARROW_WIDTH = 340
_UNCALIBRATED_SHAPE = (24, 24)


@pytest.fixture
def panel(qtbot):
    widget = PSFResolutionWidget(napariViewer=None)
    qtbot.addWidget(widget)
    widget.setCurrentResult(
        ArrayProcessingResult("beads", np.zeros(_UNCALIBRATED_SHAPE, np.float32), ["Y", "X"])
    )
    widget.resize(_NARROW_WIDTH, 700)
    widget.show()
    return widget


def test_the_warning_is_one_line_with_the_full_text_in_its_tooltip(panel):
    banner = panel.dataLabel
    assert not banner.isExpanded()
    assert banner.height() <= 2 * banner.fontMetrics().height()
    assert "pixel size" in banner.toolTip()
    assert banner.toolTip().startswith(banner.text())


def test_clicking_the_banner_shows_everything_and_again_collapses(panel, qtbot):
    banner = panel.dataLabel
    qtbot.mouseClick(banner, QtCore.Qt.LeftButton)
    assert banner.isExpanded()
    assert banner.wordWrap()
    qtbot.mouseClick(banner, QtCore.Qt.LeftButton)
    assert not banner.isExpanded()


def test_no_form_row_runs_past_the_right_edge(panel):
    body = panel.findChild(QtWidgets.QScrollArea).widget()
    assert body.minimumSizeHint().width() <= _NARROW_WIDTH
    viewport_right = panel.findChild(QtWidgets.QScrollArea).viewport().width()
    for control in panel.form.controls.values():
        if control.isVisibleTo(panel):
            right = control.mapTo(body, control.rect().topRight()).x()
            assert right <= viewport_right, control


def test_the_values_are_unchanged_by_the_layout(panel):
    values = panel.form.get_values()
    assert values["source"] == "auto"
    assert set(values) >= {"na", "wavelength_nm", "pixel_size_nm"}
