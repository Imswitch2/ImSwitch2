"""Focus mode drawn on a real GL canvas: the 3D view fades what lies outside
the radius, follows the camera centre, counts in world units and leaves the
picture exactly as it was when switched off.

**Deselected by default** (``glviewer``): a live GL context does not share a
process with the rest of the suite. Run on a real display or under Xvfb::

    pytest -m glviewer imswitch/imcommon/_test/test_view_focus_gl.py
"""
from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("qtpy.QtWidgets")

pytestmark = pytest.mark.glviewer


@pytest.fixture
def scene(qtbot):
    import napari

    from imswitch.imcommon.view.guitools.napari_focus import ViewFocus

    try:
        viewer = napari.Viewer(show=True)
    except Exception as exc:  # noqa: BLE001 - no GL session on this box
        pytest.skip(f"could not create a napari viewer: {exc}")
    volume = np.zeros((40, 100, 100), dtype=np.float32)
    volume[18:22, 48:52, 48:52] = 1.0          # at the centre
    volume[18:22, 48:52, 85:89] = 1.0          # 37 px to the right
    layer = viewer.add_image(volume, rendering='mip', contrast_limits=(0, 1))
    viewer.dims.ndisplay = 3
    viewer.reset_view()
    viewer.camera.angles = (0, 0, 90)
    viewer.camera.center = (20.0, 50.0, 50.0)
    yield viewer, layer, ViewFocus(viewer)
    viewer.close()


def _blobs(viewer):
    """(screen x, brightest value) of each blob in the screenshot, left first."""
    from scipy import ndimage

    viewer.window._qt_viewer.canvas.native.repaint()
    image = viewer.screenshot(canvas_only=True)[..., 0].astype(float)
    labels, count = ndimage.label(image > 5)
    found = []
    for i in range(1, count + 1):
        mask = labels == i
        found.append((float(np.nonzero(mask)[1].mean()), float(image[mask].max())))
    return [value for _, value in sorted(found)]


def test_what_lies_outside_the_radius_is_faded_and_follows_the_centre(scene):
    viewer, layer, focus = scene
    assert _blobs(viewer) == [255.0, 255.0]
    focus.set_focus(enabled=True, radius=20.0, outside_opacity=0.15)
    centre, right = _blobs(viewer)
    assert centre == 255.0 and right == pytest.approx(0.15 * 255, abs=3)
    viewer.camera.center = (20.0, 50.0, 87.0)        # onto the right blob
    left, now_centre = _blobs(viewer)
    assert now_centre == 255.0 and left == pytest.approx(0.15 * 255, abs=3)


def test_distances_are_in_world_units(scene):
    viewer, layer, focus = scene
    focus.set_focus(enabled=True, radius=20.0)
    layer.scale = (1.0, 1.0, 0.5)                    # the right blob is 18.5 world units away
    viewer.camera.center = (20.0, 50.0, 25.0)
    assert _blobs(viewer) == [255.0, 255.0]


def test_a_new_rendering_keeps_the_fade_and_switching_off_restores_the_picture(scene):
    viewer, layer, focus = scene
    before = _blobs(viewer)
    focus.set_focus(enabled=True, radius=20.0)
    layer.rendering = 'attenuated_mip'
    assert _blobs(viewer)[1] < 0.3 * 255
    layer.rendering = 'mip'
    focus.set_focus(enabled=False)
    assert _blobs(viewer) == before


def test_focus_chosen_in_2d_fades_on_entering_3d(scene):
    from imswitch.imcommon.view.guitools.napari_camera import Preset3D, Viewer3D

    viewer, layer, focus = scene
    viewer.dims.ndisplay = 2
    rule = Viewer3D(viewer)
    rule.set_preset(Preset3D(rendering='mip', focus=True, focus_radius=20.0))
    viewer.dims.ndisplay = 3
    viewer.camera.angles = (0, 0, 90)
    viewer.camera.center = (20.0, 50.0, 50.0)
    centre, right = _blobs(viewer)
    assert centre == 255.0 and right < 0.3 * 255
