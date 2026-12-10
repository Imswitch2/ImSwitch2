"""Focus-lock safety guard: an oversized correction must not reach the piezo.

Since the hold/relock work the trip *holds* the lock (Z frozen, setpoint kept,
state ``holding``) instead of dropping it for good; the safety property --
the oversized step is never applied -- is unchanged.

``updatePI`` drops the lock when the computed step exceeds the safety
threshold, but it used to ``return move`` afterwards -- and ``update`` applies
whatever it returns. The guard therefore unlocked *and then issued the very
step it existed to prevent*, driving the piezo by more than 3 um in one tick on
the way out of the lock.

That matters most right after a Z scan: the first tick sees an error built from
the entire scan-induced spot excursion, which is exactly the case that trips
the guard.
"""

import threading

import numpy as np
import pytest

from imswitch.imcontrol.controller.controllers.FocusLockController import (
    FocusLockController,
    PI,
)


SAFETY_THRESHOLD_UM = 3.0
DEADBAND_UM = 0.002


class _Logger:
    def __init__(self):
        self.warnings = []

    def warning(self, message, *args, **kwargs):
        self.warnings.append(message)

    def error(self, message, *args, **kwargs):  # pragma: no cover - unused
        pass


class _Line:
    def setValue(self, value):
        self.value = value


class _Image:
    def setImage(self, image):
        self.image = image


class _Curve:
    def setData(self, *args, **kwargs):
        self.data = args


class _Plot:
    def removeItem(self, item):
        self.removed = item


class _Graph:
    lineLock = object()


class _Button:
    def __init__(self):
        self.checked = True

    def isChecked(self):
        return self.checked

    def setChecked(self, value):
        self.checked = value


class _Widget:
    def __init__(self):
        self.center = _Line()
        self.camImg = _Image()
        self.focusPlotCurve = _Curve()
        self.focusPlot = _Plot()
        self.focusLockGraph = _Graph()
        self.lockButton = _Button()


class _ProcessDataThread:
    """Publishes one canned estimate, the way the real worker does."""

    def __init__(self, result):
        self._result = result

    def takeResult(self):
        result = self._result
        self._result = None
        return result


def _makeController(*, currentValue, kp, ki=0.0):
    """A FocusLockController wired for one ``update`` tick, no hardware.

    The real ``PI`` is used rather than a stub so the threshold arithmetic
    under test is the arithmetic that ships.
    """
    ctrl = FocusLockController.__new__(FocusLockController)
    ctrl._shutdownComplete = False
    ctrl._focusCalibrationActive = False
    ctrl._logger = _Logger()
    ctrl._widget = _Widget()

    ctrl.locked = True
    ctrl.aboutToLock = False
    ctrl._lastPIUpdate = None

    # Scan-arbitration state: unlockFocus abandons any reacquisition in flight,
    # and the safety trip reaches it through updatePI.
    ctrl._scanSuspendDepth = 0
    ctrl._scanOwnsFocusActuator = True
    ctrl._suspendedLock = False
    ctrl._preScanSetPoint = None
    ctrl._reacquireDeadline = None
    ctrl._reacquireSamples = None
    ctrl._reacquireFailed = False
    ctrl._pendingMove = 0.0
    ctrl._reacquireDone = threading.Event()
    ctrl._reacquireDone.set()

    # Set point 0 with a feedback value of `currentValue` gives error
    # `-currentValue`; the PI's first step is out = kp * error.
    ctrl.setPointSignal = currentValue
    ctrl.pi = PI(0.0, multiplier=1, kp=kp, ki=ki, nominalDt=0.1)

    ctrl.buffer = 40
    ctrl.currPoint = 0
    ctrl.setPointData = np.zeros(ctrl.buffer)
    ctrl.timeData = np.zeros(ctrl.buffer)
    ctrl.startTime = 0.0

    ctrl._FocusLockController__processDataThread = _ProcessDataThread(
        (np.zeros((4, 4)), currentValue, 1.0)
    )

    ctrl.moves = []
    ctrl.movePositioner = ctrl.moves.append
    return ctrl


# --------------------------------------------------------------------------
# updatePI in isolation
# --------------------------------------------------------------------------

def test_oversized_step_reports_no_motion_and_holds_the_lock():
    ctrl = _makeController(currentValue=100.0, kp=1.0)

    move = FocusLockController.updatePI(ctrl)

    assert move == 0.0, 'the tripping step must not be handed back to the caller'
    assert FocusLockController.focusLockState(ctrl) == 'holding'
    assert ctrl._logger.warnings, 'the safety trip must be logged'


def test_step_within_the_threshold_is_reported_unchanged():
    ctrl = _makeController(currentValue=1.0, kp=1.0)

    move = FocusLockController.updatePI(ctrl)

    assert move == pytest.approx(-1.0)
    assert ctrl.locked is True


def test_threshold_is_on_magnitude_not_sign():
    """A large *negative* step trips the guard just as a positive one does."""
    ctrl = _makeController(currentValue=-100.0, kp=1.0)

    move = FocusLockController.updatePI(ctrl)

    assert move == 0.0
    assert FocusLockController.focusLockState(ctrl) == 'holding'


# --------------------------------------------------------------------------
# The guard as seen through a real update() tick
# --------------------------------------------------------------------------

def test_safety_trip_moves_the_piezo_nowhere():
    """The regression: unlock fired, and the oversized move went out anyway."""
    ctrl = _makeController(currentValue=100.0, kp=1.0)

    FocusLockController.update(ctrl)

    assert ctrl.moves == []
    assert FocusLockController.focusLockState(ctrl) == 'holding'


def test_normal_correction_still_reaches_the_piezo():
    """The guard must not have been bought by disabling the loop."""
    ctrl = _makeController(currentValue=1.0, kp=1.0)

    FocusLockController.update(ctrl)

    assert ctrl.moves == [pytest.approx(-1.0)]
    assert ctrl.locked is True


def test_correction_inside_the_deadband_is_not_issued():
    ctrl = _makeController(currentValue=DEADBAND_UM / 2, kp=1.0)

    FocusLockController.update(ctrl)

    assert ctrl.moves == []
    assert ctrl.locked is True


def test_update_does_not_correct_a_lock_dropped_mid_tick():
    """``update`` must re-read ``locked`` rather than trust its own branch.

    Belt-and-braces for the same defect: even if some future ``updatePI`` path
    unlocks while still returning a non-zero step, no correction may be sent.
    """
    ctrl = _makeController(currentValue=1.0, kp=1.0)

    def unlockButStillAskForAMove(timestamp=None):
        ctrl.locked = False
        return 2.5

    ctrl.updatePI = unlockButStillAskForAMove

    FocusLockController.update(ctrl)

    assert ctrl.moves == []


# --------------------------------------------------------------------------
# Velocity-form output and the carried-forward correction
# --------------------------------------------------------------------------

def test_the_loop_reports_an_increment_not_its_running_command():
    """The positioner integrates relative moves, so applying the running
    command as one made the actuator integrate an already-integrated signal.
    Simulated against the rig's calibration, that loop diverges at the shipped
    gains; returning the increment settles to a few nm.
    """
    pi = PI(0.0, multiplier=1, kp=1.0, ki=0.0, nominalDt=0.1)

    first = pi.update(-1.0, 0.1)
    second = pi.update(-1.0, 0.1)

    assert first == pytest.approx(1.0)
    # Error unchanged, so a proportional loop asks for no further movement.
    assert second == pytest.approx(0.0)
    # The running command is still tracked, for diagnostics.
    assert pi.out == pytest.approx(1.0)


def test_sub_threshold_corrections_accumulate_rather_than_vanish():
    """The integral term alone is routinely below the smallest worthwhile
    move. Discarding it would throw the integral action away and leave a
    standing error the loop could never work off."""
    ctrl = _makeController(currentValue=0.0, kp=1.0)
    step = DEADBAND_UM * 0.4

    for _ in range(2):
        FocusLockController._applyCorrection(ctrl, step)
    assert ctrl.moves == [], 'not yet worth a hardware command'

    FocusLockController._applyCorrection(ctrl, step)

    assert ctrl.moves == [pytest.approx(step * 3)]
    assert ctrl._pendingMove == 0.0


def test_opposing_sub_threshold_corrections_cancel():
    ctrl = _makeController(currentValue=0.0, kp=1.0)

    FocusLockController._applyCorrection(ctrl, DEADBAND_UM * 0.9)
    FocusLockController._applyCorrection(ctrl, -DEADBAND_UM * 0.9)

    assert ctrl.moves == []
    assert ctrl._pendingMove == pytest.approx(0.0)


def test_a_carried_correction_is_dropped_when_the_loop_restarts():
    """A fragment computed against an old setpoint must not be applied after
    the loop is re-armed against a new one."""
    ctrl = _makeController(currentValue=0.0, kp=1.0)
    FocusLockController._applyCorrection(ctrl, DEADBAND_UM * 0.9)
    assert ctrl._pendingMove != 0.0

    FocusLockController._clearPendingCorrection(ctrl)

    assert ctrl._pendingMove == 0.0


@pytest.mark.parametrize('bad_value', [float('nan'), float('inf'), -float('inf'), None])
def test_invalid_measurement_does_not_move_and_eventually_holds(bad_value):
    ctrl = _makeController(currentValue=1.0, kp=1.0)
    ctrl._pendingMove = 0.001
    for _ in range(2):
        ctrl._FocusLockController__processDataThread = _ProcessDataThread(
            (np.zeros((4, 4)), bad_value, 1.0))
        ctrl.update()
    assert ctrl.moves == []
    assert ctrl.setPointSignal == 1.0
    assert ctrl._lastTiltFocusMeasurement is None
    assert ctrl._pendingMove == 0.0
    assert ctrl.focusLockState() == 'holding'
    assert not ctrl.pi.started


@pytest.mark.parametrize('step', [float('nan'), float('inf'), -float('inf')])
def test_bad_correction_does_not_poison_pending_movement(step):
    ctrl = _makeController(currentValue=0.0, kp=1.0)
    ctrl._pendingMove = 0.001
    ctrl._applyCorrection(step)
    assert ctrl._pendingMove == 0.001
    assert ctrl.moves == []
    ctrl._applyCorrection(0.002)
    assert ctrl.moves == [pytest.approx(0.003)]


@pytest.mark.parametrize('pending,step', [(float('nan'), .1), (float('inf'), .1), (1e308, 1e308)])
def test_invalid_accumulator_is_cleared_without_moving(pending, step):
    ctrl = _makeController(currentValue=0.0, kp=1.0)
    ctrl._pendingMove = pending
    ctrl._applyCorrection(step)
    assert ctrl._pendingMove == 0.0 and ctrl.moves == []


@pytest.mark.parametrize('bad_value', [float('nan'), float('inf'), -float('inf'), None])
def test_pi_rejects_bad_input_without_changing_its_state(bad_value):
    pi = PI(0.0, multiplier=1, kp=1.0, ki=0.5, nominalDt=0.1)
    assert pi.update(1.0, 0.1) == -1.0
    state = dict(pi.__dict__)
    assert pi.update(bad_value, 0.1) == 0.0
    if bad_value is not None:
        assert pi.update(1.0, bad_value) == 0.0
    assert pi.__dict__ == state
    assert np.isfinite(pi.update(1.0, 0.1))


def test_pi_overflow_does_not_commit_invalid_state():
    pi = PI(0.0, multiplier=1, kp=1e308, ki=0.0, nominalDt=0.1)
    before = dict(pi.__dict__)
    assert pi.update(-1e308) == 0.0
    assert pi.__dict__ == before


@pytest.mark.parametrize('bad_step', [float('nan'), float('inf'), -float('inf')])
def test_nonfinite_pi_output_triggers_safety_hold(bad_step):
    ctrl = _makeController(currentValue=1.0, kp=1.0)
    ctrl._pendingMove = .001
    ctrl.pi.update = lambda *args: bad_step
    ctrl.update()
    assert ctrl.moves == [] and ctrl._pendingMove == 0.0
    assert ctrl.focusLockState() == 'holding'


@pytest.mark.parametrize('bad_value', [float('nan'), float('inf'), -float('inf')])
def test_nonfinite_actuator_commands_refused_before_hardware(bad_value):
    ctrl = _makeController(currentValue=1.0, kp=1.0)
    with pytest.raises(ValueError, match='Nonfinite focus-lock relative move'):
        FocusLockController.movePositioner(ctrl, bad_value)
    with pytest.raises(ValueError, match='Nonfinite focus-lock absolute move'):
        FocusLockController.setPositionerAbs(ctrl, bad_value)
