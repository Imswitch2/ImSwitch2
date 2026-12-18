"""How to record a ROI: SNR from the frame itself, and suggestions.

**Suggestions only.** Nothing here changes a detector, a laser or a scan;
the panel shows the text and the numbers, the user decides.

**SNR.** Pixels are turned into photo-electrons with the detector's gain
and offset (:class:`DetectorNoise`; gain 1 and offset 0 when unknown, which
makes the SNR a relative figure). The signal is the ROI's mean above the
mean of an empty patch; the read noise is what the patch's variance has
beyond its shot noise (or the calibrated value). The SNR of the ROI's mean
over ``n`` pixels after a dwell (or exposure, or averaging) factor ``k``:

    SNR(k) = k S sqrt(n) / sqrt(k (S + B) + r^2)

with S the signal and B the background per pixel (e-), r the read noise.
In the simulation behind the design, ROIs starting at SNR 4.5 or more
landed at 9.6 to 10.4 after advice for SNR 10; at SNR around 3 one frame is
optimistic (8.2 reached), so the panel re-measures after a change.

**Order of suggestions.** Dwell or exposure first (the least light for
the SNR: the camera is read once), then averaging frames (the same exposure
per frame, but every frame adds read noise, so it needs as much light or
more), then laser power last: near saturation power gains less (4x power
gave SNR 11.8 where 4x dwell gave 12.9 in the simulation) and bleaches more
per detected photon. Every suggestion that adds light says by how much (the dose
factor); phototoxicity starts before bleaching shows (Icha 2017,
doi:10.1002/bies.201700003; Laissue 2017, doi:10.1038/nmeth.4344).

**Bleaching budget.** :func:`fit_bleaching` fits the decay of a ROI's
signal per unit light against the cumulative light (single exponential,
weighted by counts). :func:`plan_budget` then says how many frames stay
above a target SNR as is, and with compensation (the light raised to hold
the signal, capped at ``cap`` times the starting dose, default 2, set by
the user). Compensation does not create photons, it spends them sooner: in
the simulation it gave 27 frames above SNR 10 instead of 15 for 1.9x the
light, and the signal collapsed earlier afterwards.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

DEFAULT_TARGET_SNR = 10.0
DEFAULT_MAX_FACTOR = 8.0
#: Default cap on the light dose of bleaching compensation (x the starting dose).
DEFAULT_COMPENSATION_CAP = 2.0


@dataclass(frozen=True)
class DetectorNoise:
    gain_e_per_adu: float = 1.0
    offset_adu: float = 0.0
    read_noise_e: float | None = None     # None: estimated from the empty patch
    saturation_adu: float | None = None
    calibrated: bool = False


@dataclass(frozen=True)
class SnrEstimate:
    signal_e: float          # mean per pixel above background
    background_e: float      # per pixel
    read_noise_e: float
    n_pixels: int
    saturated_fraction: float
    calibrated: bool

    def snr(self, factor: float = 1.0) -> float:
        k = float(factor)
        var = k * (self.signal_e + self.background_e) + self.read_noise_e ** 2
        if self.signal_e <= 0 or var <= 0:
            return 0.0
        return k * self.signal_e * math.sqrt(self.n_pixels) / math.sqrt(var)

    def snr_averaged(self, frames: int) -> float:
        """SNR of the ROI's mean over ``frames`` averaged frames: the camera
        is read once per frame, so the read noise counts ``frames`` times."""
        return math.sqrt(max(int(frames), 1)) * self.snr(1.0)

    def frames_for(self, target: float) -> float:
        now = self.snr(1.0)
        return math.inf if now <= 0 else (float(target) / now) ** 2

    def factor_for(self, target: float) -> float:
        """The dwell/averaging factor that predicts ``target`` (inf when the
        ROI has no signal)."""
        S, B, r2, n, T = self.signal_e, self.background_e, self.read_noise_e ** 2, self.n_pixels, float(target)
        if S <= 0:
            return math.inf
        a = S * S * n
        b = T * T * (S + B)
        c = T * T * r2
        return (b + math.sqrt(b * b + 4 * a * c)) / (2 * a)


def estimate_snr(roi_pixels, background_pixels, noise: DetectorNoise | None = None) -> SnrEstimate:
    """SNR of a ROI's mean from its pixels and an empty patch's pixels (ADU)."""
    noise = noise or DetectorNoise()
    roi = np.asarray(roi_pixels, dtype=np.float64).ravel()
    bg = np.asarray(background_pixels, dtype=np.float64).ravel()
    if roi.size == 0 or bg.size < 2:
        raise ValueError("SNR needs the ROI's pixels and at least two background pixels")
    g = float(noise.gain_e_per_adu)
    roi_e = (roi - noise.offset_adu) * g
    bg_e = (bg - noise.offset_adu) * g
    background = max(float(bg_e.mean()), 0.0)
    if noise.read_noise_e is not None:
        read = float(noise.read_noise_e)
    else:
        read = math.sqrt(max(float(bg_e.var(ddof=1)) - background, 0.0))
    saturated = float(np.mean(roi >= noise.saturation_adu)) if noise.saturation_adu else 0.0
    return SnrEstimate(signal_e=float(roi_e.mean()) - background, background_e=background, read_noise_e=read,
                       n_pixels=int(roi.size), saturated_fraction=saturated, calibrated=bool(noise.calibrated))


@dataclass(frozen=True)
class Suggestion:
    action: str              # "none", "average", "dwell", "power", "unreachable", "saturated"
    factor: float
    predicted_snr: float
    dose_factor: float
    text: str


def suggest(estimate: SnrEstimate, target_snr: float = DEFAULT_TARGET_SNR,
            max_factor: float = DEFAULT_MAX_FACTOR) -> list[Suggestion]:
    """What would bring the ROI to ``target_snr``: dwell, averaging, power."""
    now = estimate.snr()
    if estimate.saturated_fraction > 0:
        return [Suggestion("saturated", 1.0, now, 1.0,
                           f"{estimate.saturated_fraction:.0%} of the ROI's pixels are saturated: lower the dwell, "
                           "exposure or power before judging its SNR")]
    if now >= target_snr:
        return [Suggestion("none", 1.0, now, 1.0, f"SNR {now:.1f}: already at or above the target {target_snr:g}")]
    k = estimate.factor_for(target_snr)
    if not math.isfinite(k) or k > max_factor:
        best = estimate.snr(max_factor)
        return [Suggestion("unreachable", max_factor, best, max_factor,
                           f"SNR {now:.1f}: even {max_factor:g}x the light reaches only {best:.1f}. Consider binning "
                           "2x2, a larger ROI, or accept a lower SNR")]
    frames = int(math.ceil(estimate.frames_for(target_snr) - 1e-9))
    out = [Suggestion("dwell", k, target_snr, k, f"SNR {now:.1f}: dwell or exposure x{k:.1f} (light x{k:.1f})")]
    if frames <= max_factor:
        out.append(Suggestion("average", float(frames), estimate.snr_averaged(frames), float(frames),
                              f"SNR {now:.1f}: average {frames} frames (SNR {estimate.snr_averaged(frames):.1f}, "
                              f"light x{frames}; each frame adds read noise)"))
    out.append(Suggestion("power", k, target_snr, k,
                          f"SNR {now:.1f}: laser power x{k:.1f} (light x{k:.1f}; gains less near saturation and "
                          "bleaches more per photon)"))
    return out


@dataclass(frozen=True)
class BleachFit:
    dose_per_e_fold: float    # light (in units of one starting-frame dose) that bleaches to 1/e
    frames_used: int


def fit_bleaching(signals, doses, light_before=None) -> BleachFit | None:
    """``signals``: the ROI's background-subtracted signal per frame (e-);
    ``doses``: each measured frame's light, in units of one starting frame;
    ``light_before``: the light the sample received before each measured
    frame, in the same unit (default: the sum of the earlier ``doses``;
    give it when frames were exposed but not measured, e.g. skipped live
    frames or continuous illumination). Fits log(signal per dose) against
    it, weighted by the counts (Poisson). None when it cannot be fitted or
    the signal does not fall."""
    s = np.asarray(signals, dtype=np.float64)
    d = np.asarray(doses, dtype=np.float64)
    if s.size != d.size or s.size < 3 or np.any(d <= 0):
        return None
    ok = s > 0
    if ok.sum() < 3:
        return None
    before = (np.concatenate([[0.0], np.cumsum(d)[:-1]]) if light_before is None
              else np.asarray(light_before, dtype=np.float64))
    if before.size != s.size:
        return None
    x, y, w = before[ok], np.log(s[ok] / d[ok]), s[ok]
    W = w.sum()
    xm, ym = (w * x).sum() / W, (w * y).sum() / W
    sxx = (w * (x - xm) ** 2).sum()
    if sxx <= 0:
        return None
    slope = (w * (x - xm) * (y - ym)).sum() / sxx
    if slope >= 0:
        return None
    return BleachFit(dose_per_e_fold=-1.0 / slope, frames_used=int(ok.sum()))


@dataclass(frozen=True)
class BudgetPlan:
    frames_as_is: int
    frames_compensated: int
    dose_compensated: float        # total light with compensation, in starting-frame doses
    cap: float
    n_frames: int

    def text(self, target_snr: float) -> str:
        return (f"at this bleaching rate: {self.frames_as_is} of {self.n_frames} frames stay at SNR >= "
                f"{target_snr:g} as is; {self.frames_compensated} with compensation capped at {self.cap:g}x, for "
                f"{self.dose_compensated / self.n_frames:.1f}x the light. Compensation spends the dye sooner; "
                "it does not add photons")


def plan_budget(estimate: SnrEstimate, fit: BleachFit, n_frames: int, *, target_snr: float = DEFAULT_TARGET_SNR,
                cap: float = DEFAULT_COMPENSATION_CAP) -> BudgetPlan:
    """Frames above ``target_snr`` without and with compensation, from the
    first frame's SNR estimate and the fitted bleaching rate."""
    cap = float(cap)
    if not cap >= 1.0:          # also refuses NaN
        raise ValueError(f"the compensation cap is a multiple of the starting dose and must be >= 1, not {cap}")
    if int(n_frames) < 1:
        raise ValueError(f"a time-lapse needs at least one frame, not {n_frames}")

    def run(compensate: bool):
        alive, total, frames = 1.0, 0.0, 0
        for _ in range(int(n_frames)):
            dose = min(1.0 / alive, cap) if compensate else 1.0
            frame = SnrEstimate(estimate.signal_e * alive, estimate.background_e, estimate.read_noise_e,
                                estimate.n_pixels, 0.0, estimate.calibrated)
            if frame.snr(dose) >= target_snr:
                frames += 1
            total += dose
            alive *= math.exp(-dose / fit.dose_per_e_fold)
        return frames, total

    as_is, _ = run(False)
    compensated, dose = run(True)
    return BudgetPlan(as_is, compensated, dose, cap, int(n_frames))
