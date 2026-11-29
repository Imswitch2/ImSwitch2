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


def test_napari_palette_is_local_to_viewer_and_preserves_canvas(qapp):
    from napari.settings import get_settings
    from napari.utils.theme import get_theme
    from imswitch.imcommon.view.guitools.viewer_theme import midnightViewerTheme

    user_theme = get_settings().appearance.theme
    dark = get_theme('dark')
    name = midnightViewerTheme()
    themed = get_theme(name)
    assert midnightViewerTheme() == name
    assert themed.background != dark.background
    assert themed.canvas == dark.canvas
    assert get_theme('dark') == dark
    assert get_settings().appearance.theme == user_theme


def test_dock_header_rotates_without_reserving_text_width(qtbot):
    from imswitch.imcommon.view.guitools.docks import titledDock

    dock = titledDock('Detector Settings')
    qtbot.addWidget(dock)
    label = dock.label
    label.setOrientation('horizontal')
    height = label.sizeHint().height()
    label.setOrientation('vertical')
    assert label.minimumSizeHint().width() == height
    assert label.sizeHint().height() > height
    assert label.accessibleName() == 'Detector Settings'
