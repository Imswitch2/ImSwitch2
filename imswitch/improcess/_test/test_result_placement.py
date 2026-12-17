"""A result's place in the sample: read from its recording, kept with its grid, saved and reopened."""

from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcommon.algorithms.spatial_frame import compatibility
from imswitch.imcommon.algorithms.transforms.recorded_placement import SamplePlacement
from imswitch.improcess.model import result_placement as rp
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.processors.base import normalize_processor_output
from imswitch.improcess.processors.filters.processor import FilterProcessor

CAMERA = (0.1, 0.0, -40.0, 0.0, 0.1, 12.5, 0.0, 0.0, 1.0)
SCAN = (0.5, 0.0, 5.0, 0.0, 0.5, -10.0, 0.0, 0.0, 1.0)


def _recording_attrs(matrix=CAMERA, detector="Camera"):
    return {
        "recording:detector_name": detector, "setup:hash": "abc123",
        f"Placement:{detector}:status": "calibrated", f"Placement:{detector}:reference": "APD",
        f"Placement:{detector}:native_frame": "camera", f"Placement:{detector}:calibration": "cam_to_scan",
        f"Placement:{detector}:native_to_sample": np.asarray(matrix).reshape(3, 3),
        f"Placement:{detector}:pixel_to_sample": np.asarray(matrix).reshape(3, 3),
        f"Placement:{detector}:grid": np.eye(3),
        f"Detector:{detector}:ROI": [0, 0, 32, 24], f"Detector:{detector}:Binning": 1,
    }


def _view_only(attrs, shape=(3, 24, 32), labels=("T", "Y", "X"), name="cam.h5"):
    from imswitch.improcess.reconstructors.view_only.reconstructor import ViewOnlyReconstructor

    data = np.arange(np.prod(shape), dtype=np.float32).reshape(shape)
    # A file source (dataPath): only a recording on disk is placed from its attributes.
    source = SimpleNamespace(name=name, data=data, dataLoaded=True, sourceLoaded=True, data_handle=None,
                             dataPath=f"/nonexistent/{name}", datasetName="Camera",
                             axis_labels=list(labels), axis_scales=[1.0, 0.1, 0.1][-len(shape):], scale_unit="um",
                             attrs=attrs, checkAndLoadData=lambda: None, checkAndUnloadData=lambda: None)
    return ViewOnlyReconstructor().process(source, {})


def test_a_loaded_recording_carries_its_placement():
    result = _view_only(_recording_attrs())
    placement = rp.placement_of(result)
    assert placement is not None and placement.frame == "abc123/APD" and placement.detector == "Camera"
    assert np.allclose(placement.as_array(), np.reshape(CAMERA, (3, 3)))


def test_a_recording_without_placement_says_why_and_is_unplaced():
    result = _view_only({"recording:detector_name": "Camera"})
    assert rp.placement_of(result) is None and "no placement for 'Camera'" in result.sample_placement_problem


def test_a_grid_preserving_step_keeps_the_placement_and_a_new_grid_does_not():
    source = _view_only(_recording_attrs())
    processor = FilterProcessor()
    params = processor.default_params()
    (filtered,) = normalize_processor_output(processor.apply(source, params), source, processor, params, ())
    assert rp.placement_of(filtered) == rp.placement_of(source)
    fresh = ArrayProcessingResult("resampled", np.zeros((12, 16)), ["Y", "X"])
    fresh.adopt_identity_from(source, same_grid=False)
    assert rp.placement_of(fresh) is None


def test_a_saved_result_reopens_with_its_placement(tmp_path):
    from imswitch.improcess.model.result_io import save_image_result
    from imswitch.improcess.model.saved_result import load_saved_result

    source = _view_only(_recording_attrs(), shape=(24, 32), labels=("Y", "X"))
    path = tmp_path / "placed.h5"
    save_image_result(source, path, "hdf5")
    reopened = load_saved_result(path)
    assert rp.placement_of(reopened) == rp.placement_of(source)


def test_placed_results_in_one_frame_are_registered_and_others_are_not():
    camera = _view_only(_recording_attrs(), name="cam.h5")
    scan = _view_only(_recording_attrs(SCAN, "APD"), name="apd.h5")
    elsewhere = _view_only({**_recording_attrs(SCAN, "APD"), "setup:hash": "other"}, name="other.h5")
    transforms = rp.PlacementTransforms([camera, scan, elsewhere])
    edge = transforms.edge(camera.coordinate_space_uid, scan.coordinate_space_uid)
    assert edge is not None and edge.source == "placement"
    assert np.allclose(np.reshape(edge.affine, (3, 3)) @ [0, 0, 1],
                       np.linalg.inv(np.reshape(SCAN, (3, 3))) @ np.reshape(CAMERA, (3, 3)) @ [0, 0, 1])
    assert transforms.edge(camera.coordinate_space_uid, elsewhere.coordinate_space_uid) is None


def test_compatibility_names_a_placed_pair_registered():
    from imswitch.improcess.analysis.roi_frame_adapter import frame_from_result

    camera = _view_only(_recording_attrs(), shape=(24, 32), labels=("Y", "X"), name="cam.h5")
    scan = _view_only(_recording_attrs(SCAN, "APD"), shape=(24, 32), labels=("Y", "X"), name="apd.h5")
    transforms = rp.PlacementTransforms([camera, scan])
    verdict = compatibility(frame_from_result(camera), frame_from_result(scan), transforms=transforms)
    assert verdict == "registered"
    assert compatibility(frame_from_result(camera), frame_from_result(scan)) == "incompatible"


def test_a_broken_saved_placement_is_reported_not_raised():
    result = ArrayProcessingResult("r", np.zeros((4, 4)), ["Y", "X"])
    rp.restore_saved_placement(result, {"sample_placement": "{not json"})
    assert result.sample_placement is None and "could not be read" in result.sample_placement_problem


def test_a_placement_dict_round_trips():
    placement = SamplePlacement(CAMERA, "abc/APD", detector="Camera", notes=("x",))
    result = ArrayProcessingResult("r", np.zeros((4, 4)), ["Y", "X"])
    rp.restore_saved_placement(result, {"sample_placement": placement.to_dict()})
    assert result.sample_placement == placement


@pytest.mark.parametrize("labels", [("Y", "Z"), ("X",)])
def test_a_result_that_is_not_a_yx_image_is_not_placed(labels):
    shape = (4, 4)[: len(labels)]
    result = ArrayProcessingResult("r", np.zeros(shape), list(labels))
    rp.attach_recorded_placement(result, _recording_attrs())
    assert result.sample_placement is None


def test_one_grid_placed_two_ways_is_related_to_nothing():
    a = ArrayProcessingResult("a", np.zeros((4, 4)), ["Y", "X"])
    b = ArrayProcessingResult("b", np.zeros((4, 4)), ["Y", "X"])
    b.coordinate_space_uid = a.coordinate_space_uid
    c = ArrayProcessingResult("c", np.zeros((4, 4)), ["Y", "X"])
    a.sample_placement = SamplePlacement(CAMERA, "abc/APD", detector="Camera")
    b.sample_placement = SamplePlacement(SCAN, "abc/APD", detector="APD")
    c.sample_placement = SamplePlacement(SCAN, "abc/APD", detector="APD")
    transforms = rp.PlacementTransforms([a, b, c])
    assert transforms.edge(a.coordinate_space_uid, c.coordinate_space_uid) is None
    assert "placed differently" in transforms.conflicts[a.coordinate_space_uid]


def test_an_output_that_does_not_end_in_y_x_does_not_inherit_the_placement():
    source = ArrayProcessingResult("src", np.zeros((4, 4)), ["Y", "X"])
    source.sample_placement = SamplePlacement(CAMERA, "abc/APD")
    rgb = ArrayProcessingResult("rgb", np.zeros((4, 4, 3)), ["Y", "X", "RGB"])
    rgb.adopt_identity_from(source, same_grid=True)
    assert rgb.coordinate_space_uid == source.coordinate_space_uid and rp.placement_of(rgb) is None
