"""The camera rule of the napari viewers, on a canvas-less ``ViewerModel``.

Before: napari kept the angles of an earlier 3D visit when the viewer went
back to 3D, and ``reset_view()`` ran on every new frame size and snapped a
rotated volume back to the default angles.
"""
import numpy as np
import pytest
from napari.components import ViewerModel

from imswitch.imcommon.view.guitools.napari_camera import (
    Viewer3D, is_3d, look_down_z, reset_view_keeping_angles,
)

pytestmark = pytest.mark.nohardware


def _viewer():
    viewer = ViewerModel()
    viewer.add_image(np.random.rand(6, 20, 30))
    return viewer


def test_entering_3d_looks_down_z_whatever_an_earlier_visit_left():
    viewer = _viewer()
    rule = Viewer3D(viewer)             # napari holds its callbacks weakly
    viewer.dims.ndisplay = 3
    viewer.camera.angles = (10.0, 20.0, 30.0)
    viewer.dims.ndisplay = 2
    viewer.dims.ndisplay = 3
    assert tuple(viewer.camera.angles) == (0.0, 0.0, 0.0)
    assert tuple(viewer.camera.view_direction) == pytest.approx((-1.0, 0.0, 0.0))
    assert viewer.camera.orientation[0].value == 'towards'
    assert rule.in3d


def test_the_in_plane_orientation_of_the_2d_view_is_kept_when_entering_3d():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    viewer.camera.orientation = ('away', 'up', 'left')
    viewer.dims.ndisplay = 3
    depth, vertical, horizontal = (o.value for o in viewer.camera.orientation)
    assert (depth, vertical, horizontal) == ('towards', 'up', 'left')
    assert rule.in3d


def test_rotations_are_kept_while_in_3d():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    viewer.dims.ndisplay = 3
    viewer.camera.angles = (10.0, 20.0, 30.0)
    viewer.camera.perspective = 45.0
    viewer.dims.current_step = (2, 0, 0)          # a slider move
    viewer.layers[0].data = np.random.rand(6, 20, 30)
    rule.reset_view()                             # a programmatic reset
    assert tuple(viewer.camera.angles) == (10.0, 20.0, 30.0)
    assert viewer.camera.perspective == 45.0


def test_a_programmatic_reset_in_3d_recentres_and_zooms_but_keeps_the_angles():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    viewer.dims.ndisplay = 3
    viewer.camera.angles = (10.0, 20.0, 30.0)
    viewer.camera.center = (100.0, 100.0, 100.0)
    viewer.camera.zoom = 50.0
    rule.reset_view()
    assert tuple(viewer.camera.angles) == (10.0, 20.0, 30.0)
    assert tuple(viewer.camera.center) != (100.0, 100.0, 100.0)
    assert viewer.camera.zoom != 50.0


def test_a_reset_in_2d_is_naparis_own():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    viewer.camera.center = (0.0, 100.0, 100.0)
    viewer.camera.zoom = 50.0
    rule.reset_view()
    assert viewer.camera.zoom != 50.0
    assert not is_3d(viewer)


def test_reset_keeping_angles_works_on_a_napari_without_the_keyword():
    model = _viewer()
    model.dims.ndisplay = 3
    model.camera.angles = (10.0, 20.0, 30.0)

    class OldViewer:
        camera = model.camera

        @staticmethod
        def reset_view(*, margin=0.05):             # no reset_camera_angle
            model.reset_view(margin=margin)           # which resets the angles

    reset_view_keeping_angles(OldViewer)
    assert tuple(model.camera.angles) == (10.0, 20.0, 30.0)


def test_look_down_z_survives_a_camera_without_orientation():
    class Camera:
        angles = (5.0, 5.0, 5.0)
    viewer = type('V', (), {'camera': Camera()})()
    look_down_z(viewer)
    assert viewer.camera.angles == (0.0, 0.0, 0.0)


# -- the spatial axes and the view of a plane ----------------------------------

from imswitch.imcommon.view.guitools.napari_camera import (  # noqa: E402
    plane_view, spatial_axes, spatial_axis_name, spatial_display_order,
)


def test_spatial_axis_names_are_read_from_labels():
    assert [spatial_axis_name(label) for label in
            ('Z', 'y', 'x (px)', 'z [um]', 'T', 'Base', '-3', 's1', 'x_pos', '')] == \
        ['z', 'y', 'x', 'z', None, None, None, None, None, None]


def test_the_display_order_puts_z_y_x_last_and_leaves_the_rest_in_place():
    assert spatial_display_order(('z', 'y', 'x'), 3) == (0, 1, 2)
    assert spatial_display_order(('y', 'z', 'x'), 3) == (1, 0, 2)
    assert spatial_display_order(('x', 'z', 'y'), 3) == (1, 2, 0)
    assert spatial_display_order(('t', 'x', 'c', 'z', 'y'), 5) == (0, 2, 3, 4, 1)
    assert spatial_display_order(('-3', '-2', '-1'), 3) == (0, 1, 2)
    assert spatial_display_order(('z', 'z', 'x'), 3) == (0, 1, 2)        # ambiguous: natural
    assert spatial_display_order(('z', 'y'), 3) == (0, 1, 2)             # labels of another rank
    assert spatial_axes(('t', 'y', 'x')) is None


def test_the_view_of_a_plane_keeps_the_handedness_of_the_default_camera():
    # (view direction, up direction) in (z, y, x)
    def flat(labels):
        view, up = plane_view(labels)
        return view + up
    assert flat(('z', 'y', 'x')) == pytest.approx((-1, 0, 0, 0, -1, 0), abs=1e-9)
    assert flat(('y', 'z', 'x')) == pytest.approx((0, 1, 0, -1, 0, 0), abs=1e-9)
    assert flat(('x', 'z', 'y')) == pytest.approx((0, 0, -1, -1, 0, 0), abs=1e-9)
    assert plane_view(('y', 'x')) is None
