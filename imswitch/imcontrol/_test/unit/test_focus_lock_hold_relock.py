"""Hold instead of unlock, lost, pause/resume and bounded relock, driven
through the real controller update loop with simulated frames (no hardware).
"""
import threading

import pytest

from imswitch.imcontrol.controller.controllers.FocusLockController import FocusLockController
from imswitch.imcontrol.model import focus_lock_quality as flq

from .focus_lock_sim import Rig


@pytest.fixture(autouse=True)
def _state_file(tmp_path, monkeypatch):
    path = tmp_path / 'focus_lock_state.json'
    monkeypatch.setattr(flq, 'lock_state_path', lambda: path)
    return path


@pytest.fixture
def rig(monkeypatch):
    return Rig(monkeypatch)


def test_clean_frames_stay_locked_and_follow_drift(rig):
    engine = rig.lock()
    assert engine.reference is not None
    assert not hasattr(engine.thresholds, 'learned'), 'limits are fixed, nothing is learned'
    states = []
    for _ in range(60):
        rig.zFocus += 0.005                       # slow drift
        states.append(rig.frame())
    assert set(states) == {'locked'}, 'no false hold on clean frames'
    assert abs(rig.spotRow() - rig.row0) < 0.5, 'the loop followed the drift'


def test_image_change_alone_only_warns_by_default(rig):
    engine = rig.lock()
    states = rig.frames(8, amp=300)               # the spot is much dimmer
    assert set(states) == {'locked'}
    assert engine.lastVerdict.warnings and not engine.lastVerdict.reasons
    assert any(q.get('warnings') for q in rig.ctrl._widget.quality)


def test_bad_frames_hold_then_good_frames_resume(rig):
    engine = rig.lock()
    engine.setHoldSettings(5, 5.0, holdOnImageChange=True)
    zBefore = rig.z
    states = rig.frames(6, amp=300)               # much dimmer spot, option on
    assert states[0] == 'locked', 'one untrusted frame is skipped, not a hold'
    assert set(states[1:]) == {'holding'}, 'it keeps holding'
    assert rig.z == zBefore, 'Z frozen while holding'
    assert 'intensity' in engine.lastVerdict.reasons
    states = rig.frames(engine.supervisorSettings.goodFramesToResume + 1)
    assert states[-1] == 'locked'
    assert 'holding' in rig.ctrl._widget.states
    assert 'holding' in rig.ctrl._logger.text().lower()


def test_hold_does_not_wind_up_the_integrator(rig):
    rig.ctrl._widget.kiEdit.value = '40'
    rig.lock()
    rig.frames(20, amp=0)                         # spot gone: holding
    rig.frames(5)
    moves = list(rig.moves)
    rig.frames(3)
    assert all(abs(m) < 0.5 for m in rig.moves[len(moves):]), 'no windup kick on resume'


def test_bad_frames_past_timeout_go_lost_and_keep_the_setpoint(rig):
    engine = rig.lock()
    engine.setHoldSettings(5, 1.0)
    setPoint = rig.ctrl.pi.setPoint
    zBefore = rig.z
    states = rig.frames(15, amp=0)
    assert states[0] == 'locked' and states[1] == 'holding' and states[-1] == 'lost'
    assert rig.z == zBefore
    assert engine.setPoint == pytest.approx(setPoint)
    assert engine.reference is not None
    assert rig.ctrl.locked is False
    assert FocusLockController.waitForFocusReacquired(rig.ctrl, 0.1) is False
    # good frames do not re-engage a lost lock by themselves
    assert set(rig.frames(10)) == {'lost'}
    assert rig.z == zBefore


def test_oversized_correction_holds_and_is_never_applied(rig):
    rig.lock()
    rig.ctrl._widget.kpEdit.value = '50'
    zBefore = rig.z
    # a genuine 12 µm jump: the PI step would be 6 µm > the 3 µm limit
    rig.zFocus -= 12.0
    assert rig.frame() == 'locked', 'the first frame is a 120 px jump: skipped, not applied'
    assert rig.z == zBefore
    assert rig.frame() == 'holding', 'then the 6 µm step is refused by the safety limit'
    assert rig.z == zBefore


def test_user_unlock_from_lost_is_unlocked(rig):
    engine = rig.lock()
    engine.setHoldSettings(5, 0.5)
    rig.frames(10, amp=0)
    assert rig.state() == 'lost'
    FocusLockController.unlockFocus(rig.ctrl)
    assert rig.state() == 'unlocked'


# ---------------------------------------------------------------- pause/resume

def _in_thread(fn, *args):
    box = {}
    thread = threading.Thread(target=lambda: box.setdefault('value', fn(*args)), daemon=True)
    thread.start()
    return thread, box


def _drive(rig, thread, n=200, **frameKw):
    for _ in range(n):
        rig.pump()
        if not thread.is_alive():
            break
        rig.frame(**frameKw)
        thread.join(0.005)
    rig.pump()
    thread.join(5)
    assert not thread.is_alive()


def test_pause_resume_across_a_simulated_xy_move(rig):
    rig.lock()
    thread, box = _in_thread(FocusLockController.pauseFocusLock, rig.ctrl)
    _drive(rig, thread, n=5)
    assert box['value'] == 'paused'
    zPaused = rig.z
    # XY move: junk frames, and the new tile sits 0.8 µm off focus (tilt)
    rig.frames(5, amp=0)
    rig.zFocus += 0.8
    rig.frames(3)
    assert rig.state() == 'paused' and rig.z == zPaused, 'nothing moves while paused'
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 10.0)
    _drive(rig, thread)
    assert box['value'] == 'locked'
    assert rig.state() == 'locked'
    relockMoves = [m for m in rig.moves]
    assert all(abs(m) <= rig.ctrl._lockEngine().limits.maxStepUm + 1e-9 for m in relockMoves)
    assert abs(rig.spotRow() - rig.row0) <= rig.ctrl._lockEngine().limits.tolerancePx + 0.3


def test_pause_and_resume_touch_widgets_only_on_the_controller_thread(rig):
    rig.lock()
    threads = []
    button = rig.ctrl._widget.lockButton
    original = button.setChecked

    def setChecked(value):
        threads.append(threading.current_thread())
        original(value)

    button.setChecked = setChecked
    rig.ctrl._widget.setLockState = lambda state: threads.append(threading.current_thread())
    thread, box = _in_thread(FocusLockController.pauseFocusLock, rig.ctrl)
    _drive(rig, thread, n=5)
    rig.zFocus += 0.3
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 10.0)
    _drive(rig, thread)
    assert box['value'] == 'locked'
    assert threads and all(t is rig.main for t in threads)


def test_relock_hits_the_clamps_fails_and_returns_to_last_good_z(rig):
    engine = rig.lock()
    FocusLockController.pauseFocusLock(rig.ctrl)        # GUI thread: inline
    zGood = rig.z
    rig.zFocus += 5.0                                    # beyond the 3 µm budget
    rig.moves.clear()
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 30.0)
    _drive(rig, thread, n=400, dt=0.1)
    assert box['value'] == 'failed'
    assert rig.state() == 'lost'
    limits = engine.limits
    assert all(abs(m) <= limits.maxStepUm + 1e-9 for m in rig.moves[:-1])
    excursion, peak = 0.0, 0.0
    for m in rig.moves:
        excursion += m
        peak = max(peak, abs(excursion))
    assert peak <= limits.maxExcursionUm + 1e-9, 'total excursion clamped'
    assert rig.z == pytest.approx(zGood), 'back at the last good Z'
    assert 'excursion' in FocusLockController.getFocusLockResumeReason(rig.ctrl)


def test_no_relock_move_without_calibration(monkeypatch):
    rig = Rig(monkeypatch, calibrated=False)
    rig.lock()
    FocusLockController.pauseFocusLock(rig.ctrl)
    rig.zFocus += 0.5
    rig.moves.clear()
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 5.0)
    _drive(rig, thread)
    assert box['value'] == 'failed'
    assert rig.moves == []
    assert 'calibration' in FocusLockController.getFocusLockResumeReason(rig.ctrl)


def test_stop_during_a_resume_wait_returns_promptly(rig):
    rig.lock()
    FocusLockController.pauseFocusLock(rig.ctrl)
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 60.0)
    for _ in range(3):
        rig.pump()
        rig.frame(amp=0)                                 # spot gone: relock waits
    zBefore = rig.z
    FocusLockController.cancelFocusLockResume(rig.ctrl)
    thread.join(2)
    assert not thread.is_alive(), 'Stop does not hang'
    assert box['value'] == 'cancelled'
    rig.pump()
    assert rig.state() == 'lost'
    rig.frames(3)
    assert rig.z == zBefore


def test_exception_during_relock_leaves_z_and_reports(rig):
    rig.lock()
    FocusLockController.pauseFocusLock(rig.ctrl)
    rig.zFocus += 0.8
    rig.moveError = RuntimeError('serial timeout')
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 10.0)
    zBefore = rig.z
    _drive(rig, thread)
    assert box['value'] == 'failed'
    assert rig.z == zBefore
    assert 'serial timeout' in FocusLockController.getFocusLockResumeReason(rig.ctrl)
    assert rig.state() == 'lost'


def test_resume_from_the_gui_thread_is_refused(rig):
    rig.lock()
    with pytest.raises(RuntimeError):
        FocusLockController.resumeFocusLock(rig.ctrl)


def test_resume_without_a_lock_is_a_no_op(rig):
    rig.frame()
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 1.0)
    _drive(rig, thread, n=5)
    assert box['value'] == 'unlocked'
    assert rig.moves == []


def test_relock_from_lost_by_the_button(rig):
    engine = rig.lock()
    engine.setHoldSettings(5, 0.5)
    rig.frames(10, amp=0)
    assert rig.state() == 'lost'
    rig.zFocus += 0.6
    FocusLockController.startRelock(rig.ctrl)
    states = rig.frames(60)
    assert states[-1] == 'locked'


def test_scan_during_hold_hands_over_cleanly(rig):
    rig.lock()
    rig.frames(2, amp=0)
    assert rig.state() == 'holding'
    rig.ctrl._widget.ScanBlock = None
    FocusLockController.scanUnlockFocus(rig.ctrl)
    assert rig.state() == 'suspended'
    assert rig.ctrl._lockEngine().mode == flq.LOCKED


# ---------------------------------------------------------------- persistence

def test_saved_state_restores_limits_and_reengages_only_on_request(rig, monkeypatch, _state_file):
    engine = rig.lock()
    FocusLockController.setFocusLockRelockLimits(rig.ctrl, 0.25, 2.0, 0.8, 8.0, False, 1.0)
    setPoint = engine.setPoint
    assert _state_file.exists()
    # "restart": a fresh controller on the same setup/actuator
    fresh = Rig(monkeypatch, calibrated=False)
    fresh.z = rig.z + 0.4                       # the sample moved meanwhile
    FocusLockController._loadStoredLockSettings(fresh.ctrl)
    assert fresh.ctrl._lockEngine().limits.maxStepUm == 0.25
    assert fresh.ctrl._storedLockAvailable
    fresh.frames(5)
    assert fresh.state() == 'unlocked' and fresh.moves == [], 'never engages by itself'
    FocusLockController.reengagePreviousFocusLock(fresh.ctrl)
    states = fresh.frames(80)
    assert states[-1] == 'locked'
    assert fresh.ctrl.pi.setPoint == pytest.approx(setPoint)
    assert all(abs(m) <= 0.25 + 1e-9 for m in fresh.moves[:3])


def test_reengage_without_stored_calibration_is_refused(rig, monkeypatch):
    rig.ctrl._lockEngine().pxPerUm = None
    rig.lock()
    FocusLockController.unlockFocus(rig.ctrl)
    with pytest.raises(RuntimeError, match='calibration'):
        FocusLockController.reengagePreviousFocusLock(rig.ctrl)


def test_a_step_of_the_spot_is_followed_and_the_lock_continues(rig):
    """One frame 30 px away (3 µm at 10 px/µm, over the 1 µm = 10 px jump
    limit), then the spot stays there: one skipped correction, never holding,
    and the loop then corrects towards the setpoint."""
    rig.lock()
    rig.ctrl._widget.kpEdit.value = '2'
    engine = rig.ctrl._lockEngine()
    zBefore = rig.z
    states = rig.frames(1, row=rig.row0 + 30)
    assert states == ['locked'] and rig.z == zBefore, 'skipped: no move on the jump frame'
    assert engine.lastVerdict.reasons == ('jump',)
    states = rig.frames(6, row=rig.row0 + 30)
    assert set(states) == {'locked'}, 'never holding'
    assert rig.z != zBefore, 'the lock continues correcting at the new position'
    assert not engine.lost and engine.supervisor.badCount == 0


def test_relock_correlation_setting_persists_and_legacy_api_keeps_it(rig, monkeypatch):
    rig.lock()
    ctrl = rig.ctrl
    ctrl.setFocusLockRelockLimits(minCorrelation=0.0)
    assert ctrl._lockEngine().limits.minCorrelation == 0.0
    ctrl.setFocusLockRelockLimits(0.25, 2.0, 0.8, 8.0, False, 1.0)
    assert ctrl._lockEngine().limits.minCorrelation == 0.0
    fresh = Rig(monkeypatch, calibrated=False)
    fresh.ctrl._loadStoredLockSettings()
    assert fresh.ctrl._lockEngine().limits.minCorrelation == 0.0
    with pytest.raises(ValueError, match='minCorrelation'):
        ctrl.setFocusLockRelockLimits(minCorrelation=-0.1)
    assert ctrl._lockEngine().limits.minCorrelation == 0.0


def test_directed_recovery_runtime_api_and_persistence(monkeypatch):
    rig = Rig(monkeypatch, pxPerUm=-40.)
    rig.lock()
    ctrl = rig.ctrl
    ctrl.setFocusLockRelockLimits(1., 7., 1., 10., False, 2., minCorrelation=0.,
                                 recoveryEnabled=True, recoveryStepUm=.5, recoveryMaxSteps=8, recoveryMaxAttempts=4,
                                 recoveryTolerancePercent=12.5, recoveryAutoAfterHold=True)
    fresh = Rig(monkeypatch, calibrated=False)
    fresh.ctrl._loadStoredLockSettings()
    assert fresh.ctrl._lockEngine().limits.recoveryEnabled
    assert fresh.ctrl._lockEngine().limits.recoveryStepUm == .5
    assert fresh.ctrl._lockEngine().limits.recoveryMaxSteps == 8
    assert fresh.ctrl._lockEngine().limits.recoveryMaxAttempts == 4
    assert fresh.ctrl._lockEngine().limits.recoveryTolerancePercent == 12.5
    assert fresh.ctrl._lockEngine().limits.recoveryAutoAfterHold
    # The legacy API call must not discard the new options.
    ctrl.setFocusLockRelockLimits(1., 7., 1., 10., False, 2.)
    assert ctrl._lockEngine().limits.recoveryEnabled
    assert ctrl._lockEngine().limits.recoveryMaxAttempts == 4
    assert ctrl._lockEngine().limits.minCorrelation == 0.



def test_auto_recovery_controller_relocks_after_hold_timeout(monkeypatch):
    rig = Rig(monkeypatch, pxPerUm=40.)
    engine = rig.lock()
    engine.setHoldSettings(5, .5)
    rig.ctrl.setFocusLockRelockLimits(1., 7., 1., 10., minCorrelation=0.,
        recoveryEnabled=True, recoveryAutoAfterHold=True, recoveryMaxSteps=10)
    rig.zFocus += 3.4  # spot near row 14, clipped
    states = rig.frames(65)
    assert 'holding' in states and 'relocking' in states
    assert states[-1] == 'locked'
    assert engine.relockDiagnostics()['trigger'] == 'hold timeout'
    assert abs(rig.spotRow() - rig.row0) < 1.5


def test_auto_recovery_controller_never_starts_while_paused(monkeypatch):
    rig = Rig(monkeypatch, pxPerUm=40.)
    engine = rig.lock()
    engine.limits.recoveryEnabled = engine.limits.recoveryAutoAfterHold = True
    engine.setHoldSettings(5, .5)
    engine.pause()
    rig.zFocus += 3.4
    z = rig.z
    assert set(rig.frames(20)) == {'paused'}
    assert rig.z == z


def test_nonblocking_relock_times_out_without_camera_estimates(rig):
    engine = rig.lock()
    engine.beginRelock(rig.clock.t, timeoutS=.5, trigger='hold timeout')
    rig.clock.t += 1.
    # Previous OneShot has already been consumed; update receives no estimate.
    FocusLockController.update(rig.ctrl)
    assert rig.state() == 'lost'
    assert engine.relockDiagnostics()['finalReason'] == 'relock timed out'


@pytest.mark.parametrize('state', ['holding', 'lost'])
def test_clear_lock_forgets_setpoint_and_saved_reference_without_moving(rig, state):
    engine = rig.lock()
    engine.setHoldSettings(5, .5)
    rig.frames(2 if state == 'holding' else 10, amp=0)
    assert rig.state() == state
    ctrl = rig.ctrl
    z, moves = rig.z, list(rig.moves)
    # The current actuator's settings must be retained, and other entries untouched.
    flq.save_lock_state('sim-setup', 'other', {'setPoint': 42.})
    ctrl._widget.focusLockGraph.lineLock = object()
    ctrl._onClearLockClicked()
    assert rig.state() == 'unlocked'
    assert not ctrl._widget.lockButton.isChecked()
    assert ctrl._widget.lockButton.label == 'Lock'
    assert ctrl._widget.focusLockGraph.lineLock is None
    assert not ctrl._widget.quality[-1]['reasons']
    assert engine.setPoint is None and engine.reference is None
    assert engine.pxPerUm == rig.pxPerUm
    assert ctrl.__dict__.get('pi') is None and ctrl.lockPosition is None
    assert not ctrl._storedLockAvailable
    saved = flq.load_lock_state('sim-setup', 'Z')
    assert saved['setPoint'] is None and saved['reference'] is None
    assert saved['pxPerUm'] == rig.pxPerUm and saved['hold']['holdTimeoutS'] == .5
    assert flq.load_lock_state('sim-setup', 'other')['setPoint'] == 42.
    with pytest.raises(RuntimeError, match='no stored setpoint'):
        ctrl.reengagePreviousFocusLock()
    assert set(rig.frames(10)) == {'unlocked'}
    assert rig.z == z and rig.moves == moves
    rig.lock()
    assert rig.state() == 'locked' and engine.setPoint is not None


def test_clear_lock_action_does_not_clear_active_lock(rig):
    engine = rig.lock()
    setpoint = engine.setPoint
    rig.ctrl._onClearLockClicked()
    assert rig.state() == 'locked' and engine.setPoint == setpoint
