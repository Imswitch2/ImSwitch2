"""RS232Manager honours the entry's ``simulate`` setting."""
import pytest

pytest.importorskip('pyvisa')  # RS232Driver imports pyvisa at module level

from imswitch.imcontrol.model.devices.status import (  # noqa: E402
    DeviceConnectionState, DeviceNotConnectedError, DeviceRuntimeMode,
)
from imswitch.imcontrol.model.interfaces import RS232Driver  # noqa: E402
from imswitch.imcontrol.model.SetupInfo import RS232Info  # noqa: E402
from imswitch.imcontrol.model.managers.rs232.RS232Manager import RS232Manager  # noqa: E402

PROPS = {'port': 'COM10', 'baudrate': 9600}


class _Driver:
    opened = 0

    def __init__(self, port):
        self.port = port

    def initialize(self):
        type(self).opened += 1

    def query(self, command):
        return 'ok'

    def close(self):
        pass


class _Broken(_Driver):
    def initialize(self):
        type(self).opened += 1
        raise OSError('no such port')


def _manager(monkeypatch, driver, **info):
    driver.opened = 0
    monkeypatch.setattr(RS232Driver, 'generateDriverClass', lambda _s: driver)
    entry = RS232Info(managerName='RS232Manager', managerProperties=dict(PROPS), **info)
    return RS232Manager(entry, 'dev'), driver


def test_default_is_on_failure_a_mock_when_the_port_fails(monkeypatch):
    manager, _ = _manager(monkeypatch, _Broken)
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionState is DeviceConnectionState.ERROR


def test_a_format_1_entry_is_upgraded_to_on_failure(monkeypatch):
    entry = RS232Info(managerName='RS232Manager', managerProperties=dict(PROPS))
    assert entry.simulate == 'onFailure'


def test_on_failure_uses_the_real_port_when_it_opens(monkeypatch):
    manager, _ = _manager(monkeypatch, _Driver, simulate='onFailure')
    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    assert manager.query('x') == 'ok'


def test_always_is_the_mock_and_never_opens_the_port(monkeypatch):
    manager, driver = _manager(monkeypatch, _Driver, simulate='always')
    assert driver.opened == 0
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.query('x') is None
    assert manager.reconnectTransport() is False
    assert driver.opened == 0


def test_off_leaves_the_port_not_connected_and_refuses_use(monkeypatch):
    manager, _ = _manager(monkeypatch, _Broken, simulate='off')
    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    assert manager.connectionState is DeviceConnectionState.ERROR
    with pytest.raises(DeviceNotConnectedError):
        manager.query('x')
    manager.setTimeout(100)          # no resource: must not raise
    manager.finalize()


def test_off_reconnects_when_the_port_comes_back(monkeypatch):
    manager, driver = _manager(monkeypatch, _Broken, simulate='off')
    monkeypatch.setattr(RS232Driver, 'generateDriverClass', lambda _s: _Driver)
    assert manager.reconnectTransport() is True
    assert manager.query('x') == 'ok'
