"""The live view's 3D camera: defined on entry, kept while in 3D.

Before: every ``sigAdjustFrame`` ran ``reset_view()``, which snapped a rotated
volume back to the default angles at moments the user had not chosen (an ROI
or binning change), and the angles of an earlier 3D visit came back on the next
one. Headless: a napari ``ViewerModel`` (no OpenGL here), the shipping widget
and controller on it.
"""
import numpy as np
import pytest

from ._napari_model_viewer import HeadlessImageWidget, imageControllerRig, stack

pytestmark = pytest.mark.nohardware


@pytest.fixture
def rig(qtbot):
    rig = imageControllerRig()
    yield rig
    rig.widget.close()


def _live3d(rig):
    rig.publish('Camera', stack(planes=4))
    rig.viewer.dims.ndisplay = 3


def test_toggling_2d_3d_2d_keeps_angles_only_inside_3d(rig):
    _live3d(rig)
    rig.viewer.camera.angles = (10.0, 20.0, 30.0)
    rig.viewer.dims.ndisplay = 2
    rig.viewer.dims.ndisplay = 3
    assert tuple(rig.viewer.camera.angles) == (0.0, 0.0, 0.0)
    rig.viewer.camera.angles = (10.0, 20.0, 30.0)
    rig.publish('Camera', stack(planes=4))                 # a new frame in 3D
    assert tuple(rig.viewer.camera.angles) == (10.0, 20.0, 30.0)


def test_a_frame_size_change_in_3d_recentres_but_keeps_the_angles(rig):
    _live3d(rig)
    rig.viewer.camera.angles = (10.0, 20.0, 30.0)
    rig.viewer.camera.zoom = 77.0
    rig.controller.adjustFrame(shape=(4, 64, 64), instantResetView=True)   # sigAdjustFrame
    assert tuple(rig.viewer.camera.angles) == (10.0, 20.0, 30.0)
    assert rig.viewer.camera.zoom != 77.0


def test_the_same_adjustment_in_2d_is_a_plain_reset(rig):
    rig.publish('Camera', stack(planes=4))
    rig.viewer.camera.zoom = 77.0
    rig.controller.adjustFrame(shape=(4, 64, 64), instantResetView=True)
    assert rig.viewer.camera.zoom != 77.0


def test_the_widget_resets_through_the_camera_rule(rig):
    _live3d(rig)
    rig.viewer.camera.angles = (5.0, 6.0, 7.0)
    rig.widget.resetView()
    assert tuple(rig.viewer.camera.angles) == (5.0, 6.0, 7.0)
