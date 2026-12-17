"""What ImControl writes about placements, ImProcess reads back to the same numbers.

The writer is the live placement service (``Placement:<det>:*`` shared
attributes, which every recording carries); the reader is
``imcommon.algorithms.transforms.recorded_placement``. A camera's recorded
matrix, a point scan rebuilt from its ``ScanStage:*`` metadata and the
relation between them must agree with the live ``mapPoints``.
"""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import AcquisitionContext, AffineTransform, SpatialTransform
from imswitch.imcommon.algorithms.transforms.recorded_placement import (
    SOURCE_REBUILT_CAMERA,
    SOURCE_REBUILT_SCAN,
    SOURCE_RECORDED,
    placement_from_attributes,
)
from imswitch.imcommon.model.SharedAttributes import JSON_ATTR_PREFIX, SharedAttributes
from imswitch.imcontrol.controller.placement_service import PlacementService
from imswitch.imcontrol.model.placement_store import PlacementConfig, save_config
from imswitch.imcontrol.model.scan_frame import AxisGeometry, DisplayedScanGeometry, FrameGeometry

CHIP_TO_SCANNER = np.array([[0.1, 0.0, -40.0], [0.0, 0.1, 12.5], [0.0, 0.0, 1.0]])
# 40 columns along ScanX (fast, swept), 30 rows along ScanY (slow, stepped).
GEOMETRY = FrameGeometry(axes=(AxisGeometry("ScanX", 0.5, 40, -10.0), AxisGeometry("ScanY", 0.5, 30, 5.0)))
SCAN_STAGE = {   # what the scan controller records for that scan (fast: c - L/2 + s/2; slow: c - (N-1)/2 s)
    "ScanStage:target_device": ["ScanX", "ScanY"],
    "ScanStage:axis_length": [20.0, 15.0],
    "ScanStage:axis_step_size": [0.5, 0.5],
    "ScanStage:axis_centerpos": [-0.25, 12.25],
    "ScanStage:scan_axis_devices": ["ScanX", "ScanY"],
    "ScanStage:smooth_axes": [True, False],
}


class _Detectors(dict):
    def getAllDeviceNames(self):
        return list(self)


@pytest.fixture
def rig(tmp_path):
    camera = SimpleNamespace(isScanDriven=False, pixelSizeUm=[1.0, 0.1, 0.1], fullShape=(512, 512),
                             frameStart=(0, 0), binning=1)
    apd = SimpleNamespace(isScanDriven=True, pixelSizeUm=[1.0, 0.5, 0.5])
    save_config(PlacementConfig(reference="APD", scanner_axes=("ScanY", "ScanX"),
                                calibrations={"Camera": "cam_to_scan"}), "rig.json", folder=tmp_path)
    record = SpatialTransform(
        model=AffineTransform(CHIP_TO_SCANNER), units="um",
        source_context=AcquisitionContext(detector="Camera", image_shape=(512, 512), roi=(0, 0, 512, 512),
                                          binning=1),
        target_context=AcquisitionContext(detector="APD", extra={"axes": ["ScanY", "ScanX"]}))
    attrs = SharedAttributes()
    service = PlacementService(SimpleNamespace(detectors={}), _Detectors(Camera=camera, APD=apd), "rig.json",
                               attrs, folder=tmp_path, load_record={"cam_to_scan": record}.__getitem__)
    return SimpleNamespace(service=service, attrs=attrs, camera=camera)


def _file_attrs(shared, detector, **extra):
    """The flat attributes ImProcess reads from a recording of ``detector``."""
    flat = {":".join(key): value for key, value in dict(shared).items()}
    flat.update({"setup:hash": "abc123", "recording:detector_name": detector}, **extra)
    return flat


def test_a_camera_recording_reads_back_the_matrix_it_was_recorded_with(rig):
    rig.service.frameShown("APD", (30, 40), DisplayedScanGeometry(GEOMETRY, None, (30, 40)))
    rig.camera.frameStart = (100, 50)                       # (x, y), and 2x binning
    rig.camera.binning = 2
    rig.attrs[("Detector", "Camera", "ROI")] = [100, 50, 256, 256]
    rig.attrs[("Detector", "Camera", "Binning")] = 2
    rig.service.frameShown("Camera", (128, 128), None)
    placement, why = placement_from_attributes(_file_attrs(rig.attrs, "Camera"), (5, 128, 128))
    assert why == "" and placement.source == SOURCE_RECORDED and placement.status == "calibrated"
    assert placement.frame == "abc123/APD"
    live = rig.service.mapPoints([[10, 20]], "Camera")
    assert np.allclose(placement.as_array() @ [10, 20, 1], [*live[0], 1])


def test_a_point_scan_is_rebuilt_from_its_own_scan_and_relates_to_the_camera(rig):
    rig.service.frameShown("APD", (30, 40), DisplayedScanGeometry(GEOMETRY, None, (30, 40)))
    rig.service.frameShown("Camera", (512, 512), None)
    apd, why = placement_from_attributes(_file_attrs(rig.attrs, "APD", **SCAN_STAGE), (30, 40))
    assert why == "" and apd.source == SOURCE_REBUILT_SCAN and apd.status == "reference"
    camera, _ = placement_from_attributes(_file_attrs(rig.attrs, "Camera"), (512, 512))
    # The live service: camera pixel (100, 200) is APD pixel (-70, 85).
    assert np.allclose(camera.pixels_to(apd) @ [100, 200, 1], [-70.0, 85.0, 1.0])
    assert np.allclose(rig.service.mapPoints([[100, 200]], "Camera", "APD"), [[-70.0, 85.0]])


def test_a_camera_without_a_recorded_matrix_is_rebuilt_from_roi_and_binning(rig):
    rig.service.frameShown("Camera", (512, 512), None)
    attrs = _file_attrs(rig.attrs, "Camera", **{"Placement:Camera:pixel_to_sample": [], "Placement:Camera:grid": [],
                                                "Detector:Camera:ROI": [100, 50, 256, 256],
                                                "Detector:Camera:Binning": 2})
    placement, why = placement_from_attributes(attrs, (128, 128))
    assert why == "" and placement.source == SOURCE_REBUILT_CAMERA
    # pixel (0, 0) of a 2x binned frame at offset (y 50, x 100): chip (50.5, 100.5)
    assert np.allclose(placement.as_array() @ [0, 0, 1], CHIP_TO_SCANNER @ [50.5, 100.5, 1])


def test_json_encoded_values_are_read_like_plain_ones(rig):
    rig.service.frameShown("Camera", (512, 512), None)
    attrs = _file_attrs(rig.attrs, "Camera")
    attrs = {k: (JSON_ATTR_PREFIX + json.dumps(np.asarray(v).tolist()) if k.startswith("Placement:Camera:")
                 and isinstance(v, (list, np.ndarray)) else v) for k, v in attrs.items()}
    placement, why = placement_from_attributes(attrs, (512, 512))
    assert why == "" and np.allclose(placement.as_array(), CHIP_TO_SCANNER)


def test_a_roi_changed_after_the_matrix_was_written_is_not_trusted(rig):
    rig.service.frameShown("Camera", (512, 512), None)
    attrs = _file_attrs(rig.attrs, "Camera", **{"Detector:Camera:ROI": [100, 50, 512, 512],
                                                "Detector:Camera:Binning": 1})
    placement, why = placement_from_attributes(attrs, (512, 512))
    assert placement is None and "another camera frame" in why


@pytest.mark.parametrize("change, reason", [
    ({"setup:hash": None}, None),
    ({"recording:detector_name": "Nobody"}, "no placement for 'Nobody'"),
    ({"Placement:APD:sample_axes": [], "Placement:APD:native_axes": []}, "scanner axes"),
    ({"Placement:APD:native_frame": None}, "camera or a scanned detector"),
])
def test_what_a_recording_cannot_say_is_refused_with_the_reason(rig, change, reason):
    rig.service.frameShown("APD", (30, 40), DisplayedScanGeometry(GEOMETRY, None, (30, 40)))
    attrs = _file_attrs(rig.attrs, "APD", **SCAN_STAGE)
    for key, value in change.items():
        if value is None:
            attrs.pop(key, None)
        else:
            attrs[key] = value
    placement, why = placement_from_attributes(attrs, (30, 40))
    if reason is None:               # no setup: placed, but in no shared frame
        assert placement is not None and placement.frame == "" and "not overlaid" in placement.notes[-1]
        other, _ = placement_from_attributes(_file_attrs(rig.attrs, "APD", **SCAN_STAGE), (30, 40))
        assert not placement.related_to(other)
    else:
        assert placement is None and reason in why


# -- review fixes: real files, camera reference, stepped fast axis, derived data ------------------

def _scan_case(fast, slow, smooth_fast):
    """A non-square scan with an offset centre and a fast length that is not whole steps."""
    from imswitch.imcommon.model.scan_geometry import frame_geometry_from_scan, pixels_for_length_step as n

    analog = {"target_device": [fast, slow], "axis_length": [20.2, 15.0], "axis_step_size": [0.5, 0.5],
              "axis_centerpos": [3.3, -7.1]}
    info = {"axis_names": [fast, slow], "img_dims": [n(20.2, 0.5), n(15.0, 0.5)], "smooth_axes": [smooth_fast, False]}
    stage = {f"ScanStage:{k}": v for k, v in analog.items()}
    stage["ScanStage:scan_axis_devices"] = [fast, slow]          # no smooth_axes: nothing records it
    return frame_geometry_from_scan(analog, info), stage, (n(15.0, 0.5), n(20.2, 0.5))


@pytest.mark.parametrize("fast, slow, smooth", [("ScanX", "ScanY", True), ("ScanY", "ScanX", True),
                                                ("ScanX", "ScanY", False)])
def test_a_recorded_scan_is_placed_where_the_live_one_was_also_with_a_stepped_fast_axis(rig, fast, slow, smooth):
    rig.service._setupInfo.positioners = {fast: SimpleNamespace(managerProperties={"smoothScan": smooth}, axes=[])}
    geometry, stage, shape = _scan_case(fast, slow, smooth)
    rig.service.frameShown("APD", shape, DisplayedScanGeometry(geometry, None, shape))
    rig.service.frameShown("Camera", (512, 512), None)
    apd, why = placement_from_attributes(_file_attrs(rig.attrs, "APD", **stage), shape)
    assert apd is not None, why
    points = np.array([[0, 0], [shape[0] - 1, shape[1] - 1], [3, 17]], float)
    recorded = (apd.as_array() @ np.c_[points, np.ones(3)].T).T[:, :2]
    assert np.allclose(recorded, rig.service.mapPoints(points, "APD"))
    assert not any("does not state" in note for note in apd.notes)


def test_with_a_camera_reference_a_point_scan_recording_is_placed_too(rig):
    from imswitch.imcontrol.model.placement_store import PlacementConfig

    rig.service.setConfig(PlacementConfig(reference="Camera", scanner_axes=("ScanY", "ScanX"),
                                          calibrations={"APD": "cam_to_scan"}), save=False)
    rig.service.frameShown("APD", (30, 40), DisplayedScanGeometry(GEOMETRY, None, (30, 40)))
    rig.service.frameShown("Camera", (512, 512), None)
    apd, why = placement_from_attributes(_file_attrs(rig.attrs, "APD", **SCAN_STAGE), (30, 40))
    assert apd is not None, why
    assert np.allclose(apd.as_array() @ [5, 7, 1], [*rig.service.mapPoints([[5, 7]], "APD")[0], 1.0])


def test_a_cropped_image_is_not_given_the_recordings_matrix(rig):
    rig.service.frameShown("Camera", (512, 512), None)
    placement, why = placement_from_attributes(_file_attrs(rig.attrs, "Camera"), (500, 504))
    assert placement is None and "written for a 512 x 512 frame" in why
