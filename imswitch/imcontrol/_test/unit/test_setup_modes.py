import importlib.util
import sys
import types

import pytest
from pathlib import Path


class DummySetupModeController:
    """Mock controller implementing StatefulComponentMixin interface."""
    
    def __init__(
        self,
        name,
        state,
        calls,
        setupModeApplyPriority=None,
        setupModeHardwareCritical=False,
        setupModeDisplayName=None,
    ):
        self.componentName = name
        self.stateSchemaVersion = 1
        self.legacyStateNames = ()
        if setupModeApplyPriority is not None:
            self.setupModeApplyPriority = setupModeApplyPriority
        self.setupModeHardwareCritical = setupModeHardwareCritical
        self.setupModeDisplayName = setupModeDisplayName
        self.state = state
        self.calls = calls

    def getComponentState(self):
        return dict(self.state)

    def applyComponentState(self, state, *, applyMode):
        self.calls.append(self.componentName)
        self.state = dict(state)
        return []
    
    def describeComponentState(self, state):
        return [f"{self.componentName}: {state}"]
    
    def getComponentStateHazards(self, state, *, applyMode, context=None):
        return []


class RaisingSetupModeController(DummySetupModeController):
    """DummySetupModeController whose applyComponentState raises (catastrophic)."""

    def applyComponentState(self, state, *, applyMode):
        self.calls.append(self.componentName)
        raise RuntimeError("boom")


class WarningSetupModeController(DummySetupModeController):
    """DummySetupModeController whose applyComponentState returns warnings."""

    def __init__(self, name, state, calls, warnings):
        super().__init__(name, state, calls)
        self.warnings = list(warnings)

    def applyComponentState(self, state, *, applyMode):
        self.calls.append(self.componentName)
        self.state = dict(state)
        return list(self.warnings)


class GranularSetupModeController(DummySetupModeController):
    """Dummy component exposing stable semantic setup-mode items."""

    def __init__(self, name, state, calls, item_ids):
        super().__init__(name, state, calls)
        self.item_ids = list(item_ids)
        self.partial_applies = []

    def getSetupModeStateItems(self):
        return [
            {
                "id": item_id,
                "label": item_id.replace("_", " ").title(),
                "editor": {"kind": "float"},
            }
            for item_id in self.item_ids
        ]

    def selectSetupModeStateItems(
        self, state, *, selectedItems, previousState=None
    ):
        return {item_id: state[item_id] for item_id in selectedItems if item_id in state}

    def applySetupModeState(self, state, *, applyMode, selectedItems=None):
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        self.calls.append(self.componentName)
        self.partial_applies.append(list(selectedItems))
        for item_id in selectedItems:
            if item_id in state:
                self.state[item_id] = state[item_id]
        return []

    def mergeSetupModeState(
        self, oldState, candidateState, *, selectedParts=None
    ):
        merged = dict(oldState or {})
        for item_id in selectedParts or candidateState.keys():
            if item_id in candidateState:
                merged[item_id] = candidateState[item_id]
        return merged

    def getSetupModeStateItemValues(self, state):
        return {item_id: state[item_id] for item_id in self.item_ids if item_id in state}

    def patchSetupModeStateItemValues(self, state, values):
        patched = dict(state or {})
        for item_id, value in values.items():
            if item_id not in self.item_ids:
                raise ValueError(f"unknown item {item_id}")
            patched[item_id] = value
        return patched


class UnsupportedController:
    pass


class DummyWidgetStatePersistence:
    """Mock registry for component state snapshot/apply and describe/hazard APIs."""
    
    def __init__(self):
        self._controllers = {}
        self._components = {}
    
    def register(self, name, controller):
        """Register a controller for state persistence."""
        self._controllers[name] = controller
        # Don't automatically add to _components - let tests explicitly register
        # custom describe/hazard functions if needed
    
    def register_component(self, name, describe_fn, hazard_fn):
        """Register component handlers (legacy test helper)."""
        self._components[name] = {
            "describe": describe_fn,
            "hazard": hazard_fn,
        }
    
    def isRegistered(self, component_name):
        """Check if component is registered."""
        return component_name in self._controllers or component_name in self._components
    
    def snapshotComponent(self, component_name):
        """Snapshot a component's state."""
        controller = self._controllers.get(component_name)
        if controller is None:
            return None
        if hasattr(controller, 'getComponentState'):
            return controller.getComponentState()
        return None
    
    def applyComponentState(self, component_name, state, apply_mode):
        """Apply state to a component."""
        controller = self._controllers.get(component_name)
        if controller is None:
            return []
        if hasattr(controller, 'applyComponentState'):
            return controller.applyComponentState(state, applyMode=apply_mode)
        return []
    
    def describeComponentState(self, component_name, state):
        """Delegate to component's describe function."""
        # Prefer custom component registration over controller registration
        if component_name in self._components:
            return self._components[component_name]["describe"](state)
        # Fall back to controller method if available
        controller = self._controllers.get(component_name)
        if controller and hasattr(controller, 'describeComponentState'):
            return controller.describeComponentState(state)
        return [f"  {component_name}: no description available"]
    
    def getComponentStateHazards(self, component_name, state, apply_mode, context=None):
        """Delegate to component's hazard function."""
        # Prefer custom component registration over controller registration
        if component_name in self._components:
            return self._components[component_name]["hazard"](state, apply_mode, context or {})
        # Fall back to controller method if available
        controller = self._controllers.get(component_name)
        if controller and hasattr(controller, 'getComponentStateHazards'):
            return controller.getComponentStateHazards(state, applyMode=apply_mode, context=context)
        return []


def make_controller(tmp_path, monkeypatch, controllers, state_registry=None):
    setup_mode_module, setup_mode_mixin = load_setup_mode_module(monkeypatch)

    for controller in controllers.values():
        if isinstance(controller, DummySetupModeController):
            baseClass = type(controller)
            controller.__class__ = type(
                f"ModeAware{baseClass.__name__}",
                (baseClass, setup_mode_mixin),
                {}
            )

    dirtools = setup_mode_module.dirtools
    monkeypatch.setattr(dirtools.UserFileDirs, "Root", str(tmp_path))
    
    # Create a registry if not provided and register all controllers
    if state_registry is None:
        state_registry = DummyWidgetStatePersistence()
    
    # Register all controllers with the registry
    for name, controller in controllers.items():
        if hasattr(controller, 'getComponentState'):
            state_registry.register(name, controller)
    
    # Set the registry instance
    model_module = setup_mode_module.model
    model_module._RegistryRef.instance = state_registry
    
    mode_controller = setup_mode_module.SetupModeController(controllers)
    return mode_controller


def load_setup_mode_module(monkeypatch):
    from enum import Enum
    
    controller_dir = Path(__file__).resolve().parents[2] / "controller"
    package_name = "imswitch.imcontrol.controller"

    package_module = types.ModuleType(package_name)
    package_module.__path__ = [str(controller_dir)]
    monkeypatch.setitem(sys.modules, package_name, package_module)

    class ComponentStateApplyMode(Enum):
        """Distinguishes passive UI restore from active hardware application."""
        STARTUP_RESTORE = "startup_restore"
        SETUP_MODE_APPLY = "setup_mode_apply"

    class StatefulComponentMixin:
        def getSetupModeStateItems(self):
            return []

        def selectSetupModeStateItems(
            self, state, *, selectedItems, previousState=None
        ):
            raise NotImplementedError

        def applySetupModeState(
            self, state, *, applyMode, selectedItems=None
        ):
            if selectedItems is None:
                return self.applyComponentState(state, applyMode=applyMode)
            raise NotImplementedError

        def getSetupModeStateItemValues(self, state):
            return {}

        def patchSetupModeStateItemValues(self, state, values):
            raise NotImplementedError

        def getSetupModeCaptureOptions(self, previousState=None):
            return None

        def getSetupModeUpdateCaptureOptions(self, previousState=None):
            return self.getSetupModeCaptureOptions(previousState)

        def prepareSetupModeState(
            self, fullState, *, captureOptions=None, previousState=None
        ):
            return fullState

        def describeSetupModeUpdate(self, oldState, candidateState):
            oldLines = self.describeComponentState(oldState or {}) if oldState else []
            newLines = (
                self.describeComponentState(candidateState or {})
                if candidateState is not None else []
            )
            lines = [f'- {line}' for line in oldLines if line not in newLines]
            lines += [f'+ {line}' for line in newLines if line not in oldLines]
            return {
                'changed': oldState != candidateState,
                'lines': lines,
                'sections': [],
                'notice': None,
            }

        def mergeSetupModeState(
            self, oldState, candidateState, *, selectedParts=None
        ):
            return candidateState

    class SetupModeApplyPriority:
        DETECTOR_SETTINGS = 100
        SCAN = 200
        MULTI_SPATIAL_LIGHT_MODULATOR = 300
        SPATIAL_LIGHT_MODULATOR = 310
        MICROSCOPE_STAND = 400
        BEAM_PATH = 410
        EXCITATION = 500
        DEFAULT = 1000

    basecontrollers_module = types.ModuleType(f"{package_name}.basecontrollers")
    basecontrollers_module.StatefulComponentMixin = StatefulComponentMixin
    basecontrollers_module.ComponentStateApplyMode = ComponentStateApplyMode
    basecontrollers_module.SetupModeApplyPriority = SetupModeApplyPriority
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class SetupModeComponentApplyResult:
        warnings: tuple[str, ...] = ()
        failed: bool = False
        failureReason: str = ''

    basecontrollers_module.SetupModeComponentApplyResult = SetupModeComponentApplyResult
    monkeypatch.setitem(sys.modules, f"{package_name}.basecontrollers", basecontrollers_module)

    # Create a minimal model module for getWidgetStatePersistence
    # This must be done BEFORE loading SetupModeController since it imports from model
    model_module = types.ModuleType("imswitch.imcontrol.model")
    
    # Create a mutable reference that can be updated later
    class _RegistryRef:
        instance = None
    
    def get_widget_state_persistence():
        return _RegistryRef.instance
    
    model_module.getWidgetStatePersistence = get_widget_state_persistence
    model_module._RegistryRef = _RegistryRef
    monkeypatch.setitem(sys.modules, "imswitch.imcontrol.model", model_module)

    spec = importlib.util.spec_from_file_location(
        f"{package_name}.SetupModeController",
        controller_dir / "SetupModeController.py"
    )
    setup_mode_module = importlib.util.module_from_spec(spec)
    setup_mode_module.model = model_module  # Make it accessible to make_controller
    monkeypatch.setitem(sys.modules, spec.name, setup_mode_module)
    spec.loader.exec_module(setup_mode_module)

    return setup_mode_module, StatefulComponentMixin


def test_setup_mode_roundtrip(tmp_path, monkeypatch):
    calls = []
    laser = DummySetupModeController("Laser", {"power": 10}, calls)
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "Laser": laser,
            "Unsupported": UnsupportedController(),
        }
    )

    result = setup_modes.saveSetupMode(
        "test mode",
        componentNames=["Laser", "Unsupported"],
        description="laser only",
        shortcut="F3"
    )

    assert result["warnings"] == ['Setup mode component "Unsupported" is not available.']
    assert result["mode"]["includedComponents"] == ["Laser"]
    assert result["mode"]["description"] == "laser only"
    assert result["mode"]["shortcut"] == "F3"
    assert setup_modes.listSetupModes() == ["test mode"]

    laser.state = {"power": 0}
    warnings = setup_modes.loadSetupMode("test mode")

    assert warnings == []
    assert laser.state == {"power": 10}
    assert calls == ["Laser"]
    assert setup_modes.getLastAppliedModeName() == "test mode"


def test_setup_mode_metadata_rename_duplicate(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "Laser": DummySetupModeController("Laser", {"power": 10}, calls),
        }
    )

    setup_modes.saveSetupMode(
        "original",
        componentNames=["Laser"],
        description="starting point",
        shortcut="F3"
    )

    updated = setup_modes.updateSetupModeMetadata(
        "original", description="updated", shortcut=""
    )
    assert updated["description"] == "updated"
    assert updated["shortcut"] is None

    renamed = setup_modes.renameSetupMode("original", "renamed")
    assert renamed["name"] == "renamed"
    assert setup_modes.listSetupModes() == ["renamed"]

    duplicate = setup_modes.duplicateSetupMode("renamed", "copy", shortcut="F4")
    assert duplicate["name"] == "copy"
    assert duplicate["description"] == "updated"
    assert duplicate["shortcut"] == "F4"
    assert setup_modes.listSetupModes() == ["copy", "renamed"]


def test_setup_mode_apply_order(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "Laser": DummySetupModeController(
                "Laser", {"enabled": True}, calls, setupModeApplyPriority=500
            ),
            "Scan": DummySetupModeController(
                "Scan", {"size": 1}, calls, setupModeApplyPriority=200
            ),
            "SLM": DummySetupModeController(
                "SLM", {"pattern": "single"}, calls, setupModeApplyPriority=310
            ),
            "SLMs": DummySetupModeController(
                "SLMs", {"pattern": "multi"}, calls, setupModeApplyPriority=300
            ),
            "Settings": DummySetupModeController(
                "Settings", {"roi": [0, 0, 10, 10]}, calls,
                setupModeApplyPriority=100,
            ),
        }
    )

    setup_modes.saveSetupMode(
        "ordered",
        componentNames=["Laser", "SLM", "Scan", "Settings", "SLMs"],
    )
    setup_modes.loadSetupMode("ordered")

    assert calls == ["Settings", "Scan", "SLMs", "SLM", "Laser"]


def test_setup_mode_apply_order_uses_declared_priority_for_new_stand(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "Laser": DummySetupModeController(
                "Laser", {"enabled": True}, calls, setupModeApplyPriority=500
            ),
            "BeamPathSelector": DummySetupModeController(
                "BeamPathSelector", {"state": 1}, calls, setupModeApplyPriority=410
            ),
            "OlympusStand": DummySetupModeController(
                "OlympusStand", {"mode": "FLUO"}, calls, setupModeApplyPriority=400
            ),
        }
    )

    setup_modes.saveSetupMode(
        "metadata ordered",
        componentNames=["Laser", "BeamPathSelector", "OlympusStand"],
    )
    setup_modes.loadSetupMode("metadata ordered")

    assert calls == ["OlympusStand", "BeamPathSelector", "Laser"]


def test_setup_mode_hardware_criticality_uses_component_metadata(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "OlympusStand": DummySetupModeController(
                "OlympusStand",
                {"mode": "FLUO"},
                calls,
                setupModeHardwareCritical=True,
            ),
            "Settings": DummySetupModeController("Settings", {"roi": [0, 0, 10, 10]}, calls),
        },
    )

    assert setup_modes.isSetupModeHardwareCritical("OlympusStand") is True
    assert setup_modes.isSetupModeHardwareCritical("Settings") is False
    assert setup_modes.isSetupModeHardwareCritical("MissingComponent") is False


def test_setup_mode_component_label_uses_component_metadata(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "OlympusStand": DummySetupModeController(
                "OlympusStand",
                {"mode": "FLUO"},
                calls,
                setupModeDisplayName="Olympus stand",
            ),
            "BeamPathSelector": DummySetupModeController(
                "BeamPathSelector",
                {"state": 1},
                calls,
            ),
        },
    )

    assert setup_modes.getSetupModeComponentLabel("OlympusStand") == "Olympus stand"
    assert setup_modes.getSetupModeComponentLabel("BeamPathSelector") == "BeamPathSelector"
    assert setup_modes.getSetupModeComponentLabel("MissingComponent") == "MissingComponent"


def test_describe_mode_component(tmp_path, monkeypatch):
    """Test describeModeComponent delegator."""
    registry = DummyWidgetStatePersistence()
    registry.register_component(
        "Laser",
        describe_fn=lambda state: [
            f"  power: {state.get('power')}",
            f"  enabled: {state.get('enabled')}"
        ],
        hazard_fn=lambda state, mode, ctx: []
    )
    
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {"Laser": DummySetupModeController("Laser", {"power": 100, "enabled": True}, [])},
        state_registry=registry
    )
    
    description = setup_modes.describeModeComponent("Laser", {"power": 100, "enabled": True})
    assert description == ["  power: 100", "  enabled: True"]


def test_get_mode_hazards_high_laser_power(tmp_path, monkeypatch):
    """Test getModeHazards returns high_laser_power hazard above threshold."""
    from enum import Enum
    
    class ComponentStateApplyMode(Enum):
        STARTUP_RESTORE = "startup_restore"
        SETUP_MODE_APPLY = "setup_mode_apply"
    
    def laser_hazard_fn(state, apply_mode, context):
        """Mock laser hazard function."""
        hazards = []
        threshold = context.get("laserPowerThresholdMw", 100)
        
        if apply_mode == ComponentStateApplyMode.STARTUP_RESTORE:
            return []
        
        lasers = state.get("lasers", {})
        for laser_name, laser_state in lasers.items():
            if not laser_state.get("enabled"):
                continue
            power = laser_state.get("value", 0)
            if power > threshold:
                hazards.append({
                    "kind": "high_laser_power",
                    "componentName": "Laser",
                    "details": {
                        "laserName": laser_name,
                        "value": power,
                        "units": "mW",
                    }
                })
        return hazards
    
    registry = DummyWidgetStatePersistence()
    registry.register_component(
        "Laser",
        describe_fn=lambda state: ["  lasers configured"],
        hazard_fn=laser_hazard_fn
    )
    
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {"Laser": DummySetupModeController("Laser", {}, [])},
        state_registry=registry
    )
    
    # Test high power above threshold
    high_power_state = {
        "Laser": {
            "lasers": {
                "488nm": {"enabled": True, "value": 200},
            }
        }
    }
    hazards = setup_modes.getModeHazards(
        high_power_state,
        ComponentStateApplyMode.SETUP_MODE_APPLY,
        context={"laserPowerThresholdMw": 100}
    )
    assert len(hazards) == 1
    assert hazards[0]["kind"] == "high_laser_power"
    assert hazards[0]["details"]["laserName"] == "488nm"
    assert hazards[0]["details"]["value"] == 200
    
    # Test below threshold
    low_power_state = {
        "Laser": {
            "lasers": {
                "488nm": {"enabled": True, "value": 50},
            }
        }
    }
    hazards = setup_modes.getModeHazards(
        low_power_state,
        ComponentStateApplyMode.SETUP_MODE_APPLY,
        context={"laserPowerThresholdMw": 100}
    )
    assert len(hazards) == 0
    
    # Test STARTUP_RESTORE mode returns no hazards
    hazards = setup_modes.getModeHazards(
        high_power_state,
        ComponentStateApplyMode.STARTUP_RESTORE,
        context={"laserPowerThresholdMw": 100}
    )
    assert len(hazards) == 0


def test_diff_mode_components(tmp_path, monkeypatch):
    """Test diffModeComponents delegator."""
    registry = DummyWidgetStatePersistence()
    registry.register_component(
        "Laser",
        describe_fn=lambda state: [f"  power: {state.get('power', 0)}"],
        hazard_fn=lambda state, mode, ctx: []
    )
    registry.register_component(
        "Scan",
        describe_fn=lambda state: [f"  size: {state.get('size', 0)}"],
        hazard_fn=lambda state, mode, ctx: []
    )
    
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "Laser": DummySetupModeController("Laser", {}, []),
            "Scan": DummySetupModeController("Scan", {}, []),
        },
        state_registry=registry
    )
    
    old_state = {
        "Laser": {"power": 100},
        "Scan": {"size": 10},
    }
    new_state = {
        "Laser": {"power": 200},
        "Scan": {"size": 10},
    }
    
    diff = setup_modes.diffModeComponents(old_state, new_state)

    # Laser changed
    assert "Laser" in diff
    assert len(diff["Laser"]) > 0

    # Scan unchanged (should not be in diff or empty)
    assert "Scan" not in diff or len(diff["Scan"]) == 0


def test_apply_setup_mode_outcome_and_loadsetupmode_parity(tmp_path, monkeypatch):
    """applySetupMode records failedComponents on the apply-exception path while
    loadSetupMode returns the identical warnings list (plan §2 failure contract)."""
    calls = []
    flip = RaisingSetupModeController("FlipMirror", {"position": 1}, calls)
    laser = DummySetupModeController("Laser", {"power": 10}, calls)
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "FlipMirror": flip,
            "Laser": laser,
        }
    )

    setup_modes.saveSetupMode("danger", componentNames=["FlipMirror", "Laser"])

    outcome = setup_modes.applySetupMode("danger")

    # FlipMirror raised -> recorded as a failed component and surfaced as a warning.
    assert outcome.failedComponents == ["FlipMirror"]
    assert outcome.warningComponents == []
    assert any('Failed to apply "FlipMirror"' in w for w in outcome.warnings)
    assert setup_modes.getLastAppliedModeName() is None
    # Laser applied fine -> not a failed component.
    assert "Laser" not in outcome.failedComponents

    # loadSetupMode is a thin wrapper: identical warnings, in the same order.
    warnings = setup_modes.loadSetupMode("danger")
    assert warnings == outcome.warnings


def test_apply_setup_mode_records_warning_components_and_does_not_mark_active(tmp_path, monkeypatch):
    calls = []
    flip = WarningSetupModeController(
        "FlipMirror",
        {"position": 1},
        calls,
        ['Failed to move flip mirror "detector" to state 1.'],
    )
    laser = DummySetupModeController("Laser", {"power": 10}, calls)
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "FlipMirror": flip,
            "Laser": laser,
        }
    )

    setup_modes.saveSetupMode("warning", componentNames=["FlipMirror", "Laser"])
    setup_modes.saveSetupMode("clean", componentNames=["Laser"])

    clean_outcome = setup_modes.applySetupMode("clean")
    assert clean_outcome.warnings == []
    assert setup_modes.getLastAppliedModeName() == "clean"

    outcome = setup_modes.applySetupMode("warning")

    assert outcome.failedComponents == []
    assert outcome.warningComponents == ["FlipMirror"]
    assert any('FlipMirror: Failed to move flip mirror' in w for w in outcome.warnings)
    assert setup_modes.getLastAppliedModeName() is None


def test_update_runtime_snapshot_is_reused_without_second_registry_read(tmp_path, monkeypatch):
    calls = []
    component = DummySetupModeController("Laser", {"power": 10}, calls)
    registry = DummyWidgetStatePersistence()
    snapshot_calls = {"count": 0}
    original_snapshot = registry.snapshotComponent

    def counting_snapshot(name):
        snapshot_calls["count"] += 1
        return original_snapshot(name)

    registry.snapshotComponent = counting_snapshot
    setup_modes = make_controller(
        tmp_path, monkeypatch, {"Laser": component}, state_registry=registry
    )

    runtime = setup_modes.snapshotSetupModeRuntimeState(["Laser"])
    first = setup_modes.prepareSetupModeStateSnapshot(runtime)
    second = setup_modes.prepareSetupModeStateSnapshot(runtime)

    assert snapshot_calls["count"] == 1
    assert first["state"] == second["state"] == {"Laser": {"power": 10}}


def test_save_setup_mode_from_state_does_not_snapshot_hardware(tmp_path, monkeypatch):
    calls = []
    component = DummySetupModeController("Laser", {"power": 10}, calls)
    registry = DummyWidgetStatePersistence()
    snapshot_calls = {"count": 0}
    original_snapshot = registry.snapshotComponent

    def counting_snapshot(name):
        snapshot_calls["count"] += 1
        return original_snapshot(name)

    registry.snapshotComponent = counting_snapshot
    setup_modes = make_controller(
        tmp_path, monkeypatch, {"Laser": component}, state_registry=registry
    )
    setup_modes.saveSetupMode("mode", componentNames=["Laser"], description="keep", shortcut="F3")
    assert snapshot_calls["count"] == 1

    result = setup_modes.saveSetupModeFromState(
        "mode", {"Laser": {"power": 25}}, includedComponents=["Laser"]
    )

    assert snapshot_calls["count"] == 1
    assert result["mode"]["state"]["Laser"] == {"power": 25}
    assert result["mode"]["description"] == "keep"
    assert result["mode"]["shortcut"] == "F3"


def test_structured_diff_preserves_component_description_order(tmp_path, monkeypatch):
    calls = []
    component = DummySetupModeController("Laser", {"power": 10}, calls)
    setup_modes = make_controller(tmp_path, monkeypatch, {"Laser": component})

    diff = setup_modes.diffModeComponentsStructured(
        {"Laser": {"power": 10}}, {"Laser": {"power": 20}}
    )["Laser"]

    assert diff["changed"] is True
    assert diff["lines"] == [
        "- Laser: {'power': 10}",
        "+ Laser: {'power': 20}",
    ]


def test_save_from_state_preserves_inactive_component_payloads(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "Scan": DummySetupModeController("Scan", {"step": 1}, calls),
            "Laser": DummySetupModeController("Laser", {"power": 80}, calls),
        },
    )

    result = setup_modes.saveSetupModeFromState(
        "mode",
        {
            "Scan": {"step": 2},
            "Laser": {"power": 80},
        },
        includedComponents=["Scan"],
    )

    assert result["mode"]["includedComponents"] == ["Scan"]
    assert result["mode"]["state"] == {
        "Scan": {"step": 2},
        "Laser": {"power": 80},
    }


def test_set_included_components_is_non_destructive_and_allows_empty(tmp_path, monkeypatch):
    calls = []
    scan = DummySetupModeController("Scan", {"step": 1}, calls)
    laser = DummySetupModeController("Laser", {"power": 80}, calls)
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {"Scan": scan, "Laser": laser},
    )
    setup_modes.saveSetupModeFromState(
        "mode",
        {"Scan": {"step": 1}, "Laser": {"power": 80}},
        includedComponents=["Scan", "Laser"],
    )

    mode = setup_modes.setSetupModeIncludedComponents("mode", ["Scan"])
    assert mode["includedComponents"] == ["Scan"]
    assert set(mode["state"]) == {"Scan", "Laser"}

    mode = setup_modes.setSetupModeIncludedComponents("mode", [])
    assert mode["includedComponents"] == []
    assert set(mode["state"]) == {"Scan", "Laser"}

    # Re-enabling a dormant component must restore the original remembered state.
    laser.state = {"power": 0}
    setup_modes.setSetupModeIncludedComponents("mode", ["Laser"])
    setup_modes.loadSetupMode("mode")
    assert laser.state == {"power": 80}

    try:
        setup_modes.setSetupModeIncludedComponents("mode", ["Missing"])
    except ValueError as exc:
        assert '"Missing"' in str(exc)
    else:
        raise AssertionError("Including a component without saved state must fail")


def test_full_apply_respects_explicit_empty_but_legacy_missing_field_applies_all(
    tmp_path, monkeypatch
):
    calls = []
    laser = DummySetupModeController("Laser", {"power": 0}, calls)
    setup_modes = make_controller(tmp_path, monkeypatch, {"Laser": laser})
    setup_modes.saveSetupModeFromState(
        "mode", {"Laser": {"power": 25}}, includedComponents=[]
    )

    warnings = setup_modes.loadSetupMode("mode")
    assert warnings == []
    assert calls == []
    assert laser.state == {"power": 0}

    legacy_mode = setup_modes.getSetupMode("mode")
    legacy_mode.pop("includedComponents")
    setup_modes._writeMode(legacy_mode)

    warnings = setup_modes.loadSetupMode("mode")
    assert warnings == []
    assert calls == ["Laser"]
    assert laser.state == {"power": 25}


def test_replace_component_state_preserves_inactive_membership(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "Scan": DummySetupModeController("Scan", {"step": 1}, calls),
            "Laser": DummySetupModeController("Laser", {"preset": "3D"}, calls),
        },
    )
    setup_modes.saveSetupModeFromState(
        "mode",
        {"Scan": {"step": 1}, "Laser": {"preset": "3D"}},
        includedComponents=["Scan"],
    )

    mode = setup_modes.replaceSetupModeComponentState(
        "mode", "Laser", {"preset": "3D optimized"}
    )

    assert mode["includedComponents"] == ["Scan"]
    assert mode["state"]["Laser"] == {"preset": "3D optimized"}


def test_saved_mode_hazards_ignore_inactive_components(tmp_path, monkeypatch):
    from enum import Enum

    class ComponentStateApplyMode(Enum):
        SETUP_MODE_APPLY = "setup_mode_apply"

    def laser_hazard_fn(state, apply_mode, context):
        power = state.get("power", 0)
        if state.get("enabled") and power > context.get("laserPowerThresholdMw", 100):
            return [{
                "kind": "high_laser_power",
                "details": {"laserName": "488", "value": power, "units": "mW"},
            }]
        return []

    registry = DummyWidgetStatePersistence()
    registry.register_component(
        "Laser",
        describe_fn=lambda state: [],
        hazard_fn=laser_hazard_fn,
    )
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {"Laser": DummySetupModeController("Laser", {}, [])},
        state_registry=registry,
    )
    setup_modes.saveSetupModeFromState(
        "mode",
        {"Laser": {"enabled": True, "power": 200}},
        includedComponents=[],
    )

    hazards = setup_modes.getSetupModeHazards(
        "mode",
        ComponentStateApplyMode.SETUP_MODE_APPLY,
        context={"laserPowerThresholdMw": 100},
    )
    assert hazards == []

    setup_modes.setSetupModeIncludedComponents("mode", ["Laser"])
    hazards = setup_modes.getSetupModeHazards(
        "mode",
        ComponentStateApplyMode.SETUP_MODE_APPLY,
        context={"laserPowerThresholdMw": 100},
    )
    assert len(hazards) == 1
    assert hazards[0]["details"]["value"] == 200


def test_duplicate_preserves_inactive_component_membership(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {
            "Scan": DummySetupModeController("Scan", {"step": 1}, calls),
            "Laser": DummySetupModeController("Laser", {"power": 80}, calls),
        },
    )
    setup_modes.saveSetupModeFromState(
        "source",
        {"Scan": {"step": 1}, "Laser": {"power": 80}},
        includedComponents=["Scan"],
    )

    duplicate = setup_modes.duplicateSetupMode("source", "copy")

    assert duplicate["includedComponents"] == ["Scan"]
    assert duplicate["state"] == {
        "Scan": {"step": 1},
        "Laser": {"power": 80},
    }


def test_setup_mode_groups_default_and_persistence(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {"Laser": DummySetupModeController("Laser", {"power": 10}, calls)},
    )

    assert setup_modes.listSetupModeGroups() == [{
        "id": "general",
        "label": "Mode",
        "order": 0,
        "showInCompactWidget": True,
    }]

    plane_group = setup_modes.createSetupModeGroup("Observation plane")
    assert plane_group["id"] == "observation_plane"
    assert [group["label"] for group in setup_modes.listSetupModeGroups()] == [
        "Mode", "Observation plane"
    ]

    setup_modes.updateSetupModeGroup(
        "observation_plane", label="Plane", showInCompactWidget=False
    )
    groups = setup_modes.listSetupModeGroups()
    assert groups[1]["label"] == "Plane"
    assert groups[1]["showInCompactWidget"] is False


def test_legacy_v1_mode_is_read_as_general_without_rewriting(tmp_path, monkeypatch):
    import json

    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {"Laser": DummySetupModeController("Laser", {"power": 10}, calls)},
    )
    mode_path = Path(setup_modes.getSetupModeStorageDir()) / "legacy.json"
    legacy_payload = {
        "schemaVersion": 1,
        "name": "legacy",
        "state": {"Laser": {"power": 3}},
    }
    mode_path.write_text(json.dumps(legacy_payload), encoding="utf-8")

    loaded = setup_modes.getSetupMode("legacy")
    assert loaded["schemaVersion"] == 2
    assert loaded["groupId"] == "general"
    assert json.loads(mode_path.read_text(encoding="utf-8"))["schemaVersion"] == 1


def test_grouped_setup_modes_keep_independent_active_markers(tmp_path, monkeypatch):
    calls = []
    laser = DummySetupModeController("Laser", {"power": 10}, calls)
    setup_modes = make_controller(tmp_path, monkeypatch, {"Laser": laser})
    setup_modes.createSetupModeGroup("Observation plane")

    setup_modes.saveSetupMode("Imaging", componentNames=["Laser"])
    laser.state = {"power": 20}
    setup_modes.saveSetupMode(
        "Intermediate",
        componentNames=["Laser"],
        groupId="observation_plane",
    )

    setup_modes.loadSetupMode("Imaging")
    setup_modes.loadSetupMode("Intermediate")

    # Both groups own the *same entire Laser* component. The latest apply
    # necessarily changes Imaging's value; it must not remain falsely applied.
    assert setup_modes.getLastAppliedModeName() is None
    assert setup_modes.getLastAppliedModeNames() == {
        "observation_plane": "Intermediate",
    }
    assert setup_modes.getSetupModeSelectionStatuses() == {
        "general": "modified", "observation_plane": "applied",
    }

    laser.state = {"power": 30}
    setup_modes.saveSetupMode(
        "Intermediate 2", componentNames=["Laser"], groupId="observation_plane"
    )
    setup_modes.loadSetupMode("Intermediate 2")
    assert setup_modes.getLastAppliedModeNames() == {
        "observation_plane": "Intermediate 2",
    }



def test_nonempty_setup_mode_group_cannot_be_deleted(tmp_path, monkeypatch):
    calls = []
    setup_modes = make_controller(
        tmp_path,
        monkeypatch,
        {"Laser": DummySetupModeController("Laser", {"power": 10}, calls)},
    )
    setup_modes.createSetupModeGroup("Observation plane")
    setup_modes.saveSetupMode(
        "Intermediate", componentNames=["Laser"], groupId="observation_plane"
    )

    with pytest.raises(ValueError, match="still contains presets"):
        setup_modes.deleteSetupModeGroup("observation_plane")

    setup_modes.deleteSetupMode("Intermediate")
    setup_modes.deleteSetupModeGroup("observation_plane")
    assert [group["id"] for group in setup_modes.listSetupModeGroups()] == ["general"]


def test_group_ownership_defaults_to_inferred_all_settings(tmp_path, monkeypatch):
    calls = []
    laser = DummySetupModeController("Laser", {"power": 10}, calls)
    setup_modes = make_controller(tmp_path, monkeypatch, {"Laser": laser})

    setup_modes.saveSetupMode("Imaging", componentNames=["Laser"])

    assert setup_modes.isSetupModeGroupOwnershipExplicit("general") is False
    assert setup_modes.getSetupModeGroupOwnership("general") == {
        "Laser": {"kind": "all"}
    }
    controls = setup_modes.getSetupModeGroupControlOptions("general")
    assert controls["components"][0]["scope"] == {"kind": "all"}
    assert controls["components"][0]["items"] == []


def test_granular_group_captures_and_applies_only_owned_items(tmp_path, monkeypatch):
    calls = []
    optics = GranularSetupModeController(
        "Optics",
        {"plane_mirror": 0, "mode_mirror": 0, "focal_length": 100.0},
        calls,
        ["plane_mirror", "mode_mirror", "focal_length"],
    )
    setup_modes = make_controller(tmp_path, monkeypatch, {"Optics": optics})
    setup_modes.createSetupModeGroup("Observation plane")
    setup_modes.setSetupModeGroupOwnership(
        "observation_plane",
        {
            "Optics": {
                "kind": "items",
                "items": ["plane_mirror", "focal_length"],
            }
        },
    )

    setup_modes.saveSetupMode(
        "Intermediate",
        componentNames=["Optics"],
        groupId="observation_plane",
    )
    saved = setup_modes.getSetupMode("Intermediate")
    assert saved["state"]["Optics"] == {
        "plane_mirror": 0,
        "focal_length": 100.0,
    }

    optics.state = {
        "plane_mirror": 1,
        "mode_mirror": 9,
        "focal_length": 250.0,
    }
    setup_modes.loadSetupMode("Intermediate")

    assert optics.state == {
        "plane_mirror": 0,
        "mode_mirror": 9,
        "focal_length": 100.0,
    }
    assert optics.partial_applies == [["plane_mirror", "focal_length"]]


def test_explicit_group_ownership_allows_overlap_and_reports_advisory(tmp_path, monkeypatch):
    calls = []
    optics = GranularSetupModeController(
        "Optics", {"plane_mirror": 0, "mode_mirror": 0}, calls,
        ["plane_mirror", "mode_mirror"],
    )
    setup_modes = make_controller(tmp_path, monkeypatch, {"Optics": optics})
    setup_modes.createSetupModeGroup("Observation plane")
    setup_modes.createSetupModeGroup("Imaging mode")
    scope = {"Optics": {"kind": "items", "items": ["plane_mirror"]}}
    setup_modes.setSetupModeGroupOwnership("observation_plane", scope)
    setup_modes.setSetupModeGroupOwnership("imaging_mode", scope)
    overlaps = setup_modes.getSetupModeGroupOverlaps("imaging_mode")
    assert len(overlaps) == 1
    assert overlaps[0]['component'] == 'Optics'
    assert overlaps[0]['items'] == ['plane_mirror']


def test_legacy_unconfigured_groups_can_overlap_until_customized(tmp_path, monkeypatch):
    calls = []
    laser = DummySetupModeController("Laser", {"power": 10}, calls)
    setup_modes = make_controller(tmp_path, monkeypatch, {"Laser": laser})
    setup_modes.createSetupModeGroup("Observation plane")

    setup_modes.saveSetupMode("Imaging", componentNames=["Laser"])
    setup_modes.saveSetupMode(
        "Intermediate", componentNames=["Laser"], groupId="observation_plane"
    )

    assert setup_modes.getSetupModeGroupOwnership("general") == {
        "Laser": {"kind": "all"}
    }
    assert setup_modes.getSetupModeGroupOwnership("observation_plane") == {
        "Laser": {"kind": "all"}
    }
    assert not setup_modes.isSetupModeGroupOwnershipExplicit("general")
    assert not setup_modes.isSetupModeGroupOwnershipExplicit("observation_plane")


def test_explicit_group_scope_deactivates_old_out_of_scope_payloads(tmp_path, monkeypatch):
    calls = []
    optics = GranularSetupModeController(
        "Optics", {"plane": 0}, calls, ["plane"]
    )
    laser = DummySetupModeController("Laser", {"power": 10}, calls)
    setup_modes = make_controller(
        tmp_path, monkeypatch, {"Optics": optics, "Laser": laser}
    )
    setup_modes.createSetupModeGroup("Observation plane")
    setup_modes.saveSetupMode(
        "Intermediate",
        componentNames=["Optics", "Laser"],
        groupId="observation_plane",
    )

    setup_modes.setSetupModeGroupOwnership(
        "observation_plane",
        {"Optics": {"kind": "items", "items": ["plane"]}},
    )

    mode = setup_modes.getSetupMode("Intermediate")
    assert mode["includedComponents"] == ["Optics"]
    assert "Laser" in mode["state"]  # payload remains dormant, not destroyed


def test_granular_update_merge_preserves_unowned_saved_values(tmp_path, monkeypatch):
    calls = []
    optics = GranularSetupModeController(
        "Optics",
        {"plane": 1, "mode": 2},
        calls,
        ["plane", "mode"],
    )
    setup_modes = make_controller(tmp_path, monkeypatch, {"Optics": optics})

    merged = setup_modes.mergeSetupModeComponentState(
        "Optics",
        {"plane": 1, "mode": 2, "legacy": 99},
        {"plane": 7},
        selectedParts=["plane"],
    )

    assert merged == {"plane": 7, "mode": 2, "legacy": 99}



def test_manager_can_edit_owned_semantic_item_without_hardware_apply(tmp_path, monkeypatch):
    calls = []
    optics = GranularSetupModeController(
        "Optics", {"plane": 1, "mode": 2}, calls, ["plane", "mode"]
    )
    setup_modes = make_controller(tmp_path, monkeypatch, {"Optics": optics})
    setup_modes.setSetupModeGroupOwnership(
        "general", {"Optics": {"kind": "items", "items": ["plane"]}}
    )
    setup_modes.saveSetupMode("Imaging", componentNames=["Optics"])

    controls = setup_modes.getSetupModePresetControls("Imaging")
    plane_control = next(row for row in controls if row["itemId"] == "plane")
    assert plane_control["value"] == 1
    assert plane_control["editable"] is True

    setup_modes.setSetupModeStateItemValue("Imaging", "Optics", "plane", 7)

    assert calls == []
    assert setup_modes.getSetupMode("Imaging")["state"]["Optics"]["plane"] == 7
    assert optics.state == {"plane": 1, "mode": 2}


def test_setup_mode_dependencies_apply_required_groups_first(tmp_path, monkeypatch):
    calls = []
    path = DummySetupModeController("Path", {"value": "A"}, calls)
    mode = DummySetupModeController("Mode", {"value": "3D"}, calls)
    setup_modes = make_controller(tmp_path, monkeypatch, {"Path": path, "Mode": mode})
    setup_modes.createSetupModeGroup("Imaging path")
    setup_modes.setSetupModeGroupOwnership(
        "imaging_path", {"Path": {"kind": "all"}}
    )
    setup_modes.setSetupModeGroupOwnership(
        "general", {"Mode": {"kind": "all"}}
    )
    setup_modes.saveSetupMode(
        "Camera A", componentNames=["Path"], groupId="imaging_path"
    )
    setup_modes.saveSetupMode("3D", componentNames=["Mode"])
    setup_modes.setSetupModeDependencies("3D", {"imaging_path": "Camera A"})

    calls.clear()
    setup_modes.loadSetupMode("3D")

    assert calls == ["Path", "Mode"]
    assert setup_modes.getLastAppliedModeNames() == {
        "imaging_path": "Camera A",
        "general": "3D",
    }
    assert setup_modes.getSetupModeApplySequence("3D") == ["Camera A", "3D"]


def test_setup_mode_dependency_cycle_is_rejected(tmp_path, monkeypatch):
    calls = []
    a = DummySetupModeController("A", {"value": 1}, calls)
    b = DummySetupModeController("B", {"value": 2}, calls)
    setup_modes = make_controller(tmp_path, monkeypatch, {"A": a, "B": b})
    setup_modes.createSetupModeGroup("Other")
    setup_modes.setSetupModeGroupOwnership("general", {"A": {"kind": "all"}})
    setup_modes.setSetupModeGroupOwnership("other", {"B": {"kind": "all"}})
    setup_modes.saveSetupMode("Mode A", componentNames=["A"])
    setup_modes.saveSetupMode("Mode B", componentNames=["B"], groupId="other")
    setup_modes.setSetupModeDependencies("Mode A", {"other": "Mode B"})

    with pytest.raises(ValueError, match="dependency cycle"):
        setup_modes.setSetupModeDependencies("Mode B", {"general": "Mode A"})


def test_renaming_required_mode_updates_references_and_delete_is_guarded(tmp_path, monkeypatch):
    calls = []
    path = DummySetupModeController("Path", {"value": "A"}, calls)
    mode = DummySetupModeController("Mode", {"value": "3D"}, calls)
    setup_modes = make_controller(tmp_path, monkeypatch, {"Path": path, "Mode": mode})
    setup_modes.createSetupModeGroup("Imaging path")
    setup_modes.setSetupModeGroupOwnership(
        "imaging_path", {"Path": {"kind": "all"}}
    )
    setup_modes.setSetupModeGroupOwnership("general", {"Mode": {"kind": "all"}})
    setup_modes.saveSetupMode(
        "Camera A", componentNames=["Path"], groupId="imaging_path"
    )
    setup_modes.saveSetupMode("3D", componentNames=["Mode"])
    setup_modes.setSetupModeDependencies("3D", {"imaging_path": "Camera A"})

    with pytest.raises(ValueError, match="required by"):
        setup_modes.deleteSetupMode("Camera A")

    setup_modes.renameSetupMode("Camera A", "Camera Primary")
    assert setup_modes.getSetupModeDependencies("3D") == {
        "imaging_path": "Camera Primary"
    }


def test_new_empty_preset_and_capture_missing_component_without_overwrite(tmp_path, monkeypatch):
    calls = []
    laser = DummySetupModeController('Laser', {'power': 10}, calls)
    scan = DummySetupModeController('Scan', {'step': 50}, calls)
    modes = make_controller(tmp_path, monkeypatch, {'Laser': laser, 'Scan': scan})
    modes.createSetupModeGroup('Observation plane')
    modes.saveSetupMode('Sample', componentNames=[], groupId='observation_plane')
    assert modes.getSetupMode('Sample')['includedComponents'] == []

    result = modes.setSetupModePresetComponents('Sample', ['Laser'])
    assert result['warnings'] == []
    assert modes.getSetupMode('Sample')['state']['Laser'] == {'power': 10}
    laser.state = {'power': 999}
    scan.state = {'step': 75}
    result = modes.setSetupModePresetComponents('Sample', ['Laser', 'Scan'])
    assert result['warnings'] == []
    saved = modes.getSetupMode('Sample')
    assert saved['includedComponents'] == ['Laser', 'Scan']
    assert saved['state']['Laser'] == {'power': 10}  # no recapture
    assert saved['state']['Scan'] == {'step': 75}
    assert calls == []  # no hardware actuation

    modes.setSetupModePresetComponents('Sample', ['Scan'])
    saved = modes.getSetupMode('Sample')
    assert saved['includedComponents'] == ['Scan']
    assert saved['state']['Laser'] == {'power': 10}  # dormant, not deleted


def test_group_capture_choices_explain_scope_before_save(tmp_path, monkeypatch):
    calls = []
    optics = GranularSetupModeController(
        'Optics', {'path': 0, 'mode': 1}, calls, ['path', 'mode']
    )
    laser = DummySetupModeController('Laser', {'power': 10}, calls)
    modes = make_controller(tmp_path, monkeypatch, {'Optics': optics, 'Laser': laser})
    modes.createSetupModeGroup('Observation plane')
    modes.setSetupModeGroupOwnership(
        'observation_plane', {'Optics': {'kind': 'items', 'items': ['path']}}
    )
    choices = modes.getSetupModeGroupCaptureChoices('observation_plane')
    assert choices['Optics']['allowed'] is True
    assert 'Path' in choices['Optics']['summary']
    assert choices['Laser']['allowed'] is False
    assert 'Controls' in choices['Laser']['reason']

    modes.saveSetupMode('Intermediate', componentNames=[], groupId='observation_plane')
    modes.setSetupModePresetComponents('Intermediate', ['Optics'])
    assert modes.getSetupMode('Intermediate')['state']['Optics'] == {'path': 0}
    with pytest.raises(ValueError, match='does not control'):
        modes.setSetupModePresetComponents('Intermediate', ['Laser'])


def test_manager_whole_component_summary_is_saved_only(tmp_path, monkeypatch):
    calls = []
    slm = DummySetupModeController('SLMs', {'config': 'SLM_600.h5'}, calls)
    modes = make_controller(tmp_path, monkeypatch, {'SLMs': slm})
    modes.saveSetupMode('3D 600', componentNames=['SLMs'])
    slm.state = {'config': 'SLM_750.h5'}
    rows = modes.getSetupModePresetControls('3D 600')
    assert rows[0]['componentName'] == 'SLMs'
    assert 'SLM_600.h5' in rows[0]['valueText']
    assert 'SLM_750.h5' not in rows[0]['valueText']


def test_new_component_capture_failure_keeps_preset_valid(tmp_path, monkeypatch):
    class Unavailable(DummySetupModeController):
        def getComponentState(self):
            return None

    calls = []
    laser = DummySetupModeController('Laser', {'power': 10}, calls)
    camera = Unavailable('Detector', {}, calls)
    modes = make_controller(tmp_path, monkeypatch, {'Laser': laser, 'Detector': camera})
    modes.saveSetupMode('Align', componentNames=['Laser'])
    result = modes.setSetupModePresetComponents('Align', ['Laser', 'Detector'])
    assert result['warnings']
    mode = modes.getSetupMode('Align')
    assert mode['includedComponents'] == ['Laser']
    assert mode['state'] == {'Laser': {'power': 10}}


def test_implicit_capture_scope_allows_shared_ownership(tmp_path, monkeypatch):
    calls = []
    mirror = DummySetupModeController('FlipMirror', {'state': 1}, calls)
    modes = make_controller(tmp_path, monkeypatch, {'FlipMirror': mirror})
    modes.createSetupModeGroup('Observation plane')
    modes.setSetupModeGroupOwnership(
        'observation_plane', {'FlipMirror': {'kind': 'all'}}
    )
    choices = modes.getSetupModeGroupCaptureChoices('general')
    assert choices['FlipMirror']['allowed'] is True
    assert not choices['FlipMirror']['reason']


def test_requires_warning_continues_but_actual_failure_blocks(tmp_path, monkeypatch):
    calls = []
    prerequisite = WarningSetupModeController('Path', {'name': 'ML'}, calls,
                                               ['Optional mirror disconnected'])
    modality = DummySetupModeController('Modality', {'name': '3D'}, calls)
    modes = make_controller(tmp_path, monkeypatch,
                            {'Path': prerequisite, 'Modality': modality})
    modes.createSetupModeGroup('Imaging path')
    modes.setSetupModeGroupOwnership('imaging_path', {'Path': {'kind': 'all'}})
    modes.setSetupModeGroupOwnership('general', {'Modality': {'kind': 'all'}})
    modes.saveSetupMode('ML', componentNames=['Path'], groupId='imaging_path')
    modes.saveSetupMode('3D', componentNames=['Modality'])
    modes.setSetupModeDependencies('3D', {'imaging_path': 'ML'})

    warnings = modes.loadSetupMode('3D')
    assert calls == ['Path', 'Modality']
    assert any('Optional mirror disconnected' in warning for warning in warnings)
    assert not any('was not applied' in warning for warning in warnings)

    calls.clear()
    prerequisite.applyComponentState = lambda *a, **kw: (_ for _ in ()).throw(
        RuntimeError('Required camera unavailable'))
    warnings = modes.loadSetupMode('3D')
    assert calls == []
    assert any('was not applied' in warning for warning in warnings)


def test_explicit_component_failure_blocks_requires(tmp_path, monkeypatch):
    calls = []
    prerequisite = DummySetupModeController('Path', {'name': 'ML'}, calls)
    modality = DummySetupModeController('Modality', {'name': '3D'}, calls)
    modes = make_controller(tmp_path, monkeypatch,
                            {'Path': prerequisite, 'Modality': modality})
    modes.createSetupModeGroup('Imaging path')
    modes.saveSetupMode('ML', componentNames=['Path'], groupId='imaging_path')
    modes.saveSetupMode('3D', componentNames=['Modality'])
    modes.setSetupModeDependencies('3D', {'imaging_path': 'ML'})
    base = __import__('sys').modules['imswitch.imcontrol.controller.basecontrollers']
    prerequisite.applyComponentState = lambda *_a, **_kw: base.SetupModeComponentApplyResult(
        failed=True, failureReason='Cannot set camera trigger')
    warnings = modes.loadSetupMode('3D')
    assert any('Cannot set camera trigger' in warning for warning in warnings)
    assert any('was not applied' in warning for warning in warnings)
    assert calls == []
    load = modes.getLastSetupModeLoadResult()
    assert load['requestedName'] == '3D'
    assert load['blocked'] is True
    assert load['blockedBy'] == 'ML'


def test_shared_detector_roi_preserved_and_group_status_recovers(tmp_path, monkeypatch):
    calls = []
    optics = GranularSetupModeController(
        'Detector', {'current_detector': 'Cam1', 'cam1_roi': (4, 6, 256, 256)},
        calls, ['current_detector', 'cam1_roi'])
    modes = make_controller(tmp_path, monkeypatch, {'Detector': optics})
    modes.createSetupModeGroup('Observation plane')
    modes.setSetupModeGroupOwnership('general', {
        'Detector': {'kind': 'items',
                     'items': ['current_detector', 'cam1_roi']}})
    modes.setSetupModeGroupOwnership('observation_plane', {
        'Detector': {'kind': 'items', 'items': ['current_detector']}})
    modes.saveSetupMode('ML', componentNames=['Detector'])
    modes.saveSetupMode('Sample', componentNames=['Detector'],
                        groupId='observation_plane')
    optics.state['current_detector'] = 'IntermCam'
    modes.saveSetupMode('Intermediate', componentNames=['Detector'],
                        groupId='observation_plane')
    modes.loadSetupMode('ML')
    modes.loadSetupMode('Sample')
    assert modes.getSetupModeSelectionStatuses() == {
        'general': 'applied', 'observation_plane': 'applied'}
    modes.loadSetupMode('Intermediate')
    assert tuple(optics.state['cam1_roi']) == (4, 6, 256, 256)
    assert optics.state['current_detector'] == 'IntermCam'
    assert modes.getSetupModeSelectionStatuses() == {
        'general': 'modified', 'observation_plane': 'applied'}
    assert modes.getLastAppliedModeNames() == {
        'observation_plane': 'Intermediate'}
    conflicts = modes.getSetupModeApplyConflicts('Sample')
    assert conflicts == []  # same detector as ML, no differing values
    modes.loadSetupMode('Sample')
    assert optics.state['current_detector'] == 'Cam1'
    assert tuple(optics.state['cam1_roi']) == (4, 6, 256, 256)
    assert modes.getSetupModeSelectionStatuses() == {
        'general': 'applied', 'observation_plane': 'applied'}


def test_shared_control_value_conflict_is_advisory_and_scoped(tmp_path, monkeypatch):
    calls = []
    detector = GranularSetupModeController(
        'Detector', {'current_detector': 'Cam1', 'cam1_roi': 'fixed'},
        calls, ['current_detector', 'cam1_roi'])
    modes = make_controller(tmp_path, monkeypatch, {'Detector': detector})
    modes.createSetupModeGroup('Observation plane')
    modes.setSetupModeGroupOwnership('general', {'Detector': {'kind': 'items',
        'items': ['current_detector', 'cam1_roi']}})
    modes.setSetupModeGroupOwnership('observation_plane', {'Detector': {
        'kind': 'items', 'items': ['current_detector']}})
    modes.saveSetupMode('ML', componentNames=['Detector'])
    detector.state['current_detector'] = 'IntermCam'
    modes.saveSetupMode('Intermediate', componentNames=['Detector'],
                        groupId='observation_plane')
    modes.loadSetupMode('ML')
    conflicts = modes.getSetupModeApplyConflicts('Intermediate')
    assert len(conflicts) == 1
    assert conflicts[0]['itemId'] == 'current_detector'
    assert conflicts[0]['previous'] == 'Cam1'
    assert conflicts[0]['next'] == 'IntermCam'
    modes.loadSetupMode('Intermediate')
    assert detector.state == {'current_detector': 'IntermCam', 'cam1_roi': 'fixed'}


def test_unreadable_live_component_status_is_unverified(tmp_path, monkeypatch):
    calls = []
    laser = DummySetupModeController('Laser', {'power': 10}, calls)
    modes = make_controller(tmp_path, monkeypatch, {'Laser': laser})
    modes.saveSetupMode('Align', componentNames=['Laser'])
    modes.loadSetupMode('Align')
    laser.getComponentState = lambda: None
    assert modes.getSetupModeSelectionStatuses()['general'] == 'unverified'


def test_status_readback_uses_named_setup_mode_semantic_fields(tmp_path, monkeypatch):
    class Detector(GranularSetupModeController):
        def getComponentState(self):
            # Startup snapshots omit current-detector identity, as in SettingsController.
            return {'roi': self.state['roi']}

        def prepareSetupModeState(self, fullState, *, captureOptions=None, previousState=None):
            return {**fullState, 'current_detector': self.state['current_detector']}

    calls = []
    detector = Detector('Detector', {'current_detector': 'Cam1', 'roi': 128}, calls,
                        ['current_detector', 'roi'])
    modes = make_controller(tmp_path, monkeypatch, {'Detector': detector})
    modes.setSetupModeGroupOwnership('general', {
        'Detector': {'kind': 'items', 'items': ['current_detector']}})
    modes.saveSetupMode('Cam1', componentNames=['Detector'])
    modes.loadSetupMode('Cam1')
    assert modes.getSetupModeSelectionStatuses()['general'] == 'applied'
    detector.state['current_detector'] = 'IntermCam'
    assert modes.getSetupModeSelectionStatuses()['general'] == 'modified'


def test_manager_draft_commits_metadata_and_granular_values_once(tmp_path, monkeypatch):
    calls = []
    optics = GranularSetupModeController('Optics', {'focal_length': 100.0}, calls, ['focal_length'])
    backend = make_controller(tmp_path, monkeypatch, {'Optics': optics})
    backend.createSetupModeGroup('Observation plane')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'Optics': {'kind': 'items', 'items': ['focal_length']},
    })
    backend.saveSetupMode('Sample', componentNames=['Optics'], groupId='observation_plane')
    backend.saveSetupMode('Align', componentNames=[], groupId='general')
    previous = backend.getSetupMode('Sample')

    result = backend.saveSetupModePresetEdits(
        'Sample', name='Sample', description='Alignment on sample plane',
        shortcut='Ctrl+7', requires={'general': 'Align'},
        includedComponents=['Optics'],
        itemValues=[{'componentName': 'Optics', 'itemId': 'focal_length', 'value': 175.0}],
        expectedUpdatedAt=previous['updatedAt'],
    )
    assert result['description'] == 'Alignment on sample plane'
    assert result['shortcut'] == 'Ctrl+7'
    assert result['requires'] == {'general': 'Align'}
    assert result['state']['Optics']['focal_length'] == 175.0
    assert optics.state['focal_length'] == 100.0  # editor never actuates hardware
    assert not calls


def test_manager_draft_rejects_bad_edit_without_partial_save(tmp_path, monkeypatch):
    calls = []
    optics = GranularSetupModeController('Optics', {'focal_length': 100.0}, calls, ['focal_length'])
    backend = make_controller(tmp_path, monkeypatch, {'Optics': optics})
    backend.createSetupModeGroup('Observation plane')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'Optics': {'kind': 'items', 'items': ['focal_length']},
    })
    backend.saveSetupMode('Sample', componentNames=['Optics'], groupId='observation_plane')
    previous = backend.getSetupMode('Sample')
    with pytest.raises(ValueError, match='outside group controls'):
        backend.saveSetupModePresetEdits(
            'Sample', name='Sample renamed', description='Should not persist',
            shortcut='', requires={}, includedComponents=['Optics'],
            itemValues=[{'componentName': 'Optics', 'itemId': 'wrong', 'value': 5}],
            expectedUpdatedAt=previous['updatedAt'],
        )
    assert backend.getSetupMode('Sample') == previous
    assert 'Sample renamed' not in backend.listSetupModes()


def test_manager_draft_new_component_capture_failure_is_atomic(tmp_path, monkeypatch):
    class Unavailable(DummySetupModeController):
        def getComponentState(self):
            return None

    calls = []
    laser = DummySetupModeController('Laser', {'power': 10}, calls)
    detector = Unavailable('Detector', {}, calls)
    backend = make_controller(tmp_path, monkeypatch, {'Laser': laser, 'Detector': detector})
    backend.saveSetupMode('ML', componentNames=['Laser'])
    previous = backend.getSetupMode('ML')
    with pytest.raises(ValueError, match='Cannot safely capture'):
        backend.saveSetupModePresetEdits(
            'ML', name='ML', description='Do not save', shortcut='',
            requires={}, includedComponents=['Laser', 'Detector'],
            expectedUpdatedAt=previous['updatedAt'],
        )
    assert backend.getSetupMode('ML') == previous


def test_manager_draft_rename_updates_dependents(tmp_path, monkeypatch):
    backend = make_controller(tmp_path, monkeypatch, {})
    backend.createSetupModeGroup('Imaging path')
    backend.saveSetupMode('ML', componentNames=[], groupId='imaging_path')
    backend.saveSetupMode('3D', componentNames=[])
    backend.setSetupModeDependencies('3D', {'imaging_path': 'ML'})
    previous = backend.getSetupMode('ML')
    backend.saveSetupModePresetEdits(
        'ML', name='Multifoci', description='Renamed', shortcut='',
        requires={}, includedComponents=[], expectedUpdatedAt=previous['updatedAt'],
    )
    assert 'ML' not in backend.listSetupModes()
    assert backend.getSetupMode('Multifoci')['description'] == 'Renamed'
    assert backend.getSetupModeDependencies('3D') == {'imaging_path': 'Multifoci'}


def test_manager_draft_refuses_outdated_editor(tmp_path, monkeypatch):
    backend = make_controller(tmp_path, monkeypatch, {})
    backend.saveSetupMode('Align', componentNames=[])
    old = backend.getSetupMode('Align')
    oldRevision = backend.getSetupModeRevision('Align')
    backend.updateSetupModeMetadata('Align', description='Updated elsewhere')
    with pytest.raises(ValueError, match='changed elsewhere'):
        backend.saveSetupModePresetEdits(
            'Align', name='Align', description='Stale', shortcut='',
            requires={}, includedComponents=[],
            expectedRevision=oldRevision,
        )
    assert backend.getSetupMode('Align')['description'] == 'Updated elsewhere'


def test_whole_component_update_replaces_granular_payload(tmp_path, monkeypatch):
    """All settings must replace, not invoke the partial state merge hook."""
    calls = []
    optics = GranularSetupModeController(
        "Optics", {"plane": 1, "mode": 2}, calls, ["plane", "mode"]
    )
    modes = make_controller(tmp_path, monkeypatch, {"Optics": optics})
    saved = {"plane": 1, "mode": 2, "obsolete": "old"}
    captured = {"plane": 3, "mode": 4}

    merged = modes.mergeSetupModeComponentState(
        "Optics", saved, captured, selectedParts=None
    )

    assert merged == captured
    assert "obsolete" not in merged
    assert saved["plane"] == 1
    assert merged is not captured  # the saved state must own its own copy


def test_selected_items_update_preserves_unselected_payload(tmp_path, monkeypatch):
    """The whole-component fix must leave explicit granular merging intact."""
    optics = GranularSetupModeController(
        "Optics", {"plane": 1, "mode": 2}, [], ["plane", "mode"]
    )
    modes = make_controller(tmp_path, monkeypatch, {"Optics": optics})
    merged = modes.mergeSetupModeComponentState(
        "Optics", {"plane": 1, "mode": 2}, {"plane": 7, "mode": 8},
        selectedParts=["plane"],
    )
    assert merged == {"plane": 7, "mode": 2}


def test_per_preset_roi_selection_only_applies_selected_camera(tmp_path, monkeypatch):
    """Group allows both ROIs; a preset can own only one without touching the other."""
    calls = []
    detector = GranularSetupModeController(
        'Settings', {'current_detector': 'CAM', 'CAM_roi': 64,
                     'IntermPlaneCam_roi': 128}, calls,
        ['current_detector', 'CAM_roi', 'IntermPlaneCam_roi'],
    )
    backend = make_controller(tmp_path, monkeypatch, {'Settings': detector})
    backend.createSetupModeGroup('Observation plane')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'Settings': {'kind': 'items', 'items': [
            'current_detector', 'CAM_roi', 'IntermPlaneCam_roi',
        ]},
    })
    backend.saveSetupMode('Sample', componentNames=['Settings'],
                          groupId='observation_plane')
    original = backend.getSetupMode('Sample')
    saved = backend.saveSetupModePresetEdits(
        'Sample', name='Sample', description='', shortcut='', requires={},
        includedComponents=['Settings'],
        selectedScopes={'Settings': {'kind': 'items', 'items': [
            'current_detector', 'CAM_roi']}},
        expectedRevision=backend.getSetupModeRevision('Sample'),
    )
    assert saved['controlScopes']['Settings']['items'] == ['current_detector', 'CAM_roi']
    # Previously stored IntermPlaneCam value stays dormant and can be restored.
    assert saved['state']['Settings']['IntermPlaneCam_roi'] == 128
    rows = backend.getSetupModePresetControls('Sample')
    assert {r['itemId'] for r in rows} == {'current_detector', 'CAM_roi'}
    detector.state.update({'current_detector': 'Other', 'CAM_roi': 0,
                           'IntermPlaneCam_roi': 512})
    backend.loadSetupMode('Sample')
    assert detector.state == {'current_detector': 'CAM', 'CAM_roi': 64,
                              'IntermPlaneCam_roi': 512}
    assert detector.partial_applies[-1] == ['current_detector', 'CAM_roi']
    assert backend.getSetupModeSelectionStatuses()['observation_plane'] == 'applied'
    assert backend.getSetupMode('Sample')['state']['Settings']['IntermPlaneCam_roi'] == 128
    assert backend.saveSetupModeFromState('Sample', saved['state'],
        includedComponents=['Settings'])['mode']['controlScopes'] == saved['controlScopes']
    assert original['state'] == saved['state']


def test_add_direct_value_without_first_capturing_hardware(tmp_path, monkeypatch):
    calls = []
    detector = GranularSetupModeController(
        'Detector', {'port': 1, 'cube': 2}, calls, ['port', 'cube'])
    backend = make_controller(tmp_path, monkeypatch, {'Detector': detector})
    backend.createSetupModeGroup('Observation plane')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'Detector': {'kind': 'items', 'items': ['port', 'cube']},
    })
    backend.saveSetupMode('Plane', componentNames=['Detector'],
                          groupId='observation_plane')
    # Save a port-only preset, retaining the cube payload as dormant.
    backend.saveSetupModePresetEdits('Plane', name='Plane', description='',
        shortcut='', requires={}, includedComponents=['Detector'],
        selectedScopes={'Detector': {'kind': 'items', 'items': ['port']}},
    )
    # Remove cube from saved payload to exercise the new-item path.
    backend.replaceSetupModeComponentState('Plane', 'Detector', {'port': 1})
    def must_not_capture():
        raise AssertionError('Direct edit must not capture microscope hardware')
    detector.getComponentState = must_not_capture
    saved = backend.saveSetupModePresetEdits('Plane', name='Plane', description='',
        shortcut='', requires={}, includedComponents=['Detector'],
        selectedScopes={'Detector': {'kind': 'items', 'items': ['port', 'cube']}},
        itemValues=[{'componentName': 'Detector', 'itemId': 'cube', 'value': 7}],
    )
    assert saved['state']['Detector'] == {'port': 1, 'cube': 7}
    assert detector.state == {'port': 1, 'cube': 2}
    assert calls == []


def test_added_noneditable_item_captures_only_missing_field(tmp_path, monkeypatch):
    calls = []
    detector = GranularSetupModeController(
        'Settings', {'CAM_roi': 40, 'Interm_roi': 80}, calls,
        ['CAM_roi', 'Interm_roi'],
    )
    backend = make_controller(tmp_path, monkeypatch, {'Settings': detector})
    backend.createSetupModeGroup('Observation plane')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'Settings': {'kind': 'items', 'items': ['CAM_roi', 'Interm_roi']},
    })
    backend.saveSetupMode('Sample', componentNames=['Settings'], groupId='observation_plane')
    backend.replaceSetupModeComponentState('Sample', 'Settings', {'CAM_roi': 40})
    detector.state = {'CAM_roi': 999, 'Interm_roi': 120}
    saved = backend.saveSetupModePresetEdits('Sample', name='Sample',
        description='', shortcut='', requires={}, includedComponents=['Settings'],
        selectedScopes={'Settings': {'kind': 'items', 'items': ['CAM_roi', 'Interm_roi']}},
    )
    assert saved['state']['Settings'] == {'CAM_roi': 40, 'Interm_roi': 120}


def test_preset_selection_cannot_exceed_group_permissions_or_partially_save(tmp_path, monkeypatch):
    detector = GranularSetupModeController(
        'Detector', {'CAM_roi': 64, 'Interm_roi': 128}, [],
        ['CAM_roi', 'Interm_roi'],
    )
    backend = make_controller(tmp_path, monkeypatch, {'Detector': detector})
    backend.createSetupModeGroup('Observation plane')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'Detector': {'kind': 'items', 'items': ['CAM_roi']},
    })
    backend.saveSetupMode('Sample', componentNames=['Detector'], groupId='observation_plane')
    original = backend.getSetupMode('Sample')
    with pytest.raises(ValueError, match='not permitted'):
        backend.saveSetupModePresetEdits('Sample', name='Renamed',
            description='Should not be written', shortcut='', requires={},
            includedComponents=['Detector'], selectedScopes={
                'Detector': {'kind': 'items', 'items': ['CAM_roi', 'Interm_roi']},
            })
    assert backend.getSetupMode('Sample') == original
    assert 'Renamed' not in backend.listSetupModes()


def test_new_component_can_be_added_with_explicit_port_value(tmp_path, monkeypatch):
    stand = GranularSetupModeController('LeicaStand', {'port': 'Left'}, [], ['port'])
    backend = make_controller(tmp_path, monkeypatch, {'LeicaStand': stand})
    backend.createSetupModeGroup('Observation plane')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'LeicaStand': {'kind': 'items', 'items': ['port']},
    })
    backend.saveSetupMode('Plane', componentNames=[], groupId='observation_plane')
    stand.getComponentState = lambda: (_ for _ in ()).throw(
        AssertionError('Should not need to read the Leica hardware'))
    saved = backend.saveSetupModePresetEdits('Plane', name='Plane',
        description='', shortcut='', requires={},
        includedComponents=['LeicaStand'],
        selectedScopes={'LeicaStand': {'kind': 'items', 'items': ['port']}},
        itemValues=[{'componentName': 'LeicaStand', 'itemId': 'port', 'value': 'Right'}])
    assert saved['state']['LeicaStand'] == {'port': 'Right'}
    assert backend.getSetupModePresetScopes('Plane') == {
        'LeicaStand': {'kind': 'items', 'items': ['port']}}


def test_camera_identity_shown_in_individual_roi_rows(tmp_path, monkeypatch):
    class Cameras(GranularSetupModeController):
        def getSetupModeStateItems(self):
            return [
                {'id': 'current_detector', 'label': 'Current detector',
                 'section': 'Detector selection'},
                {'id': 'CAM_roi', 'label': 'ROI', 'section': 'CAM'},
                {'id': 'Interm_roi', 'label': 'ROI', 'section': 'IntermPlaneCam'},
            ]

    detector = Cameras('Settings', {
        'current_detector': 'CAM', 'CAM_roi': 64, 'Interm_roi': 128,
    }, [], ['current_detector', 'CAM_roi', 'Interm_roi'])
    backend = make_controller(tmp_path, monkeypatch, {'Settings': detector})
    backend.createSetupModeGroup('Observation plane')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'Settings': {'kind': 'items', 'items': [
            'current_detector', 'CAM_roi', 'Interm_roi',
        ]},
    })
    backend.saveSetupMode('Plane', componentNames=['Settings'],
                          groupId='observation_plane')
    rows = backend.getSetupModePresetControls('Plane')
    assert [(row['componentLabel'], row['itemLabel']) for row in rows] == [
        ('Settings', 'Current detector'), ('CAM', 'ROI'), ('IntermPlaneCam', 'ROI')]


def test_implicit_group_catalog_includes_not_yet_saved_component(tmp_path, monkeypatch):
    laser = DummySetupModeController('Laser', {'power': 5}, [])
    stand = GranularSetupModeController('LeicaStand', {'port': 'Left'}, [], ['port'])
    backend = make_controller(tmp_path, monkeypatch,
                              {'Laser': laser, 'LeicaStand': stand})
    backend.saveSetupMode('Align', componentNames=['Laser'])
    catalog = backend.getSetupModePresetControls('Align', includeInactive=True)
    assert any(row['componentName'] == 'LeicaStand' and row['itemId'] == 'port'
               for row in catalog)
    assert not any(row['componentName'] == 'LeicaStand' and row['selected']
                   for row in catalog)


def test_moving_preset_cannot_silently_discard_disallowed_items(tmp_path, monkeypatch):
    detector = GranularSetupModeController(
        'Detector', {'CAM_roi': 64, 'Interm_roi': 128}, [],
        ['CAM_roi', 'Interm_roi'],
    )
    backend = make_controller(tmp_path, monkeypatch, {'Detector': detector})
    backend.createSetupModeGroup('Observation plane')
    backend.createSetupModeGroup('Imaging path')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'Detector': {'kind': 'items', 'items': ['CAM_roi', 'Interm_roi']},
    })
    backend.setSetupModeGroupOwnership('imaging_path', {
        'Detector': {'kind': 'items', 'items': ['CAM_roi']},
    })
    backend.saveSetupMode('Sample', componentNames=['Detector'], groupId='observation_plane')
    original = backend.getSetupMode('Sample')
    with pytest.raises(ValueError, match='not permitted'):
        backend.setSetupModeGroup('Sample', 'imaging_path')
    assert backend.getSetupMode('Sample') == original
    backend.saveSetupModePresetEdits('Sample', name='Sample', description='',
        shortcut='', requires={}, includedComponents=['Detector'],
        selectedScopes={'Detector': {'kind': 'items', 'items': ['CAM_roi']}},
    )
    assert backend.setSetupModeGroup('Sample', 'imaging_path')['groupId'] == 'imaging_path'


def test_expanding_granular_component_to_all_recaptures_full_state(tmp_path, monkeypatch):
    calls = []
    device = GranularSetupModeController('Device', {'one': 1, 'two': 2},
                                         calls, ['one', 'two'])
    backend = make_controller(tmp_path, monkeypatch, {'Device': device})
    backend.createSetupModeGroup('Observation plane')
    backend.setSetupModeGroupOwnership('observation_plane', {
        'Device': {'kind': 'items', 'items': ['one']}})
    backend.saveSetupMode('Plane', componentNames=['Device'], groupId='observation_plane')
    assert backend.getSetupMode('Plane')['state']['Device'] == {'one': 1}
    assert backend.getSetupMode('Plane')['controlScopes']['Device'] == {
        'kind': 'items', 'items': ['one']}
    backend.setSetupModeGroupOwnership('observation_plane', {'Device': {'kind': 'all'}})
    device.state = {'one': 3, 'two': 4}
    saved = backend.saveSetupModePresetEdits('Plane', name='Plane',
        description='', shortcut='', requires={}, includedComponents=['Device'],
        selectedScopes={'Device': {'kind': 'all'}},
    )
    assert saved['state']['Device'] == {'one': 3, 'two': 4}
    assert saved['controlScopes']['Device'] == {'kind': 'all'}
    device.state = {'one': 0, 'two': 0}
    assert backend.loadSetupMode('Plane') == []
    assert device.state == {'one': 3, 'two': 4}


def test_dynamic_setup_roi_status_uses_resolved_reference_even_when_saved_unchanged(
    tmp_path, monkeypatch,
):
    class DynamicROI(GranularSetupModeController):
        def __init__(self):
            super().__init__('Detector', {'roi': 100}, [], ['roi'])
            self.roi_definition = 100

        def getSetupModeComparisonValues(self, saved, live):
            return ({'roi': self.roi_definition}, {'roi': live['roi']})

    detector = DynamicROI()
    modes = make_controller(tmp_path, monkeypatch, {'Detector': detector})
    modes.setSetupModeGroupOwnership('general', {
        'Detector': {'kind': 'items', 'items': ['roi']},
    })
    modes.saveSetupMode('Sample', componentNames=['Detector'])
    modes.loadSetupMode('Sample')
    assert modes.getSetupModeSelectionStatuses()['general'] == 'applied'

    # The reference changes, but neither the saved payload nor camera changes.
    detector.roi_definition = 200
    assert modes.getSetupModeSelectionStatuses()['general'] == 'modified'
    detector.state['roi'] = 200
    assert modes.getSetupModeSelectionStatuses()['general'] == 'applied'


def test_explicit_update_can_replace_legacy_frame_mode_scope(tmp_path, monkeypatch):
    class OldROI(GranularSetupModeController):
        def upgradeSetupModeUpdateScope(self, scope):
            if scope.get('kind') != 'items':
                return scope
            return {'kind': 'items', 'items': list(dict.fromkeys(
                item.replace('/frame_mode', '/roi') for item in scope['items']
            ))}

    detector = OldROI('Settings', {
        'detector/CAM/roi': 100,
        'detector/CAM/frame_mode': 'Main',
    }, [], ['detector/CAM/roi', 'detector/CAM/frame_mode'])
    modes = make_controller(tmp_path, monkeypatch, {'Settings': detector})
    modes.setSetupModeGroupOwnership('general', {'Settings': {
        'kind': 'items',
        'items': ['detector/CAM/roi', 'detector/CAM/frame_mode'],
    }})
    modes.saveSetupMode('Sample', componentNames=['Settings'])
    scopes = modes.getSetupModeUpdateScopes('Sample')
    assert scopes == {'Settings': {'kind': 'items',
                                   'items': ['detector/CAM/roi']}}
    updated = modes.saveSetupModeFromState(
        'Sample', {'Settings': {'detector/CAM/roi': 128}},
        includedComponents=['Settings'], selectedScopes=scopes,
    )['mode']
    assert updated['controlScopes']['Settings'] == scopes['Settings']
    assert updated['state']['Settings'] == {'detector/CAM/roi': 128}


def test_scoped_capture_warnings_and_dynamic_group_reapplication(tmp_path, monkeypatch):
    class DynamicAngle(GranularSetupModeController):
        def __init__(self, calls):
            super().__init__('Rotator', {'position': 10, 'step': 1}, calls, ['position', 'step'])
            self.target = 10
            self.scopes = []
            self.available = True

        def prepareScopedSetupModeState(self, raw, *, captureOptions=None, previousState=None, selectedItems=None):
            self.scopes.append(selectedItems)
            selected = list(raw) if selectedItems is None else selectedItems
            result = {k: raw[k] for k in selected if k in raw}
            if 'position' in selected and not self.available:
                if selectedItems is not None:
                    raise ValueError('No position readback')
                result.pop('position', None)
                return result, ['No position readback']
            return result, []

        def requiresSetupModeRevalidation(self, state, *, selectedItems=None):
            return 'position' in (state if selectedItems is None else selectedItems)

        def getSetupModeComparisonValues(self, saved, live):
            wanted, actual = dict(saved), dict(live)
            if 'position' in wanted:
                wanted['position'] = self.target
                if not self.available:
                    actual.pop('position', None)
            return wanted, actual

    calls = []
    rot = DynamicAngle(calls)
    modes = make_controller(tmp_path, monkeypatch, {'Rotator': rot})
    modes.createSetupModeGroup('Optics')
    modes.setSetupModeGroupOwnership('optics', {'Rotator': {'kind': 'items', 'items': ['position']}})
    modes.saveSetupMode('Angle', componentNames=['Rotator'], groupId='optics')
    assert rot.scopes[-1] == ['position']
    assert not modes.applySetupMode('Angle').warnings
    assert modes.canSkipSetupModeReapply('Angle')
    rot.target = 20
    assert not modes.canSkipSetupModeReapply('Angle')
    rot.state['position'] = 20
    assert modes.canSkipSetupModeReapply('Angle')
    rot.available = False
    assert not modes.canSkipSetupModeReapply('Angle')
    original = modes.getSetupMode('Angle')
    with pytest.raises(ValueError, match='Cannot capture selected settings'):
        modes.saveSetupMode('Angle', componentNames=['Rotator'], groupId='optics')
    assert modes.getSetupMode('Angle') == original
    modes.setSetupModeGroupOwnership('general', {'Rotator': {'kind': 'items', 'items': ['step']}})
    result = modes.saveSetupMode('Manual', componentNames=['Rotator'])
    assert result['warnings'] == [] and rot.scopes[-1] == ['step']


def test_rotator_warning_does_not_inhibit_later_excitation(tmp_path, monkeypatch):
    calls = []
    rot = WarningSetupModeController('Rotator', {'position': 12}, calls, ['Position unavailable'])
    rot.setupModeApplyPriority = 410
    rot.setupModeHardwareCritical = True
    laser = DummySetupModeController('Laser', {'enabled': True}, calls, setupModeApplyPriority=500)
    backend = make_controller(tmp_path, monkeypatch, {'Rotator': rot, 'Laser': laser})
    backend.saveSetupMode('Mode', componentNames=['Laser', 'Rotator'])
    result = backend.applySetupMode('Mode')
    assert calls == ['Rotator', 'Laser']
    assert result.warningComponents == ['Rotator'] and not result.failedComponents
    assert backend.getSetupModeSelectionStatuses()['general'] == 'unverified'
    assert not backend.canSkipSetupModeReapply('Mode')


def test_scalar_binding_saved_value_label_uses_current_preset_name(tmp_path, monkeypatch):
    backend = make_controller(tmp_path, monkeypatch, {})
    editor = {'kind': 'scalar_binding', 'unit': '°', 'choices': [{'value': 'a', 'label': 'Renamed'}]}
    assert backend._formatSetupModeItemValue({'kind': 'follow', 'positionId': 'a'}, editor) == 'Follow Renamed'
    assert backend._formatSetupModeItemValue({'kind': 'follow', 'positionId': 'b'}, editor) == 'Unavailable preset: b'
    assert backend._formatSetupModeItemValue({'kind': 'fixed', 'angleDeg': -12.5}, editor) == 'Fixed · -12.5°'


def test_opt_in_bindings_compare_raw_state_conflicts_and_revalidation(tmp_path, monkeypatch):
    from math import isclose
    from imswitch.imcontrol.controller.setup_mode_bindings import (
        BindingItem, BindingSpec, ReferenceUnavailable, resolveBinding,
    )

    class BoundAngle(GranularSetupModeController):
        def __init__(self):
            super().__init__('Angle', {'position': 45.0, 'step': 1}, [], ['position', 'step'])
            self.presets = {'A': 45.0}
            self.captureCalls = 0

        def getSetupModeBindingItems(self, state):
            def resolve(ref):
                if ref not in self.presets:
                    raise ReferenceUnavailable(ref)
                return self.presets[ref]
            if 'position' not in state:
                return {}
            spec = BindingSpec(resolve, float, lambda a, b: isclose(a, b, abs_tol=.1))
            return {'position': BindingItem(state['position'], spec)}

        def getSetupModeObservedItemValues(self, raw):
            return dict(raw)

        def prepareSetupModeState(self, raw, **kwargs):
            self.captureCalls += 1
            raise AssertionError('Verification must not capture')

        def applySetupModeState(self, state, *, applyMode, selectedItems=None):
            warnings = []
            for item in selectedItems or state:
                if item == 'position':
                    entry = self.getSetupModeBindingItems(state)[item]
                    result = resolveBinding(entry.binding, entry.spec)
                    if not result.available:
                        return [result.reason]
                    self.state[item] = result.value
                    warnings.extend(result.warnings)
                else:
                    self.state[item] = state[item]
            return warnings

    # make_controller installs a stub package; use the same core module class
    # objects through structural hooks rather than an isinstance check.
    angle = BoundAngle()
    modes = make_controller(tmp_path, monkeypatch, {'Angle': angle})
    modes.createSetupModeGroup('Other')
    scope = {'Angle': {'kind': 'items', 'items': ['position']}}
    modes.setSetupModeGroupOwnership('general', scope)
    modes.setSetupModeGroupOwnership('other', scope)
    follow = {'kind': 'follow', 'reference': 'A', 'fallback': 45.0}
    fixed = {'kind': 'fixed', 'value': 45.05}
    modes.saveSetupModeFromState('Follow', {'Angle': {'position': follow}},
                                 includedComponents=['Angle'], selectedScopes=scope)
    modes.saveSetupModeFromState('Fixed', {'Angle': {'position': fixed}},
                                 includedComponents=['Angle'], selectedScopes=scope, groupId='other')
    assert not modes.applySetupMode('Follow').warnings
    assert modes.getSetupModeSelectionStatuses()['general'] == 'applied'
    assert modes.canSkipSetupModeReapply('Follow')
    assert modes.getSetupModeApplyConflicts('Fixed') == []
    # Unowned changes must not affect status or reapplication.
    angle.state['step'] = 10
    assert modes.getSetupModeSelectionStatuses()['general'] == 'applied'
    del angle.state['position']
    assert modes.getSetupModeSelectionStatuses()['general'] == 'unverified'
    assert not modes.canSkipSetupModeReapply('Follow')
    angle.state['position'] = 47
    assert modes.getSetupModeSelectionStatuses()['general'] == 'modified'
    assert not modes.canSkipSetupModeReapply('Follow')
    angle.presets['A'] = 47
    assert modes.canSkipSetupModeReapply('Follow')
    assert modes.getSetupModeApplyConflicts('Fixed')[0]['previous'] == 47
    del angle.presets['A']
    assert modes.getSetupModeSelectionStatuses()['general'] == 'unverified'
    assert not modes.canSkipSetupModeReapply('Follow')
    assert modes.getSetupModeApplyConflicts('Fixed') == []
    assert modes.applySetupMode('Follow').warnings
    assert angle.state['position'] == 45
    assert modes.getSetupModeSelectionStatuses()['general'] == 'unverified'
    assert angle.captureCalls == 0
    assert modes.getSetupMode('Follow')['state']['Angle']['position'] == follow


def test_manager_all_scope_binding_edit_does_not_change_ownership_or_hardware(tmp_path, monkeypatch):
    class BindingController(GranularSetupModeController):
        def getSetupModeStateItems(self):
            return [{'id': 'position', 'label': 'Position', 'editor': {
                'kind': 'scalar_binding', 'binding': True,
                'choices': [{'label': 'Vertical', 'value': 'vertical'}]}},
                {'id': 'step', 'label': 'Step', 'editor': {'kind': 'float'}}]

    component = BindingController('Rotator', {'position': {'kind': 'fixed', 'angleDeg': 45.0},
                                              'step': 5}, [], ['position', 'step'])
    backend = make_controller(tmp_path, monkeypatch, {'Rotator': component})
    backend.saveSetupMode('Angle', componentNames=['Rotator'])
    rows = backend.getSetupModePresetControls('Angle')
    assert [row['itemId'] for row in rows] == [None, 'position']
    assert rows[1]['fullBinding'] and rows[1]['editable']
    component.getComponentState = lambda: (_ for _ in ()).throw(AssertionError('no hardware read'))
    args = dict(name='Angle', description='', shortcut='', requires={}, includedComponents=['Rotator'],
                selectedScopes={'Rotator': {'kind': 'all'}})
    saved = backend.saveSetupModePresetEdits('Angle', **args, itemValues=[{
        'componentName': 'Rotator', 'itemId': 'position',
        'value': {'kind': 'follow', 'positionId': 'vertical'}}])
    assert saved['state']['Rotator']['position']['kind'] == 'follow'
    assert saved['state']['Rotator']['step'] == 5
    assert backend.getSetupModePresetScopes('Angle') == {'Rotator': {'kind': 'all'}}
    assert component.state['position']['kind'] == 'fixed'
    with pytest.raises(ValueError):
        backend.saveSetupModePresetEdits('Angle', **args, itemValues=[{
            'componentName': 'Rotator', 'itemId': 'step', 'value': 7}])
    assert backend.getSetupMode('Angle') == saved


@pytest.mark.parametrize('raw,scope,missing,expectedChanged', [
    ({'position': 50}, {'kind': 'all'}, False, True),
    ({'position': 45.05}, {'kind': 'all'}, False, False),
    ({'position': 50}, {'kind': 'items', 'items': ['step']}, False, False),
    ({'position': 50}, {'kind': 'items', 'items': ['position']}, False, True),
    ({}, {'kind': 'all'}, False, False),
    ({'position': 50}, {'kind': 'all'}, True, False),
])
def test_update_preview_compares_follow_to_raw_snapshot(
    tmp_path, monkeypatch, raw, scope, missing, expectedChanged,
):
    from math import isclose
    from imswitch.imcontrol.controller.setup_mode_bindings import (
        BindingItem, BindingSpec, ReferenceUnavailable,
    )

    class BoundAngle(GranularSetupModeController):
        def getSetupModeBindingItems(self, state):
            def resolve(_ref):
                if missing:
                    raise ReferenceUnavailable('Preset deleted')
                return 45.0
            return {'position': BindingItem(state['position'], BindingSpec(
                resolve, float, lambda a, b: isclose(a, b, abs_tol=.1)))}

        def getSetupModeObservedItemValues(self, state):
            return state

        def getComponentState(self):
            raise AssertionError('Preview must reuse the supplied runtime snapshot')

    device = BoundAngle('Angle', {}, [], ['position', 'step'])
    backend = make_controller(tmp_path, monkeypatch, {'Angle': device})
    saved = {'Angle': {'position': {'kind': 'follow', 'reference': 'A', 'fallback': 45.0}}}
    # The capture candidate deliberately retains the identical Follow binding.
    diff = backend.diffModeComponentsStructured(saved, saved,
        runtimeStateByComponent={'Angle': raw}, stateScopes={'Angle': scope})['Angle']
    assert diff['changed'] is expectedChanged
    if expectedChanged:
        assert diff['lines'] == ['- Position: 45.0 (expected)', '+ Position: 50.0 (current)']
    else:
        assert diff['lines'] == []
    assert saved['Angle']['position']['fallback'] == 45.0


def test_read_saved_ownership_does_not_query_live_item_catalog(tmp_path, monkeypatch):
    component = GranularSetupModeController('Device', {'one': 1}, [], ['one'])
    modes = make_controller(tmp_path, monkeypatch, {'Device': component})
    scope = {'Device': {'kind': 'items', 'items': ['one']}}
    modes.setSetupModeGroupOwnership('general', scope)
    def unavailable_catalog(*args, **kwargs):
        raise AssertionError('Persisted ownership should not read the runtime catalog')
    monkeypatch.setattr(modes, 'getSetupModeStateItems', unavailable_catalog)
    assert modes.getSetupModeGroupOwnership('general') == scope


def test_requirement_override_resumes_once_and_keeps_dependents_unverified(tmp_path, monkeypatch):
    calls = []
    path = RaisingSetupModeController('Path', {'position': 1}, calls)
    optics = DummySetupModeController('Optics', {'position': 2}, calls)
    independent = DummySetupModeController('Camera', {'position': 3}, calls)
    modality = DummySetupModeController('Modality', {'position': 4}, calls)
    modes = make_controller(tmp_path, monkeypatch, {
        'Path': path, 'Optics': optics, 'Camera': independent, 'Modality': modality,
    })
    for group, preset, component in [('Path', 'Path A', 'Path'),
                                    ('Optics', 'Optics A', 'Optics'),
                                    ('Camera', 'Camera A', 'Camera')]:
        modes.createSetupModeGroup(group)
        modes.saveSetupMode(preset, componentNames=[component], groupId=group.lower())
    modes.saveSetupMode('3D', componentNames=['Modality'])
    modes.setSetupModeDependencies('Optics A', {'path': 'Path A'})
    modes.setSetupModeDependencies('3D', {'optics': 'Optics A', 'camera': 'Camera A'})
    confirmations = []

    def confirm(requested, required, outcome):
        assert calls == ['Camera', 'Path']
        confirmations.append((requested, required, outcome.failedComponents))
        # A nested load cannot repeat or interleave with the current sequence.
        with pytest.raises(RuntimeError, match='already in progress'):
            modes.loadSetupMode('3D')
        return True

    warnings = modes.loadSetupModeWithRequirementConfirmation('3D', confirm)
    assert calls == ['Camera', 'Path', 'Optics', 'Modality']
    assert confirmations == [('3D', 'Path A', ['Path'])]
    result = modes.getLastSetupModeLoadResult()
    assert not result['blocked']
    assert result['overriddenRequirements'] == ['Path A']
    assert result['attemptedPresets'] == ['Camera A', 'Path A', 'Optics A', '3D']
    assert result['appliedPresets'] == ['Camera A', 'Optics A', '3D']
    assert result['requestedSucceeded'] is True
    assert any('unsatisfied requirements' in warning for warning in warnings)
    assert modes.getSetupModeSelectionStatuses() == {
        'path': 'unverified', 'optics': 'unverified',
        'camera': 'applied', 'general': 'unverified',
    }
    assert modes.getLastAppliedModeNames() == {'camera': 'Camera A'}
    assert not modes.canSkipSetupModeReapply('3D')
    assert modes.getSetupMode('3D')['requires'] == {'optics': 'Optics A', 'camera': 'Camera A'}

    # The override is not persisted; the next normal load retries and can block.
    calls.clear()
    modes.loadSetupMode('3D')
    assert calls == ['Camera', 'Path']
    assert modes.getLastSetupModeLoadResult()['blocked']
    assert not modes.getLastSetupModeLoadResult()['overriddenRequirements']
    # A subsequent successful load clears the degraded markers.
    path.applyComponentState = lambda *a, **kw: calls.append('Path') or []
    calls.clear()
    assert modes.loadSetupMode('3D') == []
    assert calls == ['Camera', 'Path', 'Optics', 'Modality']
    assert all(v == 'applied' for v in modes.getSetupModeSelectionStatuses().values())
    assert modes.canSkipSetupModeReapply('3D')


def test_requirement_override_can_cancel_at_second_failure(tmp_path, monkeypatch):
    calls = []
    first = RaisingSetupModeController('First', {}, calls)
    second = RaisingSetupModeController('Second', {}, calls)
    target = DummySetupModeController('Target', {}, calls)
    modes = make_controller(tmp_path, monkeypatch, {
        'First': first, 'Second': second, 'Target': target,
    })
    for component in ('First', 'Second'):
        modes.createSetupModeGroup(component)
        modes.saveSetupMode(component, componentNames=[component], groupId=component.lower())
    modes.saveSetupMode('Target', componentNames=['Target'])
    modes.setSetupModeDependencies('Target', {'first': 'First', 'second': 'Second'})
    asked = []

    def confirm(requested, required, outcome):
        asked.append(required)
        return required == 'First'

    warnings = modes.loadSetupModeWithRequirementConfirmation('Target', confirm)
    assert calls == ['First', 'Second']
    assert asked == ['First', 'Second']
    result = modes.getLastSetupModeLoadResult()
    assert result['blocked'] and result['blockedBy'] == 'Second'
    assert result['overriddenRequirements'] == ['First']
    assert result['blockingNotice'] in warnings
    assert 'general' not in modes.getLastAppliedModeNames()


def test_interactive_requirement_warning_does_not_prompt(tmp_path, monkeypatch):
    calls = []
    path = WarningSetupModeController('Path', {}, calls, ['optional device unavailable'])
    target = RaisingSetupModeController('Target', {}, calls)
    modes = make_controller(tmp_path, monkeypatch, {'Path': path, 'Target': target})
    modes.createSetupModeGroup('Path')
    modes.saveSetupMode('Path', componentNames=['Path'], groupId='path')
    modes.saveSetupMode('Target', componentNames=['Target'])
    modes.setSetupModeDependencies('Target', {'path': 'Path'})

    def confirm(*args):
        pytest.fail('Ordinary warnings and failures of the requested mode must not prompt')

    warnings = modes.loadSetupModeWithRequirementConfirmation('Target', confirm)
    assert calls == ['Path', 'Target']
    assert any('optional device unavailable' in w for w in warnings)
    assert any('boom' in w for w in warnings)
    result = modes.getLastSetupModeLoadResult()
    assert not result['blocked']
    assert not result['requestedSucceeded']
    assert result['attemptedPresets'] == ['Path', 'Target']
    assert result['appliedPresets'] == ['Path']


def test_cancelled_reload_invalidates_previous_dependent_clean_marker(tmp_path, monkeypatch):
    calls = []
    path = DummySetupModeController('Path', {'position': 1}, calls)
    target = DummySetupModeController('Target', {'position': 2}, calls)
    modes = make_controller(tmp_path, monkeypatch, {'Path': path, 'Target': target})
    modes.createSetupModeGroup('Path')
    modes.saveSetupMode('Path', componentNames=['Path'], groupId='path')
    modes.saveSetupMode('Target', componentNames=['Target'])
    modes.setSetupModeDependencies('Target', {'path': 'Path'})
    modes.loadSetupMode('Target')
    assert modes.canSkipSetupModeReapply('Target')
    calls.clear()
    def fail(*args, **kwargs):
        calls.append('Path')
        raise RuntimeError('failed')
    path.applyComponentState = fail
    modes.loadSetupModeWithRequirementConfirmation('Target', lambda *args: False)
    assert calls == ['Path']
    assert modes.getSetupModeSelectionStatuses() == {'general': 'unverified', 'path': 'unverified'}
    assert not modes.canSkipSetupModeReapply('Target')


@pytest.mark.parametrize('continue_anyway', [False, True])
def test_explicit_scan_refusal_blocks_requirement_without_parsing_warning_text(tmp_path, monkeypatch, continue_anyway):
    from imswitch.imcontrol.controller.setup_mode_apply_refusal import ComponentStateRefusal
    calls = []
    scan = WarningSetupModeController('Scan', {'step': 1}, calls,
                                     [ComponentStateRefusal('Unsupported scan features')])
    target = DummySetupModeController('Target', {}, calls)
    modes = make_controller(tmp_path, monkeypatch, {'Scan': scan, 'Target': target})
    modes.createSetupModeGroup('Scan')
    modes.saveSetupMode('Saved scan', componentNames=['Scan'], groupId='scan')
    modes.saveSetupMode('Target', componentNames=['Target'])
    modes.setSetupModeDependencies('Target', {'scan': 'Saved scan'})
    # Strict API blocks before dependent settings.
    modes.loadSetupMode('Target')
    assert calls == ['Scan']
    assert modes.getLastSetupModeLoadResult()['blocked']
    calls.clear()
    prompts = []
    def confirm(requested, required, outcome):
        prompts.append((requested, required, outcome.failedComponents))
        return continue_anyway
    modes.loadSetupModeWithRequirementConfirmation('Target', confirm)
    assert prompts == [('Target', 'Saved scan', ['Scan'])]
    assert calls == (['Scan', 'Target'] if continue_anyway else ['Scan'])
    assert not modes.canSkipSetupModeReapply('Target')
    assert modes.getSetupModeSelectionStatuses()['scan'] == 'unverified'


def test_scan_hazard_preflight_does_not_run_capture_validator(tmp_path, monkeypatch):
    from imswitch.imcontrol.controller.setup_mode_apply_refusal import ComponentStateRefusal
    class GroupedScan(GranularSetupModeController):
        def getSetupModeExplicitItemScope(self, state):
            return list(state.get('scanSetupGroups', []))
        def selectSetupModeHazardState(self, state, *, selectedItems):
            return state
        def applySetupModeState(self, state, *, applyMode, selectedItems=None):
            self.calls.append('Scan')
            return [ComponentStateRefusal('Grouped Scan needs All settings')]
    scan = GroupedScan('Scan', {'scan/geometry': {'step': 1}, 'scanSetupGroups': ['scan/geometry']},
                       [], ['scan/geometry'])
    modes = make_controller(tmp_path, monkeypatch, {'Scan': scan})
    modes.saveSetupMode('Scan', componentNames=['Scan'])
    mode = modes.getSetupMode('Scan')
    mode['state']['Scan']['requiredFeatures'] = {'extra': 'an extra feature'}
    modes._writeMode(mode)
    def fail_projection(*args, **kwargs):
        raise ValueError('Cannot capture additional required features')
    scan.selectSetupModeStateItems = fail_projection
    assert modes.getSetupModeHazards('Scan', sys.modules['imswitch.imcontrol.controller.basecontrollers'].ComponentStateApplyMode.SETUP_MODE_APPLY) == []
    outcome = modes.applySetupMode('Scan')
    assert outcome.failedComponents == ['Scan']
    assert not modes.canSkipSetupModeReapply('Scan')



def test_individual_failure_keys_preserve_context(tmp_path, monkeypatch):
    from imswitch.imcontrol.controller.setup_mode_apply_refusal import ComponentStateRefusal
    calls = []
    component = WarningSetupModeController('Laser', {}, calls, [
        ComponentStateRefusal('Disconnected: detail A', device='488',
                              operation='live_power', code='device_unavailable'),
        ComponentStateRefusal('Unknown vendor failure', device='640', operation='live_power'),
        'A recoverable warning',
    ])
    backend = make_controller(tmp_path, monkeypatch, {'Laser': component})
    backend.saveSetupMode('Target', componentNames=['Laser'])
    backend.loadSetupMode('Target')
    result = backend.getLastSetupModeLoadResult()
    assert not result['requestedSucceeded'] and not result['blocked']
    assert [f['key'] for f in result['failures']] == [
        ('Laser', '488', 'live_power', 'device_unavailable'),
        ('Laser', '640', 'live_power', 'Unknown vendor failure'),
    ]
    assert result['appliedPresets'] == []
    assert backend.getSetupModeSelectionStatuses()['general'] == 'unverified'
