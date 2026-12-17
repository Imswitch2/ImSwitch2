"""Live overlay of placed detectors on the reference, through the one
registration path the live view has."""

from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import AcquisitionContext, AffineTransform, SpatialTransform
from imswitch.imcommon.model.SharedAttributes import SharedAttributes
from imswitch.imcontrol.controller.placement_overlay import PlacementOverlay
from imswitch.imcontrol.controller.placement_service import PlacementService
from imswitch.imcontrol.model.placement_store import PlacementConfig, save_config
from imswitch.imcontrol.model.scan_frame import AxisGeometry, DisplayedScanGeometry, FrameGeometry

CHIP_TO_SCANNER = np.array([[0.1, 0.0, -40.0], [0.0, 0.1, 12.5], [0.0, 0.0, 1.0]])
GEOMETRY = FrameGeometry(axes=(AxisGeometry("ScanX", 0.5, 40, -10.0), AxisGeometry("ScanY", 0.5, 30, 5.0)))


class _Detectors(dict):
    def getAllDeviceNames(self):
        return list(self)


class _Widget:
    """The registration API of ImageWidget, without napari."""

    def __init__(self):
        self.registrations = {}
        self.scales = {"APD": (0.5, 0.5), "Camera": (0.1, 0.1)}

    def setLiveSourceRegistration(self, name, matrix, target_scale=None):
        self.registrations[name] = (np.array(matrix, dtype=float), target_scale)

    def clearLiveSourceRegistration(self, name):
        self.registrations.pop(name, None)

    def liveSourceRegistration(self, name):
        entry = self.registrations.get(name)
        return None if entry is None else entry[0].copy()

    def liveLayerScale(self, name):
        return self.scales.get(name)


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
    detectors = _Detectors(Camera=camera, APD=SimpleNamespace(isScanDriven=True, pixelSizeUm=[1, 0.5, 0.5]))
    save_config(PlacementConfig(reference="APD", scanner_axes=("ScanY", "ScanX"),
                                calibrations={"Camera": "cam_to_scan"}), "rig.json", folder=tmp_path)
    attrs = SharedAttributes()
    service = PlacementService(SimpleNamespace(detectors={}), detectors, "rig.json", attrs, folder=tmp_path,
                               load_record={"cam_to_scan": _record()}.__getitem__)
    widget = _Widget()
    overlay = PlacementOverlay(service, widget)
    service.frameShown("APD", (30, 40), DisplayedScanGeometry(GEOMETRY, None, (30, 40)))
    service.frameShown("Camera", (512, 512), None)
    return SimpleNamespace(service=service, widget=widget, overlay=overlay, camera=camera, attrs=attrs)


def test_nothing_is_overlaid_until_it_is_turned_on(rig):
    assert rig.widget.registrations == {}


def test_turned_on_the_camera_is_drawn_over_the_scan_in_its_pixels(rig):
    rig.overlay.setEnabled(True)
    matrix, target_scale = rig.widget.registrations["Camera"]
    assert np.allclose(matrix @ [100, 200, 1], [-70.0, 85.0, 1.0])
    assert target_scale == (0.5, 0.5)
    assert "APD" not in rig.widget.registrations


def test_the_overlay_follows_a_new_camera_roi(rig):
    rig.overlay.setEnabled(True)
    rig.camera.frameStart = (100, 50)
    rig.service.frameShown("Camera", (256, 256), None)
    matrix, _ = rig.widget.registrations["Camera"]
    # Camera pixel (0, 0) is now chip (50, 100): scanner (-35, 22.5) -> APD (-80, 65).
    assert np.allclose(matrix @ [0, 0, 1], [-80.0, 65.0, 1.0])


def test_turning_it_off_removes_only_what_it_set(rig):
    rig.overlay.setEnabled(True)
    rig.overlay.setEnabled(False)
    assert rig.widget.registrations == {}


def test_it_steps_back_when_the_calibration_panel_applies_its_own(rig):
    rig.overlay.setEnabled(True)
    rig.widget.setLiveSourceRegistration("Camera", np.eye(3))       # the panel's Apply
    rig.service.refresh()
    assert np.allclose(rig.widget.registrations["Camera"][0], np.eye(3))
    assert any("Transform Calibration panel" in line for line in rig.overlay.notes())
    rig.overlay.setEnabled(False)
    assert "Camera" in rig.widget.registrations                      # not its to remove


def test_a_detector_that_cannot_be_placed_is_listed_with_why(rig):
    rig.overlay.setEnabled(True)
    rig.camera.frameStart = "not a position"                         # its grid cannot be read
    rig.service.frameShown("Camera", (256, 256), None)
    assert "Camera" not in rig.widget.registrations
    assert any(line.startswith("Camera:") for line in rig.overlay.notes())


def test_it_does_not_overwrite_a_registration_it_did_not_make(rig):
    rig.widget.setLiveSourceRegistration("Camera", np.eye(3))       # the panel applied first
    rig.overlay.setEnabled(True)
    assert np.allclose(rig.widget.registrations["Camera"][0], np.eye(3))
    assert any("Transform Calibration panel" in line for line in rig.overlay.notes())


def test_a_detector_that_becomes_the_reference_shows_its_own_view_again(rig):
    rig.overlay.setEnabled(True)
    assert "Camera" in rig.widget.registrations
    rig.service.setConfig(PlacementConfig(reference="Camera", scanner_axes=("ScanY", "ScanX"),
                                          calibrations={"APD": "cam_to_scan"}), save=False)
    assert "Camera" not in rig.widget.registrations
