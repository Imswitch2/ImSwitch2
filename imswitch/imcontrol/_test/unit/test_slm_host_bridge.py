"""Regression tests for the ImSwitch-to-SLMCore host bridge.

These tests exercise bridge orchestration using fake Qt signals and the public
SLMCore facade contract, so they run without microscope hardware or Qt.
"""
from dataclasses import dataclass
from enum import Enum
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType, SimpleNamespace
import sys

import pytest


class _Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def disconnect(self, callback):
        self.callbacks.remove(callback)

    def emit(self, *args):
        for callback in tuple(self.callbacks):
            callback(*args)


class _SignalDescriptor:
    def __init__(self, *_args):
        self._storage_name = None

    def __set_name__(self, _owner, name):
        self._storage_name = "_signal_" + name

    def __get__(self, instance, _owner):
        if instance is None:
            return self
        if not hasattr(instance, self._storage_name):
            setattr(instance, self._storage_name, _Signal())
        return getattr(instance, self._storage_name)


@pytest.fixture
def bridge_module(monkeypatch):
    qtpy = ModuleType("qtpy")
    qtpy.QtCore = SimpleNamespace(
        QObject=type("QObject", (), {"__init__": lambda self, parent=None: None}),
        Signal=_SignalDescriptor,
    )
    slmcore = ModuleType("slmcore")

    @dataclass(frozen=True)
    class Address:
        slm_key: str
        section_key: str

    class Mode(str, Enum):
        EDITOR = "editor"
        FAST_CONFIG = "fast_config"

        @classmethod
        def normalize(cls, value):
            return cls(value)

    slmcore.SLMSectionAddress = Address
    slmcore_qt = ModuleType("slmcore.qt")
    slmcore_qt.SLMControlMode = Mode
    for name, module in (("qtpy", qtpy), ("slmcore", slmcore), ("slmcore.qt", slmcore_qt)):
        monkeypatch.setitem(sys.modules, name, module)

    path = Path(__file__).parents[2] / "controller" / "controllers" / "slm_host_bridge.py"
    spec = spec_from_file_location("_isolated_slm_host_bridge", path)
    module = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


class _FakeHostParameters:
    def __init__(self, session, path):
        self.session = session
        self.path = path
        self.saved = 225.0
        self.current = 225.0
        self.access = "write"
        self.active = True
        self.calls = []
        self._overrides = []
        self.capability_calls = 0
        self.catalog_calls = 0

    def catalog(self, _section, *, include_unavailable=False):
        self.catalog_calls += 1
        del include_unavailable
        if self.access == "none":
            return ()
        return ((SimpleNamespace(path=self.path, available=self.active),
                 SimpleNamespace(access=self.access)),)

    def capability(self, section, path):
        assert section == "mf" and path == self.path
        self.capability_calls += 1
        if self.access == "none":
            return None
        return SimpleNamespace(
            permitted_read=self.active,
            writable_in_editor=self.active and self.access == "write",
        )

    def _require_read(self):
        if self.access == "none":
            raise PermissionError("Host read denied")

    def get(self, section, path):
        assert section == "mf"
        assert path == self.path
        self._require_read()
        return self.current

    def get_config(self, section, path):
        assert section == "mf"
        assert path == self.path
        self._require_read()
        return self.saved

    def apply(self, section, changes, *, source, allow_unsaved_changes=False):
        if self.access != "write":
            raise PermissionError("Host write denied")
        self.calls.append(("apply", section, changes, source, allow_unsaved_changes))
        self.current = float(changes[self.path])
        self._overrides = [(self.path, self.saved)]
        self.session.sigHostParametersChanged.emit(
            section, SimpleNamespace(reason="host_write", changed_paths=(self.path,))
        )
        return SimpleNamespace(effective={self.path:self.current})

    def restore_config(self, section, paths):
        if self.access != "write":
            raise PermissionError("Host write denied")
        self.calls.append(("restore_config", section, paths))
        self.current = self.saved
        self._overrides.clear()
        self.session.sigHostParametersChanged.emit(
            section, SimpleNamespace(reason="config_restore", changed_paths=(self.path,))
        )
        return SimpleNamespace(changed_paths=(self.path,))

    def overrides(self, section):
        assert section == "mf"
        return tuple(self._overrides)


class _FakeSession:
    def __init__(self, path):
        for name in ("sigHostParametersChanged", "sigSectionSynchronized",
                     "sigHostParameterOperationFailed", "sigUploadFailed", "sigFrameChanged",
                     "sigMeasurementObservationPlaneChanged", "sigConfigurationLoaded"):
            setattr(self, name, _Signal())
        self.host_parameters = _FakeHostParameters(self, path)
        self.other_state = "aligned"
        self.last_upload_error = None
        self.list_measurement_observation_planes = lambda: ("Intermediate", "Sample")


class _FakeGroup:
    def __init__(self, sessions, mode):
        self.sessions = dict(sessions)
        self.control_mode = mode
        self.allow_switch = True
        self.sigSessionAdded = _Signal()
        self.sigSessionRemoved = _Signal()
        self.sigControlModeChanged = _Signal()
        self.sigMeasurementObservationPlaneChanged = _Signal()
        self.sigObservationPlaneCatalogChanged = _Signal()
        self.plane = 'Sample'
        self.planes = ('Intermediate', 'Sample')
        self.refuse_plane = False

    def list_measurement_observation_planes(self):
        return self.planes

    def get_measurement_observation_plane(self):
        return self.plane

    def select_measurement_observation_plane(self, plane):
        if self.refuse_plane or plane == self.plane:
            return False
        self.plane = plane
        self.sigMeasurementObservationPlaneChanged.emit(plane)
        return True

    def session_items(self):
        return tuple(self.sessions.items())

    def session(self, key):
        return self.sessions[key]

    def section_addresses(self):
        from slmcore import SLMSectionAddress
        return tuple(SLMSectionAddress(k, "mf") for k in self.sessions)

    def resolve(self, address):
        if address.section_key != "mf":
            raise KeyError(address.section_key)
        return self.sessions[address.slm_key]

    def set_control_mode(self, mode):
        if not self.allow_switch:
            return False
        self.control_mode = mode
        self.sigControlModeChanged.emit(mode)
        return True

    def remove(self, key):
        self.sessions.pop(key)
        self.sigSessionRemoved.emit(key)

    def add(self, key, session):
        self.sessions[key] = session
        self.sigSessionAdded.emit(key, session)


def _bridge(bridge_module):
    session = _FakeSession(bridge_module.FOCAL_LENGTH_PATH)
    group = _FakeGroup({"slm2": session}, bridge_module.SLMControlMode.EDITOR)
    bridge = bridge_module.SLMHostBridge(group)
    address = bridge_module.SLMSectionAddress("slm2", "mf")
    return bridge, group, session, address


def test_focal_override_and_config_restore_only_touch_focal(bridge_module):
    bridge, group, session, address = _bridge(bridge_module)
    changes = []
    bridge.sigStateChanged.connect(changes.append)

    assert bridge.focal_is_available(address, writable=True)
    assert bridge.get_focal_length(address) == 225.0
    assert bridge.get_config_focal_length(address) == 225.0
    bridge.set_focal_length(address, 180, source="Intermediate")
    assert session.host_parameters.current == 180.0
    assert bridge.overrides(address)
    assert session.other_state == "aligned"
    assert changes[-1].kind == "parameters"
    assert changes[-1].slm_key == "slm2"
    assert changes[-1].section_key == "mf"
    assert changes[-1].reason == "host_write"
    assert changes[-1].changed_paths == (bridge_module.FOCAL_LENGTH_PATH,)

    bridge.restore_config_focal_length(address)
    assert session.host_parameters.current == 225.0
    assert bridge.overrides(address) == ()
    assert session.other_state == "aligned"
    assert changes[-1].reason == "config_restore"
    assert len(group.sessions) == 1


def test_notifications_reach_all_subscribers_and_dispose_cleanly(bridge_module):
    bridge, group, session, address = _bridge(bridge_module)
    first, second = [], []
    bridge.sigStateChanged.connect(first.append)
    bridge.sigStateChanged.connect(second.append)

    session.sigSectionSynchronized.emit("mf")
    session.sigHostParametersChanged.emit("mf", SimpleNamespace(
        reason="config_loaded", changed_paths=()))
    session.sigUploadFailed.emit(RuntimeError("USB upload failed"))
    session.sigFrameChanged.emit(object())
    assert [e.kind for e in first] == ["section", "configuration", "upload_failed", "frame"]
    assert first == second
    assert first[2].error == "USB upload failed"

    replacement = _FakeSession(bridge_module.FOCAL_LENGTH_PATH)
    group.remove("slm2")
    group.add("slm2", replacement)
    first.clear()
    session.sigSectionSynchronized.emit("mf")
    replacement.sigSectionSynchronized.emit("mf")
    assert len(first) == 1 and first[0].kind == "section"

    bridge.dispose()
    first.clear()
    replacement.sigSectionSynchronized.emit("mf")
    group.sigControlModeChanged.emit(bridge_module.SLMControlMode.FAST_CONFIG)
    assert not first


def test_focal_authorization_validation_and_group_mode(bridge_module):
    bridge, group, session, address = _bridge(bridge_module)
    with pytest.raises(ValueError, match="finite"):
        bridge.set_focal_length(address, float("nan"))
    with pytest.raises(TypeError, match="finite number"):
        bridge.set_focal_length(address, True)

    session.host_parameters.access = "read"
    assert bridge.focal_is_available(address)
    assert not bridge.focal_is_available(address, writable=True)
    with pytest.raises(PermissionError):
        bridge.set_focal_length(address, 180)

    session.host_parameters.access = "none"
    assert not bridge.focal_is_available(address)
    with pytest.raises(PermissionError):
        bridge.get_focal_length(address)

    updates = []
    bridge.sigStateChanged.connect(updates.append)
    bridge.set_control_mode("fast_config")
    assert bridge.control_mode is bridge_module.SLMControlMode.FAST_CONFIG
    assert updates[-1].kind == "control_mode"
    assert updates[-1].slm_key is None
    group.allow_switch = False
    with pytest.raises(RuntimeError, match="Could not switch"):
        bridge.set_control_mode("editor")
    assert bridge.control_mode is bridge_module.SLMControlMode.FAST_CONFIG


def test_measurement_plane_and_committed_config_events_use_shared_stream(bridge_module):
    bridge, group, session, address = _bridge(bridge_module)
    events = []
    bridge.sigStateChanged.connect(events.append)

    assert bridge.measurement_planes() == ("Intermediate", "Sample")
    # CGH window selection arrives through the shared group, not a session.
    group.select_measurement_observation_plane("Intermediate")
    assert bridge.get_measurement_plane() == "Intermediate"
    bridge.set_measurement_plane("Intermediate")  # no-op, no duplicate event
    group.sigObservationPlaneCatalogChanged.emit()
    session.sigConfigurationLoaded.emit(SimpleNamespace(failed_section_snapshots={}))
    assert [(event.kind, event.slm_key, event.section_key) for event in events] == [
        ("measurement_plane", None, None),
        ("observation_plane_catalog", None, None),
        ("configuration", "slm2", None),
    ]
    bridge.dispose()
    events.clear()
    group.select_measurement_observation_plane("Sample")
    group.sigObservationPlaneCatalogChanged.emit()
    session.sigConfigurationLoaded.emit(SimpleNamespace(failed_section_snapshots={}))
    assert not events


def test_setup_control_discovery_uses_single_capability_not_full_catalog(bridge_module):
    bridge, group, session, address = _bridge(bridge_module)
    for _ in range(12):
        assert bridge.focal_is_available(address, writable=True)
        controls = bridge.setup_mode_interfaces()
        assert len(controls) == 1
        assert controls[0].address == address
        assert controls[0].focal_writable
        assert bridge.measurement_planes() == ("Intermediate", "Sample")
    assert session.host_parameters.catalog_calls == 0
    assert session.host_parameters.capability_calls == 24


def test_setup_controls_reflect_permission_and_session_replacement(bridge_module):
    bridge, group, session, _ = _bridge(bridge_module)
    session.host_parameters.access = "none"
    assert not bridge.setup_mode_interfaces()[0].focal_writable
    session.host_parameters.access = "write"
    assert bridge.setup_mode_interfaces()[0].focal_writable

    new = _FakeSession(bridge_module.FOCAL_LENGTH_PATH)
    group.planes = ("Sample",)
    group.remove("slm2")
    group.add("slm2", new)
    assert bridge.measurement_planes() == ("Sample",)
    bridge.dispose()


def test_setup_control_discovery_isolates_optional_service_failures(bridge_module):
    bridge, group, session, address = _bridge(bridge_module)

    def no_planes():
        raise RuntimeError("feedback not yet initialized")

    group.list_measurement_observation_planes = no_planes
    controls = bridge.setup_mode_interfaces()
    assert len(controls) == 1
    assert controls[0].address == address
    assert controls[0].focal_writable
    with pytest.raises(RuntimeError, match="feedback not yet initialized"):
        bridge.measurement_planes()

    def unavailable(_section, _path):
        raise RuntimeError("section being rebuilt")

    session.host_parameters.capability = unavailable
    controls = bridge.setup_mode_interfaces()
    assert len(controls) == 1
    assert not controls[0].focal_writable
    with pytest.raises(RuntimeError, match="feedback not yet initialized"):
        bridge.measurement_planes()


def test_global_plane_setter_validates_and_checks_readback(bridge_module):
    bridge, group, session, address = _bridge(bridge_module)
    group.add("second", _FakeSession(bridge_module.FOCAL_LENGTH_PATH))
    changes = []
    bridge.sigStateChanged.connect(changes.append)
    bridge.set_measurement_plane("Intermediate")
    assert len(changes) == 1
    assert changes[0].kind == "measurement_plane"
    assert changes[0].slm_key is changes[0].section_key is None
    assert changes[0].reason == "Intermediate"
    assert bridge.get_measurement_plane() == "Intermediate"
    assert not session.host_parameters.calls
    with pytest.raises(ValueError, match="Unknown"):
        bridge.set_measurement_plane("bad")
    group.refuse_plane = True
    with pytest.raises(RuntimeError, match="did not become"):
        bridge.set_measurement_plane("Sample")
    assert len(changes) == 1


def test_upload_error_readback_uses_current_sessions(bridge_module):
    bridge, group, session, _ = _bridge(bridge_module)
    assert not bridge.has_upload_errors()
    session.last_upload_error = RuntimeError('USB upload failed')
    assert bridge.has_upload_errors()
    session.last_upload_error = None
    assert not bridge.has_upload_errors()
    second = _FakeSession(bridge_module.FOCAL_LENGTH_PATH)
    group.add('second', second)
    second.last_upload_error = RuntimeError('DVI upload failed')
    assert bridge.has_upload_errors()
