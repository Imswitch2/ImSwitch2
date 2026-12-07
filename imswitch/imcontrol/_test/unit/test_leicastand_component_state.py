"""
Unit tests for LeicaStandController unified state persistence.

The setup-mode path must use the same high-level Leica FLUO/CS transitions as
normal widget interaction while preserving startup non-actuation and backwards
compatibility with older mode-only snapshots.
"""

from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import pytest

from imswitch.imcontrol.controller.controllers.LeicaStandController import (
    LeicaStandController,
)
from imswitch.imcontrol.controller.basecontrollers import (
    ComponentStateApplyMode,
    StatefulComponentMixin,
)


pytestmark = pytest.mark.nohardware


@pytest.fixture
def mock_manager():
    manager = Mock()
    manager.isConnected = Mock(return_value=True)
    manager.setFLUO = Mock()  # raw setup-mode path must no longer use this
    manager.setCS = Mock()
    manager.setCube = Mock()
    manager.setILFieldDiaphragm = Mock()
    manager.setCameraPort = Mock()
    manager.setMagnScan = Mock()
    manager.setMagn1 = Mock()
    manager.setILshutter = Mock()
    return manager


@pytest.fixture
def mock_widget():
    widget = Mock()
    widget.setConnected = Mock()
    widget.setMode = Mock()
    widget.setCurrentCube = Mock()
    widget.setCurrentPortSide = Mock()
    return widget


@pytest.fixture
def controller(mock_manager, mock_widget):
    """Lightweight controller using the real LeicaStandController methods."""
    ctrl = SimpleNamespace(
        _manager=mock_manager,
        _widget=mock_widget,
        _current_mode="FLUO",
        _current_port_side="Left",
        _last_selected_fluo_cube_name="FITC",
        _cube_slot_to_name={1: "DAPI", 2: "FITC", 6: "EMP_BF"},
        _cube_name_to_slot={"DAPI": 1, "FITC": 2, "EMP_BF": 6},
        _LeicaStandController__logger=Mock(),
        FLUO_SHUTTER_DELAY_MS=LeicaStandController.FLUO_SHUTTER_DELAY_MS,
        STAND_MODE_ITEM=LeicaStandController.STAND_MODE_ITEM,
        FLUO_CONFIG_ITEM=LeicaStandController.FLUO_CONFIG_ITEM,
        FLUO_CUBE_ITEM=LeicaStandController.FLUO_CUBE_ITEM,
        PORT_ITEM=LeicaStandController.PORT_ITEM,
        _settle_token=0,
        _illumination_intended_on=True,
    )

    method_names = (
        "getComponentState",
        "getSetupModeStateItems", "selectSetupModeStateItems",
        "getSetupModeStateItemValues", "patchSetupModeStateItemValues",
        "applySetupModeState", "_restoreRememberedFluorescence",
        "_settlingPolicy", "_setSettlingStatus", "_cancelPendingSettling",
        "_finishSettling",
        "_settleMovement", "_shutterWasOn", "_applyFluoConfiguration",
        "_onPortSideChanged",
        "applyComponentState",
        "describeComponentState",
        "getComponentStateHazards",
        "_safe_call",
        "_get_selected_fluo_cube_name",
        "_performFluoModeTransition",
        "setFluoMode",
        "_finishSetFluoMode",
        "_performCSModeTransition",
        "setCSMode",
        "getLeicaCubeNames", "getLeicaCube", "setLeicaCube",
        "setCubeByName",
        "setPortSideByName",
    )
    for name in method_names:
        setattr(ctrl, name, MethodType(getattr(LeicaStandController, name), ctrl))

    # Setup-mode FLUO waits for the same 800 ms shutter delay. Tests only need
    # the sequencing, so avoid sleeping/spinning the Qt event loop.
    ctrl._sleepPumpingEvents = lambda seconds: None
    return ctrl


def _hardware_events(manager):
    events = []
    manager.setCS.side_effect = lambda: events.append(("setCS",))
    manager.setCube.side_effect = lambda slot: events.append(("setCube", slot))
    manager.setILFieldDiaphragm.side_effect = (
        lambda value: events.append(("setILFieldDiaphragm", value))
    )
    manager.setCameraPort.side_effect = lambda: events.append(("setCameraPort",))
    manager.setMagnScan.side_effect = lambda: events.append(("setMagnScan",))
    manager.setMagn1.side_effect = lambda: events.append(("setMagn1",))
    manager.setILshutter.side_effect = (
        lambda value: events.append(("setILshutter", value))
    )
    return events


def test_leicastand_implements_stateful_component_mixin(controller):
    assert LeicaStandController.componentName == "LeicaStand"
    assert LeicaStandController.stateSchemaVersion == 1
    assert LeicaStandController.legacyStateNames == ()
    assert issubclass(LeicaStandController, StatefulComponentMixin)

    assert hasattr(controller, "getComponentState")
    assert hasattr(controller, "applyComponentState")
    assert hasattr(controller, "describeComponentState")
    assert hasattr(controller, "getComponentStateHazards")


def test_get_component_state_includes_mode_cube_and_port(controller):
    controller._current_mode = "CS"
    controller._last_selected_fluo_cube_name = "DAPI"
    controller._current_port_side = "Right"

    assert controller.getComponentState() == {
        "mode": "CS",
        "lastSelectedFluoCubeName": "DAPI",
        "portSide": "Right",
    }


def test_setup_mode_fluo_uses_same_hardware_sequence_as_widget(
    controller, mock_manager, monkeypatch
):
    """Setup-mode FLUO and widget FLUO drive the same high-level stand calls."""
    import importlib

    leica_module = importlib.import_module(
        "imswitch.imcontrol.controller.controllers.LeicaStandController"
    )
    monkeypatch.setattr(
        leica_module.QtCore,
        "QTimer",
        SimpleNamespace(singleShot=lambda _delay, callback: callback()),
    )

    widget_events = _hardware_events(mock_manager)
    controller.setFluoMode()
    widget_events = list(widget_events)

    mock_manager.reset_mock()
    setup_events = _hardware_events(mock_manager)
    controller._current_mode = "CS"
    warnings = controller.applyComponentState(
        {"mode": "FLUO"},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert warnings == []
    assert setup_events == widget_events == [
        ("setCS",),
        ("setCube", 2),
        ("setILFieldDiaphragm", 12),
        ("setCameraPort",),
        ("setILshutter", 1),
    ]
    mock_manager.setFLUO.assert_not_called()
    assert controller._current_mode == "FLUO"


def test_setup_mode_cs_uses_same_hardware_sequence_as_widget(
    controller, mock_manager
):
    widget_events = _hardware_events(mock_manager)
    controller.setCSMode()
    widget_events = list(widget_events)

    mock_manager.reset_mock()
    setup_events = _hardware_events(mock_manager)
    controller._current_mode = "FLUO"
    warnings = controller.applyComponentState(
        {"mode": "CS"},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert warnings == []
    assert setup_events == widget_events == [
        ("setCS",),
        ("setCube", 6),
        ("setCameraPort",),
        ("setMagnScan",),
    ]
    mock_manager.setFLUO.assert_not_called()
    assert controller._current_mode == "CS"
    assert controller._current_port_side == "Left"


def test_setup_mode_restores_saved_fluo_cube(controller, mock_manager):
    controller._last_selected_fluo_cube_name = "FITC"

    warnings = controller.applyComponentState(
        {
            "mode": "FLUO",
            "lastSelectedFluoCubeName": "DAPI",
        },
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert warnings == []
    assert controller._last_selected_fluo_cube_name == "DAPI"
    controller._widget.setCurrentCube.assert_called_with("DAPI")
    mock_manager.setCube.assert_called_once_with(1)


def test_setup_mode_restores_port_after_cs_normalizes_left(controller, mock_manager):
    warnings = controller.applyComponentState(
        {
            "mode": "CS",
            "portSide": "Right",
        },
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert warnings == []
    # CS's normal transition first selects the scan/Left magnification, then the
    # saved independent port selection is restored.
    assert mock_manager.setMagnScan.call_count == 1
    mock_manager.setMagn1.assert_called_once_with()
    assert controller._current_port_side == "Right"
    controller._widget.setCurrentPortSide.assert_called_with("Right")


def test_old_mode_only_snapshot_still_loads(controller, mock_manager):
    controller._last_selected_fluo_cube_name = "FITC"
    controller._current_port_side = "Right"

    warnings = controller.applyComponentState(
        {"mode": "FLUO"},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert warnings == []
    mock_manager.setCube.assert_called_once_with(2)
    # Missing portSide means no extra port restore is imposed on old snapshots.
    mock_manager.setMagn1.assert_not_called()
    mock_manager.setMagnScan.assert_not_called()


def test_startup_restore_updates_metadata_without_actuation(controller, mock_manager):
    controller._current_mode = "FLUO"

    warnings = controller.applyComponentState(
        {
            "mode": "CS",
            "lastSelectedFluoCubeName": "DAPI",
            "portSide": "Right",
        },
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE,
    )

    assert controller._current_mode == "FLUO"
    assert controller._last_selected_fluo_cube_name == "DAPI"
    assert controller._current_port_side == "Right"
    controller._widget.setCurrentCube.assert_called_with("DAPI")
    controller._widget.setCurrentPortSide.assert_called_with("Right")

    mock_manager.setCS.assert_not_called()
    mock_manager.setCube.assert_not_called()
    mock_manager.setMagn1.assert_not_called()
    mock_manager.setILshutter.assert_not_called()

    assert len(warnings) == 1
    assert "not switched at startup" in warnings[0]


def test_startup_restore_no_warning_when_modes_match(controller, mock_manager):
    warnings = controller.applyComponentState(
        {"mode": "FLUO"},
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE,
    )

    mock_manager.setCS.assert_not_called()
    assert warnings == []


def test_setup_mode_surfaces_transition_failure_without_advancing_mode(
    controller, mock_manager
):
    mock_manager.setCameraPort.side_effect = RuntimeError("comm error")
    controller._current_mode = "CS"

    warnings = controller.applyComponentState(
        {"mode": "FLUO"},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert len(warnings) == 1
    assert "Failed to switch Leica stand to FLUO" in warnings[0]
    assert "comm error" in warnings[0]
    assert controller._current_mode == "CS"
    mock_manager.setILshutter.assert_not_called()


def test_setup_mode_surfaces_cs_failure_without_advancing_mode(
    controller, mock_manager
):
    mock_manager.setCube.side_effect = RuntimeError("stand stuck")
    controller._current_mode = "FLUO"

    warnings = controller.applyComponentState(
        {"mode": "CS"},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert len(warnings) == 1
    assert "Failed to switch Leica stand to CS" in warnings[0]
    assert "stand stuck" in warnings[0]
    assert controller._current_mode == "FLUO"


def test_invalid_saved_cube_warns_but_uses_current_valid_selection(
    controller, mock_manager
):
    warnings = controller.applyComponentState(
        {
            "mode": "FLUO",
            "lastSelectedFluoCubeName": "MISSING",
        },
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert len(warnings) == 1
    assert "is not available" in warnings[0]
    mock_manager.setCube.assert_called_once_with(2)


def test_invalid_saved_port_warns_without_extra_port_actuation(
    controller, mock_manager
):
    warnings = controller.applyComponentState(
        {"mode": "FLUO", "portSide": "Top"},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert len(warnings) == 1
    assert "Unknown Leica stand port side" in warnings[0]
    mock_manager.setMagn1.assert_not_called()
    mock_manager.setMagnScan.assert_not_called()


def test_unknown_mode_warns_no_actuation(controller, mock_manager):
    warnings = controller.applyComponentState(
        {"mode": "BOGUS"},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    mock_manager.setCS.assert_not_called()
    mock_manager.setCube.assert_not_called()
    assert len(warnings) == 1
    assert "Unknown Leica stand mode" in warnings[0]


def test_none_manager_yields_warning(controller):
    controller._manager = None

    warnings = controller.applyComponentState(
        {"mode": "FLUO"},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert warnings == ["Leica stand is not available."]


def test_disconnected_manager_yields_warning(controller, mock_manager):
    mock_manager.isConnected.return_value = False

    warnings = controller.applyComponentState(
        {"mode": "FLUO"},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    mock_manager.setCS.assert_not_called()
    assert warnings == ["Leica stand is not connected."]


def test_describe_component_state(controller):
    assert controller.describeComponentState({"mode": "FLUO"}) == ["Stand: FLUO"]
    assert controller.describeComponentState(
        {
            "mode": "CS",
            "lastSelectedFluoCubeName": "DAPI",
            "portSide": "Right",
        }
    ) == ["Stand: CS", "Fluorescence cube: DAPI", "Port: Right"]
    assert controller.describeComponentState({}) == ["Stand: unknown"]


def test_get_component_state_hazards_empty_for_both_modes(controller):
    state = {"mode": "FLUO"}

    assert controller.getComponentStateHazards(
        state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE
    ) == []
    assert controller.getComponentStateHazards(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    ) == []


def test_round_trip_state(controller, mock_manager):
    controller._current_mode = "CS"
    controller._last_selected_fluo_cube_name = "DAPI"
    controller._current_port_side = "Right"
    saved = controller.getComponentState()

    controller._current_mode = "FLUO"
    controller._last_selected_fluo_cube_name = "FITC"
    controller._current_port_side = "Left"

    warnings = controller.applyComponentState(
        saved,
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert warnings == []
    assert controller._current_mode == "CS"
    assert controller._last_selected_fluo_cube_name == "DAPI"
    assert controller._current_port_side == "Right"
    mock_manager.setMagn1.assert_called_once_with()

def test_leicastand_discovered_in_setup_mode_controller():
    """SetupModeController._getModeAwareControllers discovers a LeicaStand component.

    Discovery is over the controllers dict and keys on isinstance(controller,
    StatefulComponentMixin), so a registered LeicaStandController is picked up.
    """
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController

    fake_stand = Mock(spec=LeicaStandController)
    # Ensure it is recognized as a StatefulComponentMixin instance.
    fake_stand.__class__ = LeicaStandController

    smc = SetupModeController.__new__(SetupModeController)
    smc._controllers = {'LeicaStand': fake_stand}

    discovered = SetupModeController._getModeAwareControllers(smc)

    assert 'LeicaStand' in discovered
    assert discovered['LeicaStand'] is fake_stand


def test_leicastand_apply_ordering_and_hardware_components():
    """LeicaStand orders and hardware criticality are declared on the controller.

    The working-tree SetupModeController no longer keeps a component-name
    ``applyOrder`` list (it is ``()``); ordering is declared per-component via
    ``setupModeApplyPriority``. LeicaStand declares the MICROSCOPE_STAND band and
    marks itself as hardware-critical for smart-mode failure handling.
    """
    from imswitch.imcontrol.controller.basecontrollers import SetupModeApplyPriority

    assert (
        LeicaStandController.setupModeApplyPriority
        == SetupModeApplyPriority.MICROSCOPE_STAND
    )
    assert LeicaStandController.setupModeHardwareCritical is True

# Setup Mode: independent mode / cube / port controls, with legacy pair compatibility.

def test_leica_granular_items_hide_legacy_pair_but_keep_its_restoration(controller):
    items = LeicaStandController.getSetupModeStateItems(controller)
    assert [item.id for item in items] == [
        'stand/mode', 'stand/fluorescence_cube', 'stand/port',
    ]
    saved = controller.getComponentState()
    assert controller.selectSetupModeStateItems(
        saved, selectedItems=['stand/mode'],
    ) == {'mode': 'FLUO'}
    assert controller.selectSetupModeStateItems(
        saved, selectedItems=['stand/fluorescence_cube'],
    ) == {'lastSelectedFluoCubeName': 'FITC'}
    assert controller.selectSetupModeStateItems(
        saved, selectedItems=['stand/port'],
    ) == {'portSide': 'Left'}
    assert controller.selectSetupModeStateItems(
        saved, selectedItems=['stand/fluorescence_configuration'],
    ) == {'lastSelectedFluoCubeName': 'FITC', 'portSide': 'Left'}
    assert controller.getSetupModeStateItemValues(saved)[
        'stand/fluorescence_configuration'
    ] == 'FITC · Left'


def test_fluorescence_pair_rejects_cs_without_switching(controller, mock_manager):
    from imswitch.imcontrol.controller.basecontrollers import SetupModeComponentApplyResult
    controller._current_mode = 'CS'
    result = controller.applySetupModeState(
        {'lastSelectedFluoCubeName': 'DAPI', 'portSide': 'Right'},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['stand/fluorescence_configuration'],
    )
    assert isinstance(result, SetupModeComponentApplyResult)
    assert result.failed
    assert 'requires FLUO' in result.failureReason
    mock_manager.setCube.assert_not_called()
    mock_manager.setCS.assert_not_called()


def test_fluorescence_pair_applies_without_reapplying_mode(controller, mock_manager):
    result = controller.applySetupModeState(
        {'lastSelectedFluoCubeName': 'DAPI', 'portSide': 'Right'},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['stand/fluorescence_configuration'],
    )
    assert result == []
    mock_manager.setCS.assert_not_called()
    mock_manager.setCube.assert_called_once_with(1)
    mock_manager.setMagn1.assert_called_once_with()
    mock_manager.setILshutter.assert_called_once_with(1)
    assert controller._current_mode == 'FLUO'


def test_two_items_apply_one_fluo_transition(controller, mock_manager):
    controller._current_mode = 'CS'
    result = controller.applySetupModeState(
        {'mode': 'FLUO', 'lastSelectedFluoCubeName': 'DAPI', 'portSide': 'Right'},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['stand/mode', 'stand/fluorescence_configuration'],
    )
    assert result == []
    mock_manager.setCS.assert_called_once_with()
    mock_manager.setCube.assert_called_once_with(1)
    mock_manager.setMagn1.assert_called_once_with()
    mock_manager.setILshutter.assert_called_once_with(1)


def test_cube_change_restores_shutter_after_delay(controller, mock_manager, monkeypatch):
    from qtpy import QtCore
    callbacks = []
    monkeypatch.setattr(QtCore.QTimer, 'singleShot', lambda delay, callback: callbacks.append((delay, callback)))
    controller.setCubeByName('DAPI')
    mock_manager.setILshutter.assert_not_called()
    assert callbacks and callbacks[-1][0] == 800
    callbacks[-1][1]()
    mock_manager.setILshutter.assert_called_once_with(1)


def test_rapid_cube_or_mode_switch_cancels_old_shutter_reopen(controller, mock_manager, monkeypatch):
    from qtpy import QtCore
    callbacks = []
    monkeypatch.setattr(QtCore.QTimer, 'singleShot', lambda delay, callback: callbacks.append(callback))
    controller.setCubeByName('DAPI')
    earlier = callbacks[-1]
    controller.setCSMode()
    earlier()
    assert controller._current_mode == 'CS'
    mock_manager.setILshutter.assert_not_called()


def test_intentionally_closed_shutter_is_not_reopened_by_cube_change(controller, mock_manager, monkeypatch):
    from qtpy import QtCore
    mock_manager.getILshutter.return_value = 0
    callbacks = []
    monkeypatch.setattr(QtCore.QTimer, 'singleShot', lambda delay, callback: callbacks.append(callback))
    controller.setCubeByName('DAPI')
    callbacks[-1]()
    mock_manager.setILshutter.assert_not_called()


def test_configured_fixed_delay_restores_shutter_without_cube_readback(
    controller, mock_manager, monkeypatch,
):
    from qtpy import QtCore
    from imswitch.imcontrol.model.workflows.leica_settling_preferences import LeicaSettlingPreferences

    controller._settling = LeicaSettlingPreferences(delay_ms=1250)
    callbacks = []
    monkeypatch.setattr(QtCore.QTimer, 'singleShot', lambda ms, cb: callbacks.append((ms, cb)))
    controller.setCubeByName('DAPI')
    assert callbacks[0][0] == 1250
    mock_manager.getCube.assert_not_called()
    mock_manager.setILshutter.assert_not_called()
    callbacks[0][1]()
    mock_manager.setILshutter.assert_called_once_with(1)


def test_fixed_delay_setup_mode_wait_does_not_poll_cube(controller, mock_manager):
    from imswitch.imcontrol.model.workflows.leica_settling_preferences import LeicaSettlingPreferences

    controller._settling = LeicaSettlingPreferences(delay_ms=1400)
    seconds = []
    controller._sleepPumpingEvents = lambda value: seconds.append(value)
    result = controller.applySetupModeState(
        {'lastSelectedFluoCubeName': 'DAPI', 'portSide': 'Left'},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['stand/fluorescence_configuration'],
    )
    assert result == []
    assert seconds == [1.4]
    mock_manager.getCube.assert_not_called()
    mock_manager.setILshutter.assert_called_once_with(1)


def test_leica_settling_preferences_persist_per_setup(tmp_path):
    import json
    from imswitch.imcontrol.model.workflows.leica_settling_preferences import (
        LeicaSettlingPreferences, load_preferences, save_preferences,
    )
    path = tmp_path / 'leica.json'
    custom = LeicaSettlingPreferences(delay_ms=1500)
    save_preferences('Monalisa2', custom, path=path)
    assert load_preferences('Monalisa2', path=path) == custom
    assert load_preferences('Other', path=path) == LeicaSettlingPreferences()
    with pytest.raises(ValueError):
        save_preferences('Other', LeicaSettlingPreferences(delay_ms=-1), path=path)
    assert load_preferences('Monalisa2', path=path) == custom

    # Older saved experimental readback settings must not bring polling back.
    content = json.loads(path.read_text(encoding='utf-8'))
    content['setups']['Monalisa2'] = {
        'method': 'readback', 'delay_ms': 1200,
        'readback_timeout_ms': 3000, 'poll_interval_ms': 50, 'stable_ms': 150,
    }
    path.write_text(json.dumps(content), encoding='utf-8')
    assert load_preferences('Monalisa2', path=path) == LeicaSettlingPreferences(delay_ms=1200)
    save_preferences('Monalisa2', LeicaSettlingPreferences(delay_ms=1300), path=path)
    assert json.loads(path.read_text(encoding='utf-8'))['setups']['Monalisa2'] == {'delay_ms': 1300}


# Independent Leica cube and port ownership (on top of the legacy pair).

def test_leica_can_capture_only_port_or_only_cube(controller):
    ids = {item.id for item in controller.getSetupModeStateItems()}
    assert {'stand/mode', 'stand/fluorescence_cube', 'stand/port'} <= ids
    assert 'stand/fluorescence_configuration' not in ids  # hidden from new controls

    state = {'mode': 'FLUO', 'lastSelectedFluoCubeName': 'DAPI', 'portSide': 'Right'}
    assert controller.selectSetupModeStateItems(
        state, selectedItems=['stand/port'],
    ) == {'portSide': 'Right'}
    assert controller.selectSetupModeStateItems(
        state, selectedItems=['stand/fluorescence_cube'],
    ) == {'lastSelectedFluoCubeName': 'DAPI'}
    assert controller.getSetupModeStateItemValues(state)['stand/port'] == 'Right'
    assert controller.getSetupModeStateItemValues(state)['stand/fluorescence_cube'] == 'DAPI'


def test_port_only_changes_port_without_cube_or_mode(controller, mock_manager):
    controller._current_mode = 'FLUO'
    result = controller.applySetupModeState(
        {'portSide': 'Right'},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['stand/port'],
    )
    assert result == []
    mock_manager.setMagn1.assert_called_once_with()
    mock_manager.setCube.assert_not_called()
    mock_manager.setCS.assert_not_called()
    assert controller._current_port_side == 'Right'
    assert controller._last_selected_fluo_cube_name == 'FITC'


def test_port_only_is_valid_even_in_cs(controller, mock_manager):
    controller._current_mode = 'CS'
    result = controller.applySetupModeState(
        {'portSide': 'Right'},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['stand/port'],
    )
    assert result == []
    mock_manager.setMagn1.assert_called_once_with()
    mock_manager.setCube.assert_not_called()
    mock_manager.setILshutter.assert_not_called()


def test_cube_only_preserves_port(controller, mock_manager):
    controller._current_port_side = 'Right'
    result = controller.applySetupModeState(
        {'lastSelectedFluoCubeName': 'DAPI'},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['stand/fluorescence_cube'],
    )
    assert result == []
    mock_manager.setCube.assert_called_once_with(1)
    mock_manager.setMagn1.assert_not_called()
    mock_manager.setMagnScan.assert_not_called()
    assert controller._current_port_side == 'Right'


def test_cube_only_requires_fluo_but_port_only_does_not(controller, mock_manager):
    from imswitch.imcontrol.controller.basecontrollers import SetupModeComponentApplyResult
    controller._current_mode = 'CS'
    result = controller.applySetupModeState(
        {'lastSelectedFluoCubeName': 'DAPI'},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['stand/fluorescence_cube'],
    )
    assert isinstance(result, SetupModeComponentApplyResult) and result.failed
    assert 'requires FLUO' in result.failureReason
    mock_manager.setCube.assert_not_called()


def test_mode_plus_port_does_not_require_cube_in_snapshot(controller, mock_manager):
    controller._current_mode = 'FLUO'
    result = controller.applySetupModeState(
        {'mode': 'CS', 'portSide': 'Right'},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['stand/mode', 'stand/port'],
    )
    assert result == []
    mock_manager.setMagn1.assert_called_once_with()
    assert controller._current_mode == 'CS'
    assert controller._current_port_side == 'Right'


def test_port_and_cube_saved_values_are_independently_editable(controller):
    specs = {spec.id: spec for spec in controller.getSetupModeStateItems()}
    assert specs['stand/port'].editor['kind'] == 'enum'
    assert specs['stand/fluorescence_cube'].editor['kind'] == 'enum'
    state = {'portSide': 'Right', 'lastSelectedFluoCubeName': 'FITC'}
    assert controller.patchSetupModeStateItemValues(
        state, {'stand/port': 'Left'},
    ) == {'portSide': 'Left', 'lastSelectedFluoCubeName': 'FITC'}
    assert controller.patchSetupModeStateItemValues(
        state, {'stand/fluorescence_cube': 'DAPI'},
    ) == {'portSide': 'Right', 'lastSelectedFluoCubeName': 'DAPI'}
    with pytest.raises(ValueError):
        controller.patchSetupModeStateItemValues(state, {'stand/port': 'Top'})
    with pytest.raises(ValueError):
        controller.patchSetupModeStateItemValues(state, {'stand/fluorescence_cube': 'EMP_BF'})


def test_port_only_startup_restore_does_not_modify_remembered_cube(controller, mock_manager):
    result = controller.applySetupModeState(
        {'portSide': 'Right', 'lastSelectedFluoCubeName': 'DAPI'},
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE,
        selectedItems=['stand/port'],
    )
    assert result == []
    assert controller._current_port_side == 'Right'
    assert controller._last_selected_fluo_cube_name == 'FITC'
    mock_manager.setCube.assert_not_called()


# Direct scripting API: the same cube-only path, without a Setup Mode load.

def test_cube_api_exports_use_ui_thread():
    for name in ('getLeicaCubeNames', 'getLeicaCube', 'setLeicaCube'):
        method = getattr(LeicaStandController, name)
        assert method._APIExport and method._APIRunOnUIThread


def test_cube_api_getters_are_cached_and_exclude_brightfield(controller, mock_manager):
    assert controller.getLeicaCubeNames() == ['DAPI', 'FITC']
    assert controller.getLeicaCube() == 'FITC'
    controller._current_mode = 'CS'
    assert controller.getLeicaCube() == 'FITC'
    assert not mock_manager.mock_calls
    del controller._cube_slot_to_name
    assert controller.getLeicaCubeNames() == []
    assert controller.getLeicaCube() is None


@pytest.mark.parametrize('shutter_on', [True, False])
def test_cube_api_waits_and_preserves_port_mode_and_shutter(controller, mock_manager, shutter_on):
    from imswitch.imcontrol.model.workflows.leica_settling_preferences import LeicaSettlingPreferences

    controller._current_port_side = 'Right'
    controller._settling = LeicaSettlingPreferences(delay_ms=1250)
    mock_manager.getILshutter.return_value = int(shutter_on)
    events = _hardware_events(mock_manager)
    controller._sleepPumpingEvents = lambda seconds: events.append(('wait', seconds))
    controller.setLeicaCube('DAPI')
    expected = [('setCube', 1), ('wait', 1.25)]
    if shutter_on:
        expected.append(('setILshutter', 1))
    assert events == expected
    assert controller.getLeicaCube() == 'DAPI'
    assert controller._current_port_side == 'Right'
    assert controller._current_mode == 'FLUO'
    controller._widget.setCurrentCube.assert_called_once_with('DAPI')
    mock_manager.getCube.assert_not_called()


@pytest.mark.parametrize('name', ['unknown', 'EMP_BF'])
def test_cube_api_rejects_invalid_names(controller, mock_manager, name):
    with pytest.raises(ValueError, match='Unknown fluorescence cube'):
        controller.setLeicaCube(name)
    mock_manager.setCube.assert_not_called()


@pytest.mark.parametrize('condition', ['CS', 'disconnected', 'no_manager'])
def test_cube_api_refuses_unavailable_stand_or_wrong_mode(controller, mock_manager, condition):
    if condition == 'CS':
        controller._current_mode = 'CS'
    elif condition == 'disconnected':
        mock_manager.isConnected.return_value = False
    else:
        controller._manager = None
    with pytest.raises(RuntimeError, match='FLUO|not connected'):
        controller.setLeicaCube('DAPI')
    mock_manager.setCube.assert_not_called()
    assert controller.getLeicaCube() == 'FITC'


@pytest.mark.parametrize('method', ['setCube', 'setILshutter'])
def test_cube_api_propagates_hardware_failure(controller, mock_manager, method):
    mock_manager.getILshutter.return_value = 1
    getattr(mock_manager, method).side_effect = RuntimeError('hardware failure')
    with pytest.raises(RuntimeError, match='hardware failure'):
        controller.setLeicaCube('DAPI')


def test_cube_api_reports_superseded_settling(controller, mock_manager):
    controller._sleepPumpingEvents = lambda _: controller._cancelPendingSettling()
    with pytest.raises(RuntimeError, match='superseded'):
        controller.setLeicaCube('DAPI')
    mock_manager.setILshutter.assert_not_called()



def test_disconnected_stand_whole_and_granular_share_failure_identity(controller, mock_manager):
    from imswitch.imcontrol.controller.setup_mode_apply_refusal import ComponentStateRefusal
    mock_manager.isConnected.return_value = False
    state = {'mode': 'FLUO', 'lastSelectedFluoCubeName': 'DAPI', 'portSide': 'Left'}
    whole = controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    granular = controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
                                               selectedItems=['stand/port'])
    assert isinstance(whole[0], ComponentStateRefusal)
    assert granular.failed
    assert whole[0].suppressionKey('LeicaStand') == granular.failures[0].suppressionKey('LeicaStand')
