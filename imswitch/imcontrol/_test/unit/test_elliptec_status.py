from types import SimpleNamespace

import pytest

from imswitch.imcontrol.model.devices import (
    DeviceConnectionState,
    DeviceRuntimeMode,
)
from imswitch.imcontrol.model.interfaces import elliptecbus
from imswitch.imcontrol.model.managers.rotators.ElliptecRotatorManager import (
    ElliptecRotatorManager,
)


class _FakeStage:
    def __init__(self, position=12.5):
        self.position = float(position)
        self.closed = False

    def update_connected_addrs(self):
        pass

    def home(self, addr=None):
        self.position = 0.0

    def move_to(self, position, addr=None):
        self.position = float(position)

    def get_position(self, addr=None):
        return self.position

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _reset_shared_buses():
    elliptecbus._SharedElliptecBus._instances.clear()
    yield
    for bus in tuple(elliptecbus._SharedElliptecBus._instances.values()):
        for manager in bus.registered_managers():
            bus.release(manager, manager._addr)
    elliptecbus._SharedElliptecBus._instances.clear()


def _info(mock=False):
    return SimpleNamespace(
        simulate="onFailure" if mock else "off",
        managerProperties={
            "port": "COM20",
            "address": 0,
            "scale": "stage",
            "homeOnInit": False,
        }
    )


def test_elliptec_reports_connected_from_cached_startup_state(monkeypatch):
    monkeypatch.setattr(
        elliptecbus,
        "_open_elliptec_stage",
        lambda port, scale: _FakeStage(),
    )

    manager = ElliptecRotatorManager(_info(), "HWP")

    assert manager.connectionState is DeviceConnectionState.CONNECTED
    assert manager.runtimeMode is DeviceRuntimeMode.REAL


def test_elliptec_reports_mock_fallback_without_status_probe(monkeypatch):
    monkeypatch.setattr(
        elliptecbus,
        "_open_elliptec_stage",
        lambda port, scale: (_ for _ in ()).throw(OSError("COM20 unavailable")),
    )

    manager = ElliptecRotatorManager(_info(mock=True), "HWP")

    assert manager.connectionState is DeviceConnectionState.ERROR
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert "COM20 unavailable" in (manager.connectionStatusDetails or "")


def test_a_mock_port_is_a_configured_mock_not_a_failure(monkeypatch):
    """The shipped no-hardware setups name a MOCK_ port: a mock by configuration."""
    monkeypatch.setattr(
        elliptecbus,
        "_open_elliptec_stage",
        lambda port, scale: (_ for _ in ()).throw(OSError("no such port")),
    )
    info = _info()
    info.simulate = "always"            # a "MOCK_COM20" port, as upgraded

    manager = ElliptecRotatorManager(info, "HWP")

    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionState is DeviceConnectionState.NOT_APPLICABLE
    assert manager.isUsable
    manager.move_abs(12.0)                       # moves virtually, as configured
    assert manager.position == 12.0


def test_simulate_always_never_opens_the_port_and_shares_one_simulated_bus(monkeypatch):
    def hardware(port, scale):
        raise AssertionError(f'{port} must not be opened')
    monkeypatch.setattr(elliptecbus, "_open_elliptec_stage", hardware)

    def rotator(name, address):
        info = _info()
        info.simulate = "always"
        info.managerProperties["address"] = address
        return ElliptecRotatorManager(info, name)

    first, second = rotator("QWP", 0), rotator("HWP", 1)

    assert first._bus is second._bus                      # sharing as with MOCK_ ports
    assert first.runtimeMode is DeviceRuntimeMode.MOCK
    assert first.connectionState is DeviceConnectionState.NOT_APPLICABLE
    first.move_abs(30.0)
    assert first.position == 30.0 and second.position == 0.0
    assert first._bus.reconnect().succeeded(0) is False   # still no hardware
