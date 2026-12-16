""" The Standa rotator never waits without a limit for its motor to stop.

Seen on a rig: start-up held for minutes inside libximc's
``command_wait_for_stop``, called from the position read in the manager's
constructor (a motor that kept reporting "moving"). """
import time
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.model.interfaces import standamotor
from imswitch.imcontrol.model.interfaces.standamotor import MockStandaMotor, StandaMotor


class _Log:
    def __init__(self):
        self.warnings = []

    def warning(self, message):
        self.warnings.append(message)


class _Ximc:
    """ Stands in for the vendor's pyximc module. """
    Result = SimpleNamespace(Ok=0)

    def __init__(self, movingFor=None, statusOk=True):
        self.statusCalls = 0
        self.blockingWaits = 0
        self._stopAt = None if movingFor is None else time.monotonic() + movingFor
        self._statusOk = statusOk
        self.lib = SimpleNamespace(get_status=self._get_status,
                                   get_position=lambda device, pos: 0,
                                   command_wait_for_stop=self._blocking)

    def status_t(self):
        return SimpleNamespace(MvCmdSts=0, MoveSts=0)

    def get_position_t(self):
        return SimpleNamespace(Position=200, uPosition=0)

    def _blocking(self, *_args):
        self.blockingWaits += 1

    def _get_status(self, _device, ref):
        self.statusCalls += 1
        moving = self._stopAt is None or time.monotonic() < self._stopAt
        ref._obj.MvCmdSts = 0x80 if moving else 0
        return 0 if self._statusOk else 1


@pytest.fixture
def motor(monkeypatch):
    def make(ximc):
        monkeypatch.setattr(standamotor, 'pyximc', ximc, raising=False)
        monkeypatch.setattr(standamotor, 'byref', lambda obj: SimpleNamespace(_obj=obj))
        m = StandaMotor.__new__(StandaMotor)
        m._StandaMotor__logger = _Log()
        m._device_id, m._steps_per_turn, m._microsteps_per_step = 1, 400, 256
        return m
    return make


def test_a_motor_that_never_stops_is_waited_for_only_as_long_as_the_limit(motor):
    ximc = _Ximc(movingFor=None)
    m = motor(ximc)
    started = time.monotonic()
    assert m.wait_for_stop(interval=5, timeout_s=0.15) is False
    assert 0.15 <= time.monotonic() - started < 2.0
    assert ximc.blockingWaits == 0                       # the unbounded vendor call is not used
    assert 'still moving' in m._StandaMotor__logger.warnings[-1]


def test_a_move_that_ends_is_waited_for(motor):
    m = motor(_Ximc(movingFor=0.05))
    assert m.wait_for_stop(interval=5, timeout_s=5) is True
    assert m._StandaMotor__logger.warnings == []


def test_an_unreadable_status_does_not_block(motor):
    m = motor(_Ximc(statusOk=False))
    started = time.monotonic()
    assert m.wait_for_stop(interval=5, timeout_s=5) is False
    assert time.monotonic() - started < 1.0


def test_reading_the_position_without_waiting_asks_for_no_status(motor):
    ximc = _Ximc(movingFor=None)
    m = motor(ximc)
    assert m.get_pos(wait=False) == pytest.approx(180.0)     # 200 of 400 steps
    assert ximc.statusCalls == 0 and ximc.blockingWaits == 0


def test_the_manager_reads_the_position_at_start_up_without_waiting():
    from imswitch.imcontrol.model.managers.rotators.StandaRotatorManager import (
        StandaRotatorManager)

    seen = []

    class Motor(MockStandaMotor):
        def get_pos(self, wait=True, timeout_s=None):
            seen.append(wait)
            return 12.5

    manager = SimpleNamespace(_motor=Motor(), _position=None)
    manager.get_pos = lambda wait=True: StandaRotatorManager.get_pos(manager, wait)
    StandaRotatorManager._lifecycleReinitialise(manager)       # reconnect
    assert seen == [False] and manager._position == 12.5

    import inspect
    constructor = inspect.getsource(StandaRotatorManager.__init__)
    assert 'self.get_pos(wait=False)' in constructor           # start-up
    assert 'self.get_pos()' not in constructor


def test_verified_read_refuses_timeout_or_unknown_motion(motor):
    moving = motor(_Ximc(movingFor=None))
    with pytest.raises(TimeoutError):
        moving.get_pos(timeout_s=0)
    assert moving.get_pos_if_idle() is None
    unreadable = motor(_Ximc(statusOk=False))
    assert unreadable.get_pos_if_idle() is None
    assert motor(_Ximc(movingFor=0)).get_pos_if_idle() == pytest.approx(180.0)


def test_continuous_stop_requires_confirmation_before_releasing_hold(motor):
    ximc = _Ximc(movingFor=None)
    ximc.lib.command_sstp = lambda _device: 0
    m = motor(ximc)
    m.STOP_TIMEOUT_S = 0
    with pytest.raises(TimeoutError):
        m.stop_cont_rot()
    assert ximc.blockingWaits == 0
    stopped = _Ximc(movingFor=0)
    stopped.lib.command_sstp = lambda _device: 0
    motor(stopped).stop_cont_rot()


def test_the_manager_with_simulate_always_never_loads_the_library(monkeypatch):
    from imswitch.imcontrol.model.devices import DeviceRuntimeMode
    from imswitch.imcontrol.model.managers.rotators.StandaRotatorManager import (
        StandaRotatorManager)

    def hardware(*args, **kwargs):
        raise AssertionError('the hardware must not be touched')
    monkeypatch.setattr(StandaRotatorManager, '_getMotorObj', hardware)
    info = SimpleNamespace(simulate='always', managerProperties={
        'motorListIndex': 0, 'ximcLibLocation': None, 'stepsPerTurn': 400,
        'microstepsPerStep': 256})

    manager = StandaRotatorManager(info, 'R')

    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
