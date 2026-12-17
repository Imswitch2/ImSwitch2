"""The ImProcess viewer in 3D: camera rule, axis order, view modes.

``ReconstructionView`` cannot be built here (no OpenGL), so the shipping
methods run bound to a stub holding a napari ``ViewerModel``, the same way
``test_live_view_rendering.py`` does it.
"""
from unittest.mock import MagicMock

import numpy as np
import pytest
from napari.components import ViewerModel

from imswitch.imcommon.view.guitools.napari_camera import Viewer3D
from imswitch.improcess.view.ReconstructionView import ReconstructionView

pytestmark = pytest.mark.nohardware


class _ViewStub:
    resetView = ReconstructionView.resetView
    getCameraState = ReconstructionView.getCameraState
    setCameraState = ReconstructionView.setCameraState

    def __init__(self, shape=(6, 20, 30)):
        self.napariViewer = ViewerModel()
        self.imgLayer = self.napariViewer.add_image(np.random.rand(*shape))
        self.viewer3d = Viewer3D(self.napariViewer)
        self._logger = MagicMock()


@pytest.fixture
def view():
    return _ViewStub()


def test_the_viewer_resets_in_3d_without_turning_the_volume(view):
    view.napariViewer.dims.ndisplay = 3
    view.napariViewer.camera.angles = (10.0, 20.0, 30.0)
    view.napariViewer.camera.zoom = 50.0
    view.resetView()
    assert tuple(view.napariViewer.camera.angles) == (10.0, 20.0, 30.0)
    assert view.napariViewer.camera.zoom != 50.0


def test_a_2d_camera_state_is_neither_taken_nor_put_back_in_3d(view):
    view.napariViewer.dims.ndisplay = 3
    view.napariViewer.camera.angles = (10.0, 20.0, 30.0)
    assert view.getCameraState() is None
    view.setCameraState({'center': (0.0, 1.0, 1.0), 'zoom': 9.0})   # a stored 2D camera
    assert tuple(view.napariViewer.camera.angles) == (10.0, 20.0, 30.0)
    assert view.napariViewer.camera.zoom != 9.0


def test_entering_3d_in_the_viewer_gives_the_defined_camera(view):
    view.napariViewer.dims.ndisplay = 3
    view.napariViewer.camera.angles = (10.0, 20.0, 30.0)
    view.napariViewer.dims.ndisplay = 2
    view.napariViewer.dims.ndisplay = 3
    assert tuple(view.napariViewer.camera.angles) == (0.0, 0.0, 0.0)
