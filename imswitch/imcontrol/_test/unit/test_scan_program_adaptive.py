"""Adaptive rescanning (adaptive.py): each frame scans what changed, what
went stale, and a few random pixels; the merged image follows a moving
sample while scanning a fraction of the field. Simulated only."""
import json

import numpy as np
import pytest

from imswitch.imcontrol.model.scan_program.adaptive import AdaptiveError, AdaptiveRescan
from imswitch.imcontrol.model.scan_program.regions import plan_regions, region_scan_program
from imswitch.imcontrol.model.scan_program.trajectory import GridAccumulator, realize_trajectory

SETUP_FILE = 'imswitch/_data/user_defaults/imcontrol_setups/mock/point_scanning/expert_mock_scan_setup.json'
with open(SETUP_FILE) as _file:
    SETUP_DICT = json.load(_file)
LIMITS = {d: {k: SETUP_DICT['positioners'][d]['managerProperties'][k] for k in ('maxVelocityUmPerUs', 'maxAccelerationUmPerUs2')}
          for d in ('X', 'Y')}
RATE = 100_000
DWELL = 1e-5
PIXEL = 0.5
SHAPE = (40, 40)
FIRST = (-10.0, -10.0)


def _truth(frame):
    """A dim background (20 counts) with a bright disc (400) drifting right
    by one pixel per frame."""
    yy, xx = np.mgrid[0:SHAPE[0], 0:SHAPE[1]]
    disc = (yy - 20) ** 2 + (xx - 8 - frame) ** 2 <= 16
    return np.where(disc, 400.0, 20.0)


def _scan(mask, truth, rng):
    """Plan, realize and grid one regions frame of ``truth`` (counts per
    pixel, Poisson), as the engine would bin it."""
    plan = plan_regions(mask, first_um=FIRST, pixel_um=PIXEL, dwell_s=DWELL, limits=LIMITS)
    program = region_scan_program(plan, x_device='X', y_device='Y', approach_s=5e-3)
    realized = realize_trajectory(program, RATE, captured_um={'X': 0.0, 'Y': 0.0})
    bins = realized.window_bins()
    expected = np.where(bins >= 0, truth.ravel()[np.maximum(bins, 0)], 0.0)
    accumulator = GridAccumulator(realized.grid, 'counts')
    accumulator.add(bins, rng.poisson(expected).astype(float), realized.window_seconds())
    # the detector's image: a count rate (counts/s), NaN unscanned, and its coverage
    return accumulator.image(), accumulator.coverage(), plan


def test_a_moving_disc_is_followed_while_most_of_the_field_is_not_rescanned():
    rng = np.random.default_rng(1)
    adaptive = AdaptiveRescan(SHAPE, threshold=4.0, max_age=8, revisit=0.02, seed=3)
    fractions, durations = [], []

    def duration(mask):
        return plan_regions(mask, first_um=FIRST, pixel_um=PIXEL, dwell_s=DWELL,
                            limits=LIMITS).duration_s

    for frame in range(12):
        mask = adaptive.choose(adaptive.next_mask(), duration)
        image, coverage, plan = _scan(mask, _truth(frame), rng)
        merged = adaptive.merge(image, coverage)
        fractions.append(adaptive.summary(mask)['fraction'])
        durations.append(plan.duration_s)
    assert fractions[0] == 1.0                                  # the first frame is whole
    assert np.mean(fractions[1:]) < 0.5
    assert np.mean(durations[1:]) < 0.8 * durations[0]
    assert max(durations[1:]) <= durations[0] * (1 + 1e-9)       # never slower than whole
    # the merged image is the current sample: the disc where it is now
    truth = _truth(11)
    bright = merged * DWELL > 200                                 # counts per pixel
    assert np.array_equal(bright, truth > 200)
    assert np.isfinite(merged).all()


def test_stale_pixels_are_rescanned_by_age_even_without_change_or_revisits():
    adaptive = AdaptiveRescan((6, 6), max_age=3, revisit=0.0, margin_px=0, close_px=0)
    still = np.full((6, 6), 50.0)
    adaptive.merge(still)
    seen = []
    for _ in range(5):
        mask = adaptive.next_mask()
        seen.append(int(mask.sum()))
        adaptive.merge(np.where(mask, still, np.nan))
    assert seen == [0, 0, 0, 36, 0]                            # due once 3 frames unmeasured


def test_a_change_is_scored_against_counting_noise():
    adaptive = AdaptiveRescan((1, 3), threshold=3.0, max_age=0, revisit=0.0, margin_px=0,
                              close_px=0)
    adaptive.merge(np.array([[100.0, 100.0, 100.0]]))
    adaptive.merge(np.array([[100.0, 125.0, 140.0]]))           # 0, 2.2 and 3.4 sigma
    assert adaptive.next_mask().tolist() == [[False, False, True]]


def test_only_the_region_of_interest_is_ever_scanned():
    roi = np.zeros((8, 8), bool)
    roi[2:5, 2:6] = True
    adaptive = AdaptiveRescan((8, 8), roi=roi, revisit=1.0)
    assert np.array_equal(adaptive.next_mask(), roi)
    adaptive.merge(np.full((8, 8), 10.0))
    assert not (adaptive.next_mask() & ~roi).any()
    assert np.isnan(adaptive.image[~roi]).all()


def test_random_revisits_repeat_with_their_seed():
    def masks(seed):
        adaptive = AdaptiveRescan((20, 20), revisit=0.2, max_age=0, margin_px=0, close_px=0,
                                  block_px=2, seed=seed)
        adaptive.merge(np.ones((20, 20)))
        return adaptive.next_mask()
    assert np.array_equal(masks(5), masks(5)) and not np.array_equal(masks(5), masks(6))
    assert 20 < masks(5).sum() < 150 and masks(5).sum() % 4 == 0   # whole 2 x 2 blocks


@pytest.mark.parametrize('kwargs, message', [
    (dict(shape=(4,)), '2-D field'),
    (dict(shape=(4, 4), roi=np.zeros((4, 4), bool)), 'empty'),
    (dict(shape=(4, 4), roi=np.ones((3, 4), bool)), 'region of interest is'),
    (dict(shape=(4, 4), threshold=0), 'positive number'),
    (dict(shape=(4, 4), revisit=1.5), 'fraction from 0 to 1'),
    (dict(shape=(4, 4), max_age=-1), '0 or more'),
    (dict(shape=(4, 4), block_px=0), 'block_px 1 or more'),
])
def test_impossible_settings_are_refused(kwargs, message):
    with pytest.raises(AdaptiveError, match=message):
        AdaptiveRescan(**kwargs)


def test_a_frame_of_another_shape_is_refused():
    with pytest.raises(AdaptiveError, match='The frame is'):
        AdaptiveRescan((4, 4)).merge(np.ones((4, 5)))


def test_a_mask_slower_than_the_whole_field_is_replaced_by_it():
    adaptive = AdaptiveRescan((10, 10))
    sparse = np.zeros((10, 10), bool)
    sparse[::3, ::3] = True
    assert np.array_equal(adaptive.choose(sparse, lambda m: 5.0 if m.all() else 9.0),
                          adaptive.roi)
    assert np.array_equal(adaptive.choose(sparse, lambda m: 5.0 if m.all() else 1.0), sparse)


def test_a_rate_is_scored_by_its_counts_through_the_coverage():
    """The same change, given as counts or as a rate with its coverage, is the
    same number of standard deviations; a rate taken for counts is not."""
    dwell = 1e-5
    first, second = np.array([[100.0, 100.0]]), np.array([[100.0, 140.0]])   # counts
    by_counts = AdaptiveRescan((1, 2), max_age=0, revisit=0.0, margin_px=0, close_px=0)
    by_counts.merge(first)
    by_counts.merge(second)
    by_rate = AdaptiveRescan((1, 2), max_age=0, revisit=0.0, margin_px=0, close_px=0)
    coverage = np.full((1, 2), dwell)
    by_rate.merge(first / dwell, coverage)
    by_rate.merge(second / dwell, coverage)
    assert np.allclose(by_rate.score, by_counts.score)
    assert by_rate.next_mask().tolist() == [[False, True]]
    with pytest.raises(AdaptiveError, match='no use with counts=False'):
        by_rate.merge(second, coverage, counts=False)
