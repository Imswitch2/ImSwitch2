"""The point-cloud render panel stays compact and shows only what applies."""

from __future__ import annotations

import pytest

pytest.importorskip("qtpy.QtWidgets")

from imswitch.improcess.view.SmlmRenderWidget import SmlmRenderWidget  # noqa: E402

#: The panel must fit a narrow dock and not tower over the viewer.
_MAX_MIN_WIDTH = 340
_MAX_MIN_HEIGHT = 440


def _panel(qtbot, *, uncertainty=True):
    widget = SmlmRenderWidget()
    qtbot.addWidget(widget)
    widget.setResultContext(
        available=True, has_z=True, has_uncertainty=uncertainty, name="r", count=10
    )
    widget.show()
    return widget


def test_the_panel_is_small(qtbot):
    widget = _panel(qtbot, uncertainty=False)
    hint = widget.minimumSizeHint()
    assert hint.width() <= _MAX_MIN_WIDTH
    assert hint.height() <= _MAX_MIN_HEIGHT


def test_fixed_sigma_rows_are_hidden_when_width_comes_from_uncertainty(qtbot):
    widget = _panel(qtbot, uncertainty=True)
    assert widget.overrides()["mode"] == 1
    assert not widget._sigmaXY.isVisibleTo(widget)
    assert not widget._sigmaZ.isVisibleTo(widget)
    assert not widget._zColor.isVisibleTo(widget)


def test_fixed_sigma_rows_return_in_fixed_mode(qtbot):
    widget = _panel(qtbot, uncertainty=True)
    widget._mode.setCurrentIndex(widget._mode.findData(0))
    assert widget._sigmaXY.isVisibleTo(widget)
    assert widget._sigmaZ.isVisibleTo(widget)
    assert widget._zColor.isVisibleTo(widget)


def test_crop_range_has_one_row_per_axis(qtbot):
    widget = _panel(qtbot)
    rows = {widget._range[a][0].y() for a in "xyz"}
    assert len(rows) == 3
    assert widget._range["x"][0].suffix() == " %"
    widget._range["x"][1].setValue(60)
    assert widget.renderRange() == {"x": (0.0, 0.6)}
