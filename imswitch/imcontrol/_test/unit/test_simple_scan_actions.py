"""The right-click scan actions against the real Simple point scan controller
on the simulated rig (the stand-ins of test_viewer_actions_imcontrol.py check
the menu's refusals; here the numbers the panel ends up with are checked)."""
from types import SimpleNamespace

import numpy as np
import pytest
from qtpy import QtTest

from imswitch.imcommon.model.viewer_actions import (
    RECT, POINT, GestureContext, ViewerActionConfig, ViewerActionRegistry,
)
from imswitch.imcontrol.controller.scan_region_mapping import (
    extents_to_rectangle, rectangle_to_extents,
)
from imswitch.imcontrol.controller.viewer_actions_imcontrol import ImControlViewerActions
from .test_simple_point_scan_controller import Rig
from .test_simple_point_scan_region import _overviewShown

napari = pytest.importorskip('napari')


class _Live:
    def __init__(self, overview):
        self.data = np.zeros((overview.pixels, overview.pixels))
        self.scale = (overview.step_um, overview.step_um)
        self.translate = (0.0, 0.0)


@pytest.fixture
def rig(qtbot):
    from napari.components import ViewerModel
    rig = Rig(viewer=ViewerModel())
    overview = rig.scan._simple()['overview']
    rig.shown = _overviewShown(rig)
    rig.channel.sigScanGeometryShown.emit('APD', rig.shown)
    rig.live = _Live(overview)
    image = SimpleNamespace(
        detectorOfLayer=lambda layer: 'APD' if layer is rig.live else None,
        detachGestures=lambda: None, napariViewer=SimpleNamespace(status=''),
        viewerActions=ViewerActionRegistry(configLoader=ViewerActionConfig))
    rig.registry = image.viewerActions
    rig.messages = []
    rig.actions = ImControlViewerActions(
        image, rig.main.controllers, {}, rig.master, rig.setup, confirm=rig.messages.append)
    yield rig
    rig.actions.close()
    rig.close()


def _rect(rig, extents):
    """A RECT gesture over these scanner extents, in the live layer's world."""
    corners = extents_to_rectangle(extents, rig.shown)
    (r0, c0), (r1, c1) = corners[0], corners[2]
    return GestureContext(gesture=RECT, points=[(r0, c0), (r1, c1)], layer=rig.live)


def _run(rig, actionId, context):
    return rig.registry.run(rig.registry._actions[actionId], context)


def test_zoom_keeps_the_pixel_count_on_the_real_panel(rig):
    plan = rig.scan._simple()['acquisition']
    longest = max(plan.regions.values(), key=lambda r: r.length_um)
    pixels = longest.pixels
    context = _rect(rig, {'X': (-6.0, -2.0), 'Y': (-1.0, 1.0)})
    assert _run(rig, 'scan.zoomToRect', context)
    plan = rig.scan._simple()['acquisition']
    assert rig.scan._simple()['mode'] == 'acquisition'
    assert plan.regions['X'].center_um == pytest.approx(-4.0, abs=0.002)
    assert plan.regions['X'].length_um == pytest.approx(4.0, abs=plan.regions['X'].step_um)
    assert plan.regions['X'].pixels == pixels
    assert plan.regions['Y'].step_um == plan.regions['X'].step_um
    assert plan.regions['Y'].length_um == pytest.approx(2.0, abs=plan.regions['Y'].step_um)


def test_centre_here_moves_the_region_without_changing_its_size(rig):
    before = rig.scan._simple()['acquisition']
    point = GestureContext(gesture=POINT, points=[(15.0, 25.0)], layer=rig.live)
    assert _run(rig, 'scan.centreHere', point)
    after = rig.scan._simple()['acquisition']
    for device in before.dims:
        assert after.regions[device].length_um == pytest.approx(before.regions[device].length_um, abs=1e-6)
        assert after.regions[device].step_um == before.regions[device].step_um
    assert after.regions['X'].center_um == pytest.approx(rig.shown.geometry.axes[0].first_um + 25.0, abs=0.002)
    assert after.regions['Y'].center_um == pytest.approx(rig.shown.geometry.axes[1].first_um + 15.0, abs=0.002)


def test_acquire_starts_a_real_scan_of_the_rectangle_and_is_greyed_meanwhile(rig):
    context = _rect(rig, {'X': (-6.0, -2.0), 'Y': (-1.0, 1.0)})
    ok = {a.actionId: (o, r) for a, o, r in rig.registry.actionsFor(context)}['scan.acquireRect']
    assert ok == (True, '')
    assert _run(rig, 'scan.acquireRect', context)
    assert rig.scan._simple()['mode'] == 'acquisition'
    QtTest.QTest.qWait(200)
    assert rig.count('sigScanStarting') == 1
    offered = {a.actionId: (o, r) for a, o, r in rig.registry.actionsFor(context)}
    if rig.scan._isBusy():
        assert offered['scan.acquireRect'] == (False, 'stop the running scan first')
    assert rig.waitForEnd()
