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


# -- the 3D presets ---------------------------------------------------------------

from imswitch.imcommon.view.guitools.napari_camera import (  # noqa: E402
    DEFAULT_RENDERING, PERSPECTIVE_ON, RENDERINGS, Preset3D,
)


def test_the_default_preset_changes_only_the_rendering_and_is_one_constant():
    preset = Preset3D()
    assert preset.rendering == DEFAULT_RENDERING == 'attenuated_mip'
    assert (preset.slice_plane, preset.perspective, preset.axes, preset.scale_bar) == \
        (False, False, False, True)
    assert [label for label, _ in RENDERINGS] == \
        ['Attenuated MIP', 'MIP', 'Iso', 'Translucent', 'Average']
    assert 'mip' in {value for _, value in RENDERINGS}


def test_a_preset_survives_a_round_trip_and_bad_input_is_the_default():
    chosen = Preset3D(rendering='iso', slice_plane=True, perspective=True, axes=True,
                      scale_bar=False)
    assert Preset3D.from_dict(chosen.to_dict()) == chosen
    assert Preset3D.from_dict(None) == Preset3D()
    assert Preset3D.from_dict({'rendering': 'bogus', 'axes': 'yes'}) == Preset3D()
    assert Preset3D.from_dict({'rendering': 'mip'}).rendering == 'mip'


def test_the_preset_applies_to_image_layers_in_3d_only():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    layer = viewer.layers[0]
    rule.set_preset(Preset3D(rendering='iso', perspective=True, axes=True, scale_bar=False))
    assert layer.rendering == 'mip'                    # 2D: nothing touched
    assert viewer.camera.perspective == 0.0
    assert viewer.axes.visible is False
    viewer.dims.ndisplay = 3
    assert layer.rendering == 'iso'
    assert viewer.camera.perspective == PERSPECTIVE_ON
    assert viewer.axes.visible is True and viewer.scale_bar.visible is False   # both were picked
    viewer.dims.ndisplay = 2                           # and handed back
    assert viewer.camera.perspective == 0.0
    assert viewer.axes.visible is False
    assert viewer.scale_bar.visible is False


def test_a_change_in_3d_applies_at_once_and_a_new_layer_gets_it():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    viewer.dims.ndisplay = 3
    assert viewer.layers[0].rendering == 'attenuated_mip'      # the default
    rule.set_preset(Preset3D(rendering='average'))
    assert viewer.layers[0].rendering == 'average'
    second = viewer.add_image(np.random.rand(6, 20, 30))
    assert second.rendering == 'average'


def test_what_the_user_sets_on_a_layer_by_hand_survives_new_results():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    viewer.dims.ndisplay = 3
    viewer.layers[0].rendering = 'translucent'
    rule.refresh()                                      # a new result arrives
    assert viewer.layers[0].rendering == 'translucent'


def test_the_slice_plane_is_perpendicular_to_the_view_and_goes_back_to_a_volume():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    rule.set_preset(Preset3D(slice_plane=True))
    viewer.dims.ndisplay = 3
    layer = viewer.layers[0]
    assert layer.depiction == 'plane'
    assert tuple(layer.plane.normal) == pytest.approx((1.0, 0.0, 0.0), abs=1e-6)   # looking down z
    assert tuple(layer.plane.position) == pytest.approx((2.5, 9.5, 14.5), abs=1.0)
    rule.set_preset(Preset3D(slice_plane=False))
    assert layer.depiction == 'volume'
    rule.set_preset(Preset3D(slice_plane=True))
    viewer.dims.ndisplay = 2
    assert layer.depiction == 'volume'


def test_2d_layers_and_rgb_are_left_alone_in_3d():
    viewer = ViewerModel()
    flat = viewer.add_image(np.random.rand(20, 30))
    rgb = viewer.add_image(np.random.rand(6, 20, 3), rgb=True)
    rule = Viewer3D(viewer)
    viewer.dims.ndisplay = 3
    assert flat.rendering == 'mip' and rgb.rendering == 'mip'
    assert rule.in3d


def test_entering_3d_leaves_the_overlays_the_user_set_alone():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    viewer.axes.visible = True                       # the user's, in 2D
    viewer.scale_bar.visible = True
    viewer.dims.ndisplay = 3                         # the default preset: no pick
    assert viewer.axes.visible is True and viewer.scale_bar.visible is True
    rule.set_preset(Preset3D(rendering='mip'))       # not an overlay change either
    assert viewer.axes.visible is True and viewer.scale_bar.visible is True
    rule.set_preset(Preset3D(rendering='mip', scale_bar=False))     # the user unticks it
    assert viewer.scale_bar.visible is False and viewer.axes.visible is True
    viewer.scale_bar.visible = True                  # then by hand again
    rule.set_preset(Preset3D(rendering='iso', scale_bar=False))     # a rendering change
    assert viewer.scale_bar.visible is True
    viewer.dims.ndisplay = 2                         # the 2D state comes back
    assert viewer.axes.visible is True and viewer.scale_bar.visible is True


def test_the_slice_plane_of_a_layer_with_fewer_dims_than_the_viewer_is_placed_by_its_own_axes():
    viewer = ViewerModel()
    viewer.add_image(np.random.rand(3, 6, 20, 30), name='4d')
    volume = viewer.add_image(np.random.rand(6, 20, 30), name='volume')
    rule = Viewer3D(viewer)
    rule.set_preset(Preset3D(slice_plane=True))
    viewer.dims.ndisplay = 3
    assert volume.depiction == 'plane'
    # the middle of the volume's own z, y, x (not of the viewer's axes 1..3)
    assert tuple(volume.plane.position) == pytest.approx((2.5, 9.5, 14.5), abs=1.0)


# -- the camera is aimed again only when the plane changes ---------------------

def _labelled(labels, shape=(6, 20, 30)):
    viewer = ViewerModel()
    viewer.add_image(np.random.rand(*shape))
    viewer.dims.axis_labels = labels
    return viewer


def test_y_and_Y_and_units_in_the_label_are_the_same_plane():
    viewer = _labelled(('z', 'y', 'x'))
    rule = Viewer3D(viewer)
    viewer.dims.ndisplay = 3
    viewer.camera.angles = (10.0, 20.0, 30.0)
    viewer.dims.axis_labels = ('Z', 'Y', 'X')
    rule.refresh()
    viewer.dims.axis_labels = ('z (px)', 'y [um]', 'x')
    rule.refresh()
    assert tuple(viewer.camera.angles) == (10.0, 20.0, 30.0)


def test_a_result_without_spatial_labels_does_not_forget_the_plane():
    viewer = _labelled(('z', 'y', 'x'))
    rule = Viewer3D(viewer)
    viewer.dims.ndisplay = 3
    viewer.camera.angles = (10.0, 20.0, 30.0)
    viewer.dims.axis_labels = ('-3', '-2', '-1')     # an unlabelled result passes through
    rule.refresh()
    assert tuple(viewer.camera.angles) == (10.0, 20.0, 30.0)
    viewer.dims.axis_labels = ('z', 'y', 'x')        # and the same plane is back
    rule.refresh()
    assert tuple(viewer.camera.angles) == (10.0, 20.0, 30.0)


def test_a_new_plane_still_aims_the_camera():
    viewer = _labelled(('z', 'y', 'x'))
    rule = Viewer3D(viewer)
    viewer.dims.ndisplay = 3
    viewer.camera.angles = (10.0, 20.0, 30.0)
    viewer.dims.axis_labels = ('y', 'z', 'x')        # Bottom
    rule.refresh()
    assert tuple(viewer.camera.angles) != (10.0, 20.0, 30.0)
