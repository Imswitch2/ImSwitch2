"""Why a calibration is ONE fit in a canonical direction with an EXACT inverse.

The evidence behind the design (``docs/image-transform-module-plan.md``,
"Why one fit and an exact inverse"), kept as a test so it is re-measured
whenever the fitting or the inverse changes. A simulated bead calibration
in the etSTED demo's geometry -- a 512 px camera at 50 nm/px, rotated 1.5°,
with 0, 1 or 3 % radial distortion at the corners -- 40 beads with 20 nm
localisation noise on BOTH sides; errors are the worst over the field
against the TRUE mapping, medians over trials. The options compared:

* fit A -> B and use its exact inverse for B -> A (the design);
* fit A -> B and B -> A independently (two sources of truth);
* the disagreement of the two fits as a "quality" number.

What it shows, and what the bounds below hold (loose on purpose: the
numbers are statistics of a simulation, the conclusions are not):

1. The accuracy of either direction does not depend on which way the fit
   ran, or on how the inverse is obtained: it is set by the noise and the
   model (the differences are a small fraction of the error itself).
2. One fit and its exact inverse close A -> B -> A to solver precision;
   two independent fits do not close.
3. The two fits' disagreement is not a quality measure: they share the same
   noisy pairs and are wrong together (they agree to a few nm while both
   are off by about 100 nm for a cubic).
"""
import numpy as np
import pytest

from imswitch.imcommon.algorithms.transforms import AffineTransform, PolynomialTransform
from imswitch.imcommon.algorithms.transforms import estimate

PX = 0.05                                   # µm per camera pixel (etSTED demo camera)
_TH = np.deg2rad(1.5)
_R = np.array([[np.cos(_TH), -np.sin(_TH)], [np.sin(_TH), np.cos(_TH)]]) * PX
_SHIFT = np.array([0.6, -0.4])
SIGMA_UM = 0.020                            # localisation noise on both sides
BEADS = 40
TRIALS = 20


def _truth(points, k):
    """Camera px -> scan µm: rotation, scale and ``k`` radial distortion at the corners."""
    c = points - 256.0
    r2 = (c ** 2).sum(1, keepdims=True) / (256.0 ** 2 * 2)
    return (c * (1 + k * r2)) @ _R.T + _SHIFT


def _fit(model, a, b):
    if model == "affine":
        return AffineTransform(estimate._fit_affine(a, b))
    return PolynomialTransform.fit(a, b, degree=3)


def _worst_nm(difference_um, valid=None):
    norms = np.linalg.norm(difference_um, axis=1)
    if valid is not None:
        norms = norms[valid]
    return float(norms.max()) * 1000.0


def simulate(model: str, k: float, *, trials: int = TRIALS, seed: int = 1) -> dict:
    """Median over ``trials`` of the worst error (nm) over a grid inside the
    calibrated field, for each design."""
    rng = np.random.default_rng(seed)
    grid = np.stack(np.meshgrid(np.linspace(40, 472, 30), np.linspace(40, 472, 30), indexing="ij"),
                    -1).reshape(-1, 2)
    rows = {name: [] for name in ("forward A->B fit", "backward exact inverse of A->B", "backward B->A fit",
                                  "forward exact inverse of B->A", "closure one fit + exact inverse (px)",
                                  "closure two fits", "disagreement of the two fits")}
    for _ in range(trials):
        camera_true = rng.uniform(20, 492, (BEADS, 2))
        scan_true = _truth(camera_true, k)
        camera = camera_true + rng.normal(0, SIGMA_UM / PX, camera_true.shape)
        scan = scan_true + rng.normal(0, SIGMA_UM, scan_true.shape)
        forward, backward = _fit(model, camera, scan), _fit(model, scan, camera)
        truth_scan = _truth(grid, k)
        fwd, ok_f = forward.map_points_masked(grid)
        inv, ok_i = forward.inverse().map_points_masked(truth_scan)
        back, ok_b = backward.map_points_masked(truth_scan)
        binv, ok_bi = backward.inverse().map_points_masked(grid)
        rows["forward A->B fit"].append(_worst_nm(fwd - truth_scan, ok_f))
        rows["backward exact inverse of A->B"].append(_worst_nm((inv - grid) * PX, ok_i))
        rows["backward B->A fit"].append(_worst_nm((back - grid) * PX, ok_b))
        # The exact inverse of the B->A fit answers points in the camera; compare with the truth there.
        rows["forward exact inverse of B->A"].append(_worst_nm(binv - truth_scan, ok_bi))
        round_trip, ok_rt = forward.inverse().map_points_masked(fwd)
        rows["closure one fit + exact inverse (px)"].append(float(np.abs(round_trip - grid)[ok_rt & ok_f].max()))
        two, ok_two = backward.map_points_masked(fwd)
        rows["closure two fits"].append(_worst_nm((two - grid) * PX, ok_two & ok_f))
        rows["disagreement of the two fits"].append(_worst_nm((back - inv) * PX, ok_b & ok_i))
    return {name: float(np.median(values)) for name, values in rows.items()}


CASES = {"affine": ("affine", 0.0), "cubic, 1 % distortion": ("polynomial", 0.01),
         "cubic, 3 % distortion": ("polynomial", 0.03)}


@pytest.fixture(scope="module")
def table():
    return {case: simulate(model, k) for case, (model, k) in CASES.items()}


def test_print_the_table(table, capsys):
    with capsys.disabled():
        print("\nworst error over the field against the truth (nm; median of "
              f"{TRIALS} trials, {BEADS} beads, {SIGMA_UM * 1000:.0f} nm noise on both sides)")
        names = list(next(iter(table.values())))
        print(f"{'':42s}" + "".join(f"{case:>24s}" for case in table))
        for name in names:
            print(f"{name:42s}" + "".join(f"{table[case][name]:24.3g}" for case in table))


@pytest.mark.parametrize("case", list(CASES))
def test_one_fit_and_its_exact_inverse_close(table, case):
    assert table[case]["closure one fit + exact inverse (px)"] < 1e-6


@pytest.mark.parametrize("case", list(CASES))
def test_the_direction_of_the_fit_does_not_set_the_accuracy(table, case):
    """Fitting A -> B or B -> A, and inverting exactly or fitting the other
    way, changes the worst error by less than a quarter of the error itself."""
    row = table[case]
    errors = [row["forward A->B fit"], row["forward exact inverse of B->A"]]
    assert abs(errors[0] - errors[1]) < 0.25 * min(errors)
    errors = [row["backward exact inverse of A->B"], row["backward B->A fit"]]
    assert abs(errors[0] - errors[1]) < 0.25 * min(errors)


@pytest.mark.parametrize("case", list(CASES))
def test_two_independent_fits_do_not_close_and_their_disagreement_is_no_quality_measure(table, case):
    row = table[case]
    assert row["closure two fits"] > 1e3 * row["closure one fit + exact inverse (px)"] * PX * 1000
    assert row["closure two fits"] > 0.1                                    # nm: they do not close
    # Both fits are off by far more than they disagree: agreement says nothing about accuracy.
    if case != "affine":
        assert row["disagreement of the two fits"] < 0.5 * row["forward A->B fit"]
