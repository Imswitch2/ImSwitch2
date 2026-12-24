"""The running setup's placements: followed live, published for recordings.

Every recording carries the shared attributes, so ``Placement:<detector>:*``
there is what a file says about where each detector's pixels were.
"""

from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import AcquisitionContext, AffineTransform, SpatialTransform
from imswitch.imcommon.algorithms.transforms.placement import PlacementError
from imswitch.imcommon.model.SharedAttributes import SharedAttributes
from imswitch.imcontrol.controller.placement_service import PLACEMENT_CATEGORY, PlacementService
from imswitch.imcontrol.model.placement_store import PlacementConfig, save_config
from imswitch.imcontrol.model.scan_frame import AxisGeometry, DisplayedScanGeometry, FrameGeometry

CHIP_TO_SCANNER = np.array([[0.1, 0.0, -40.0], [0.0, 0.1, 12.5], [0.0, 0.0, 1.0]])
GEOMETRY = FrameGeometry(axes=(AxisGeometry("ScanX", 0.5, 40, -10.0), AxisGeometry("ScanY", 0.5, 30, 5.0)))


class _Detectors(dict):
    def getAllDeviceNames(self):
        return list(self)


def _record():
    return SpatialTransform(
        model=AffineTransform(CHIP_TO_SCANNER), units="um",
        source_context=AcquisitionContext(detector="Camera", image_shape=(512, 512), roi=(0, 0, 512, 512),
                                          binning=1),
        target_context=AcquisitionContext(detector="APD", extra={"axes": ["ScanY", "ScanX"]}))


@pytest.fixture
def rig(tmp_path):
    camera = SimpleNamespace(isScanDriven=False, pixelSizeUm=[1.0, 0.1, 0.1], fullShape=(512, 512),
                             frameStart=(0, 0), binning=1)
    apd = SimpleNamespace(isScanDriven=True, pixelSizeUm=[1.0, 0.5, 0.5])
    detectors = _Detectors(Camera=camera, APD=apd)
    setupInfo = SimpleNamespace(detectors={})
    save_config(PlacementConfig(reference="APD", scanner_axes=("ScanY", "ScanX"),
                                calibrations={"Camera": "cam_to_scan"}), "rig.json", folder=tmp_path)
    attrs = SharedAttributes()
    service = PlacementService(setupInfo, detectors, "rig.json", attrs, folder=tmp_path,
                               load_record={"cam_to_scan": _record()}.__getitem__)
    return SimpleNamespace(service=service, attrs=attrs, camera=camera)


def test_camera_and_point_detector_are_placed_from_what_they_show(rig):
    rig.service.frameShown("APD", (30, 40), DisplayedScanGeometry(GEOMETRY, None, (30, 40)))
    rig.service.frameShown("Camera", (512, 512), None)
    # Camera pixel (100, 200) is scanner (-30, 32.5) µm; APD pixel (rows Y, cols X) of that:
    # row = (-30 - 5) / 0.5 = -70, col = (32.5 + 10) / 0.5 = 85.
    assert np.allclose(rig.service.mapPoints([[100, 200]], "Camera"), [[-30.0, 32.5]])
    assert np.allclose(rig.service.mapPoints([[100, 200]], "Camera", "APD"), [[-70.0, 85.0]])


def test_a_placement_is_published_for_recordings(rig):
    rig.service.frameShown("Camera", (512, 512), None)
    attrs = dict(rig.attrs)
    assert attrs[(PLACEMENT_CATEGORY, "Camera", "status")] == "calibrated"
    assert attrs[(PLACEMENT_CATEGORY, "Camera", "calibration")] == "cam_to_scan"
    assert attrs[(PLACEMENT_CATEGORY, "Camera", "reference")] == "APD"
    assert np.allclose(attrs[(PLACEMENT_CATEGORY, "Camera", "pixel_to_sample")], CHIP_TO_SCANNER)


def test_a_new_roi_moves_the_camera_placement(rig):
    rig.service.frameShown("Camera", (512, 512), None)
    rig.camera.frameStart = (100, 50)          # (x, y)
    rig.attrs[("Detector", "Camera", "ROI")] = [100, 50, 256, 256]
    rig.service.frameShown("Camera", (256, 256), None)
    assert np.allclose(rig.service.mapPoints([[0, 0]], "Camera"), [[-35.0, 22.5]])


def test_a_binned_frame_is_placed_by_the_delivered_shape_and_binning(rig):
    rig.camera.binning = 2
    rig.service.frameShown("Camera", (256, 256), None)
    assert np.allclose(rig.service.mapPoints([[0, 0]], "Camera"), [[-39.95, 12.55]])


def test_a_scan_panel_without_geometry_leaves_the_detector_unplaced_and_says_why(rig):
    rig.service.frameShown("APD", (30, 40), None)
    assert rig.service.placement("APD") is None
    assert "publishes no scan geometry" in rig.service.problem("APD")
    attrs = dict(rig.attrs)
    # The calibration part is still known (the reference); the frame is not.
    assert attrs[(PLACEMENT_CATEGORY, "APD", "status")] == "reference"
    assert "publishes no scan geometry" in attrs[(PLACEMENT_CATEGORY, "APD", "error")]
    assert attrs[(PLACEMENT_CATEGORY, "APD", "pixel_to_sample")] == []
    with pytest.raises(PlacementError, match="no scan geometry"):
        rig.service.mapPoints([[0, 0]], "APD")


def test_the_relative_matrix_overlays_the_camera_on_the_reference(rig):
    rig.service.frameShown("APD", (30, 40), DisplayedScanGeometry(GEOMETRY, None, (30, 40)))
    rig.service.frameShown("Camera", (512, 512), None)
    relative = rig.service.relativeToReference("Camera")
    assert np.allclose(relative @ [100, 200, 1], [-70.0, 85.0, 1.0])
    assert rig.service.relativeToReference("APD") is None


def test_an_unreadable_configuration_is_reported_and_nothing_is_placed(tmp_path):
    path = tmp_path / "placement" / "rig.json"
    path.parent.mkdir(parents=True)
    path.write_text("not json")
    service = PlacementService(SimpleNamespace(detectors={}), _Detectors(), "rig.json", None, folder=tmp_path)
    assert "rig.json" in service.configError
    assert service.config == PlacementConfig()


def test_a_recording_gets_every_detectors_calibration_part_before_any_frame(rig):
    attrs = dict(rig.attrs)
    assert np.allclose(attrs[(PLACEMENT_CATEGORY, "Camera", "native_to_sample")], CHIP_TO_SCANNER)
    assert np.allclose(attrs[(PLACEMENT_CATEGORY, "APD", "native_to_sample")], np.eye(3))
    assert attrs[(PLACEMENT_CATEGORY, "APD", "sample_axes")] == ["ScanY", "ScanX"]


def test_a_point_detectors_pixels_are_not_recorded_from_the_live_frame(rig):
    # The recording's own scan geometry is its grid; the live frame may be of the scan before.
    rig.service.frameShown("APD", (30, 40), DisplayedScanGeometry(GEOMETRY, None, (30, 40)))
    assert dict(rig.attrs)[(PLACEMENT_CATEGORY, "APD", "pixel_to_sample")] == []
    assert rig.service.placement("APD") is not None          # live use is unaffected


def test_a_changed_pixel_size_reaches_the_reference_camera(tmp_path):
    camera = SimpleNamespace(isScanDriven=False, pixelSizeUm=[1.0, 0.1, 0.1], fullShape=(64, 64),
                             frameStart=(0, 0), binning=1)
    save_config(PlacementConfig(reference="Camera"), "rig.json", folder=tmp_path)
    attrs = SharedAttributes()
    service = PlacementService(SimpleNamespace(detectors={}), _Detectors(Camera=camera), "rig.json", attrs,
                               folder=tmp_path)
    service.frameShown("Camera", (64, 64), None)
    camera.pixelSizeUm = [1.0, 0.2, 0.2]
    attrs[("Detector", "Camera", "Pixel size")] = camera.pixelSizeUm
    assert np.allclose(service.mapPoints([[1, 1]], "Camera"), [[0.2, 0.2]])


def test_orientation_reads_the_format_2_display_fields():
    """Setup format 2 moved the display orientation out of managerProperties
    into DetectorInfo.displayRotation/displayFlipX/displayFlipY."""
    from imswitch.imcontrol.controller.placement_service import _orientation_of

    setup = SimpleNamespace(detectors={'cam': SimpleNamespace(
        displayRotation=90, displayFlipX=True, displayFlipY=False, managerProperties={})})
    o = _orientation_of(setup, 'cam')
    assert (o.rotation, o.flip_x, o.flip_y) == (90, True, False)
    o = _orientation_of(setup, 'missing')
    assert (o.rotation, o.flip_x, o.flip_y) == (0, False, False)
