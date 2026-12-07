"""Cache-only Focus Lock actuator monitoring and guarded reference reset."""
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.controller.controllers.FocusLockController import (
    FocusLockController, STATE_UNLOCKED, STATE_LOCKED, STATE_REACQUIRING,
    STATE_HOLDING, STATE_LOST, STATE_PAUSED, STATE_RELOCKING,
    STATE_SUSPENDED, STATE_REACQUIRE_FAILED,
)
from imswitch.imcontrol.model.resources import get_resource_registry, positioner_key


class Manager:
    axes = ['Z']
    isAvailable = True
    isUsable = True
    defaultReferenceVoltage = 5.0
    defaultReferencePosition = 10.0

    def __init__(self):
        self.cached = 12.0
        self.resets = []

    @property
    def position(self):
        raise AssertionError('No hardware read allowed')

    def get_abs(self, axis):
        raise AssertionError('No hardware read allowed')

    def getTrackedPosition(self):
        return {'Z': self.cached}

    def reference(self, axis=None):
        self.resets.append(axis)
        self.cached = self.defaultReferencePosition


@pytest.fixture
def harness():
    # Bind the actual methods without initializing the GUI/camera worker.
    positions, states, errors = [], [], []
    manager = Manager()
    controller = SimpleNamespace(
        _shutdownComplete=False, _actuatorScanDepth=0,
        _focusCalibrationActive=False,
        _FocusLockController__focusCalibThread=SimpleNamespace(isRunning=lambda: False),
        _commChannel=SimpleNamespace(_tilingActive=False),
        _master=SimpleNamespace(positionersManager={'FL': manager}),
        positioner='FL', _focusAxisName=lambda: 'Z',
        focusLockState=lambda: STATE_UNLOCKED,
        _widget=SimpleNamespace(
            setActuatorPosition=lambda *args: positions.append(args),
            setActuatorResetState=lambda *args: states.append(args),
            showActuatorResetError=errors.append,
        ),
        _logger=SimpleNamespace(error=lambda *a, **k: None),
    )
    for name in ('_actuatorScanStarting', '_actuatorScanEnded', '_actuatorScanActive',
                 '_actuatorResetTarget', '_actuatorResetBlockReason',
                 '_refreshActuatorPosition', '_resetActuatorPosition'):
        setattr(controller, name, getattr(FocusLockController, name).__get__(controller))
    return controller, manager, positions, states, errors


def test_cache_refresh_and_reset_without_camera(harness):
    c, m, positions, states, _ = harness
    c._refreshActuatorPosition()
    assert positions[-1] == ('FL', 'Z', 12.0)
    assert states[-1] == (10.0, None)
    c._resetActuatorPosition()
    assert m.resets == ['Z']
    assert positions[-1] == ('FL', 'Z', 10.0)


def test_nested_scan_suspends_monitor_and_reset(harness):
    c, m, positions, states, _ = harness
    c._refreshActuatorPosition()
    c._actuatorScanStarting()
    c._actuatorScanStarting()
    m.cached = 8.0
    c._resetActuatorPosition()
    c._actuatorScanEnded()
    assert positions[-1][-1] == 12.0
    assert states[-1][1] is not None
    assert not m.resets
    c._actuatorScanEnded()
    assert positions[-1][-1] == 8.0
    assert states[-1][1] is None


@pytest.mark.parametrize('state', [STATE_LOCKED, STATE_REACQUIRING, STATE_HOLDING,
                                       STATE_LOST, STATE_PAUSED, STATE_RELOCKING,
                                       STATE_SUSPENDED, STATE_REACQUIRE_FAILED])
def test_lock_blocks_reset(harness, state):
    c, m, _, states, _ = harness
    c.focusLockState = lambda: state
    c._resetActuatorPosition()
    assert not m.resets
    assert states[-1][1] is not None


@pytest.mark.parametrize('block', ['calibration', 'tiling', 'unavailable', 'no_voltage', 'multi_axis'])
def test_other_reset_guards(harness, block):
    c, m, _, states, _ = harness
    if block == 'calibration':
        c._focusCalibrationActive = True
    elif block == 'tiling':
        c._commChannel._tilingActive = True
    elif block == 'unavailable':
        m.isUsable = False
    elif block == 'no_voltage':
        m.defaultReferenceVoltage = None
    else:
        m.axes = ['X', 'Z']
    c._resetActuatorPosition()
    assert not m.resets
    assert states[-1][1] is not None


def test_switch_uses_current_manager_and_invalid_cache(harness):
    c, m, positions, _, _ = harness
    other = Manager()
    other.cached = float('nan')
    c._master.positionersManager['other'] = other
    c.positioner = 'other'
    c._refreshActuatorPosition()
    assert positions[-1] == ('other', 'Z', None)
    c._resetActuatorPosition()
    assert not m.resets and other.resets == ['Z']


def test_reset_failure_is_reported(harness):
    c, m, positions, _, errors = harness
    def fail(axis=None):
        raise RuntimeError('DAQ rejected reference')
    m.reference = fail
    c._resetActuatorPosition()
    assert errors == ['DAQ rejected reference']
    assert positions[-1][-1] == 12.0


def test_reserved_actuator_refuses_reset(harness):
    c, m, _, _, errors = harness
    registry = get_resource_registry()
    reservation = registry.reserve([positioner_key('FL')], 'test owner')
    try:
        c._resetActuatorPosition()
        assert not m.resets
        assert errors
    finally:
        registry.release(reservation.token)
