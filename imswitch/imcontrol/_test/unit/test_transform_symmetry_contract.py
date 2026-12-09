"""The symmetry contract: a transform is ONE object connecting two frames,
and it behaves the same used from either side.

For every transform type -- the transform module's models (identity, 90°
rotation, affine, composed, polynomial) through the record wrapper (``SpatialTransformRef``), and the
pipeline's own types (``ScaleFlip`` absolute and relative, ``Polynomial3``
with a field, ``ScanGeometry``) -- the same operations are run from side A
and from side B and must give mirror-image results: points map and the
round trips close (A -> B -> A and B -> A -> B), boxes follow the rule their
corners imply, points outside a calibrated field are flagged / refused the
same way with the same words, the camera-grid check fires the same way,
units and axes follow the frame, serialisation round-trips, and the log
record names "from -> to" with nothing else that depends on how the
calibration is stored.

What cannot be symmetric is listed in :data:`EXCEPTIONS`, with why. A new
transform type fails :func:`test_every_type_is_covered` until it has a case
here (or a documented exception).
"""
import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import (
    AcquisitionContext,
    AffineTransform,
    ComposedTransform,
    IdentityTransform,
    PolynomialTransform,
    Rotation90Transform,
    SpatialTransform,
    model_kinds,
)
from imswitch.imcommon.model.smartpipeline import (
    CoordinateError,
    Frame,
    FrameIdentity,
    Points,
    Polynomial3,
    ScaleFlip,
    ScanGeometry,
    SpatialTransformRef,
    apply_transform,
    oriented,
    transform_from_dict,
)
from imswitch.imcommon.model.smartpipeline import transforms as pipeline_transforms
from imswitch.imcommon.model.smartpipeline.transforms import apply_masked, subset_points
from imswitch.imcontrol.model.smartpipeline.boxes import mappable_rows, transform_record
from imswitch.imcontrol.model.smartpipeline.calibrations import identity_problems

CAMERA = "detector:Camera"
GALVO = "scanner:galvo"
SHAPE = (512, 512)
GRID = {"shape": [512, 512], "binning": [1, 1], "offset": [0, 0], "axis_order": "yx"}
CAMERA_CONTEXT = AcquisitionContext(detector="Camera", image_shape=SHAPE, roi=(0, 0, 512, 512), binning=1,
                                    pixel_size_um=(0.05, 0.05))
SCAN_CONTEXT = AcquisitionContext(detector="APD", extra={"axes": ["Y", "X"], "units": "um"})

#: What cannot be symmetric, and why. Nothing else may be.
EXCEPTIONS = {
    "polynomial3 without a field": (
        "A legacy EtSTED polynomial entry that records no calibrated_on: it has no field, so used from its "
        "source side it maps every point (as it always did) and it cannot be used from its target side -- "
        "there is no field to find there, and a polynomial is not extrapolated. Its message says so and how "
        "to get a calibration with a field (recalibrate, or add calibrated_on)."),
}


def _rng(seed=0):
    return np.random.default_rng(seed)


def _poly(degree):
    rng = _rng(degree)
    source = rng.uniform(10, 501, (300, 2))
    c = source - 256.0
    target = 0.05 * (c * (1 + 0.02 * (c ** 2).sum(1, keepdims=True) / 256.0 ** 2)) + [3.0, -2.0]
    return PolynomialTransform.fit(source, target, degree=degree)


def _record_case(model, *, field_limited=False):
    record = SpatialTransform(model, CAMERA, GALVO, units="um", source_context=CAMERA_CONTEXT,
                              target_context=SCAN_CONTEXT)
    return {"transform": SpatialTransformRef.of(record, "cal"), "a": CAMERA, "b": GALVO, "context": {},
            "field_limited": field_limited, "grid_frame": CAMERA, "a_units": "px", "b_units": "um",
            "b_axes": ("Y", "X")}


def _polynomial3():
    a = np.zeros(20)
    a[7], a[9], a[18], a[19] = 0.05, -12.0, 0.05, 7.0
    a[[0, 1, 10, 11]] = 1e-9
    a[[4, 5, 14, 15]] = 2e-7
    return Polynomial3("cal", CAMERA, GALVO, tuple(a), columns="yx", calibrated_on=GRID)


def _scan_frame():
    frame = Frame(np.zeros((512, 512)), "APD", 0, 0.0)
    frame.metadata["geometry"] = {"axes": [{"device": "X", "step_um": 0.05, "count": 512, "first_um": -12.0},
                                           {"device": "Y", "step_um": 0.05, "count": 512, "first_um": 4.0}]}
    return frame


CASES = {
    "identity": lambda: _record_case(IdentityTransform(2)),
    "rotation90": lambda: _record_case(Rotation90Transform(k=1, input_shape=SHAPE)),
    "affine": lambda: _record_case(AffineTransform.from_linear_offset([[0.051, 0.004], [-0.002, 0.049]],
                                                                      [3.0, -2.0])),
    "composed": lambda: _record_case(ComposedTransform([_poly(2), AffineTransform.translation([1.0, 1.0])]),
                                     field_limited=True),
    "polynomial 3": lambda: _record_case(_poly(3), field_limited=True),
    "scale-flip": lambda: {"transform": ScaleFlip("cal", CAMERA, GALVO, pixel_size=(0.05, 0.04), origin=(3, 4),
                                                  swap_xy=True, invert=(True, False), offset=(1.0, 2.0),
                                                  calibrated_on=GRID),
                           "a": CAMERA, "b": GALVO, "context": {}, "field_limited": False, "grid_frame": CAMERA},
    "scale-flip relative": lambda: {"transform": ScaleFlip("cal", CAMERA, GALVO, pixel_size=(0.05, 0.05),
                                                           origin=(256, 256), relative=True),
                                    "a": CAMERA, "b": GALVO, "context": {}, "field_limited": False},
    "polynomial3": lambda: {"transform": _polynomial3(), "a": CAMERA, "b": GALVO, "context": {},
                            "field_limited": True, "grid_frame": CAMERA},
    "scan-geometry": lambda: {"transform": ScanGeometry("cal", "detector:APD", GALVO), "a": "detector:APD",
                              "b": GALVO, "context": {"frame": _scan_frame()}, "field_limited": False},
}

#: Model kinds covered through the record wrapper, and pipeline types covered directly.
COVERED_MODEL_KINDS = {"identity", "rotation90", "affine", "composed", "polynomial", "inverse"}
COVERED_PIPELINE_TYPES = {"scale-flip", "polynomial3", "scan-geometry", "spatial-transform",
                          "identity", "one-to-one"}   # identity / one-to-one: one frame, nothing to mirror


def _sides(case):
    """The transform used from A (A -> B) and from B (B -> A), each as
    :func:`oriented` hands it to a step."""
    stored = case["transform"]
    from_a = oriented(stored, case["a"], case["b"])
    from_b = oriented(stored, case["b"], case["a"])
    assert from_a.ok and from_b.ok, (from_a.error, from_b.error)
    return from_a.transform, from_b.transform


def _a_points(n=40, seed=1):
    return _rng(seed).uniform(60, 450, (n, 2))


@pytest.fixture(params=list(CASES))
def case(request):
    built = CASES[request.param]()
    built["name"] = request.param
    return built


#: One case per family (linear record, field-limited record, pipeline linear, pipeline
#: field-limited) for the properties that do not depend on the model's numerics.
@pytest.fixture(params=["affine", "polynomial 3", "scale-flip", "polynomial3"])
def family_case(request):
    built = CASES[request.param]()
    built["name"] = request.param
    return built


@pytest.fixture(params=["affine", "polynomial 3"])
def record_case(request):
    built = CASES[request.param]()
    built["name"] = request.param
    return built


def test_the_round_trip_closes_from_either_side(case):
    ab, ba = _sides(case)
    context = case["context"]
    a = _a_points()
    b = ab.apply(a, context)
    np.testing.assert_allclose(ba.apply(b, context), a, atol=1e-6)               # A -> B -> A
    np.testing.assert_allclose(ab.apply(ba.apply(b, context), context), b, atol=1e-9 * max(1, np.abs(b).max()) + 1e-9)
    assert (ab.source_frame, ab.target_frame) == (case["a"], case["b"])
    assert (ba.source_frame, ba.target_frame) == (case["b"], case["a"])


def test_storing_it_the_other_way_round_changes_nothing(case):
    """The same calibration stored B -> A (its inverse) maps exactly as the
    one stored A -> B, from either side."""
    stored = case["transform"]
    flipped = stored.inverse()
    context = case["context"]
    a = _a_points()
    for have, want, points in ((case["a"], case["b"], a), (case["b"], case["a"], stored.apply(a, context))):
        one = oriented(stored, have, want).transform.apply(points, context)
        two = oriented(flipped, have, want).transform.apply(points, context)
        np.testing.assert_allclose(one, two, atol=1e-6)
        assert transform_record(oriented(stored, have, want).transform) == \
            transform_record(oriented(flipped, have, want).transform) | {}  # same frames, id, type
        record = transform_record(oriented(stored, have, want).transform)
        assert (record["from"], record["to"]) == (have, want) and "inverted" not in record


def test_outside_the_field_is_the_same_rule_and_the_same_words_both_ways(family_case):
    case = family_case
    ab, ba = _sides(case)
    context = case["context"]
    inside = _a_points(3)
    outside = np.array([[-400.0, 256.0]])
    a_batch = np.vstack([inside, outside])
    # The image of the batch in B (evaluated anywhere, to have the outside point's image).
    _, valid_a = apply_masked(ab, a_batch, context)
    if not case["field_limited"]:
        assert valid_a.all()
        b_batch = ab.apply(a_batch, context)
        assert apply_masked(ba, b_batch, context)[1].all()
        return
    assert valid_a.tolist() == [True, True, True, False]
    if isinstance(ab, Polynomial3):
        b_batch = ab._evaluate(a_batch)
    else:
        b_batch = ab.transform.model.map_points_masked(a_batch, extrapolate=True)[0]
    _, valid_b = apply_masked(ba, b_batch, context)
    assert valid_b.tolist() == [True, True, True, False]                 # mirror image
    with pytest.raises(CoordinateError) as from_a:
        ab.apply(a_batch, context)
    with pytest.raises(CoordinateError) as from_b:
        ba.apply(b_batch, context)
    assert str(from_a.value) == str(from_b.value) and "not extrapolated" in str(from_a.value)


def test_a_mixed_batch_keeps_the_mappable_points_the_same_way_both_ways(family_case):
    case = family_case
    ab, ba = _sides(case)
    context = case["context"]
    inside = _a_points(3)
    a_points = Points(np.vstack([inside, [[-400.0, 256.0]]]), frame=case["a"])
    keep_a = mappable_rows(a_points, ab, context)
    expected = [True, True, True, not case["field_limited"]]
    assert keep_a.tolist() == expected
    moved = apply_transform(subset_points(a_points, keep_a), ab, context)
    back = apply_transform(moved, ba, context)
    np.testing.assert_allclose(back.coordinates, a_points.coordinates[keep_a], atol=1e-6)


def test_boxes_follow_the_rule_their_corners_imply_both_ways(family_case):
    case = family_case
    ab, ba = _sides(case)
    context = case["context"]
    box = {"bbox_y0": [100.0, 10.0], "bbox_x0": [100.0, 100.0], "bbox_y1": [120.0, -200.0],
           "bbox_x1": [130.0, 130.0]}
    a_points = Points([[110.0, 115.0], [0.0, 115.0]], frame=case["a"], properties=box)
    keep = mappable_rows(a_points, ab, context)
    assert keep.tolist() == [True, not case["field_limited"]]
    # The kept box mapped to B and its B box mapped back contains the original box.
    from imswitch.imcontrol.model.smartpipeline.boxes import map_boxes

    first = subset_points(a_points, keep)
    moved = apply_transform(first, ab, context)
    map_boxes(first, moved, ab, context)
    back = apply_transform(moved, ba, context)
    map_boxes(moved, back, ba, context)
    assert back.properties["bbox_y0"][0] <= 100.0 + 1e-6 and back.properties["bbox_y1"][0] >= 120.0 - 1e-6
    assert back.properties["bbox_x0"][0] <= 100.0 + 1e-6 and back.properties["bbox_x1"][0] >= 130.0 - 1e-6


def test_the_grid_check_fires_the_same_way_whichever_side_the_pixels_are_on(family_case):
    case = family_case
    if "grid_frame" not in case:
        pytest.skip("no camera grid recorded by this type")
    ab, ba = _sides(case)
    good, other = FrameIdentity((512, 512)), FrameIdentity((256, 512), binning=(2, 2))
    frame = case["grid_frame"]
    assert identity_problems(ab, good, frame=frame) == [] and identity_problems(ba, good, frame=frame) == []
    one, two = identity_problems(ab, other, frame=frame), identity_problems(ba, other, frame=frame)
    assert one and one == two


def test_units_and_axes_follow_the_frame(record_case):
    case = record_case
    if "b_units" not in case:
        pytest.skip("this type states no units")
    ab, ba = _sides(case)
    assert (ab.source_units, ab.units) == (case["a_units"], case["b_units"])
    assert (ba.source_units, ba.units) == (case["b_units"], case["a_units"])
    assert ab.target_axes == case["b_axes"] and ba.transform.source_context.extra.get("axes") == list(case["b_axes"])
    # Residuals and quality are properties of the calibration, the same from either side.
    assert ab.quality() == ba.quality() and ab.inverse_quality() == ba.inverse_quality()


def test_serialisation_round_trips_from_either_side(case):
    ab, ba = _sides(case)
    context = case["context"]
    a = _a_points()
    b = ab.apply(a, context)
    for used, points in ((ab, a), (ba, b)):
        payload = used.to_dict()
        again = transform_from_dict(payload)
        np.testing.assert_allclose(again.apply(points, context), used.apply(points, context), atol=1e-9)


def test_the_exception_behaves_as_documented():
    legacy = Polynomial3("cal", CAMERA, GALVO, _polynomial3().coefficients, columns="yx")
    assert legacy.apply(np.array([[-400.0, 2000.0]])).shape == (1, 2)       # maps every point forward
    refused = oriented(legacy, GALVO, CAMERA)
    assert not refused.ok and "records none" in refused.error and "Recalibrate" in refused.error
    assert set(EXCEPTIONS) == {"polynomial3 without a field"}


def test_every_type_is_covered():
    """A new model kind or pipeline transform type needs a case above (or a
    documented exception) before it can be shipped."""
    missing_models = set(model_kinds()) - COVERED_MODEL_KINDS - {k for k in model_kinds() if k.startswith("test-")}
    assert not missing_models, f"no symmetry case for model kind(s) {sorted(missing_models)}"
    missing_types = set(pipeline_transforms._TYPES) - COVERED_PIPELINE_TYPES
    assert not missing_types, f"no symmetry case for pipeline transform type(s) {sorted(missing_types)}"
