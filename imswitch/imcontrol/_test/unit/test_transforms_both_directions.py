"""One calibration, both directions, in ImControl: the store keeps one file
per id and lists both frames (an inverse quality saved by an earlier version
is ignored), the engine applies the calibration from whichever side its
points are on and logs the same "from -> to" record either way, a polynomial
is used only inside its calibrated field in both directions (rows outside
are left out and counted, the rest go on), preflight maps ROI boxes either
way, the camera-grid check fires on the pixel side, the command line
predicts both ways, and the shipped pipelines and calibrations validate as
before."""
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

def test_one_file_per_id_both_frames_listed_and_no_inverse_quality_stored(tmp_path):
    reversed_record = _record().inverse()          # fitted scan -> camera
    saved = transform_store.save_record(reversed_record, "cam_to_scan", tmp_path, report="fit report")
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["cam_to_scan.json"]
    assert sorted(p.name for p in (tmp_path / "transforms").iterdir()) == ["cam_to_scan.json",
                                                                           "cam_to_scan_report.txt"]
    document = json.loads(saved["record"].read_text())
    assert "inverse" not in document["provenance"]
    assert "Inverse: exact" in saved["report"].read_text()
    entry = json.loads(saved["pipeline"].read_text())
    assert (entry["source_frame"], entry["target_frame"]) == (GALVO, CAMERA)
    [item] = transform_store.list_records(tmp_path)
    assert item["frames"] == "scanner:galvo ⇄ detector:Camera" and item["inverse"] == "Inverse: exact"


def test_a_polynomial_record_and_one_saved_by_the_earlier_version(tmp_path):
    rng = np.random.default_rng(0)
    source = rng.uniform(0, 63, (100, 2))
    model = PolynomialTransform.fit(source, 0.1 * source + 1e-4 * source ** 2, degree=2)
    saved = transform_store.save_record(_record(model), "poly", tmp_path)
    assert "inverse" not in json.loads(saved["record"].read_text()).get("provenance", {})
    # A record saved by fda6d5c3, with its measured round-trip error: loads, the key is ignored and not re-written.
    old = tmp_path / "transforms" / "old.json"
    record = SpatialTransform(model, CAMERA, GALVO, units="um", source_context=CAMERA_CONTEXT,
                              target_context=SCAN_CONTEXT,
                              provenance={"inverse": {"kind": "numerical", "worst_round_trip": 0.01, "unit": "px",
                                                      "worst_round_trip_target": 0.001, "target_unit": "um"}})
    io.save_json(old, record)
    loaded = transform_store.load_record(old)
    assert loaded.inverse_quality() == {"kind": "solved", "unit": "px",
                                        "domain": [model.domain_min.tolist(), model.domain_max.tolist()]}
    listed = {item["id"]: item for item in transform_store.list_records(tmp_path)}
    assert listed["old"]["inverse"] == "Inverse: exact inside the calibrated field (solved numerically)"
    resaved = transform_store.save_record(loaded, "again", tmp_path)
    assert "inverse" not in json.loads(resaved["record"].read_text()).get("provenance", {})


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
    # The same record whichever way it is stored.
    [event] = engine.log.events("transform-frames")
    assert event.step == "tf" and event.detail == {"transform": "cam2stage", "from": CAMERA, "to": STAGE}
    assert engine.log.events("transform-inverted") == []


def _polynomial_field_registry(stored):
    """A polynomial fitted camera px -> stage µm where the beads cover
    camera 30..60 px, stored either way round."""
    rng = np.random.default_rng(2)
    camera = rng.uniform(30.0, 60.0, (80, 2))
    model = PolynomialTransform.fit(camera, 0.5 * camera + 1e-3 * camera ** 2, degree=2)
    record = SpatialTransform(model, CAMERA, STAGE, units="um", source_context=CAMERA_CONTEXT,
                              target_context=SCAN_CONTEXT)
    return TransformRegistry([SpatialTransformRef.of(record if stored == "forward" else record.inverse(),
                                                     "cam2stage")])


@pytest.mark.parametrize("stored", ["forward", "inverse"])
def test_the_engine_uses_a_polynomial_only_inside_its_field_whichever_way_it_is_stored(stored):
    """A detection at (20, 20) px is outside the field (30..60 px): the row
    is left out and counted, in both directions alike; no move."""
    engine = Engine(_document(), source=ArrayFrameSource(_frames()), steps=FunctionStepRunner({"centroid": _centroid}),
                    actions=MockActions(), transforms=_polynomial_field_registry(stored), mode="validate",
                    clock=time.monotonic)
    engine.run()
    assert engine.log.events("step-failed", step="tf") == []
    [outside] = engine.log.events("transform-outside-field", step="tf")
    assert outside.detail["outside"] == 1 and outside.detail["total"] == 1
    assert all("no points" in e.detail["message"] for e in engine.log.events("would", step="mv"))


@pytest.mark.parametrize("stored", ["forward", "inverse"])
def test_a_mixed_batch_keeps_the_points_inside_the_field(stored):
    from imswitch.imcommon.model.smartpipeline import apply_transform
    from imswitch.imcommon.model.smartpipeline.transforms import subset_points
    from imswitch.imcontrol.model.smartpipeline.boxes import mappable_rows

    ref = _polynomial_field_registry(stored).get("cam2stage")
    applied = oriented(ref, CAMERA, STAGE).transform
    points = Points([[45.0, 45.0], [5.0, 5.0], [40.0, 50.0]], frame=CAMERA,
                    properties={"bbox_y0": [44.0, 4.0, 29.0], "bbox_x0": [44.0, 4.0, 49.0],
                                "bbox_y1": [46.0, 6.0, 41.0], "bbox_x1": [46.0, 6.0, 51.0]})
    keep = mappable_rows(points, applied, {})
    assert keep.tolist() == [True, False, False]          # row 3: centroid inside, a box corner outside
    moved = apply_transform(subset_points(points, keep), applied)
    assert moved.coordinates.shape == (1, 2)


def test_the_run_record_names_the_frames_whichever_way_it_is_stored():
    for stored in (ScaleFlip("cam2stage", STAGE, CAMERA, pixel_size=(2.0, 2.0)),
                   ScaleFlip("cam2stage", CAMERA, STAGE, pixel_size=(0.5, 0.5))):
        record = transform_record(oriented(stored, CAMERA, STAGE).transform)
        assert record == {"id": "cam2stage", "type": "scale-flip", "from": CAMERA, "to": STAGE}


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


@pytest.mark.parametrize("stored", ["forward", "inverse"])
def test_preflight_skips_an_roi_outside_a_polynomials_field_either_way(stored):
    rng = np.random.default_rng(1)
    source = rng.uniform(5, 58, (120, 2))
    model = PolynomialTransform.fit(source, 0.1 * source + 1e-4 * source ** 2, degree=2)
    record = SpatialTransform(model, CAMERA, GALVO, units="um", source_context=CAMERA_CONTEXT,
                              target_context=SCAN_CONTEXT)
    ref = SpatialTransformRef.of(record if stored == "forward" else record.inverse(), "poly")
    rows = [{"id": 1, "centroid": (900.0, 900.0), "bbox": (899.0, 899.0, 901.0, 901.0)},
            {"id": 2, "centroid": (30.0, 30.0), "bbox": (29.0, 29.0, 31.0, 31.0)}]
    classified = classify_rois(rows, ref, axes=["Y", "X"], params={}, steps={"Y": 0.1, "X": 0.1}, ranges={},
                               frame=CAMERA, want=GALVO)
    assert [c["status"] for c in classified] == ["skipped", "ok"]
    assert "calibrated field" in classified[0]["reason"]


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
        # Notes name the frames a calibration maps between; the same whichever way it is stored.
        reversed_registry = _shipped_registry(ScaleFlip("cam_to_scan", GALVO, CAMERA, pixel_size=(10.0, 10.0)))
        assert [str(n) for n in document.notes(actions=catalog(), transforms=registry)] == \
            [str(n) for n in document.notes(actions=catalog(), transforms=reversed_registry)], path.name


def test_a_shipped_pipeline_with_cam_to_scan_stored_the_other_way_round_validates_the_same():
    reversed_ = ScaleFlip("cam_to_scan", GALVO, CAMERA, pixel_size=(10.0, 10.0))
    registry = _shipped_registry(reversed_)
    document = SmartPipelineDocument.load(DEFAULTS / "smart_pipelines" / "roi_dff_triggered_apd_scan.json")
    assert [str(i) for i in document.validate(actions=catalog(), transforms=registry)] == []
    assert pipeline_notes(document.workflow, actions=catalog(), transforms=registry) == []   # not a calibration type
    # Before, the stored direction alone decided: this is what a pipeline was refused with.
    forward_only = oriented(reversed_, None, GALVO)
    assert forward_only.inverted and str(reversed_.target_frame) == CAMERA
