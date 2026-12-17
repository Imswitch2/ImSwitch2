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


# -- the 3D presets in the live view ---------------------------------------------

from imswitch.imcommon.view.guitools.napari_3d_controls import Napari3DControls  # noqa: E402
from imswitch.imcommon.view.guitools.napari_camera import Preset3D  # noqa: E402
from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode  # noqa: E402


def test_the_default_rendering_is_attenuated_mip_in_3d_and_untouched_in_2d(rig):
    rig.publish('Camera', stack(planes=4))
    layer = rig.widget.imgLayers['Camera']
    assert layer.rendering == 'mip'                         # 2D: napari's own
    rig.viewer.dims.ndisplay = 3
    assert rig.widget.imgLayers['Camera'].rendering == 'attenuated_mip'


def test_a_preset_chosen_in_2d_waits_for_3d(rig):
    rig.publish('Camera', stack(planes=4))
    rig.widget.setViewPreset(Preset3D(rendering='iso', perspective=True))
    assert rig.widget.imgLayers['Camera'].rendering == 'mip'
    assert rig.viewer.camera.perspective == 0.0
    rig.viewer.dims.ndisplay = 3
    assert rig.widget.imgLayers['Camera'].rendering == 'iso'
    assert rig.viewer.camera.perspective == 45.0


def test_the_control_and_the_viewer_follow_each_other(qtbot, rig):
    controls = Napari3DControls(rig.viewer)
    qtbot.addWidget(controls)
    controls.bind(rig.widget.viewer3d)
    controls.renderingCombo.setCurrentIndex(controls.renderingCombo.findData('mip'))
    controls.axesBox.setChecked(True)
    assert rig.widget.getViewPreset() == Preset3D(rendering='mip', axes=True)
    rig.widget.setViewPreset(Preset3D(rendering='average', slice_plane=True))
    assert controls.renderingCombo.currentData() == 'average'
    assert controls.planeBox.isChecked() and not controls.axesBox.isChecked()


def test_the_preset_is_saved_with_the_viewer_state_only_when_it_is_not_the_default(rig):
    assert 'view3d' not in rig.controller.getComponentState()
    rig.widget.setViewPreset(Preset3D(rendering='translucent', axes=True))
    state = rig.controller.getComponentState()
    assert state['view3d']['rendering'] == 'translucent'
    import json
    json.dumps(state)                                         # a saveable state

    rig.widget.setViewPreset(Preset3D())
    rig.controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    assert rig.widget.getViewPreset() == Preset3D(rendering='translucent', axes=True)
    # a state saved with the default has no key: it restores the default
    rig.controller.applyComponentState(
        {'layers': {}, 'liveLayers': {}}, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    assert rig.widget.getViewPreset() == Preset3D()
    assert any('translucent' in line for line in rig.controller.describeComponentState(state))


# -- axis labels and the z step ---------------------------------------------------

def test_a_live_stack_names_its_axes_and_z_is_found_in_3d(rig):
    rig.controller.update('Camera', stack(planes=4), True, [0.5, 0.1, 0.1], True)
    assert tuple(rig.viewer.dims.axis_labels) == ('z', 'y', 'x')
    assert tuple(rig.widget.imgLayers['Camera'].scale) == (0.5, 0.1, 0.1)
    rig.viewer.dims.ndisplay = 3
    assert tuple(rig.viewer.dims.order) == (0, 1, 2)


def test_a_z_step_that_is_not_known_stays_one_and_the_label_says_pixels(rig):
    rig.controller.update('Camera', stack(planes=4), True, [0.1, 0.1], True)    # no z step given
    assert tuple(rig.viewer.dims.axis_labels) == ('z (px)', 'y', 'x')
    assert tuple(rig.widget.imgLayers['Camera'].scale) == (1.0, 0.1, 0.1)
    rig.viewer.dims.ndisplay = 3
    assert tuple(rig.viewer.dims.order) == (0, 1, 2)              # "z (px)" is still z


def test_only_the_current_detector_names_the_axes(rig):
    rig.controller.update('APDred', stack(planes=4), True, [0.5, 0.1, 0.1], False)
    assert tuple(rig.viewer.dims.axis_labels) != ('z', 'y', 'x')
    rig.controller.update('Camera', stack(planes=4), True, [0.5, 0.1, 0.1], True)
    assert tuple(rig.viewer.dims.axis_labels) == ('z', 'y', 'x')


def test_a_plain_frame_in_3d_is_padded_and_keeps_natural_order(rig):
    rig.controller.update('Camera', np.ones((32, 32), np.uint16), True, [0.1, 0.1], True)
    assert tuple(rig.viewer.dims.axis_labels) == ('y', 'x')
    rig.viewer.dims.ndisplay = 3
    assert rig.widget.imgLayers['Camera'].ndim == 3
    assert tuple(rig.viewer.dims.order) == (0, 1, 2)


# -- the Transform Calibration panel follows a rebuilt result layer ------------

def _panel_on(widget, tmp_path):
    from types import SimpleNamespace
    from imswitch.imcommon.algorithms.transforms import AffineTransform, SpatialTransform
    from imswitch.imcontrol.controller.controllers.TransformCalibrationController import (
        TransformCalibrationController)
    from imswitch.imcontrol.view.widgets.TransformCalibrationWidget import TransformCalibrationWidget

    panel = TransformCalibrationWidget()
    setupInfo = SimpleNamespace(to_dict=lambda: {}, positioners={}, detectors={}, calibrations=None)
    controller = TransformCalibrationController(
        setupInfo, SimpleNamespace(), SimpleNamespace(), widget=panel, factory=None,
        moduleCommChannel=None, imageWidget=widget, calibrationsFolder=tmp_path / 'cal')
    transform = SpatialTransform(
        model=AffineTransform.translation([2.0, 5.0]), source_frame='cam', target_frame='scan')
    return panel, controller, transform


def test_the_calibration_panel_still_owns_a_result_layer_rebuilt_for_3d(widget, tmp_path, qtbot):
    widget.setResultLayers('job', [
        (np.arange(24, dtype=np.float32).reshape(4, 6), {'name': 'res'}, 'image')])
    panel, controller, transform = _panel_on(widget, tmp_path)
    qtbot.addWidget(panel)
    panel.setTransform(transform)
    target = {'kind': 'layer', 'name': 'res'}
    panel.setApplyTargets(
        [(l, t) for l, t in widget.getTransformRegistrationTargets() if t['name'] == 'res'])
    panel.setApplyChecked(True)
    controller.setApplyEnabled(True)
    old = widget.resultLayers['job']['res']
    applied = np.array(old.affine.affine_matrix)
    assert not np.allclose(applied, np.eye(3))
    assert controller._appliedTarget['layer_id'] == id(old)

    widget.napariViewer.dims.ndisplay = 3                       # the layer is rebuilt
    padded = widget.resultLayers['job']['res']
    assert padded is not old
    assert controller._appliedTarget['layer_id'] == id(padded)
    assert panel.applyCheck.isChecked()                         # still shown as applied
    assert panel.selectedApplyTarget()['layer_id'] == id(padded)

    widget.napariViewer.dims.ndisplay = 2                       # and rebuilt again
    flat = widget.resultLayers['job']['res']
    assert controller._appliedTarget['layer_id'] == id(flat)
    assert panel.applyCheck.isChecked()
    assert np.allclose(flat.affine.affine_matrix, applied)

    widget.napariViewer.dims.ndisplay = 3
    controller._clearAppliedTarget()                            # Clear, in 3D
    assert np.allclose(widget.resultLayers['job']['res'].affine.affine_matrix, np.eye(4))
    assert not getattr(widget, "hasTransformRegistration", lambda t: False)(
        {'kind': 'layer', 'name': 'res'})


def test_clear_after_returning_to_2d_removes_the_affine(widget, tmp_path, qtbot):
    widget.setResultLayers('job', [
        (np.ones((4, 6), np.float32), {'name': 'res'}, 'image')])
    panel, controller, transform = _panel_on(widget, tmp_path)
    qtbot.addWidget(panel)
    panel.setTransform(transform)
    panel.setApplyTargets(
        [(l, t) for l, t in widget.getTransformRegistrationTargets() if t['name'] == 'res'])
    panel.setApplyChecked(True)
    controller.setApplyEnabled(True)
    widget.napariViewer.dims.ndisplay = 3
    widget.napariViewer.dims.ndisplay = 2
    controller._clearAppliedTarget()
    assert np.allclose(widget.resultLayers['job']['res'].affine.affine_matrix, np.eye(3))
