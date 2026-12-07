"""Qt-free focus-lock trust module: features, verdict, state
machine, relock planning, persistence; plus the simulation that decided
centroid-vs-correlation and the disturbance confusion table (smaller sample
sizes than the report's run, same conclusions).
"""
import dataclasses
import json
import math
import time

import numpy as np
import pytest
import scipy.ndimage as ndi

from imswitch.imcontrol.model import focus_lock_quality as flq

H = W = 300
_yy, _xx = np.mgrid[0:H, 0:W]


def spot(row, col=150, amp=1000.0, sigma=12.0):
    return amp * np.exp(-((_yy - row) ** 2 + (_xx - col) ** 2) / (2 * sigma ** 2))


def raw(img, rng, noise=10.0):
    return np.clip(100 + img + rng.normal(0, noise, img.shape), 0, 65535).astype(np.uint16)


def centroid_existing(gf):
    """The controller's estimator (ProcessDataThread.update / _spotCentre)."""
    r, c = np.unravel_index(np.argmax(gf), gf.shape)
    r0, r1, c0, c1 = max(0, r - 50), min(H, r + 50), max(0, c - 50), min(W, c + 50)
    w = gf[r0:r1, c0:c1] - np.median(gf)
    w = np.clip(w - 0.1 * w.max(), 0, None)
    p = w.sum(1)
    return float((p * np.arange(p.size)).sum() / p.sum() + r0), int(r), int(c)


def features(img_raw, reference=None):
    gf = ndi.gaussian_filter(img_raw.astype(np.float32), 7)
    _, r, c = centroid_existing(gf)
    return flq.measure_frame(gf, img_raw, r, c, reference)


@pytest.fixture
def rng():
    return np.random.default_rng(3)


@pytest.fixture
def reference(rng):
    return flq.make_reference(features(raw(spot(150.0), rng, noise=0.0)))


# --------------------------------------------------------------- features

def test_correlation_recovers_a_subpixel_shift(rng, reference):
    for shift in (-7.3, -0.4, 0.0, 0.25, 3.6):
        f = features(raw(spot(150.0 + shift), rng), reference)
        assert f.correlationPosition == pytest.approx(150.0 + shift, abs=0.08)
        assert f.correlation > 0.99


def test_saturation_clipping_and_signature(rng, reference):
    img = raw(spot(150.0, amp=200000), rng)
    f = features(img, reference)
    assert f.saturatedFraction > 0.02
    edge = features(raw(spot(2.0), rng), reference)
    assert edge.clipped
    a = raw(spot(150.0), rng)
    assert flq.frame_signature(a) == flq.frame_signature(a.copy())
    assert flq.frame_signature(a) != flq.frame_signature(raw(spot(150.0), rng))


# ----------------------------------------------- accuracy: centroid vs NCC

def test_correlation_is_not_more_accurate_than_the_centroid(rng, reference):
    """The decision: the centroid stays the control signal; the correlation
    serves confidence and relock. (Report: noise 10 -> centroid 0.009 px RMS,
    correlation 0.012 px; noise 60 -> 0.055 vs 0.076 px.)"""
    rows = 150 + rng.uniform(-15, 15, 60)
    ce, co = [], []
    for row in rows:
        img = raw(spot(row), rng, noise=30)
        gf = ndi.gaussian_filter(img.astype(np.float32), 7)
        c, r_, c_ = centroid_existing(gf)
        f = flq.measure_frame(gf, img, r_, c_, reference)
        ce.append(c - row)
        co.append(f.correlationPosition - row)
    rms_c = float(np.sqrt(np.mean(np.square(ce))))
    rms_o = float(np.sqrt(np.mean(np.square(co))))
    assert rms_c < 0.05 and rms_o < 0.08
    assert rms_o >= 0.9 * rms_c, 'if this fails, revisit the decision'


def test_trust_features_are_cheap(rng, reference):
    img = raw(spot(150.0), rng)
    gf = ndi.gaussian_filter(img.astype(np.float32), 7)
    _, r, c = centroid_existing(gf)
    start = time.perf_counter()
    for _ in range(50):
        flq.measure_frame(gf, img, r, c, reference)
    per_frame = (time.perf_counter() - start) / 50
    assert per_frame < 0.02, f'{per_frame * 1e3:.1f} ms per frame'


# ------------------------------------------------------- confusion table

def _learned(rng, reference):
    """The fixed thresholds (there is no learning any more)."""
    return flq.TrustThresholds()


def _occluded(cut, factor, row=150.0):
    s = spot(row)
    s[:int(cut), :] *= factor
    return s


CASES = [
    # name, image, expected flagged (fixed thresholds, image tests blocking)
    ('noise x3', lambda: spot(150.0), 30, False),
    ('intensity drop to 30%', lambda: spot(150.0, amp=300), 10, True),
    ('intensity drop to 60%', lambda: spot(150.0, amp=600), 10, False),
    ('occlusion half x0.2', lambda: _occluded(150, 0.2), 10, True),
    # mild occlusions move the centroid less than the fixed agreement limit (2 px)
    ('occlusion half x0.5', lambda: _occluded(150, 0.5), 10, False),
    ('occlusion quarter x0.2', lambda: _occluded(142, 0.2), 10, False),
    ('shape change sigma 18', lambda: spot(150.0, sigma=18), 10, True),
    ('second spot outside window', lambda: spot(150.0) + spot(260.0, amp=800), 10, True),
    ('second spot inside window', lambda: spot(150.0) + spot(185.0, amp=600), 10, True),
    ('real small defocus 0.5 px', lambda: spot(150.5), 10, False),
    ('real large defocus step 15 px', lambda: spot(165.0, sigma=15), 10, True),
    ('spot gone', lambda: spot(150.0, amp=0), 10, True),
]


@pytest.mark.parametrize('name,make,noise,expected', CASES, ids=[c[0] for c in CASES])
def test_confusion_case(rng, reference, name, make, noise, expected):
    thresholds = _learned(rng, reference)
    flagged = 0
    for _ in range(4):
        f = features(raw(make(), rng, noise), reference)
        # the confusion table is about the image tests, so let them block
        v = flq.assess_frame(f, reference, thresholds, flq.FrameContext(previousSignal=150.0),
                             holdOnImageChange=True)
        flagged += not v.trusted
    assert flagged == (4 if expected else 0), name


def test_persistent_occlusion_stays_flagged_after_the_jump(rng, reference):
    """The first occluded frame is a jump; the following ones must still fail
    (agreement), or a dirt particle would be locked onto after N frames."""
    thresholds = _learned(rng, reference)
    prev = 150.0
    for i in range(5):
        f = features(raw(_occluded(150, 0.2), rng), reference)
        v = flq.assess_frame(f, reference, thresholds, flq.FrameContext(previousSignal=prev),
                             strict=True, holdOnImageChange=True)
        prev = f.centroid
        assert not v.trusted
        if i:
            assert set(v.reasons) & {'agreement', 'intensity', 'width', 'correlation'}


def test_clean_false_flag_rate_is_zero(rng, reference):
    thresholds = _learned(rng, reference)
    prev, flagged = 150.0, 0
    for _ in range(150):
        f = features(raw(spot(150.0 + rng.normal(0, 0.05)), rng), reference)
        flagged += not flq.assess_frame(f, reference, thresholds,
                                        flq.FrameContext(previousSignal=prev)).trusted
        prev = f.centroid
    assert flagged == 0


# ------------------------------------------------------------- verdict

def _f(**kw):
    base = dict(centroid=150.0, peakAboveBackground=500.0, noise=5.0, intensity=1000.0,
                width=10.0, secondPeakRatio=0.1, saturatedFraction=0.0, clipped=False,
                signature=1, correlation=0.999, correlationPosition=150.0,
                peakPosition=150.0)
    base.update(kw)
    return flq.FrameFeatures(**base)


REF = flq.SpotReference(profile=np.ones(10, np.float32), start=145, colLo=0, colHi=10,
                        centroid=150.0, intensity=1000.0, width=10.0, peak=500.0)


@pytest.mark.parametrize('kw,reason', [
    (dict(peakAboveBackground=20.0), 'signal'),
    (dict(intensity=300.0), 'intensity'),
    (dict(correlation=0.5), 'correlation'),
    (dict(width=20.0), 'width'),
    (dict(secondPeakRatio=0.9), 'second-peak'),
    (dict(saturatedFraction=0.5), 'saturation'),
    (dict(clipped=True), 'clipped'),
    (dict(centroid=160.0, correlationPosition=160.0, peakPosition=160.0), 'jump'),
    (dict(correlationPosition=153.0), 'agreement'),
])
def test_each_test_reports_its_own_reason(kw, reason):
    # holdOnImageChange: every test blocks, as before the blocking/advisory split
    v = flq.assess_frame(_f(**kw), REF, flq.TrustThresholds(),
                         flq.FrameContext(previousSignal=150.0), holdOnImageChange=True)
    assert not v.trusted and reason in v.reasons
    assert v.confidence <= 0.5
    # by default only the blocking tests make a frame untrusted; the others warn
    d = flq.assess_frame(_f(**kw), REF, flq.TrustThresholds(),
                         flq.FrameContext(previousSignal=150.0))
    if reason in flq.BLOCKING_TESTS:
        assert not d.trusted and reason in d.reasons and not d.warnings
    else:
        assert d.trusted and reason in d.warnings and reason not in d.reasons
        assert d.confidence <= 0.5, 'the warning lowers the confidence'
        assert d.warningText == 'image changed: ' + ', '.join(d.warnings)


def test_tests_are_split_into_blocking_and_advisory():
    assert set(flq.BLOCKING_TESTS) == {'signal', 'clipped', 'saturation', 'stale', 'jump'}
    assert set(flq.ADVISORY_TESTS) == {'intensity', 'correlation', 'width', 'second-peak',
                                       'agreement'}
    assert set(flq.BLOCKING_TESTS) | set(flq.ADVISORY_TESTS) == set(flq.TESTS)


def test_an_advisory_failure_alone_does_not_hold_by_default_but_does_with_the_option():
    f = _f(correlation=0.5, intensity=300.0, width=20.0)
    v = flq.assess_frame(f, REF, flq.TrustThresholds(), flq.FrameContext())
    assert v.trusted and v.reasons == () and set(v.warnings) == {'intensity', 'correlation', 'width'}
    assert {'intensity', 'correlation', 'width'} <= set(v.metrics)
    assert v.confidence < 0.5
    v = flq.assess_frame(f, REF, flq.TrustThresholds(), flq.FrameContext(),
                         holdOnImageChange=True)
    assert not v.trusted and v.warnings == () and 'correlation' in v.reasons
    # a blocking failure next to an advisory one: only the blocking one is the reason
    v = flq.assess_frame(_f(correlation=0.5, clipped=True), REF, flq.TrustThresholds(),
                         flq.FrameContext())
    assert v.reasons == ('clipped',) and v.warnings == ('correlation',)


def test_expected_shift_from_the_last_correction_is_not_a_jump():
    ctx = flq.FrameContext(previousSignal=150.0, expectedShiftPx=8.0)
    f = _f(centroid=158.0, correlationPosition=158.0, peakPosition=158.0)
    assert flq.assess_frame(f, REF, flq.TrustThresholds(), ctx).trusted


def test_stale_frames_are_skipped_then_fail():
    t = flq.TrustThresholds()
    v = flq.assess_frame(_f(), REF, t, flq.FrameContext(staleCount=1))
    assert v.trusted and v.skip
    v = flq.assess_frame(_f(), REF, t, flq.FrameContext(staleCount=t.staleFramesAllowed + 1))
    assert not v.trusted and 'stale' in v.reasons


def test_strict_thresholds_are_stricter():
    t = flq.TrustThresholds()
    s = t.strict()
    assert s.minCorrelation > t.minCorrelation and s.minSnr > t.minSnr
    assert s.maxJumpPx == t.maxJumpPx, 'movement while the stage settles is normal'
    assert s.intensityBand[0] > t.intensityBand[0] and s.intensityBand[1] < t.intensityBand[1]
    # a blocking measurement test is stricter to leave holding ...
    f = _f(peakAboveBackground=45.0)            # snr 9: above 8, below 10
    assert flq.assess_frame(f, REF, t, flq.FrameContext()).trusted
    assert not flq.assess_frame(f, REF, t, flq.FrameContext(), strict=True).trusted
    # ... an advisory one only when advisory tests block
    f = _f(correlation=0.86)
    assert flq.assess_frame(f, REF, t, flq.FrameContext(), strict=True).trusted
    assert not flq.assess_frame(f, REF, t, flq.FrameContext(), strict=True,
                                holdOnImageChange=True).trusted
    # the jump test is not tightened on exit
    f = _f(centroid=154.0, correlationPosition=154.0, peakPosition=154.0)
    assert flq.assess_frame(f, REF, t, flq.FrameContext(previousSignal=150.0),
                            strict=True).trusted


# ----------------------------------------------------------- supervisor

def _v(ok, skip=False):
    return flq.FrameVerdict(ok, () if ok else ('x',), {}, 1.0 if ok else 0.0, skip)


def test_supervisor_hysteresis_and_timeout():
    sup = flq.LockSupervisor(flq.SupervisorSettings(goodFramesToResume=3, holdTimeoutS=1.0,
                                                    badFramesToHold=1))
    assert sup.frame(_v(True), _v(True), 0.0) == 'apply'
    assert sup.frame(_v(False), _v(False), 0.1) == 'hold'
    # trusted by the entry thresholds but not the exit ones: still holding
    assert sup.frame(_v(True), _v(False), 0.2) == 'hold'
    assert sup.frame(_v(True), _v(True), 0.3) == 'hold'
    assert sup.frame(_v(True), _v(True), 0.4) == 'hold'
    assert sup.frame(_v(True), _v(True), 0.5) == 'resume'
    assert sup.state == flq.LOCKED
    sup.frame(_v(False), _v(False), 1.0)
    assert sup.frame(_v(False), _v(False), 2.1) == 'lost'


# --------------------------------------------------------------- relock

def test_relock_step_is_clamped_and_needs_calibration():
    limits = flq.RelockLimits()
    step = flq.plan_relock_step(50.0, 10.0, 0.0, 0.99, limits)
    assert step.stepUm == pytest.approx(0.5) and step.clamped
    step = flq.plan_relock_step(50.0, 10.0, 2.8, 0.99, limits)
    assert step.stepUm == pytest.approx(0.2)
    step = flq.plan_relock_step(50.0, 10.0, 3.0, 0.99, limits)
    assert step.stepUm == 0.0 and step.reason == 'excursion limit reached'
    assert flq.plan_relock_step(50.0, None, 0.0, 0.99, limits).reason == 'no valid calibration'
    assert flq.plan_relock_step(0.5, None, 0.0, 0.99, limits).done


def test_low_confidence_never_increases_the_excursion():
    limits = flq.RelockLimits()
    assert flq.plan_relock_step(5.0, 10.0, 0.0, 0.3, limits).stepUm == 0.0
    # back toward the last good Z is allowed even on low confidence
    step = flq.plan_relock_step(-5.0, 10.0, 1.0, 0.3, limits)
    assert step.stepUm == pytest.approx(-0.5)
    assert flq.plan_relock_step(5.0, 10.0, 0.0, float('nan'), limits).stepUm == 0.0


def test_search_offsets_stay_inside_the_budget():
    limits = flq.RelockLimits(searchEnabled=True, searchRangeUm=10.0, maxExcursionUm=1.0,
                              searchStepUm=0.4)
    offsets = flq.search_offsets(limits)
    assert offsets and max(abs(o) for o in offsets) <= 1.0


@pytest.mark.parametrize('kw', [dict(maxStepUm=0), dict(maxExcursionUm=-1),
                                dict(maxStepUm=5, maxExcursionUm=1),
                                dict(timeoutS=float('nan'))])
def test_invalid_limits_refused(kw):
    with pytest.raises(ValueError):
        flq.RelockLimits(**kw).validate()


# ---------------------------------------------------------- persistence

def test_state_round_trip_is_atomic_and_per_actuator(tmp_path, reference):
    path = tmp_path / 'state.json'
    engine = flq.FocusLockEngine()
    engine.reference, engine.pxPerUm, engine.setPoint = reference, 12.5, 151.2
    flq.save_lock_state('setupA', 'Piezo', engine.toState(), path=path)
    flq.save_lock_state('setupA', 'StageZ', {'setPoint': 1.0}, path=path)
    flq.save_lock_state('setupB', 'Piezo', {'setPoint': 2.0}, path=path)
    assert not list(tmp_path.glob('.focuslock_*')), 'no temporary file left behind'
    stored = flq.load_lock_state('setupA', 'Piezo', path=path)
    other = flq.FocusLockEngine()
    other.applyStoredLock(stored)
    assert other.setPoint == pytest.approx(151.2) and other.pxPerUm == 12.5
    assert np.allclose(other.reference.profile, reference.profile)
    assert flq.load_lock_state('setupA', 'Nope', path=path) is None
    data = json.loads(path.read_text())
    assert set(data) == {'setupA', 'setupB'}


def test_corrupt_or_foreign_state_is_refused(tmp_path):
    path = tmp_path / 'state.json'
    path.write_text(json.dumps({'s': {'Z': {'version': 99, 'setPoint': 1}}}))
    with pytest.raises(ValueError):
        flq.load_lock_state('s', 'Z', path=path)
    with pytest.raises(ValueError):
        flq.SpotReference.from_dict({'profile': [1, float('nan'), 1, 1, 1, 1], 'start': 0,
                                     'colLo': 0, 'colHi': 1, 'centroid': 1, 'intensity': 1,
                                     'width': 1, 'peak': 1})
    engine = flq.FocusLockEngine()
    with pytest.raises(ValueError, match='calibration'):
        engine.applyStoredLock({'setPoint': 1.0, 'pxPerUm': None})
    assert math.isfinite(flq.TrustThresholds().minSnr)


def test_confidence_says_how_close_a_frame_is_to_a_limit():
    """Seen on the rig: it read 1 / 0.999 or exactly 0.5 and nothing between,
    because it was the spot correlation, capped when a test failed."""
    from imswitch.imcontrol.model.focus_lock_quality import TrustThresholds, limit_usage

    t = TrustThresholds()
    clean = {'signal': 80.0, 'intensity': 1.0, 'correlation': 0.999, 'width': 1.0, 'jump': 0.2,
             'agreement': 0.1}
    usage = limit_usage(clean, t)
    assert max(usage.values()) < 0.15
    near = dict(clean, jump=0.8 * t.maxJumpPx)
    assert max(limit_usage(near, t), key=limit_usage(near, t).get) == 'jump'
    assert limit_usage(near, t)['jump'] == pytest.approx(0.8)
    assert limit_usage(dict(clean, jump=t.maxJumpPx), t)['jump'] == pytest.approx(1.0)
    assert limit_usage(dict(clean, jump=2 * t.maxJumpPx), t)['jump'] == pytest.approx(2.0)
    assert limit_usage(dict(clean, intensity=t.intensityBand[0]), t)['intensity'] == pytest.approx(1.0)
    assert limit_usage(dict(clean, correlation=t.minCorrelation), t)['correlation'] == pytest.approx(1.0)
    assert limit_usage(dict(clean, clipped=True), t)['clipped'] > 1


def test_the_setpoint_line_is_one_line_and_goes_with_an_unlock():
    """Seen on the rig: every lost lock left its red line on the plot."""
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.FocusLockController import FocusLockController

    class Plot:
        def __init__(self):
            self.lines = []

        def addLine(self, **kw):
            line = object()
            self.lines.append(line)
            return line

        def removeItem(self, line):
            self.lines.remove(line)

    plot = Plot()
    controller = FocusLockController.__new__(FocusLockController)
    controller.__dict__['_widget'] = SimpleNamespace(focusPlot=plot, focusLockGraph=SimpleNamespace())
    controller._ensureLockLine(3.0)
    controller._ensureLockLine(4.0)                    # already shown: not a second one
    assert len(plot.lines) == 1
    controller._removeLockLine()
    controller._removeLockLine()                       # nothing left to remove: no error
    assert plot.lines == []
    controller._ensureLockLine(None)                   # no setpoint: no line
    assert plot.lines == []


# ------------------------------------------------------------ debounce, jump limit

def test_untrusted_frames_need_badFramesToHold_in_a_row():
    sup = flq.LockSupervisor(flq.SupervisorSettings(badFramesToHold=2))
    assert sup.frame(_v(False), _v(False), 0.0) == 'hold'
    assert sup.state == flq.LOCKED, 'one bad frame: skipped, not holding'
    assert sup.frame(_v(True), _v(True), 0.1) == 'apply'
    assert sup.frame(_v(False), _v(False), 0.2) == 'hold'
    assert sup.frame(_v(True), _v(True), 0.3) == 'apply', 'a good frame resets the count'
    assert sup.frame(_v(False), _v(False), 0.4) == 'hold'
    assert sup.frame(_v(False), _v(False), 0.5) == 'hold'
    assert sup.state == flq.HOLDING and sup.lastReasons == ('x',)


def test_max_jump_um_converts_with_the_calibration_and_falls_back_to_px():
    assert flq.jump_limit_px(1.0, 20.0) == pytest.approx(20.0)      # 50 nm per px
    assert flq.jump_limit_px(0.5, -20.0) == pytest.approx(10.0)     # sign of the slope is irrelevant
    for none in (None, float('nan'), 0.0):
        assert flq.jump_limit_px(1.0, none) == flq.TrustThresholds().maxJumpPx
    engine = flq.FocusLockEngine()
    assert engine.thresholds.maxJumpPx == flq.TrustThresholds().maxJumpPx
    engine.pxPerUm = 20.0
    assert engine.thresholds.maxJumpPx == pytest.approx(20.0)
    engine.setHoldSettings(5, 5.0, maxJumpUm=0.25)
    assert engine.thresholds.maxJumpPx == pytest.approx(5.0)
    assert flq.SupervisorSettings().maxJumpUm == 1.0 and flq.SupervisorSettings().badFramesToHold == 2
    assert not flq.SupervisorSettings().holdOnImageChange
    assert flq.SupervisorSettings().maxJumpPx == 5.0


def test_the_jump_limit_is_in_px_without_a_calibration_and_never_below_the_setting():
    engine = flq.FocusLockEngine()
    engine.setHoldSettings(5, 5.0, maxJumpUm=2.0, maxJumpPx=8.0)
    assert engine.thresholds.maxJumpPx == 8.0 and not flq.has_calibration(engine.pxPerUm)
    engine.pxPerUm = 25.0
    assert engine.thresholds.maxJumpPx == pytest.approx(50.0)
    engine.pxPerUm = None
    assert engine.thresholds.maxJumpPx == 8.0, 'removing the calibration switches back to px'
    assert not hasattr(flq, 'TrustLearner') and not hasattr(flq.TrustThresholds(), 'learned')


def test_hold_settings_are_validated_and_persisted():
    engine = flq.FocusLockEngine()
    for bad in (dict(badFramesToHold=0), dict(maxJumpUm=0.0), dict(maxJumpUm=float('nan'))):
        with pytest.raises(ValueError):
            engine.setHoldSettings(5, 5.0, **bad)
    assert engine.supervisorSettings.badFramesToHold == 2, 'a refused set changes nothing'
    engine.setHoldSettings(4, 3.0, badFramesToHold=3, maxJumpUm=0.4, holdOnImageChange=True,
                           maxJumpPx=7.0)
    other = flq.FocusLockEngine()
    other.applyStoredSettings(engine.toState())
    assert dataclasses.asdict(other.supervisorSettings) == dataclasses.asdict(engine.supervisorSettings)
    # a state saved before these settings existed keeps the defaults
    legacy = flq.FocusLockEngine()
    legacy.applyStoredSettings({'hold': {'goodFramesToResume': 7, 'holdTimeoutS': 2.0,
                                         'learnThresholds': True, 'learned': True}})
    assert legacy.supervisorSettings.goodFramesToResume == 7
    assert legacy.supervisorSettings.badFramesToHold == 2
    assert not hasattr(legacy.supervisorSettings, 'learnThresholds'), 'old learned fields are ignored'


def _engine_with_reference(**settings):
    engine = flq.FocusLockEngine()
    engine.pxPerUm = 20.0                     # 50 nm per px: 1 µm = 20 px
    engine.setHoldSettings(5, 5.0, **settings)
    engine.reference = REF
    engine.setPoint = 150.0
    return engine


def test_a_single_step_of_the_spot_is_followed_without_holding():
    engine = _engine_with_reference()
    assert engine.thresholds.maxJumpPx == pytest.approx(20.0)
    t = 0.0

    def feed(row):
        nonlocal t
        t += 0.1
        f = _f(centroid=row, correlationPosition=row, peakPosition=row, signature=int(t * 100))
        engine.observe(f, row)
        return engine.lockedFrame(f, row, t), engine.supervisor.state

    assert feed(150.0)[0] == 'apply'
    action, state = feed(180.0)                # 30 px = 1.5 µm in one frame
    assert (action, state) == ('hold', flq.LOCKED), 'skipped, not holding'
    assert engine.lastVerdict.reasons == ('jump',)
    for _ in range(6):                         # it stays at the new place
        action, state = feed(180.0)
        assert (action, state) == ('apply', flq.LOCKED)
    assert engine.supervisor.state == flq.LOCKED and not engine.lost


def test_a_measurement_failure_does_not_become_the_reference_for_the_jump_test():
    engine = _engine_with_reference()
    t = 0.0

    def feed(row, **kw):
        nonlocal t
        t += 0.1
        f = _f(centroid=row, correlationPosition=row, peakPosition=row, signature=int(t * 100),
               **kw)
        engine.observe(f, row)
        return engine.lockedFrame(f, row, t)

    assert feed(150.0) == 'apply'
    assert feed(40.0, peakAboveBackground=10.0) == 'hold'      # no signal: garbage centroid
    assert feed(150.5) == 'apply', 'back at the old place: not a jump from the garbage'
    assert engine.supervisor.state == flq.LOCKED


def test_two_consecutive_blocking_frames_hold_and_advisory_frames_do_not():
    engine = _engine_with_reference()
    t = 0.0

    def feed(**kw):
        nonlocal t
        t += 0.1
        f = _f(signature=int(t * 100), **kw)
        engine.observe(f, f.centroid)
        return engine.lockedFrame(f, f.centroid, t)

    for _ in range(5):                                          # image changed: warns only
        assert feed(correlation=0.3, width=25.0) == 'apply'
    assert engine.lastVerdict.warnings and engine.supervisor.state == flq.LOCKED
    assert feed(clipped=True) == 'hold' and engine.supervisor.state == flq.LOCKED
    assert feed(clipped=True) == 'hold' and engine.supervisor.state == flq.HOLDING
    assert engine.supervisor.lastReasons == ('clipped',)
    # advisory tests off: they do not block the way out either
    for _ in range(4):
        assert feed(correlation=0.3) == 'hold'
    assert feed(correlation=0.3) == 'resume'


def test_with_the_option_an_advisory_failure_holds_after_two_frames():
    engine = _engine_with_reference(holdOnImageChange=True)
    f = _f(correlation=0.3)
    engine.observe(f, 150.0)
    assert engine.lockedFrame(f, 150.0, 0.1) == 'hold' and engine.supervisor.state == flq.LOCKED
    f = _f(correlation=0.3, signature=2)
    engine.observe(f, 150.0)
    assert engine.lockedFrame(f, 150.0, 0.2) == 'hold' and engine.supervisor.state == flq.HOLDING
    assert engine.supervisor.lastReasons == ('correlation',)


def test_a_frame_with_nothing_in_it_gives_a_position_not_nan():
    """Seen on a rig with the focus camera on its mock: an all-zero frame has
    no centre of mass, the position came back NaN, and the trace plot raised
    on every repaint."""
    import importlib
    import numpy as np

    module = importlib.import_module(
        'imswitch.imcontrol.controller.controllers.FocusLockController')
    centre = module.ProcessDataThread._spotCentre

    empty = np.zeros((40, 12))
    assert centre(empty, empty) == 19.5                    # the middle of the window
    flat = np.full((40, 12), 7.0)                          # light, but no spot
    assert np.isfinite(centre(flat, flat))
    spot = np.zeros((40, 12))
    spot[9:12, 4:8] = 100.0
    assert centre(spot, spot) == 10.0                      # a real spot is unaffected


@pytest.mark.parametrize('ncc', [0.1, -0.5, float('nan'), 0.99])
@pytest.mark.parametrize('hold_on_change', [False, True])
def test_zero_relock_correlation_uses_normal_signal(ncc, hold_on_change):
    engine = _engine_with_reference(holdOnImageChange=hold_on_change)
    engine.limits.minCorrelation = 0.0
    engine.beginRelock(1.0)
    # The correlation position would request a different correction (or none).
    f = _f(centroid=155.0, peakPosition=155.0, correlationPosition=150.0,
           correlation=ncc)
    move = engine.relockFrame(f, 154.0, 1.1)
    assert move.action == 'move'
    assert move.stepUm == pytest.approx(-0.2)  # normal signal, not either feature position
    assert 'correlation' not in engine.lastVerdict.reasons
    assert 'agreement' not in engine.lastVerdict.reasons
    engine.noteRelockMove(move.stepUm)
    for i in range(2 + engine.supervisorSettings.goodFramesToResume):
        f = _f(correlation=ncc, correlationPosition=130.0, signature=i + 2)
        decision = engine.relockFrame(f, 150.0, 1.2 + i * 0.1)
    assert decision.action == 'success'
    # The separate normal-lock image quality setting is not modified.
    f = _f(correlation=0.1)
    enter, _ = engine._verdicts(f, 150.0)
    assert 'correlation' in (enter.reasons if hold_on_change else enter.warnings)


def test_nonzero_relock_correlation_preserves_reference_based_position():
    engine = _engine_with_reference()
    engine.beginRelock(1.0)
    f = _f(centroid=155.0, peakPosition=155.0, correlationPosition=156.0, correlation=0.4)
    assert engine.relockFrame(f, 154.0, 1.1).reason == 'spot not found'
    engine.limits.minCorrelation = 0.3
    move = engine.relockFrame(f, 154.0, 1.2)
    assert move.action == 'move' and move.stepUm == pytest.approx(-0.3)


@pytest.mark.parametrize('features, signal, stale', [
    (_f(peakAboveBackground=0), 155.0, 0),
    (_f(clipped=True), 155.0, 0),
    (_f(saturatedFraction=0.5), 155.0, 0),
    (_f(), 155.0, 1),
    (_f(), 155.0, 5),
    (None, 155.0, 0),
    (_f(), float('nan'), 0),
])
def test_zero_relock_correlation_still_requires_usable_measurement(features, signal, stale):
    engine = _engine_with_reference()
    engine.limits.minCorrelation = 0.0
    engine.beginRelock(1.0)
    engine.staleCount = stale
    decision = engine.relockFrame(features, signal, 1.1)
    assert decision.action == 'wait' and decision.stepUm == 0.0


@pytest.mark.parametrize('value', [-0.01, 1.01, float('nan'), float('inf')])
def test_invalid_relock_correlation_refused(value):
    with pytest.raises(ValueError, match='minCorrelation'):
        flq.limits_from_dict({'minCorrelation': value})


def test_zero_relock_correlation_persists_and_preserves_step_bounds():
    engine = flq.FocusLockEngine()
    engine.limits.minCorrelation = 0.0
    other = flq.FocusLockEngine()
    other.applyStoredSettings(engine.toState())
    assert other.limits.minCorrelation == 0.0
    assert flq.limits_from_dict({}).minCorrelation == 0.7
    limits = other.limits
    assert flq.plan_relock_step(100, 10, 0, float('nan'), limits).stepUm == 0.5
    assert flq.plan_relock_step(100, 10, 2.8, -0.5, limits).stepUm == pytest.approx(0.2)
    assert flq.plan_relock_step(100, 10, 3.0, 0, limits).reason == 'excursion limit reached'


def test_relock_diagnostics_horizontal_clipping_with_zero_correlation(rng, reference):
    engine = flq.FocusLockEngine()
    engine.setPoint = 150.0
    engine.pxPerUm = 10.0
    engine.reference = reference
    engine.limits.minCorrelation = 0.0
    engine.beginRelock(1.0, timeoutS=2.0)
    f = features(raw(spot(155.0, col=5.0), rng), reference)
    assert f.clippedEdges == ('col-start',)
    assert engine.relockFrame(f, f.centroid, 1.1).action == 'wait'
    trace = engine.relockDiagnostics()
    row = trace['frames'][-1]
    assert row['peakCol'] < 10
    assert row['frameShape'] == (H, W)
    assert row['clippedEdges'] == ['col-start']
    assert 'clipped' in row['enterReasons']
    assert row['measuredPx'] is None
    assert trace['minCorrelation'] == 0.0
    assert trace['moveCount'] == 0
    assert engine.relockFrame(f, f.centroid, 4.0).action == 'fail'
    assert engine.relockDiagnostics()['frames'][-1]['reason'] == 'relock timed out'
    json.dumps(engine.relockDiagnostics(), allow_nan=False)


def test_relock_diagnostics_zero_correlation_measures_and_tracks_moves():
    engine = _engine_with_reference()
    engine.limits.minCorrelation = 0.0
    engine.beginRelock(1.0)
    f = _f(centroid=155.0, peakPosition=155.0, correlation=0.1)
    move = engine.relockFrame(f, 154.0, 1.1)
    assert move.action == 'move'
    engine.noteRelockMove(move.stepUm)
    d = engine.relockDiagnostics()
    assert d['frames'][0]['measuredPx'] == 154.0
    assert d['moveCount'] == 1
    assert d['peakExcursionUm'] == pytest.approx(abs(move.stepUm))
    assert d['frames'][0]['correlation'] == 0.1
    json.dumps(d, allow_nan=False)


def _recovery_engine(*, slope=20., correlation=0., steps=8, step=0.5, attempts=3, tolerance=0.):
    engine = _engine_with_reference()
    engine.pxPerUm = slope
    engine.limits = flq.RelockLimits(maxStepUm=1., maxExcursionUm=7.,
        minCorrelation=correlation, settleFrames=2, recoveryEnabled=True,
        recoveryStepUm=step, recoveryMaxSteps=steps, recoveryMaxAttempts=attempts,
        recoveryTolerancePercent=tolerance)
    engine.beginRelock(1.0)
    return engine


@pytest.mark.parametrize('row,slope', [(12., -40.), (12., 40.), (288., -40.), (288., 40.)])
@pytest.mark.parametrize('tolerance', [0., 10.])
def test_directed_recovery_real_clipped_spot_relocks(rng, reference, row, slope, tolerance):
    engine = _recovery_engine(slope=slope, tolerance=tolerance)
    engine.reference = reference
    start_row = row
    actions = []
    for i in range(90):
        f = features(raw(spot(row), rng), reference)
        engine.observe(f, f.centroid)
        d = engine.relockFrame(f, f.centroid, 1.1 + i * .1)
        actions.append(d)
        if d.action == 'move':
            row += slope * d.stepUm
            engine.noteRelockMove(d.stepUm)
        elif d.action in ('success', 'fail'):
            break
    assert actions[0].reason == 'recovery: clipped'
    assert actions[0].stepUm * slope * (150 - start_row) > 0
    assert actions[-1].action == 'success'
    assert abs(row - 150) < 1.1
    assert not f.clipped
    trace = engine.relockDiagnostics()
    assert any(frame['recoveryProgressPx'] > 0 for frame in trace['frames']
               if frame['recoveryProgressPx'] is not None)
    if tolerance == 0.:
        assert sum(a.reason == 'recovery: repeat' for a in actions) >= 1
    assert any(frame['recoveryHandoff'] for frame in trace['frames'])
    json.dumps(trace, allow_nan=False)


@pytest.mark.parametrize('edges', [('col-start',), ('row-start', 'col-end'), (),
                                    ('row-start', 'row-end'), ('row-end',)])
def test_directed_recovery_does_not_guess_at_incompatible_clipping(edges):
    engine = _recovery_engine()
    d = engine.relockFrame(_f(centroid=10., clipped=True, clippedEdges=edges), 10., 1.1)
    assert d.action == 'wait' and d.stepUm == 0.


def test_directed_recovery_at_setpoint_but_low_correlation_does_not_lock():
    engine = _recovery_engine(correlation=.7)
    d = engine.relockFrame(_f(correlation=.1), 150., 1.1)
    assert d.action == 'fail' and 'still untrusted' in d.reason


def test_directed_recovery_no_calibration_no_move():
    engine = _recovery_engine(slope=None)
    d = engine.relockFrame(_f(centroid=10., clipped=True, clippedEdges=('row-start',)), 10., 1.1)
    assert d.action == 'fail' and d.stepUm == 0.


def test_directed_recovery_missing_spot_uses_existing_optional_search():
    engine = _recovery_engine()
    engine.limits.searchEnabled = True
    d = engine.relockFrame(_f(peakAboveBackground=0), float('nan'), 1.1)
    assert d.action == 'move' and d.reason.startswith('search ')
    assert engine.relock['recovery'].steps == 0


@pytest.mark.parametrize('settings', [{'recoveryStepUm': 0.}, {'recoveryStepUm': float('nan')},
                                      {'recoveryMaxSteps': 0}, {'recoveryMaxSteps': -1},
                                      {'recoveryMaxAttempts': 0}, {'recoveryMaxAttempts': -1}])
def test_directed_recovery_invalid_limits(settings):
    with pytest.raises(ValueError):
        flq.limits_from_dict(settings)


def test_directed_recovery_never_confirms_missing_features_with_enabled_correlation():
    engine = _recovery_engine(correlation=.7)
    for i in range(10):
        d = engine.relockFrame(None, 150., 1.1 + i * .1)
        assert d.action == 'wait' and engine.relock['good'] == 0


@pytest.mark.parametrize('row', [12., 288.])
def test_directed_recovery_real_spot_recovers_reference_correlation(rng, reference, row):
    engine = _recovery_engine(slope=-40., correlation=.7)
    engine.reference = reference
    for i in range(90):
        f = features(raw(spot(row), rng), reference)
        engine.observe(f, f.centroid)
        d = engine.relockFrame(f, f.centroid, 1.1 + i * .1)
        if d.action == 'move':
            row += engine.pxPerUm * d.stepUm
            engine.noteRelockMove(d.stepUm)
        elif d.action in ('success', 'fail'):
            break
    assert d.action == 'success'
    assert abs(row - 150) < 1.1
    assert f.correlation >= .7


def _finish_recovery_plan(engine, initial, intermediate, endpoint, *, decision=None, t=1.1):
    """Issue each move, then provide the endpoint only after final settling."""
    if decision is None:
        decision = engine.relockFrame(initial, initial.centroid, t)
    moves = []
    attempt = engine.relock['recovery'].attempts if engine.relock else 0
    while (decision.action == 'move' and decision.reason.startswith('recovery:')
           and engine.relock['recovery'].attempts == attempt):
        moves.append(decision.stepUm)
        engine.noteRelockMove(decision.stepUm)
        done = abs(engine.relock['recovery'].plan.endUm - engine.offsetFromGoodUm) < 1e-9
        f = endpoint if done else (intermediate[(len(moves) - 1) % len(intermediate)] if intermediate else _f())
        signal = f.centroid if f is not None else float('nan')
        for _ in range(engine.limits.settleFrames):
            t += .1
            assert engine.relockFrame(f, signal, t).reason == 'step settling'
        t += .1
        decision = engine.relockFrame(f, signal, t)
        assert len(moves) <= engine.limits.recoveryMaxSteps
    return moves, decision, t


@pytest.mark.parametrize('slope', [-40., 40.])
@pytest.mark.parametrize('correlation', [0., .7])
def test_endpoint_recovery_ignores_all_intermediate_localizations(slope, correlation):
    engine = _recovery_engine(slope=slope, correlation=correlation)
    initial = _f(centroid=20., clipped=True, clippedEdges=('row-start',))
    # These frames would previously cause premature handoff, reversal or failure.
    observations = [_f(centroid=3., clipped=True, clippedEdges=('row-start',)),
                    _f(centroid=295.), None, _f(saturatedFraction=.5),
                    _f(centroid=150.), _f(clipped=True, clippedEdges=('col-start',))]
    endpoint = _f(centroid=145., correlationPosition=145., peakPosition=145.)
    moves, d, _ = _finish_recovery_plan(engine, initial, observations, endpoint)
    assert len(moves) == 7
    assert moves == pytest.approx([130. / slope / 7] * 7)
    assert d.reason == 'recovery: repeat' and d.stepUm == pytest.approx(5. / slope)
    trace = engine.relockDiagnostics()['frames']
    assert not trace[-1]['recoveryHandoff']
    assert trace[-1]['recoveryAttempts'] == 2
    assert trace[-1]['recoveryOverallProgressPx'] == 125.
    assert trace[-1]['recoveryRemainingUm'] == pytest.approx(5. / slope)
    assert all(f['enterTrusted'] is None for f in trace[1:-1] if f['action'] == 'move')
    assert all(f['recoveryOverallProgressPx'] is None for f in trace[1:-1])
    json.dumps(engine.relockDiagnostics(), allow_nan=False)


@pytest.mark.parametrize('ncc,corrpos', [(.1, 150.), (.99, 150.), (float('nan'), float('nan'))])
def test_endpoint_recovery_low_or_inconsistent_correlation(ncc, corrpos):
    engine = _recovery_engine(slope=40., correlation=.7)
    initial = _f(centroid=90., correlation=ncc, correlationPosition=corrpos, peakPosition=90.)
    moves, d, _ = _finish_recovery_plan(engine, initial, [_f(centroid=150.)], _f())
    assert moves == pytest.approx([.5, .5, .5])
    assert d.action == 'wait' and d.reason.startswith('confirming')
    assert engine.relockDiagnostics()['frames'][-1]['recoveryHandoff']


@pytest.mark.parametrize('row', [10., 5., 295.])
def test_endpoint_recovery_rejects_insufficient_improvement_and_restores(row):
    engine = _recovery_engine(slope=40.)
    engine.offsetFromGoodUm = .3
    initial = _f(centroid=10., clipped=True, clippedEdges=('row-start',))
    moves, d, _ = _finish_recovery_plan(engine, initial, [_f()], _f(centroid=row))
    assert sum(moves) == pytest.approx(3.5)
    assert d.action == 'fail' and d.stepUm == pytest.approx(-3.5)
    assert d.reason == 'recovery: endpoint did not approach setpoint'
    engine.noteRestored(d.stepUm)
    assert engine.offsetFromGoodUm == pytest.approx(.3)


@pytest.mark.parametrize('endpoint', [None, _f(peakAboveBackground=0.), _f(saturatedFraction=.5),
                                      _f(clipped=True, clippedEdges=('row-start',))])
def test_endpoint_recovery_rejects_untrusted_final_frame(endpoint):
    engine = _recovery_engine(slope=40.)
    initial = _f(centroid=10., clipped=True, clippedEdges=('row-start',))
    moves, d, _ = _finish_recovery_plan(engine, initial, [None], endpoint)
    assert sum(moves) == pytest.approx(3.5)
    assert d.action == 'fail' and d.stepUm == pytest.approx(-3.5)
    assert d.reason == 'recovery: endpoint spot untrusted'


@pytest.mark.parametrize('limit,steps,reason', [(3., 8, 'Max ΔZ'), (7., 2, 'step budget')])
def test_endpoint_recovery_refuses_entire_overlimit_plan(limit, steps, reason):
    engine = _recovery_engine(slope=40., steps=steps)
    engine.limits.maxExcursionUm = limit
    engine.offsetFromGoodUm = .3
    f = _f(centroid=10., clipped=True, clippedEdges=('row-start',))
    d = engine.relockFrame(f, 10., 1.1)
    assert d.action == 'fail' and d.stepUm == 0.
    assert reason in d.reason
    assert engine.relockDiagnostics()['moveCount'] == 0


def test_endpoint_recovery_refuses_end_outside_excursion():
    engine = _recovery_engine(slope=40.)
    engine.offsetFromGoodUm = 4.
    f = _f(centroid=10., clipped=True, clippedEdges=('row-start',))
    d = engine.relockFrame(f, 10., 1.1)
    assert d.action == 'fail' and d.stepUm == 0.
    assert 'Max ΔZ' in d.reason


def test_endpoint_recovery_settings_roundtrip_and_snapshot():
    engine = _recovery_engine(slope=40., steps=3, step=.2, attempts=5)
    new = flq.FocusLockEngine()
    new.applyStoredSettings(engine.toState())
    assert new.limits.recoveryEnabled and new.limits.recoveryMaxSteps == 3
    assert new.limits.recoveryStepUm == .2
    assert new.limits.recoveryMaxAttempts == 5
    assert flq.limits_from_dict({}).recoveryMaxAttempts == 3
    engine.limits.recoveryMaxAttempts = 1
    assert engine.relock['recovery'].policy.maxAttempts == 5
    assert not flq.limits_from_dict({}).recoveryEnabled
    engine.limits.recoveryEnabled = False
    engine.limits.recoveryStepUm = .9
    move = engine.relockFrame(_f(centroid=130., clipped=True, clippedEdges=('row-start',)), 130., 1.1)
    assert move.stepUm == pytest.approx(.5 / 3)


def test_endpoint_recovery_does_not_validate_stale_final_frame():
    engine = _recovery_engine(slope=40.)
    f = _f(centroid=130., clipped=True, clippedEdges=('row-start',))
    d = engine.relockFrame(f, 130., 1.1)
    assert d.stepUm == .5
    engine.noteRelockMove(d.stepUm)
    engine.staleCount = 1
    for t in (1.2, 1.3):
        assert engine.relockFrame(_f(), 150., t).reason == 'step settling'
    assert engine.relockFrame(_f(), 150., 1.4).action == 'wait'
    assert engine.relock['recovery'].active
    engine.staleCount = 0
    assert engine.relockFrame(_f(), 150., 1.5).reason.startswith('confirming')
    assert not engine.relock['recovery'].active


def test_endpoint_recovery_timeout_restores_start():
    engine = _recovery_engine(slope=40.)
    engine.offsetFromGoodUm = .3
    f = _f(centroid=10., clipped=True, clippedEdges=('row-start',))
    d = engine.relockFrame(f, 10., 1.1)
    engine.noteRelockMove(d.stepUm)
    d2 = engine.relockFrame(f, 10., 12.)
    assert d2.action == 'fail' and d2.reason == 'relock timed out'
    assert d2.stepUm == pytest.approx(-d.stepUm)


def test_endpoint_recovery_live_safety_limit_stops_plan():
    engine = _recovery_engine(slope=40.)
    f = _f(centroid=10., clipped=True, clippedEdges=('row-start',))
    move = engine.relockFrame(f, 10., 1.1)
    engine.noteRelockMove(move.stepUm)
    engine.limits.maxStepUm = .25
    for t in (1.2, 1.3):
        assert engine.relockFrame(f, 10., t).reason == 'step settling'
    d = engine.relockFrame(f, 10., 1.4)
    assert d.action == 'fail' and d.stepUm == -.5
    assert d.reason == 'recovery: planned move exceeds current limits'


def test_endpoint_recovery_does_not_create_second_plan():
    engine = _recovery_engine(slope=40.)
    initial = _f(centroid=130., clipped=True, clippedEdges=('row-start',))
    moves, d, t = _finish_recovery_plan(engine, initial, [], _f())
    assert moves == [.5] and d.reason.startswith('confirming')
    d = engine.relockFrame(initial, 130., t + .1)
    assert d.action == 'wait' and d.reason == 'spot not found'
    assert engine.relock['recovery'].steps == 1


@pytest.mark.parametrize('slope', [-40., 40.])
@pytest.mark.parametrize('correlation', [0., .7])
def test_repeat_recovery_three_endpoints_then_normal_confirmation(slope, correlation):
    engine = _recovery_engine(slope=slope, correlation=correlation)
    initial = _f(centroid=20., clipped=True, clippedEdges=('row-start',))
    # First endpoint is still clipped, second has recovered localization but
    # is outside tolerance. Neither should hand over to normal relock yet.
    first = _f(centroid=60., clipped=True, clippedEdges=('row-start',), correlation=.1)
    second = _f(centroid=140., correlationPosition=140., peakPosition=140.)
    moves1, d, t = _finish_recovery_plan(engine, initial, [None, _f()], first)
    assert d.reason == 'recovery: repeat'
    assert sum(moves1) == pytest.approx(130. / slope)
    moves2, d, t = _finish_recovery_plan(engine, first, [_f(centroid=1.)], second, decision=d, t=t)
    # Give this synthetic series sufficient physical excursion budget for all three plans.
    assert d.reason == 'recovery: repeat'
    assert sum(moves2) == pytest.approx(90. / slope)
    moves3, d, t = _finish_recovery_plan(engine, second, [], _f(), decision=d, t=t)
    assert sum(moves3) == pytest.approx(10. / slope)
    assert d.reason.startswith('confirming')
    assert engine.relock['recovery'].attempts == 3
    assert engine.relock['recovery'].steps == len(moves1 + moves2 + moves3)
    for _ in range(engine.supervisorSettings.goodFramesToResume - 1):
        t += .1
        d = engine.relockFrame(_f(), 150., t)
    assert d.action == 'success'
    assert engine.relockDiagnostics()['frames'][-1]['recoveryAttempts'] == 3


@pytest.mark.parametrize('endpoint,attempts,reason', [
    (90., 2, 'maximum attempts reached'),
    (20., 3, 'endpoint did not approach setpoint'),
])
def test_repeat_recovery_failure_restores_original_start(endpoint, attempts, reason):
    engine = _recovery_engine(slope=40., attempts=attempts)
    engine.offsetFromGoodUm = .3
    initial = _f(centroid=50., clipped=True, clippedEdges=('row-start',))
    first = _f(centroid=80.)
    moves1, d, t = _finish_recovery_plan(engine, initial, [], first)
    assert d.reason == 'recovery: repeat'
    moves2, d, t = _finish_recovery_plan(engine, first, [], _f(centroid=endpoint), decision=d, t=t)
    assert d.action == 'fail' and reason in d.reason
    assert d.stepUm == pytest.approx(-sum(moves1 + moves2))
    engine.noteRestored(d.stepUm)
    assert engine.offsetFromGoodUm == pytest.approx(.3)


def test_repeat_recovery_refuses_second_plan_outside_total_excursion():
    engine = _recovery_engine(slope=40.)
    engine.limits.maxExcursionUm = 4.
    initial = _f(centroid=20., clipped=True, clippedEdges=('row-start',))
    moves, d, t = _finish_recovery_plan(engine, initial, [], _f(centroid=60.))
    assert d.action == 'fail' and 'Max ΔZ' in d.reason
    assert d.stepUm == pytest.approx(-sum(moves))


def test_repeat_recovery_any_positive_progress_below_tolerance_is_enough():
    engine = _recovery_engine(slope=40.)
    initial = _f(centroid=100., clipped=True, clippedEdges=('row-start',))
    moves, d, t = _finish_recovery_plan(engine, initial, [], _f(centroid=100.1))
    assert d.reason == 'recovery: repeat'
    assert engine.relock['recovery'].attempts == 2


def test_repeat_recovery_max_attempts_one_restores_even_if_improving():
    engine = _recovery_engine(slope=40., attempts=1)
    initial = _f(centroid=100., clipped=True, clippedEdges=('row-start',))
    moves, d, _ = _finish_recovery_plan(engine, initial, [], _f(centroid=140.))
    assert d.action == 'fail' and 'maximum attempts reached' in d.reason
    assert d.stepUm == pytest.approx(-sum(moves))


def test_repeat_recovery_second_plan_timeout_restores_whole_series():
    engine = _recovery_engine(slope=40.)
    engine.offsetFromGoodUm = .3
    initial = _f(centroid=100., clipped=True, clippedEdges=('row-start',))
    moves, d, _ = _finish_recovery_plan(engine, initial, [], _f(centroid=120.))
    assert d.reason == 'recovery: repeat'
    trace = engine.relockDiagnostics()['frames'][-1]
    assert trace['recoveryEvaluatedAttempt'] == 1 and trace['recoveryAttempts'] == 2
    engine.noteRelockMove(d.stepUm)
    total = sum(moves) + d.stepUm
    d = engine.relockFrame(None, float('nan'), 12.)
    assert d.action == 'fail' and d.reason == 'relock timed out'
    assert d.stepUm == pytest.approx(-total)


def test_repeat_recovery_second_endpoint_perpendicular_clipping_fails():
    engine = _recovery_engine(slope=40.)
    initial = _f(centroid=100., clipped=True, clippedEdges=('row-start',))
    moves, d, _ = _finish_recovery_plan(engine, initial, [],
        _f(centroid=140., clipped=True, clippedEdges=('col-start',)))
    assert d.action == 'fail' and 'clipping not correctable' in d.reason
    assert d.stepUm == pytest.approx(-sum(moves))


@pytest.mark.parametrize('percent', [-1., 101., float('nan'), float('inf')])
def test_planned_recovery_invalid_relative_tolerance(percent):
    with pytest.raises(ValueError, match='recoveryTolerancePercent'):
        flq.limits_from_dict({'recoveryTolerancePercent': percent})


def test_planned_recovery_legacy_defaults_and_persistence():
    old = flq.limits_from_dict({'recoveryEnabled': True, 'recoveryMaxAttempts': 4})
    assert old.recoveryTolerancePercent == 10. and not old.recoveryAutoAfterHold
    engine = flq.FocusLockEngine()
    engine.limits = flq.limits_from_dict({'recoveryEnabled': True,
        'recoveryAutoAfterHold': True, 'recoveryTolerancePercent': 12.5})
    fresh = flq.FocusLockEngine()
    fresh.applyStoredSettings(engine.toState())
    assert fresh.limits.recoveryAutoAfterHold
    assert fresh.limits.recoveryTolerancePercent == 12.5


def test_planned_recovery_relative_tolerance_fixed_across_attempts():
    engine = _recovery_engine(slope=40., tolerance=10.)
    initial = _f(centroid=50., clipped=True, clippedEdges=('row-start',))
    first = _f(centroid=120., peakPosition=120., correlationPosition=120.)
    moves, d, t = _finish_recovery_plan(engine, initial, [], first)
    assert d.reason == 'recovery: repeat'
    assert engine.relock['recovery'].tolerancePx == 10.
    # Changing the widget affects the next relock, not this active series.
    engine.limits.recoveryTolerancePercent = 0.
    second = _f(centroid=142., peakPosition=142., correlationPosition=142.)
    moves2, d, t = _finish_recovery_plan(engine, first, [], second, decision=d, t=t)
    assert d.action == 'move' and not d.reason.startswith('recovery:')
    trace = engine.relockDiagnostics()['frames'][-1]
    assert trace['recoveryHandoff'] and trace['recoveryAttempts'] == 2
    assert trace['recoveryTolerancePx'] == 10.
    assert trace['recoveryResidualFraction'] == pytest.approx(.08)
    assert abs(d.stepUm) == pytest.approx(.2)
    # Fine relock still must reach its independent 1 px tolerance.
    assert engine.mode == flq.RELOCKING


def test_planned_recovery_tolerance_floor():
    engine = _recovery_engine(slope=40., tolerance=10.)
    initial = _f(centroid=145., clipped=True, clippedEdges=('row-start',))
    endpoint = _f(centroid=149.2, peakPosition=149.2, correlationPosition=149.2)
    moves, d, _ = _finish_recovery_plan(engine, initial, [], endpoint)
    assert d.reason.startswith('confirming')
    assert engine.relockDiagnostics()['frames'][-1]['recoveryTolerancePx'] == 1.


def test_relative_tolerance_does_not_accept_unusable_correlation():
    engine = _recovery_engine(slope=40., correlation=.7, tolerance=10.)
    initial = _f(centroid=50., clipped=True, clippedEdges=('row-start',))
    endpoint = _f(centroid=145., correlation=.1, correlationPosition=145., peakPosition=145.)
    moves, d, _ = _finish_recovery_plan(engine, initial, [], endpoint)
    assert d.reason == 'recovery: repeat'
    assert not engine.relockDiagnostics()['frames'][-1]['recoveryHandoff']


@pytest.mark.parametrize('enabled,auto,calibrated,visible,expected', [
    (True, True, True, True, 'recovery'),
    (False, True, True, True, 'lost'),
    (True, False, True, True, 'lost'),
    (True, True, False, True, 'lost'),
    (True, True, True, False, 'lost'),
])
def test_auto_recovery_only_on_eligible_hold_timeout(enabled, auto, calibrated, visible, expected):
    engine = _engine_with_reference()
    engine.pxPerUm = 40. if calibrated else None
    engine.limits = flq.RelockLimits(maxStepUm=1., maxExcursionUm=7.,
        minCorrelation=0., recoveryEnabled=enabled, recoveryAutoAfterHold=auto,
        searchEnabled=True)
    engine.setHoldSettings(5, 1.)
    f = _f(centroid=20., clipped=True, clippedEdges=('row-start',)) if visible else None
    signal = 20. if visible else float('nan')
    assert engine.lockedFrame(f, signal, 0.) == 'hold'
    assert engine.lockedFrame(f, signal, .1) == 'hold'
    assert engine.lockedFrame(f, signal, .9) == 'hold'
    assert engine.lockedFrame(f, signal, 1.2) == expected
    if expected == 'recovery':
        assert engine.mode == flq.RELOCKING
        assert engine.relockDiagnostics()['trigger'] == 'hold timeout'
        d = engine.relockFrame(f, signal, 1.3)
        assert d.action == 'move' and d.reason == 'recovery: clipped'
    else:
        assert engine.lost and engine.relock is None


def test_auto_recovery_missing_first_frame_does_not_start_blind_search():
    engine = _engine_with_reference()
    engine.pxPerUm = 40.
    engine.limits = flq.RelockLimits(recoveryEnabled=True, recoveryAutoAfterHold=True,
                                   searchEnabled=True)
    engine.beginRelock(1., trigger='hold timeout')
    d = engine.relockFrame(None, float('nan'), 1.1)
    assert d.action == 'fail' and not d.stepUm
    assert engine.lost


def test_auto_recovery_trusted_off_target_spot_still_plans_full_move():
    engine = _engine_with_reference()
    engine.pxPerUm = 40.
    engine.limits = flq.RelockLimits(maxStepUm=1., maxExcursionUm=7.,
        recoveryEnabled=True, recoveryAutoAfterHold=True, minCorrelation=0.)
    engine.beginRelock(1., trigger='hold timeout')
    d = engine.relockFrame(_f(centroid=100.), 100., 1.1)
    assert d.action == 'move' and d.reason == 'recovery: hold timeout'
    assert engine.relock['recovery'].plan.travelUm == pytest.approx(1.25)



def test_failed_fine_relock_after_handoff_restores_recovery_origin():
    engine = _recovery_engine(slope=40., tolerance=10.)
    engine.offsetFromGoodUm = .3
    initial = _f(centroid=50., clipped=True, clippedEdges=('row-start',))
    endpoint = _f(centroid=145., peakPosition=145., correlationPosition=145.)
    moves, d, _ = _finish_recovery_plan(engine, initial, [], endpoint)
    assert d.action == 'move' and not d.reason.startswith('recovery:')
    engine.noteRelockMove(d.stepUm)
    moved = sum(moves) + d.stepUm
    assert engine.relockOverdue(12.)
    d = engine.relockFrame(None, float('nan'), 12.)
    assert d.action == 'fail' and d.stepUm == pytest.approx(-moved)
    engine.noteRestored(d.stepUm)
    assert engine.offsetFromGoodUm == pytest.approx(.3)


def test_auto_recovery_never_interrupts_successful_hold_resume():
    engine = _engine_with_reference()
    engine.pxPerUm = 40.
    engine.limits.recoveryEnabled = engine.limits.recoveryAutoAfterHold = True
    engine.setHoldSettings(2, 1.)
    f = _f(centroid=20., clipped=True, clippedEdges=('row-start',))
    engine.lockedFrame(f, 20., 0.)
    engine.lockedFrame(f, 20., .1)
    assert engine.mode == flq.HOLDING
    assert engine.lockedFrame(_f(), 150., .2) == 'hold'
    assert engine.lockedFrame(_f(), 150., .3) == 'resume'
    assert engine.mode == flq.LOCKED and engine.relock is None


def test_clear_lock_forgets_lock_but_keeps_calibration_settings_and_live_frame():
    engine = _engine_with_reference()
    engine.limits.recoveryEnabled = True
    engine.beginRelock(1.)
    frame = _f(centroid=130., correlationPosition=130., peakPosition=130.)
    engine.observe(frame, 130.)
    engine.relockFrame(frame, 130., 1.1)
    engine.lastRelockResult = 'failed: previous relock'
    engine.markLost('relock failed')
    limits, hold = engine.limits, engine.supervisorSettings
    engine.disengage(forget=True)
    assert engine.setPoint is None and engine.reference is None
    assert not engine.lost and not engine.lostReason and engine.relock is None
    assert engine.lastVerdict is None and not engine.lastRelockResult
    assert not engine.relockDiagnostics()['frames']
    assert engine.offsetFromGoodUm == 0.
    assert engine.pxPerUm == 20. and engine.limits is limits
    assert engine.supervisorSettings is hold and engine.lastFeatures is frame
    state = engine.toState()
    assert state['setPoint'] is None and state['reference'] is None
    assert state['limits']['recoveryEnabled']


def test_ordinary_disengage_keeps_the_lock_for_reengage():
    engine = _engine_with_reference()
    reference = engine.reference
    engine.markLost('test failure')
    engine.disengage()
    assert not engine.lost and engine.setPoint == 150.
    assert engine.reference is reference


@pytest.mark.parametrize('signal', [None, float('nan'), float('inf'), -float('inf')])
@pytest.mark.parametrize('has_features', [False, True])
def test_invalid_signal_is_untrusted_even_without_features(signal, has_features):
    engine = _engine_with_reference()
    features = _f() if has_features else None
    enter, exitV = engine._verdicts(features, signal)
    assert not enter.trusted and not exitV.trusted
    assert enter.reasons == exitV.reasons == ('signal',)
