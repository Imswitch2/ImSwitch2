"""No-hardware tests for PIStageManager runtime communication hardening."""
from types import SimpleNamespace

import pytest

import imswitch.imcontrol.model.managers.positioners.PIStageManager as pi_module
from imswitch.imcontrol.model.managers.positioners.PIStageManager import PIStageManager

pytestmark = pytest.mark.nohardware


class _TimeoutSignal:
    def __init__(self):
        self.callback = None

    def connect(self, callback):
        self.callback = callback


class _FakeTimer:
    def __init__(self):
        self.timeout = _TimeoutSignal()
        self.started = []
        self.stopped = False

    def start(self, interval=None):
        self.started.append(interval)

    def stop(self):
        self.stopped = True


class _FakeGCSDevice:
    created = []
    events = []

    def __init__(self, device):
        self.device = device
        self.label = f'D{len(self.created)}'
        self.created.append(self)
        self._timeout = 7000
        self.dcid = 42
        self.fail_qpos = False
        self.qpos_exception = None
        self.fail_qjbs = False
        self.position_mm = 0.001 if self.label == 'D0' else 0.002
        self.joystick_enabled = True

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, value):
        self.events.append(('timeout', self.label, value))
        self._timeout = value

    def OpenUSBDaisyChain(self, description):
        self.events.append(('open', self.label, description))

    def ConnectDaisyChainDevice(self, device_id, daisychainid):
        self.events.append(('connect', self.label, device_id, daisychainid))

    def qTMN(self):
        return {'1': 0.0}

    def qTMX(self):
        return {'1': 25.0}

    def qPOS(self, axis):
        if self.qpos_exception is not None:
            raise self.qpos_exception
        if self.fail_qpos:
            raise OSError(f'{self.label} qPOS timeout')
        return {1: self.position_mm}

    def GetInterfaceDescription(self):
        return self.label

    def qIDN(self):
        return 'fake PI'

    def VEL(self, axis, speed):
        self.events.append(('vel', self.label, speed))

    def MOV(self, axis, position):
        self.events.append(('mov', self.label, position))

    def qJON(self):
        return {1: self.joystick_enabled}

    def JON(self, axis, enabled):
        self.joystick_enabled = bool(enabled)
        self.events.append(('jon', self.label, bool(enabled)))

    def qJBS(self, joystick, button):
        if self.fail_qjbs:
            raise OSError(f'{self.label} qJBS timeout')
        return {1: {1: False}}

    def HasqONT(self):
        return True

    def qONT(self, axis):
        return {1: True}

    def HasIsMoving(self):
        return False

    def CloseDaisyChain(self):
        self.events.append(('close', self.label))


@pytest.fixture
def fake_pi(monkeypatch):
    _FakeGCSDevice.created = []
    _FakeGCSDevice.events = []
    monkeypatch.setattr(pi_module, 'GCSDevice', _FakeGCSDevice)
    monkeypatch.setattr(pi_module, 'QTimer', _FakeTimer)
    monkeypatch.setattr(
        PIStageManager,
        '_resolve_usb_description',
        lambda self, manager_properties: 'PI USB fake',
    )

    def startup(device):
        _FakeGCSDevice.events.append(('startup', device.label))

    monkeypatch.setattr(pi_module.gcs2pitools, 'startup', startup)
    return _FakeGCSDevice


def _info(runtime_timeout_ms=None, useMockOnFailure=False):
    props = {'device': 'C-663.11'}
    simulate = None
    if runtime_timeout_ms is not None:
        props['runtime_timeout_ms'] = runtime_timeout_ms
    if useMockOnFailure:
        # The mock is an explicit opt-in (device-failure policy); the tests
        # that pin a mock use it, the *_absent_* tests pin the default.
        simulate = 'onFailure'
    return SimpleNamespace(
        simulate=simulate,
        managerProperties=props,
        axes=['X', 'Y'],
        forPositioning=True,
        forScanning=False,
        resetOnClose=False,
        joystick=True,
        liveUpdate=True,
        hide=False,
        shortcutModifier=None,
    )


def test_runtime_timeout_defaults_to_500_and_is_applied_after_startup(fake_pi):
    manager = PIStageManager(_info(), 'PI')

    assert manager.runtimeTimeoutMs == 500
    assert manager.X.timeout == 500
    assert manager.Y.timeout == 500

    events = fake_pi.events
    last_startup = max(i for i, event in enumerate(events) if event[0] == 'startup')
    first_timeout = min(i for i, event in enumerate(events) if event[0] == 'timeout')
    assert last_startup < first_timeout


def test_runtime_timeout_is_configurable(fake_pi):
    manager = PIStageManager(_info(750), 'PI')

    assert manager.X.timeout == 750
    assert manager.Y.timeout == 750


def test_runtime_timeout_must_be_positive_integer(fake_pi):
    with pytest.raises(ValueError, match='runtime_timeout_ms'):
        PIStageManager(_info(0), 'PI')


def test_update_position_is_atomic_when_second_axis_fails(fake_pi):
    manager = PIStageManager(_info(), 'PI')
    manager._position['X'] = 10.0
    manager._position['Y'] = 20.0
    manager.X.position_mm = 0.123
    manager.Y.fail_qpos = True

    with pytest.raises(OSError, match='qPOS timeout'):
        manager.updatePosition()

    assert manager.position == {'X': 10.0, 'Y': 20.0}


def test_movement_status_communication_error_propagates(fake_pi):
    manager = PIStageManager(_info(), 'PI')
    manager.X.qONT = lambda axis: (_ for _ in ()).throw(OSError('qONT timeout'))

    with pytest.raises(OSError, match='qONT timeout'):
        manager.isMovementFinished('X')


def test_button_polling_communication_loss_falls_back_to_mock(fake_pi):
    manager = PIStageManager(_info(useMockOnFailure=True), 'PI')
    manager.buttonTimer.started.clear()
    manager.X.fail_qjbs = True

    manager._pollButtons()

    assert manager.isMock is True
    assert manager.buttonTimer.stopped is True
    assert manager._buttonPollFailureCount == 0


def test_runtime_communication_failure_switches_to_stateful_mock(fake_pi):
    from imswitch.imcontrol.model.devices import DeviceConnectionState, DeviceRuntimeMode

    manager = PIStageManager(_info(useMockOnFailure=True), 'PI')
    manager._position.update({'X': 10.0, 'Y': 20.0})
    manager.Y.fail_qpos = True

    with pytest.raises(OSError, match='qPOS timeout'):
        manager.updatePosition()

    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionState is DeviceConnectionState.ERROR
    assert manager.position == {'X': 10.0, 'Y': 20.0}
    assert manager.isAvailable is True

    # Moves on the fallback are refused (as main raised on every move after a
    # communication loss): a scan must not record positions the real stage
    # never reached.
    from imswitch.imcontrol.model.managers.positioners.PIStageManager import (
        PIStageUnavailableError,
    )
    with pytest.raises(PIStageUnavailableError, match='reconnected in Hardware status'):
        manager.move(5.0, 'X')
    assert manager.position['X'] == pytest.approx(10.0)


def test_pi_controller_error_does_not_trigger_mock_fallback(fake_pi):
    from imswitch.imcontrol.model.devices import DeviceRuntimeMode
    from imswitch.imcontrol.model.interfaces.pipython.pidevice import GCSError, gcserror

    manager = PIStageManager(_info(), 'PI')
    manager.X.qpos_exception = GCSError(gcserror.E_1008_PI_CONTROLLER_BUSY)

    with pytest.raises(GCSError):
        manager.updatePosition()

    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    assert manager.isMock is False


def test_pi_send_error_triggers_mock_fallback(fake_pi):
    from imswitch.imcontrol.model.devices import DeviceRuntimeMode
    from imswitch.imcontrol.model.interfaces.pipython.pidevice import GCSError, gcserror

    manager = PIStageManager(_info(useMockOnFailure=True), 'PI')
    manager.X.qpos_exception = GCSError(gcserror.E_2_SEND_ERROR)

    with pytest.raises(GCSError):
        manager.updatePosition()

    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.isMock is True


def test_startup_failure_keeps_configured_pi_as_mock(fake_pi, monkeypatch):
    from imswitch.imcontrol.model.devices import DeviceConnectionState, DeviceRuntimeMode

    def failing_startup(device):
        raise OSError('PI USB unavailable')

    monkeypatch.setattr(pi_module.gcs2pitools, 'startup', failing_startup)
    manager = PIStageManager(_info(useMockOnFailure=True), 'PI')

    assert manager.isAvailable is True
    assert manager.isMock is True
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionState is DeviceConnectionState.ERROR
    assert 'mock fallback' in manager.connectionStatusSummary.lower()

    manager.move(100.0, 'X')
    assert manager.position['X'] == pytest.approx(100.0)


def test_a_pi_stage_that_is_not_there_is_absent_and_refuses_moves_not_a_mock(fake_pi, monkeypatch):
    from imswitch.imcontrol.model.devices import DeviceConnectionState, DeviceRuntimeMode
    from imswitch.imcontrol.model.managers.positioners.PIStageManager import (
        PIStageUnavailableError,
    )

    def failing_startup(device):
        raise OSError('PI USB unavailable')

    monkeypatch.setattr(pi_module.gcs2pitools, 'startup', failing_startup)
    manager = PIStageManager(_info(), 'PI')

    assert manager.runtimeMode is DeviceRuntimeMode.REAL            # not a mock
    assert manager.connectionState is DeviceConnectionState.ERROR
    assert not manager.isUsable
    assert manager.connectionStatusSummary == 'PI stage not connected'
    with pytest.raises(PIStageUnavailableError, match='PI stage PI is not connected.*Hardware status'):
        manager.move(100.0, 'X')
    assert manager.position['X'] == pytest.approx(0.0)              # nothing "moved"
    assert _FakeGCSDevice.events.count(('mov', 'D0', 0.1)) == 0

    # The reconnect from Hardware status brings the real stage back, unmoved.
    monkeypatch.setattr(pi_module.gcs2pitools, 'startup', lambda device: None)
    result = manager.getDeviceLifecycle().reconnect()
    assert result.success is True and manager.isUsable
    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    assert not any(event[0] == 'mov' for event in _FakeGCSDevice.events)


def test_a_failed_pi_reconnect_stays_absent_and_says_so(fake_pi, monkeypatch):
    manager = PIStageManager(_info(), 'PI')
    monkeypatch.setattr(
        pi_module.gcs2pitools, 'startup',
        lambda device: (_ for _ in ()).throw(OSError('reconnect USB failure')))
    result = manager.getDeviceLifecycle().reconnect()
    assert result.success is False and 'stage not connected' in result.summary
    assert manager.runtimeMode.value == 'real' and not manager.isUsable


def test_lifecycle_reconnects_startup_mock_to_real(fake_pi, monkeypatch):
    from imswitch.imcontrol.model.devices import DeviceConnectionState, DeviceRuntimeMode

    calls = {'count': 0}

    def startup(device):
        calls['count'] += 1
        fake_pi.events.append(('startup', device.label))
        if calls['count'] == 1:
            raise OSError('initial USB failure')

    monkeypatch.setattr(pi_module.gcs2pitools, 'startup', startup)
    manager = PIStageManager(_info(), 'PI')
    assert manager.isMock is True

    lifecycle = manager.getDeviceLifecycle()
    result = lifecycle.reconnect()

    assert result.success is True
    assert lifecycle.hardware_id.category == 'positioner'
    assert lifecycle.hardware_id.key == 'positioner:PI'
    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    assert manager.connectionState is DeviceConnectionState.CONNECTED
    assert manager.isMock is False
    assert manager.X is not None
    assert manager.Y is not None


def test_real_to_real_reconnect_exposes_mock_before_reopening_usb(fake_pi):
    manager = PIStageManager(_info(), 'PI')
    old_x = manager.X
    fake_pi.events.clear()

    result = manager.getDeviceLifecycle().reconnect()

    assert result.success is True
    assert manager.isMock is False
    assert manager.X is not old_x

    old_close = fake_pi.events.index(('close', old_x.label))
    first_new_open = next(
        i for i, event in enumerate(fake_pi.events)
        if event[0] == 'open' and event[1] != old_x.label
    )
    assert old_close < first_new_open


def test_failed_reconnect_keeps_mock_at_last_known_position(fake_pi, monkeypatch):
    from imswitch.imcontrol.model.devices import DeviceConnectionState, DeviceRuntimeMode

    manager = PIStageManager(_info(useMockOnFailure=True), 'PI')
    manager._position.update({'X': 123.0, 'Y': 456.0})

    monkeypatch.setattr(
        pi_module.gcs2pitools,
        'startup',
        lambda device: (_ for _ in ()).throw(OSError('reconnect USB failure')),
    )

    result = manager.getDeviceLifecycle().reconnect()

    assert result.success is False
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionState is DeviceConnectionState.ERROR
    assert manager.position == {'X': 123.0, 'Y': 456.0}
    assert manager.isAvailable is True


def test_failed_reconnect_refuses_moves_until_a_real_backend_returns(fake_pi, monkeypatch):
    from imswitch.imcontrol.model.managers.positioners.PIStageManager import (
        PIStageUnavailableError,
    )

    manager = PIStageManager(_info(), 'PI')
    monkeypatch.setattr(
        pi_module.gcs2pitools, 'startup',
        lambda device: (_ for _ in ()).throw(OSError('reconnect USB failure')))
    assert manager.getDeviceLifecycle().reconnect().success is False
    with pytest.raises(PIStageUnavailableError, match='reconnect failed'):
        manager.setPosition(1.0, 'X')

    monkeypatch.setattr(pi_module.gcs2pitools, 'startup', lambda device: None)
    assert manager.getDeviceLifecycle().reconnect().success is True
    manager.setPosition(1000.0, 'X')                    # real backend again
    assert manager.position['X'] == pytest.approx(1000.0)


def test_moves_send_joystick_off_only_when_it_is_on(fake_pi):
    manager = PIStageManager(_info(), 'PI')
    manager.joystickStatus = False
    fake_pi.events.clear()
    manager.setPosition(1.0, 'X')
    assert not [e for e in fake_pi.events if e[0] == 'jon']
    manager.joystickStatus = True
    manager.setPosition(2.0, 'X')
    assert [e for e in fake_pi.events if e[0] == 'jon']


def test_set_position_takes_micrometres_like_move_and_position(fake_pi):
    """``setPosition`` took millimetres while ``move``, ``position`` and every
    caller (the ``setPositioner`` API, Tiling's click-to-move, the measurement
    adapter) use micrometres: a 12 mm target given as 12000 um was dropped as
    out of range, and 12 um would have driven the stage to 12 mm."""
    manager = PIStageManager(_info(), 'PI')
    manager.setPosition(12000.0, 'X')
    assert manager.position['X'] == pytest.approx(12000.0)
    manager.setPosition(12.0, 'X')
    assert manager.position['X'] == pytest.approx(12.0)


def test_simulate_always_is_a_configured_mock_that_never_opens_the_usb_device(fake_pi):
    from imswitch.imcontrol.model.devices import DeviceRuntimeMode
    info = _info()
    info.simulate = 'always'

    manager = PIStageManager(info, 'PI')

    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.isMock
    assert not any(event[0] == 'startup' for event in fake_pi.events)
    assert manager.getDeviceLifecycle() is None       # nothing to reconnect
    manager.setPosition(1.5, 'X')                      # a mock that moves
    assert manager.position['X'] == 1.5
