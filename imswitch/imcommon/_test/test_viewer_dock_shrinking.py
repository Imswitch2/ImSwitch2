"""The docks beside the embedded viewer's canvas scroll instead of insisting
on their height, and share a squeezed height by need
(``naparitools.makeViewerDocksShrinkable``). Tested on a plain QMainWindow
with docks like napari's: no OpenGL is needed for what is under test.

    pytest imswitch/imcommon/_test/test_viewer_dock_shrinking.py -v
"""

import pytest

pytest.importorskip('pytestqt')

from qtpy import QtCore, QtWidgets  # noqa: E402

from imswitch.imcommon.view.guitools import naparitools  # noqa: E402
from imswitch.imcommon.view.guitools.docks import ShrinkablePanel  # noqa: E402


class _Tall(QtWidgets.QWidget):
    def __init__(self, height, width=250):
        super().__init__()
        self._size = QtCore.QSize(width, height)

    def sizeHint(self):
        return self._size

    def minimumSizeHint(self):
        return self._size


def _viewerWindow(qtbot, heights):
    window = QtWidgets.QMainWindow()
    qtbot.addWidget(window)
    window.setCentralWidget(QtWidgets.QWidget())
    docks = []
    for name, height in heights:
        dock = QtWidgets.QDockWidget(name)
        dock.setObjectName(name)
        dock.setWidget(_Tall(height))
        window.addDockWidget(QtCore.Qt.LeftDockWidgetArea, dock)
        docks.append(dock)
    return window, docks


NAPARI_LIKE = [('layer controls', 330), ('update levels widget', 100), ('layer list', 280)]


def test_the_viewer_no_longer_adds_up_the_heights_of_its_docks(qtbot):
    window, _docks = _viewerWindow(qtbot, NAPARI_LIKE)
    window.show()
    qtbot.waitExposed(window)
    before = window.minimumSizeHint().height()
    assert before >= 700, 'setup: as napari, the docks insist on their height'

    assert naparitools.makeViewerDocksShrinkable(window) == 3
    qtbot.wait(20)  # the window hears of it through its event queue

    assert window.minimumSizeHint().height() < 250
    window.resize(900, 300)
    qtbot.wait(20)
    assert window.height() == 300


def test_making_the_docks_shrinkable_twice_changes_nothing_more(qtbot):
    window, docks = _viewerWindow(qtbot, NAPARI_LIKE)
    naparitools.makeViewerDocksShrinkable(window)
    wrapped = [dock.widget() for dock in docks]

    assert naparitools.makeViewerDocksShrinkable(window) == 0
    assert [dock.widget() for dock in docks] == wrapped


def test_a_dock_keeps_the_width_its_content_needs(qtbot):
    window, docks = _viewerWindow(qtbot, NAPARI_LIKE)
    naparitools.makeViewerDocksShrinkable(window)

    assert docks[0].widget().minimumSizeHint().width() == 250


def test_a_dock_under_the_canvas_is_left_alone(qtbot):
    window, _docks = _viewerWindow(qtbot, NAPARI_LIKE)
    console = QtWidgets.QDockWidget('console')
    content = _Tall(200)
    console.setWidget(content)
    window.addDockWidget(QtCore.Qt.BottomDockWidgetArea, console)

    naparitools.makeViewerDocksShrinkable(window)

    assert console.widget() is content


def test_a_squeezed_viewer_shows_its_docks_scrolling_not_over_each_other(qtbot):
    window, docks = _viewerWindow(qtbot, NAPARI_LIKE)
    naparitools.makeViewerDocksShrinkable(window)
    window.resize(900, 400)
    window.show()
    qtbot.waitExposed(window)
    qtbot.wait(50)

    spans = sorted((dock.y(), dock.y() + dock.height()) for dock in docks)
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), spans
    assert spans[-1][1] <= window.height()


# ----------------------------------------------------------------------
# How a squeezed height is shared
# ----------------------------------------------------------------------

heightsFor = naparitools._DockHeightBalancer.heightsFor


def test_with_room_for_the_controls_the_layer_list_takes_what_is_left():
    heights = heightsFor(700, [355, 126, 300], [56, 56, 56], [False, False, True])
    assert heights == [355, 126, 219]


def test_the_layer_list_keeps_room_for_a_few_layers_before_the_controls_scroll():
    heights = heightsFor(560, [355, 126, 300], [56, 56, 56], [False, False, True])
    assert sum(heights) == 560
    assert heights[2] >= 100
    assert heights[0] > heights[2], 'the controls are squeezed last'


def test_a_height_below_every_minimum_is_still_shared_out():
    heights = naparitools.dividedHeights(90, [355, 126, 300], [56, 56, 56])
    assert len(heights) == 3 and all(height >= 1 for height in heights)
    assert sum(heights) <= 90


def test_divided_heights_add_up_and_respect_the_minimums():
    heights = naparitools.dividedHeights(400, [355, 126, 150], [56, 56, 56])
    assert sum(heights) == 400
    assert all(height >= 56 for height in heights)


# ----------------------------------------------------------------------
# A panel in a dock that may be narrower than the panel
# ----------------------------------------------------------------------

def test_a_shrinkable_panel_asks_for_its_size_but_does_not_insist(qtbot):
    panel = _Tall(300, width=446)
    wrapped = ShrinkablePanel(panel)
    qtbot.addWidget(wrapped)

    assert wrapped.sizeHint() == QtCore.QSize(446, 300)
    assert wrapped.minimumSizeHint().width() <= 200
    assert wrapped.minimumSizeHint().height() <= 80
