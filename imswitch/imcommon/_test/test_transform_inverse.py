"""Calibration records in both directions: the record's inverse keeps units,
axes and contexts on the right side, its quality (exact / numerical with a
measured round-trip error / not available) is stated, an old record gets it
measured lazily, and the fitting asymmetry (fit A -> B and invert versus
fit B -> A) is measured."""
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


def test_inverse_quality_exact_numerical_and_not_available():
    affine = _record(AffineTransform.from_linear_offset(PIXEL_UM * np.eye(2), [1.0, 2.0]))
    assert inverse_quality(affine) == {"kind": "exact"}
    assert inverse_quality_text(affine.inverse_quality()) == "Inverse: exact"
    record = _polynomial_record(0.03)
    quality = record.inverse_quality()
    assert quality["kind"] == "numerical" and quality["unit"] == "px" and quality["target_unit"] == "um"
    assert 0 < quality["worst_round_trip_target"] < 0.01          # well under 10 nm
    text = inverse_quality_text(quality)
    assert text.startswith("Inverse: numerical, worst round-trip error ") and "nm" in text
    assert text.endswith("inside the calibrated field")
    # A fitted inverse with no domain to fit or check it on: said, not guessed.
    from imswitch.imcommon.algorithms.transforms.models.composed import ComposedTransform

    bare = SpatialTransform(ComposedTransform([record.model]), "a", "b", units="um")
    none = inverse_quality(bare)
    assert none["kind"] == "none" and "no calibrated domain" in none["reason"]
    assert inverse_quality_text(none).startswith("Inverse: not available")


@pytest.mark.parametrize("fraction", [0.0, 0.01, 0.02, 0.03])
def test_a_polynomial_round_trip_inside_the_field_is_small(fraction, capsys):
    quality = _polynomial_record(fraction).inverse_quality()
    assert quality["kind"] == "numerical"
    with capsys.disabled():
        print(f"\ninverse round trip, {fraction:.0%} corner distortion: "
              f"{quality['worst_round_trip_target'] * 1000:.3f} nm ({quality['worst_round_trip']:.4f} px)")
    assert quality["worst_round_trip_target"] * 1000 < 20.0         # nm
    assert quality["worst_round_trip"] < 0.4                         # px


def test_the_quality_is_stored_with_the_record_and_an_old_record_gets_it_lazily(tmp_path):
    record = _polynomial_record(0.02)
    stored = record.with_inverse_quality()
    path = io.save_json(tmp_path / "new.json", stored)
    document = json.loads(path.read_text())
    assert document["provenance"]["inverse"]["kind"] == "numerical"
    assert io.load_json(path).inverse_quality() == stored.provenance["inverse"]
    old = io.save_json(tmp_path / "old.json", record)                # as saved before this existed
    assert "inverse" not in json.loads(old.read_text()).get("provenance", {})
    loaded = io.load_json(old)
    first = loaded.inverse_quality()
    assert first["kind"] == "numerical" and loaded.inverse_quality() == first   # measured once, kept


def _asymmetry(truth, model, *, degree=3, noise_um=0.02, seed=1, n=60):
    """nm by which "fit camera -> scan, then invert" and "fit scan -> camera"
    disagree on where scan points land in the camera (worst and RMS over a
    grid of the field), with ``noise_um`` localisation noise on both sides."""
    rng = np.random.default_rng(seed)
    camera = rng.uniform(10, 501, (n, 2))
    scan = truth(camera)
    camera_seen = camera + rng.normal(0, noise_um / PIXEL_UM, camera.shape)
    scan_seen = scan + rng.normal(0, noise_um, scan.shape)
    kwargs = {"residual_threshold": 1e6, "degree": degree}
    forward = fit_transform(model, camera_seen, scan_seen, **kwargs).transform
    backward = fit_transform(model, scan_seen, camera_seen, **kwargs).transform
    grid = np.stack(np.meshgrid(np.linspace(20, 491, 25), np.linspace(20, 491, 25), indexing="ij"), -1).reshape(-1, 2)
    probes = truth(grid)
    difference = np.linalg.norm(forward.inverse().map_points(probes) - backward.map_points(probes), axis=1)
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
    (20 nm localisation noise, 60 beads); nothing depends on it, it only has
    to stay well inside the localisation noise."""
    truth, model = ASYMMETRY_CASES[case]
    worst, rms = _asymmetry(truth, model)
    with capsys.disabled():
        print(f"\nfitting asymmetry, {case}: worst {worst:.2f} nm, RMS {rms:.2f} nm over the field")
    assert rms < 20.0 and worst < 60.0
