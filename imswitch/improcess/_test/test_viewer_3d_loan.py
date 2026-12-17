"""A result that takes the 3D canvas gives it back (storm cloud, polarisation).

Before: the point-cloud display only ever raised ``ndisplay`` and the next image
result was drawn in a 3D canvas as one slab; the slice gallery drew its 2D
montage into the 3D viewer and did not come back with 2D.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from napari.components import ViewerModel

from imswitch.imcommon.view.guitools.napari_camera import Viewer3D
from imswitch.improcess.view.ReconstructionView import ReconstructionView
from imswitch.improcess.view.gallery_view import GALLERY_LAYER_NAME, GalleryView
from imswitch.improcess.view.NapariStormDisplay import NapariStormDisplay

pytestmark = pytest.mark.nohardware


class _Result:
    def __init__(self, dims):
        self.dims = dims


@pytest.fixture
def storm():
    viewer = ViewerModel()
    viewer.add_image(np.zeros((4, 4)))
    rule = Viewer3D(viewer)
    display = NapariStormDisplay(viewer, loan=rule.loan)
    return SimpleNamespace(viewer=viewer, display=display, rule=rule)


def test_a_3d_cloud_takes_the_canvas_and_the_next_image_result_gives_it_back(storm):
    storm.display._apply_ndisplay(_Result('3D'))
    assert storm.viewer.dims.ndisplay == 3
    storm.display.hide()                       # what showing a non-localization result does
    assert storm.viewer.dims.ndisplay == 2


def test_a_2d_cloud_after_a_3d_one_gives_it_back(storm):
    storm.display._apply_ndisplay(_Result('3D'))
    storm.display._apply_ndisplay(_Result('2D'))
    assert storm.viewer.dims.ndisplay == 2


def test_a_canvas_the_user_turned_to_3d_stays_3d(storm):
    storm.viewer.dims.ndisplay = 3
    storm.display._apply_ndisplay(_Result('3D'))
    storm.display.hide()
    assert storm.viewer.dims.ndisplay == 3


def test_a_canvas_the_user_switched_after_the_cloud_took_it_is_not_taken_back(storm):
    storm.display._apply_ndisplay(_Result('3D'))
    storm.viewer.dims.ndisplay = 2             # the user
    storm.viewer.dims.ndisplay = 3             # and back again, theirs now
    storm.display.hide()
    assert storm.viewer.dims.ndisplay == 3


def test_storm_then_an_image_returns_the_viewer_to_2d_with_the_camera_rule_applied(storm):
    storm.display._apply_ndisplay(_Result('3D'))
    storm.viewer.camera.angles = (10.0, 20.0, 30.0)
    storm.display.hide()
    assert storm.viewer.dims.ndisplay == 2
    storm.viewer.dims.ndisplay = 3
    assert tuple(storm.viewer.camera.angles) == (0.0, 0.0, 0.0)


# -- the polarisation (display layer) path of the viewer -----------------------

class _ViewStub:
    _clearDisplayLayers = ReconstructionView._clearDisplayLayers

    def __init__(self):
        self.napariViewer = ViewerModel()
        self.napariViewer.add_image(np.zeros((4, 4)))
        self.viewer3d = Viewer3D(self.napariViewer)
        self._displayLayers = []
        self._logger = MagicMock()


def test_a_3d_display_layer_result_gives_the_canvas_back_when_it_is_cleared():
    view = _ViewStub()
    view.viewer3d.loan.take()
    view.napariViewer.camera.angles = (10.0, 20.0, 30.0)
    view._clearDisplayLayers(keep3d=True)           # replaced by another 3D result
    assert view.napariViewer.dims.ndisplay == 3
    assert tuple(view.napariViewer.camera.angles) == (10.0, 20.0, 30.0)
    view._clearDisplayLayers()                      # replaced by an image
    assert view.napariViewer.dims.ndisplay == 2


# -- the slice gallery follows ndisplay ----------------------------------------

def test_the_gallery_leaves_in_3d_and_comes_back_in_2d():
    viewer = ViewerModel()
    viewer.add_image(np.random.rand(6, 8, 10))
    gallery = GalleryView(viewer)
    gallery.setTiles(4)
    names = lambda: [layer.name for layer in viewer.layers]    # noqa: E731
    assert GALLERY_LAYER_NAME in names()

    viewer.dims.ndisplay = 3
    assert GALLERY_LAYER_NAME not in names()
    assert gallery.tiles == 4                      # the setting stays
    assert all(layer.visible for layer in viewer.layers)

    viewer.dims.ndisplay = 2
    assert GALLERY_LAYER_NAME in names()


# -- storm must not give back a canvas it did not take -------------------------

def test_a_redraw_of_a_3d_display_layer_result_with_storm_on_keeps_the_rotation(storm):
    """The Poincare sphere took the canvas; each redraw asks storm to hide (it
    is not a localization result). That must not go 3D -> 2D -> 3D."""
    storm.rule.loan.take()                         # the display-layer result's take
    storm.viewer.camera.angles = (10.0, 20.0, 30.0)
    for _ in range(3):
        storm.display.hide()                       # _showWithNapariStorm, non-localization
        storm.display._apply_ndisplay(_Result('2D'))
    assert storm.viewer.dims.ndisplay == 3
    assert tuple(storm.viewer.camera.angles) == (10.0, 20.0, 30.0)
    storm.rule.loan.give_back()                    # the result's own way back still works
    assert storm.viewer.dims.ndisplay == 2


def test_storm_gives_back_only_its_own_take_even_when_a_3d_cloud_follows_another_take(storm):
    storm.rule.loan.take()
    storm.display._apply_ndisplay(_Result('3D'))   # already 3D: not storm's take
    storm.display.hide()
    assert storm.viewer.dims.ndisplay == 3
