"""Calibration records in both directions: the record's inverse keeps units,
axes and contexts on the right side, it is exact (closed form, or solved
numerically inside the calibrated field: A -> B -> A closes to solver
precision), what an earlier version stored about it is ignored, and the
fitting asymmetry (fit A -> B and invert versus fit B -> A) is measured."""
import json

import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import (
    AcquisitionContext,
    AffineTransform,
    PolynomialTransform,
    SpatialTransform,
    fit_transform,
    inverse_quality,
    inverse_quality_text,
    io,
)

PIXEL_UM = 0.05          # 512 x 512 px camera at 50 nm per pixel
SHAPE = (512, 512)
CAMERA = AcquisitionContext(detector="Camera", image_shape=SHAPE, roi=(0, 0, 512, 512), binning=1,
                            pixel_size_um=(PIXEL_UM, PIXEL_UM))
SCAN = AcquisitionContext(detector="APD", extra={"axes": ["Y", "X"], "units": "um"})


def _truth_similarity(points):
    t = np.radians(17.0)
    rot = np.array([[np.cos(t), -np.sin(t)], [np.sin(t), np.cos(t)]])
    return PIXEL_UM * points @ rot.T + np.array([3.0, -2.0])


def _truth_affine(points):
    linear = PIXEL_UM * np.array([[1.02, 0.05], [-0.03, 0.97]])
    return points @ linear.T + np.array([3.0, -2.0])


def _distorted(fraction):
    """A similarity plus barrel distortion of ``fraction`` at the field's corners."""
    def mapping(points):
        centre = (np.asarray(SHAPE) - 1) / 2.0
        r = (points - centre) / centre
        rr = np.sum(r ** 2, axis=1, keepdims=True) / 2.0     # 1 at the corners
        return _truth_similarity(centre + (points - centre) * (1.0 + fraction * rr))
    return mapping


def _record(model, units="um"):
    return SpatialTransform(model, "detector:Camera", "scanner:galvo", units=units, source_context=CAMERA,
                            target_context=SCAN)


def _polynomial_record(fraction, degree=3, n=300, seed=0):
    rng = np.random.default_rng(seed)
    source = rng.uniform(0, 511, (n, 2))
    return _record(PolynomialTransform.fit(source, _distorted(fraction)(source), degree=degree))


def test_the_inverse_swaps_frames_units_and_contexts_and_inverting_twice_gives_it_back():
    record = _record(AffineTransform.from_linear_offset(PIXEL_UM * np.eye(2), [1.0, 2.0]))
    inverse = record.inverse()
    assert (inverse.source_frame, inverse.target_frame) == ("scanner:galvo", "detector:Camera")
    assert inverse.units == "px" and inverse.source_units == "um"
    assert inverse.source_context.extra["axes"] == ["Y", "X"] and inverse.target_context.image_shape == SHAPE
    assert inverse.provenance["inverted_from"] == "detector:Camera"
    again = inverse.inverse()
    assert again.units == "um" and again.source_units == "px" and "inverted_from" not in again.provenance
    points = np.array([[0.0, 0.0], [100.0, 400.0], [511.0, 511.0]])
    np.testing.assert_allclose(again.map_points(points), record.map_points(points), atol=1e-12)
    np.testing.assert_allclose(inverse.map_points(record.map_points(points)), points, atol=1e-9)


def test_inverse_quality_exact_solved_and_not_available():
    affine = _record(AffineTransform.from_linear_offset(PIXEL_UM * np.eye(2), [1.0, 2.0]))
    assert inverse_quality(affine) == {"kind": "exact"}
    assert inverse_quality_text(affine.inverse_quality()) == "Inverse: exact"
    record = _polynomial_record(0.03)
    quality = record.inverse_quality()
    assert quality["kind"] == "solved" and quality["unit"] == "px"
    assert inverse_quality_text(quality) == "Inverse: exact inside the calibrated field (solved numerically)"
    # A polynomial that folds inside its field has no inverse: said, with the reason.
    folding = PolynomialTransform(degree=2, coefficients=[[0, 1, 0, -1.2, 0, 0], [0, 0, 1, 0, 0, 0]],
                                  normalization_center=[0, 0], normalization_scale=[1, 1])
    none = inverse_quality(SpatialTransform(folding, "a", "b"))
    assert none["kind"] == "none" and "folds" in none["reason"]
    assert inverse_quality_text(none).startswith("Inverse: not available (the mapping folds")


@pytest.mark.parametrize("fraction", [0.0, 0.01, 0.02, 0.03])
def test_a_polynomial_round_trip_inside_the_field_closes(fraction):
    record = _polynomial_record(fraction)
    low, high = record.model.domain_min, record.model.domain_max
    grid = np.stack(np.meshgrid(np.linspace(low[0], high[0], 41), np.linspace(low[1], high[1], 41),
                                indexing="ij"), -1).reshape(-1, 2)
    there = record.map(grid, from_frame="detector:Camera")
    back = record.map(there, from_frame="scanner:galvo")
    assert np.abs(back - grid).max() < 1e-6                                     # px
    assert np.abs(record.map(back, to_frame="scanner:galvo") - there).max() < 1e-9   # um


def test_a_measured_inverse_error_saved_by_the_earlier_version_is_ignored(tmp_path):
    record = _polynomial_record(0.02)
    old = SpatialTransform(record.model, record.source_frame, record.target_frame, units="um",
                           source_context=CAMERA, target_context=SCAN,
                           provenance={"inverse": {"kind": "numerical", "worst_round_trip": 0.01, "unit": "px"}})
    path = io.save_json(tmp_path / "old.json", old)          # as fda6d5c3 saved it
    assert json.loads(path.read_text())["provenance"]["inverse"]["kind"] == "numerical"
    loaded = io.load_json(path)
    assert loaded.inverse_quality()["kind"] == "solved"
    assert "inverse" not in loaded.inverse().provenance


def _asymmetry(truth, model, *, degree=3, noise_um=0.02, seed=1, n=60):
    """nm by which "fit camera -> scan, then invert" and "fit scan -> camera"
    disagree on where scan points land in the camera (worst and RMS over a
    grid inside the field), with ``noise_um`` localisation noise on both sides."""
    rng = np.random.default_rng(seed)
    camera = rng.uniform(10, 501, (n, 2))
    scan = truth(camera)
    camera_seen = camera + rng.normal(0, noise_um / PIXEL_UM, camera.shape)
    scan_seen = scan + rng.normal(0, noise_um, scan.shape)
    kwargs = {"residual_threshold": 1e6, "degree": degree}
    forward = fit_transform(model, camera_seen, scan_seen, **kwargs).transform
    backward = fit_transform(model, scan_seen, camera_seen, **kwargs).transform
    grid = np.stack(np.meshgrid(np.linspace(30, 481, 25), np.linspace(30, 481, 25), indexing="ij"), -1).reshape(-1, 2)
    probes = truth(grid)
    mapped, valid = backward.map_points_masked(probes)
    there, ok = forward.inverse().map_points_masked(probes)
    keep = valid & ok
    difference = np.linalg.norm(there[keep] - mapped[keep], axis=1)
    nm = difference * PIXEL_UM * 1000
    return float(nm.max()), float(np.sqrt(np.mean(nm ** 2)))


ASYMMETRY_CASES = {
    "similarity": (_truth_similarity, "similarity"),
    "affine": (_truth_affine, "affine"),
    "polynomial 1 %": (_distorted(0.01), "polynomial"),
    "polynomial 3 %": (_distorted(0.03), "polynomial"),
}


@pytest.mark.parametrize("case", list(ASYMMETRY_CASES))
def test_fitting_asymmetry_is_measured(case, capsys):
    """Least squares minimises the error on the target side, so fitting
    A -> B and inverting is not the same as fitting B -> A. Measured here
    (20 nm localisation noise, 60 beads); it stays well inside the
    localisation noise, which is why one fit in one canonical direction
    (and its exact inverse) is enough: see test_transform_estimation_design."""
    truth, model = ASYMMETRY_CASES[case]
    worst, rms = _asymmetry(truth, model)
    with capsys.disabled():
        print(f"\nfitting asymmetry, {case}: worst {worst:.2f} nm, RMS {rms:.2f} nm over the field")
    assert rms < 20.0 and worst < 60.0
