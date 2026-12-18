"""Auto ROI advisor: SNR from one frame, suggestions, bleaching budget.

Pinned to the simulation behind the design (``docs/auto-roi.rst``): a ROI of
50 pixels, Poisson signal and background, 1.6 e- read noise.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from imswitch.imcontrol.model.autoroi.advisor import (DEFAULT_COMPENSATION_CAP, DetectorNoise, SnrEstimate,
                                                      estimate_snr, fit_bleaching, plan_budget, suggest)

READ = 1.6
N = 50


def _frame(rng, signal, background, factor=1.0, n=N):
    roi = rng.poisson(factor * (signal + background), n) + rng.normal(0, READ, n)
    patch = rng.poisson(factor * background, 4 * n) + rng.normal(0, READ, 4 * n)
    return roi, patch


def _true_snr(rng, signal, background, factor=1.0, repeats=400):
    means = [(_frame(rng, signal, background, factor)[0].mean() - factor * background) for _ in range(repeats)]
    return float(np.mean(means) / np.std(means))


def test_one_frame_estimate_is_close_to_the_true_snr():
    rng = np.random.default_rng(0)
    estimates = [estimate_snr(*_frame(rng, 5.0, 2.0)).snr() for _ in range(40)]
    assert np.median(estimates) == pytest.approx(_true_snr(rng, 5.0, 2.0), rel=0.15)


@pytest.mark.parametrize("signal, background", [(2.5, 2.0), (2.5, 10.0), (5.0, 10.0)])
def test_the_advised_dwell_reaches_the_target_when_the_roi_starts_above_snr_4(signal, background):
    rng = np.random.default_rng(1)
    factors = []
    for _ in range(20):
        options = suggest(estimate_snr(*_frame(rng, signal, background)), target_snr=10)
        factors.append(next(o.factor for o in options if o.action == "dwell"))
    reached = _true_snr(rng, signal, background, factor=float(np.median(factors)))
    assert 9.0 <= reached <= 11.5


def test_the_factor_is_the_root_of_the_snr_formula():
    est = SnrEstimate(signal_e=2.0, background_e=3.0, read_noise_e=1.6, n_pixels=50, saturated_fraction=0.0,
                      calibrated=False)
    k = est.factor_for(10.0)
    assert est.snr(k) == pytest.approx(10.0, rel=1e-9)


def test_suggestions_come_dwell_first_and_say_the_extra_light():
    est = SnrEstimate(2.0, 2.0, 1.6, 50, 0.0, False)
    actions = [s.action for s in suggest(est)]
    assert actions == ["dwell", "average", "power"]
    assert all(s.dose_factor > 1 and "light x" in s.text for s in suggest(est))


def test_averaging_counts_the_read_noise_of_every_frame():
    """Review: S=1, B=2, r=3, 4 frames is SNR 2.58, not the 3.90 of a 4x dwell."""
    est = SnrEstimate(1.0, 2.0, 3.0, 1, 0.0, False)
    assert est.snr_averaged(4) == pytest.approx(2 * 1.0 / math.sqrt(1 + 2 + 9) * 1, rel=1e-9)
    assert est.snr(4) > est.snr_averaged(4)
    rng = np.random.default_rng(9)
    reads = [np.mean([rng.poisson(3.0) + rng.normal(0, 3.0) - 2.0 for _ in range(4)]) for _ in range(20000)]
    assert est.snr_averaged(4) == pytest.approx(np.mean(reads) / np.std(reads), rel=0.05)
    out = {s.action: s for s in suggest(SnrEstimate(1.0, 2.0, 3.0, 400, 0.0, False))}
    assert out["average"].dose_factor >= out["dwell"].dose_factor


def test_a_roi_already_good_needs_nothing_and_a_hopeless_one_is_called_unreachable():
    assert suggest(SnrEstimate(20.0, 2.0, 1.6, 50, 0.0, False))[0].action == "none"
    hopeless = suggest(SnrEstimate(0.2, 10.0, 1.6, 50, 0.0, False), max_factor=8)
    assert [s.action for s in hopeless] == ["unreachable"] and "binning" in hopeless[0].text


def test_saturated_pixels_are_reported_before_any_snr_advice():
    roi = np.full(50, 4095.0)
    out = suggest(estimate_snr(roi, np.full(200, 100.0) + np.arange(200) % 3,
                               DetectorNoise(saturation_adu=4095)))
    assert out[0].action == "saturated" and "100%" in out[0].text


def test_calibration_turns_adu_into_electrons():
    rng = np.random.default_rng(2)
    roi_e, patch_e = _frame(rng, 5.0, 2.0)
    gain, offset = 0.5, 100.0
    est = estimate_snr(roi_e / gain + offset, patch_e / gain + offset,
                       DetectorNoise(gain_e_per_adu=gain, offset_adu=offset, read_noise_e=READ, calibrated=True))
    assert est.calibrated and est.signal_e == pytest.approx(5.0, abs=1.0) and est.background_e == pytest.approx(2.0, abs=0.5)


def _bleaching_series(rng, d0=40.0, frames=12, signal=6.0, background=2.0):
    alive, signals = 1.0, []
    for _ in range(frames):
        roi, patch = _frame(rng, signal * alive, background)
        signals.append(roi.mean() - patch.mean())
        alive *= math.exp(-1.0 / d0)
    return np.array(signals)


def test_the_bleaching_rate_is_recovered_from_the_roi_signal():
    rng = np.random.default_rng(3)
    fits = [fit_bleaching(_bleaching_series(rng, frames=30), np.ones(30)).dose_per_e_fold for _ in range(30)]
    assert np.median(fits) == pytest.approx(40.0, rel=0.15)


def test_light_received_between_measured_frames_counts_in_the_fit():
    """Review: with every second frame skipped, the light axis must count the
    skipped exposures, or the rate per frame comes out doubled."""
    rng = np.random.default_rng(5)
    series = _bleaching_series(rng, frames=60)[::2]                 # measured every 2nd frame
    fit = fit_bleaching(series, np.ones(series.size), light_before=np.arange(series.size) * 2.0)
    assert fit.dose_per_e_fold == pytest.approx(40.0, rel=0.2)
    naive = fit_bleaching(series, np.ones(series.size))
    assert naive.dose_per_e_fold == pytest.approx(20.0, rel=0.2)


def test_no_fit_without_a_decay():
    assert fit_bleaching([5.0, 5.0, 5.0, 5.0], [1, 1, 1, 1]) is None
    assert fit_bleaching([5.0, 4.0], [1, 1]) is None


def test_the_budget_planner_reproduces_the_simulation():
    """Simulation: 15 frames above SNR 10 as is; 27 with a 2x cap at 1.9x the
    light; 31 with a 4x cap at 3.5x."""
    est = SnrEstimate(6.0, 2.0, READ, N, 0.0, False)
    fit = type("Fit", (), {"dose_per_e_fold": 40.0})()
    plan2 = plan_budget(est, fit, 120, target_snr=10)
    plan4 = plan_budget(est, fit, 120, target_snr=10, cap=4.0)
    assert DEFAULT_COMPENSATION_CAP == 2.0 and plan2.cap == 2.0
    assert plan2.frames_as_is == 15
    assert 25 <= plan2.frames_compensated <= 29 and 1.7 <= plan2.dose_compensated / 120 <= 2.0
    assert 29 <= plan4.frames_compensated <= 33 and plan4.dose_compensated > plan2.dose_compensated
    assert "does not add photons" in plan2.text(10)


def test_a_cap_below_one_is_refused():
    est = SnrEstimate(6.0, 2.0, READ, N, 0.0, False)
    fit = type("Fit", (), {"dose_per_e_fold": 40.0})()
    for cap in (0.5, float("nan")):
        with pytest.raises(ValueError, match=">= 1"):
            plan_budget(est, fit, 10, cap=cap)
    with pytest.raises(ValueError, match="at least one frame"):
        plan_budget(est, fit, 0)
