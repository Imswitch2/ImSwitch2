"""Pipeline transforms in both directions: every type's inverse round-trips
(property-style over random parameters), :func:`oriented` makes the one
decision of which way a step uses a calibration, and validation says so
(a note) or names both frames when no direction fits (an error)."""
import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import (
    AcquisitionContext,
    AffineTransform,
    PolynomialTransform,
    SpatialTransform,
)
from imswitch.imcommon.model.smartpipeline import (
    Action,
    ActionCatalog,
    ActionSpec,
    CoordinateError,
    Frame,
    Identity,
    Live,
    Points,
    Polynomial3,
    ScaleFlip,
    ScanGeometry,
    SpatialTransformRef,
    Transform,
    TransformRegistry,
    apply_transform,
    inverse_quality,
    oriented,
    pipeline_notes,
    transform_from_dict,
    validate_pipeline,
)
from imswitch.imcommon.model.smartpipeline.transforms import OneToOne
from imswitch.imcommon.model.workflow.steps import Process, Workflow

CAMERA = "detector:Camera"
STAGE = "stage:XY"
GALVO = "scanner:galvo"
GRID = {"shape": [128, 96], "binning": [1, 1], "offset": [0, 0], "axis_order": "yx"}


def _points(rng, n=50, columns=2, high=(128, 96)):
    out = rng.uniform(0, 1, (n, columns)) * np.r_[high, [10.0] * (columns - 2)]
    return out


@pytest.mark.parametrize("seed", range(25))
def test_scale_flip_inverts_exactly_for_any_parameters(seed):
    rng = np.random.default_rng(seed)
    columns = 3 if seed % 5 == 0 else 2
    sizes = rng.uniform(0.05, 3.0, columns) * rng.choice([-1, 1], columns)   # non-square, even negative
    transform = ScaleFlip(
        "t", CAMERA, STAGE, pixel_size=tuple(sizes), origin=tuple(rng.uniform(-50, 50, columns)),
        swap_xy=bool(rng.integers(2)), invert=tuple(bool(v) for v in rng.integers(0, 2, columns)),
        offset=tuple(rng.uniform(-1000, 1000, columns)), calibrated_on=GRID)
    points = _points(rng, columns=columns)
    inverse = transform.inverse()
    assert isinstance(inverse, ScaleFlip) and (inverse.source_frame, inverse.target_frame) == (STAGE, CAMERA)
    np.testing.assert_allclose(inverse.apply(transform.apply(points)), points, atol=1e-9)
    np.testing.assert_allclose(transform.apply(inverse.apply(points)), points, atol=1e-9)
    assert inverse.calibrated_on is None and inverse.target_calibrated_on == GRID   # the grid is the output now
    twice = inverse.inverse().to_dict()
    once = transform.to_dict()
    np.testing.assert_allclose(twice.pop("pixel_size"), once.pop("pixel_size"), rtol=1e-12)
    assert twice == once
    assert transform_from_dict(inverse.to_dict()) == inverse
    assert inverse_quality(transform) == {"kind": "exact"}


def test_a_relative_scale_flip_inverts_as_a_displacement():
    """Forward: a pixel -> how far it is from the field centre, in µm (the
    action moves *by* it). Inverse: such a displacement -> the pixel it
    points at (origin + displacement in pixels). Inverting again gives the
    relative transform back."""
    transform = ScaleFlip("t", CAMERA, STAGE, pixel_size=(0.2, 0.1), origin=(64, 48), swap_xy=True,
                          invert=(True, False), relative=True)
    displacement = transform.apply(np.array([[64.0, 48.0], [74.0, 38.0]]))
    np.testing.assert_allclose(displacement[0], [0.0, 0.0], atol=1e-12)   # the centre does not move
    inverse = transform.inverse()
    assert inverse.source_relative and not inverse.relative
    np.testing.assert_allclose(inverse.apply(displacement), [[64.0, 48.0], [74.0, 38.0]], atol=1e-12)
    np.testing.assert_allclose(inverse.apply(np.array([[0.0, 0.0]])), [[64.0, 48.0]])   # no move: the centre
    assert inverse.to_dict()["source_relative"] is True
    assert inverse.inverse() == transform and inverse.inverse().relative


def test_identity_and_one_to_one_are_their_own_inverse():
    same = Identity("same", CAMERA)
    assert same.inverse() is same and inverse_quality(same) == {"kind": "exact"}
    one = OneToOne()
    assert one.inverse() is one


def _polynomial(seed, columns, with_grid=True):
    rng = np.random.default_rng(seed)
    a = np.zeros(20)
    a[7], a[8], a[9] = 0.05 + rng.uniform(-0.005, 0.005), rng.uniform(-0.003, 0.003), rng.uniform(-10, 10)
    a[17], a[18], a[19] = rng.uniform(-0.003, 0.003), 0.05 + rng.uniform(-0.005, 0.005), rng.uniform(-10, 10)
    a[[0, 1, 2, 3]] = rng.uniform(-2e-8, 2e-8, 4)
    a[[10, 11, 12, 13]] = rng.uniform(-2e-8, 2e-8, 4)
    a[[4, 5, 6, 14, 15, 16]] = rng.uniform(-2e-6, 2e-6, 6)
    return Polynomial3("p", CAMERA, GALVO, tuple(a), swap_xy=bool(rng.integers(2)), invert_x=bool(rng.integers(2)),
                       invert_y=bool(rng.integers(2)), columns=columns, calibrated_on=GRID if with_grid else None)


@pytest.mark.parametrize("columns", ["yx", "xy"])
@pytest.mark.parametrize("seed", range(6))
def test_polynomial3_inverts_numerically_over_its_grid(seed, columns):
    forward = _polynomial(seed, columns)
    inverse = forward.inverse()
    assert isinstance(inverse, Polynomial3) and inverse.target_calibrated_on == GRID
    rng = np.random.default_rng(100 + seed)
    pixels = _points(rng, high=(127, 95) if columns == "yx" else (95, 127))   # pixel centres 0 .. shape - 1
    np.testing.assert_allclose(inverse.apply(forward.apply(pixels)), pixels, atol=1e-6)
    quality = inverse_quality(forward)
    assert quality["kind"] == "numerical" and quality["worst_round_trip"] < 1e-6
    assert inverse.inverse() == forward                         # the forward one, exactly
    again = transform_from_dict(inverse.to_dict())
    np.testing.assert_allclose(again.apply(forward.apply(pixels)), pixels, atol=1e-6)
    # Outside the calibrated grid: refused, not extrapolated.
    far = forward.apply(np.array([[400.0, 400.0]]))
    with pytest.raises(CoordinateError, match="not extrapolated"):
        inverse.apply(far)


def test_polynomial3_without_a_domain_refuses_to_invert():
    forward = _polynomial(0, "yx", with_grid=False)
    with pytest.raises(CoordinateError, match="cannot be inverted safely"):
        forward.inverse()
    quality = inverse_quality(forward)
    assert quality["kind"] == "none" and "calibrated_on" in quality["reason"]
    orientation = oriented(forward, GALVO, CAMERA)
    assert not orientation.ok and "cannot be used inverted" in orientation.error


def _scan_frame():
    frame = Frame(np.zeros((20, 30)), "APD", 0, 0.0)
    frame.metadata["geometry"] = {"axes": [{"device": "X", "step_um": 0.2, "count": 30, "first_um": -3.0},
                                           {"device": "Y", "step_um": 0.25, "count": 20, "first_um": 1.5}]}
    return frame


def test_scan_geometry_both_ways_with_the_same_geometry():
    forward = ScanGeometry("g", "detector:APD", GALVO)
    inverse = forward.inverse()
    assert inverse.inverted and (inverse.source_frame, inverse.target_frame) == (GALVO, "detector:APD")
    context = {"frame": _scan_frame()}
    pixels = np.array([[0.0, 0.0], [19.0, 29.0], [7.5, 3.25]])
    um = forward.apply(pixels, context)
    np.testing.assert_allclose(um[0], [1.5, -3.0])
    np.testing.assert_allclose(inverse.apply(um, context), pixels, atol=1e-12)
    assert inverse.inverse() == forward and transform_from_dict(inverse.to_dict()) == inverse
    with pytest.raises(CoordinateError, match="no scan geometry"):
        inverse.apply(um, {"frame": Frame(np.zeros((2, 2)), "APD", 0, 0.0)})


CAMERA_CONTEXT = AcquisitionContext(detector="Camera", image_shape=(128, 96), roi=(4, 8, 96, 128), binning=2,
                                    pixel_size_um=(0.1, 0.1))
SCAN_CONTEXT = AcquisitionContext(detector="APD", extra={"axes": ["Y", "X"], "units": "um"})


def _ref(model):
    record = SpatialTransform(model, CAMERA, GALVO, units="um", source_context=CAMERA_CONTEXT,
                              target_context=SCAN_CONTEXT)
    return SpatialTransformRef.of(record, "cam_to_scan")


def test_a_spatial_transform_ref_inverts_with_units_axes_and_the_grid_on_the_right_side():
    ref = _ref(AffineTransform.from_linear_offset(0.1 * np.array([[0.0, -1.0], [1.0, 0.0]]), [5.0, -3.0]))
    assert ref.target_axes == ("Y", "X") and ref.units == "um" and ref.calibrated_on["offset"] == [8, 4]
    assert ref.target_calibrated_on is None
    inverse = ref.inverse()
    assert (inverse.source_frame, inverse.target_frame) == (GALVO, CAMERA) and inverse.inverted
    assert inverse.units == "px" and inverse.source_units == "um" and inverse.target_axes == ()
    assert inverse.calibrated_on is None                         # the input is µm: no camera grid there
    assert inverse.target_calibrated_on == ref.calibrated_on     # the camera grid constrains the output
    pixels = np.array([[0.0, 0.0], [127.0, 95.0], [30.5, 60.0]])
    np.testing.assert_allclose(inverse.apply(ref.apply(pixels)), pixels, atol=1e-9)
    assert inverse.inverse().inverted is False and inverse.inverse().calibrated_on == ref.calibrated_on
    payload = inverse.to_dict()
    assert payload["inverted"] is True and payload["source_frame"] == GALVO
    again = transform_from_dict(payload)
    np.testing.assert_allclose(again.apply(ref.apply(pixels)), pixels, atol=1e-9)
    assert inverse_quality(inverse) == {"kind": "exact"}


def test_a_polynomial_records_inverse_is_used_only_inside_the_calibrated_field():
    rng = np.random.default_rng(3)
    source = rng.uniform(10, 118, (200, 2)) * np.array([1.0, 0.75])
    target = 0.1 * source + 2e-5 * source ** 2
    ref = _ref(PolynomialTransform.fit(source, target, degree=2))
    inverse = ref.inverse()
    inside = source[:20]
    np.testing.assert_allclose(inverse.apply(ref.apply(inside)), inside, atol=0.05)
    quality = inverse_quality(inverse)
    assert quality["kind"] == "numerical" and quality["worst_round_trip"] < 0.05
    with pytest.raises(CoordinateError, match="not extrapolated"):
        inverse.apply(ref.apply(np.array([[0.5, 0.5]])))      # outside the beads' field
    # The forward direction is unchanged: it maps what it is given.
    assert ref.apply(np.array([[0.5, 0.5]])).shape == (1, 2)


# -- the orientation rule -----------------------------------------------------------

SCALE = ScaleFlip("cam2stage", CAMERA, STAGE, pixel_size=(0.1, 0.1))


def test_oriented_forward_inverse_ambiguous_and_impossible():
    forward = oriented(SCALE, CAMERA, STAGE)
    assert forward.ok and not forward.inverted and forward.transform is SCALE and forward.note("tf") == ""
    assert oriented(SCALE, CAMERA, None).transform is SCALE and oriented(SCALE, None, None).transform is SCALE
    assert oriented(SCALE, "unknown", STAGE).transform is SCALE
    inverse = oriented(SCALE, STAGE, CAMERA)
    assert inverse.ok and inverse.inverted and inverse.transform == SCALE.inverse()
    assert inverse.note("tf") == "'tf' uses 'cam2stage' inverted (stage:XY → detector:Camera)"
    assert oriented(SCALE, STAGE, None).inverted and oriented(SCALE, None, CAMERA).inverted
    # Both directions fit: today's forward behaviour.
    same = Identity("same", CAMERA)
    assert not oriented(same, CAMERA, CAMERA).inverted
    one = OneToOne()
    assert oriented(one, CAMERA, STAGE).transform is one and not oriented(one, STAGE, CAMERA).inverted
    # Nothing fits: both frames named.
    wrong = oriented(SCALE, "stage:Other", None)
    assert not wrong.ok and wrong.side == "source"
    assert wrong.error == "'cam2stage' connects 'detector:Camera' ⇄ 'stage:XY', the step needs stage:Other → ?"
    target = oriented(SCALE, CAMERA, "stage:Other")
    assert not target.ok and target.side == "target" and target.writes == STAGE
    reversed_target = oriented(SCALE, STAGE, "stage:Other")
    assert not reversed_target.ok and reversed_target.side == "target" and reversed_target.writes == CAMERA


def test_a_numerical_inverse_says_how_good_it_is_in_the_note():
    rng = np.random.default_rng(3)
    source = rng.uniform(10, 118, (200, 2)) * np.array([1.0, 0.75])
    ref = _ref(PolynomialTransform.fit(source, 0.1 * source + 2e-5 * source ** 2, degree=2))
    note = oriented(ref, GALVO, CAMERA).note("tf")
    assert note.startswith("'tf' uses 'cam_to_scan' inverted (scanner:galvo → detector:Camera); numerical inverse, "
                           "worst round-trip error ")
    assert note.endswith("inside the calibrated field")


# -- validation --------------------------------------------------------------------

RUN_SCAN = ActionSpec("run-scan", accepts=("points",), params={"axes": ["Y", "X"], "frame": ""}, frame_param="frame")
CATALOG = ActionCatalog([RUN_SCAN])


def _scan_pipeline(points_frame, transform_id="cal"):
    return Workflow("p", [Live("cam", detector="Camera"),
                          Process("rp", "regionprops", {"frame": points_frame}, inputs=["cam"]),
                          Transform("tf", transform_id, inputs=["rp"]),
                          Action("scan", "run-scan", {"frame": GALVO}, inputs=["tf"])])


def test_a_calibration_stored_the_other_way_round_now_validates_with_a_note():
    """Before: "'tf' writes 'detector:Camera', but 'run-scan' takes
    'scanner:galvo'" because the calibration was fitted scan -> camera."""
    stored = ScaleFlip("cal", GALVO, CAMERA, pixel_size=(10.0, 10.0))
    registry = TransformRegistry([stored])
    workflow = _scan_pipeline(CAMERA)
    assert validate_pipeline(workflow, actions=CATALOG, transforms=registry) == []
    notes = [str(n) for n in pipeline_notes(workflow, actions=CATALOG, transforms=registry)]
    assert notes == ["tf: 'tf' uses 'cal' inverted (detector:Camera → scanner:galvo)"]
    # As stored it needs no note.
    forward = TransformRegistry([ScaleFlip("cal", CAMERA, GALVO, pixel_size=(0.1, 0.1))])
    assert validate_pipeline(workflow, actions=CATALOG, transforms=forward) == []
    assert pipeline_notes(workflow, actions=CATALOG, transforms=forward) == []


def test_no_direction_fits_is_an_error_naming_both_frames():
    registry = TransformRegistry([ScaleFlip("cal", "detector:APD", GALVO, pixel_size=(0.1, 0.1))])
    messages = [str(i) for i in validate_pipeline(_scan_pipeline(CAMERA), actions=CATALOG, transforms=registry)]
    assert any("'cal' reads 'detector:APD', but the points are measured in 'detector:Camera'" in m
               and "'cal' connects 'detector:APD' ⇄ 'scanner:galvo', the step needs detector:Camera → scanner:galvo"
               in m for m in messages), messages
    # Into a frame the calibration does not reach.
    stage = TransformRegistry([ScaleFlip("cal", CAMERA, STAGE, pixel_size=(0.1, 0.1))])
    messages = [str(i) for i in validate_pipeline(_scan_pipeline(CAMERA), actions=CATALOG, transforms=stage)]
    assert any("'tf' writes 'stage:XY', but 'run-scan' takes 'scanner:galvo'" in m and "connects" in m
               for m in messages), messages
    # Inverted fits the input but not the output.
    messages = [str(i) for i in validate_pipeline(_scan_pipeline(STAGE), actions=CATALOG, transforms=stage)]
    assert any("'tf' writes 'detector:Camera', but 'run-scan' takes 'scanner:galvo'" in m for m in messages)


def test_apply_transform_with_the_oriented_transform():
    orientation = oriented(SCALE, STAGE, CAMERA)
    moved = apply_transform(Points([[1.0, 2.0]], frame=STAGE), orientation.transform)
    assert moved.frame == CAMERA and moved.coordinates.tolist() == [[10.0, 20.0]]
