"""The multicolor panel keeps its tuning knobs behind an Advanced section."""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("qtpy.QtWidgets")

from imswitch.improcess._test.test_roi_manager_widget_p0 import _Viewer  # noqa: E402
from imswitch.improcess.view.MulticolorWidget import MulticolorWidget  # noqa: E402

#: The panel must fit a narrow dock.
_MAX_MIN_WIDTH = 340
_MAX_MIN_HEIGHT = 440

#: The log asks for at most this many lines, and was once capped at this height.
_MAX_LOG_LINES = 6
_OLD_LOG_CAP_PX = 150


@pytest.fixture
def widget(qtbot):
    panel = MulticolorWidget(_Viewer(np.random.rand(16, 16)))
    qtbot.addWidget(panel)
    panel.show()
    return panel


def test_the_panel_is_compact(widget):
    hint = widget.minimumSizeHint()
    assert hint.width() <= _MAX_MIN_WIDTH
    assert hint.height() <= _MAX_MIN_HEIGHT


def test_advanced_settings_start_closed(widget):
    assert not widget.advancedSection.toggleButton.isChecked()
    assert widget.advancedSection.contentArea.maximumHeight() == 0


def test_closed_advanced_values_are_still_read(widget):
    widget.beadSigmaSpin.setValue(2.25)
    widget.ransacIterSpin.setValue(500)
    params = widget._registration_params([0, 8, 16], "X", "maxproj", "")
    assert params["bead_sigma"] == pytest.approx(2.25)
    assert params["ransac_n_iter"] == 500
    assert not widget.advancedSection.toggleButton.isChecked()


def test_every_action_button_is_present_with_a_tooltip(widget):
    for button in (
        widget.findBeadsButton,
        widget.registerButton,
        widget.loadButton,
        widget.applyButton,
        widget.saveCurrentButton,
    ):
        assert button.toolTip()
        assert button.isVisibleTo(widget)


def test_the_log_is_a_few_lines_that_can_grow(widget):
    line = widget.resultsText.fontMetrics().lineSpacing()
    assert widget.resultsText.sizeHint().height() <= _MAX_LOG_LINES * line
    assert widget.resultsText.maximumHeight() > _OLD_LOG_CAP_PX
