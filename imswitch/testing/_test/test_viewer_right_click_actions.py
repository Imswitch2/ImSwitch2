"""The right-click actions of the live view on the real napari viewer and the
virtual widefield rig: the actions are driven through the registry with the
same ``GestureContext`` the mouse handler builds, and judged by what the
camera and the stage really did (the mouse callbacks themselves are covered by
``imcommon/_test/test_viewer_gestures.py``)."""
import pytest

from imswitch.testing import realViewerAvailable, run

pytestmark = [pytest.mark.nohardware,
              pytest.mark.skipif(not realViewerAvailable(), reason='needs the real viewer')]

SCRIPT = '''
from qtpy import QtWidgets
from imswitch.imcommon.model.viewer_actions import GestureContext, POINT, RECT, LINE
image = rig.views['imcontrol'].widgets['Image']
viewer = image.napariViewer
api.imcontrol.setDetectorToRecord(-1)
api.imcontrol.setLiveViewActive(True)


def layer():
    return image.imgLayers[next(iter(image.imgLayers))]


def shape():
    return tuple(int(v) for v in layer().data.shape[-2:])


rig.waitUntil(lambda: rig.onGui(lambda: bool(image.imgLayers) and layer().data.size > 4),
              30, 'a live frame')
h, w = rig.onGui(shape)
scale = rig.onGui(lambda: tuple(layer().scale)[-2:])


def world(row, col):
    return (row * scale[0], col * scale[1])


def act(actionId, gesture, *points):
    def go():
        registry = image.viewerActions
        context = GestureContext(gesture=gesture, points=list(points), layer=layer(), viewer=viewer)
        offered = {a.actionId: (ok, why) for a, ok, why in registry.actionsFor(context)}
        done = registry.run(registry._actions[actionId], context) if offered[actionId][0] else False
        return offered[actionId], done
    return rig.onGui(go)


# camera ROI from a rectangle: the middle half of the frame
offered, done = act('camera.roiFromRect', RECT, world(h * .25, w * .25), world(h * .75, w * .75))
rig.waitUntil(lambda: rig.onGui(shape) == (h // 2, w // 2), 20, 'the live frame to be cropped')
offered2, done2 = act('camera.roiFull', POINT, world(1, 1))
rig.waitUntil(lambda: rig.onGui(shape) == (h, w), 20, 'the full frame back')

# move the stage so a point 100 px right of the centre is centred
before = dict(api.imcontrol.getPositionerPositions()['Stage XY'])
moveOffered, moved = act('stage.moveHere', POINT, world(h * .5, w * .5 + 100))
after = dict(api.imcontrol.getPositionerPositions()['Stage XY'])

# a point outside the frame: refused, nothing moves
outside, _ = act('stage.moveHere', POINT, world(h * .5, w * 3))

# line profile
profileOffered, profiled = act('measure.lineProfile', LINE, world(h * .5, w * .2), world(h * .5, w * .8))
shapes = rig.onGui(lambda: len(image.toolManager.get_layer().data))
rig.report(roi=[offered, done, offered2, done2], move=[moveOffered, moved], before=before,
           after=after, outside=outside, profile=[profileOffered, profiled], shapes=shapes,
           scale=list(scale), size=[h, w],
           layers=rig.onGui(lambda: [l.name for l in viewer.layers]))
'''


def test_right_click_actions_change_the_camera_and_the_stage_on_the_rig(tmp_path):
    result = run(SCRIPT, demo='widefield', modules=['imcontrol'], viewer='real',
                 home=tmp_path, timeout=120).check()
    got = result.reported
    assert got['roi'][1] and got['roi'][3]
    assert got['move'][1]
    # The demo camera is flipped on both axes against the stage (tiling flips):
    # a point 100.5 px right of / 0.5 px below the centre moves the stage by
    # minus that, in micrometres at 0.03 um per pixel.
    pixelUm = got['scale'][1]
    assert got['after']['X'] - got['before']['X'] == pytest.approx(-100.5 * pixelUm, abs=1e-6)
    assert got['after']['Y'] - got['before']['Y'] == pytest.approx(-0.5 * pixelUm, abs=1e-6)
    assert got['outside'][0] is False and 'outside the image' in got['outside'][1]
    assert got['profile'][1] and got['shapes'] == 1
    # the temporary drag rectangle is not left behind
    assert 'Right-click gesture' not in got['layers']
