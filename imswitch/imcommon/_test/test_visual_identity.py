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


def test_the_application_icon_survives_an_embedded_napari_viewer(qapp):
    """napari makes its own logo the application icon when it builds a window
    and when its theme changes; embedded, that showed in every ImSwitch title
    bar and on the taskbar."""
    from types import SimpleNamespace
    from imswitch.imcommon.view.guitools.naparitools import EmbeddedNapari

    before = qapp.windowIcon()
    try:
        qapp.setWindowIcon(QtGui.QIcon())            # what napari's window leaves behind
        qtWindow = SimpleNamespace(_get_window_icon=lambda: 'napari-logo.svg')
        EmbeddedNapari._keepApplicationIcon(SimpleNamespace(window=SimpleNamespace(_qt_window=qtWindow)))
        assert not qapp.windowIcon().isNull()
        # ... and what napari asks its window for from then on is ours.
        assert qtWindow._get_window_icon().replace('\\', '/').endswith('icons/imswitch.svg')
    finally:
        qapp.setWindowIcon(before)


def test_the_live_view_button_is_mint_while_live(qapp, qtbot):
    from imswitch.imcontrol.view.widgets.ViewWidget import ViewWidget

    style = qapp.styleSheet()
    try:
        applyApplicationStyle(qapp)
        widget = ViewWidget(None)     # the options are not read by this panel
        qtbot.addWidget(widget)
        widget.resize(300, 120)
        widget.show()
        button = widget.liveviewButton

        def fill():
            qapp.processEvents()
            image = button.grab().toImage()
            return image.pixelColor(4, image.height() // 2).name().upper()

        idle = fill()
        button.setChecked(True)
        assert fill() == '#8ADBB7' != idle
        button.setChecked(False)
        assert fill() == idle
    finally:
        qapp.setStyleSheet(style)
