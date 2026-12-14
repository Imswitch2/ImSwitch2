"""SLMCore session adapter: existing config-only Setup Mode contract."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("slmcore.qt")
from slmcore.qt import SLMControlMode
from imswitch.imcommon.framework import SignalInterface
from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.controller.controllers.SLMsController import SLMsController


@pytest.fixture
def rig(tmp_path):
    path = str(tmp_path / "example.h5")
    (tmp_path / "example.h5").touch()
    session = Mock()
    session.control_mode = SLMControlMode.EDITOR
    session.current_config_path = path
    session.fast_config_path = path
    session.resolve_config_path.return_value = path
    session.load_config.return_value = True
    session.activate_compiled_config.return_value = True
    controller = SLMsController.__new__(SLMsController)
    # Initialize the QObject, but not the hardware/session constructor.
    SignalInterface.__init__(controller)
    controller._slm_display_names = {"left": "Left"}
    controller._slm_qt_sessions = {"left": session}
    bridge = SimpleNamespace(control_mode=SLMControlMode.EDITOR,
                             section_addresses=lambda: (), setup_mode_interfaces=lambda: (),
                             measurement_planes=lambda: ())
    controller.slm_host_bridge = bridge
    session.last_upload_error = None
    return controller, session, path


def test_capture_and_selection(rig):
    controller, session, path = rig
    state = controller.getComponentState()
    assert state == {"controlMode": "editor", "slms": {"left": {"slmName": "Left", "configPath": path,
                                        "configName": "example.h5", "config": {"path": path}}}}
    assert [item.id for item in controller.getSetupModeStateItems()] == ["slm/control_mode", "slm/left/config"]
    assert controller.getSetupModeStateItemValues(state) == {"slm/left/config": "example.h5", "slm/control_mode": "editor"}
    assert controller.selectSetupModeStateItems(state, selectedItems=[]) == {"slms": {}}
    assert controller.selectSetupModeStateItems(state, selectedItems=["slm/left/config"]) == {"slms": state["slms"]}
    assert controller.describeComponentState(state) == ["  Control mode: editor", "  Left: example.h5"]
    assert controller.getComponentStateHazards(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY) == []


def test_startup_restore_never_loads(rig):
    controller, session, _ = rig
    assert controller.applyComponentState(controller.getComponentState(), applyMode=ComponentStateApplyMode.STARTUP_RESTORE) == []
    session.load_config.assert_not_called()
    session.activate_compiled_config.assert_not_called()


def test_editor_load_is_strict(rig):
    controller, session, path = rig
    state = controller.getComponentState()
    assert controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY) == []
    session.load_config.assert_called_once_with(path, confirm_layout_change=False,
                                               calibration_mismatch_policy="reject",
                                               correction_mismatch_policy="reject",
                                               show_error=False, require_complete=True)
    session.load_config.return_value = False
    with pytest.raises(RuntimeError, match="configuration load failed"):
        controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)


def test_fast_config_uses_compiled_frame(rig):
    controller, session, path = rig
    session.control_mode = controller.slm_host_bridge.control_mode = SLMControlMode.FAST_CONFIG
    state = controller.getComponentState()
    controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    session.activate_compiled_config.assert_called_once_with(path)
    session.load_config.assert_not_called()
    session.activate_compiled_config.return_value = False
    with pytest.raises(RuntimeError, match="configuration load failed"):
        controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)


def test_merge_whole_and_partial(rig):
    controller, _, _ = rig
    old = {"slms": {"right": {"configName": "old.h5"}}}
    candidate = controller.getComponentState()
    assert controller.mergeSetupModeState(old, candidate) == candidate
    assert set(controller.mergeSetupModeState(old, candidate, selectedParts=["slm/left/config"])["slms"]) == {"left", "right"}


def test_backend_records_config_failure_and_does_not_certify_upload_failure(rig, tmp_path, monkeypatch):
    """Use the real Setup Mode orchestration and the SLM controller adapter."""
    import sys
    from .test_setup_modes import make_controller

    controller, session, _ = rig
    backend = make_controller(tmp_path, monkeypatch, {'SLMs': controller})
    # The common backend test helper loads an independent enum/mixin; this
    # controller is the actual Qt class, with its normal apply-mode enum.
    monkeypatch.setattr(sys.modules[type(backend).__module__],
                        'ComponentStateApplyMode', ComponentStateApplyMode)
    backend._getModeAwareControllers = lambda: {'SLMs': controller}
    backend.saveSetupMode('Config', componentNames=['SLMs'])
    session.load_config.return_value = False
    outcome = backend.applySetupMode('Config')
    assert 'SLMs' in outcome.failedComponents
    session.load_config.return_value = True
    assert not backend.applySetupMode('Config').warnings
    assert backend.getSetupModeSelectionStatuses() == {'general': 'applied'}
    session.last_upload_error = RuntimeError('USB upload failed')
    assert backend.getSetupModeSelectionStatuses() == {'general': 'unverified'}
    assert not backend.canSkipSetupModeReapply('Config')
    session.last_upload_error = None
    assert backend.getSetupModeSelectionStatuses() == {'general': 'applied'}
