"""Padding a layer with leading axes keeps the transform of the others.

Before: entering 3D recreated 2D result layers with only their scale carried,
so a registered layer (an affine) or a shifted one (a translate) jumped back
to the origin.
"""
import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms.conventions import (
    embed_affine_leading_axes, pad_leading, strip_affine_leading_axes,
)

pytestmark = pytest.mark.nohardware

PLANE = np.array([[0.0, -1.0, 4.0],      # a quarter turn plus a shift, in (y, x)
                  [1.0, 0.0, -2.0],
                  [0.0, 0.0, 1.0]])


def test_a_new_leading_row_and_column_of_the_identity_and_a_zero_translation():
    embedded = embed_affine_leading_axes(PLANE)
    assert embedded.shape == (4, 4)
    assert np.array_equal(embedded[0], [1, 0, 0, 0])
    assert np.array_equal(embedded[:, 0], [1, 0, 0, 0])
    assert np.array_equal(embedded[1:, 1:], PLANE)
    assert embedded[0, -1] == 0.0


def test_points_move_in_the_last_axes_only():
    embedded = embed_affine_leading_axes(PLANE)
    point = np.array([7.0, 3.0, 5.0, 1.0])               # (z, y, x, 1)
    assert (embedded @ point)[0] == 7.0
    assert np.allclose((embedded @ point)[1:3], (PLANE @ np.array([3.0, 5.0, 1.0]))[:2])


def test_several_leading_axes_and_none():
    assert embed_affine_leading_axes(PLANE, 2).shape == (5, 5)
    assert np.array_equal(embed_affine_leading_axes(PLANE, 0), PLANE)


def test_stripping_gives_the_original_back():
    for extra in (1, 2):
        assert np.array_equal(
            strip_affine_leading_axes(embed_affine_leading_axes(PLANE, extra), extra), PLANE)


def test_a_transform_that_uses_the_padded_axis_cannot_be_stripped():
    coupled = embed_affine_leading_axes(PLANE)
    coupled[0, 1] = 0.5                                   # z depends on y
    with pytest.raises(ValueError):
        strip_affine_leading_axes(coupled)
    shifted = embed_affine_leading_axes(PLANE)
    shifted[0, -1] = 3.0                                  # shifted along z
    with pytest.raises(ValueError):
        strip_affine_leading_axes(shifted)


def test_bad_matrices_are_refused():
    with pytest.raises(ValueError):
        embed_affine_leading_axes(np.zeros((2, 3)))
    with pytest.raises(ValueError):
        embed_affine_leading_axes(PLANE, -1)
    with pytest.raises(ValueError):
        strip_affine_leading_axes(PLANE, 3)


def test_translate_and_scale_get_leading_entries():
    assert pad_leading((5, 7), 1, 0) == (0.0, 5.0, 7.0)
    assert pad_leading((0.1, 0.1), 2, 1) == (1.0, 1.0, 0.1, 0.1)
