"""Hardware-free checks of the SLMCore device adapter's live USB state."""
import ast
import builtins
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def provider_factory():
    # Exercise the actual adapter method without importing the Qt controller.
    path = Path(__file__).parents[2] / "controller/controllers/SLMsController.py"
    parsed = ast.parse(path.read_text())
    cls = next(n for n in parsed.body if isinstance(n, ast.ClassDef)
               and n.name == "SLMsController")
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                  and n.name == "_create_device_provider")
    def isolated_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'slmcore.host':
            return SimpleNamespace(SLMDeviceProvider=SimpleNamespace)
        return builtins.__import__(name, globals, locals, fromlist, level)

    namespace = {"Any": object, "SLMDeviceProvider": SimpleNamespace,
                 "__builtins__": {**vars(builtins), "__import__": isolated_import}}
    module = ast.Module(body=[method], type_ignores=[])
    exec(compile(module, str(path), "exec"), namespace)

    def create(manager):
        def exec_on(key, callback):
            assert key == "slm"
            return callback(manager)
        controller = SimpleNamespace(_master=SimpleNamespace(
            slmsManager=SimpleNamespace(execOn=exec_on),
        ))
        return namespace[method.name](controller, "slm", manager)

    return create


class UsbManager:
    requires_device_connection = True

    def __init__(self, *, configured_mock=False, fallback=True):
        self.configured_mock = configured_mock
        self.mockermode = configured_mock
        self.fallback = fallback
        self.connected = False
        self.hardware_present = False
        self.connect_calls = self.reconnect_calls = 0
        self.connectionStatusSummary = "USB SLM not connected"

    def connect_to_device(self):
        self.connect_calls += 1
        if self.mockermode:
            return True, "Mock mode"
        self.connected = self.hardware_present
        if self.connected:
            return True, "SERIAL"
        self.mockermode = self.fallback
        return self.fallback, "Mock fallback" if self.fallback else None

    def reconnect_to_device(self):
        self.reconnect_calls += 1
        if self.configured_mock:
            return False, "Explicit mock mode is configured"
        self.mockermode = False
        _, detail = self.connect_to_device()
        return self.connected, detail

    def close_device(self):
        self.connected = False
        return True, "closed"

    def upload_pattern(self, frame):
        pass


def test_usb_fallback_reports_disconnected_and_can_retry(provider_factory):
    manager = UsbManager()
    provider = provider_factory(manager)
    assert provider.requires_explicit_connection
    assert not provider.can_upload_frame()
    assert provider.connect() == (False, "Mock fallback")
    assert manager.mockermode and not provider.can_upload_frame()
    manager.hardware_present = True
    assert provider.connect() == (True, "SERIAL")
    assert manager.reconnect_calls == 1
    assert provider.can_upload_frame()
    assert provider.disconnect()[0]
    assert not provider.can_upload_frame()
    # Ordinary disconnected USB uses connect, not forced reconnect.
    assert provider.connect() == (True, "SERIAL")
    assert manager.reconnect_calls == 1
    # An upload failure may put the manager back into mock asynchronously.
    manager.connected = False
    manager.mockermode = True
    assert not provider.can_upload_frame()


def test_explicit_mock_never_reports_connected(provider_factory):
    manager = UsbManager(configured_mock=True)
    manager.hardware_present = True
    provider = provider_factory(manager)
    assert provider.connect() == (False, "Explicit mock mode is configured")
    assert manager.connect_calls == 0
    assert not provider.can_upload_frame()


def test_usb_connection_failure_without_mock(provider_factory):
    manager = UsbManager(fallback=False)
    provider = provider_factory(manager)
    assert provider.connect() == (False, "USB SLM not connected")
    assert not manager.mockermode and not provider.can_upload_frame()


@pytest.mark.parametrize("mock", [False, True])
def test_dvi_needs_no_connection_but_mock_skips_upload(provider_factory, mock):
    manager = SimpleNamespace(requires_device_connection=False, mockermode=mock)
    provider = provider_factory(manager)
    assert not provider.requires_explicit_connection
    assert provider.connect is None and provider.disconnect is None
    assert provider.can_upload_frame() is not mock


def test_dvi_missing_display_is_not_uploadable(provider_factory):
    manager = SimpleNamespace(requires_device_connection=False, mockermode=False, _windowShown=False)
    assert not provider_factory(manager).can_upload_frame()


def test_usb_provider_suppresses_upload_availability_during_recovery(provider_factory):
    manager = UsbManager()
    manager.hardware_present = True
    provider = provider_factory(manager)
    assert provider.connect()[0]
    manager.connection_transition_active = True
    assert not provider.can_upload_frame()
    manager.connection_transition_active = False
    assert provider.can_upload_frame()
