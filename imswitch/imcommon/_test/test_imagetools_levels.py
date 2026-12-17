import numpy as np
import pytest

from imswitch.imcommon.view.guitools.imagetools import bestLevels, minmaxLevels


@pytest.mark.parametrize("dtype,top", [(np.uint16, 65535), (np.uint16, 65534), (np.uint8, 255), (np.int8, 127)])
def test_auto_levels_of_a_saturated_integer_image_reach_its_maximum(dtype, top):
    low, high = minmaxLevels(np.array([[0, top]], dtype))
    assert low == 0
    assert high == top + 2


def test_auto_levels_of_a_float_image_ignore_nan():
    assert minmaxLevels(np.array([1.0, np.nan, 5.0])) == (0, 7.0)


def test_best_levels_of_a_constant_image_are_not_inverted():
    low, high = bestLevels(np.full((8, 8), 5.0))
    assert low < high
    assert low <= 5.0 <= high


@pytest.mark.parametrize("data", [
    np.array([[-100.0, -10.0]]), np.full((4, 4), -5.0), np.array([[-50, 200]], np.int16),
    np.array([-3.0, np.nan, -1.0]),
])
def test_auto_levels_of_negative_images_are_a_valid_range(data):
    low, high = minmaxLevels(data)
    assert low < high
    assert low <= np.nanmin(data) and high >= np.nanmax(data)
