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


# -- no permutation leaks into 3D ---------------------------------------------

def _displayed_extents(viewer):
    """The size of the volume along each displayed axis, in drawing order."""
    extent = np.asarray(viewer.layers.extent.world)
    span = extent[1] - extent[0]
    return tuple(int(round(span[axis])) + 1 for axis in viewer.dims.displayed)


class _ModeStub(_ViewStub):
    getDimensionOrder = ReconstructionView.getDimensionOrder
    setDimensionOrder = ReconstructionView.setDimensionOrder

    def show(self, data, labels):
        """What setImage does to the viewer: data, labels, then the 3D refresh."""
        layer = self.imgLayer
        layer.data = data
        self.napariViewer.dims.axis_labels = tuple(labels)
        self.viewer3d.refresh()


# z=4, y=10, x=20: every axis has its own length
VOLUME = np.zeros((4, 10, 20), np.float32)
BOTTOM = VOLUME.transpose(1, 0, 2)      # (y, z, x): ImProcess's Bottom view
LEFT = VOLUME.transpose(2, 0, 1)        # (x, z, y): its Left view


@pytest.mark.parametrize('data,labels', [
    (VOLUME, 'zyx'), (BOTTOM, 'yzx'), (LEFT, 'xzy'), (VOLUME.transpose(1, 2, 0), 'yxz'),
])
def test_a_transposed_stack_is_drawn_as_z_y_x_in_3d(data, labels):
    view = _ModeStub(shape=data.shape)
    view.show(data, labels)
    assert view.napariViewer.dims.displayed == (1, 2)                 # 2D: the last two, as they are
    view.napariViewer.dims.ndisplay = 3
    assert _displayed_extents(view.napariViewer) == (4, 10, 20)       # z, y, x
    view.napariViewer.dims.ndisplay = 2


def test_the_2d_order_comes_back_on_leaving_3d():
    view = _ModeStub(shape=BOTTOM.shape)
    view.show(BOTTOM, 'yzx')
    view.napariViewer.dims.order = (0, 2, 1)       # the user rolled the axes in 2D
    view.napariViewer.dims.ndisplay = 3
    assert tuple(view.napariViewer.dims.order) == (1, 0, 2)
    assert view.getDimensionOrder() == (0, 2, 1)   # what a per-result memory records
    view.napariViewer.dims.ndisplay = 2
    assert tuple(view.napariViewer.dims.order) == (0, 2, 1)


def test_the_per_result_order_restore_is_for_2d_only():
    view = _ModeStub(shape=BOTTOM.shape)
    view.show(BOTTOM, 'yzx')
    view.napariViewer.dims.ndisplay = 3
    view.setDimensionOrder((2, 1, 0))              # a result's remembered 2D order
    assert _displayed_extents(view.napariViewer) == (4, 10, 20)
    assert view.getDimensionOrder() == (2, 1, 0)
    view.napariViewer.dims.ndisplay = 2
    assert tuple(view.napariViewer.dims.order) == (2, 1, 0)


def test_a_result_of_another_rank_in_3d_falls_back_to_the_natural_2d_order():
    view = _ModeStub(shape=VOLUME.shape)
    view.show(VOLUME, 'zyx')
    view.napariViewer.dims.order = (0, 2, 1)
    view.napariViewer.dims.ndisplay = 3
    view.show(np.zeros((3, 4, 10, 20), np.float32), 'tzyx')
    assert view.getDimensionOrder() == (0, 1, 2, 3)
    assert _displayed_extents(view.napariViewer) == (4, 10, 20)


def test_each_view_mode_points_the_camera_instead_of_turning_the_data():
    view = _ModeStub(shape=VOLUME.shape)
    camera = view.napariViewer.camera
    view.show(VOLUME, 'zyx')
    view.napariViewer.dims.ndisplay = 3
    assert tuple(camera.view_direction) == pytest.approx((-1, 0, 0), abs=1e-6)   # Standard: along z
    view.show(BOTTOM, 'yzx')
    assert tuple(camera.view_direction) == pytest.approx((0, 1, 0), abs=1e-6)    # Bottom: along y
    view.show(LEFT, 'xzy')
    assert tuple(camera.view_direction) == pytest.approx((0, 0, -1), abs=1e-6)   # Left: along x
    assert _displayed_extents(view.napariViewer) == (4, 10, 20)


def test_a_new_result_in_the_same_mode_keeps_the_users_rotation():
    view = _ModeStub(shape=BOTTOM.shape)
    view.show(BOTTOM, 'yzx')
    view.napariViewer.dims.ndisplay = 3
    view.napariViewer.camera.angles = (10.0, 20.0, 30.0)
    view.show(BOTTOM.copy(), 'yzx')
    assert tuple(view.napariViewer.camera.angles) == (10.0, 20.0, 30.0)


def test_unlabelled_axes_keep_their_natural_order_in_3d():
    view = _ModeStub(shape=VOLUME.shape)
    view.show(VOLUME, ['-3', '-2', '-1'])
    view.napariViewer.dims.ndisplay = 3
    assert tuple(view.napariViewer.dims.order) == (0, 1, 2)
    assert tuple(view.napariViewer.camera.angles) == (0.0, 0.0, 0.0)


# -- the 3D presets in the viewer ---------------------------------------------------

def test_a_volume_is_rendered_as_attenuated_mip_in_3d_and_mip_stays_one_choice_away():
    from imswitch.imcommon.view.guitools.napari_camera import Preset3D
    view = _ModeStub(shape=VOLUME.shape)
    view.show(VOLUME, 'zyx')
    assert view.imgLayer.rendering == 'mip'                  # 2D: not touched
    view.napariViewer.dims.ndisplay = 3
    assert view.imgLayer.rendering == 'attenuated_mip'
    view.viewer3d.set_preset(Preset3D(rendering='mip'))
    assert view.imgLayer.rendering == 'mip'
    view.show(VOLUME.copy(), 'zyx')                          # a new result keeps the choice
    assert view.imgLayer.rendering == 'mip'
