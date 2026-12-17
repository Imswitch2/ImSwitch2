"""A snapped calibration image says where its pixels are.

Without the camera's ROI and binning, or the point detector's scan, a
calibration only holds for the exact image it was measured on; with them it
is placed at any later setting (``imcommon.algorithms.transforms.placement``).
"""

from types import SimpleNamespace

import numpy as np

from imswitch.imcommon.algorithms.transforms.placement import (
    CONVERSION_EXACT,
    calibration_to_reference,
)
from imswitch.imcommon.algorithms.transforms import AffineTransform, SpatialTransform
from imswitch.imcontrol.controller.controllers.TransformCalibrationController import TransformCalibrationController
from imswitch.imcontrol.model.scan_frame import AxisGeometry, DisplayedScanGeometry, FrameGeometry


def _panel(manager, scan_geometry=None):
    widget = SimpleNamespace(getScanGeometry=lambda name: scan_geometry)
    return SimpleNamespace(
        _master=SimpleNamespace(detectorsManager={"Det": manager}),
        _imageWidget=widget,
        _displayTransformDict=lambda name: {"rotation": 0, "flip_x": False, "flip_y": False},
    )


def _context(panel, image, scale=(0.1, 0.1)):
    return TransformCalibrationController._snapContext(panel, "Det", image, scale)


def test_a_camera_snap_records_roi_binning_and_full_chip():
    camera = SimpleNamespace(isScanDriven=False, frameStart=(30, 10), shape=(64, 32), binning=2,
                             fullShape=(2048, 1024))
    context = _context(_panel(camera), np.zeros((16, 32)))
    assert context.roi == (30, 10, 64, 32)
    assert context.binning == 2
    assert context.extra["full_shape"] == [1024, 2048]
    assert context.image_shape == (16, 32)


def test_a_point_detector_snap_records_the_scan_of_the_frame_shown():
    geometry = FrameGeometry(axes=(AxisGeometry("ScanX", 0.2, 50, -10.0), AxisGeometry("ScanY", 0.2, 40, 5.0)))
    shown = DisplayedScanGeometry(geometry, display_transform=None, raw_shape=(40, 50))
    apd = SimpleNamespace(isScanDriven=True)
    context = _context(_panel(apd, shown), np.zeros((40, 50)))
    assert context.extra["scan_geometry"]["axes"][0]["device"] == "ScanX"
    assert context.roi is None and context.binning is None


def test_a_calibration_between_two_snaps_is_placed_exactly():
    camera = SimpleNamespace(isScanDriven=False, frameStart=(0, 0), shape=(64, 64), binning=1, fullShape=(64, 64))
    geometry = FrameGeometry(axes=(AxisGeometry("ScanX", 0.2, 50, -10.0), AxisGeometry("ScanY", 0.2, 40, 5.0)))
    source = _context(_panel(camera), np.zeros((64, 64)))
    target = _context(_panel(SimpleNamespace(isScanDriven=True), DisplayedScanGeometry(geometry, None, (40, 50))),
                      np.zeros((40, 50)))
    source = source.__class__(**{**source.__dict__, "detector": "Camera"})
    target = target.__class__(**{**target.__dict__, "detector": "APD"})
    record = SpatialTransform(model=AffineTransform(np.eye(3)), units="px", source_context=source,
                              target_context=target)
    native = calibration_to_reference(record, "Camera", "APD", native_axes=("ScanX", "ScanY"),
                                      scan_detectors=("APD",))
    assert native.conversion == CONVERSION_EXACT
