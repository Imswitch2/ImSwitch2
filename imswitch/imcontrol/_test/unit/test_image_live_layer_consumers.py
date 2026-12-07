"""Everything that finds a live layer by its detector copes with the layer not
existing yet, and picks it up when it appears.

A detector now has a ``Live:`` layer only once it has delivered a frame; before
that, each consumer below meets a missing layer.
"""
import numpy as np
import pytest

from imswitch.imcontrol._test.unit._napari_model_viewer import imageControllerRig

pytestmark = pytest.mark.nohardware


@pytest.fixture
def rig(qapp):
    rig = imageControllerRig()
    yield rig
    rig.widget.close()


def _frame(rig, name='Camera'):
    rig.publish(name, np.full((32, 32), 9, np.uint16), None, (0.1, 0.1))


def test_get_image_levels_and_geometry_without_a_layer(rig):
    widget = rig.widget
    assert widget.getImage('Camera') is None
    assert widget.getImageDisplayLevels('Camera') is None
    widget.setImageDisplayLevels('Camera', 0, 5)                 # nothing to set: no error
    assert widget.getScanGeometry('Camera') is None
    rig.controller.autoLevels()                                   # skips the missing ones
    _frame(rig)
    assert widget.getImage('Camera').max() == 9


def test_saved_visibility_for_a_missing_layer_is_applied_when_it_appears(rig):
    warnings = rig.widget.applyLayerVisibilityState(
        {'liveLayers': {'Camera': False}, 'layers': {'Live: APDred': False}})
    assert warnings == []
    state = rig.widget.getLayerVisibilityState()
    assert state['liveLayers'] == {'Camera': False, 'APDred': False}   # kept, not forgotten
    _frame(rig, 'Camera')
    _frame(rig, 'APDred')
    assert rig.widget.imgLayers['Camera'].visible is False
    assert rig.widget.imgLayers['APDred'].visible is False


def test_set_visible_layers_reaches_a_detector_without_a_layer(rig):
    """EtSnouty and SetupStatus show one detector: the others stay hidden
    when their layers appear later."""
    _frame(rig, 'Camera')
    rig.controller.setVisibleLayers(('APDred',))
    assert rig.widget.imgLayers['Camera'].visible is False
    _frame(rig, 'APDred')
    _frame(rig, 'APDgreen')
    assert rig.widget.imgLayers['APDred'].visible is True
    assert rig.widget.imgLayers['APDgreen'].visible is False


def test_transform_registration_offers_and_keeps_a_detector_without_a_layer(rig):
    widget = rig.widget
    labels = [label for label, _ in widget.getTransformRegistrationTargets()]
    assert 'Live source: APDred' in labels
    matrix = np.array([[1.0, 0.0, 2.0], [0.0, 1.0, 3.0], [0.0, 0.0, 1.0]])
    widget.setLiveSourceRegistration('APDred', matrix)
    _frame(rig, 'APDred')
    affine = np.asarray(widget.imgLayers['APDred'].affine.affine_matrix)
    assert affine[0, 2] != 0 or affine[1, 2] != 0                # applied at creation


def test_the_live_layer_snapshot_says_there_is_no_image_yet(rig):
    with pytest.raises(KeyError, match='no live image yet'):
        rig.widget.getLiveLayerSnapshot('Camera')
    _frame(rig)
    image, _scale = rig.widget.getLiveLayerSnapshot('Camera')
    assert image.max() == 9


def test_the_roi_overlay_places_itself_once_the_live_layer_exists(rig):
    from imswitch.imcontrol.view.widgets._roi_overlay import RoiOverlay
    overlay = RoiOverlay(rig.viewer)
    overlay._liveName = 'Camera'
    assert overlay._placement() == {}
    _frame(rig)
    assert overlay._placement()['scale'] == pytest.approx((0.1, 0.1))


def test_the_line_profile_reports_a_remembered_layer_that_is_absent(rig):
    from imswitch.imcommon.view.guitools.ProfileWidget import ProfileWidget
    profile = ProfileWidget(rig.viewer)
    profile.refreshLayerChoices()
    _frame(rig)
    profile.refreshLayerChoices()
    names = [profile.layerCombo.itemText(i) for i in range(profile.layerCombo.count())]
    assert any('Live: Camera' in name for name in names)
    profile.close()


def test_sum_axes_and_follow_need_no_layer(rig):
    rig.widget.setSummableAxes('APDred', [], None)
    rig.widget.followLivePlane('APDred', (2,))
    rig.controller._onSumAxesChanged(('z',))


def test_lock_without_any_layer_locks_nothing(rig):
    assert rig.controller.lockImage() == []
    assert rig.controller.lockImage('Camera') == []
