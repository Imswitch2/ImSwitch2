"""The frozen overview: the last overview frame stays in the viewer, placed in
the acquisition's world, while the acquisition shows.

The real Simple point scan controller and page on the simulated rig, with the
shipping ImageWidget on a canvas-less napari model (no OpenGL) as the viewer,
so the live layer is the real "Live: APD" layer with its scan geometry filed on
it as ImageController does.
"""
import numpy as np
import pytest

from imswitch.imcontrol.controller.scan_region_mapping import (
    FROZEN_OVERVIEW_LAYER, FROZEN_OVERVIEW_OF_KEY, registration_affine, world_to_scanner,
    scanner_to_world,
)
from imswitch.imcontrol.model.scan_frame import (
    SCAN_GEOMETRY_METADATA_KEY, AxisGeometry, DisplayedScanGeometry, FrameGeometry,
)
from .test_simple_point_scan_controller import Rig
from .test_simple_point_scan_region import _overviewShown
from ._napari_model_viewer import HeadlessImageWidget, layerNames

napari = pytest.importorskip('napari')


@pytest.fixture
def rig(qtbot):
    image = HeadlessImageWidget()
    rig = Rig(viewer=image.napariViewer)
    rig.image = image
    rig.viewer = image.napariViewer
    rig.overview = _overviewShown(rig)
    rig.frame = np.arange(rig.overview.raw_shape[0] * rig.overview.raw_shape[1],
                          dtype=float).reshape(rig.overview.raw_shape)
    yield rig
    rig.close()
    image.close()


def _acquisition(rig):
    """A finer, smaller, offset grid on the same two axes."""
    overview = rig.overview.geometry.axes
    axes = tuple(AxisGeometry(a.device, 0.05, 40, a.first_um + 10.0) for a in overview)
    return DisplayedScanGeometry(FrameGeometry(axes=axes, run=2), rig.overview.display_transform, (40, 40))


def _show(rig, frame, shown):
    scale = (shown.geometry.axes[1].step_um, shown.geometry.axes[0].step_um)
    rig.image.setImage('APD', frame, scale, scanGeometry=shown)


def _overviewRan(rig):
    """The overview runs (live), is stopped, and the page goes to Acquisition."""
    _show(rig, rig.frame, rig.overview)
    rig.widget.setRunning(True)
    rig.widget.setRunning(False)
    rig.scan.setSimpleScanMode('acquisition')


def _frozen(rig):
    return rig.widget.frozenOverview().layer


def test_nothing_is_kept_until_the_acquisition_shows_other_pixels(rig):
    _overviewRan(rig)
    rig.widget._pollFrozen()
    assert FROZEN_OVERVIEW_LAYER not in layerNames(rig.viewer)     # still the overview on screen
    assert rig.widget.frozenOverview().pending

    acquisition = _acquisition(rig)
    _show(rig, np.zeros((40, 40)), acquisition)
    rig.widget._pollFrozen()
    layer = _frozen(rig)
    assert layer is not None and layer.name == FROZEN_OVERVIEW_LAYER
    assert not rig.widget.frozenOverview().pending
    np.testing.assert_array_equal(layer.data, rig.frame)
    assert layer.data is not rig.image.imgLayers['APD'].data       # a copy


def test_the_frozen_layer_lies_where_it_was_scanned(rig):
    _overviewRan(rig)
    acquisition = _acquisition(rig)
    _show(rig, np.zeros((40, 40)), acquisition)
    rig.widget._pollFrozen()
    layer, live = _frozen(rig), rig.image.imgLayers['APD']
    assert layer.metadata[FROZEN_OVERVIEW_OF_KEY] == 'APD'
    assert np.asarray(layer.affine.affine_matrix) == pytest.approx(
        registration_affine(rig.overview, acquisition))
    # an overview pixel's world position is over the scanner position it was scanned at
    for row, col in ((0, 0), (5, 7), (rig.frame.shape[0] - 1, rig.frame.shape[1] - 1)):
        scanned = world_to_scanner(
            (row * rig.overview.geometry.axes[1].step_um, col * rig.overview.geometry.axes[0].step_um),
            rig.overview)
        world = layer.data_to_world((row, col))
        assert world_to_scanner(world, acquisition) == pytest.approx(scanned)
        # ...which is where a live pixel with that scanner position would be
        liveRow, liveCol = (
            c / s for c, s in zip(scanner_to_world(scanned, acquisition), live.scale))
        assert live.data_to_world((liveRow, liveCol)) == pytest.approx(world)


def test_it_sits_under_the_live_layer_and_is_an_ordinary_layer(rig):
    _overviewRan(rig)
    _show(rig, np.zeros((40, 40)), _acquisition(rig))
    rig.widget._pollFrozen()
    names = layerNames(rig.viewer)
    assert names.index(FROZEN_OVERVIEW_LAYER) < names.index('Live: APD')
    layer = _frozen(rig)
    assert names.index(FROZEN_OVERVIEW_LAYER) == 0              # the bottom of the stack
    assert layer.blending == 'translucent_no_depth' and layer.opacity == pytest.approx(0.5)
    assert rig.image.imgLayers['APD'].blending == 'additive'    # the live layer is left as it is
    assert not getattr(layer, 'protected', False)
    layer.visible = False                                  # hide it ...
    rig.viewer.layers.remove(layer)                        # ... or delete it
    rig.widget._pollFrozen()
    assert FROZEN_OVERVIEW_LAYER not in layerNames(rig.viewer)     # and it stays deleted
    assert _frozen(rig) is None


def test_the_view_is_fitted_to_the_map_and_the_acquisition(rig):
    """A point-scan frame does not re-fit the view, so it stayed where the
    overview had been: the map (now partly at negative coordinates) cut off,
    the acquisition in a corner."""
    _overviewRan(rig)
    rig.viewer.reset_view()
    before = tuple(rig.viewer.camera.center)
    _show(rig, np.zeros((40, 40)), _acquisition(rig))
    rig.widget._pollFrozen()
    low, high = np.asarray(rig.viewer.layers.extent.world)[:, -2:]
    assert low.min() < 0                                       # the map lies around the acquisition
    assert tuple(rig.viewer.camera.center)[-2:] == pytest.approx(tuple((low + high) / 2))
    assert tuple(rig.viewer.camera.center) != pytest.approx(before)
    # In 3D the camera is the user's.
    rig.viewer.dims.ndisplay = 3
    rig.viewer.camera.center = (0.0, 1.0, 2.0)
    rig.widget.frozenOverview()._fitView()
    assert tuple(rig.viewer.camera.center) == pytest.approx((0.0, 1.0, 2.0))


def test_it_follows_the_acquisition_when_the_region_changes(rig):
    _overviewRan(rig)
    first = _acquisition(rig)
    _show(rig, np.zeros((40, 40)), first)
    rig.widget._pollFrozen()
    second = DisplayedScanGeometry(
        FrameGeometry(axes=tuple(AxisGeometry(a.device, 0.1, 30, a.first_um - 5.0)
                                 for a in first.geometry.axes), run=3),
        first.display_transform, (30, 30))
    _show(rig, np.zeros((30, 30)), second)
    rig.widget._pollFrozen()
    assert np.asarray(_frozen(rig).affine.affine_matrix) == pytest.approx(
        registration_affine(rig.overview, second))
    assert layerNames(rig.viewer).count(FROZEN_OVERVIEW_LAYER) == 1


def test_the_next_overview_replaces_it(rig):
    _overviewRan(rig)
    _show(rig, np.zeros((40, 40)), _acquisition(rig))
    rig.widget._pollFrozen()
    assert _frozen(rig) is not None
    rig.scan.setSimpleScanMode('overview')
    rig.widget.setRunning(True)                     # the next overview starts
    assert FROZEN_OVERVIEW_LAYER not in layerNames(rig.viewer)
    newer = np.ones_like(rig.frame)
    _show(rig, newer, rig.overview)
    rig.widget.setRunning(False)
    rig.scan.setSimpleScanMode('acquisition')
    _show(rig, np.zeros((40, 40)), _acquisition(rig))
    rig.widget._pollFrozen()
    np.testing.assert_array_equal(_frozen(rig).data, newer)


def test_no_overview_run_means_nothing_to_keep(rig):
    _show(rig, rig.frame, rig.overview)               # a frame on screen, but no overview ran
    rig.scan.setSimpleScanMode('acquisition')
    _show(rig, np.zeros((40, 40)), _acquisition(rig))
    rig.widget._pollFrozen()
    assert FROZEN_OVERVIEW_LAYER not in layerNames(rig.viewer)


def test_it_does_not_change_the_live_layer_or_what_it_carries(rig):
    _overviewRan(rig)
    acquisition = _acquisition(rig)
    acquired = np.full((40, 40), 7.0)
    _show(rig, acquired, acquisition)
    live = rig.image.imgLayers['APD']
    before = (np.array(live.data), live.metadata[SCAN_GEOMETRY_METADATA_KEY], live.name, tuple(live.scale))
    rig.widget._pollFrozen()
    after = (np.array(live.data), live.metadata[SCAN_GEOMETRY_METADATA_KEY], live.name, tuple(live.scale))
    np.testing.assert_array_equal(before[0], after[0])
    assert before[1:] == after[1:]
    assert FROZEN_OVERVIEW_OF_KEY not in live.metadata


def test_scans_over_other_axes_say_why_it_is_not_kept(rig):
    _overviewRan(rig)
    other = DisplayedScanGeometry(
        FrameGeometry(axes=(AxisGeometry('GalvoX', 0.1, 10, 0.0), AxisGeometry('PiezoZ', 0.1, 10, 0.0))),
        rig.overview.display_transform, (10, 10))
    _show(rig, np.zeros((10, 10)), other)
    rig.widget.showMessage('')
    rig.widget._pollFrozen()
    assert FROZEN_OVERVIEW_LAYER not in layerNames(rig.viewer)
    assert 'other axes' in rig.widget.messageLabel.text()


def _liveAffine(angle_deg, shift):
    a = np.deg2rad(angle_deg)
    return np.array([[np.cos(a), -np.sin(a), shift[0]], [np.sin(a), np.cos(a), shift[1]], [0.0, 0.0, 1.0]])


def _assertOverviewOverLive(rig, acquisition):
    """An overview pixel lies over the live pixel with the same scanner position."""
    layer, live = _frozen(rig), rig.image.imgLayers['APD']
    for row, col in ((0, 0), (5, 7), (rig.frame.shape[0] - 1, rig.frame.shape[1] - 1)):
        scanned = world_to_scanner(
            (row * rig.overview.geometry.axes[1].step_um, col * rig.overview.geometry.axes[0].step_um),
            rig.overview)
        liveRow, liveCol = (
            c / s for c, s in zip(scanner_to_world(scanned, acquisition), live.scale))
        assert layer.data_to_world((row, col)) == pytest.approx(live.data_to_world((liveRow, liveCol)))


def test_the_frozen_layer_follows_a_registration_set_on_the_live_layer(rig):
    _overviewRan(rig)
    acquisition = _acquisition(rig)
    _show(rig, np.zeros((40, 40)), acquisition)
    live = rig.image.imgLayers['APD']
    live.affine = _liveAffine(20.0, (3.0, -2.0))               # as ImageWidget._applyLiveSourceRegistration
    rig.widget._pollFrozen()
    layer = _frozen(rig)
    assert np.asarray(live.affine.affine_matrix) != pytest.approx(np.eye(3))
    assert np.asarray(layer.affine.affine_matrix) == pytest.approx(
        np.asarray(live.affine.affine_matrix) @ registration_affine(rig.overview, acquisition))
    _assertOverviewOverLive(rig, acquisition)


def test_the_frozen_layer_is_registered_again_when_the_live_affine_changes(rig):
    _overviewRan(rig)
    acquisition = _acquisition(rig)
    _show(rig, np.zeros((40, 40)), acquisition)
    rig.widget._pollFrozen()
    _assertOverviewOverLive(rig, acquisition)                  # identity first
    live = rig.image.imgLayers['APD']
    live.affine = _liveAffine(-35.0, (1.5, 4.0))
    rig.widget._pollFrozen()
    _assertOverviewOverLive(rig, acquisition)
    live.affine = np.eye(3)                                    # registration cleared
    rig.widget._pollFrozen()
    assert np.asarray(_frozen(rig).affine.affine_matrix) == pytest.approx(
        registration_affine(rig.overview, acquisition))
    _assertOverviewOverLive(rig, acquisition)


def test_an_xyz_acquisition_keeps_the_overview_over_its_xy_plane(rig):
    _overviewRan(rig)
    overview = rig.overview.geometry.axes
    axes = tuple(AxisGeometry(a.device, 0.05, 40, a.first_um + 10.0) for a in overview)
    stack = DisplayedScanGeometry(
        FrameGeometry(axes=axes + (AxisGeometry('PiezoZ', 0.2, 6, 0.0),), run=3),
        rig.overview.display_transform, (6, 40, 40))
    rig.widget.showMessage('')
    _show(rig, np.zeros((40, 40)), stack)
    rig.widget._pollFrozen()
    layer = _frozen(rig)
    assert layer is not None and layer.name == FROZEN_OVERVIEW_LAYER
    assert 'other axes' not in rig.widget.messageLabel.text()
    assert np.asarray(layer.affine.affine_matrix) == pytest.approx(
        registration_affine(rig.overview, stack))


def test_without_a_viewer_nothing_happens(qtbot):
    rig = Rig()
    try:
        assert rig.widget.frozenOverview() is None
        rig.widget.setRunning(True)
        rig.widget.setRunning(False)
        rig.widget._pollFrozen()
    finally:
        rig.close()
