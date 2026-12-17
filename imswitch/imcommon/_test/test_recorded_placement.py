"""SamplePlacement: the maths a result's placement needs (relate, derive, store)."""

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms.placement import PlacementError
from imswitch.imcommon.algorithms.transforms.recorded_placement import SamplePlacement, placement_from_attributes

A = (0.1, 0.0, -40.0, 0.0, 0.1, 12.5, 0.0, 0.0, 1.0)
B = (0.5, 0.0, 5.0, 0.0, 0.5, -10.0, 0.0, 0.0, 1.0)


def test_two_grids_in_one_frame_map_pixels_to_pixels():
    a, b = SamplePlacement(A, "rig/APD"), SamplePlacement(B, "rig/APD")
    mapped = a.pixels_to(b) @ [100, 200, 1]
    assert np.allclose(b.as_array() @ mapped, a.as_array() @ [100, 200, 1])


def test_different_or_unknown_frames_are_never_related():
    a = SamplePlacement(A, "rig/APD")
    assert not a.related_to(SamplePlacement(B, "other/APD"))
    assert not SamplePlacement(A, "").related_to(SamplePlacement(B, ""))
    with pytest.raises(PlacementError, match="different sample frames"):
        a.pixels_to(SamplePlacement(B, "other/APD"))


def test_a_crop_moves_the_placement_by_its_offset():
    cropped = SamplePlacement(A, "rig/APD").through([[1, 0, 10], [0, 1, 20], [0, 0, 1]], note="cropped")
    assert np.allclose(cropped.as_array() @ [0, 0, 1], np.asarray(A).reshape(3, 3) @ [10, 20, 1])
    assert cropped.notes == ("cropped",)


def test_a_placement_survives_a_round_trip_and_refuses_nonsense():
    a = SamplePlacement(A, "rig/APD", detector="Camera", status="calibrated", notes=("n",))
    assert SamplePlacement.from_dict(a.to_dict()) == a
    with pytest.raises(PlacementError, match="singular"):
        SamplePlacement((0, 0, 0, 0, 0, 0, 0, 0, 1), "rig/APD")
    with pytest.raises(PlacementError, match="finite affine"):
        SamplePlacement((np.nan, 0, 0, 0, 1, 0, 0, 0, 1), "rig/APD")


def test_a_recording_without_placements_has_none_and_says_why():
    placement, why = placement_from_attributes({"recording:detector_name": "Camera"}, (8, 8), label="a.h5")
    assert placement is None and "a.h5 has no placement for 'Camera'" in why
    placement, why = placement_from_attributes({}, (8, 8), label="a.h5")
    assert placement is None and "does not say which detector" in why
