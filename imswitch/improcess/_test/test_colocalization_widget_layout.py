"""The Colocalization panel is laid out like the generic processor panels."""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.model import ProcessingResult
from imswitch.improcess.view.ColocalizationWidget import ColocalizationWidget

#: A Colocalization panel docked at its narrowest must not ask for more than this.
COLOCALIZATION_MAX_MINIMUM_WIDTH = 340


class _Result(ProcessingResult):
    def save(self, path, fmt):  # pragma: no cover - not used
        pass


def _stack(labels=("C", "Y", "X"), planes=3):
    y, x = np.mgrid[:8, :8]
    plane = (y + x).astype(float)
    return _Result(
        name="channels",
        data=np.stack([plane * (index + 1) for index in range(planes)]),
        axis_labels=list(labels),
    )


@pytest.fixture
def panel(qtbot):
    widget = ColocalizationWidget(napariViewer=None)
    qtbot.addWidget(widget)
    return widget


def test_panel_fits_a_narrow_dock(panel):
    panel.setCurrentResult(_stack())
    assert panel.minimumSizeHint().width() <= COLOCALIZATION_MAX_MINIMUM_WIDTH


def test_run_is_full_width_below_the_form(panel):
    panel.resize(340, 400)
    panel.show()
    panel.setCurrentResult(_stack())
    form_bottom = panel.formWidget.geometry().bottom()
    assert panel.runButton.geometry().top() > form_bottom
    margins = panel.layout().contentsMargins()
    assert panel.runButton.geometry().width() == panel.width() - margins.left() - margins.right()
    assert panel.runButton.toolTip()


def test_inputs_wait_for_a_result_and_have_tooltips(panel):
    assert not panel.formWidget.isEnabled()
    panel.setCurrentResult(_stack())
    assert panel.formWidget.isEnabled()
    panel.setCurrentResult(None)
    assert not panel.formWidget.isEnabled()
    for widget in (
        panel.sourceCombo,
        panel.axisCombo,
        panel.indexASpin,
        panel.indexBSpin,
        panel.thresholdASpin,
        panel.thresholdBSpin,
    ):
        assert widget.toolTip()


def test_auto_says_which_axis_it_compares(panel):
    assert panel.axisHintLabel.text() == ""
    panel.setCurrentResult(_stack(planes=3))
    assert panel.axisHintLabel.text() == "Auto: axis C, 3 planes (0 to 2)"
    panel.axisCombo.setCurrentText("C")
    assert panel.axisHintLabel.text() == "axis C, 3 planes (0 to 2)"
    # An axis the stack does not have is said, not hidden.
    panel.axisCombo.setCurrentText("D0")
    assert "not in" in panel.axisHintLabel.text()
    panel.setCurrentResult(_stack(labels=("T", "Y", "X"), planes=2))
    panel.axisCombo.setCurrentText("Auto")
    assert panel.axisHintLabel.text() == "Auto: axis T, 2 planes (0 to 1)"
