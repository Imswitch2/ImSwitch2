"""Axis names and the z step of live frames (Qt-free)."""
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.model.live_axes import Z_UNKNOWN_STEP, drop_axes, live_axes

pytestmark = pytest.mark.nohardware


def _geometry(*axes):
    """Scan axes, fast axis first: (device, step_um)."""
    return SimpleNamespace(axes=tuple(
        SimpleNamespace(device=device, step_um=step, count=8, first_um=0.0)
        for device, step in axes))


def test_a_plain_image_is_y_x_and_its_scale_is_untouched():
    assert live_axes(2, None, (0.1, 0.1)) == (('y', 'x'), (0.1, 0.1))


def test_the_detectors_names_win_and_x_y_z_are_lower_case():
    labels, scale = live_axes(4, ('line steps', 'Z', 'Y', 'X'), (2.0, 0.5, 0.1, 0.1))
    assert labels == ('line steps', 'z', 'y', 'x')
    assert scale == (2.0, 0.5, 0.1, 0.1)


def test_a_lone_leading_axis_is_z_and_without_a_step_it_says_so():
    labels, scale = live_axes(3, None, (0.1, 0.1))            # the z step is not given
    assert labels == (Z_UNKNOWN_STEP, 'y', 'x')
    assert scale == (0.1, 0.1)                                # stays as it came: 1 on z
    assert live_axes(3, None, (1.0, 0.1, 0.1))[0][0] == Z_UNKNOWN_STEP
    assert live_axes(3, None, (0.5, 0.1, 0.1)) == (('z', 'y', 'x'), (0.5, 0.1, 0.1))


def test_the_scan_geometry_gives_the_names_and_the_z_step():
    geometry = _geometry(('X', 0.1), ('Y', 0.1), ('Z', 0.4))     # fast axis first
    labels, scale = live_axes(3, None, (0.1, 0.1), geometry)
    assert labels == ('z', 'y', 'x')
    assert scale == (0.4, 0.1, 0.1)


def test_a_geometry_without_a_z_step_keeps_one_and_the_label_says_pixels():
    geometry = _geometry(('X', 0.1), ('Y', 0.1), ('Z', 0.0))
    labels, scale = live_axes(3, None, (0.1, 0.1), geometry)
    assert labels == (Z_UNKNOWN_STEP, 'y', 'x') and scale == (0.1, 0.1)


def test_several_unnamed_leading_axes_are_positions():
    assert live_axes(4, None, None)[0] == ('dimension 0', 'dimension 1', 'y', 'x')


def test_summed_axes_leave_the_labels():
    assert drop_axes(('line steps', 'z', 'y', 'x'), (0,)) == ('z', 'y', 'x')
    assert drop_axes(('z', 'y', 'x'), ()) == ('z', 'y', 'x')
