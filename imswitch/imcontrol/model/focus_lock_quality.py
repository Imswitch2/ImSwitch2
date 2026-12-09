"""Focus-lock frame trust, hold/lost state machine, bounded relock and
persistence -- the parts of the focus lock that need no Qt and no hardware.

The controller (``FocusLockController``) owns timing, widgets and the
actuator; this module only answers questions:

* :func:`measure_frame` -- the per-frame features of the reflected spot
  (row profile, intensity, width, second peak, saturation, clipping, a frame
  signature) plus, against a stored :class:`SpotReference`, the normalised
  cross-correlation (NCC) value and the sub-pixel shift it implies.
* :func:`assess_frame` -- is this frame trustworthy?  A verdict built from
  independent tests, each with its own threshold and each reported by name.
* :class:`LockSupervisor` -- locked / holding / lost with hysteresis and N
  consecutive good frames; paused for orchestrators.
* :func:`plan_relock_step` -- one clamped Z step toward the setpoint.
* :func:`save_lock_state` / :func:`load_lock_state` -- atomic JSON per setup
  and per focus actuator.

Units: positions on the camera are rows (px) of the focus camera frame; Z is
in micrometres of the focus actuator; the calibration is the slope of signal
against Z in px/µm (what the focus-lock calibration sweep fits).
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import tempfile
import time
import zlib
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

#: Half-height of the spot window, rows (matches the controller's estimator).
WINDOW_HALF = 50
#: Fraction of the background-subtracted peak below which pixels are ignored
#: for centroid, width and intensity (matches the controller's estimator).
THRESHOLD_FRACTION = 0.10
#: Largest displacement (rows) the correlation searches either way.
MAX_SHIFT_PX = 40


# ---------------------------------------------------------------------------
# Per-frame features
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FrameFeatures:
    centroid: float                 # thresholded row centroid, frame rows
    peakAboveBackground: float      # filtered peak minus frame background
    noise: float                    # robust noise of the filtered frame
    intensity: float                # integrated thresholded spot signal
    width: float                    # RMS width of the thresholded row profile
    secondPeakRatio: float          # strongest maximum outside the window / peak (nan: not tested)
    saturatedFraction: float        # of the raw spot window (nan: no level known)
    clipped: bool                   # thresholded spot touches the frame edge
    signature: int                  # crc of a raw subsample (duplicate detection)
    correlation: float = float('nan')   # NCC with the reference (nan: none)
    correlationPosition: float = float('nan')  # reference centroid + NCC shift
    profile: Optional[np.ndarray] = None       # background-subtracted, ref band
    profileStart: int = 0
    colLo: int = 0
    colHi: int = 0
    peakPosition: float = float('nan')         # sub-pixel maximum of the row profile
    peakRow: Optional[int] = None
    peakCol: Optional[int] = None
    frameShape: Optional[tuple] = None
    spotWindow: Optional[tuple] = None       # row start/end, column start/end
    clippedEdges: tuple = ()

    @property
    def snr(self) -> float:
        return self.peakAboveBackground / max(self.noise, 1e-9)


@dataclass(frozen=True)
class SpotReference:
    """What the spot looked like when the lock was engaged."""
    profile: np.ndarray             # background-subtracted row profile
    start: int                      # frame row of profile[0]
    colLo: int
    colHi: int
    centroid: float
    intensity: float
    width: float
    peak: float
    createdAt: float = 0.0
    peakOffset: float = 0.0         # centroid - profile maximum, at reference time

    def to_dict(self) -> dict:
        return {
            'profile': [float(v) for v in self.profile],
            'start': int(self.start), 'colLo': int(self.colLo), 'colHi': int(self.colHi),
            'centroid': float(self.centroid), 'intensity': float(self.intensity),
            'width': float(self.width), 'peak': float(self.peak),
            'createdAt': float(self.createdAt), 'peakOffset': float(self.peakOffset),
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'SpotReference':
        profile = np.asarray(data['profile'], dtype=np.float32)
        if profile.ndim != 1 or profile.size < 5 or not np.all(np.isfinite(profile)):
            raise ValueError('stored focus-lock reference profile is invalid')
        values = {k: float(data[k]) for k in ('centroid', 'intensity', 'width', 'peak')}
        if not all(math.isfinite(v) for v in values.values()):
            raise ValueError('stored focus-lock reference is not finite')
        return cls(profile=profile, start=int(data['start']), colLo=int(data['colLo']),
                   colHi=int(data['colHi']), createdAt=float(data.get('createdAt', 0.0)),
                   peakOffset=float(data.get('peakOffset', 0.0)), **values)


def frame_signature(raw: np.ndarray) -> int:
    sub = np.ascontiguousarray(np.asarray(raw)[::7, ::7])
    return zlib.crc32(sub.tobytes())


def _robust_background(filtered: np.ndarray):
    sub = filtered[::4, ::4]
    bg = float(np.median(sub))
    noise = 1.4826 * float(np.median(np.abs(sub - bg)))
    return bg, noise


def _thresholded(window: np.ndarray, bg: float):
    weights = np.asarray(window, dtype=np.float32) - bg
    peak = float(weights.max()) if weights.size else 0.0
    if peak <= 0.0:
        return np.zeros_like(weights), peak
    weights = weights - THRESHOLD_FRACTION * peak
    np.clip(weights, 0.0, None, out=weights)
    return weights, peak


def correlate_profile(reference: SpotReference, fullProfile: np.ndarray,
                      maxShift: int = MAX_SHIFT_PX):
    """``(ncc, shift)`` of ``reference.profile`` against a full-height profile.

    Zero-mean normalised cross-correlation over integer shifts within
    ``±maxShift`` rows, refined to sub-pixel with a parabola through the best
    three. ``(nan, nan)`` when no shift fits inside the frame.
    """
    ref = np.asarray(reference.profile, dtype=np.float64)
    n = ref.size
    lo = max(-maxShift, -reference.start)
    hi = min(maxShift, fullProfile.size - n - reference.start)
    if hi < lo:
        return float('nan'), float('nan')
    segment = np.asarray(fullProfile[reference.start + lo: reference.start + hi + n],
                         dtype=np.float64)
    windows = np.lib.stride_tricks.sliding_window_view(segment, n)
    refZero = ref - ref.mean()
    refNorm = math.sqrt(float((refZero ** 2).sum()))
    winZero = windows - windows.mean(axis=1, keepdims=True)
    winNorm = np.sqrt((winZero ** 2).sum(axis=1))
    denom = refNorm * winNorm
    with np.errstate(invalid='ignore', divide='ignore'):
        ncc = np.where(denom > 0, (winZero @ refZero) / denom, -1.0)
    best = int(np.argmax(ncc))
    shift = float(lo + best)
    if 0 < best < ncc.size - 1:
        a, b, c = ncc[best - 1], ncc[best], ncc[best + 1]
        curvature = a - 2 * b + c
        if curvature < 0:
            shift += float(np.clip(0.5 * (a - c) / curvature, -0.5, 0.5))
    return float(ncc[best]), shift


def measure_frame(filtered: np.ndarray, raw: np.ndarray, peakRow: int, peakCol: int,
                  reference: Optional[SpotReference] = None, *, twoFoci: bool = False,
                  saturationLevel: Optional[float] = None,
                  half: int = WINDOW_HALF) -> FrameFeatures:
    """Features of the spot around ``(peakRow, peakCol)`` of a filtered frame.

    ``raw`` is the unfiltered frame (same orientation) used for saturation and
    the duplicate signature. The correlation uses the reference's column band
    when a reference is given, else the spot window's.
    """
    filtered = np.asarray(filtered, dtype=np.float32)
    height, width = filtered.shape[:2]
    bg, noise = _robust_background(filtered)
    r0, r1 = max(0, peakRow - half), min(height, peakRow + half)
    c0, c1 = max(0, peakCol - half), min(width, peakCol + half)
    weights, peak = _thresholded(filtered[r0:r1, c0:c1], bg)
    rowProfile = weights.sum(axis=1)
    total = float(rowProfile.sum())
    if total > 0:
        rows = np.arange(rowProfile.size, dtype=np.float64)
        centre = float((rowProfile * rows).sum() / total)
        spread = math.sqrt(max(0.0, float((rowProfile * (rows - centre) ** 2).sum() / total)))
        centroid = centre + r0
    else:
        centroid, spread = float(peakRow), 0.0
    clippedEdges = tuple(name for name, touches in (
        ('row-start', r0 == 0 and weights[0].any()),
        ('row-end', r1 == height and weights[-1].any()),
        ('col-start', c0 == 0 and weights[:, 0].any()),
        ('col-end', c1 == width and weights[:, -1].any()),
    ) if touches)
    clipped = bool(clippedEdges)

    secondRatio = float('nan')
    if not twoFoci and peak > 0:
        outside = [filtered[:r0], filtered[r1:], filtered[r0:r1, :c0], filtered[r0:r1, c1:]]
        others = [float(block.max()) for block in outside if block.size]
        secondRatio = max(0.0, (max(others) - bg) / peak) if others else 0.0

    rawWindow = np.asarray(raw)[r0:r1, c0:c1]
    level = saturationLevel
    if level is None and np.issubdtype(rawWindow.dtype, np.integer):
        level = float(np.iinfo(rawWindow.dtype).max)
    saturated = (float(np.count_nonzero(rawWindow >= level)) / max(rawWindow.size, 1)
                 if level is not None else float('nan'))

    colLo, colHi = (reference.colLo, reference.colHi) if reference is not None else (c0, c1)
    colLo, colHi = max(0, min(colLo, width - 1)), max(1, min(colHi, width))
    fullProfile = (filtered[:, colLo:colHi] - bg).sum(axis=1)
    ncc, corrPos = float('nan'), float('nan')
    if reference is not None:
        ncc, shift = correlate_profile(reference, fullProfile)
        if math.isfinite(shift):
            corrPos = reference.centroid + shift
    # Sub-pixel maximum of the row profile near the spot: an estimator that,
    # unlike the centroid and the correlation, ignores the flanks -- so a
    # partially occluded (asymmetric) spot makes it disagree with the centroid.
    peakPos = float('nan')
    lo_, hi_ = max(1, r0), min(height - 1, r1)
    if hi_ - lo_ >= 3:
        i = lo_ + int(np.argmax(fullProfile[lo_:hi_]))
        if 0 < i < height - 1:
            a, b, c = (float(fullProfile[i - 1]), float(fullProfile[i]),
                       float(fullProfile[i + 1]))
            curvature = a - 2 * b + c
            peakPos = float(i) + (float(np.clip(0.5 * (a - c) / curvature, -0.5, 0.5))
                                  if curvature < 0 else 0.0)
    n = 2 * half
    start = int(min(max(0, peakRow - half), max(0, height - n)))
    return FrameFeatures(
        centroid=centroid, peakAboveBackground=peak, noise=noise, intensity=total,
        width=spread, secondPeakRatio=secondRatio, saturatedFraction=saturated,
        clipped=clipped, signature=frame_signature(raw), correlation=ncc,
        correlationPosition=corrPos, profile=fullProfile[start:start + n].astype(np.float32),
        profileStart=start, colLo=colLo, colHi=colHi, peakPosition=peakPos,
        peakRow=int(peakRow), peakCol=int(peakCol), frameShape=(height, width),
        spotWindow=(r0, r1, c0, c1), clippedEdges=clippedEdges,
    )


def make_reference(features: FrameFeatures, createdAt: Optional[float] = None) -> SpotReference:
    if features.profile is None or features.profile.size < 5:
        raise ValueError('no spot profile to take a reference from')
    return SpotReference(
        profile=np.array(features.profile, dtype=np.float32, copy=True),
        start=int(features.profileStart), colLo=int(features.colLo), colHi=int(features.colHi),
        centroid=float(features.centroid), intensity=float(features.intensity),
        width=float(features.width), peak=float(features.peakAboveBackground),
        createdAt=time.time() if createdAt is None else float(createdAt),
        peakOffset=(float(features.centroid - features.peakPosition)
                    if math.isfinite(features.peakPosition) else 0.0),
    )


# ---------------------------------------------------------------------------
# Trust verdict
# ---------------------------------------------------------------------------

#: Test names, in the order they are reported.
TESTS = ('stale', 'signal', 'intensity', 'correlation', 'width', 'second-peak',
         'saturation', 'clipped', 'jump', 'agreement')

#: Tests that decide whether the position can be measured or believed. A
#: frame failing one of these is untrusted: it is not applied, and enough of
#: them in a row put the lock in holding.
BLOCKING_TESTS = ('signal', 'clipped', 'saturation', 'stale', 'jump')
#: Tests that say the spot looks different from the reference (dirt, a new
#: sample, a changed focus-camera exposure). They are reported as warnings
#: and lower the confidence, but only hold the lock when the setting
#: ``holdOnImageChange`` is on.
ADVISORY_TESTS = ('intensity', 'correlation', 'width', 'second-peak', 'agreement')


@dataclass(frozen=True)
class TrustThresholds:
    """One fixed threshold per test."""
    minSnr: float = 8.0                 # peak above background, x noise
    intensityBand: tuple = (0.5, 2.0)   # x reference intensity
    minCorrelation: float = 0.85        # NCC with the reference
    widthBand: tuple = (0.7, 1.4)       # x reference width
    maxSecondPeakRatio: float = 0.6     # outside two-foci mode
    maxSaturatedFraction: float = 0.02  # of the spot window
    maxJumpPx: float = 5.0              # innovation: |jump - expected|
    maxDisagreementPx: float = 2.0      # |centroid - correlation position - baseline|
    staleFramesAllowed: int = 3         # duplicate frames skipped before failing

    def strict(self) -> 'TrustThresholds':
        """Thresholds to *leave* holding: stricter than to enter it. The jump
        limit is left alone: the spot moves while the stage settles."""
        def narrow(band, f=0.75):
            return (1 - (1 - band[0]) * f, 1 + (band[1] - 1) * f)
        return dataclasses.replace(
            self, minSnr=self.minSnr * 1.25, intensityBand=narrow(self.intensityBand),
            minCorrelation=min(0.995, self.minCorrelation + 0.03),
            widthBand=narrow(self.widthBand),
            maxSecondPeakRatio=self.maxSecondPeakRatio * 0.8,
            maxSaturatedFraction=self.maxSaturatedFraction * 0.5,
            maxDisagreementPx=self.maxDisagreementPx * 0.6)   # maxJumpPx: movement while the stage settles is normal

    def to_dict(self) -> dict:
        d = dataclasses.asdict(self)
        d['intensityBand'] = list(self.intensityBand)
        d['widthBand'] = list(self.widthBand)
        return d


@dataclass(frozen=True)
class FrameVerdict:
    trusted: bool
    reasons: tuple                   # blocking tests that failed: what made it untrusted
    metrics: dict                    # value per test
    confidence: float                # 0..1, for display (NCC when known)
    skip: bool = False               # stale but within allowance: no update, no state change
    warnings: tuple = ()             # advisory tests that failed without making it untrusted

    @property
    def reasonText(self) -> str:
        return ', '.join(self.reasons) if self.reasons else 'ok'

    @property
    def warningText(self) -> str:
        return 'image changed: ' + ', '.join(self.warnings) if self.warnings else ''


@dataclass
class FrameContext:
    """What the controller knows beyond the frame itself."""
    previousSignal: Optional[float] = None
    expectedShiftPx: float = 0.0       # calibration x last applied correction
    staleCount: int = 0                # consecutive duplicates including this one
    disagreementBaseline: float = 0.0


def has_calibration(pxPerUm: Optional[float]) -> bool:
    return pxPerUm is not None and math.isfinite(pxPerUm) and abs(pxPerUm) >= 1e-6


#: The PI is built as ``PI(setPoint, PI_GAIN_SCALE, kp, ki, ...)``: the numbers in
#: the panel's kp/ki boxes (and ``piKp``/``piKi`` in the setup file) are multiplied
#: by this to get the loop's gains in µm per px. They are therefore nm/px for kp
#: and nm/px per update (one ``1/updateFreq`` tick) for ki.
PI_GAIN_SCALE = 0.001


def gain_to_display(gain: float, pxPerUm: Optional[float]) -> float:
    """Panel number for a stored gain (panel units: nm/px, nm/px per update).

    With a calibration (``pxPerUm``, signed): the gain in the loop's own units
    times the slope, i.e. the fraction of the measured Z error corrected. It is
    positive when the gain pushes toward the setpoint and negative when it
    pushes away. Without one, the stored number unchanged."""
    if not has_calibration(pxPerUm):
        return float(gain)
    return float(gain) * PI_GAIN_SCALE * float(pxPerUm)


def gain_from_display(shown: float, pxPerUm: Optional[float]) -> float:
    """Inverse of :func:`gain_to_display`: the stored gain for a panel number."""
    if not has_calibration(pxPerUm):
        return float(shown)
    return float(shown) / (PI_GAIN_SCALE * float(pxPerUm))


def gain_points_away(gain: float, pxPerUm: Optional[float]) -> bool:
    """Whether a gain would push Z away from the setpoint (needs a calibration:
    a correct gain has the sign of the slope, because the loop moves Z by
    gain x (setpoint - position) and the position changes by slope x Z)."""
    return has_calibration(pxPerUm) and gain_to_display(gain, pxPerUm) < 0.0


def jump_limit_px(maxJumpUm: float, pxPerUm: Optional[float], fallbackPx: float = 5.0) -> float:
    """The jump limit in camera rows: ``maxJumpUm`` x the calibration slope
    (px per µm); ``fallbackPx`` without a usable calibration."""
    if has_calibration(pxPerUm):
        return float(maxJumpUm) * abs(float(pxPerUm))
    return float(fallbackPx)


def disagreement(features: FrameFeatures, reference: Optional[SpotReference],
                 baseline: float = 0.0, *, useCorrelation: bool = True) -> float:
    """Largest disagreement (px) of the centroid with the correlation
    position and with the profile maximum, each against its value at
    reference time; nan when neither is available."""
    values = []
    if useCorrelation and math.isfinite(features.correlationPosition):
        values.append(abs(features.centroid - features.correlationPosition - baseline))
    if reference is not None and math.isfinite(features.peakPosition):
        values.append(abs(features.centroid - features.peakPosition - reference.peakOffset))
    return max(values) if values else float('nan')


def limit_usage(metrics: dict, t: 'TrustThresholds') -> dict:
    """How much of each test's allowance a frame uses: 0 at the ideal value,
    1 exactly at the threshold, above 1 when the test fails. This is what the
    displayed confidence is made of, so it moves as a frame approaches a limit
    instead of sitting at the spot correlation until a test trips."""
    def band(ratio, low, high):
        if not math.isfinite(ratio):
            return 2.0
        if ratio >= 1.0:
            return (ratio - 1.0) / max(high - 1.0, 1e-9)
        return (1.0 - ratio) / max(1.0 - low, 1e-9)

    def upper(value, limit):
        return 2.0 if not math.isfinite(value) else max(0.0, value) / max(limit, 1e-9)

    usage = {}
    if 'signal' in metrics:
        snr = metrics['signal']
        usage['signal'] = 2.0 if not (math.isfinite(snr) and snr > 0) else t.minSnr / snr
    if 'intensity' in metrics:
        usage['intensity'] = band(metrics['intensity'], *t.intensityBand)
    if 'correlation' in metrics:
        ncc = metrics['correlation']
        usage['correlation'] = (2.0 if not math.isfinite(ncc)
                                else max(0.0, 1.0 - ncc) / max(1.0 - t.minCorrelation, 1e-9))
    if 'width' in metrics:
        usage['width'] = band(metrics['width'], *t.widthBand)
    if 'second-peak' in metrics:
        usage['second-peak'] = upper(metrics['second-peak'], t.maxSecondPeakRatio)
    if 'saturation' in metrics:
        usage['saturation'] = upper(metrics['saturation'], t.maxSaturatedFraction)
    if metrics.get('clipped'):
        usage['clipped'] = 2.0
    if 'jump' in metrics:
        usage['jump'] = upper(metrics['jump'], t.maxJumpPx)
    if 'agreement' in metrics:
        usage['agreement'] = upper(metrics['agreement'], t.maxDisagreementPx)
    if metrics.get('stale', 0):
        usage['stale'] = metrics['stale'] / (t.staleFramesAllowed + 1.0)
    return usage


def assess_frame(features: FrameFeatures, reference: Optional[SpotReference],
                 thresholds: TrustThresholds, context: FrameContext,
                 *, strict: bool = False, holdOnImageChange: bool = False,
                 useCorrelation: bool = True) -> FrameVerdict:
    """Run every test; ``reasons`` are the failed blocking tests (plus the
    advisory ones when ``holdOnImageChange``), ``warnings`` the advisory
    failures that do not block. ``strict`` is the exit-from-holding set:
    stricter measurement limits, the normal jump limit, and advisory limits
    only when they block."""
    normal = thresholds
    t = thresholds.strict() if strict else thresholds
    a = t if holdOnImageChange else normal
    failed, metrics = [], {}

    def check(name, value, ok):
        metrics[name] = value
        if not ok:
            failed.append(name)

    stale = context.staleCount > 0
    metrics['stale'] = context.staleCount
    if stale and context.staleCount > t.staleFramesAllowed:
        failed.append('stale')
    check('signal', features.snr, features.snr >= t.minSnr)
    if reference is not None:
        ratio = features.intensity / max(reference.intensity, 1e-9)
        check('intensity', ratio, a.intensityBand[0] <= ratio <= a.intensityBand[1])
        if useCorrelation:
            ncc = features.correlation
            check('correlation', ncc, math.isfinite(ncc) and ncc >= a.minCorrelation)
        wratio = features.width / max(reference.width, 1e-9)
        check('width', wratio, a.widthBand[0] <= wratio <= a.widthBand[1])
    if math.isfinite(features.secondPeakRatio):
        check('second-peak', features.secondPeakRatio,
              features.secondPeakRatio <= a.maxSecondPeakRatio)
    if math.isfinite(features.saturatedFraction):
        check('saturation', features.saturatedFraction,
              features.saturatedFraction <= t.maxSaturatedFraction)
    check('clipped', features.clipped, not features.clipped)
    if context.previousSignal is not None and not stale:
        innovation = abs((features.centroid - context.previousSignal) - context.expectedShiftPx)
        check('jump', innovation, innovation <= t.maxJumpPx)
    gap = disagreement(features, reference, context.disagreementBaseline,
                       useCorrelation=useCorrelation)
    if math.isfinite(gap):
        check('agreement', gap, gap <= a.maxDisagreementPx)
    order = {name: i for i, name in enumerate(TESTS)}
    failed = sorted(failed, key=lambda n: order.get(n, 99))
    reasons = tuple(n for n in failed if holdOnImageChange or n in BLOCKING_TESTS)
    warnings = tuple(n for n in failed if n not in reasons)
    usage = limit_usage(metrics, a if not strict or holdOnImageChange else normal)
    limiting = max(usage, key=usage.get) if usage else ''
    worst = usage.get(limiting, 0.0)
    # 1 far from every limit, 0.5 exactly at one, towards 0 beyond it.
    confidence = 1.0 - 0.5 * worst if worst <= 1.0 else 0.5 / worst
    if reasons or warnings:
        confidence = min(confidence, 0.5)
    metrics['limiting'] = limiting
    return FrameVerdict(trusted=not reasons, reasons=reasons, metrics=metrics,
                        confidence=confidence, skip=stale and not reasons,
                        warnings=warnings)


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------

LOCKED = 'locked'
HOLDING = 'holding'
LOST = 'lost'
PAUSED = 'paused'
RELOCKING = 'relocking'


@dataclass
class SupervisorSettings:
    goodFramesToResume: int = 5     # consecutive trustworthy frames to leave holding
    #: Holding longer than this -> lost. A minute: while holding nothing moves
    #: and the setpoint is kept, so waiting costs nothing, whereas *lost* ends
    #: the lock until someone (or the tiling) relocks it. A long stage move or
    #: dirt passing under the spot must not end an unattended run.
    holdTimeoutS: float = 60.0
    badFramesToHold: int = 2        # consecutive untrusted frames to enter holding
    maxJumpUm: float = 1.0          # spot movement (as Z) beyond what the last correction explains
    maxJumpPx: float = 5.0          # the same limit in rows, used while there is no calibration
    holdOnImageChange: bool = False  # advisory (image-change) tests also hold


class LockSupervisor:
    """Locked / holding / lost. Pure bookkeeping: the controller decides
    what ``'apply'`` / ``'hold'`` mean for the actuator."""

    def __init__(self, settings: Optional[SupervisorSettings] = None):
        self.settings = settings or SupervisorSettings()
        self.state = LOCKED
        self.holdSince = None
        self.goodCount = 0
        self.badCount = 0
        self.lastReasons = ()

    def reset(self):
        self.state = LOCKED
        self.holdSince = None
        self.goodCount = 0
        self.badCount = 0
        self.lastReasons = ()

    def frame(self, enterVerdict: FrameVerdict, exitVerdict: FrameVerdict, now: float) -> str:
        """Advance by one frame; returns ``'apply'``, ``'hold'``, ``'resume'``
        (left holding on this frame: restart the loop fresh) or ``'lost'``."""
        if self.state == LOCKED:
            if enterVerdict.skip:
                return 'hold'
            if enterVerdict.trusted:
                self.badCount = 0
                return 'apply'
            # An untrusted frame is not applied, but one alone changes nothing
            # else: holding needs badFramesToHold of them in a row.
            self.badCount += 1
            self.lastReasons = tuple(enterVerdict.reasons)
            if self.badCount >= max(1, int(self.settings.badFramesToHold)):
                self.enterHolding(now, enterVerdict.reasons)
            return 'hold'
        if self.state == HOLDING:
            if exitVerdict.skip:
                pass
            elif exitVerdict.trusted:
                self.goodCount += 1
                if self.goodCount >= max(1, int(self.settings.goodFramesToResume)):
                    self.state = LOCKED
                    self.holdSince = None
                    self.goodCount = 0
                    return 'resume'
            else:
                self.goodCount = 0
                self.lastReasons = exitVerdict.reasons
            if now - self.holdSince > float(self.settings.holdTimeoutS):
                self.state = LOST
                return 'lost'
            return 'hold'
        return 'hold'

    def enterHolding(self, now: float, reasons=()):
        self.state = HOLDING
        self.holdSince = now
        self.goodCount = 0
        self.badCount = 0
        self.lastReasons = tuple(reasons)


# ---------------------------------------------------------------------------
# Relock
# ---------------------------------------------------------------------------

@dataclass
class RelockLimits:
    maxStepUm: float = 0.5          # per commanded relock step
    maxExcursionUm: float = 3.0     # total from the last good Z
    tolerancePx: float = 1.0        # hand over to the PI loop within this error
    minCorrelation: float = 0.7     # minimum NCC; 0 uses the normal focus signal
    timeoutS: float = 10.0
    settleFrames: int = 2           # frames to wait after each step
    searchEnabled: bool = False     # bounded Z search when the spot is not found
    searchRangeUm: float = 2.0      # ± around the last good Z (<= maxExcursionUm)
    searchStepUm: float = 0.5
    recoveryEnabled: bool = False   # directed recovery of a visible, untrusted spot
    recoveryStepUm: float = 0.5
    recoveryMaxSteps: int = 8      # increments per planned correction
    recoveryMaxAttempts: int = 3   # complete corrections per relock
    recoveryTolerancePercent: float = 10.0  # residual fraction of original error
    recoveryAutoAfterHold: bool = False  # opt-in, only on hold timeout

    def validate(self):
        for name in ('maxStepUm', 'maxExcursionUm', 'tolerancePx', 'timeoutS',
                     'searchRangeUm', 'searchStepUm', 'recoveryStepUm'):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f'focus-lock relock {name} must be positive, got {value!r}')
        if not math.isfinite(self.minCorrelation) or not 0.0 <= self.minCorrelation <= 1.0:
            raise ValueError('focus-lock relock minCorrelation must be in [0, 1]')
        if not math.isfinite(self.recoveryTolerancePercent) or not 0 <= self.recoveryTolerancePercent <= 100:
            raise ValueError('focus-lock recoveryTolerancePercent must be in [0, 100]')
        if type(self.recoveryMaxSteps) is not int or self.recoveryMaxSteps < 1:
            raise ValueError('focus-lock recoveryMaxSteps must be a positive integer')
        if type(self.recoveryMaxAttempts) is not int or self.recoveryMaxAttempts < 1:
            raise ValueError('focus-lock recoveryMaxAttempts must be a positive integer')
        if self.maxStepUm > self.maxExcursionUm:
            raise ValueError('focus-lock relock step must not exceed the total excursion')
        return self


@dataclass(frozen=True)
class RelockStep:
    stepUm: float                   # 0.0: no move
    done: bool                      # within tolerance: engage the loop
    reason: str
    clamped: bool = False


def plan_relock_step(errorPx: float, pxPerUm: Optional[float], excursionUm: float,
                     confidence: float, limits: RelockLimits) -> RelockStep:
    """One bounded step toward the setpoint.

    ``errorPx`` is setpoint minus measured position; ``excursionUm`` the Z
    already commanded since the last good Z. The step is clamped to
    ``maxStepUm`` and so that ``|excursion + step| <= maxExcursionUm``; on
    confidence below ``minCorrelation`` a step that would increase the
    excursion is refused (unless correlation is disabled with a limit of 0).
    """
    if not math.isfinite(errorPx):
        return RelockStep(0.0, False, 'no measurement')
    if abs(errorPx) <= limits.tolerancePx:
        return RelockStep(0.0, True, 'within tolerance')
    if pxPerUm is None or not math.isfinite(pxPerUm) or abs(pxPerUm) < 1e-6:
        return RelockStep(0.0, False, 'no valid calibration')
    want = errorPx / pxPerUm
    step = max(-limits.maxStepUm, min(limits.maxStepUm, want))
    clamped = step != want
    target = excursionUm + step
    if abs(target) > limits.maxExcursionUm:
        bound = math.copysign(limits.maxExcursionUm, target)
        step = bound - excursionUm
        clamped = True
    increases = abs(excursionUm + step) > abs(excursionUm) + 1e-12
    if (limits.minCorrelation > 0 and increases
            and not (math.isfinite(confidence) and confidence >= limits.minCorrelation)):
        return RelockStep(0.0, False, 'low confidence', clamped)
    if abs(step) < 1e-9:
        return RelockStep(0.0, False, 'excursion limit reached', True)
    return RelockStep(float(step), False, 'step', clamped)


def search_offsets(limits: RelockLimits):
    """Z offsets (from the last good Z) of the optional bounded search:
    0, +s, -s, +2s, -2s, ... within ``min(searchRangeUm, maxExcursionUm)``."""
    span = min(limits.searchRangeUm, limits.maxExcursionUm)
    step = min(limits.searchStepUm, limits.maxStepUm)
    offsets, k = [], 1
    while k * step <= span + 1e-9:
        offsets += [k * step, -k * step]
        k += 1
    return offsets


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

STATE_VERSION = 1


def lock_state_path() -> Path:
    from imswitch.imcommon.model import dirtools
    return Path(dirtools.UserFileDirs.Config) / 'focus_lock_state.json'


def _read_states(path: Path) -> dict:
    try:
        content = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(content, dict):
        raise ValueError(f'{path} is not a focus-lock state file')
    return content


def save_lock_state(setupName: str, actuator: str, state: dict,
                    path: Optional[Path] = None) -> Path:
    """Write ``state`` for (setup, actuator) atomically; other entries kept."""
    target = Path(path) if path is not None else lock_state_path()
    try:
        content = _read_states(target)
    except (ValueError, OSError):
        content = {}          # an unreadable file is replaced, not merged
    entry = dict(state)
    entry['version'] = STATE_VERSION
    entry['savedAt'] = time.time()
    content.setdefault(str(setupName or ''), {})[str(actuator)] = entry
    return _write_states(target, content)


def _write_states(target: Path, content: dict) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', prefix='.focuslock_',
                                         suffix='.tmp', dir=target.parent, delete=False) as fh:
            temp = fh.name
            json.dump(content, fh, indent=1)
            fh.write('\n')
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, target)
        temp = None
    finally:
        if temp is not None and os.path.exists(temp):
            os.unlink(temp)
    return target


def load_lock_state(setupName: str, actuator: str, path: Optional[Path] = None) -> Optional[dict]:
    target = Path(path) if path is not None else lock_state_path()
    entry = _read_states(target).get(str(setupName or ''), {}).get(str(actuator))
    if entry is None:
        return None
    if not isinstance(entry, dict) or entry.get('version') != STATE_VERSION:
        raise ValueError('focus-lock state was written by another version; lock again')
    return entry


def limits_from_dict(data: Optional[dict], default: Optional[RelockLimits] = None) -> RelockLimits:
    limits = dataclasses.replace(default or RelockLimits())
    for f in dataclasses.fields(RelockLimits):
        if data and f.name in data:
            setattr(limits, f.name, type(getattr(limits, f.name))(data[f.name]))
    return limits.validate()


# ---------------------------------------------------------------------------
# Engine: the controller-side bookkeeping, still Qt-free
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RelockDecision:
    action: str                     # 'wait' | 'move' | 'success' | 'fail'
    stepUm: float = 0.0             # for 'move'; for 'fail' the restore move (0: none)
    reason: str = ''


@dataclass(frozen=True)
class RecoveryPolicy:
    """Recovery-only options, snapshotted at the beginning of a relock."""
    enabled: bool
    stepUm: float
    maxSteps: int
    maxAttempts: int
    tolerancePercent: float

    @classmethod
    def from_limits(cls, limits: RelockLimits):
        return cls(limits.recoveryEnabled, limits.recoveryStepUm,
                   limits.recoveryMaxSteps, limits.recoveryMaxAttempts,
                   limits.recoveryTolerancePercent)


@dataclass(frozen=True)
class RecoveryPlan:
    positionPx: float
    errorPx: float
    startUm: float
    endUm: float
    steps: int
    trigger: str

    @property
    def travelUm(self):
        return self.endUm - self.startUm


@dataclass
class RecoveryState:
    """One recovery series; never restart its origin or acceptance threshold."""
    policy: RecoveryPolicy
    auto: bool = False
    plan: Optional[RecoveryPlan] = None
    active: bool = False
    attempts: int = 0
    steps: int = 0
    planSteps: int = 0
    startUm: Optional[float] = None
    startErrorPx: Optional[float] = None
    tolerancePx: Optional[float] = None
    # Per-frame diagnostics, not used to control the trajectory.
    positionPx: Optional[float] = None
    progressPx: Optional[float] = None
    overallProgressPx: Optional[float] = None
    trigger: Optional[str] = None
    handoff: bool = False
    evaluatedAttempt: Optional[int] = None

    def resetTrace(self):
        self.positionPx = self.progressPx = self.overallProgressPx = None
        self.trigger = self.evaluatedAttempt = None
        self.handoff = False


class FocusLockEngine:
    """Hold / lost / pause / relock logic of one focus lock.

    The controller feeds it every focus estimate (``features`` may be None
    when the worker could not measure them; the engine then trusts the frame
    as the lock always did, so only the PI safety limit can hold it) and
    executes what it returns. All methods are called on the controller's
    thread; :meth:`statusSnapshot` returns an immutable copy for other threads.
    """

    def __init__(self):
        self.supervisorSettings = SupervisorSettings()
        self.supervisor = LockSupervisor(self.supervisorSettings)
        self.limits = RelockLimits()
        self.reference: Optional[SpotReference] = None
        self.pxPerUm: Optional[float] = None       # calibration slope, signal px per Z µm
        self.setPoint: Optional[float] = None      # kept across hold / lost / restart
        self.mode = LOCKED                         # LOCKED / HOLDING / PAUSED / RELOCKING
        self.lost = False
        self.lostReason = ''
        self.prevSignal = None
        self.lastSignature = None
        self.staleCount = 0
        self.lastAppliedUm = 0.0
        self.lastFeatures: Optional[FrameFeatures] = None
        self.lastVerdict: Optional[FrameVerdict] = None
        self.relock = None                         # dict while relocking
        #: Z commanded by relock/search since Z was last known good (lock
        #: correcting on trusted frames); bounded by limits.maxExcursionUm
        #: across relock attempts, back to 0 when a relock returns there.
        self.offsetFromGoodUm = 0.0
        self.lastRelockResult = ''
        self._snapshot = {}
        self.clearRelockDiagnostics()

    # -- thresholds ----------------------------------------------------------
    def configuredJumpPx(self) -> float:
        """The Max jump setting (µm of Z) in camera rows, with the lock's
        calibration (px per µm, as relock uses it); the px setting when
        there is none."""
        return jump_limit_px(self.supervisorSettings.maxJumpUm, self.pxPerUm,
                             self.supervisorSettings.maxJumpPx)

    @property
    def thresholds(self) -> TrustThresholds:
        """The fixed thresholds, with the jump limit from the Max jump setting."""
        return dataclasses.replace(TrustThresholds(), maxJumpPx=self.configuredJumpPx())

    # -- lifecycle ---------------------------------------------------------
    def engage(self, setPoint: float, now: float):
        """A new lock: reference from the newest frame."""
        self.setPoint = float(setPoint)
        features = self.lastFeatures
        self.reference = None
        if features is not None and features.profile is not None:
            try:
                self.reference = make_reference(features)
            except ValueError:
                self.reference = None
        self._resetLoop()

    def reengage(self, setPoint: float):
        """The same lock back (after a scan or a relock): reference kept."""
        self.setPoint = float(setPoint)
        self._resetLoop()

    def disengage(self, *, forget=False):
        """User unlock; optionally forget the lock instead of keeping it for
        explicit re-engage. Calibration and settings are independent of it."""
        self.lostReason = ''
        self._resetLoop()
        if forget:
            self.setPoint = None
            self.reference = None
            self.lastVerdict = None
            self.lastRelockResult = ''
            self.clearRelockDiagnostics()
            self._snapshot = {}

    def _resetLoop(self):
        self.offsetFromGoodUm = 0.0
        self.supervisor.reset()
        self.mode = LOCKED
        self.lost = False
        self.relock = None
        self.prevSignal = None
        self.lastAppliedUm = 0.0

    def markLost(self, reason: str):
        self.lost = True
        self.lostReason = reason
        self.mode = LOCKED
        self.relock = None
        self.supervisor.reset()

    # -- per frame ---------------------------------------------------------
    def observe(self, features: Optional[FrameFeatures], signal: float):
        """Bookkeeping every frame, whatever the state."""
        self.lastFeatures = features
        if features is not None:
            if features.signature == self.lastSignature:
                self.staleCount += 1
            else:
                self.staleCount = 0
            self.lastSignature = features.signature

    def _context(self, signal, *, withJump=True):
        expected = 0.0
        if self.pxPerUm is not None and math.isfinite(self.pxPerUm):
            expected = self.lastAppliedUm * self.pxPerUm
        return FrameContext(previousSignal=self.prevSignal if withJump else None,
                            expectedShiftPx=expected, staleCount=self.staleCount)

    def _verdicts(self, features, signal, *, withJump=True, useCorrelation=True):
        if signal is None or not math.isfinite(signal):
            invalid = FrameVerdict(False, ('signal',), {}, 0.0)
            return invalid, invalid
        if features is None:
            trusted = FrameVerdict(True, (), {}, float('nan'))
            return trusted, trusted
        context = self._context(signal, withJump=withJump)
        thresholds = self.thresholds
        hold = bool(self.supervisorSettings.holdOnImageChange)
        enter = assess_frame(features, self.reference, thresholds, context,
                             holdOnImageChange=hold, useCorrelation=useCorrelation)
        exitV = assess_frame(features, self.reference, thresholds, context, strict=True,
                             holdOnImageChange=hold, useCorrelation=useCorrelation)
        # A frame taken before the last correction landed shows no shift; one
        # taken after shows the expected shift. Accept either (innovation is
        # min over both hypotheses), never a third.
        if context.expectedShiftPx and 'jump' in enter.reasons and context.previousSignal is not None:
            plain = dataclasses.replace(context, expectedShiftPx=0.0)
            e2 = assess_frame(features, self.reference, thresholds, plain,
                              holdOnImageChange=hold, useCorrelation=useCorrelation)
            x2 = assess_frame(features, self.reference, thresholds, plain, strict=True,
                              holdOnImageChange=hold, useCorrelation=useCorrelation)
            if 'jump' not in e2.reasons:
                enter = e2
            if 'jump' not in x2.reasons:
                exitV = x2
        return enter, exitV

    def lockedFrame(self, features, signal, now) -> str:
        """LOCKED/HOLDING frame: apply, hold, resume, lost, or auto recovery."""
        enter, exitV = self._verdicts(features, signal)
        # The reference for the next jump test is the newest position that was
        # measured: a frame that only failed the jump test is a real step of
        # the spot (judge the next one against the new place); one that failed
        # a measurement test (signal, clipped, ...) is not a position.
        if not enter.skip and (enter.trusted or set(enter.reasons) <= {'jump'}):
            self.prevSignal = signal if features is None else features.centroid
        self.lastAppliedUm = 0.0
        action = self.supervisor.frame(enter, exitV, now)
        self.lastVerdict = enter if self.supervisor.state == LOCKED or action == 'resume' else exitV
        self.mode = HOLDING if self.supervisor.state == HOLDING else LOCKED
        if action == 'lost':
            # Only a timed-out active hold can initiate automatic recovery.
            # Never initiate a blind search from a hold or a paused scan.
            if self._canAutoRecover(features, signal):
                self.beginRelock(now, trigger='hold timeout')
                return 'recovery'
            self.markLost('held longer than %.1f s (%s)' % (
                self.supervisorSettings.holdTimeoutS,
                ', '.join(self.supervisor.lastReasons) or 'untrusted frames'))
        return action

    def _canAutoRecover(self, features, signal):
        if not (self.limits.recoveryEnabled and self.limits.recoveryAutoAfterHold
                and has_calibration(self.pxPerUm) and self.setPoint is not None
                and math.isfinite(self.setPoint) and not self.staleCount):
            return False
        enter, _ = self._verdicts(features, signal, withJump=False,
                                  useCorrelation=self.limits.minCorrelation > 0)
        if not self._recoveryVisible(features, signal, enter):
            return False
        return not features.clipped or self._recoveryEdgeCompatible(
            features, self.setPoint - features.centroid)

    def holdForSafety(self, now, stepUm):
        self.holdFor(now, 'safety')
        return 'safety: step %.3f µm' % stepUm

    def holdFor(self, now, reason):
        """Hold for a cause that is not a frame (``reason`` names it)."""
        if self.supervisor.state == LOCKED:
            self.supervisor.enterHolding(now, (reason,))
        else:
            self.supervisor.goodCount = 0
            self.supervisor.lastReasons = (reason,)
        self.mode = HOLDING

    def noteApplied(self, moveUm: float):
        self.lastAppliedUm += float(moveUm)

    # -- pause / relock ----------------------------------------------------
    def pause(self):
        self.mode = PAUSED
        self.relock = None
        self.supervisor.reset()
        self.prevSignal = None
        self.lastAppliedUm = 0.0

    def clearRelockDiagnostics(self):
        self._relockTrace = deque(maxlen=1000)
        self._relockCounts = Counter()
        self._relockTraceMeta = {}
        self._relockTraceStart = None
        self._relockMoveCount = 0
        self._relockTravelUm = 0.0
        self._relockPeakExcursionUm = 0.0
        self._relockRestoreUm = 0.0

    @staticmethod
    def _diagnosticNumber(value):
        return float(value) if value is not None and math.isfinite(value) else None

    def relockDiagnostics(self):
        """On-demand JSON-safe trace, separate from the per-frame UI snapshot."""
        return {
            **self._relockTraceMeta,
            'decisionCounts': dict(self._relockCounts),
            'moveCount': self._relockMoveCount,
            'commandedTravelUm': self._relockTravelUm,
            'peakExcursionUm': self._relockPeakExcursionUm,
            'restoreUm': self._relockRestoreUm,
            'droppedFrames': sum(self._relockCounts.values()) - len(self._relockTrace),
            'frames': list(self._relockTrace),
        }

    def beginRelock(self, now: float, settleS: float = 0.0, timeoutS: Optional[float] = None,
                    *, trigger: str = 'requested'):
        self.mode = RELOCKING
        self.lost = False
        self.supervisor.reset()
        timeout = float(self.limits.timeoutS if timeoutS is None else timeoutS)
        if self.relock is not None:
            # Already relocking: extend, never restart (the excursion budget
            # is tracked in offsetFromGoodUm either way).
            self.relock['deadline'] = max(self.relock['deadline'], now + timeout)
            return
        self.clearRelockDiagnostics()
        self._relockTraceStart = now
        self._relockPeakExcursionUm = abs(self.offsetFromGoodUm)
        self._relockTraceMeta = {
            'trigger': trigger,
            'setPointPx': self._diagnosticNumber(self.setPoint),
            'pxPerUm': self._diagnosticNumber(self.pxPerUm),
            'minCorrelation': self.limits.minCorrelation,
            'correlationEnabled': self.limits.minCorrelation > 0.0,
            'maxCorrelationShiftPx': MAX_SHIFT_PX,
            'settleS': float(settleS), 'timeoutS': float(timeout),
            'limits': dataclasses.asdict(self.limits),
            'thresholds': self.thresholds.to_dict(),
            'strictThresholds': self.thresholds.strict().to_dict(),
            'hold': dataclasses.asdict(self.supervisorSettings),
            'referenceColumnBand': None if self.reference is None else [self.reference.colLo, self.reference.colHi],
            'referenceCentroidPx': None if self.reference is None else float(self.reference.centroid),
            'referencePeakOffsetPx': None if self.reference is None else self._diagnosticNumber(self.reference.peakOffset),
            'referenceIntensity': None if self.reference is None else self._diagnosticNumber(self.reference.intensity),
            'referenceWidth': None if self.reference is None else self._diagnosticNumber(self.reference.width),
            'initialExcursionUm': float(self.offsetFromGoodUm),
        }
        self.relock = {
            'settleUntil': now + max(0.0, float(settleS)),
            'deadline': now + max(0.0, float(settleS)) + timeout,
            'waitFrames': 0, 'good': 0,
            'searchIndex': 0, 'steps': 0, 'clamped': False,
            'recovery': RecoveryState(RecoveryPolicy.from_limits(self.limits),
                                      auto=trigger == 'hold timeout'),
        }

    def relockOverdue(self, now: float) -> bool:
        return self.relock is not None and now > self.relock['deadline']

    def relockFrame(self, features, signal, now) -> RelockDecision:
        r = self.relock
        if r is None:
            return self._relockFrame(features, signal, now)
        r['diagnosticEnter'] = None
        r['diagnosticExit'] = None
        r['diagnosticMeasuredPx'] = None
        recovery = r['recovery']
        recovery.resetTrace()
        excursion = self.offsetFromGoodUm
        decision = self._relockFrame(features, signal, now)
        number = self._diagnosticNumber
        enter, exitV = r['diagnosticEnter'], r['diagnosticExit']
        f = features
        ncc = number(f.correlation) if f is not None else None
        measured = r['diagnosticMeasuredPx']
        cause = decision.reason
        if cause.startswith('spot not found') or (decision.action == 'move' and cause.startswith('search ')):
            if number(signal) is None:
                cause = 'invalid signal'
            elif f is None:
                cause = 'missing features'
            elif self.limits.minCorrelation > 0 and self.reference is not None and ncc is not None and ncc < self.limits.minCorrelation:
                cause = 'NCC below relock threshold'
            elif enter is not None and enter.reasons:
                cause = 'blocked: ' + ', '.join(enter.reasons)
            elif self.limits.minCorrelation > 0 and self.reference is not None and ncc is not None and number(f.correlationPosition) is None:
                cause = 'invalid correlation position'
            else:
                cause = 'no usable measurement'
        elif cause.startswith('confirming'):
            cause = 'confirming' if exitV is not None and exitV.trusted else 'confirmation blocked: ' + ', '.join(exitV.reasons if exitV is not None else ())
        self._relockCounts[cause] += 1
        def metrics(verdict):
            return None if verdict is None else {k: number(v) if isinstance(v, (int, float, np.number)) and not isinstance(v, bool) else v for k, v in verdict.metrics.items()}
        recoveryPlan = recovery.plan
        self._relockTrace.append({
            'elapsedS': round(now - self._relockTraceStart, 4),
            'action': decision.action, 'reason': decision.reason, 'cause': cause,
            'signalPx': number(signal), 'measuredPx': measured,
            'errorPx': number(self.setPoint - measured) if self.setPoint is not None and measured is not None else None,
            'centroidPx': number(f.centroid) if f is not None else None,
            'peakPx': number(f.peakPosition) if f is not None else None,
            'peakRow': f.peakRow if f is not None else None,
            'peakCol': f.peakCol if f is not None else None,
            'frameShape': f.frameShape if f is not None else None,
            'spotWindow': f.spotWindow if f is not None else None,
            'clippedEdges': list(f.clippedEdges) if f is not None else None,
            'clipped': bool(f.clipped) if f is not None else None,
            'profileColumnBand': [f.colLo, f.colHi] if f is not None else None,
            'correlation': ncc,
            'correlationPositionPx': number(f.correlationPosition) if f is not None else None,
            'snr': number(f.snr) if f is not None else None,
            'peakAboveBackground': number(f.peakAboveBackground) if f is not None else None,
            'noise': number(f.noise) if f is not None else None,
            'intensity': number(f.intensity) if f is not None else None,
            'width': number(f.width) if f is not None else None,
            'secondPeakRatio': number(f.secondPeakRatio) if f is not None else None,
            'saturatedFraction': number(f.saturatedFraction) if f is not None else None,
            'signature': int(f.signature) if f is not None else None,
            'staleCount': self.staleCount, 'goodFrames': r['good'],
            'enterTrusted': enter.trusted if enter is not None else None,
            'enterSkip': enter.skip if enter is not None else None,
            'exitTrusted': exitV.trusted if exitV is not None else None,
            'enterReasons': list(enter.reasons) if enter is not None else None,
            'enterWarnings': list(enter.warnings) if enter is not None else None,
            'enterMetrics': metrics(enter),
            'reasons': list(exitV.reasons) if exitV is not None else None,
            'warnings': list(exitV.warnings) if exitV is not None else None,
            'exitMetrics': metrics(exitV),
            'confidence': number(exitV.confidence) if exitV is not None else None,
            'requestedStepUm': decision.stepUm, 'excursionBeforeUm': excursion,
            'recoverySteps': recovery.steps,
            'recoveryAttempts': recovery.attempts,
            'recoveryEvaluatedAttempt': recovery.evaluatedAttempt,
            'recoveryPlanSteps': recovery.planSteps,
            'recoveryStartUm': recovery.startUm,
            'recoveryPlannedSteps': recoveryPlan.steps if recoveryPlan else None,
            'recoveryTrigger': recovery.trigger,
            'recoveryPositionPx': recovery.positionPx,
            'recoveryProgressPx': recovery.progressPx,
            'recoveryAwaitingValidation': recovery.active and decision.action != 'fail',
            'recoveryPlanActive': recovery.active and decision.action != 'fail',
            'recoveryInitialPositionPx': recoveryPlan.positionPx if recoveryPlan else None,
            'recoveryEstimatedCorrectionUm': recoveryPlan.travelUm if recoveryPlan else None,
            'recoveryPlannedTravelUm': recoveryPlan.travelUm if recoveryPlan else None,
            'recoveryRemainingUm': (recoveryPlan.endUm - excursion
                                    if recoveryPlan and (recovery.active or recovery.handoff)
                                    else None),
            'recoveryOverallProgressPx': recovery.overallProgressPx,
            'recoveryHandoff': recovery.handoff,
            'recoveryInitialErrorPx': number(recovery.startErrorPx),
            'recoveryTolerancePx': number(recovery.tolerancePx),
            'recoveryResidualFraction': (number(abs(self.setPoint - recovery.positionPx)
                                                / abs(recovery.startErrorPx))
                                         if recovery.startErrorPx and recovery.positionPx is not None
                                         else None),
        })
        return decision

    def _relockFrame(self, features, signal, now) -> RelockDecision:
        r = self.relock
        if r is None:
            return RelockDecision('wait')
        if now < r['settleUntil']:
            return RelockDecision('wait', reason='settling')
        if now > r['deadline']:
            return self._relockFail('relock timed out')
        if r['waitFrames'] > 0:
            r['waitFrames'] -= 1
            return RelockDecision('wait', reason='step settling')
        if self.setPoint is None:
            return self._relockFail('no setpoint to return to')
        # During the planned move, the camera frames are only a pacing clock.
        # Do not evaluate their position, clipping, correlation or other image
        # features, even if a frame appears trustworthy. Reassess at the end.
        recovery = r['recovery']
        if recovery.active and recovery.planSteps < recovery.plan.steps:
            return self._executeRecoveryStep(r)
        useCorrelation = self.limits.minCorrelation > 0.0
        enter, exitV = self._verdicts(features, signal, withJump=False,
                                      useCorrelation=useCorrelation)
        r['diagnosticEnter'], r['diagnosticExit'] = enter, exitV
        self.lastVerdict = exitV
        if enter.skip:
            return RelockDecision('wait', reason='stale frame')
        if recovery.policy.enabled:
            decision = self._directedRecovery(r, features, signal, enter, useCorrelation)
            if decision is not None:
                return decision
        measured, confidence = float('nan'), float('nan')
        if signal is None or not math.isfinite(signal):
            pass  # invalid estimate: never compute a correction from it
        elif not useCorrelation:
            # Use the same estimate as the PI loop and calibration, not the
            # reference-derived position. Require a trustworthy measured spot.
            if features is not None and enter.trusted:
                measured, confidence = signal, 1.0
        elif features is None:
            measured = signal
        else:
            ncc = features.correlation
            if self.reference is not None and math.isfinite(ncc):
                confidence = float(ncc)
                if ncc >= self.limits.minCorrelation and 'signal' not in enter.reasons:
                    measured = features.correlationPosition
            elif 'signal' not in enter.reasons and not enter.reasons:
                measured, confidence = features.centroid, 1.0
        r['diagnosticMeasuredPx'] = self._diagnosticNumber(measured)
        if not math.isfinite(measured):
            r['good'] = 0
            if not recovery.auto and self.limits.searchEnabled and self.pxPerUm is not None:
                return self._searchStep(r)
            return RelockDecision('wait', reason='spot not found')
        error = self.setPoint - measured
        plan = plan_relock_step(error, self.pxPerUm, self.offsetFromGoodUm, confidence,
                                self.limits)
        if plan.done:
            if exitV.trusted or features is None:
                r['good'] += 1
                if r['good'] >= max(1, int(self.supervisorSettings.goodFramesToResume)):
                    self.relock = None
                    self.mode = LOCKED
                    self.offsetFromGoodUm = 0.0      # Z is good again
                    self.lastRelockResult = 'locked'
                    return RelockDecision('success', reason='within %.2f px' % abs(error))
            else:
                r['good'] = 0
            return RelockDecision('wait', reason='confirming (%s)' % exitV.reasonText)
        r['good'] = 0
        r['clamped'] = r['clamped'] or plan.clamped
        if plan.stepUm == 0.0:
            if plan.reason in ('excursion limit reached', 'no valid calibration'):
                return self._relockFail(plan.reason)
            return RelockDecision('wait', reason=plan.reason)
        return RelockDecision('move', plan.stepUm, plan.reason + (' (clamped)' if plan.clamped else ''))

    @staticmethod
    def _recoveryVisible(features, signal, enter):
        hard = set(enter.reasons) & (set(BLOCKING_TESTS) - {'clipped'})
        return (features is not None and signal is not None and math.isfinite(signal)
                and math.isfinite(features.centroid) and not hard)

    def _recoveryTrigger(self, features, useCorrelation):
        if features.clipped:
            return 'clipped'
        if useCorrelation and self.reference is not None:
            ncc, corrPos = features.correlation, features.correlationPosition
            if (not math.isfinite(ncc) or ncc < self.limits.minCorrelation
                    or not math.isfinite(corrPos)):
                return 'low correlation'
            if abs(corrPos - features.centroid) > self.thresholds.maxDisagreementPx:
                return 'correlation position disagrees with centroid'
        return None

    def _directedRecovery(self, r, features, signal, enter, useCorrelation):
        """Plan once, execute without image decisions, then assess the endpoint.

        Only a usable endpoint within the series' relative tolerance hands off
        to fine relock. A visible, improving endpoint can seed another plan.
        """
        rec = r['recovery']
        if rec.plan is not None and not rec.active:
            return None  # handed off; never start another series in this relock
        if self.staleCount:
            return RelockDecision('wait', reason='recovery: stale frame')
        visible = self._recoveryVisible(features, signal, enter)
        if not visible:
            if rec.active or rec.auto:
                return self._relockFail('recovery: endpoint spot untrusted' if rec.active
                                        else 'recovery: no usable initial spot')
            r['good'] = 0
            hard = set(enter.reasons) & (set(BLOCKING_TESTS) - {'clipped', 'signal'})
            if hard:
                return RelockDecision('wait', reason='recovery: blocked ' + ', '.join(sorted(hard)))
            if self.limits.searchEnabled and has_calibration(self.pxPerUm):
                return self._searchStep(r)
            return RelockDecision('wait', reason='spot not found')

        position = float(features.centroid)
        error = self.setPoint - position
        rec.positionPx = position
        trigger = self._recoveryTrigger(features, useCorrelation)
        if rec.active:
            rec.evaluatedAttempt = rec.attempts
            rec.progressPx = abs(rec.plan.errorPx) - abs(error)
            rec.overallProgressPx = abs(rec.startErrorPx) - abs(error)
            if not math.isfinite(error):
                return self._relockFail('recovery: invalid endpoint position')
            if rec.progressPx <= 0.0:
                return self._relockFail('recovery: endpoint did not approach setpoint')
            if abs(error) <= rec.tolerancePx and enter.trusted and trigger is None:
                rec.active = False
                rec.handoff = True
                return None
            if abs(error) <= self.limits.tolerancePx:
                return self._relockFail('recovery: endpoint spot untrusted')
            if rec.attempts >= rec.policy.maxAttempts:
                return self._relockFail('recovery: maximum attempts reached')
            trigger = 'repeat'
        elif trigger is None:
            if not rec.auto or abs(error) <= self.limits.tolerancePx:
                return None
            trigger = 'hold timeout'
        if features.clipped and not self._recoveryEdgeCompatible(features, error):
            if rec.active or rec.auto:
                return self._relockFail('recovery: clipping not correctable along focus axis')
            r['good'] = 0
            return RelockDecision('wait', reason='recovery: clipping not correctable along focus axis')
        return self._planRecovery(r, position, error, trigger)

    @staticmethod
    def _recoveryEdgeCompatible(features, error):
        edges = set(features.clippedEdges)
        return ((edges == {'row-start'} and error > 0)
                or (edges == {'row-end'} and error < 0))

    def _planRecovery(self, r, position, error, trigger):
        rec = r['recovery']
        rec.trigger = trigger
        r['good'] = 0
        start = self.offsetFromGoodUm
        if rec.startUm is None:
            rec.startUm = start
            rec.startErrorPx = error
            rec.tolerancePx = max(self.limits.tolerancePx,
                                  abs(error) * rec.policy.tolerancePercent / 100.)
        origin = rec.startUm
        if not math.isfinite(self.setPoint) or not has_calibration(self.pxPerUm):
            return self._relockFail('recovery: no valid setpoint or calibration', restoreToUm=origin)
        if abs(error) <= self.limits.tolerancePx:
            return self._relockFail('recovery: near setpoint but spot still untrusted', restoreToUm=origin)
        estimated = error / self.pxPerUm
        end = start + estimated
        limit = self.limits.maxExcursionUm
        if not math.isfinite(estimated) or not math.isfinite(end):
            return self._relockFail('recovery: invalid correction estimate', restoreToUm=origin)
        if (abs(estimated) > limit or abs(start) > limit or abs(end) > limit
                or abs(end - origin) > limit):
            return self._relockFail('recovery: estimated correction exceeds Max ΔZ', restoreToUm=origin)
        stepLimit = min(self.limits.maxStepUm, rec.policy.stepUm)
        if abs(estimated) > stepLimit * rec.policy.maxSteps + 1e-9:
            return self._relockFail('recovery: estimated correction exceeds step budget', restoreToUm=origin)
        steps = max(1, math.ceil(abs(estimated) / stepLimit - 1e-12))
        rec.plan = RecoveryPlan(position, error, start, end, steps, trigger)
        rec.active = True
        rec.attempts += 1
        rec.planSteps = 0
        if rec.attempts == 1:
            rec.overallProgressPx = 0.0
        return self._executeRecoveryStep(r)

    def _executeRecoveryStep(self, r):
        """Advance a fixed plan without consulting the camera measurement."""
        rec = r['recovery']
        plan = rec.plan
        remainingSteps = plan.steps - rec.planSteps
        if remainingSteps <= 0:
            return self._relockFail('recovery: planned steps exhausted')
        step = (plan.endUm - self.offsetFromGoodUm) / remainingSteps
        # Live shared safety limits still apply, even to a snapshotted plan.
        limit = self.limits.maxExcursionUm
        if (not math.isfinite(step) or step * plan.travelUm <= 0
                or abs(step) > min(self.limits.maxStepUm, rec.policy.stepUm) + 1e-9
                or abs(plan.travelUm) > limit + 1e-9
                or abs(plan.endUm) > limit + 1e-9
                or abs(plan.endUm - rec.startUm) > limit + 1e-9
                or abs(self.offsetFromGoodUm + step) > limit + 1e-9):
            return self._relockFail('recovery: planned move exceeds current limits')
        rec.steps += 1
        rec.planSteps += 1
        rec.trigger = plan.trigger
        return RelockDecision('move', step, 'recovery: ' + plan.trigger)

    def _searchStep(self, r) -> RelockDecision:
        offsets = search_offsets(self.limits)
        while r['searchIndex'] < len(offsets):
            target = offsets[r['searchIndex']]
            remaining = target - self.offsetFromGoodUm
            if abs(remaining) < 1e-9:
                r['searchIndex'] += 1
                continue
            step = max(-self.limits.maxStepUm, min(self.limits.maxStepUm, remaining))
            if abs(self.offsetFromGoodUm + step) > self.limits.maxExcursionUm + 1e-9:
                r['searchIndex'] += 1
                continue
            return RelockDecision('move', step, 'search %.2f µm' % target)
        return self._relockFail('spot not found within the search range')

    def noteRelockMove(self, stepUm: float):
        r = self.relock
        self.offsetFromGoodUm += float(stepUm)
        if r is not None:
            r['waitFrames'] = max(0, int(self.limits.settleFrames))
            r['steps'] += 1
            self._relockMoveCount += 1
            self._relockTravelUm += abs(float(stepUm))
            self._relockPeakExcursionUm = max(self._relockPeakExcursionUm, abs(self.offsetFromGoodUm))
        self.lastAppliedUm += float(stepUm)

    def relockExcursion(self) -> float:
        return float(self.offsetFromGoodUm)

    def noteRestored(self, stepUm: float):
        """The controller executed the restore move a failed relock asked for."""
        self.offsetFromGoodUm += float(stepUm)
        self._relockRestoreUm += float(stepUm)

    def _relockFail(self, reason, *, restoreToUm=None) -> RelockDecision:
        # Failed directed moves return to the start of the entire recovery
        # series, not the most recent correction or earlier search position.
        r = self.relock
        if restoreToUm is None:
            rec = r['recovery'] if r is not None else None
            restoreToUm = rec.startUm if rec is not None and rec.startUm is not None else 0.0
        restore = restoreToUm - self.offsetFromGoodUm
        if (abs(restore) > self.limits.maxExcursionUm + 1e-9
                or abs(restoreToUm) > self.limits.maxExcursionUm + 1e-9):
            restore = 0.0     # a live limit may have changed; never exceed it
        self.lastRelockResult = 'failed: ' + reason
        self.markLost('relock failed: ' + reason)
        return RelockDecision('fail', restore, reason)

    def abortRelock(self, reason='cancelled'):
        """Stop/cancel: Z stays where it is, the lock is lost (setpoint kept)."""
        if self.mode == RELOCKING or self.relock is not None:
            self._relockTraceMeta['abortReason'] = reason
            self.lastRelockResult = 'failed: ' + reason
            self.markLost('relock ' + reason)

    # -- reporting ---------------------------------------------------------
    def publish(self, state: str, now: Optional[float] = None) -> dict:
        v = self.lastVerdict
        snap = {
            'state': state,
            'confidence': None if v is None or not math.isfinite(v.confidence) else round(v.confidence, 4),
            'reasons': list(v.reasons) if v is not None else [],
            'warnings': list(v.warnings) if v is not None else [],
            'metrics': {k: (float(x) if isinstance(x, (int, float, np.floating)) else x)
                        for k, x in (v.metrics.items() if v is not None else ())},
            'heldFor': list(self.supervisor.lastReasons),
            'setPoint': self.setPoint,
            'lost': self.lost,
            'lostReason': self.lostReason,
            'hasReference': self.reference is not None,
            'calibrated': self.pxPerUm is not None,
            'thresholds': self.thresholds.to_dict(),
            'maxJumpUm': float(self.supervisorSettings.maxJumpUm),
            'lastRelockResult': self.lastRelockResult,
            'relockExcursionUm': self.relockExcursion(),
            'time': time.time() if now is None else now,
        }
        self._snapshot = snap
        return snap

    def statusSnapshot(self) -> dict:
        return dict(self._snapshot)

    # -- persistence -------------------------------------------------------
    def toState(self, extra: Optional[dict] = None) -> dict:
        state = {
            'setPoint': self.setPoint,
            'reference': self.reference.to_dict() if self.reference is not None else None,
            'pxPerUm': self.pxPerUm,
            'limits': dataclasses.asdict(self.limits),
            'hold': dataclasses.asdict(self.supervisorSettings),
        }
        state.update(extra or {})
        return state

    def applyStoredSettings(self, state: dict):
        """Limits and hold settings from a stored state (validated)."""
        self.limits = limits_from_dict(state.get('limits'), self.limits)
        hold = state.get('hold') or {}
        cur = self.supervisorSettings
        self.setHoldSettings(
            int(hold.get('goodFramesToResume', cur.goodFramesToResume)),
            float(hold.get('holdTimeoutS', cur.holdTimeoutS)),
            badFramesToHold=int(hold.get('badFramesToHold', cur.badFramesToHold)),
            maxJumpUm=float(hold.get('maxJumpUm', cur.maxJumpUm)),
            holdOnImageChange=bool(hold.get('holdOnImageChange', cur.holdOnImageChange)),
            maxJumpPx=float(hold.get('maxJumpPx', cur.maxJumpPx)))

    def applyStoredLock(self, state: dict):
        """Setpoint, reference and calibration for an explicit re-engage."""
        sp = state.get('setPoint')
        if sp is None or not math.isfinite(float(sp)):
            raise ValueError('no stored setpoint')
        ref = state.get('reference')
        px = state.get('pxPerUm')
        if px is None or not math.isfinite(float(px)) or abs(float(px)) < 1e-6:
            raise ValueError('no valid stored calibration; calibrate before re-engaging')
        self.reference = SpotReference.from_dict(ref) if ref else None
        self.pxPerUm = float(px)
        self.setPoint = float(sp)

    def setHoldSettings(self, goodFrames: int, timeoutS: float, *, badFramesToHold=None,
                        maxJumpUm=None, holdOnImageChange=None, maxJumpPx=None):
        """Validate everything, then apply; ``None`` keeps the current value."""
        cur = self.supervisorSettings
        goodFrames, timeoutS = int(goodFrames), float(timeoutS)
        bad = cur.badFramesToHold if badFramesToHold is None else int(badFramesToHold)
        jump = cur.maxJumpUm if maxJumpUm is None else float(maxJumpUm)
        jumpPx = cur.maxJumpPx if maxJumpPx is None else float(maxJumpPx)
        if goodFrames < 1 or goodFrames > 1000:
            raise ValueError('good frames to resume must be 1..1000')
        if not math.isfinite(timeoutS) or timeoutS <= 0 or timeoutS > 600:
            raise ValueError('hold timeout must be in (0, 600] s')
        if bad < 1 or bad > 1000:
            raise ValueError('bad frames to hold must be 1..1000')
        if not math.isfinite(jump) or jump <= 0 or jump > 100:
            raise ValueError('max jump must be in (0, 100] µm')
        if not math.isfinite(jumpPx) or jumpPx <= 0 or jumpPx > 1000:
            raise ValueError('max jump must be in (0, 1000] px')
        cur.goodFramesToResume = goodFrames
        cur.holdTimeoutS = timeoutS
        cur.badFramesToHold = bad
        cur.maxJumpUm = jump
        cur.maxJumpPx = jumpPx
        if holdOnImageChange is not None:
            cur.holdOnImageChange = bool(holdOnImageChange)
