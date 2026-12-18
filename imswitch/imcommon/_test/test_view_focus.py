"""Focus mode of the 3D view: the geometry (Qt-free), the shader's formula
checked against it in numpy, and the viewer binding on a canvas-less
``ViewerModel``. The GPU fade itself is tested on a real canvas in
``test_view_focus_gl.py`` (marked ``glviewer``)."""
import numpy as np
import pytest
from napari.components import ViewerModel

from imswitch.imcommon.model.view_focus import (
    DEFAULT_OUTSIDE_OPACITY, FOCUS_EDGE_FRACTION, FocusState, brightest_along_ray,
    default_radius, focus_weight, point_under_ray, world_offset_matrix,
)
from imswitch.imcommon.view.guitools.napari_camera import Preset3D, Viewer3D
from imswitch.imcommon.view.guitools.napari_focus import (
    FOCUS_SAMPLER, ViewFocus, center_world_full, is_focusable,
)

pytestmark = pytest.mark.nohardware


# -- the geometry -------------------------------------------------------------

def test_the_weight_is_one_inside_and_the_outside_opacity_beyond_the_edge():
    focus = FocusState((0.0, 0.0, 0.0), radius=10.0, outside_opacity=0.2)
    edge = 10.0 * FOCUS_EDGE_FRACTION
    w = focus_weight([[0, 0, 0], [0, 0, 9.9], [0, 0, 10 + edge / 2], [0, 0, 10 + edge],
                      [50, 0, 0]], focus)
    np.testing.assert_allclose(w, [1.0, 1.0, 0.6, 0.2, 0.2])
    assert np.all(np.diff(focus_weight([[0, 0, r] for r in np.linspace(9, 14, 30)], focus)) <= 0)


def test_a_focus_region_that_cannot_be_drawn_is_refused():
    for kw in (dict(radius=0.0), dict(radius=np.inf), dict(radius=5.0, outside_opacity=1.5)):
        with pytest.raises(ValueError):
            FocusState((0.0, 0.0, 0.0), **kw)
    with pytest.raises(ValueError):
        FocusState((0.0, 0.0), radius=1.0)


def test_the_default_radius_is_a_share_of_the_largest_side():
    assert default_radius([[0, 0, 0], [10, 200, 100]]) == pytest.approx(30.0)
    assert default_radius([[0, 0, 0], [0, 0, 0]]) is None
    assert default_radius(None) is None


def test_the_structure_under_a_click_among_points_is_found_at_its_depth():
    rng = np.random.default_rng(0)
    cluster = rng.normal((40.0, 5.0, 5.0), 0.5, (50, 3))
    stray = np.array([[2.0, 50.0, 50.0]])
    found = point_under_ray(np.vstack([cluster, stray]), (0.0, 5.0, 5.0), (1.0, 0.0, 0.0), 2.0)
    assert np.allclose(found, (40.0, 5.0, 5.0), atol=0.3)
    assert point_under_ray(cluster, (0.0, 30.0, 30.0), (1.0, 0.0, 0.0), 2.0) is None


def test_the_brightest_voxel_along_a_ray_is_what_a_maximum_projection_shows():
    volume = np.zeros((20, 30, 30))
    volume[12, 10, 15] = 5.0
    volume[3, 10, 15] = 2.0
    assert brightest_along_ray(volume, (-5.0, 10.0, 15.0), (1.0, 0.0, 0.0)) == (12.0, 10.0, 15.0)
    # an oblique ray that crosses the bright voxel
    assert brightest_along_ray(volume, (2.0, 0.0, 15.0), (10.0, 10.0, 0.0)) == (12.0, 10.0, 15.0)
    assert brightest_along_ray(volume, (0.0, 50.0, 50.0), (1.0, 0.0, 0.0)) is None
    with pytest.raises(ValueError):
        brightest_along_ray(volume, (0, 0, 0), (0, 0, 0))


def test_the_metric_is_reordered_for_the_texture():
    m = np.diag([4.0, 2.0, 1.0])            # z, y, x
    np.testing.assert_array_equal(world_offset_matrix(m), np.diag([1.0, 2.0, 4.0]))


# -- the shader's formula, in numpy ------------------------------------------

def _shader_weight(loc_xyz, data_shape_xyz, center_xyz, metric_xyz, radius, floor,
                   level_xyz=(1.0, 1.0, 1.0)):
    """FOCUS_SAMPLER's arithmetic, line by line."""
    offset = (loc_xyz * data_shape_xyz - 0.5) * np.asarray(level_xyz) - center_xyz
    distance = np.sqrt(np.maximum(np.einsum('ni,ij,nj->n', offset, metric_xyz, offset), 0))
    over = (distance - radius) / (radius * FOCUS_EDGE_FRACTION)
    t = np.clip(over, 0.0, 1.0)
    return 1.0 + (floor - 1.0) * t * t * (3.0 - 2.0 * t)


def test_the_shader_weights_a_voxel_as_the_geometry_does_in_world_units():
    for line in ('vec3 offset = (loc * $data_shape - 0.5) * $level - $center;',
                 'float distance = sqrt(max(dot(offset, $metric * offset), 0.0));',
                 'float over = (distance - $radius) / $edge;',
                 'mix(1.0, $floor, smoothstep(0.0, 1.0, clamp(over, 0.0, 1.0)))',
                 'color.r = $low + (color.r - $low) * weight;'):
        assert line in FOCUS_SAMPLER, line
    shape_zyx = np.array([10, 40, 60])
    scale_zyx = np.array([2.5, 0.5, 0.5])           # anisotropic: z step 5x xy
    rng = np.random.default_rng(1)
    index_zyx = rng.integers(0, shape_zyx, (500, 3)).astype(float)
    loc_xyz = (index_zyx[:, ::-1] + 0.5) / shape_zyx[::-1]       # voxel centres
    center_zyx = np.array([4.0, 20.0, 30.0])
    metric = world_offset_matrix(np.diag(scale_zyx ** 2))
    focus = FocusState(tuple(center_zyx * scale_zyx), radius=6.0, outside_opacity=0.15)
    gpu = _shader_weight(loc_xyz, shape_zyx[::-1].astype(float), center_zyx[::-1], metric,
                         focus.radius, focus.outside_opacity)
    np.testing.assert_allclose(gpu, focus_weight(index_zyx * scale_zyx, focus), atol=1e-12)


# -- the viewer binding (no canvas) ----------------------------------------

def _viewer(scale=(1.0, 1.0, 1.0)):
    viewer = ViewerModel()
    volume = np.zeros((20, 60, 80), dtype=np.float32)
    volume[10, 30, 70] = 1.0
    viewer.add_image(volume, scale=scale, name='stack')
    return viewer


def test_only_grey_volumes_that_are_not_napari_storms_are_faded():
    viewer = _viewer()
    viewer.add_image(np.zeros((40, 50)), name='flat')
    viewer.add_image(np.zeros((5, 20, 20, 3)), rgb=True, name='rgb')
    viewer.add_image(np.zeros((5, 20, 20)), name='storm', metadata={'napari_storm_dataset': 1})
    assert [layer.name for layer in viewer.layers if is_focusable(layer)] == ['stack']


def test_the_centre_is_the_camera_centre_with_the_sliders_for_the_rest():
    viewer = ViewerModel()
    viewer.add_image(np.zeros((3, 10, 20, 30)))
    viewer.dims.ndisplay = 3
    viewer.dims.set_point(0, 2)
    viewer.camera.center = (5.0, 6.0, 7.0)
    np.testing.assert_allclose(center_world_full(viewer), (2.0, 5.0, 6.0, 7.0))


def test_focus_mode_takes_a_radius_from_the_data_and_a_double_click_from_naparis_zoom():
    from napari.components._viewer_mouse_bindings import double_click_to_zoom

    viewer = _viewer(scale=(2.0, 1.0, 1.0))
    focus = ViewFocus(viewer)
    focus.set_focus(enabled=True)
    assert focus.effective_radius == pytest.approx(0.15 * 79)   # x spans 0..79
    assert double_click_to_zoom in viewer.mouse_double_click_callbacks    # 2D: untouched
    viewer.dims.ndisplay = 3
    assert double_click_to_zoom not in viewer.mouse_double_click_callbacks
    assert focus._double_click in viewer.mouse_double_click_callbacks
    viewer.dims.ndisplay = 2
    assert double_click_to_zoom in viewer.mouse_double_click_callbacks
    assert focus._double_click not in viewer.mouse_double_click_callbacks
    focus.set_focus(radius=7.5, outside_opacity=0.3)
    assert (focus.effective_radius, focus.outside_opacity) == (7.5, 0.3)
    with pytest.raises(ValueError):
        focus.set_focus(outside_opacity=2.0)


def test_a_double_click_makes_the_brightest_structure_on_the_ray_the_centre():
    viewer = _viewer(scale=(2.0, 1.0, 1.0))
    focus = ViewFocus(viewer)
    viewer.dims.ndisplay = 3
    focus.set_focus(enabled=True)
    # looking down z through (y, x) = (30, 70): the bright voxel is at z index 10
    hit = focus.pick_center(np.array([-50.0, 30.0, 70.0]), np.array([1.0, 0.0, 0.0]))
    np.testing.assert_allclose(hit, (20.0, 30.0, 70.0))          # world: z index 10 x 2

    class Event:
        position = (-50.0, 30.0, 70.0)
        view_direction = (1.0, 0.0, 0.0)

    focus._double_click(viewer, Event())
    np.testing.assert_allclose(viewer.camera.center, (20.0, 30.0, 70.0))


def test_the_preset_carries_focus_mode_and_the_3d_rule_applies_it():
    chosen = Preset3D(focus=True, focus_radius=4.0, focus_outside=0.25)
    assert Preset3D.from_dict(chosen.to_dict()) == chosen
    assert Preset3D.from_dict({'focus': 'yes', 'focus_radius': -1, 'focus_outside': 3}) == Preset3D()
    assert Preset3D().focus is False and Preset3D().focus_outside == DEFAULT_OUTSIDE_OPACITY
    viewer = _viewer()
    rule = Viewer3D(viewer)
    rule.set_preset(chosen)
    assert rule.focus.enabled is False          # in 2D nothing is applied yet
    viewer.dims.ndisplay = 3
    assert rule.focus.enabled and rule.focus.effective_radius == 4.0
    assert rule.focus.outside_opacity == 0.25
    rule.set_preset(Preset3D())
    assert rule.focus.enabled is False


def test_the_3d_controls_carry_focus_mode_both_ways(qtbot):
    from imswitch.imcommon.view.guitools.napari_3d_controls import Napari3DControls

    viewer = _viewer()
    controls = Napari3DControls(viewer)
    qtbot.addWidget(controls)
    rule = Viewer3D(viewer)
    controls.bind(rule)
    assert not controls.focusRadiusSpin.isEnabled()
    assert controls.focusRadiusSpin.text().endswith('auto')
    controls.focusBox.setChecked(True)
    assert rule.preset.focus and controls.focusRadiusSpin.isEnabled()
    controls.focusRadiusSpin.setValue(5.0)
    controls.focusOutsideSpin.setValue(40)
    assert (rule.preset.focus_radius, rule.preset.focus_outside) == (5.0, 0.4)
    rule.set_preset(Preset3D())
    assert not controls.focusBox.isChecked() and controls.focusOutsideSpin.value() == 15


def test_the_metric_measures_world_distance_under_a_rotated_sheared_affine():
    from imswitch.imcommon.view.guitools.napari_focus import _LayerGeometry

    viewer = ViewerModel()
    affine = np.array([[1.0, 0.2, 0.0, 3.0], [0.0, 0.8, -0.6, 1.0],
                       [0.1, 0.6, 0.8, -2.0], [0.0, 0.0, 0.0, 1.0]])
    layer = viewer.add_image(np.zeros((10, 20, 30), np.float32), scale=(3.0, 1.0, 0.5),
                             affine=affine)
    viewer.dims.ndisplay = 3
    geometry = _LayerGeometry(layer)
    rng = np.random.default_rng(2)
    a, b = rng.uniform(0, 9, (50, 3)), rng.uniform(0, 9, (50, 3))
    world = np.array([np.linalg.norm(np.subtract(layer.data_to_world(p), layer.data_to_world(q)))
                      for p, q in zip(a, b)])
    v = (a - b)[:, ::-1]                      # x, y, z
    shader = np.sqrt(np.einsum('ni,ij,nj->n', v, geometry.metric_xyz, v))
    np.testing.assert_allclose(shader, world, rtol=1e-12)


def test_a_multiscale_level_maps_texture_voxels_to_data_indices_as_napari_does():
    shape = np.array([8, 16, 16])                     # the level texture, z y x
    level = np.array([4.0, 4.0, 4.0])
    index = np.array([[3, 5, 7], [0, 0, 0], [7, 15, 15]], float)
    loc = (index[:, ::-1] + 0.5) / shape[::-1]
    data = (loc * shape[::-1] - 0.5) * level[::-1]   # the shader's line
    np.testing.assert_allclose(data, (index * level)[:, ::-1])   # napari: i -> i * f


def test_changing_focus_leaves_the_users_slice_plane_and_rendering_alone():
    viewer = _viewer()
    rule = Viewer3D(viewer)
    viewer.dims.ndisplay = 3
    layer = viewer.layers['stack']
    rule.set_preset(Preset3D(slice_plane=True))
    layer.plane.position = (3.0, 10.0, 10.0)
    layer.rendering = 'iso'
    rule.set_preset(Preset3D(slice_plane=True, focus=True))
    rule.set_preset(Preset3D(slice_plane=True, focus=True, focus_radius=4.0))
    assert tuple(layer.plane.position) == (3.0, 10.0, 10.0)
    assert layer.rendering == 'iso'
    assert rule.focus.enabled and rule.focus.effective_radius == 4.0


def test_the_auto_radius_follows_the_data_in_view():
    viewer = ViewerModel()
    viewer.dims.ndisplay = 3
    focus = ViewFocus(viewer)
    focus.set_focus(enabled=True)
    assert focus.effective_radius is None             # nothing in view yet
    viewer.add_image(np.zeros((10, 20, 41), np.float32))
    assert focus.effective_radius == pytest.approx(0.15 * 40)
    viewer.layers.clear()
    viewer.add_image(np.zeros((10, 20, 401), np.float32))
    assert focus.effective_radius == pytest.approx(0.15 * 400)


def test_minimum_projection_and_additive_are_not_faded():
    viewer = _viewer()
    layer = viewer.layers['stack']
    for rendering, faded in (('mip', True), ('attenuated_mip', True), ('iso', True),
                             ('minip', False), ('additive', False)):
        layer.rendering = rendering
        assert is_focusable(layer) is faded, rendering
