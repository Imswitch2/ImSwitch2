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


# -- padded result layers keep their transform ---------------------------------

from imswitch.imcommon.algorithms.transforms.conventions import (  # noqa: E402
    embed_affine_leading_axes,
)
from ._napari_model_viewer import layerNames  # noqa: E402,F401

REGISTRATION = np.array([[0.0, -1.0, 12.0], [1.0, 0.0, -3.0], [0.0, 0.0, 1.0]])


@pytest.fixture
def widget(qapp):
    widget = HeadlessImageWidget()
    yield widget
    widget.close()


def _registered_result(widget):
    plane = np.arange(24, dtype=np.float32).reshape(4, 6)
    widget.setResultLayers('job', [
        (plane, {'name': 'res', 'scale': (0.5, 0.25), 'translate': (5.0, 7.0)}, 'image')])
    widget.setLayerRegistration('res', REGISTRATION)
    return widget.resultLayers['job']['res']


def test_a_padded_registered_layer_keeps_its_affine_and_translate_in_3d(widget):
    layer = _registered_result(widget)
    flat = layer.affine.affine_matrix.copy()
    assert not np.allclose(flat, np.eye(3))                       # a real registration

    widget.napariViewer.dims.ndisplay = 3

    padded = widget.resultLayers['job']['res']
    assert padded is not layer and padded.ndim == 3
    assert np.allclose(padded.affine.affine_matrix, embed_affine_leading_axes(flat))
    assert tuple(padded.translate) == (0.0, 5.0, 7.0)
    assert tuple(padded.scale)[1:] == (0.5, 0.25)


def test_the_padding_comes_off_on_return_to_2d_and_the_transform_is_intact(widget):
    layer = _registered_result(widget)
    flat = layer.affine.affine_matrix.copy()
    data = np.asarray(layer.data).copy()
    widget.napariViewer.dims.ndisplay = 3
    widget.napariViewer.dims.ndisplay = 2

    back = widget.resultLayers['job']['res']
    assert back.ndim == 2 and back.data.shape == (4, 6)
    assert np.array_equal(np.asarray(back.data), data)
    assert np.allclose(back.affine.affine_matrix, flat)
    assert tuple(back.translate) == (5.0, 7.0)
    assert tuple(back.scale) == (0.5, 0.25)
    # the registration can still be taken off: the baseline followed the layer
    widget.clearLayerRegistration('res')
    assert np.allclose(widget.resultLayers['job']['res'].affine.affine_matrix, np.eye(3))


def test_a_2d_result_arriving_in_3d_is_padded_and_leaves_with_the_padding(widget):
    widget.napariViewer.dims.ndisplay = 3
    plane = np.ones((4, 6), np.float32)
    widget.setResultLayers('job', [(plane, {'name': 'res', 'scale': (0.5, 0.25)}, 'image')])
    assert widget.resultLayers['job']['res'].ndim == 3
    widget.setResultLayers('job', [(plane * 2, {'name': 'res', 'scale': (0.5, 0.25)}, 'image')])
    assert widget.resultLayers['job']['res'].ndim == 3            # updated in place
    widget.napariViewer.dims.ndisplay = 2
    assert widget.resultLayers['job']['res'].ndim == 2


def test_a_real_stack_is_not_cut_down_on_return_to_2d(widget):
    _registered_result(widget)
    widget.napariViewer.dims.ndisplay = 3
    stack3d = np.ones((3, 4, 6), np.float32)
    widget.setResultLayers('job', [(stack3d, {'name': 'res', 'scale': (1.0, 0.5, 0.25)}, 'image')])
    widget.napariViewer.dims.ndisplay = 2
    assert widget.resultLayers['job']['res'].data.shape == (3, 4, 6)
