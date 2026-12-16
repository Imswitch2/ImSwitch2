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


def test_the_first_frame_of_a_detector_is_shown_with_its_own_levels(rig):
    """The layer is created by the first frame, after the point where a new
    run's levels are set: without setting them again the first live view of a
    session stayed at napari's 0 to 1 and showed every pixel saturated."""
    rig.controller.update('Camera', np.full((32, 32), 900, np.uint16), False,
                          [0.1, 0.1], False)             # init False: a run's first frame
    low, high = rig.widget.getImageDisplayLevels('Camera')
    assert (low, high) == (0, 902)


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


