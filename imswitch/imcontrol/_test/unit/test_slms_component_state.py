"""SLMCore session adapter: existing config-only Setup Mode contract."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("slmcore.qt")
from slmcore.qt import SLMControlMode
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
    controller = SimpleNamespace(_slm_display_names={"left": "Left"},
                                 _slm_qt_session=lambda key: session)
    for name in ("getComponentState", "getSetupModeStateItems", "getSetupModeStateItemValues",
                 "selectSetupModeStateItems", "mergeSetupModeState", "applySetupModeState",
                 "applyComponentState", "_resolve_setup_mode_config_path",
                 "describeComponentState", "getComponentStateHazards"):
        setattr(controller, name, getattr(SLMsController, name).__get__(controller))
    return controller, session, path


def test_capture_and_selection(rig):
    controller, session, path = rig
    state = controller.getComponentState()
    assert state == {"slms": {"left": {"slmName": "Left", "configPath": path,
                                        "configName": "example.h5"}}}
    assert [item.id for item in controller.getSetupModeStateItems()] == ["slm/left/config"]
    assert controller.getSetupModeStateItemValues(state) == {"slm/left/config": "example.h5"}
    assert controller.selectSetupModeStateItems(state, selectedItems=[]) == {"slms": {}}
    assert controller.selectSetupModeStateItems(state, selectedItems=["slm/left/config"]) == state
    assert controller.describeComponentState(state) == ["  Left: example.h5"]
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
    session.control_mode = SLMControlMode.FAST_CONFIG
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
