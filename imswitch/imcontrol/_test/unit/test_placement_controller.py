"""The Detector placement window and the Transforms menu's overlay, driven
through their controller, offscreen, on the real placement service."""

from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import AcquisitionContext, AffineTransform, SpatialTransform
from imswitch.imcommon.model.SharedAttributes import SharedAttributes
from imswitch.imcontrol.controller.controllers.PlacementController import PlacementController
from imswitch.imcontrol.controller.placement_service import PlacementService
from imswitch.imcontrol.model import transform_store
from imswitch.imcontrol.model.placement_store import PlacementConfig, load_config, save_config
from imswitch.imcontrol.model.scan_frame import AxisGeometry, DisplayedScanGeometry, FrameGeometry
from imswitch.imcontrol.view.widgets.PlacementWidget import PlacementWidget

from .test_placement_overlay import _Detectors, _Widget

CHIP_TO_SCANNER = np.array([[0.1, 0.0, -40.0], [0.0, 0.1, 12.5], [0.0, 0.0, 1.0]])
GEOMETRY = FrameGeometry(axes=(AxisGeometry("ScanX", 0.5, 40, -10.0), AxisGeometry("ScanY", 0.5, 30, 5.0)))


def _record():
    return SpatialTransform(
        model=AffineTransform(CHIP_TO_SCANNER), units="um",
        source_context=AcquisitionContext(detector="Camera", image_shape=(512, 512), roi=(0, 0, 512, 512),
                                          binning=1),
        target_context=AcquisitionContext(detector="APD", extra={"axes": ["ScanY", "ScanX"]}))


def _build(tmp_path, qtbot, monkeypatch, *, service=True, config=None, imageWidget=None, apdGeometry=True):
    monkeypatch.setattr(transform_store, "list_records",
                        lambda folder=None: [{"id": "cam_to_scan", "frames": "Camera ⇄ APD"}, {"id": "broken", "error": "x"}])
    camera = SimpleNamespace(isScanDriven=False, pixelSizeUm=[1.0, 0.1, 0.1], fullShape=(512, 512),
                             frameStart=(0, 0), binning=1)
    detectors = _Detectors(Camera=camera, APD=SimpleNamespace(isScanDriven=True, pixelSizeUm=[1, 0.5, 0.5]))
    save_config(config or PlacementConfig(reference="APD", scanner_axes=("ScanY", "ScanX"),
                                          calibrations={"Camera": "cam_to_scan"}), "rig.json", folder=tmp_path)
    placement = PlacementService(SimpleNamespace(detectors={}), detectors, "rig.json", SharedAttributes(),
                                 folder=tmp_path, load_record={"cam_to_scan": _record()}.__getitem__
                                 ) if service else None
    widget = PlacementWidget(None)
    qtbot.addWidget(widget)
    controller = PlacementController(
        SimpleNamespace(detectors={}), SimpleNamespace(placement=placement), None,
        widget=widget, factory=None, moduleCommChannel=None, imageWidget=imageWidget)
    if placement is not None:
        # A scan panel that publishes no frame geometry never shows any.
        placement.frameShown("APD", (30, 40),
                             DisplayedScanGeometry(GEOMETRY, None, (30, 40)) if apdGeometry else None)
        placement.frameShown("Camera", (512, 512), None)
    controller.refresh()
    return SimpleNamespace(controller=controller, widget=widget, service=placement, folder=tmp_path)


@pytest.fixture
def rig(tmp_path, qtbot, monkeypatch):
    return _build(tmp_path, qtbot, monkeypatch)


@pytest.fixture
def rigWithoutGeometry(tmp_path, qtbot, monkeypatch):
    return _build(tmp_path, qtbot, monkeypatch, apdGeometry=False)


def _row(rig, name):
    return next(r for r in rig.controller.rows() if r["detector"] == name)


def _cell(rig, row, column):
    return rig.widget.table.item(row, column).text()


def test_rows_say_reference_calibrated_and_how_sure(rig):
    assert _row(rig, "APD")["status"] == "reference"
    camera = _row(rig, "Camera")
    assert (camera["status"], camera["conversion"], camera["calibration"]) == ("calibrated", "exact", "cam_to_scan")
    # what the window shows: the records offered (the unreadable one is not), the rows, the reference
    assert rig.widget.table.rowCount() == 2
    assert rig.widget.values()["calibrations"] == {"Camera": "cam_to_scan"}
    assert rig.widget.values()["reference"] == "APD"
    combo = rig.widget.table.cellWidget(0, 1)
    assert [combo.itemText(i) for i in range(combo.count())] == ["(none)", "cam_to_scan"]
    assert _cell(rig, 0, 2) == "calibrated" and _cell(rig, 0, 3) == "exact"
    assert _cell(rig, 1, 2) == "reference"


def test_a_detector_without_calibration_says_it_is_placed_by_pixel_size_only(tmp_path, qtbot, monkeypatch):
    rig = _build(tmp_path, qtbot, monkeypatch, config=PlacementConfig(reference="APD", scanner_axes=("ScanY", "ScanX")))
    assert "placed by pixel size only" in _row(rig, "Camera")["status"]
    assert _row(rig, "Camera")["status"].startswith("uncalibrated")


def test_a_point_detector_with_no_geometry_shows_why(rigWithoutGeometry):
    rig = rigWithoutGeometry
    row = _row(rig, "APD")
    assert row["status"] == "reference"
    assert "publishes no scan geometry" in row["notes"]
    assert "publishes no scan geometry" in _cell(rig, 1, 4)


def test_rows_follow_the_service_without_losing_an_unsaved_choice(rig):
    rig.widget.table.cellWidget(0, 1).setCurrentIndex(0)       # (none), not saved
    rig.service.frameShown("Camera", (256, 256), None)         # sigPlacementsChanged
    assert rig.widget.values()["calibrations"] == {}


def test_save_writes_the_config_through_the_service(rig):
    rig.widget.referenceCombo.setCurrentIndex(rig.widget.referenceCombo.findData("Camera"))
    rig.widget.axisRowEdit.setText("ScanX")
    rig.widget.axisColEdit.setText("ScanY")
    rig.widget.table.cellWidget(0, 1).setCurrentIndex(0)
    rig.widget.saveButton.click()
    saved = load_config("rig.json", rig.folder)
    assert (saved.reference, saved.scanner_axes, saved.calibrations) == ("Camera", ("ScanX", "ScanY"), {})
    assert rig.service.config.reference == "Camera"
    assert rig.widget.statusLabel.text().startswith("Saved.")
    assert _row(rig, "Camera")["status"] == "reference"


def test_save_refuses_one_scanner_axis(rig):
    rig.widget.axisRowEdit.setText("ScanX")
    rig.widget.axisColEdit.setText("")
    rig.widget.saveButton.click()
    assert load_config("rig.json", rig.folder).scanner_axes == ("ScanY", "ScanX")
    assert "both scanner axes" in rig.widget.statusLabel.text()


def test_reload_reads_the_file_again(rig):
    save_config(PlacementConfig(reference="Camera"), "rig.json", folder=rig.folder)
    rig.widget.reloadButton.click()
    assert rig.service.config.reference == "Camera"
    assert rig.widget.referenceCombo.currentData() == "Camera"


def test_an_unreadable_placement_file_is_said_plainly(tmp_path, qtbot, monkeypatch):
    rig = _build(tmp_path, qtbot, monkeypatch)
    (tmp_path / "placement").mkdir(exist_ok=True)
    from imswitch.imcontrol.model.placement_store import config_path
    config_path("rig.json", tmp_path).write_text("{not json", encoding="utf-8")
    rig.widget.reloadButton.click()
    assert "not read" in rig.widget.statusLabel.text()


def test_without_a_service_the_window_says_so_and_the_api_raises(tmp_path, qtbot, monkeypatch):
    rig = _build(tmp_path, qtbot, monkeypatch, service=False)
    assert "not available" in rig.widget.statusLabel.text()
    assert not rig.widget.saveButton.isEnabled()
    rig.widget.sigSaveRequested.emit({"reference": "", "scannerAxes": ["", ""], "calibrations": {}})
    assert "not available" in rig.widget.statusLabel.text()
    for call in (lambda: rig.controller.getDetectorPlacement("Camera"),
                 lambda: rig.controller.mapDetectorPoints([[0, 0]], "Camera"),
                 lambda: rig.controller.setDetectorOverlay(True)):
        with pytest.raises(RuntimeError, match="not available"):
            call()


# -- overlay ---------------------------------------------------------------------


def test_the_overlay_is_built_when_first_turned_on_and_its_notes_are_shown(tmp_path, qtbot, monkeypatch):
    image = _Widget()
    rig = _build(tmp_path, qtbot, monkeypatch, imageWidget=image)
    changes = []
    rig.controller.sigOverlayChanged.connect(changes.append)
    assert rig.controller._overlay is None and image.registrations == {}
    assert rig.controller.setOverlay(True) == []
    assert rig.controller.overlayEnabled
    matrix, _ = image.registrations["Camera"]
    assert np.allclose(matrix @ [100, 200, 1], [-70.0, 85.0, 1.0])
    assert rig.widget.statusLabel.text().startswith("Overlay on.")
    rig.controller.setOverlay(False)
    assert image.registrations == {} and not rig.controller.overlayEnabled
    assert changes == [True, False]


def test_overlay_notes_reach_the_status_label(tmp_path, qtbot, monkeypatch):
    image = _Widget()
    rig = _build(tmp_path, qtbot, monkeypatch, imageWidget=image)
    rig.controller.setOverlay(True)
    rig.service.frameShown("Camera", (512, 512), None)
    image.scales.pop("APD")
    rig.service.refresh()
    assert "shows no image yet" in rig.widget.statusLabel.text()


def test_the_overlay_without_an_image_panel_stays_off_and_says_why(rig):
    notes = rig.controller.setDetectorOverlay(True)
    assert not rig.controller.overlayEnabled
    assert "no Image panel" in notes[0] and "no Image panel" in rig.widget.statusLabel.text()


# -- scripting API -----------------------------------------------------------------


def test_get_detector_placement_is_the_placement_plus_a_problem(rig):
    camera = rig.controller.getDetectorPlacement("Camera")
    assert (camera["status"], camera["calibration"], camera["conversion"], camera["problem"]) == (
        "calibrated", "cam_to_scan", "exact", "")
    assert np.allclose(camera["pixel_to_sample"], CHIP_TO_SCANNER)
    assert rig.controller.getDetectorPlacement("APD")["status"] == "reference"


def test_get_detector_placement_of_an_unplaced_detector_gives_the_problem(rigWithoutGeometry):
    rig = rigWithoutGeometry
    apd = rig.controller.getDetectorPlacement("APD")
    assert apd["status"] == "unplaced" and apd["pixel_to_sample"] is None
    assert "publishes no scan geometry" in apd["problem"]
    with pytest.raises(ValueError, match="No detector 'Nope'"):
        rig.controller.getDetectorPlacement("Nope")


def test_map_detector_points_to_the_other_detector_or_to_the_sample(rig):
    assert np.allclose(rig.controller.mapDetectorPoints([[100, 200]], "Camera"), [[-30.0, 32.5]])
    assert np.allclose(rig.controller.mapDetectorPoints([(100, 200)], "Camera", "APD"), [[-70.0, 85.0]])
    assert isinstance(rig.controller.mapDetectorPoints([[0, 0]], "Camera"), list)


def test_map_detector_points_raises_with_the_problem_when_unplaced(rigWithoutGeometry):
    rig = rigWithoutGeometry
    with pytest.raises(ValueError, match="no scan geometry"):
        rig.controller.mapDetectorPoints([[0, 0]], "Camera", "APD")
    with pytest.raises(ValueError, match="no scan geometry"):
        rig.controller.mapDetectorPoints([[0, 0]], "APD")
    with pytest.raises(ValueError, match="No detector"):
        rig.controller.mapDetectorPoints([[0, 0]], "Camera", "Nope")


def test_set_detector_overlay_returns_the_notes(tmp_path, qtbot, monkeypatch):
    image = _Widget()
    rig = _build(tmp_path, qtbot, monkeypatch, imageWidget=image)
    assert rig.controller.setDetectorOverlay(True) == []
    image.scales.pop("APD")
    rig.service.refresh()
    assert "shows no image yet" in rig.controller.setDetectorOverlay(True)[0]
    assert rig.controller.setDetectorOverlay(False) == []


def test_one_frame_without_geometry_keeps_the_last_placement(rig):
    # A scan-driven manager withholds the geometry of a frame read while its storage was swapped.
    rig.service.frameShown("APD", (30, 40), None)
    assert rig.controller.getDetectorPlacement("APD")["problem"] == ""
