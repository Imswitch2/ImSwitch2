"""A scan-driven detector is levelled once per run, on its first real frame,
from the filled pixels; a scan that says which image of its run a frame
belongs to is levelled until that first image is complete.

Real ImageController and ImageWidget (canvas-less napari model). Before: it
was never levelled (it publishes ``init=True``), so a fresh layer stayed at
contrast (0, 1).
"""

import numpy as np
import pytest

from imswitch.imcontrol._test.unit._napari_model_viewer import imageControllerRig, stack as _stack
from imswitch.imcontrol.model.scan_frame import AxisGeometry, FrameGeometry, with_frame_geometry

pytestmark = pytest.mark.nohardware


@pytest.fixture
def rig(qapp):
    rig = imageControllerRig()
    yield rig
    rig.widget.close()


def _publish(rig, *args, **kwargs):
    rig.publish(*args, **kwargs)


# -- the first real frame is levelled --------------------------------------------

def test_a_scan_driven_detector_is_levelled_on_its_first_real_frame_only(rig):
    rig.controller._onScanRunStarting()
    _publish(rig, 'APDred', _stack(), (0,))                        # empty: nothing to level
    assert tuple(rig.widget.imgLayers['APDred'].contrast_limits) == (0, 1)
    first = _stack()
    first[0, :2] = np.arange(100, 164).reshape(2, 32)
    _publish(rig, 'APDred', first, (0,))
    low, high = rig.widget.imgLayers['APDred'].contrast_limits
    assert 100 <= low < 110 and 150 < high <= 163                  # the zeros ignored

    rig.widget.setImageDisplayLevels('APDred', 0, 1000)            # the user's levels
    _publish(rig, 'APDred', _stack(filled_planes=3, value=5000), (3,))
    assert tuple(rig.widget.imgLayers['APDred'].contrast_limits) == (0, 1000)


def test_each_run_levels_again_and_cameras_are_not_touched(rig):
    rig.controller._onScanRunStarting()
    _publish(rig, 'APDred', _stack(filled_planes=1, value=40), (1,))
    rig.controller._onScanRunEnded()
    rig.controller._onScanRunStarting()
    _publish(rig, 'APDred', _stack(filled_planes=1, value=400), (1,))
    assert rig.widget.imgLayers['APDred'].contrast_limits[1] >= 399
    rig.widget.setImage('Camera', np.zeros((32, 32)), (0.1, 0.1))
    rig.widget.setImageDisplayLevels('Camera', 0, 7)
    rig.controller.update('Camera', np.full((32, 32), 3000, np.uint16), True, [0.1, 0.1], False)
    assert tuple(rig.widget.imgLayers['Camera'].contrast_limits) == (0, 7)


# -- the levels follow the first image of a run while it is written ---------------

def _frame(rows, run=1, iteration=0, background=300, signal=2600):
    """A 32 x 32 image written down to ``rows``: background above row 8,
    structure below, as an overview whose cells are not in the first lines."""
    image = np.zeros((32, 32), np.uint16)
    image[:min(rows, 8)] = background
    image[8:rows] = np.linspace(background, signal, 32, dtype=np.uint16)
    axes = (AxisGeometry('X', 0.1, 32, 0.0), AxisGeometry('Y', 0.1, 32, 0.0))
    return with_frame_geometry(image, FrameGeometry(axes=axes, run=run, iteration=iteration))


def _limits(rig):
    return tuple(float(v) for v in rig.widget.imgLayers['APDred'].contrast_limits)


def test_the_levels_follow_the_first_image_until_it_is_complete(rig):
    """The first lines were background: levels fitted to them alone showed
    every cell saturated for the rest of the run (confocal demo, 301-378 on
    data up to 2642)."""
    rig.controller._onScanRunStarting()
    _publish(rig, 'APDred', _frame(2), scale=(0.1, 0.1))
    assert _limits(rig)[1] < 400                                   # background only
    _publish(rig, 'APDred', _frame(20), scale=(0.1, 0.1))
    assert _limits(rig)[1] > 2000                                  # followed the image
    # Next image of the same run (Live): the frame still holds the whole
    # first image; fitted once more, then left alone.
    _publish(rig, 'APDred', _frame(32, iteration=1), scale=(0.1, 0.1))
    complete = _limits(rig)
    _publish(rig, 'APDred', _frame(32, iteration=1, signal=9000), scale=(0.1, 0.1))
    assert _limits(rig) == complete


def test_levels_the_user_sets_while_the_first_image_is_written_are_kept(rig):
    rig.controller._onScanRunStarting()
    _publish(rig, 'APDred', _frame(2), scale=(0.1, 0.1))
    rig.widget.setImageDisplayLevels('APDred', 0, 1000)
    _publish(rig, 'APDred', _frame(20), scale=(0.1, 0.1))
    _publish(rig, 'APDred', _frame(32, iteration=1), scale=(0.1, 0.1))
    rig.controller._onScanRunEnded()
    assert _limits(rig) == (0, 1000)


def test_a_run_of_one_image_is_levelled_when_it_ends(rig):
    rig.controller._onScanRunStarting()
    _publish(rig, 'APDred', _frame(2), scale=(0.1, 0.1))
    # The last lines reach the layer without another fit in between.
    rig.widget.imgLayers['APDred'].data = np.asarray(_frame(32))
    rig.controller._onScanRunEnded()
    assert _limits(rig)[1] > 2000
    _publish(rig, 'APDred', _frame(32, signal=9000), scale=(0.1, 0.1))
    assert _limits(rig)[1] < 3000                                  # the run is over
