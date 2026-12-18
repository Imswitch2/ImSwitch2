"""Re-gridding a recorded trajectory: lag, gap fill, binning (Qt-free).

The synthetic scan: a known smooth image, a bidirectional raster (every row
swept right, then left) whose galvo follows its command 40 µs late, sampled
into windows with known commanded centres.
"""

import numpy as np
import pytest

from imswitch.improcess.analysis.trajectory_regrid import (
    MIN_DIRECTION_WINDOWS, RegridError, RegridGrid, fill_gaps, fit_lag, regrid,
    window_positions, window_times,
)

PIXEL = 1.0
NX, NY = 36, 24
WINDOW_S = 4e-6
TRUE_LAG_S = 40e-6
#: 1.5 px in 40 µs
SPEED = 1.5 * PIXEL / TRUE_LAG_S                 # µm/s
GRID = RegridGrid(("x", "y"), (0.0, 0.0), PIXEL, (NX, NY))


def truth_at(x, y):
    """A smooth image: blobs of 3-px sigma on an offset."""
    out = 10.0 + 0 * x
    for cx, cy, amp in ((9, 6, 80.0), (24, 8, 60.0), (14, 17, 100.0), (29, 18, 70.0)):
        out = out + amp * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * 3.0 ** 2))
    return out


def raster(rows=NY, turn_windows=12, lag_s=TRUE_LAG_S, bidirectional=True):
    """Windows of a raster: returns values, seconds, centres, active, truth path."""
    knots_t, knots_xy, active_t = [0.0], [(0.0, 0.0)], []
    t = 0.0
    sweep = (NX - 1) * PIXEL / SPEED
    turn = turn_windows * WINDOW_S
    x_end = {0: 0.0, 1: (NX - 1) * PIXEL}
    for row in range(rows):
        for direction in ((0, 1) if bidirectional else (0,)):
            x0, x1 = x_end[direction], x_end[1 - direction]
            knots_t.append(t + 0.0)
            knots_xy.append((x0, float(row)))
            t += sweep
            knots_t.append(t)
            knots_xy.append((x1, float(row)))
            active_t.append((t - sweep, t))
            if not bidirectional:                       # flyback to the left edge
                t += turn
                knots_t.append(t)
                knots_xy.append((x_end[0], float(row)))
            else:
                t += turn
                knots_t.append(t)
                knots_xy.append((x1, float(row) + (1.0 if direction == 1 else 0.0)))
    kt = np.array(knots_t)
    # knots with equal times (start of a sweep = end of a turn) are one point
    keep = np.concatenate([[True], np.diff(kt) > 0])
    kt, kxy = kt[keep], np.array(knots_xy)[keep]
    count = int(np.floor(kt[-1] / WINDOW_S))
    seconds = np.full(count, WINDOW_S)
    t_k = window_times(seconds)
    cx = lambda tt: np.vstack([np.interp(tt, kt, kxy[:, 0]), np.interp(tt, kt, kxy[:, 1])]).T
    centres = cx(t_k)
    actual = cx(t_k - lag_s)
    values = truth_at(actual[:, 0], actual[:, 1])
    inside = np.zeros(count, dtype=bool)
    for a, b in active_t:
        inside |= (t_k > a) & (t_k < b)
    # active = runs of windows within a sweep, as [first, stop) pairs
    edges = np.flatnonzero(np.diff(np.concatenate([[0], inside.view(np.int8), [0]])))
    active = [[int(a), int(b)] for a, b in zip(edges[::2], edges[1::2])]
    return values, seconds, centres, active


@pytest.fixture(scope="module")
def scan():
    return raster()


def pixel_truth():
    ys, xs = np.mgrid[0:NY, 0:NX]
    return truth_at(xs.astype(float), ys.astype(float))


def rmse(image, coverage):
    both = np.isfinite(image) & (coverage > 0)
    return float(np.sqrt(np.mean((image[both] - pixel_truth()[both]) ** 2)))


def test_window_positions_shift_back_along_the_path():
    seconds = np.full(100, 1e-6)
    centres = np.column_stack([np.arange(100) * 0.1, np.zeros(100)])    # 0.1 µm per window
    moved = window_positions(seconds, centres, (10e-6, 0.0))
    # ten windows of lag = 1.0 µm back, clamped at the start of the path
    assert moved[50, 0] == pytest.approx(centres[40, 0])
    assert moved[3, 0] == centres[0, 0]
    assert np.array_equal(moved[:, 1], centres[:, 1])
    assert np.array_equal(window_positions(seconds, centres), centres)


def test_regrid_without_lag_bins_as_the_recorder_does():
    """Nearest bin, Σ(value·s)/Σs, coverage in seconds, NaN where nothing."""
    grid = RegridGrid(("x", "y"), (0.0, 0.0), 1.0, (3, 2))
    centres = np.array([[0.1, 0.0], [0.2, 0.1], [2.0, 1.0], [2.1, 0.9]])
    seconds = np.array([1.0, 3.0, 2.0, 2.0])
    values = np.array([10.0, 20.0, 5.0, 7.0])
    image, coverage, filled = regrid(values, seconds, centres, grid, "mean", fill_px=0)
    assert image.shape == (2, 3)
    assert image[0, 0] == pytest.approx((10 * 1 + 20 * 3) / 4)
    assert image[1, 2] == pytest.approx(6.0)
    assert coverage[0, 0] == 4.0 and coverage[1, 2] == 4.0
    assert np.isnan(image[0, 1]) and coverage[0, 1] == 0 and not filled.any()
    counts, _, _ = regrid(values, seconds, centres, grid, "counts", fill_px=0)
    assert counts[0, 0] == pytest.approx(30 / 4)


def test_regrid_agrees_with_the_recorders_accumulator():
    pytest.importorskip("imswitch.imcontrol.model.scan_program.trajectory")
    from imswitch.imcontrol.model.scan_program.trajectory import Grid, GridAccumulator
    rng = np.random.default_rng(3)
    centres = rng.uniform(0, 9, size=(400, 2))
    seconds = rng.uniform(1e-6, 3e-6, size=400)
    values = rng.poisson(20, size=400).astype(float)
    for measurement in ("counts", "mean"):
        recorder_grid = Grid(("x", "y"), (0.0, 0.0), 1.0, (10, 10))
        accumulator = GridAccumulator(recorder_grid, measurement)
        accumulator.add(recorder_grid.flat_index(centres), values, seconds)
        image, coverage, _ = regrid(values, seconds, centres, RegridGrid.from_dict(
            recorder_grid.as_dict()), measurement, fill_px=0)
        assert np.allclose(image, accumulator.image(), equal_nan=True)
        assert np.allclose(coverage, accumulator.coverage())


def test_inactive_windows_are_never_binned(scan):
    values, seconds, centres, active = scan
    assert 0 < len(active) < len(values)
    inactive = np.ones(len(values), dtype=bool)
    for a, b in active:
        inactive[a:b] = False
    poisoned = values.copy()
    poisoned[inactive] = 1e9
    image, coverage, _ = regrid(poisoned, seconds, centres, GRID, "mean", active)
    assert np.nanmax(image) < 200
    assert coverage.sum() == pytest.approx(seconds[~inactive].sum())
    # with no active list every window is binned: the poison shows
    everything, _, _ = regrid(poisoned, seconds, centres, GRID, "mean")
    assert np.nanmax(everything) > 1e6


def test_fit_lag_recovers_the_galvo_lag(scan):
    values, seconds, centres, active = scan
    fit = fit_lag(values, seconds, centres, GRID, "mean", active, 200e-6, axis=0)
    print(f"fitted lag {fit.lag_s * 1e6:.2f} us (true 40), {fit.pixels} px, "
          f"residual {fit.residual:.2e} vs {fit.residual_at_zero:.2e} at 0")
    assert fit.ok
    assert fit.lag_s == pytest.approx(TRUE_LAG_S, rel=0.10)
    assert fit.residual < 0.1 * fit.residual_at_zero
    assert fit.pixels > 0.8 * NX * NY


def test_fit_lag_on_counts_with_noise():
    values, seconds, centres, active = raster()
    rng = np.random.default_rng(1)
    counts = rng.poisson(values * seconds * 1e3 * 20)       # a few hundred counts per pixel
    fit = fit_lag(counts, seconds, centres, GRID, "counts", active, 200e-6, axis=0)
    assert fit.ok and fit.lag_s == pytest.approx(TRUE_LAG_S, rel=0.10)


def test_correcting_the_lag_gives_a_better_image(scan):
    values, seconds, centres, active = scan
    fit = fit_lag(values, seconds, centres, GRID, "mean", active, 200e-6, axis=0)
    raw, raw_cov, _ = regrid(values, seconds, centres, GRID, "mean", active, fill_px=0)
    fixed, fixed_cov, _ = regrid(values, seconds, centres, GRID, "mean", active,
                                 lag_s=(fit.lag_s, 0.0), fill_px=0)
    before, after = rmse(raw, raw_cov), rmse(fixed, fixed_cov)
    print(f"RMSE against the truth: uncorrected {before:.2f}, corrected {after:.2f} "
          f"(image range {pixel_truth().max() - pixel_truth().min():.0f})")
    assert after < 0.5 * before


def test_a_one_directional_scan_refuses_to_fit():
    values, seconds, centres, active = raster(bidirectional=False)
    fit = fit_lag(values, seconds, centres, GRID, "mean", active, 200e-6, axis=0)
    assert not fit.ok and fit.lag_s == 0.0
    assert "bidirectional" in fit.refused
    # the slow axis never reverses within a pass
    assert not fit_lag(values, seconds, centres, GRID, "mean", active, 200e-6, axis=1).ok


def test_a_fit_refuses_when_the_directions_share_no_pixels():
    # every row swept one way only on even rows (right) and odd rows (left),
    # at different rows: no pixel is seen in both directions
    values, seconds, centres, active = raster(bidirectional=True)
    centres = centres.copy()
    centres[:, 1] = np.floor(centres[:, 1]) * 2.0        # rows twice as far apart
    grid = RegridGrid(("x", "y"), (0.0, 0.0), 1.0, (NX, 2 * NY))
    # shift the left sweeps by one row so the pairs no longer coincide
    t = window_times(seconds)
    moving_left = np.gradient(centres[:, 0], t) < 0
    centres[moving_left, 1] += 1.0
    fit = fit_lag(values, seconds, centres, grid, "mean", active, 200e-6, axis=0)
    assert not fit.ok and "share only" in fit.refused


def test_gap_fill_fills_only_one_pixel_holes():
    rng = np.random.default_rng(0)
    image = 50 + rng.normal(0, 1, (12, 14))
    coverage = np.ones_like(image)
    # a one-pixel hole in the interior, a 2 x 2 hole, an unscanned block,
    # and a hole in the array corner
    for y, x in ((4, 4), (7, 8), (7, 9), (8, 8), (8, 9), (0, 0)):
        image[y, x], coverage[y, x] = np.nan, 0
    image[:3, 10:] = np.nan
    coverage[:3, 10:] = 0
    out, filled = fill_gaps(image, coverage, 1)
    assert filled[4, 4] and np.isfinite(out[4, 4])
    assert abs(out[4, 4] - 50) < 5
    assert not filled[7:9, 8:10].any()                      # a 2 x 2 hole is wider than 1 px
    assert np.isnan(out[7:9, 8:10]).all()
    assert not filled[0, 0] and np.isnan(out[0, 0])         # corner: nothing beyond it
    assert not filled[:3, 10:].any() and np.isnan(out[:3, 10:]).all()
    assert filled.sum() == 1
    measured = np.isfinite(image)
    assert np.array_equal(out[measured], image[measured])     # measured pixels untouched
    two, filled2 = fill_gaps(image, coverage, 2)
    assert filled2[7:9, 8:10].all()                         # reach 2 closes the 2 x 2 hole
    assert not filled2[:3, 10:].any()
    none, filled0 = fill_gaps(image, coverage, 0)
    assert not filled0.any() and np.array_equal(none, image, equal_nan=True)


def test_gap_fill_weights_by_coverage():
    image = np.array([[10.0, 10.0, 10.0], [10.0, np.nan, 40.0], [10.0, 10.0, 10.0]])
    coverage = np.array([[1.0, 1, 1], [1, 0, 9], [1, 1, 1]])
    out, filled = fill_gaps(image, coverage, 1)
    assert filled[1, 1]
    assert out[1, 1] == pytest.approx((7 * 10 + 9 * 40) / 16)


def test_regrid_reports_what_it_filled(scan):
    values, seconds, centres, active = scan
    sparse = np.ones(len(values), dtype=bool)
    # thin the windows so a few pixels come out empty
    sparse[::3] = False
    image, coverage, filled = regrid(np.where(sparse, values, np.nan), seconds, centres,
                                     GRID, "mean", active, lag_s=(TRUE_LAG_S, 0.0), fill_px=1)
    assert np.array_equal(filled, np.isfinite(image) & (coverage == 0))
    assert (coverage[filled] == 0).all()


def test_bad_input_is_refused_with_a_reason():
    with pytest.raises(RegridError, match="two devices"):
        RegridGrid.from_dict({"devices": ["x"], "first_um": [0], "pixel_um": 1, "shape": [4]})
    with pytest.raises(RegridError, match="incomplete"):
        RegridGrid.from_dict({"devices": ["x", "y"]})
    with pytest.raises(RegridError, match="same windows"):
        regrid(np.ones(3), np.ones(4), np.zeros((3, 2)), GRID, "mean")
    with pytest.raises(RegridError, match="0 to 3"):
        fill_gaps(np.ones((3, 3)), np.ones((3, 3)), 4)
    assert MIN_DIRECTION_WINDOWS > 1
