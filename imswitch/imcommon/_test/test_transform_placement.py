"""Placements: a detector's pixels -> sample µm, at any ROI, binning or scan.

The contract that matters most is
:func:`test_a_calibration_measured_at_one_roi_places_the_camera_at_another`:
the calibration is measured once, on whatever image the camera delivered then,
and must still put every chip pixel at the same sample point after the ROI and
binning have changed. Everything else is the pieces it is built from.
"""

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import (
    AcquisitionContext,
    AffineTransform,
    PolynomialTransform,
    SpatialTransform,
)
from imswitch.imcommon.algorithms.transforms.placement import (
    CONVERSION_ASSUMED,
    CONVERSION_EXACT,
    STATUS_CALIBRATED,
    STATUS_REFERENCE,
    STATUS_UNCALIBRATED,
    CameraGrid,
    Orientation,
    PlacementError,
    ScanAxis,
    ScanGrid,
    calibration_to_reference,
    native_axes_of,
    place_detector,
)

#: The truth of the rig in these tests: camera chip pixels (unbinned, (row,
#: col)) -> scanner µm in ("ScanY", "ScanX") order. Rotated, scaled, shifted.
_ANGLE = np.deg2rad(7.0)
CHIP_TO_SCANNER = np.array([
    [0.11 * np.cos(_ANGLE), -0.11 * np.sin(_ANGLE), -40.0],
    [0.11 * np.sin(_ANGLE), 0.11 * np.cos(_ANGLE), 12.5],
    [0.0, 0.0, 1.0],
])
AXES = ("ScanY", "ScanX")


def _apply(matrix, points):
    points = np.asarray(points, dtype=np.float64)
    return points @ matrix[:2, :2].T + matrix[:2, 2]


def _record_on(grid: CameraGrid, *, roi, displayed=False, binning=True) -> SpatialTransform:
    """The calibration the panel would fit on ``grid``'s image: that image's
    pixels -> scanner µm, exactly (no noise). ``binning=False`` leaves the
    binning out of the record, as live snaps before this version did."""
    pixel_to_chip = grid.pixel_to_native(displayed=displayed)
    shape = grid.orientation.displayed_shape(grid.raw_shape) if displayed else grid.raw_shape
    extra = {"display_transform": grid.orientation.to_dict()} if displayed else {}
    return SpatialTransform(
        model=AffineTransform(CHIP_TO_SCANNER @ pixel_to_chip),
        source_frame="detector:Camera", target_frame="scanner:galvo", units="um",
        source_context=AcquisitionContext(detector="Camera", image_shape=shape, roi=roi,
                                          binning=grid.binning if binning else None, extra=extra),
        target_context=AcquisitionContext(detector="APD", extra={"axes": list(AXES)}),
    )


def test_an_unbinned_full_chip_frame_is_its_own_chip():
    grid = CameraGrid((100, 200))
    assert np.allclose(grid.pixel_to_native(), np.eye(3))


def test_roi_offset_and_binning_put_a_binned_pixel_at_the_centre_of_its_chip_pixels():
    # ROI [x0=30, y0=10, ...], binning 2: binned pixel (0, 0) covers chip rows
    # 10..11 and columns 30..31, so its centre is at (10.5, 30.5).
    grid = CameraGrid.from_roi([30, 10, 64, 32], raw_shape=(16, 32), binning=2)
    chip = _apply(grid.pixel_to_native(), [[0, 0], [1, 3]])
    assert np.allclose(chip, [[10.5, 30.5], [12.5, 36.5]])


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("flip_x", [False, True])
@pytest.mark.parametrize("flip_y", [False, True])
def test_displayed_pixels_reach_the_same_chip_pixel_as_the_raw_ones(rotation, flip_x, flip_y):
    orientation = Orientation(rotation, flip_x, flip_y)
    grid = CameraGrid((5, 8), (3.0, 4.0), 1, orientation)
    raw = np.array([[0, 0], [4, 7], [2, 5]], dtype=float)
    displayed = _apply(orientation.raw_to_display((5, 8)), raw)
    # The displayed frame's pixels are a permutation of the raw ones.
    shape = orientation.displayed_shape((5, 8))
    assert np.all(displayed >= 0) and np.all(displayed <= np.array(shape) - 1)
    assert np.allclose(_apply(grid.pixel_to_native(displayed=True), displayed), _apply(grid.pixel_to_native(), raw))


def test_a_scan_pixel_is_at_first_plus_index_times_step_of_its_axis():
    grid = ScanGrid(row_axis=ScanAxis("ScanY", -5.0, 0.1), col_axis=ScanAxis("ScanX", 2.0, 0.05), native_axes=AXES)
    assert np.allclose(_apply(grid.pixel_to_native(), [[0, 0], [10, 20]]), [[-5.0, 2.0], [-4.0, 3.0]])


def test_exchanging_fast_and_slow_axes_keeps_the_native_frame():
    normal = ScanGrid(ScanAxis("ScanY", -5.0, 0.1), ScanAxis("ScanX", 2.0, 0.05), AXES)
    # Fast axis now Y: the image is transposed; pixel (j, i) of it is pixel (i, j) of the other.
    swapped = ScanGrid(ScanAxis("ScanX", 2.0, 0.05), ScanAxis("ScanY", -5.0, 0.1), AXES)
    assert np.allclose(_apply(swapped.pixel_to_native(), [[20, 10]]), _apply(normal.pixel_to_native(), [[10, 20]]))


def test_a_scan_grid_from_a_live_frame_geometry_lists_the_fast_axis_first():
    geometry = {"axes": [{"device": "ScanX", "step_um": 0.05, "count": 40, "first_um": 2.0},
                         {"device": "ScanY", "step_um": 0.1, "count": 30, "first_um": -5.0}]}
    grid = ScanGrid.from_geometry(geometry, AXES)
    assert grid.row_axis.device == "ScanY" and grid.col_axis.device == "ScanX"


def test_a_scan_of_other_devices_than_the_native_frame_is_refused():
    with pytest.raises(PlacementError, match="native frame"):
        ScanGrid(ScanAxis("ScanZ", 0.0, 0.1), ScanAxis("ScanX", 0.0, 0.1), AXES)


def test_a_calibration_measured_at_one_roi_places_the_camera_at_another():
    calibrated_on = CameraGrid.from_roi([100, 40, 400, 300], raw_shape=(150, 200), binning=2)
    record = _record_on(calibrated_on, roi=[100, 40, 400, 300])
    now = CameraGrid.from_roi([0, 0, 2048, 2048], raw_shape=(512, 512), binning=4)
    placement = place_detector("Camera", now, reference="APD", reference_to_sample=np.eye(3), calibration=record,
                               native_axes=AXES)
    assert placement.status == STATUS_CALIBRATED
    pixels = np.array([[0, 0], [511, 511], [100, 30]], dtype=float)
    expected = _apply(CHIP_TO_SCANNER, _apply(now.pixel_to_native(), pixels))
    assert np.allclose(placement.map_to_sample(pixels), expected)
    assert np.allclose(placement.map_from_sample(expected), pixels)


def test_a_calibration_snapped_from_the_rotated_live_view_places_the_raw_frames():
    orientation = Orientation(90, flip_x=True)
    calibrated_on = CameraGrid.from_roi([0, 0, 640, 480], raw_shape=(480, 640), orientation=orientation)
    record = _record_on(calibrated_on, roi=[0, 0, 640, 480], displayed=True)
    now = CameraGrid.from_roi([64, 32, 128, 96], raw_shape=(96, 128))
    placement = place_detector("Camera", now, reference="APD", reference_to_sample=np.eye(3), calibration=record,
                               native_axes=AXES)
    pixels = np.array([[0, 0], [95, 127]], dtype=float)
    assert np.allclose(placement.map_to_sample(pixels), _apply(CHIP_TO_SCANNER, _apply(now.pixel_to_native(), pixels)))


def test_a_calibration_stored_the_other_way_round_is_used_inverted():
    grid = CameraGrid((200, 300))
    record = _record_on(grid, roi=[0, 0, 300, 200]).inverse()
    native = calibration_to_reference(record, "Camera", "APD", native_axes=AXES)
    assert native.conversion == CONVERSION_EXACT
    assert np.allclose(native.model.as_matrix(), CHIP_TO_SCANNER)


def test_a_record_naming_its_scanner_axes_in_the_other_order_is_reordered():
    grid = CameraGrid((200, 300))
    record = _record_on(grid, roi=[0, 0, 300, 200])
    swap = np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    reordered = SpatialTransform(model=AffineTransform(swap @ record.model.as_matrix()),
                                 source_frame=record.source_frame, target_frame=record.target_frame, units="um",
                                 source_context=record.source_context,
                                 target_context=AcquisitionContext(detector="APD", extra={"axes": ["ScanX", "ScanY"]}))
    assert np.allclose(calibration_to_reference(reordered, "Camera", "APD", native_axes=AXES).model.as_matrix(),
                       CHIP_TO_SCANNER)


def test_a_record_without_the_image_it_was_measured_on_is_refused_with_the_way_out():
    record = SpatialTransform(model=AffineTransform(CHIP_TO_SCANNER), units="um",
                              source_context=AcquisitionContext(detector="Camera"),
                              target_context=AcquisitionContext(detector="APD"))
    with pytest.raises(PlacementError, match="recalibrate"):
        calibration_to_reference(record, "Camera", "APD", native_axes=AXES)


def test_a_record_between_other_detectors_is_refused():
    record = _record_on(CameraGrid((10, 10)), roi=[0, 0, 10, 10])
    with pytest.raises(PlacementError, match="not 'Camera2'"):
        calibration_to_reference(record, "Camera2", "APD", native_axes=AXES)


def test_the_scanner_reference_is_placed_by_its_scan_alone():
    grid = ScanGrid(ScanAxis("ScanY", -5.0, 0.1), ScanAxis("ScanX", 2.0, 0.05), AXES)
    placement = place_detector("APD", grid, reference="APD", reference_to_sample=np.eye(3))
    assert placement.status == STATUS_REFERENCE
    assert np.allclose(placement.matrix(), grid.pixel_to_native())


def test_a_camera_reference_is_its_chip_times_its_pixel_size():
    grid = CameraGrid.from_roi([10, 20, 100, 100], raw_shape=(100, 100))
    placement = place_detector("Camera", grid, reference="Camera", reference_to_sample=np.diag([0.1, 0.1, 1.0]))
    assert np.allclose(placement.map_to_sample([[0, 0]]), [[2.0, 1.0]])


def test_an_uncalibrated_camera_is_placed_by_its_pixel_size_and_says_so():
    placement = place_detector("Camera", CameraGrid((10, 10), binning=2), reference="APD",
                               reference_to_sample=np.eye(3), native_pixel_size_um=(0.2, 0.2))
    assert placement.status == STATUS_UNCALIBRATED
    assert np.allclose(placement.map_to_sample([[1, 1]]) - placement.map_to_sample([[0, 0]]), [[0.4, 0.4]])
    with pytest.raises(PlacementError, match="no pixel size"):
        place_detector("Camera", CameraGrid((10, 10)), reference="APD", reference_to_sample=np.eye(3))


def test_a_polynomial_calibration_places_points_but_has_no_matrix():
    rng = np.random.default_rng(0)
    chip = rng.uniform(0, 500, size=(60, 2))
    scanner = _apply(CHIP_TO_SCANNER, chip) + 1e-6 * chip ** 2
    model = PolynomialTransform.fit(chip, scanner, degree=2)
    record = SpatialTransform(model=model, units="um",
                              source_context=AcquisitionContext(detector="Camera", image_shape=(500, 500),
                                                                roi=(0, 0, 500, 500), binning=1),
                              target_context=AcquisitionContext(detector="APD", extra={"axes": list(AXES)}))
    placement = place_detector("Camera", CameraGrid((500, 500)), reference="APD", reference_to_sample=np.eye(3),
                               calibration=record, native_axes=AXES)
    assert placement.matrix() is None
    assert np.allclose(placement.map_to_sample(chip[:5]), model.map_points(chip[:5]))
    assert placement.to_dict()["pixel_to_sample"] is None


def test_a_placement_record_is_plain_data():
    placement = place_detector("Camera", CameraGrid((10, 10)), reference="APD", reference_to_sample=np.eye(3),
                               calibration=_record_on(CameraGrid((10, 10)), roi=[0, 0, 10, 10]),
                               calibration_id="cam_to_scan",
                               native_axes=AXES)
    data = placement.to_dict()
    assert data["calibration"] == "cam_to_scan" and data["status"] == STATUS_CALIBRATED
    assert data["conversion"] == CONVERSION_EXACT
    assert np.allclose(np.asarray(data["pixel_to_sample"]), CHIP_TO_SCANNER)


def test_a_live_snap_of_the_full_chip_without_roi_or_binning_is_used_as_assumed():
    record = _record_on(CameraGrid((480, 640), orientation=Orientation(90)), roi=None, displayed=True, binning=False)
    native = calibration_to_reference(record, "Camera", "APD", native_axes=AXES, full_shapes={"Camera": (480, 640)})
    assert native.conversion == CONVERSION_ASSUMED and "full chip" in native.notes[0]
    assert np.allclose(native.model.as_matrix(), CHIP_TO_SCANNER)


def test_a_live_snap_of_a_cropped_frame_without_roi_is_refused_with_recalibrate():
    record = _record_on(CameraGrid((100, 100)), roi=None, binning=False)
    with pytest.raises(PlacementError, match="recalibrate with this version"):
        calibration_to_reference(record, "Camera", "APD", native_axes=AXES, full_shapes={"Camera": (2048, 2048)})


def test_a_snap_of_a_point_detector_without_its_scan_is_refused():
    record = SpatialTransform(model=AffineTransform(np.eye(3)), units="px",
                              source_context=AcquisitionContext(detector="Camera", image_shape=(10, 10),
                                                                roi=(0, 0, 10, 10), binning=1),
                              target_context=AcquisitionContext(detector="APD", image_shape=(50, 50)))
    with pytest.raises(PlacementError, match="no scan geometry"):
        calibration_to_reference(record, "Camera", "APD", native_axes=AXES, scan_detectors=("APD",))


def test_a_point_detector_snap_with_its_scan_lands_in_scanner_um():
    geometry = {"axes": [{"device": "ScanX", "step_um": 0.2, "first_um": -10.0},
                         {"device": "ScanY", "step_um": 0.2, "first_um": 5.0}]}
    scan_px_to_um = ScanGrid.from_geometry(geometry, AXES).pixel_to_native()
    chip_to_scan_px = np.linalg.inv(scan_px_to_um) @ CHIP_TO_SCANNER
    record = SpatialTransform(model=AffineTransform(chip_to_scan_px), units="px",
                              source_context=AcquisitionContext(detector="Camera", image_shape=(10, 10),
                                                                roi=(0, 0, 10, 10), binning=1),
                              target_context=AcquisitionContext(detector="APD", image_shape=(50, 50),
                                                                extra={"scan_geometry": geometry}))
    native = calibration_to_reference(record, "Camera", "APD", native_axes=AXES, scan_detectors=("APD",))
    assert native.conversion == CONVERSION_EXACT
    assert np.allclose(native.model.as_matrix(), CHIP_TO_SCANNER)


def test_a_record_not_naming_its_scanner_axes_is_assumed_in_the_native_order():
    record = _record_on(CameraGrid((10, 10)), roi=[0, 0, 10, 10])
    unnamed = SpatialTransform(model=record.model, units="um", source_context=record.source_context,
                               target_context=AcquisitionContext(detector="APD"))
    assert calibration_to_reference(unnamed, "Camera", "APD", native_axes=AXES).conversion == CONVERSION_ASSUMED


def test_the_scanner_frame_is_the_sorted_device_pair():
    assert native_axes_of(["ScanY", "ScanX"]) == ("ScanX", "ScanY")
    assert ScanGrid.from_geometry({"axes": [{"device": "ScanY", "step_um": 1, "first_um": 0},
                                            {"device": "ScanX", "step_um": 1, "first_um": 0}]}).native_axes == (
        "ScanX", "ScanY")


def test_a_virtual_mock_axis_is_not_placeable():
    with pytest.raises(PlacementError, match="re-zeroed"):
        ScanGrid(ScanAxis("mockX", 0.0, 0.1), ScanAxis("ScanY", 0.0, 0.1), ("ScanY", "mockX"))
