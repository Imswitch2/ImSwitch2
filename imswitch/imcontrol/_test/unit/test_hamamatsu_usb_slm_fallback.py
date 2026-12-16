"""USB SLM connection fallback, upload errors and explicit reconnect."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
import threading

import numpy as np
import pytest

from imswitch.imcontrol.model.devices.status import (
    DeviceConnectionState, DeviceFailureKind, DeviceNotConnectedError, DeviceRuntimeMode,
)
from imswitch.imcontrol.model.managers.slms import HamamatsuSLMusbManager as usb_module
from imswitch.imcontrol.model.setup_migration import upgradeDeviceEntry


def _slm_info(serial_number, managerProperties):
    """An SLM entry as the setup loader hands it on: format 1 keys
    (useMockOnFailure, mockermode) upgraded to ``simulate``."""
    entry, _ = upgradeDeviceEntry({"managerName": "HamamatsuSLMusbManager",
                                   "managerProperties": managerProperties})
    return SimpleNamespace(serial_number=serial_number, managerProperties=entry["managerProperties"],
                           simulate=entry.get("simulate"), width=2, height=2, pixelSize=9.2)


class _Fn:
    def __init__(self, fn):
        self.fn = fn
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self.fn(*args)


class FakeUsbDll:
    def __init__(self, *, serials=(), fail_write=False, fail_slot=False):
        self.serials = tuple(serials)
        self.fail_write = fail_write
        self.fail_slot = fail_slot
        self.opens = 0
        self.closes = []
        self.writes = 0
        self.slots = 0
        self.Open_Dev = _Fn(self._open)
        self.Close_Dev = _Fn(self._close)
        self.Check_HeadSerial = _Fn(self._serial)
        self.Write_FMemArray = _Fn(self._write)
        self.Change_DispSlot = _Fn(self._slot)
        self.Write_FMemBMPPath = _Fn(lambda *_: 1)

    def _open(self, ids, maximum):
        self.opens += 1
        for index in range(min(len(self.serials), maximum)):
            ids[index] = index + 1
        return len(self.serials)

    def _close(self, ids, count):
        self.closes.append(tuple(int(ids[index]) for index in range(count)))
        return 1

    def _serial(self, device_id, buffer, size):
        serial = self.serials[int(device_id) - 1].encode()
        buffer.value = serial[:size-1]
        return 1

    def _write(self, *_):
        self.writes += 1
        return 0 if self.fail_write else 1

    def _slot(self, *_):
        self.slots += 1
        return 0 if self.fail_slot else 1


def make_manager(monkeypatch, fake_dll, **properties):
    monkeypatch.setattr(usb_module.ctypes, "CDLL", lambda _: fake_dll)
    props = {"dll": "fake.dll", **properties}
    info = _slm_info("SERIAL", props)
    return usb_module.HamamatsuSLMusbManager(info, "USB A")


@pytest.mark.parametrize("override", [False, True])
def test_dll_path_is_independent_of_launch_directory(monkeypatch, tmp_path, override):
    # Import a fresh module from a different launch directory. This exercises
    # the real import-time default without changing the already loaded module
    # or its cached path (and also works with a load-time default).
    module_path = Path(usb_module.__file__).resolve()
    launch_dir = tmp_path / "launch"
    launch_dir.mkdir()
    monkeypatch.chdir(launch_dir)
    spec = spec_from_file_location(usb_module.__name__ + "_path_test", module_path)
    fresh_module = module_from_spec(spec)
    spec.loader.exec_module(fresh_module)

    base_dir = tmp_path / "vendor" if override else module_path.parents[2] / "interfaces"
    properties = {"dll": "vendor/driver.dll"}
    if override:
        properties["dll_base_directory"] = str(base_dir)
    dll = FakeUsbDll(serials=("SERIAL",))
    loaded = []

    def load(path):
        loaded.append(Path(path))
        return dll

    monkeypatch.setattr(fresh_module.ctypes, "CDLL", load)
    info = _slm_info("SERIAL", properties)
    manager = fresh_module.HamamatsuSLMusbManager(info, "USB A")
    assert loaded == [base_dir / "vendor" / "driver.dll"]
    assert manager.connect_to_device()[0]
    manager.finalize()


def test_no_usb_device_enters_mock_and_uploads_do_not_retry(monkeypatch):
    dll = FakeUsbDll()
    manager = make_manager(monkeypatch, dll, useMockOnFailure=True)
    connected, _ = manager.connect_to_device()
    assert connected and manager.mockermode and not manager.connected
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionFailureKind is DeviceFailureKind.DEVICE_NOT_FOUND
    assert "mock fallback" in manager.connectionStatusSummary
    for _ in range(4):
        manager.upload_pattern(np.zeros((2, 2), dtype=np.uint8))
    assert dll.opens == 1 and dll.writes == 0
    assert manager.connect_to_device()[0] is True  # SLMCore may reconnect at startup
    assert dll.opens == 1


def test_no_fallback_preserves_disconnected_error(monkeypatch):
    dll = FakeUsbDll()
    manager = make_manager(monkeypatch, dll)  # real hardware required by default
    assert manager.connect_to_device()[0] is False
    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    with pytest.raises(RuntimeError):
        manager.upload_pattern(np.zeros((2, 2), dtype=np.uint8))
    dll.serials = ("SERIAL",)
    assert manager.reconnect_to_device()[0] is True
    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    assert manager.connectionState is DeviceConnectionState.CONNECTED


def test_mock_config_needs_no_serial_or_dll(monkeypatch):
    monkeypatch.setattr(usb_module.ctypes, "CDLL", lambda _: pytest.fail("Should not load DLL"))
    info = _slm_info(None, {"mockermode": True})
    manager = usb_module.HamamatsuSLMusbManager(info, "USB A")
    assert manager.connect_to_device()[0]
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert not manager.getDeviceLifecycle().capabilities.reconnect


def test_serial_mismatch_falls_back_and_closes_open_devices(monkeypatch):
    dll = FakeUsbDll(serials=("OTHER",))
    manager = make_manager(monkeypatch, dll, useMockOnFailure=True)
    assert manager.connect_to_device()[0]
    assert manager.mockermode
    assert dll.closes == [(1,)]


def test_reconnect_from_mock_is_explicit(monkeypatch):
    dll = FakeUsbDll()
    manager = make_manager(monkeypatch, dll, useMockOnFailure=True)
    manager.connect_to_device()
    lifecycle = manager.getDeviceLifecycle()
    assert lifecycle.capabilities.reconnect
    assert lifecycle.reconnect().success is False
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    dll.serials = ("SERIAL",)
    result = lifecycle.reconnect()
    assert result.success and manager.connected
    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    manager.upload_pattern(np.zeros((2, 2), dtype=np.uint8))
    assert dll.writes == 1 and dll.slots == 1


@pytest.mark.parametrize('failure', ['write', 'slot'])
def test_real_upload_failure_is_reported_once_before_mock_fallback(monkeypatch, failure):
    dll = FakeUsbDll(serials=("SERIAL",), fail_write=(failure == 'write'),
                     fail_slot=(failure == 'slot'))
    manager = make_manager(monkeypatch, dll, useMockOnFailure=True)
    assert manager.connect_to_device()[0] and manager.connected
    with pytest.raises(RuntimeError, match="USB SLM upload failed"):
        manager.upload_pattern(np.zeros((2, 2), dtype=np.uint8))
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    assert manager.connectionFailureKind is DeviceFailureKind.CONNECTION_ERROR
    assert dll.closes == [(1,)]
    old_writes = dll.writes
    manager.upload_pattern(np.zeros((2, 2), dtype=np.uint8))
    assert dll.writes == old_writes


def test_missing_dll_fallback_can_reconnect_when_dll_appears(monkeypatch):
    dll = FakeUsbDll(serials=("SERIAL",))
    available = [False]
    def load(_):
        if not available[0]:
            raise OSError("DLL missing")
        return dll
    monkeypatch.setattr(usb_module.ctypes, "CDLL", load)
    info = _slm_info("SERIAL", {"dll": "fake.dll", "useMockOnFailure": True})
    manager = usb_module.HamamatsuSLMusbManager(info, "USB A")
    assert manager.runtimeMode is DeviceRuntimeMode.MOCK
    available[0] = True
    assert manager.getDeviceLifecycle().reconnect().success
    assert manager.runtimeMode is DeviceRuntimeMode.REAL


def test_hardware_status_lifecycle_binds_the_physical_device(monkeypatch):
    manager = make_manager(monkeypatch, FakeUsbDll())
    lifecycle = manager.getDeviceLifecycle()
    lifecycle.bindHardwareId("physical-usb-slm")
    assert lifecycle.hardware_id == "physical-usb-slm"
    assert lifecycle is manager.getDeviceLifecycle()


@pytest.mark.parametrize('failure', ['write', 'slot', 'exception', 'close_exception'])
def test_real_upload_failure_without_fallback_does_not_fake_success(monkeypatch, failure):
    dll = FakeUsbDll(serials=("SERIAL",), fail_write=failure in ('write', 'close_exception'),
                     fail_slot=failure == 'slot')
    def fail(*_args):
        raise OSError('USB disconnected')
    if failure == 'exception':
        dll.Write_FMemArray = _Fn(fail)
    if failure == 'close_exception':
        dll.Close_Dev = _Fn(fail)
    manager = make_manager(monkeypatch, dll)
    assert manager.connect_to_device()[0]
    with pytest.raises(RuntimeError, match="USB SLM upload failed"):
        manager.upload_pattern(np.zeros((2, 2), dtype=np.uint8))
    assert manager.runtimeMode is DeviceRuntimeMode.REAL
    assert manager.connectionState is DeviceConnectionState.ERROR
    assert not manager.connected

    assert manager.bID is None and manager.currently_displayed is None
    assert manager.connectionFailureKind is DeviceFailureKind.CONNECTION_ERROR
    old_writes = dll.writes
    with pytest.raises(DeviceNotConnectedError, match="USB A: upload refused"):
        manager.upload_pattern(np.zeros((2, 2), dtype=np.uint8))
    assert dll.writes == old_writes


def test_hardware_status_reconnect_and_fault_notifications(monkeypatch):
    from imswitch.imcontrol.model.devices import (
        DeviceLifecycleService, DeviceSupervisor, HardwareDeviceId,
        DeviceLifecycleBlockedError,
    )
    from imswitch.imcontrol.model.devices.acquisition_gate import get_acquisition_gate
    from imswitch.imcontrol.model.managers.MultiManager import MultiManager

    class Group(MultiManager):
        def __init__(self, entries):
            self._subManagers = entries

    dll = FakeUsbDll()
    manager = make_manager(monkeypatch, dll)
    mock = make_manager(monkeypatch, dll, mockermode=True)
    master = SimpleNamespace(slmsManager=Group({'real': manager, 'mock': mock}))
    supervisor = DeviceSupervisor(master)
    service = DeviceLifecycleService(master, supervisor)
    hardware_id = HardwareDeviceId('slm', 'slm:real')
    assert service.getReconnectableHardwareIds() == (hardware_id,)
    assert service.getHandle(hardware_id).lifecycle is manager.getDeviceLifecycle()
    notices = []
    service.addStatusListener(notices.append)
    assert not service.reconnect(hardware_id).success
    assert notices == [hardware_id]

    dll.serials = ('SERIAL',)
    manager.setReconnectAllowed(False)
    with pytest.raises(DeviceLifecycleBlockedError, match='calibration'):
        service.reconnect(hardware_id)
    manager.setReconnectAllowed(True)
    gate = get_acquisition_gate()
    ticket = gate.admit('active test acquisition')
    try:
        with pytest.raises(DeviceLifecycleBlockedError, match='acquisition'):
            service.reconnect(hardware_id)
    finally:
        gate.release(ticket)
    assert not manager.connected and dll.opens == 1
    assert service.reconnect(hardware_id).success
    assert manager.connected and dll.writes == 0
    assert notices[-1] == hardware_id
    old_count = len(notices)
    # A successful reconnect of a connected device still changes the session:
    # its previous displayed frame is no longer verified.
    assert service.reconnect(hardware_id).success
    assert len(notices) == old_count + 1 and dll.writes == 0
    dll.fail_slot = True
    with pytest.raises(RuntimeError, match='Change_DispSlot'):
        manager.upload_pattern(np.zeros((2, 2), dtype=np.uint8))
    status = next(s for s in supervisor.getHardwareStatuses() if s.hardware_id == hardware_id)
    assert status.connection is DeviceConnectionState.ERROR
    assert notices[-1] == hardware_id and not manager.connected
    manager.finalize()


def test_reconnect_cannot_interleave_with_upload(monkeypatch):
    dll = FakeUsbDll(serials=('SERIAL',))
    entered, finish, reconnect_started = (threading.Event() for _ in range(3))
    operations = []
    errors = []
    def write(*_args):
        operations.append('write started')
        entered.set()
        assert finish.wait(5)
        operations.append('write finished')
        return 1
    def close(*_args):
        operations.append('close')
        return 1
    dll.Write_FMemArray = _Fn(write)
    dll.Close_Dev = _Fn(close)
    manager = make_manager(monkeypatch, dll)
    assert manager.connect_to_device()[0]

    def run(fn):
        try:
            fn()
        except BaseException as error:
            errors.append(error)

    def reconnect():
        reconnect_started.set()
        assert manager.getDeviceLifecycle().reconnect().success

    uploader = threading.Thread(target=lambda: run(lambda: manager.upload_pattern(
        np.zeros((2, 2), dtype=np.uint8))))
    recovery = threading.Thread(target=lambda: run(reconnect))
    uploader.start()
    try:
        assert entered.wait(5)
        recovery.start()
        assert reconnect_started.wait(5)
        assert operations == ['write started']
    finally:
        finish.set()
        uploader.join(5)
        if recovery.ident is not None:
            recovery.join(5)
    assert not uploader.is_alive() and not recovery.is_alive()
    assert not errors
    assert operations == ['write started', 'write finished', 'close']
    assert manager.connected and manager.currently_displayed is None


def test_failed_reconnect_does_not_close_another_slm_handle(monkeypatch):
    dll = FakeUsbDll(serials=('SERIAL', 'OTHER'))
    primary = make_manager(monkeypatch, dll)
    assert primary.connect_to_device()[0]
    info = _slm_info('MISSING', {'dll': 'fake.dll'})
    other = usb_module.HamamatsuSLMusbManager(info, 'USB B')
    try:
        assert not other.getDeviceLifecycle().reconnect().success
        assert dll.closes == [(2,)]
        assert primary.connected and primary.bID == 1
        primary.upload_pattern(np.zeros((2, 2), dtype=np.uint8))
        assert dll.writes == 1
    finally:
        primary.finalize()
        other.finalize()


def test_failed_close_during_reconnect_retires_handle_and_allows_retry(monkeypatch):
    dll = FakeUsbDll(serials=('SERIAL',))
    manager = make_manager(monkeypatch, dll)
    assert manager.connect_to_device()[0]
    dll.Close_Dev.fn = lambda *_: 0
    assert not manager.getDeviceLifecycle().reconnect().success
    assert not manager.connected and manager.bID is None
    assert manager.connectionState is DeviceConnectionState.ERROR
    assert manager.getDeviceLifecycle().reconnect().success
    assert manager.connected and dll.writes == 0
    dll.Close_Dev.fn = dll._close
    manager.finalize()
