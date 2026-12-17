"""Overlay by placement: recordings of different detectors on one grid, checked against the sample itself."""

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms.recorded_placement import SamplePlacement
from imswitch.improcess.model import result_placement as rp
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.labels_result import LabelsResult
from imswitch.improcess.processors.base import normalize_processor_output
from imswitch.improcess.processors.placement_overlay import PlacementOverlayProcessor

FRAME = "rig/APD"
# Camera: 2x binned crop, 0.2 µm per binned pixel, field starting at (-3, 4) µm.
CAMERA = np.array([[0.2, 0.0, -3.0], [0.0, 0.2, 4.0], [0.0, 0.0, 1.0]])
# Point scan: 0.5 µm pixels, offset, and slightly rotated (a real calibration is never axis-aligned).
ANGLE = np.deg2rad(3.0)
SCAN = np.array([[0.5 * np.cos(ANGLE), -0.5 * np.sin(ANGLE), -1.0],
                 [0.5 * np.sin(ANGLE), 0.5 * np.cos(ANGLE), 5.0], [0.0, 0.0, 1.0]])


def sample(y, x):
    """The specimen, a smooth function of sample µm."""
    return np.sin(0.4 * y) + np.cos(0.3 * x) + 0.05 * x


def _image(placement, shape, name, detector, frame=FRAME, cls=ArrayProcessingResult):
    rows, cols = np.indices(shape)
    pix = np.stack([rows.ravel(), cols.ravel(), np.ones(rows.size)])
    y, x = (placement @ pix)[:2]
    data = sample(y, x).reshape(shape).astype(np.float32)
    result = cls(name, data, ["Y", "X"])
    result.sample_placement = SamplePlacement(tuple(placement.ravel()), frame, detector=detector)
    return result


def _run(results, **params):
    processor = PlacementOverlayProcessor()
    params = {**processor.default_params(), **params, "results": results}
    ok, why = processor.check_inputs(results)
    assert ok, why
    (out,) = normalize_processor_output(processor.apply(results[0], params), results[0], processor, params, results)
    return out


def test_a_camera_overlaid_on_a_scan_shows_the_same_specimen():
    scan = _image(SCAN, (20, 24), "apd.h5", "APD")
    camera = _image(CAMERA, (80, 90), "cam.h5", "Camera")
    out = _run([scan, camera])
    assert out.axis_labels == ["C", "Y", "X"] and out.data.shape == (2, 20, 24)
    assert out.metadata["channel_names"] == ["APD", "Camera"]
    on_scan = out.data[1]
    inside = np.isfinite(on_scan)
    assert inside.mean() > 0.5
    # Linear interpolation of a smooth specimen: within 2 % of its range.
    assert np.nanmax(np.abs(on_scan - scan.data)[inside]) < 0.02 * np.ptp(scan.data)
    # The output is on the scan's grid: same coordinate space and placement.
    assert out.coordinate_space_uid == scan.coordinate_space_uid
    assert rp.placement_of(out) == rp.placement_of(scan)


def test_the_second_input_alone_on_the_first_grid_and_what_it_does_not_cover_is_nan():
    camera = _image(CAMERA, (80, 90), "cam.h5", "Camera")
    scan = _image(SCAN, (20, 24), "apd.h5", "APD")
    out = _run([camera, scan], output="second", interpolation="cubic")
    assert out.data.shape == (80, 90) and out.axis_labels == ["Y", "X"]
    info = out.metadata["placement_overlay"]
    assert 0.0 < info["inputs"][0]["coverage"] < 1.0 and "covers" in info["notes"][0]
    assert np.isnan(out.data).any() and np.isfinite(out.data).any()


def test_labels_keep_their_ids():
    scan = _image(SCAN, (20, 24), "apd.h5", "APD")
    camera = _image(CAMERA, (80, 90), "cam.h5", "Camera")
    labels = LabelsResult("cells", (camera.data > 1.0).astype(np.int32) * 7, ["Y", "X"])
    labels.sample_placement = camera.sample_placement
    out = _run([scan, labels], output="second", outside="zero")
    assert set(np.unique(out.data)) <= {0, 7}


@pytest.mark.parametrize("change, reason", [
    ("unplaced", "cannot be placed in the sample"),
    ("frame", "another sample frame"),
    ("apart", "does not overlap"),
])
def test_what_cannot_be_overlaid_is_refused_with_the_reason(change, reason):
    scan = _image(SCAN, (20, 24), "apd.h5", "APD")
    camera = _image(CAMERA, (80, 90), "cam.h5", "Camera")
    if change == "unplaced":
        camera.sample_placement = None
        camera.sample_placement_problem = "it has no placement"
    elif change == "frame":
        camera.sample_placement = SamplePlacement(tuple(CAMERA.ravel()), "other/APD")
    else:
        far = CAMERA.copy()
        far[:2, 2] += 10_000.0
        camera.sample_placement = SamplePlacement(tuple(far.ravel()), FRAME)
    processor = PlacementOverlayProcessor()
    ok, why = processor.check_inputs([scan, camera])
    if change == "apart":
        assert ok
        with pytest.raises(ValueError, match=reason):
            processor.apply(scan, {**processor.default_params(), "results": [scan, camera]})
    else:
        assert not ok and reason in why


def test_stacks_are_overlaid_plane_by_plane_and_other_axes_must_match():
    scan = _image(SCAN, (20, 24), "apd.h5", "APD")
    camera = _image(CAMERA, (80, 90), "cam.h5", "Camera")
    scan_t = ArrayProcessingResult("apd_t", np.stack([scan.data] * 3), ["T", "Y", "X"])
    scan_t.sample_placement = scan.sample_placement
    camera_t = ArrayProcessingResult("cam_t", np.stack([camera.data * k for k in (1, 2, 3)]), ["T", "Y", "X"])
    camera_t.sample_placement = camera.sample_placement
    out = _run([scan_t, camera_t])
    assert out.data.shape == (2, 3, 20, 24)
    ok, why = PlacementOverlayProcessor().check_inputs([scan_t, camera])
    assert not ok and "other axes before Y, X" in why
