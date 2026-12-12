"""Released-package smoke test: embed a real reusable panel without hardware."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def test_slmcore_panel_embeds_and_disposes(qapp, tmp_path, monkeypatch):
    pytest.importorskip("slmcore.qt")
    from slmcore import SLMDefinition
    from imswitch.imcontrol.controller.controllers.SLMsController import SLMsController
    from imswitch.imcontrol.view.widgets.SLMsWidget import SLMsWidget
    from imswitch.imcontrol.model.SetupInfo import SetupInfo
    from imswitch.imcommon.model import dirtools
    import importlib

    module = importlib.import_module(SLMsController.__module__)
    definition = {
        "identity": {"serial_number": "MOCK-SLM", "display_name": "Test SLM"},
        "geometry": {"width": 64, "height": 48, "pixel_size_um": 12.5},
        "sections": {"layout": {"n_sections": 1}},
    }
    assert SLMDefinition.from_dict(definition, key="left").geometry.shape == (48, 64)
    setup = SetupInfo.from_dict({"slms": {"left": {
        "managerName": "HamamatsuSLMusbManager", "definition": definition,
        "managerProperties": {"mockermode": True},
    }}}, infer_missing=True)
    manager = SimpleNamespace(slmInfo=setup.slms["left"], requires_device_connection=True,
                              mockermode=True, connected=False,
                              connect_to_device=lambda: (True, "mock"),
                              close_device=lambda: (True, "mock"),
                              upload_pattern=Mock())

    class Managers:
        def __iter__(self):
            return iter([("left", manager)])

        def execOn(self, key, callback):
            assert key == "left"
            return callback(manager)

    monkeypatch.setattr(dirtools.UserFileDirs, "Root", str(tmp_path))
    persistence = Mock()
    monkeypatch.setattr(module, "getWidgetStatePersistence", lambda: persistence)
    widget = SLMsWidget(SimpleNamespace())
    # Do not let a modal error hang CI: any construction error fails the test.
    def fail(title, message):
        pytest.fail(f"{title}: {message}")
    monkeypatch.setattr(widget, "show_error", fail)
    controller = None
    try:
        controller = SLMsController(setup, SimpleNamespace(), SimpleNamespace(slmsManager=Managers()),
                                    widget=widget, factory=None, moduleCommChannel=None)
        assert controller.slm_host_bridge.section_addresses()
        assert widget.get_panel("left") is not None
        # Each pattern row is told apart by its name, not a generic "Active".
        from qtpy import QtWidgets
        row_names = {box.text() for box in
                     widget.get_panel("left").findChildren(QtWidgets.QCheckBox)}
        assert {"Top Hat", "Vortex", "Lens Phase"} <= row_names
        persistence.register.assert_called_once_with("SLMs", controller)
        manager.upload_pattern.assert_not_called()
    finally:
        if controller is not None:
            controller.closeEvent()
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def test_slm_measurement_cancel_does_not_deliver_frames_or_timeout(qapp):
    from qtpy import QtCore
    from imswitch.imcommon.model.signaltools import OneShotConnection

    class Source(QtCore.QObject):
        frame = QtCore.Signal(object)

    source = Source()
    slot = Mock(return_value=True)
    slot._timeout_handler = Mock()
    request = OneShotConnection(source.frame, slot, 1000, notify_timeout=True)
    request.cancel()
    source.frame.emit(None)
    request._on_timeout()
    slot.assert_not_called()
    slot._timeout_handler.assert_not_called()


@pytest.mark.parametrize("failure", ["missing", "broken"])
def test_slm_controller_discovery_never_imports_slmcore(monkeypatch, failure):
    import builtins
    import importlib.util
    from imswitch.imcontrol.model.panels import PanelDependencyError

    spec = importlib.util.find_spec(
        "imswitch.imcontrol.controller.controllers.SLMsController")
    module = importlib.util.module_from_spec(spec)
    original_import = builtins.__import__
    attempts = []

    def unavailable_slmcore(name, *args, **kwargs):
        if name == "slmcore" or name.startswith("slmcore."):
            attempts.append(name)
            if failure == "missing":
                raise ModuleNotFoundError("simulated missing SLMCore", name="slmcore")
            raise ImportError("simulated incompatible SLMCore")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", unavailable_slmcore)
    spec.loader.exec_module(module)
    for name in ("getSLMNames", "getSLMConfigNames", "getSLMCurrentConfig",
                 "loadSLMConfig", "getSLMControlMode", "setSLMControlMode"):
        assert getattr(module.SLMsController, name)._APIExport
    assert attempts == []

    with pytest.raises(PanelDependencyError, match=r"slmcore-microscopy\[qt\]==0.2.0") as exc:
        module.SLMsController()
    assert attempts
    assert isinstance(exc.value.__cause__, ImportError)
    assert f"simulated {'missing' if failure == 'missing' else 'incompatible'} SLMCore" in str(exc.value)


def test_missing_slmcore_widget_reports_install_command(monkeypatch):
    import builtins
    import importlib.util
    from imswitch.imcontrol.model.panels import PanelDependencyError

    spec = importlib.util.find_spec("imswitch.imcontrol.view.widgets.SLMsWidget")
    module = importlib.util.module_from_spec(spec)
    original_import = builtins.__import__

    def without_slmcore(name, *args, **kwargs):
        if name == "slmcore" or name.startswith("slmcore."):
            raise ModuleNotFoundError("simulated missing SLMCore", name="slmcore")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_slmcore)
    with pytest.raises(PanelDependencyError, match=r"slmcore-microscopy\[qt\]==0.2.0"):
        spec.loader.exec_module(module)


def test_legacy_slm_configuration_reports_migration():
    pytest.importorskip("slmcore.qt")
    from imswitch.imcontrol.controller.controllers.SLMsController import SLMsController

    with pytest.raises(ValueError, match=r"tools/migrate_slmcore\.py"):
        SLMsController._read_slm_configuration("left", SimpleNamespace(definition={}))


@pytest.mark.parametrize('end', ['frame', 'timeout', 'cancel', 'error'])
def test_usb_slm_measurement_holds_maintenance_guard(qapp, end):
    from qtpy import QtCore
    from imswitch.imcontrol.controller.controllers.SLMsController import _SlmMeasurementProvider
    from imswitch.imcontrol.model.devices.acquisition_gate import (
        AcquisitionBlockedError, MaintenanceBlockedError, get_acquisition_gate,
    )

    class Source(QtCore.QObject):
        sigUpdateImage = QtCore.Signal(object, object, object, object, bool)

    source = Source()
    gate = get_acquisition_gate()
    result = Mock()
    error = Mock()
    measurement = Mock(side_effect=ValueError('bad frame') if end == 'error' else None)
    provider = _SlmMeasurementProvider(master=SimpleNamespace(), comm_channel=source,
                                       measurement_factory=measurement, guard_maintenance=True)
    def acquire():
        return provider.acquire('sec', 'CAM', metadata=None, on_result=result, on_error=error)

    with gate.maintenance('USB reconnect'):
        with pytest.raises(AcquisitionBlockedError):
            acquire()
    request = acquire()
    try:
        with pytest.raises(MaintenanceBlockedError, match='SLM measurement'):
            with gate.maintenance('USB reconnect'):
                pass
        if end == 'cancel':
            request.cancel()
        elif end == 'timeout':
            request._request._on_timeout()
            error.assert_called_once()
        else:
            source.sigUpdateImage.emit('CAM', object(), None, None, True)
            if end == 'frame':
                result.assert_called_once()
            else:
                error.assert_called_once()
        with gate.maintenance('USB reconnect'):
            pass
    finally:
        request.cancel()
