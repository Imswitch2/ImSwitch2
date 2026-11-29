"""Check the font and symbols with the same Qt renderer used by the GUI."""

import pytest
from qtpy import QtGui

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.view.guitools.stylesheet import applyApplicationStyle


@pytest.mark.parametrize("name", ["imswitch", "camera", "laser", "stage", "focus", "run", "stop",
                                  "quick-load-data", "save-reconstruction", "channels", "graph",
                                  "profile", "reset-view"])
def test_symbols_paint_at_toolbar_size(qapp, name):
    image = instrumentIcon(name).pixmap(16, 16).toImage()
    assert not image.isNull()
    assert any(image.pixelColor(x, y).alpha() for x in range(16) for y in range(16))


def test_bundled_typeface_is_selected(qapp):
    font, style = qapp.font(), qapp.styleSheet()
    try:
        applyApplicationStyle(qapp)
        assert QtGui.QFontInfo(qapp.font()).family() == 'Instrument Sans'
    finally:
        qapp.setFont(font)
        qapp.setStyleSheet(style)
