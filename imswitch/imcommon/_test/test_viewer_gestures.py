"""napari's own right-drag zoom is switched off where ImSwitch takes right-drag
gestures (``imswitch/imcommon/view/guitools/viewer_gestures.py``)."""


def test_napari_no_longer_zooms_on_a_right_drag_but_still_on_the_wheel():
    from types import SimpleNamespace

    from imswitch.imcommon.view.guitools.viewer_gestures import stopRightDragZoom

    class Camera:
        def __init__(self):
            self.seen = []

        def viewbox_mouse_event(self, event):
            self.seen.append((event.type, tuple(event.buttons)))

    camera = Camera()
    viewer = SimpleNamespace(window=SimpleNamespace(_qt_viewer=SimpleNamespace(
        canvas=SimpleNamespace(camera=SimpleNamespace(_2D_camera=camera)))))
    assert stopRightDragZoom(viewer) and stopRightDragZoom(viewer)      # twice is harmless
    for kind, buttons in (('mouse_move', [2]), ('mouse_move', [1]), ('mouse_wheel', []), ('mouse_press', [2])):
        camera.viewbox_mouse_event(SimpleNamespace(type=kind, buttons=buttons))
    assert camera.seen == [('mouse_move', (1,)), ('mouse_wheel', ()), ('mouse_press', (2,))]
    assert isinstance(camera, Camera) and type(camera).__name__ == 'Camera'
    assert stopRightDragZoom(SimpleNamespace()) is False                 # no napari window: nothing to do
