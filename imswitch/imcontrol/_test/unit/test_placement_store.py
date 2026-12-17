"""The placement configuration of a setup and the placements it gives.

It is a file of the user folder (``calibrations/placement/<setup>.json``),
not of the setup file, so that choosing a calibration does not change the
setup's hash, the rig's identity in every recording.
"""

import json

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import AcquisitionContext, AffineTransform, SpatialTransform
from imswitch.imcommon.algorithms.transforms.placement import (
    STATUS_CALIBRATED,
    STATUS_REFERENCE,
    STATUS_UNCALIBRATED,
    CameraGrid,
    PlacementError,
)
from imswitch.imcontrol.model.placement_store import (
    DetectorFacts,
    PlacementConfig,
    PlacementConfigError,
    PlacementResolver,
    config_path,
    load_config,
    save_config,
)

CHIP_TO_SCANNER = np.array([[0.1, 0.0, -40.0], [0.0, 0.1, 12.5], [0.0, 0.0, 1.0]])
FACTS = {"APD": DetectorFacts(scan_driven=True), "Camera": DetectorFacts(pixel_size_um=(0.1, 0.1),
                                                                         full_shape=(512, 512)),
         "Camera2": DetectorFacts(pixel_size_um=(0.2, 0.2))}
GEOMETRY = {"axes": [{"device": "ScanX", "step_um": 0.5, "first_um": -10.0},
                     {"device": "ScanY", "step_um": 0.5, "first_um": 5.0}]}


def _record():
    return SpatialTransform(
        model=AffineTransform(CHIP_TO_SCANNER), units="um",
        source_context=AcquisitionContext(detector="Camera", image_shape=(512, 512), roi=(0, 0, 512, 512),
                                          binning=1),
        target_context=AcquisitionContext(detector="APD", extra={"axes": ["ScanY", "ScanX"]}))


def _resolver(**config):
    config = PlacementConfig(**{"reference": "APD", "calibrations": {"Camera": "cam_to_scan"}, **config})
    return PlacementResolver(config, FACTS, load_record={"cam_to_scan": _record()}.__getitem__)


def test_the_configuration_round_trips_through_its_file(tmp_path):
    config = PlacementConfig(reference="APD", scanner_axes=("ScanY", "ScanX"), calibrations={"Camera": "c1"})
    path = save_config(config, "my_rig.json", folder=tmp_path)
    assert path == tmp_path / "placement" / "my_rig.json" == config_path("my_rig.json", tmp_path)
    assert json.loads(path.read_text())["format"] == "imswitch.placement/1"
    assert load_config("my_rig.json", folder=tmp_path) == config


def test_a_setup_without_a_file_has_an_empty_configuration(tmp_path):
    assert load_config("other.json", folder=tmp_path) == PlacementConfig()


def test_an_unreadable_file_names_itself(tmp_path):
    path = config_path("bad.json", tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('{"format": "imswitch.placement/9"}')
    with pytest.raises(PlacementConfigError, match="bad.json.*unknown placement format"):
        load_config("bad.json", folder=tmp_path)


def test_the_scanner_reference_and_a_calibrated_camera_meet_in_scanner_um():
    resolver = _resolver(scanner_axes=("ScanY", "ScanX"))
    apd = resolver.place("APD", resolver.scan_grid(GEOMETRY))
    camera = resolver.place("Camera", CameraGrid.from_roi([128, 64, 256, 256], raw_shape=(128, 128), binning=2))
    assert apd.status == STATUS_REFERENCE and camera.status == STATUS_CALIBRATED
    # Camera binned pixel (0, 0) is chip (64.5, 128.5): scanner (-33.55, 25.35) µm (y, x).
    assert np.allclose(camera.map_to_sample([[0, 0]]), [[-33.55, 25.35]])
    # The same point in APD pixels, through the relative matrix the live view uses.
    relative = resolver.relative(camera, apd)
    assert np.allclose(apd.map_to_sample(relative[:2, :2] @ [0, 0] + relative[:2, 2]), [[-33.55, 25.35]])


def test_a_detector_without_a_calibration_is_placed_by_its_pixel_size_as_uncalibrated():
    placement = _resolver().place("Camera2", CameraGrid((10, 10)))
    assert placement.status == STATUS_UNCALIBRATED


def test_a_camera_reference_is_its_chip_in_micrometres():
    resolver = PlacementResolver(PlacementConfig(reference="Camera"), FACTS, load_record=lambda _id: None)
    assert np.allclose(resolver.reference_to_sample(), np.diag([0.1, 0.1, 1.0]))


def test_no_reference_is_refused_with_what_to_do():
    with pytest.raises(PlacementError, match="no reference detector"):
        PlacementResolver(PlacementConfig(), FACTS, load_record=lambda _id: None).place("Camera", CameraGrid((4, 4)))


def test_a_missing_calibration_record_is_named():
    resolver = PlacementResolver(PlacementConfig(reference="APD", calibrations={"Camera": "gone"}), FACTS,
                                 load_record=lambda _id: (_ for _ in ()).throw(FileNotFoundError("no such file")))
    with pytest.raises(PlacementError, match="'gone' cannot be read"):
        resolver.place("Camera", CameraGrid((4, 4)))


def test_records_are_loaded_once_until_reload():
    loads = []

    def load(calibration_id):
        loads.append(calibration_id)
        return _record()

    resolver = PlacementResolver(PlacementConfig(reference="APD", scanner_axes=("ScanY", "ScanX"),
                                                 calibrations={"Camera": "c"}), FACTS, load)
    for _ in range(3):
        resolver.place("Camera", CameraGrid((512, 512)))
    resolver.reload()
    resolver.place("Camera", CameraGrid((512, 512)))
    assert loads == ["c", "c"]


# -- one scanner frame per setup, in physical (Y, X) order -------------------------

def _bead_record():
    """The bead calibration's shape: camera px -> (GalvoY, GalvoX) µm, axes
    named as bead_calibration._physical_order writes them."""
    return SpatialTransform(
        model=AffineTransform(np.diag([0.1, 0.1, 1.0])), units="um",
        source_context=AcquisitionContext(detector="Cam", image_shape=(100, 100), roi=(0, 0, 100, 100), binning=1),
        target_context=AcquisitionContext(detector="APD", extra={"axes": ["GalvoY", "GalvoX"]}))


GALVO = {"axes": [{"device": "GalvoX", "step_um": 0.2, "first_um": 0.0},
                  {"device": "GalvoY", "step_um": 0.2, "first_um": 0.0}]}
GALVO_FACTS = {"APD": DetectorFacts(scan_driven=True), "Cam": DetectorFacts(pixel_size_um=(0.1, 0.1))}


def test_automatic_scanner_axes_follow_the_positioners_physical_axes_not_the_names():
    # The review's counterexample: camera pixel (10, 0) is GalvoY = 1 µm, which is APD pixel
    # (row 5, col 0) of a scan with GalvoX fast. Sorted names would give (0, 5).
    resolver = PlacementResolver(PlacementConfig(reference="APD", calibrations={"Cam": "beads"}), GALVO_FACTS,
                                 load_record={"beads": _bead_record()}.__getitem__,
                                 physical_axes={"GalvoX": "X", "GalvoY": "Y"})
    apd = resolver.place("APD", resolver.scan_grid(GALVO))
    cam = resolver.place("Cam", CameraGrid((100, 100)))
    assert resolver.scanner_axes() == ("GalvoY", "GalvoX")
    assert np.allclose(apd.map_from_sample(cam.map_to_sample([[10, 0]])), [[5.0, 0.0]])
    assert cam.conversion == "exact"


def test_scanner_axes_that_cannot_be_told_apart_refuse_instead_of_guessing():
    resolver = PlacementResolver(PlacementConfig(reference="APD", calibrations={"Cam": "beads"}), GALVO_FACTS,
                                 load_record={"beads": _bead_record()}.__getitem__, physical_axes={})
    with pytest.raises(PlacementError, match="name the scanner axes"):
        resolver.scan_grid(GALVO)
    with pytest.raises(PlacementError, match="name the scanner axes"):
        resolver.place("Cam", CameraGrid((100, 100)))


def test_a_camera_needs_the_setup_scanner_frame_not_its_records_order():
    # Before the reference has scanned, automatic axes are unknown: the camera is not placed
    # by its record's own axis order.
    resolver = PlacementResolver(PlacementConfig(reference="APD", calibrations={"Cam": "beads"}), GALVO_FACTS,
                                 load_record={"beads": _bead_record()}.__getitem__,
                                 physical_axes={"GalvoX": "X", "GalvoY": "Y"})
    with pytest.raises(PlacementError, match="Y and which is X"):
        resolver.place("Cam", CameraGrid((100, 100)))
    resolver.scan_grid(GALVO)
    assert resolver.place("Cam", CameraGrid((100, 100))).status == STATUS_CALIBRATED


def test_named_scanner_axes_win_and_a_scan_of_other_devices_is_refused():
    resolver = PlacementResolver(PlacementConfig(reference="APD", scanner_axes=("GalvoY", "GalvoX")), GALVO_FACTS,
                                 load_record=lambda _id: None)
    with pytest.raises(PlacementError, match="native frame"):
        resolver.scan_grid({"axes": [{"device": "GalvoX", "step_um": 0.2, "first_um": 0.0},
                                     {"device": "PiezoZ", "step_um": 0.2, "first_um": 0.0}]})


def test_the_calibration_part_needs_no_frame():
    resolver = PlacementResolver(PlacementConfig(reference="APD", scanner_axes=("GalvoY", "GalvoX"),
                                                 calibrations={"Cam": "beads"}), GALVO_FACTS,
                                 load_record={"beads": _bead_record()}.__getitem__)
    assert np.allclose(resolver.calibration_part("Cam").matrix(), np.diag([0.1, 0.1, 1.0]))
    assert np.allclose(resolver.calibration_part("APD").matrix(), np.eye(3))


def test_same_file_name_in_two_setup_subfolders_keeps_two_configs(tmp_path):
    from imswitch.imcontrol.model.placement_store import PlacementConfig, config_path, load_config, save_config
    a = config_path('rigA/setup.json', tmp_path)
    b = config_path('rigB/setup.json', tmp_path)
    assert a != b and a.parent.name == 'rigA'
    assert config_path('setup.json', tmp_path).name == 'setup.json'
    save_config(PlacementConfig(reference='cam'), 'rigA/setup.json', tmp_path)
    assert load_config('rigA/setup.json', tmp_path).reference == 'cam'
    assert load_config('rigB/setup.json', tmp_path).reference == ''
    assert '..' not in config_path('../../x.json', tmp_path).relative_to(tmp_path).parts
