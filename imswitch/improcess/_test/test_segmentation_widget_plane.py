"""Segment commits the plane the preview showed, not plane 0 of every axis."""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

_view_path = Path(__file__).parent.parent / "view"
sys.path.insert(0, str(_view_path))
try:
    from SegmentationWidget import SegmentationWidget
finally:
    sys.path.pop(0)

from imswitch.improcess.model import ProcessingResult
from imswitch.improcess.processors.segmentation import SegmentationProcessor


class _Result(ProcessingResult):
    def save(self, path, fmt):
        pass


def _widget(result, step):
    widget = SegmentationWidget.__new__(SegmentationWidget)
    widget._currentResult = result
    widget._viewer = SimpleNamespace(dims=SimpleNamespace(current_step=step))
    return widget


def test_plane_on_screen_is_what_segment_commits():
    stack = np.zeros((5, 32, 32), dtype=np.float32)
    for plane in range(5):
        for k in range(plane + 1):
            stack[plane, 2 + 6 * k:6 + 6 * k, 4:8] = 1000.0
    result = _Result(name="z", data=stack, axis_labels=["Z", "Y", "X"])
    widget = _widget(result, (3, 0, 0))

    indices = widget._plane_indices()
    analysis = SegmentationProcessor().apply(
        result, {"threshold_method": "otsu", "min_area": 4, "axis_indices": indices}
    ).analysis

    assert indices == "Z=3"
    assert len(analysis.regions) == 4
    assert analysis.metadata["source_plane_indices"] == {"Z": 3}


def test_no_plane_for_a_single_image_and_a_step_beyond_the_stack_is_clamped():
    flat = _Result(name="y", data=np.zeros((8, 8)), axis_labels=["Y", "X"])
    assert _widget(flat, (0, 0))._plane_indices() == ""
    tczyx = _Result(name="s", data=np.zeros((2, 3, 4, 8, 8)),
                    axis_labels=["T", "C", "Z", "Y", "X"])
    assert _widget(tczyx, (1, 9, 2, 0, 0))._plane_indices() == "T=1, C=2, Z=2"
