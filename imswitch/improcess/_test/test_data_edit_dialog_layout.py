"""The data edit dialog opens at a sensible size, whatever the views ask for."""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("qtpy.QtWidgets")

from imswitch.improcess.view.DataEditDialog import DataEditDialog  # noqa: E402

#: The old size hint was 1464 x 590, wider than most screens' half.
_MAX_HINT = (900, 480)
_MAX_DEFAULT = (900, 520)


@pytest.fixture
def dialog(qtbot):
    window = DataEditDialog(None)
    qtbot.addWidget(window)
    return window


def test_the_size_hint_is_compact(dialog):
    hint = dialog.sizeHint()
    assert hint.width() <= _MAX_HINT[0]
    assert hint.height() <= _MAX_HINT[1]


def test_it_opens_at_a_default_size_that_fits_its_content(dialog):
    assert dialog.width() <= _MAX_DEFAULT[0]
    assert dialog.height() <= _MAX_DEFAULT[1]
    assert dialog.width() >= dialog.minimumSizeHint().width()
    assert dialog.height() >= dialog.minimumSizeHint().height()


def test_a_long_file_name_does_not_widen_the_dialog(dialog):
    dialog.updateDataProperties("recording.h5", "dataset", 12)
    before = dialog.sizeHint().width()
    dialog.updateDataProperties("/very/long/" * 30 + "recording.h5", "dataset", 12)
    assert dialog.sizeHint().width() == before
    assert "recording.h5" in dialog.dataName.toolTip()


def test_the_views_and_controls_are_still_there(dialog):
    dialog.setImage(np.zeros((8, 8)), True)
    dialog.updateDataProperties("f.h5", "d", 5)
    assert dialog.slider.maximum() == 4
    assert dialog.showMeanBtn.isVisibleTo(dialog)
    assert dialog.actionBtns.isVisibleTo(dialog)
