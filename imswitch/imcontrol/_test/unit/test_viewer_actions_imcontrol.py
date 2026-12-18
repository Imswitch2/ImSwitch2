"""Right-click actions of the live view: the geometry (pixels vs micrometres,
(row, col) vs (x, y), flipped and rotated displays), the refusals, and the
disabled-with-reason cases. Pinned frame: a camera delivering 40 rows x 60
columns (raw), 0.5 um per pixel in y and 0.25 um in x."""
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcommon.model.viewer_actions import (
    LINE, POINT, RECT, GestureContext, ViewerActionConfig, ViewerActionRegistry,
)
from imswitch.imcontrol.controller.display_transform import (
    DisplayTransform, raw_to_display_point,
)
from imswitch.imcontrol.controller.viewer_actions_imcontrol import (
    ActionRefused, ImControlViewerActions, StageCalibration, cameraRoiFromDisplayRect,
    checkStageMove, clickToStageOffset, imageOffsetToStage, lineMeasurement, positionerLimits,
)

RAW = (40, 60)
SIZE = (0.5, 0.25)  # (y, x) um per raw pixel


def cal(orientation=(False, False, False), transform=DisplayTransform()):
    return StageCalibration('Stage', ('X', 'Y'), SIZE, orientation, RAW, transform)


def test_centre_of_the_frame_is_no_move():
    assert clickToStageOffset((19.5, 29.5), cal()) == pytest.approx((0, 0))


def test_a_pixel_right_of_centre_moves_x_by_columns_times_x_size():
    # row 19.5 (centre), col 29.5 + 8 px: 8 * 0.25 um along X, nothing in Y
    assert clickToStageOffset((19.5, 37.5), cal()) == pytest.approx((2.0, 0.0))
    # 8 rows below the centre: 8 * 0.5 um along Y (rows use the y size)
    assert clickToStageOffset((27.5, 29.5), cal()) == pytest.approx((0.0, 4.0))


def test_tiling_orientation_flips_and_swap():
    assert clickToStageOffset((27.5, 37.5), cal((True, False, False))) == pytest.approx((-2.0, 4.0))
    assert clickToStageOffset((27.5, 37.5), cal((False, True, False))) == pytest.approx((2.0, -4.0))
    # swap: image x -> stage axis 1
    assert clickToStageOffset((27.5, 37.5), cal((False, False, True))) == pytest.approx((4.0, 2.0))
    assert imageOffsetToStage(1, 2, (True, True, True)) == (-2, -1)


@pytest.mark.parametrize('transform', [
    DisplayTransform(), DisplayTransform(flip_x=True), DisplayTransform(flip_y=True),
    DisplayTransform(rotation=90), DisplayTransform(rotation=180),
    DisplayTransform(rotation=270, flip_x=True)])
def test_display_transform_does_not_change_which_sample_point_is_meant(transform):
    """Click where a given raw pixel is displayed: the offset is that of the raw pixel."""
    rawPixel = (30.0, 10.0)
    shown = raw_to_display_point(rawPixel[0], rawPixel[1], RAW, transform)
    expected = clickToStageOffset(rawPixel, cal())
    assert clickToStageOffset(shown, cal(transform=transform)) == pytest.approx(expected)


def test_move_refused_outside_limits_and_when_too_long_and_not_clamped():
    limits = {'X': (0.0, 100.0), 'Y': None}
    assert checkStageMove({'X': 50, 'Y': 0}, {'X': 10, 'Y': -5}, limits) is None
    reason = checkStageMove({'X': 95, 'Y': 0}, {'X': 10, 'Y': 0}, limits)
    assert 'outside its limits' in reason and 'X' in reason
    assert 'right-click may command' in checkStageMove({'X': 0, 'Y': 0}, {'Y': 5000}, {})
    assert 'not a number' in checkStageMove({'X': 0}, {'X': float('nan')}, {})


def test_positioner_limits_from_setup_properties():
    def manager(props):
        return SimpleNamespace(_positionerInfo=SimpleNamespace(managerProperties=props))
    assert positionerLimits(manager({'positionLimitsUm': {'X': [-5, 5]}}), 'X') == (-5, 5)
    assert positionerLimits(manager({'positionLimitsUm': {'X': [-5, 5]}}), 'Y') is None
    assert positionerLimits(manager({'travelRangeUm': 8000}), 'X') == (0.0, 8000.0)
    assert positionerLimits(manager({}), 'X') is None


def test_camera_roi_identity_clamped_and_offset_by_frame_start():
    # displayed (row, col) corners -> sensor (x0, y0, w, h)
    assert cameraRoiFromDisplayRect([(10, 20), (30, 50)], RAW, RAW, DisplayTransform(),
                                    (100, 200)) == (120, 210, 30, 20)
    # dragged past the image edge: clamped, not refused
    assert cameraRoiFromDisplayRect([(-10, -10), (20, 25)], RAW, RAW, DisplayTransform(),
                                    (0, 0)) == (0, 0, 25, 20)


def test_camera_roi_with_flipped_display_is_mirrored_in_the_raw_frame():
    flip = DisplayTransform(flip_x=True)
    # displayed columns 0..20 are raw columns 40..60 of the 60-wide frame
    assert cameraRoiFromDisplayRect([(0, 0), (40, 20)], RAW, RAW, flip, (0, 0)) == (40, 0, 20, 40)
    flipY = DisplayTransform(flip_y=True)
    assert cameraRoiFromDisplayRect([(0, 0), (10, 60)], RAW, RAW, flipY, (0, 0)) == (0, 30, 60, 10)


def test_camera_roi_with_quarter_turn_swaps_width_and_height():
    rot = DisplayTransform(rotation=90)
    displayShape = (60, 40)
    x, y, w, h = cameraRoiFromDisplayRect([(0, 0), (20, 10)], displayShape, RAW, rot, (0, 0))
    assert (w, h) == (20, 10)


def test_camera_roi_too_small_is_refused():
    with pytest.raises(ActionRefused, match='at least'):
        cameraRoiFromDisplayRect([(5, 5), (8, 40)], RAW, RAW, DisplayTransform(), (0, 0))


def test_line_measurement_uses_pixels_and_world_scale():
    layer = SimpleNamespace(scale=(0.5, 0.25), translate=(0, 0))
    # world (0,0)->(3,4)*scale: pixels (6, 16)
    m = lineMeasurement([(0.0, 0.0), (3.0, 4.0)], layer)
    assert m['pixels'] == pytest.approx(np.hypot(6, 16))
    assert m['world'] == pytest.approx(5.0)


# -- the registered actions, on stand-ins --------------------------------------------------

class _Layer:
    def __init__(self, shape, scale=(1.0, 1.0)):
        self.data = np.zeros(shape)
        self.scale = scale
        self.translate = (0.0, 0.0)


class _Manager:
    def __init__(self, axes, position, props=None):
        self.name = 'Stage'
        self.axes = axes
        self.position = dict(position)
        self.moved = []
        self.isUsable = True
        self._positionerInfo = SimpleNamespace(managerProperties=props or {})

    def isAxisReferenced(self, axis):
        return True

    def move(self, dist, axis):
        self.moved.append((axis, dist))
        self.position[axis] += dist


class _Detector:
    forAcquisition = True
    isScanDriven = False
    croppable = True
    binning = 1
    shape = (60, 40)        # (width, height)
    fullShape = (120, 80)
    frameStart = (0, 0)

    def __init__(self, pixelSizeUm=(1.0, 0.5, 0.25), source='setup file'):
        self.pixelSizeUm = list(pixelSizeUm)
        self.parameters = {'Camera pixel size source': SimpleNamespace(value=source)}


class _Names(dict):
    def getAllDeviceNames(self):
        return list(self)


def build(detector=None, tiling=True, orientation=(False, False, False), props=None, settings=None):
    detector = detector or _Detector()
    stage = _Manager(['X', 'Y'], {'X': 0.0, 'Y': 0.0}, props)
    master = SimpleNamespace(
        detectorsManager={'Camera': detector}, positionersManager=_Names({'Stage': stage}))
    setup = SimpleNamespace(
        detectors={'Camera': SimpleNamespace(forAcquisition=True, managerProperties={})},
        tiling=SimpleNamespace(xyPositioner='Stage', camera='Camera', flipTileAxisX=orientation[0],
                               flipTileAxisY=orientation[1], swapTileAxes=orientation[2])
        if tiling else None)
    live = _Layer((40, 60))
    image = SimpleNamespace(
        detectorOfLayer=lambda layer: 'Camera' if layer is live else None,
        detachGestures=lambda: None, napariViewer=SimpleNamespace(status=''))
    image.viewerActions = ViewerActionRegistry(configLoader=ViewerActionConfig)
    controllers = {'Settings': settings} if settings else {}
    messages = []
    actions = ImControlViewerActions(image, controllers, {}, master, setup, confirm=messages.append)
    return SimpleNamespace(actions=actions, stage=stage, live=live, registry=image.viewerActions,
                           messages=messages, detector=detector)


def ctx(rig, gesture, *points, layer=None):
    return GestureContext(gesture=gesture, points=list(points), layer=layer or rig.live)


def offered(rig, context):
    return {a.actionId: (ok, reason) for a, ok, reason in rig.registry.actionsFor(context)}


def test_move_here_moves_by_the_offset_and_uses_the_tiling_orientation():
    rig = build(orientation=(True, True, False))
    context = ctx(rig, POINT, (27.5, 37.5))
    assert offered(rig, context)['stage.moveHere'][0] is True
    rig.registry.run(rig.registry._actions['stage.moveHere'], context)
    # flipped both: image (+2.0 x, +4.0 y) um is stage (-2.0, -4.0)
    assert rig.stage.moved == [('X', pytest.approx(-2.0)), ('Y', pytest.approx(-4.0))]


def test_move_here_is_disabled_with_the_reason():
    rig = build(tiling=False)
    ok, reason = offered(rig, ctx(rig, POINT, (10, 10)))['stage.moveHere']
    assert not ok and 'stage axes not configured' in reason
    rig = build(detector=_Detector(source='assumed default'))
    ok, reason = offered(rig, ctx(rig, POINT, (10, 10)))['stage.moveHere']
    assert not ok and 'pixel size unknown' in reason
    rig = build()
    other = ctx(rig, POINT, (10, 10), layer=_Layer((40, 60)))
    ok, reason = offered(rig, other)['stage.moveHere']
    assert not ok and 'live camera image' in reason
    ok, reason = offered(rig, ctx(rig, POINT, (10, 500)))['stage.moveHere']
    assert not ok and 'outside the image' in reason


def test_move_here_refuses_outside_limits_and_leaves_the_stage():
    rig = build(props={'positionLimitsUm': {'X': [-1.0, 1.0], 'Y': [-100.0, 100.0]}})
    context = ctx(rig, POINT, (19.5, 59.0))   # +7.25 um in X: beyond the limit
    ok, reason = offered(rig, context)['stage.moveHere']
    assert not ok and 'outside its limits' in reason
    rig.registry.run(rig.registry._actions['stage.moveHere'], context)
    assert rig.stage.moved == []


def test_second_axis_refusal_moves_the_first_back():
    rig = build()
    real = rig.stage.move

    def move(dist, axis):
        if axis == 'Y':
            raise RuntimeError('reserved by a script')
        real(dist, axis)
    rig.stage.move = move
    rig.registry.run(rig.registry._actions['stage.moveHere'], ctx(rig, POINT, (27.5, 37.5)))
    assert rig.stage.position == {'X': pytest.approx(0.0), 'Y': 0.0}
    assert any('moved back' in m for m in rig.messages)


class _Settings:
    def __init__(self):
        self.calls = []

    def _frameChangeRefusal(self, name):
        return None

    def applyDetectorFrame(self, name, start, shape):
        self.calls.append((name, start, shape))
        return []


def test_camera_roi_action_calls_the_settings_path_with_sensor_pixels():
    settings = _Settings()
    rig = build(settings=settings)
    context = ctx(rig, RECT, (10, 20), (30, 50))
    assert offered(rig, context)['camera.roiFromRect'][0] is True
    rig.registry.run(rig.registry._actions['camera.roiFromRect'], context)
    assert settings.calls == [('Camera', (20, 10), (30, 20))]


def test_camera_roi_actions_are_disabled_without_settings_panel_or_when_full():
    rig = build()
    ok, reason = offered(rig, ctx(rig, RECT, (10, 20), (30, 50)))['camera.roiFromRect']
    assert not ok and 'Settings panel' in reason
    rig = build(settings=_Settings())
    ok, reason = offered(rig, ctx(rig, POINT, (1, 1)))['camera.roiFull']
    assert ok        # shape 60x40 of 120x80
    rig.detector.shape = rig.detector.fullShape
    ok, reason = offered(rig, ctx(rig, POINT, (1, 1)))['camera.roiFull']
    assert not ok and 'full frame' in reason


def test_scan_profile_and_smart_actions_say_which_panel_is_missing():
    rig = build()
    for gesture, points, actionId, word in (
            (RECT, [(1, 1), (9, 9)], 'scan.regionFromRect', 'simple point scan'),
            (LINE, [(1, 1), (9, 9)], 'measure.lineProfile', 'Line Profile'),
            (RECT, [(1, 1), (9, 9)], 'regions.smartRoi', 'smart pipeline')):
        ok, reason = offered(rig, ctx(rig, gesture, *points))[actionId]
        assert not ok and word in reason


def test_the_scan_region_is_the_drawn_rectangle_in_world_micrometres():
    """The rectangle reaches the panel in world coordinates, as one drawn on
    its own shapes layer does: at 0.5 µm pixels a data-pixel rectangle would
    be shifted and twice as large."""
    rig = build()
    rig.live.scale = (0.5, 0.5)
    rig.live.translate = (-15.0, -15.0)
    drawn = []
    scan = SimpleNamespace(_onRegionDrawn=drawn.append, _simple=lambda: {'reference': 'Camera'},
                           _shownReference=lambda: object())
    rig.actions._controllers['Scan'] = scan
    context = ctx(rig, RECT, (-14.75, -14.75), (5.25, 5.25))
    assert offered(rig, context)['scan.regionFromRect'][0] is True
    rig.registry.run(rig.registry._actions['scan.regionFromRect'], context)
    assert drawn == [[[-14.75, -14.75], [-14.75, 5.25], [5.25, 5.25], [5.25, -14.75]]]


def test_measure_distance_reports_pixels_and_micrometres_on_the_live_layer():
    rig = build()
    rig.live.scale = (0.5, 0.25)
    rig.registry.run(rig.registry._actions['measure.distance'], ctx(rig, LINE, (0.0, 0.0), (3.0, 4.0)))
    assert rig.messages[-1] == 'Distance: 17.1 px = 5.00 um'


def test_close_removes_the_actions():
    rig = build()
    rig.actions.close()
    assert not rig.registry.allActions()
