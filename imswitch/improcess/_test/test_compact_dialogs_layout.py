"""The small ImProcess dialogs fit a narrow window and say what they mean."""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("qtpy.QtWidgets")

from qtpy import QtWidgets  # noqa: E402

from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.view.ContrastBrightnessDialog import (  # noqa: E402
    ContrastBrightnessDialog,
    decimals_for_range,
)
from imswitch.improcess.view.ImageCalculatorDialog import ImageCalculatorDialog  # noqa: E402
from imswitch.improcess.view.LocalizationImportDialog import LocalizationImportDialog  # noqa: E402
from imswitch.improcess.view.MergeChannelsDialog import MergeChannelsDialog  # noqa: E402
from imswitch.improcess.view.StackCombineDialog import StackCombineDialog  # noqa: E402

#: Narrowest window the dialogs must work in, in pixels.
_NARROW_WIDTH = 340
#: The contrast dialog's size hint was once dominated by a 640 x 480 plot.
_MAX_CONTRAST_HINT = (400, 450)


def _image(name, shape=(2, 8, 10), labels=("Z", "Y", "X")):
    return ArrayProcessingResult(name, np.zeros(shape, np.float32), list(labels))


def _fits_narrow(dialog):
    assert dialog.minimumSizeHint().width() <= _NARROW_WIDTH
    assert dialog.minimumWidth() <= _NARROW_WIDTH


def test_stack_combine_fits_a_narrow_window_with_full_labels(qtbot):
    dialog = StackCombineDialog([_image("a"), _image("b")])
    qtbot.addWidget(dialog)
    _fits_narrow(dialog)
    assert dialog.padCheck.text() == "Pad to a common size"
    assert "differ in size" in dialog.padCheck.toolTip()
    assert dialog.modeCombo.minimumContentsLength() < len(dialog.modeCombo.itemText(1))


def test_merge_channels_fits_and_its_checkbox_is_short(qtbot):
    dialog = MergeChannelsDialog([_image("a", (8, 10), ("Y", "X")), _image("b", (8, 10), ("Y", "X"))])
    qtbot.addWidget(dialog)
    _fits_narrow(dialog)
    assert dialog.compositeCheck.text() == "Create composite"
    assert dialog.compositeCheck.toolTip()
    assert dialog.selected_params()["name"] == "Merged channels"


def test_image_calculator_says_what_a_blank_name_becomes(qtbot):
    dialog = ImageCalculatorDialog([_image("a"), _image("b")])
    qtbot.addWidget(dialog)
    _fits_narrow(dialog)
    assert dialog.nameEdit.placeholderText() == "a add b"
    dialog.operationCombo.setCurrentIndex(dialog.operationCombo.findText("subtract"))
    assert dialog.nameEdit.placeholderText() == "a subtract b"
    assert dialog.selected_params()["name"] is None


@pytest.mark.parametrize(
    ("low", "high", "decimals"),
    [(0.0, 1.0, 4), (0.0, 255.0, 1), (0.0, 65535.0, 0)],
)
def test_contrast_levels_show_digits_that_fit_the_data(low, high, decimals):
    assert decimals_for_range(low, high) == decimals


def test_contrast_dialog_follows_the_data_range_and_stays_small(qtbot):
    dialog = ContrastBrightnessDialog()
    qtbot.addWidget(dialog)
    dialog.setDataRange(0.0, 255.0)
    dialog.setLevels(10.0, 200.0)
    assert dialog.minSpin.decimals() == dialog.maxSpin.decimals() == 1
    assert dialog.minSpin.text() == "10.0"
    hint = dialog.sizeHint()
    assert hint.width() <= _MAX_CONTRAST_HINT[0]
    assert hint.height() <= _MAX_CONTRAST_HINT[1]


def _csv(tmp_path, header):
    path = tmp_path / "points.csv"
    path.write_text(header + "\n1,2,3,4\n")
    return path


def test_import_dialog_note_is_short_with_the_whole_text_one_click_away(qtbot, tmp_path):
    dialog = LocalizationImportDialog(_csv(tmp_path, "frame,x,y"))
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog._detailsButton.isVisibleTo(dialog)
    short = dialog._warning.text()
    assert len(short) < len(dialog._warning.toolTip())
    assert "pixel size" in short and "precision" in short
    dialog._detailsButton.setChecked(True)
    assert dialog._warning.text() == dialog._warning.toolTip()
    assert "falls back to PSF width" in dialog._warning.text()


def test_import_dialog_needs_no_details_for_a_blocking_message(qtbot, tmp_path):
    dialog = LocalizationImportDialog(_csv(tmp_path, "alpha,beta"))
    qtbot.addWidget(dialog)
    dialog.show()
    assert not dialog._detailsButton.isVisibleTo(dialog)
    assert "Choose a column" in dialog._warning.text()
    ok = dialog._buttons.button(QtWidgets.QDialogButtonBox.Ok)
    assert not ok.isEnabled()
