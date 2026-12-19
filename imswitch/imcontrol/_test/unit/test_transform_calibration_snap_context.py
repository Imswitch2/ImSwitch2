"""A snapped calibration image says where its pixels are.

Without the camera's ROI and binning, or the point detector's scan, a
calibration only holds for the exact image it was measured on; with them it
is placed at any later setting (``imcommon.algorithms.transforms.placement``).
"""

from types import SimpleNamespace

import numpy as np
import pytest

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


# ---- a point detector's snap is in scan µm, as its recording is --------------------

def _snapSource(display_transform=None, image=None, axes=("Y", "X")):
    from imswitch.imcontrol.controller.display_transform import DisplayTransform, apply_display_transform

    geometry = FrameGeometry(axes=(AxisGeometry("ScanX", 0.2, 50, -10.0), AxisGeometry("ScanY", 0.25, 40, 5.0)))
    transform = display_transform or DisplayTransform()
    raw = np.arange(40 * 50, dtype=float).reshape(40, 50) if image is None else image
    shown, _ = apply_display_transform(raw, None, transform)
    panel = _panel(SimpleNamespace(isScanDriven=True), DisplayedScanGeometry(geometry, transform, (40, 50)))
    panel._setupInfo = SimpleNamespace(positioners={
        "ScanX": SimpleNamespace(axes=[axes[1]]), "ScanY": SimpleNamespace(axes=[axes[0]])})
    panel._physicalScanOrder = lambda a: TransformCalibrationController._physicalScanOrder(panel, a)
    context = TransformCalibrationController._snapContext(panel, "Det", shown, (0.25, 0.2))
    return raw, TransformCalibrationController._scanSnapSource(panel, "Det", shown, context)


def test_a_point_detector_snap_maps_its_pixels_to_the_scan_positions():
    raw, source = _snapSource()
    assert source.world_frame == "scanner:galvo" and source.world_units == "um"
    assert source.world_axes == ("ScanY", "ScanX")          # the setup says which is Y
    np.testing.assert_array_equal(source.image, raw)
    # pixel (row 3, col 7): ScanY 5 + 3 * 0.25, ScanX -10 + 7 * 0.2
    np.testing.assert_allclose(source.pixel_to_world.map_points(np.array([[3.0, 7.0]]))[0], [5.75, -8.6])


def test_a_rotated_display_is_turned_back_before_the_scan_positions_apply():
    from imswitch.imcontrol.controller.display_transform import DisplayTransform

    raw, source = _snapSource(DisplayTransform(rotation=90, flip_x=True))
    np.testing.assert_array_equal(source.image, raw)


def test_a_camera_snap_stays_in_pixels():
    camera = SimpleNamespace(isScanDriven=False, frameStart=(0, 0), shape=(64, 64), binning=1, fullShape=(64, 64))
    panel = _panel(camera)
    context = _context(panel, np.zeros((64, 64)))
    assert TransformCalibrationController._scanSnapSource(panel, "Det", np.zeros((64, 64)), context) is None


# ---- Apply of a calibration in scan µm goes through the scan on screen -------------

def _onScreen(display_transform):
    """A panel whose 'Det' shows the 40 x 50 scan of ``_snapSource`` with
    ``display_transform``, at a layer scale of (0.25, 0.2)."""
    geometry = FrameGeometry(axes=(AxisGeometry("ScanX", 0.2, 50, -10.0), AxisGeometry("ScanY", 0.25, 40, 5.0)))
    displayed = DisplayedScanGeometry(geometry, display_transform, (40, 50))
    widget = SimpleNamespace(getScanGeometry=lambda name: displayed, liveLayerScale=lambda name: (0.25, 0.2))
    return SimpleNamespace(_imageWidget=widget)


def _micrometres(row, col):
    """(ScanY, ScanX) µm of raw pixel (row, col) of that scan."""
    return 5.0 + 0.25 * row, -10.0 + 0.2 * col


@pytest.mark.parametrize("rotation, flip_x", [(0, False), (90, True), (270, False)])
def test_scan_micrometres_land_on_the_displayed_pixel(rotation, flip_x):
    from imswitch.imcontrol.controller.display_transform import DisplayTransform, raw_to_display_point

    transform = DisplayTransform(rotation=rotation, flip_x=flip_x)
    context = SimpleNamespace(detector="Det", extra={"axes": ["ScanY", "ScanX"]})
    toPixels, scale = TransformCalibrationController._scanFrameToDisplayedPixels(
        _onScreen(transform), "scanner:galvo", context)
    assert scale == (0.25, 0.2)
    for row, col in ((0, 0), (3, 7), (39, 49)):
        y, x = _micrometres(row, col)
        shown = toPixels @ np.array([y, x, 1.0])
        np.testing.assert_allclose(shown[:2], raw_to_display_point(row, col, (40, 50), transform), atol=1e-9)


def test_a_side_in_pixels_is_left_alone_and_a_scan_without_a_frame_is_refused():
    context = SimpleNamespace(detector="Det", extra={})
    assert TransformCalibrationController._scanFrameToDisplayedPixels(
        _onScreen(None), "detector:Det", context) is None
    empty = SimpleNamespace(_imageWidget=SimpleNamespace(getScanGeometry=lambda n: None, liveLayerScale=lambda n: None))
    with pytest.raises(ValueError, match="shows a scan"):
        TransformCalibrationController._scanFrameToDisplayedPixels(empty, "scanner:galvo", context)
