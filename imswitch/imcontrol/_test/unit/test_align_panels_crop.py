"""The Align panels (AlignXY, AlignAverage) crop the region drawn on the
displayed image: bounds (x0, y0, x1, y1) with x a column and y a row, after
the detector's display transform, clipped to the image. They used to slice
image[x0:x1, y0:y1] -- rows by x -- which took another region whenever the
ROI was not square and centred on the diagonal."""
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcontrol.controller.controllers.AlignAverageController import AlignAverageController
from imswitch.imcontrol.controller.controllers.AlignXYController import AlignXYController
from imswitch.imcontrol.controller.display_transform import DisplayTransform, crop_displayed_roi

# 30 rows x 40 columns; the value says where a pixel is: 100*row + column
IMAGE = np.add.outer(100 * np.arange(30), np.arange(40)).astype(float)
ROI = (10, 2, 20, 6)            # x 10..20 (columns), y 2..6 (rows): 10 wide, 4 high


def test_the_crop_is_the_rows_y_and_columns_x_of_the_roi():
    crop = crop_displayed_roi(IMAGE, ROI)
    assert crop.shape == (4, 10)
    assert crop[0, 0] == 100 * 2 + 10 and crop[-1, -1] == 100 * 5 + 19


def test_the_roi_is_clipped_to_the_image_and_off_the_image_is_empty():
    assert crop_displayed_roi(IMAGE, (35, 25, 60, 50)).shape == (5, 5)
    assert crop_displayed_roi(IMAGE, (50, 50, 60, 60)).size == 0


def test_the_crop_follows_the_display_transform():
    flipped = DisplayTransform(flip_x=True)
    crop = crop_displayed_roi(IMAGE, (0, 0, 1, 1), flipped)
    assert crop[0, 0] == IMAGE[0, -1]           # displayed column 0 is raw column 39
    rotated = DisplayTransform(rotation=90)
    assert crop_displayed_roi(IMAGE, (0, 0, 30, 40), rotated).shape == (40, 30)


def _panel(cls, axis=0):
    panel = cls.__new__(cls)
    roi = SimpleNamespace(bounds=ROI)
    shown = []
    panel._widget = SimpleNamespace(getROIGraphicsItem=lambda: roi, updateGraph=shown.append)
    panel._setupInfo = SimpleNamespace(detectors={'Camera': SimpleNamespace(managerProperties={})})
    panel.active = True
    panel.axis = axis
    return panel, shown


@pytest.mark.parametrize('axis, expected', [(0, IMAGE[2:6, 10:20].mean(axis=0)),
                                            (1, IMAGE[2:6, 10:20].mean(axis=1))])
def test_alignxy_shows_the_profile_of_the_drawn_region(axis, expected):
    panel, shown = _panel(AlignXYController, axis)
    panel.update('Camera', IMAGE, False, None, True)
    assert np.allclose(shown[0], expected)
    assert len(shown[0]) == (10 if axis == 0 else 4)   # X: along x, 10 columns


def test_alignaverage_shows_the_mean_of_the_drawn_region():
    panel, shown = _panel(AlignAverageController)
    panel.update('Camera', IMAGE, False, None, True)
    assert shown == [pytest.approx(IMAGE[2:6, 10:20].mean())]


def test_a_roi_off_the_image_shows_nothing_instead_of_nan():
    panel, shown = _panel(AlignAverageController)
    panel._widget.getROIGraphicsItem = lambda: SimpleNamespace(bounds=(100, 100, 110, 110))
    panel.update('Camera', IMAGE, False, None, True)
    assert shown == []
