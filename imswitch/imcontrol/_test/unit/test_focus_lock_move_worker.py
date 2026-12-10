"""The focus lock's Z commands run on one worker thread, not on the GUI
thread: a slow, blocked or failing actuator must not stall or break the
loop, and pause / unlock / scan start / close keep their guarantees.
Driven through the real controller update loop (no hardware, no Qt).
"""
import threading
import time

import pytest

from imswitch.imcontrol.controller.controllers.FocusLockController import (
    FocusLockController, _FocusMoveWorker,
)
from imswitch.imcontrol.model import focus_lock_quality as flq

from .focus_lock_sim import Rig, flc_module


@pytest.fixture(autouse=True)
def _state_file(tmp_path, monkeypatch):
    path = tmp_path / 'focus_lock_state.json'
    monkeypatch.setattr(flq, 'lock_state_path', lambda: path)
    return path


class Gate:
    """A positioner move that blocks until released."""

    def __init__(self, rig):
        self.rig = rig
        self.calls = []
        self.threads = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.blocking = False
        self.delayS = 0.0
        self._move = rig.move
        rig.ctrl.movePositioner = self

    def __call__(self, dz):
        self.calls.append(float(dz))
        self.threads.append(threading.current_thread())
        self.started.set()
        if self.blocking:
            assert self.release.wait(20), 'test never released the move'
        elif self.delayS:
            time.sleep(self.delayS)
        self._move(dz)

    def block(self):
        self.blocking = True
        self.started.clear()
        self.release.clear()

    def open(self):
        self.blocking = False
        self.release.set()


@pytest.fixture
def rig(monkeypatch):
    rig = Rig(monkeypatch)
    rig.lock()
    rig.moves.clear()
    rig.gate = Gate(rig)
    worker = rig.startMoveWorker()
    yield rig
    rig.gate.open()
    worker.close(5)


def _settled(rig, n=1, **kw):
    """Frames with the actuator given time to finish each command."""
    for _ in range(n):
        rig.frame(**kw)
        assert rig.ctrl._moveWorker.waitIdle(5)
    return rig.state()


def _warnings(rig, text):
    return [m for level, m in rig.ctrl._logger.records if level == 'warning' and text in m]


def _in_thread(fn, *args):
    box = {}
    thread = threading.Thread(target=lambda: box.setdefault('value', fn(*args)), daemon=True)
    thread.start()
    return thread, box


def _drive(rig, thread, n=300, **kw):
    for _ in range(n):
        rig.pump()
        if not thread.is_alive():
            break
        _settled(rig, **kw)
        thread.join(0.005)
    rig.pump()
    thread.join(5)
    assert not thread.is_alive()


# ------------------------------------------------------------------ the worker

def test_worker_runs_commands_in_order_on_one_thread_and_survives_errors():
    worker = _FocusMoveWorker()
    ran, threads, release = [], set(), threading.Event()

    def call(i):
        threads.add(threading.current_thread())
        if i == 0:
            assert release.wait(20)
        if i == 2:
            raise RuntimeError('VI_ERROR_TMO')
        ran.append(i)

    try:
        started = time.monotonic()
        for i in range(5):
            assert worker.submit(lambda i=i: call(i), i)
        assert time.monotonic() - started < 1.0, 'submit does not wait for the actuator'
        assert worker.busy() and not worker.waitIdle(0.05)
        release.set()
        assert worker.waitIdle(5)
        results, busy = worker.poll()
        assert not busy
        assert [tag for tag, _, _ in results] == [0, 1, 2, 3, 4]
        assert [type(e).__name__ for _, e, _ in results] == [
            'NoneType', 'NoneType', 'RuntimeError', 'NoneType', 'NoneType']
        assert ran == [0, 1, 3, 4]
        assert len(threads) == 1 and threading.current_thread() not in threads
        assert worker.isRunning()
    finally:
        release.set()
        assert worker.close(5)
    assert not worker.isRunning()


def test_worker_close_starts_nothing_more_and_is_bounded():
    worker = _FocusMoveWorker()
    ran, started, release = [], threading.Event(), threading.Event()

    def first():
        started.set()
        release.wait(20)
        ran.append('first')

    worker.submit(first, 'first')
    worker.submit(lambda: ran.append('second'), 'second')
    assert started.wait(5)
    before = time.monotonic()
    assert worker.close(0.1) is False, 'a command in flight cannot be cut'
    assert time.monotonic() - before < 2.0
    assert worker.submit(lambda: ran.append('late'), 'late') is False
    release.set()
    assert worker.close(5)
    assert ran == ['first'], 'nothing queued or submitted after close was sent'


# ---------------------------------------------------------------- control loop

def test_tick_returns_while_the_actuator_blocks_and_nothing_piles_up(rig):
    gate = rig.gate
    gate.block()
    rig.zFocus += 0.3
    started = time.monotonic()
    rig.frame()
    assert time.monotonic() - started < 2.0, 'the GUI tick does not wait for the move'
    assert gate.started.wait(5)
    assert gate.threads[-1] is not rig.main
    zBefore = rig.z
    rig.frames(5)                       # the actuator still has not answered
    assert len(gate.calls) == 1, 'no further correction while one is in flight'
    assert rig.z == zBefore and rig.state() == 'locked'
    assert FocusLockController.waitForFocusMoves(rig.ctrl, 0.05) is False
    gate.open()
    assert FocusLockController.waitForFocusMoves(rig.ctrl, 5) is True
    _settled(rig, 60)
    assert rig.state() == 'locked'
    assert rig.z == pytest.approx(rig.zFocus, abs=0.05), 'the loop still converges'
    assert len(set(gate.threads)) == 1, 'one long-lived thread, not one per move'
    assert rig.moves == gate.calls, 'every increment executed, in the order issued'


def test_estimate_finished_before_the_move_returned_is_not_corrected_on(rig):
    gate = rig.gate
    rig.zFocus += 0.3
    _settled(rig)                       # the worker stamps the move's return
    assert len(gate.calls) == 1
    # Estimates stamped earlier than that show the spot before the move.
    rig.clock.t -= 0.5
    rig.frames(3, dt=0.1)
    assert len(gate.calls) == 1 and rig.state() == 'locked'
    rig.clock.t += 0.5
    _settled(rig, 3)
    assert len(gate.calls) > 1


def test_failed_correction_is_one_warning_and_a_hold_and_the_worker_survives(rig):
    worker = rig.ctrl._moveWorker
    rig.zFocus += 0.3
    rig.moveError = RuntimeError('VI_ERROR_TMO: Timeout expired')
    _settled(rig)                       # the correction is sent and fails
    rig.frame()                         # the next tick learns about it
    assert rig.state() == 'holding'
    assert len(_warnings(rig, 'VI_ERROR_TMO')) == 1
    status = FocusLockController.getFocusLockStatus(rig.ctrl)
    assert status['heldFor'] == ['actuator']
    assert worker.isRunning()
    zHeld = rig.z
    rig.moveError = None
    states = [_settled(rig) for _ in range(80)]
    assert 'locked' in states and states[-1] == 'locked', 'resumes by itself'
    assert rig.z != zHeld
    assert rig.z == pytest.approx(rig.zFocus, abs=0.05)
    assert len(_warnings(rig, 'VI_ERROR_TMO')) == 1


def test_actuator_that_keeps_failing_ends_in_lost_with_the_setpoint_kept(rig):
    rig.zFocus += 0.3
    rig.moveError = RuntimeError('VI_ERROR_TMO')
    states = [_settled(rig) for _ in range(60)]
    assert states[-1] == 'lost'
    assert rig.moves == []
    assert rig.ctrl._lockEngine().setPoint is not None
    assert len(_warnings(rig, 'holding Z')) == flc_module._MAX_MOVE_FAILURES - 1
    assert len(_warnings(rig, 'Focus lock lost')) == 1
    assert rig.ctrl._moveWorker.isRunning()


def test_failed_correction_without_the_worker_does_not_raise(monkeypatch):
    rig = Rig(monkeypatch)              # no worker: moves run inline
    rig.lock()
    rig.zFocus += 0.3
    rig.moveError = RuntimeError('VI_ERROR_TMO')
    assert rig.frame() == 'holding'
    assert len(_warnings(rig, 'VI_ERROR_TMO')) == 1


# ------------------------------------------------- pause / unlock / scan / relock

def test_pause_returns_only_when_the_correction_in_flight_has_landed(rig):
    gate = rig.gate
    gate.block()
    rig.zFocus += 0.3
    rig.frame()
    assert gate.started.wait(5)
    thread, box = _in_thread(FocusLockController.pauseFocusLock, rig.ctrl)
    for _ in range(50):
        rig.pump()
        if rig.state() == 'paused':
            break
        thread.join(0.01)
    assert rig.state() == 'paused'
    thread.join(0.2)
    assert thread.is_alive(), 'pause waits for the Z command already sent'
    assert rig.moves == []
    gate.open()
    thread.join(5)
    assert not thread.is_alive() and box['value'] == 'paused'
    assert rig.moves == gate.calls and len(gate.calls) == 1
    zPaused = rig.z
    rig.zFocus += 0.5                    # the XY move the pause was for
    _settled(rig, 10)
    assert len(gate.calls) == 1 and rig.z == zPaused, 'nothing is sent while paused'


def test_pause_wait_is_bounded(rig, monkeypatch):
    gate = rig.gate
    gate.block()
    rig.zFocus += 0.3
    rig.frame()
    assert gate.started.wait(5)
    monkeypatch.setattr(FocusLockController.waitForFocusMoves, '__defaults__', (0.1,))
    started = time.monotonic()
    assert FocusLockController.pauseFocusLock(rig.ctrl) == 'paused'
    assert time.monotonic() - started < 3.0
    assert len(_warnings(rig, 'may still arrive')) == 1


@pytest.mark.parametrize('action', ['scan', 'unlock'])
def test_scan_start_and_unlock_wait_for_the_correction_in_flight(rig, action):
    gate = rig.gate
    gate.block()
    rig.zFocus += 0.3
    rig.frame()
    assert gate.started.wait(5)
    threading.Timer(0.2, gate.open).start()
    if action == 'scan':
        FocusLockController.scanUnlockFocus(rig.ctrl)
        assert rig.state() == 'suspended'
    else:
        FocusLockController.unlockFocus(rig.ctrl)
        assert rig.state() == 'unlocked'
    assert rig.moves == gate.calls and len(gate.calls) == 1, \
        'the axis is quiet when the call returns'
    assert not rig.ctrl._moveWorker.busy()
    rig.frames(5)
    assert len(gate.calls) == 1


def test_relock_steps_through_the_worker_and_resume_returns_after_the_last(rig):
    gate = rig.gate
    FocusLockController.pauseFocusLock(rig.ctrl)
    zStart = rig.z
    rig.zFocus += 0.8
    gate.calls.clear()
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 30.0)
    _drive(rig, thread)
    assert box['value'] == 'locked' and rig.state() == 'locked'
    assert not rig.ctrl._moveWorker.busy()
    limits = rig.ctrl._lockEngine().limits
    assert len(gate.calls) >= 2 and all(abs(m) <= limits.maxStepUm + 1e-9 for m in gate.calls)
    assert rig.z - zStart == pytest.approx(0.8, abs=0.1)
    assert all(t is not rig.main for t in gate.threads)


def test_failed_relock_restores_z_before_resume_returns(rig):
    gate = rig.gate
    FocusLockController.pauseFocusLock(rig.ctrl)
    zGood = rig.z
    rig.zFocus += 5.0                    # beyond the excursion budget
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 30.0)
    gate.delayS = 0.2                    # a slow actuator
    for _ in range(400):
        rig.pump()
        rig.frame()
        if rig.state() == 'lost':
            break                        # the move back was only just sent
        assert rig.ctrl._moveWorker.waitIdle(5)
    else:
        pytest.fail('relock never failed')
    assert rig.ctrl._moveWorker.busy() and rig.z != pytest.approx(zGood)
    thread.join(5)
    assert not thread.is_alive() and box['value'] == 'failed'
    # resumeFocusLock itself waited for the move back, so a tile taken when
    # it returns is at the last good Z.
    assert rig.z == pytest.approx(zGood)
    assert gate.calls and not rig.ctrl._moveWorker.busy()


def test_relock_move_failure_ends_the_relock_and_reports(rig):
    FocusLockController.pauseFocusLock(rig.ctrl)
    rig.zFocus += 0.8
    rig.moveError = RuntimeError('serial timeout')
    zBefore = rig.z
    thread, box = _in_thread(FocusLockController.resumeFocusLock, rig.ctrl, 0.0, 10.0)
    _drive(rig, thread)
    assert box['value'] == 'failed' and rig.state() == 'lost'
    assert rig.z == zBefore
    assert 'serial timeout' in FocusLockController.getFocusLockResumeReason(rig.ctrl)
    assert rig.ctrl._moveWorker.isRunning()


# ------------------------------------------------------------------------ close

def test_close_with_a_move_in_flight_is_bounded_and_sends_nothing_after(rig, monkeypatch):
    gate = rig.gate
    gate.block()
    rig.zFocus += 0.3
    rig.frame()
    assert gate.started.wait(5)
    monkeypatch.setattr(flc_module, '_CLOSE_WAIT_TIMEOUT_MS', 100)
    started = time.monotonic()
    FocusLockController._shutdown(rig.ctrl)
    assert time.monotonic() - started < 3.0
    assert FocusLockController.shutdownComplete(rig.ctrl) is False
    assert len(_warnings(rig, 'still in flight')) == 1
    rig.ctrl.locked = True
    FocusLockController._submitMove(rig.ctrl, 0.1, 'correction')
    rig.frames(3)
    gate.open()
    rig.ctrl._moveWorker._thread.join(5)
    assert FocusLockController.shutdownComplete(rig.ctrl) is True
    assert len(gate.calls) == 1, 'no move is issued after close'
