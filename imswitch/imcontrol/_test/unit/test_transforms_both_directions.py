"""One calibration, both directions, in ImControl: the store keeps one file
per id and lists both frames with the inverse's quality (an old record gets
it lazily), the engine applies the inverse when the points are in the
calibration's target frame and logs it, preflight maps ROI boxes either way,
the camera-grid check fires on the pixel side of an inverted calibration, the
command line predicts both ways, and the shipped pipelines and calibrations
validate as before."""
import json
import time
from pathlib import Path

import numpy as np
import pytest

import imswitch
from imswitch.imcommon.algorithms.transforms import (
    AcquisitionContext,
    AffineTransform,
    PolynomialTransform,
    SpatialTransform,
    io,
)
from imswitch.imcommon.model.smartpipeline import (
    Action,
    FrameIdentity,
    Gate,
    Live,
    PipelineSettings,
    Points,
    ScaleFlip,
    SmartPipelineDocument,
    SpatialTransformRef,
    Transform,
    TransformRegistry,
    oriented,
    pipeline_notes,
)
from imswitch.imcommon.model.smartpipeline.transforms import OneToOne
from imswitch.imcommon.model.workflow.steps import Process, Workflow
from imswitch.imcontrol.model import bead_calibration as bc
from imswitch.imcontrol.model import transform_store
from imswitch.imcontrol.model.smartpipeline import Engine
from imswitch.imcontrol.model.smartpipeline.boxes import map_boxes, transform_record
from imswitch.imcontrol.model.smartpipeline.calibrations import identity_problems, load_calibrations
from imswitch.imcontrol.model.smartpipeline.catalog import catalog
from imswitch.imcontrol.model.smartpipeline.mock import ArrayFrameSource, FunctionStepRunner, MockActions
from imswitch.imcontrol.model.smartpipeline.preflight import classify_rois

CAMERA = "detector:Camera"
STAGE = "stage:XY"
GALVO = "scanner:galvo"
DEFAULTS = Path(imswitch.__file__).parent / "_data" / "user_defaults"

CAMERA_CONTEXT = AcquisitionContext(detector="Camera", image_shape=(64, 64), roi=(0, 0, 64, 64), binning=1,
                                    pixel_size_um=(0.1, 0.1))
SCAN_CONTEXT = AcquisitionContext(detector="APD", extra={"axes": ["Y", "X"], "units": "um"})
LINEAR = AffineTransform.from_linear_offset(0.1 * np.array([[0.0, 1.0], [-1.0, 0.0]]), [2.0, 5.0])


def _record(model=LINEAR):
    return SpatialTransform(model, CAMERA, GALVO, units="um", source_context=CAMERA_CONTEXT,
                            target_context=SCAN_CONTEXT, provenance={"estimator": model.kind})


# -- the store ---------------------------------------------------------------------

def test_one_file_per_id_both_frames_listed_and_the_inverse_quality_stored(tmp_path):
    reversed_record = _record().inverse()          # fitted scan -> camera
    saved = transform_store.save_record(reversed_record, "cam_to_scan", tmp_path, report="fit report")
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["cam_to_scan.json"]
    assert sorted(p.name for p in (tmp_path / "transforms").iterdir()) == ["cam_to_scan.json",
                                                                           "cam_to_scan_report.txt"]
    document = json.loads(saved["record"].read_text())
    assert document["provenance"]["inverse"] == {"kind": "exact"}
    assert "Inverse: exact" in saved["report"].read_text()
    entry = json.loads(saved["pipeline"].read_text())
    assert (entry["source_frame"], entry["target_frame"]) == (GALVO, CAMERA)
    [item] = transform_store.list_records(tmp_path)
    assert item["frames"] == "scanner:galvo ⇄ detector:Camera" and item["inverse"] == "Inverse: exact"


def test_a_polynomial_records_round_trip_error_is_stored_and_an_old_record_gets_it_lazily(tmp_path):
    rng = np.random.default_rng(0)
    source = rng.uniform(0, 63, (100, 2))
    model = PolynomialTransform.fit(source, 0.1 * source + 1e-4 * source ** 2, degree=2)
    saved = transform_store.save_record(_record(model), "poly", tmp_path)
    stored = json.loads(saved["record"].read_text())["provenance"]["inverse"]
    assert stored["kind"] == "numerical" and stored["unit"] == "px" and stored["target_unit"] == "um"
    assert stored["worst_round_trip"] < 0.05
    # An older record, saved before the key existed, still loads and is measured when asked.
    old = tmp_path / "transforms" / "old.json"
    io.save_json(old, _record(model))
    assert "inverse" not in json.loads(old.read_text())["provenance"]
    loaded = transform_store.load_record(old)
    assert loaded.inverse_quality()["kind"] == "numerical"
    listed = {item["id"]: item for item in transform_store.list_records(tmp_path)}
    assert listed["old"]["inverse"].startswith("Inverse: numerical, worst round-trip error ")


# -- the camera-grid check on the right side -----------------------------------------

def test_the_camera_grid_check_fires_on_the_pixel_side_of_an_inverted_calibration():
    forward = SpatialTransformRef.of(_record(), "cam_to_scan")
    inverse = forward.inverse()
    good = FrameIdentity((64, 64))
    other = FrameIdentity((32, 64), binning=(2, 2))
    assert identity_problems(forward, good, frame=CAMERA) == [] and identity_problems(inverse, good, frame=CAMERA) == []
    assert identity_problems(forward, other, frame=CAMERA)
    problems = identity_problems(inverse, other, frame=CAMERA)            # the camera grid is its output
    assert problems and "calibrated on another grid" in problems[0] and "binning (1, 1) -> (2, 2)" in problems[0]
    assert identity_problems(inverse, other) == problems                  # no frame named: the side with a grid
    assert identity_problems(inverse, other, frame="detector:APD") == []  # another detector's grid: not this one
    assert inverse.calibrated_on is None and inverse.target_calibrated_on == forward.calibrated_on


# -- the engine ------------------------------------------------------------------------

def _centroid(inputs, params, state):
    image = inputs[0]
    yy, xx = np.nonzero(image > 50)
    if not len(yy):
        return Points(np.zeros((0, 2)), frame=CAMERA)
    return Points([[yy.mean(), xx.mean()]], frame=CAMERA)


def _frames():
    image = np.zeros((64, 64), np.float32)
    image[17:24, 17:24] = 100.0
    return [image]


def _document():
    document = SmartPipelineDocument(Workflow("p", [
        Live("cam", detector="Camera"),
        Process("c", "centroid", {"frame": CAMERA}, inputs=["cam"]),
        Gate("g", "condition", inputs=["c"]),
        Transform("tf", "cam2stage", inputs=["g"]),
        Action("mv", "move-to", {"positioner": "XY", "frame": STAGE}, inputs=["tf"]),
    ]))
    document.settings = PipelineSettings(roles={"scouting": "widefield", "idle": "off"})
    return document


@pytest.mark.parametrize("stored", ["forward", "inverse"])
def test_the_engine_applies_the_inverse_when_the_calibration_is_stored_the_other_way(stored):
    forward = ScaleFlip("cam2stage", CAMERA, STAGE, pixel_size=(0.5, 0.5))
    registry = TransformRegistry([forward if stored == "forward" else forward.inverse()])
    engine = Engine(_document(), source=ArrayFrameSource(_frames()), steps=FunctionStepRunner({"centroid": _centroid}),
                    actions=MockActions(), transforms=registry, mode="validate", clock=time.monotonic)
    summary = engine.run()
    assert summary.ok
    would = engine.log.events("would", step="mv")
    assert [e.detail["message"] for e in would] == [f"would move-to XY to (y=10.000, x=10.000) in {STAGE}"]
    inverted = engine.log.events("transform-inverted")
    if stored == "forward":
        assert inverted == []
    else:
        [event] = inverted
        assert event.step == "tf" and event.detail["transform"] == "cam2stage"
        assert event.detail["direction"] == "detector:Camera → stage:XY"
        assert "uses 'cam2stage' inverted" in event.detail["note"]


def test_the_engine_does_not_extrapolate_a_numerical_inverse():
    """Stored stage µm -> camera px as a polynomial fitted where the camera
    sees 30..60 px; a detection at (20, 20) px is outside: the step fails
    for that tick with the reason (as a bad point fails it), no move."""
    rng = np.random.default_rng(2)
    stage = rng.uniform(15.0, 30.0, (80, 2))
    model = PolynomialTransform.fit(stage, 2.0 * stage + 1e-3 * stage ** 2, degree=2)
    record = SpatialTransform(model, STAGE, CAMERA, units="px", source_context=SCAN_CONTEXT,
                              target_context=CAMERA_CONTEXT)
    registry = TransformRegistry([SpatialTransformRef.of(record, "cam2stage")])
    engine = Engine(_document(), source=ArrayFrameSource(_frames()), steps=FunctionStepRunner({"centroid": _centroid}),
                    actions=MockActions(), transforms=registry, mode="validate", clock=time.monotonic)
    engine.run()
    [failed] = engine.log.events("step-failed", step="tf")
    assert "not extrapolated" in failed.detail["error"]
    assert engine.log.events("would", step="mv") == []


def test_the_run_record_of_an_inverted_transform_says_so():
    stored = ScaleFlip("cam2stage", STAGE, CAMERA, pixel_size=(2.0, 2.0))
    orientation = oriented(stored, CAMERA, STAGE)
    record = transform_record(orientation.transform, inverted=orientation.inverted)
    assert record["id"] == "cam2stage" and record["inverted"] is True
    assert record["direction"] == "detector:Camera -> stage:XY"
    assert "inverted" not in transform_record(stored)


# -- preflight: boxes both ways ------------------------------------------------------

ROWS = [{"id": 1, "centroid": (20.0, 30.0), "bbox": (15.0, 25.0, 25.0, 35.0)},
        {"id": 2, "centroid": (40.0, 10.0), "bbox": (38.0, 8.0, 42.0, 12.0)}]


@pytest.mark.parametrize("stored", ["forward", "inverse"])
def test_preflight_maps_roi_boxes_in_either_direction(stored):
    forward = SpatialTransformRef.of(_record(), "cam_to_scan")
    transform = forward if stored == "forward" else forward.inverse()
    classified = classify_rois(ROWS, transform, axes=["Y", "X"], params={}, steps={"Y": 0.1, "X": 0.1},
                               ranges={}, frame=CAMERA, want=GALVO)
    assert [c["status"] for c in classified] == ["ok", "ok"]
    centre = classified[0]["centre_um"]
    expected = LINEAR.map_points([[20.0, 30.0]])[0]
    assert centre["Y"] == pytest.approx(expected[0], abs=0.06) and centre["X"] == pytest.approx(expected[1], abs=0.06)
    assert classified[0]["size_um"]["Y"] == pytest.approx(1.0, abs=0.11)


def test_boxes_map_through_the_inverse_too():
    stored = ScaleFlip("cal", GALVO, CAMERA, pixel_size=(10.0, 10.0))     # fitted scan -> camera
    applied = oriented(stored, CAMERA, GALVO).transform
    source = Points([[20.0, 30.0]], frame=CAMERA, properties={"bbox_y0": [15.0], "bbox_x0": [25.0],
                                                             "bbox_y1": [25.0], "bbox_x1": [35.0]})
    moved = Points(applied.apply(source.coordinates), frame=GALVO, properties=dict(source.properties))
    map_boxes(source, moved, applied, {})
    assert [moved.properties[k][0] for k in ("bbox_y0", "bbox_x0", "bbox_y1", "bbox_x1")] == \
        pytest.approx([1.5, 2.5, 2.5, 3.5])


def test_a_numerical_inverse_refuses_points_outside_the_calibrated_field_in_preflight():
    rng = np.random.default_rng(1)
    source = rng.uniform(5, 58, (120, 2))
    model = PolynomialTransform.fit(source, 0.1 * source + 1e-4 * source ** 2, degree=2)
    record = SpatialTransform(model, GALVO, CAMERA, units="px", source_context=SCAN_CONTEXT,
                              target_context=CAMERA_CONTEXT)
    with pytest.raises(Exception, match="not extrapolated"):
        # Stored µm -> px; the step needs px -> µm (fitted inverse); a far ROI is refused, not extrapolated.
        classify_rois([{"id": 1, "centroid": (900.0, 900.0), "bbox": (899.0, 899.0, 901.0, 901.0)}],
                      SpatialTransformRef.of(record, "poly"), axes=["Y", "X"], params={}, steps={"Y": 0.1, "X": 0.1},
                      ranges={}, frame=CAMERA, want=GALVO)


# -- command line -------------------------------------------------------------------

def test_predict_works_in_both_directions(tmp_path, capsys):
    transform_store.save_record(_record(), "cam_to_scan", tmp_path)
    assert bc.main(["predict", "cam_to_scan", "20", "30", "--folder", str(tmp_path)]) == 0
    there = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    np.testing.assert_allclose([there["Y"], there["X"]], LINEAR.map_points([[20.0, 30.0]])[0])
    assert bc.main(["predict", "cam_to_scan", str(there["Y"]), str(there["X"]), "--inverse",
                    "--folder", str(tmp_path)]) == 0
    back = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert back == pytest.approx({"row": 20.0, "col": 30.0})
    assert bc.main(["predict", "cam_to_scan", str(there["Y"]), str(there["X"]), "--from", GALVO,
                    "--folder", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == pytest.approx({"row": 20.0, "col": 30.0})
    assert bc.main(["predict", "cam_to_scan", "1", "2", "--from", "stage:XY", "--folder", str(tmp_path)]) == 3
    # A calibration fitted scan -> camera: ROW COL are still camera pixels, --inverse still from the scan.
    transform_store.save_record(_record().inverse(), "fitted_from_scan", tmp_path)
    assert bc.main(["predict", "fitted_from_scan", "20", "30", "--folder", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == pytest.approx(there)
    assert bc.main(["predict", "fitted_from_scan", str(there["Y"]), str(there["X"]), "--inverse",
                    "--folder", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == pytest.approx({"row": 20.0, "col": 30.0})


# -- the shipped files ----------------------------------------------------------------

def _shipped_registry(cam_to_scan):
    registry = load_calibrations(DEFAULTS / "calibrations")
    registry.register(OneToOne())
    registry.register(cam_to_scan)
    return registry


def test_the_shipped_pipelines_and_calibrations_validate_unchanged():
    registry = _shipped_registry(ScaleFlip("cam_to_scan", CAMERA, GALVO, pixel_size=(0.1, 0.1)))
    assert {"apd_scan_geometry", "camera_to_mock_xy"} <= set(registry.ids())
    for path in sorted((DEFAULTS / "smart_pipelines").glob("*.json")):
        document = SmartPipelineDocument.load(path)
        assert [str(i) for i in document.validate(actions=catalog(), transforms=registry)] == [], path.name
        assert document.notes(actions=catalog(), transforms=registry) == [], path.name   # as stored: no note


def test_a_shipped_pipeline_with_cam_to_scan_fitted_the_other_way_round_validates_with_a_note():
    reversed_ = ScaleFlip("cam_to_scan", GALVO, CAMERA, pixel_size=(10.0, 10.0))
    registry = _shipped_registry(reversed_)
    document = SmartPipelineDocument.load(DEFAULTS / "smart_pipelines" / "roi_dff_triggered_apd_scan.json")
    assert [str(i) for i in document.validate(actions=catalog(), transforms=registry)] == []
    notes = [str(n) for n in pipeline_notes(document.workflow, actions=catalog(), transforms=registry)]
    assert notes == ["tf: 'tf' uses 'cam_to_scan' inverted (detector:Camera → scanner:galvo)"]
    # Before, the stored direction alone decided: this is what a pipeline was refused with.
    forward_only = oriented(reversed_, None, GALVO)
    assert forward_only.inverted and str(reversed_.target_frame) == CAMERA
