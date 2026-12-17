"""The placement module's display orientation is the live view's.

``imcommon.algorithms.transforms.placement.Orientation`` cannot import the
control module, so it states the display transform's steps again as a matrix;
this keeps the two from drifting apart.
"""

import itertools

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms.placement import Orientation
from imswitch.imcontrol.controller.display_transform import DisplayTransform, raw_to_display_point


@pytest.mark.parametrize("rotation, flip_x, flip_y",
                         list(itertools.product((0, 90, 180, 270), (False, True), (False, True))))
def test_orientation_matrix_matches_raw_to_display_point(rotation, flip_x, flip_y):
    raw_shape = (5, 8)
    matrix = Orientation(rotation, flip_x, flip_y).raw_to_display(raw_shape)
    transform = DisplayTransform(rotation=rotation, flip_x=flip_x, flip_y=flip_y)
    for row, col in [(0, 0), (4, 7), (1.5, 6.25), (3, 0)]:
        expected = raw_to_display_point(row, col, raw_shape, transform)
        got = matrix @ np.array([row, col, 1.0])
        assert np.allclose(got[:2], expected)
