"""The exact numerical inverse (``InverseTransform``, ``newton_solve``): it
closes A -> B -> A to solver precision for polynomials of degree 2-4 with
realistic and strong distortion and for composed models, uses the
polynomial's analytic Jacobian (checked against finite differences),
refuses out-of-field points, non-converging points and folding polynomials
with the stated errors, inverts back to the very forward object, round-trips
through serialisation, and stays usable on a dense resampling grid."""
import json
import resource
import time

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import (
    AffineTransform,
    ComposedTransform,
    InverseNotAvailable,
    InverseTransform,
    OutsideCalibratedField,
    PolynomialTransform,
    SpatialTransform,
    io,
    model_from_params,
    newton_solve,
    transform_image,
)
from imswitch.imcommon.algorithms.transforms.models.inverse import finite_difference_jacobian


def _truth(points, distortion, rng):
    """A rotated, scaled field with radial distortion of ``distortion`` at
    the corners plus a random smooth term."""
    centre = 256.0
    c = points - centre
    r2 = (c ** 2).sum(1, keepdims=True) / (2 * centre ** 2)
    angle = rng.uniform(-np.pi, np.pi)
    rot = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]) * rng.uniform(0.04, 0.12)
    wobble = distortion * 0.3 * np.sin(c[:, ::-1] / centre)
    return (c * (1 + distortion * r2) + wobble * centre) @ rot.T + rng.uniform(-20, 20, 2)


def _fit(degree, distortion, seed):
    rng = np.random.default_rng(seed)
    source = rng.uniform(0, 511, (300, 2))
    return PolynomialTransform.fit(source, _truth(source, distortion, rng), degree=degree)


def _inside(model, n=2000, seed=0):
    rng = np.random.default_rng(seed)
    return rng.uniform(model.domain_min, model.domain_max, (n, 2))


@pytest.mark.parametrize("degree", [2, 3, 4])
@pytest.mark.parametrize("distortion", [0.01, 0.03, 0.15])
@pytest.mark.parametrize("seed", range(3))
def test_the_exact_inverse_closes_to_solver_precision(degree, distortion, seed):
    model = _fit(degree, distortion, seed)
    inverse = model.inverse()
    assert isinstance(inverse, InverseTransform)
    points = _inside(model, seed=seed)
    mapped = model.map_points(points)
    assert np.abs(inverse.map_points(mapped) - points).max() < 1e-6                       # A -> B -> A, px
    assert np.abs(model.map_points(inverse.map_points(mapped)) - mapped).max() < 1e-9     # B -> A -> B
    assert model.has_exact_inverse and not model.has_analytic_inverse
    assert inverse.inverse() is model


def test_a_composed_model_with_a_polynomial_inverts_exactly():
    poly = _fit(3, 0.03, 1)
    shift = AffineTransform.from_linear_offset([[0.0, 2.0], [-2.0, 0.0]], [5.0, -7.0])
    chain = ComposedTransform([poly, shift])
    points = _inside(poly)
    back = chain.inverse().map_points(chain.map_points(points))
    assert np.abs(back - points).max() < 1e-6
    assert chain.has_exact_inverse and chain.field_limited
    # Chain rule Jacobian equals finite differences.
    jac = chain.jacobian(points[:50])
    fd = finite_difference_jacobian(lambda p: chain.map_points_masked(p, extrapolate=True)[0], points[:50])
    np.testing.assert_allclose(jac, fd, rtol=1e-6, atol=1e-8)


@pytest.mark.parametrize("degree", [1, 2, 3, 4])
def test_the_analytic_jacobian_matches_finite_differences(degree):
    model = _fit(degree, 0.05, 7)
    points = _inside(model, n=200)
    fd = finite_difference_jacobian(lambda p: model.map_points_masked(p, extrapolate=True)[0], points)
    np.testing.assert_allclose(model.jacobian(points), fd, rtol=1e-6, atol=1e-9)


def test_out_of_field_points_are_refused_in_both_directions_with_one_message():
    model = _fit(3, 0.03, 2)
    inverse = model.inverse()
    outside = np.array([[-200.0, 256.0]])
    with pytest.raises(OutsideCalibratedField, match="not extrapolated") as forward_error:
        model.map_points(outside)
    there = model.map_points_masked(outside, extrapolate=True)[0]
    with pytest.raises(OutsideCalibratedField, match="not extrapolated") as inverse_error:
        inverse.map_points(there)
    assert str(forward_error.value) == str(inverse_error.value)
    # Masked: a mixed batch flags exactly the outside point, both ways.
    points = np.vstack([_inside(model, n=3), outside])
    _mapped, valid = model.map_points_masked(points)
    assert valid.tolist() == [True, True, True, False]
    _back, valid_back = inverse.map_points_masked(model.map_points_masked(points, extrapolate=True)[0])
    assert valid_back.tolist() == [True, True, True, False]
    # The explicit opt-in evaluates anyway.
    np.testing.assert_allclose(inverse.map_points_masked(there, extrapolate=True)[0], outside, atol=1e-6)


def test_a_point_that_does_not_converge_is_refused():
    model = _fit(2, 0.03, 3)
    inverse = InverseTransform(model, max_iterations=1)
    with pytest.raises(ValueError, match="Newton steps"):
        inverse.map_points(model.map_points(_inside(model, n=5)) + 3.0)
    # The solver itself reports, it does not raise.
    result = newton_solve(lambda p: p ** 3, np.array([[8.0, 27.0]]), np.array([[1.0, 1.0]]))
    assert result.converged.all() and np.allclose(result.points, [[2.0, 3.0]])
    flat = newton_solve(lambda p: np.column_stack([p.sum(1), p.sum(1)]), np.array([[1.0, 2.0]]),
                        np.array([[0.0, 0.0]]))
    assert flat.singular.all() and not flat.converged.any()


def test_a_folding_polynomial_is_not_invertible_and_says_so():
    folding = PolynomialTransform(degree=2, coefficients=[[0, 1, 0, -1.2, 0, 0], [0, 0, 1, 0, 0, 0]],
                                  normalization_center=[0, 0], normalization_scale=[1, 1])
    with pytest.raises(InverseNotAvailable, match="folds inside its calibrated field"):
        folding.inverse()
    record = SpatialTransform(folding, "a", "b")
    with pytest.raises(ValueError, match="folds"):
        record.map(np.zeros((1, 2)), from_frame="b")
    assert record.inverse_quality()["kind"] == "none"


def test_serialisation_round_trip_and_the_inverse_model_type(tmp_path):
    model = _fit(3, 0.03, 4)
    inverse = model.inverse()
    params = inverse.to_params()
    assert params == {"forward": {"kind": "polynomial", "params": model.to_params()}}
    rebuilt = model_from_params("inverse", json.loads(json.dumps(params)))
    q = model.map_points(_inside(model, n=50))
    np.testing.assert_allclose(rebuilt.map_points(q), inverse.map_points(q), atol=1e-9)
    record = SpatialTransform(inverse, "scanner:galvo", "detector:Camera", units="px")
    path = io.save_json(tmp_path / "inverse.json", record)
    assert json.loads(path.read_text())["kind"] == "inverse"
    loaded = io.load_json(path)
    np.testing.assert_allclose(loaded.map_points(q), inverse.map_points(q), atol=1e-9)
    assert loaded.inverse_quality() == {"kind": "exact"}          # its inverse is the polynomial itself
    np.testing.assert_allclose(loaded.inverse().map_points(_inside(model, n=5)),
                               model.map_points(_inside(model, n=5)))


def test_a_record_saved_by_the_earlier_version_loads(tmp_path):
    """fda6d5c3 stored a polynomial record (and, at most, a measured inverse
    quality in its provenance); no path stored a fitted inverse polynomial
    as a model of its own. Such a file loads and its inverse is exact now."""
    model = _fit(2, 0.02, 5)
    document = {"schema": "imswitch.transform/1", "kind": "polynomial", "params": model.to_params(),
                "source_frame": "detector:Camera", "target_frame": "scanner:galvo", "units": "um", "ndim": 2,
                "provenance": {"inverse": {"kind": "numerical", "worst_round_trip": 0.002, "unit": "px"}}}
    path = tmp_path / "old.json"
    path.write_text(json.dumps(document))
    record = io.load_json(path)
    points = _inside(model, n=20)
    np.testing.assert_allclose(record.map(record.map(points, from_frame="detector:Camera"),
                                          from_frame="scanner:galvo"), points, atol=1e-6)
    assert record.inverse_quality()["kind"] == "solved"


def test_the_dense_grid_inverse_stays_usable(capsys):
    """The offline resampling path solves the inverse on every output pixel
    (chunked). Generous bound; measured: about 7 s and < 350 MB for 2048 x 2048."""
    rng = np.random.default_rng(0)
    source = rng.uniform(0, 1023, (300, 2))
    model = PolynomialTransform.fit(source, source + 0.00004 * (source - 512) ** 2, degree=3)
    model = PolynomialTransform(**{**model.to_params(), "domain_min": [0, 0], "domain_max": [1023, 1023]})
    image = rng.random((1024, 1024)).astype(np.float32)
    start = time.perf_counter()
    out = transform_image(image, model)
    elapsed = time.perf_counter() - start
    with capsys.disabled():
        print(f"\n1024 x 1024 polynomial warp (exact inverse): {elapsed:.2f} s, "
              f"max RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e3:.0f} MB")
    assert out.shape == image.shape and elapsed < 30.0
    # Outside the field: cval, unless explicitly extrapolated.
    assert (out == 0).any()
    assert not (transform_image(image, model, extrapolate=True)[600:, 600:] == 0).all()
