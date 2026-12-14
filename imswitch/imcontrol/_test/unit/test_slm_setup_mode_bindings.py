"""Hardware-free regression coverage for SLM-specific Setup Mode bindings."""
from __future__ import annotations

import ast
import builtins
from dataclasses import dataclass, asdict
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
import copy
import math
import os
import sys

import pytest
from importlib.util import module_from_spec, spec_from_file_location

# The binding implementation is pure Python; load it directly to avoid
# importing the rest of ImSwitch when running the isolated regression suite.
_binding_path = Path(__file__).parents[2] / 'controller/setup_mode_bindings.py'
_spec = spec_from_file_location('_slm_test_bindings', _binding_path)
bindings = module_from_spec(_spec)
sys.modules[_spec.name] = bindings
_spec.loader.exec_module(bindings)
OBSERVATION_ITEM = 'slm/observation_plane'


class Mode(str, Enum):
    EDITOR = "editor"
    FAST_CONFIG = "fast_config"

    @classmethod
    def normalize(cls, value):
        return cls(value)


class ApplyMode(str, Enum):
    STARTUP_RESTORE = "startup_restore"
    SETUP_MODE_APPLY = "setup_mode_apply"


@dataclass(frozen=True)
class Address:
    slm_key: str
    section_key: str


@dataclass
class Item:
    id: str
    label: str
    section: str
    description: str
    editor: dict | None = None


def _slm_controller_type():
    """Load only the controller's class AST, avoiding Qt/hardware dependencies."""
    path = Path(__file__).parents[2] / "controller/controllers/SLMsController.py"
    parsed = ast.parse(path.read_text())
    cls = next(n for n in parsed.body if isinstance(n, ast.ClassDef) and n.name == "SLMsController")
    # Use the actual lightweight decorator (without importing Qt's API wrapper).
    api_source = Path(__file__).parents[3] / "imcommon/model/api.py"
    decorator = next(n for n in ast.parse(api_source.read_text()).body
                     if isinstance(n, ast.ClassDef) and n.name == "APIExport")
    api_ns = {}
    exec(compile(ast.Module(body=[decorator], type_ignores=[]), str(api_source), "exec"), api_ns)
    def isolated_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'slmcore':
            return SimpleNamespace(SLMSectionAddress=Address)
        if name == 'slmcore.qt':
            return SimpleNamespace(SLMControlMode=Mode)
        return builtins.__import__(name, globals, locals, fromlist, level)

    ns = {
        "APIExport": api_ns["APIExport"],
        "Path": Path,
        "__name__": "_isolated_slm_controller",
        "__builtins__": {**vars(builtins), "__import__": isolated_import},
        "StatefulComponentMixin": type("StatefulComponentMixin", (), {}),
        "ImConWidgetController": type("ImConWidgetController", (), {}),
        "SetupModeApplyPriority": SimpleNamespace(MULTI_SPATIAL_LIGHT_MODULATOR=300),
        "SetupModeStateItemSpec": Item,
        "ComponentStateApplyMode": ApplyMode,
        "Mapping": dict,
        "Any": object,
        "copy": copy,
        "os": os,
        "math": math,
        "asdict": asdict,
        "OBSERVATION_ITEM": OBSERVATION_ITEM,
    }
    ns.update({name: getattr(bindings, name) for name in (
        'BindingItem', 'BindingSpec', 'ReferenceUnavailable', 'captureBinding',
        'normalizeBinding', 'resolveBinding', 'editBinding', 'comparisonValues',
    )})
    # Compile the class with deferred annotations just like its source module.
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), cls], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(path), "exec"), ns)
    return ns["SLMsController"]


class Bridge:
    def __init__(self):
        self.control_mode = Mode.EDITOR
        self.saved = 225.0
        self.focal = 225.0
        self.plane = "Sample"
        self.calls = []
        self.permission = True
        self.can_read = True

    def section_addresses(self):
        return (Address("slm2", "mf"),)

    def setup_mode_interfaces(self):
        return tuple(SimpleNamespace(
            address=address,
            focal_writable=self.focal_is_available(address, writable=True),
        ) for address in self.section_addresses())

    def focal_is_available(self, address, *, writable=False):
        assert address == Address("slm2", "mf")
        return self.permission if writable else self.can_read

    def get_focal_length(self, address):
        return self.focal

    def get_config_focal_length(self, address):
        return self.saved

    def set_focal_length(self, address, value):
        if not self.permission:
            raise PermissionError("host write disabled")
        if self.control_mode != Mode.EDITOR:
            raise RuntimeError("Fast Config")
        self.calls.append(("set", float(value)))
        self.focal = float(value)

    def restore_config_focal_length(self, address):
        if not self.permission:
            raise PermissionError("host write disabled")
        self.calls.append(("restore",))
        self.focal = self.saved

    def measurement_planes(self):
        return getattr(self, 'plane_choices', ("Intermediate", "Sample"))

    def get_measurement_plane(self):
        return self.plane

    def set_measurement_plane(self, plane):
        self.calls.append(("plane", plane))
        self.plane = plane

    def set_control_mode(self, mode):
        mode = Mode.normalize(mode)
        self.calls.append(("mode", mode.value))
        self.control_mode = mode


@pytest.fixture
def rig(tmp_path):
    cls = _slm_controller_type()
    controller = object.__new__(cls)
    bridge = Bridge()
    session = SimpleNamespace(control_mode=Mode.EDITOR, current_config_path=None,
                              fast_config_path=None, last_upload_error=None)
    events = bridge.calls

    def load_config(path, **kwargs):
        assert kwargs == dict(confirm_layout_change=False,
                              calibration_mismatch_policy='reject',
                              correction_mismatch_policy='reject', show_error=False,
                              require_complete=True)
        events.append(("load", path))
        session.current_config_path = path
        bridge.saved = 230.0
        bridge.focal = 230.0
        return True

    def load_fast(path):
        events.append(("compiled", path))
        session.fast_config_path = path
        return True

    session.load_config = load_config
    session.activate_compiled_config = load_fast
    controller.slm_host_bridge = bridge
    controller._slm_display_names = {"slm2": "SLM 405"}
    controller._slm_qt_sessions = {"slm2": session}
    controller._SLMsController__logger = SimpleNamespace(debug=lambda *a, **k: None)
    controller._resolve_setup_mode_config_path = (
        lambda key, state: str(tmp_path / state["configName"])
        if state.get('configName') and (tmp_path / state["configName"]).is_file() else None
    )
    return controller, bridge, session, tmp_path


def test_setup_mode_items_are_focal_plane_and_group_control(rig):
    controller, bridge, _, _ = rig
    items = {item.id: item for item in controller.getSetupModeStateItems()}
    assert items["slm/control_mode"].editor["kind"] == "enum"
    assert items["slm/slm2/focal/mf"].editor["kind"] == "scalar_binding"
    assert items["slm/observation_plane"].editor["choices"] == [
        {"label": "Intermediate", "value": "Intermediate"},
        {"label": "Sample", "value": "Sample"},
    ]
    bridge.permission = False
    items = {item.id for item in controller.getSetupModeStateItems()}
    assert "slm/slm2/focal/mf" not in items
    assert "slm/observation_plane" in items


def test_setup_mode_items_group_by_slm_and_show_section_titles(rig):
    controller, _, session, _ = rig
    titles = {"mf": "405 multifoci"}
    session.section_host = SimpleNamespace(section_title=lambda key: titles[key])

    items = {item.id: item for item in controller.getSetupModeStateItems()}
    assert items["slm/control_mode"].section == "General"
    assert items["slm/slm2/config"].section == "SLM 405"
    assert items["slm/slm2/config"].label == "Configuration"
    assert items["slm/slm2/focal/mf"].section == "SLM 405"
    assert items["slm/slm2/focal/mf"].label == "405 multifoci — Focal length"
    assert items["slm/observation_plane"].section == "General"
    assert items["slm/observation_plane"].label == "Observation plane"

    # A presentation rename must never change a persistent Setup Mode item id.
    ids = set(items)
    titles["mf"] = "ON 405"
    renamed = {item.id: item for item in controller.getSetupModeStateItems()}
    assert set(renamed) == ids
    assert renamed["slm/slm2/focal/mf"].label == "ON 405 — Focal length"


def test_setup_mode_labels_fall_back_to_section_keys(rig):
    controller, _, session, _ = rig
    session.section_host = SimpleNamespace(section_title=lambda _key: " ")
    items = {item.id: item for item in controller.getSetupModeStateItems()}
    assert items["slm/slm2/focal/mf"].label == "mf — Focal length"
    assert items["slm/observation_plane"].label == "Observation plane"


def test_specific_or_configuration_focal_values_can_be_saved_and_compared(rig):
    controller, bridge, _, _ = rig
    state = controller.getComponentState()
    projected = controller.selectSetupModeStateItems(
        state, selectedItems=["slm/slm2/focal/mf", "slm/observation_plane", "slm/control_mode"])
    assert projected["controlMode"] == "editor"
    assert projected["slms"]["slm2"]["focalLengths"]["mf"] == {
        "kind": "fixed", "value": 225.0}
    state = controller.patchSetupModeStateItemValues(
        projected, {"slm/slm2/focal/mf": {"kind": "follow", "reference": "configuration"}})
    assert state["slms"]["slm2"]["focalLengths"]["mf"] == {
        "kind": "follow", "reference": "configuration", "fallback": 225.0}
    wanted, actual = controller.getSetupModeComparisonValues(state, controller.getComponentState())
    assert wanted["slm/slm2/focal/mf"] == actual["slm/slm2/focal/mf"] == 225.0
    bridge.saved = 245.0  # Configuration is resolved again, never frozen.
    wanted, actual = controller.getSetupModeComparisonValues(state, controller.getComponentState())
    assert wanted["slm/slm2/focal/mf"] == 245.0
    assert actual["slm/slm2/focal/mf"] == 225.0
    with pytest.raises(ValueError):
        controller.patchSetupModeStateItemValues(state, {"slm/slm2/focal/mf": float("nan")})


def test_apply_loads_config_then_sets_focal_then_plane(rig):
    controller, bridge, _, tmp_path = rig
    (tmp_path / "405.h5").write_bytes(b"config")
    state = {"controlMode": "editor", "observationPlane": "Intermediate", "slms": {"slm2": {
        "configName": "405.h5",
        "focalLengths": {"mf": {"kind": "fixed", "value": 180}},
    }}}
    assert controller.applyComponentState(state, applyMode=ApplyMode.SETUP_MODE_APPLY) == []
    assert [entry[0] for entry in bridge.calls] == ["load", "set", "plane"]
    assert bridge.focal == 180 and bridge.plane == "Intermediate"
    state["slms"]["slm2"]["focalLengths"]["mf"] = {"kind": "follow", "reference": "configuration"}
    bridge.calls.clear()
    assert controller.applyComponentState(state, applyMode=ApplyMode.SETUP_MODE_APPLY) == []
    assert [entry[0] for entry in bridge.calls] == ["load", "restore", "plane"]
    assert bridge.focal == 230.0


def test_fast_mode_blocks_focal_before_any_hardware_change(rig):
    controller, bridge, _, tmp_path = rig
    (tmp_path / "405.h5").write_bytes(b"config")
    state = {"controlMode": "fast_config", "slms": {"slm2": {
        "configName": "405.h5", "focalLengths": {"mf": {"kind": "follow", "reference": "configuration"}},
    }}}
    with pytest.raises(RuntimeError, match="require Editor"):
        controller.applyComponentState(state, applyMode=ApplyMode.SETUP_MODE_APPLY)
    assert bridge.calls == []
    state["slms"]["slm2"].pop("focalLengths")
    assert controller.applyComponentState(state, applyMode=ApplyMode.SETUP_MODE_APPLY) == []
    assert bridge.calls == [("mode", "fast_config"), ("compiled", str(tmp_path / "405.h5"))]


def test_failed_focal_write_is_hardware_critical_failure(rig):
    controller, bridge, _, _ = rig
    bridge.permission = False
    with pytest.raises(RuntimeError, match="focal not applied.*host write disabled"):
        controller.applyComponentState({"slms": {"slm2": {
            "focalLengths": {"mf": 180.0}}}}, applyMode=ApplyMode.SETUP_MODE_APPLY)
    assert bridge.focal == 225


def test_selective_selection_does_not_copy_unrelated_focal_or_config(rig):
    controller, bridge, _, _ = rig
    state = controller.getComponentState()
    projected = controller.selectSetupModeStateItems(
        state, selectedItems=["slm/observation_plane"])
    assert "controlMode" not in projected
    assert projected == {"slms": {}, "observationPlane": "Sample"}


def test_failed_upload_cannot_be_reported_as_matching_hardware(rig):
    controller, bridge, session, _ = rig
    state = controller.selectSetupModeStateItems(
        controller.getComponentState(), selectedItems=['slm/slm2/focal/mf'])
    session.last_upload_error = RuntimeError('USB upload failed')
    wanted, actual = controller.getSetupModeComparisonValues(state, controller.getComponentState())
    assert 'slm/slm2/focal/mf' in wanted
    assert 'slm/slm2/focal/mf' not in actual


def test_fast_mode_full_capture_excludes_editor_only_controls(rig):
    controller, bridge, session, _ = rig
    bridge.control_mode = Mode.FAST_CONFIG
    session.control_mode = Mode.FAST_CONFIG
    state = controller.getComponentState()
    assert state['controlMode'] == 'fast_config'
    assert 'focalLengths' not in state['slms']['slm2']
    assert state['observationPlane'] == 'Sample'
    assert 'measurementPlanes' not in state['slms']['slm2']


def test_item_descriptors_reused_when_interface_unchanged(rig):
    controller, bridge, _, _ = rig
    first = controller.getSetupModeStateItems()
    assert first is controller.getSetupModeStateItems()
    bridge.focal = 150.0  # Live values never invalidate interface descriptions.
    assert first is controller.getSetupModeStateItems()

    bridge.permission = False
    changed = controller.getSetupModeStateItems()
    assert changed is not first
    assert 'slm/slm2/focal/mf' not in {item.id for item in changed}
    bridge.permission = True
    assert 'slm/slm2/focal/mf' in {item.id for item in controller.getSetupModeStateItems()}

    bridge.plane_choices = ('Sample',)
    changed = controller.getSetupModeStateItems()
    assert {choice['value'] for item in changed if item.id == 'slm/observation_plane'
            for choice in item.editor['choices']} == {'Sample'}


def test_item_descriptions_refresh_for_slm_display_name_change(rig):
    controller, _, _, _ = rig
    original = controller.getSetupModeStateItems()
    controller._slm_display_names['slm2'] = 'Renamed SLM'
    updated = controller.getSetupModeStateItems()
    assert updated is not original
    assert any(item.id == 'slm/slm2/config' and item.section == 'Renamed SLM'
               and item.label == 'Configuration' for item in updated)


def test_section_title_rename_invalidates_cached_item_descriptions(rig):
    controller, _, session, _ = rig
    titles = {'mf': '405 multifoci'}
    session.section_host = SimpleNamespace(section_title=lambda key: titles[key])
    first = controller.getSetupModeStateItems()
    assert first is controller.getSetupModeStateItems()
    titles['mf'] = 'ON 405'
    changed = controller.getSetupModeStateItems()
    assert changed is not first
    labels = {item.id: item.label for item in changed}
    assert labels['slm/slm2/focal/mf'] == 'ON 405 — Focal length'
    assert labels['slm/observation_plane'] == 'Observation plane'


def test_config_follow_update_and_missing_parameter_fallback(rig):
    controller, bridge, _, _ = rig
    item = 'slm/slm2/focal/mf'
    bridge.focal = 180.0
    raw = controller.getComponentState()
    state, warnings = controller.prepareScopedSetupModeState(raw, selectedItems=[item],
        captureOptions={'bindings': {item: {'kind': 'follow', 'reference': 'configuration'}}})
    assert not warnings
    assert state['slms']['slm2']['focalLengths']['mf']['fallback'] == 225.0
    bridge.saved = 245.0
    updated, warnings = controller.prepareScopedSetupModeState(raw, selectedItems=[item], previousState=state)
    assert not warnings
    assert updated['slms']['slm2']['focalLengths']['mf']['fallback'] == 245.0
    def missing(_address):
        raise KeyError('focal parameter missing')
    bridge.get_config_focal_length = missing
    warnings = controller.applySetupModeState(updated, selectedItems=[item])
    assert warnings and 'fallback' in warnings[0]
    assert bridge.calls[-1] == ('set', 245.0)
    entry = controller.getSetupModeBindingItems(updated)[item]
    assert bindings.compareBinding(entry.binding, 245.0, entry.spec).status == bindings.ComparisonStatus.UNVERIFIED


def test_config_follow_does_not_resolve_against_another_loaded_configuration(rig):
    controller, bridge, session, tmp_path = rig
    (tmp_path / 'target.h5').write_bytes(b'config')
    session.current_config_path = str(tmp_path / 'different.h5')
    state = {'slms': {'slm2': {'configName': 'target.h5', 'focalLengths': {'mf': {
        'kind': 'follow', 'reference': 'configuration', 'fallback': 180.0}}}}}
    item = controller.getSetupModeBindingItems(state)['slm/slm2/focal/mf']
    assert not bindings.resolveBinding(item.binding, item.spec).available
    assert bridge.calls == []
    assert controller.applyComponentState(state, applyMode=ApplyMode.SETUP_MODE_APPLY) == []
    assert bridge.focal == 230.0  # resolve after loading target.h5, not the fallback


def test_focal_comparison_uses_host_readback_tolerance(rig):
    controller, bridge, _, _ = rig
    state = {'slms': {'slm2': {'focalLengths': {'mf': {'kind': 'fixed', 'value': 225.0}}}}}
    item = controller.getSetupModeBindingItems(state)['slm/slm2/focal/mf']
    assert bindings.compareBinding(item.binding, 225.0 + 5e-10, item.spec).status == bindings.ComparisonStatus.MATCH
    assert bindings.compareBinding(item.binding, 225.0 + 1e-6, item.spec).status == bindings.ComparisonStatus.MISMATCH


def test_plane_only_fast_config_and_sparse_merge(rig):
    controller, bridge, session, _ = rig
    bridge.control_mode = session.control_mode = Mode.FAST_CONFIG
    original = {'slms': {'slm2': {'focalLengths': {'mf': 180}}}, 'observationPlane': 'Sample'}
    edited = controller.patchSetupModeStateItemValues(original, {OBSERVATION_ITEM: 'Intermediate'})
    merged = controller.mergeSetupModeState(original, edited, selectedParts=[OBSERVATION_ITEM])
    assert merged == edited
    assert controller.applySetupModeState(merged, selectedItems=[OBSERVATION_ITEM]) == []
    assert bridge.calls == [('plane', 'Intermediate')]
    assert bridge.focal == 225


def test_failed_focal_does_not_apply_plane_and_bad_plane_validation(rig):
    controller, bridge, _, _ = rig
    state = {'observationPlane': 'bad', 'controlMode': 'fast_config', 'slms': {}}
    with pytest.raises(ValueError, match='unavailable'):
        controller.applyComponentState(state, applyMode=ApplyMode.SETUP_MODE_APPLY)
    assert bridge.calls == []
    state = {'observationPlane': 'Intermediate', 'slms': {'slm2': {'focalLengths': {'mf': 180}}}}
    bridge.permission = False
    with pytest.raises(RuntimeError, match='focal not applied'):
        controller.applyComponentState(state, applyMode=ApplyMode.SETUP_MODE_APPLY)
    assert bridge.plane == 'Sample'


def test_missing_catalog_and_unset_plane_are_not_false_success(rig):
    controller, bridge, session, _ = rig
    saved = {'slms': {}, 'observationPlane': 'Intermediate'}
    bridge.plane_choices = ('Sample',)
    wanted, actual = controller.getSetupModeComparisonValues(saved, controller.getComponentState())
    assert wanted[OBSERVATION_ITEM] == 'Intermediate'
    assert OBSERVATION_ITEM not in actual
    bridge.plane_choices = ('Intermediate', 'Sample')
    bridge.plane = None
    session.last_upload_error = RuntimeError('upload failed')
    assert OBSERVATION_ITEM not in controller.getSetupModeObservedItemValues(controller.getComponentState())
    assert 'observationPlane' not in controller.prepareSetupModeState(controller.getComponentState())
    bridge.plane_choices = ()
    assert OBSERVATION_ITEM not in {i.id for i in controller.getSetupModeStateItems()}
    with pytest.raises(ValueError, match='unavailable'):
        controller.applySetupModeState(saved, selectedItems=[OBSERVATION_ITEM])




def test_focal_only_never_loads_config(rig):
    controller, bridge, session, tmp_path = rig
    config = tmp_path / 'current.h5'
    config.touch()
    session.current_config_path = str(config)
    state = controller.getComponentState()
    state['slms']['slm2']['focalLengths']['mf'] = {'kind': 'fixed', 'value': 180}
    controller.applySetupModeState(state, selectedItems=['slm/slm2/focal/mf'])
    assert bridge.calls == [('set', 180.0)]


def test_strict_editor_failure_and_fast_failure(rig):
    controller, bridge, session, tmp_path = rig
    (tmp_path / 'target.h5').touch()
    state = {'slms': {'slm2': {'configName': 'target.h5'}}}
    session.load_config = lambda *a, **k: False
    with pytest.raises(RuntimeError, match='configuration load failed'):
        controller.applyComponentState(state, applyMode=ApplyMode.SETUP_MODE_APPLY)
    bridge.control_mode = session.control_mode = Mode.FAST_CONFIG
    session.activate_compiled_config = lambda *a: False
    with pytest.raises(RuntimeError, match='configuration load failed'):
        controller.applyComponentState(state, applyMode=ApplyMode.SETUP_MODE_APPLY)


def test_missing_or_unavailable_selected_focal_is_not_silently_ignored(rig):
    controller, bridge, session, _ = rig
    item = 'slm/slm2/focal/mf'
    with pytest.raises(ValueError, match='Missing saved'):
        controller.applySetupModeState({'slms': {}}, selectedItems=[item])
    bridge.permission = False
    with pytest.raises(ValueError, match='Unavailable SLM'):
        controller.applySetupModeState({'slms': {}}, selectedItems=[item])
    assert bridge.calls == []


def test_read_only_focal_and_unloaded_configuration_not_captured(rig):
    controller, bridge, _, _ = rig
    bridge.permission = False
    state = controller.getComponentState()
    assert state['slms']['slm2'] == {'slmName': 'SLM 405'}
    with pytest.raises(ValueError, match='Cannot capture'):
        controller.prepareScopedSetupModeState(state, selectedItems=['slm/slm2/config'])


def test_startup_restore_never_loads_or_changes_state(rig):
    controller, bridge, _, _ = rig
    assert controller.applyComponentState(controller.getComponentState(),
        applyMode=ApplyMode.STARTUP_RESTORE) == []
    assert bridge.calls == []


def test_config_only_legacy_preset_does_not_change_other_controls(rig):
    controller, bridge, session, tmp_path = rig
    config = tmp_path / 'legacy.h5'
    config.touch()
    saved = {'slms': {'slm2': {'slmName': 'SLM 405', 'configName': 'legacy.h5'}}}
    assert controller.applyComponentState(saved, applyMode=ApplyMode.SETUP_MODE_APPLY) == []
    assert bridge.calls == [('load', str(config))]
    assert controller.getSetupModeObservedItemValues(controller.getComponentState())['slm/slm2/config'] == str(config)
    assert controller.requiresSetupModeRevalidation(saved, selectedItems=['slm/slm2/config'])


def test_different_config_paths_with_same_basename_do_not_match(rig):
    controller, bridge, session, tmp_path = rig
    (tmp_path / 'target.h5').touch()
    (tmp_path / 'another').mkdir()
    session.current_config_path = str(tmp_path / 'another' / 'target.h5')
    saved = {'slms': {'slm2': {'configName': 'target.h5'}}}
    expected, actual = controller.getSetupModeComparisonValues(saved, controller.getComponentState())
    assert expected['slm/slm2/config'] != actual['slm/slm2/config']


def test_setup_mode_summary_supports_canonical_and_existing_scalar_keys():
    path = Path(__file__).parents[2] / 'controller/SetupModeController.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
               and node.name == 'SetupModeController')
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef)
                  and node.name == '_formatSetupModeItemValue')
    method.decorator_list = []
    ns = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), ns)
    fmt = ns[method.name]
    canonical = {'kind': 'scalar_binding', 'referenceKey': 'reference', 'valueKey': 'value',
                 'unit': ' mm', 'choices': [{'label': 'Configuration', 'value': 'configuration'}]}
    assert fmt({'kind': 'fixed', 'value': 225.5}, canonical) == 'Fixed · 225.5 mm'
    assert fmt({'kind': 'follow', 'reference': 'configuration'}, canonical) == 'Follow Configuration'
    legacy = {'kind': 'scalar_binding', 'unit': '°',
              'choices': [{'label': 'Sample', 'value': 'sample'}]}
    assert fmt({'kind': 'fixed', 'angleDeg': 45}, legacy) == 'Fixed · 45°'
    assert fmt({'kind': 'follow', 'positionId': 'sample'}, legacy) == 'Follow Sample'


def test_scripting_api_exports_and_configuration_loading(rig):
    controller, bridge, session, tmp_path = rig
    sample = tmp_path / "sample.h5"
    other = tmp_path / "other.hdf5"
    sample.touch()
    other.touch()
    session.resolve_config_path = lambda path: str(tmp_path / path)
    session.list_configs = lambda: [SimpleNamespace(name=p.name) for p in (sample, other)]
    for name in ("getSLMNames", "getSLMConfigNames", "getSLMCurrentConfig",
                 "loadSLMConfig", "getSLMControlMode", "setSLMControlMode"):
        method = getattr(controller, name)
        assert method._APIExport and method._APIRunOnUIThread
    assert controller.getSLMNames() == ["slm2"]
    assert controller.getSLMConfigNames("slm2") == ["sample.h5", "other.hdf5"]
    assert controller.getSLMCurrentConfig("slm2") is None
    assert controller.getSLMControlMode() == "editor"
    assert controller.loadSLMConfig("slm2", "sample.h5") == str(sample)
    assert controller.getSLMCurrentConfig("slm2") == str(sample)
    assert bridge.calls == [("load", str(sample))]
    controller.setSLMControlMode("fast_config")
    session.control_mode = bridge.control_mode  # mimic the group transition
    assert controller.getSLMControlMode() == "fast_config"
    assert controller.loadSLMConfig("slm2", str(other)) == str(other)
    assert controller.getSLMCurrentConfig("slm2") == str(other)
    assert bridge.calls[-2:] == [("mode", "fast_config"), ("compiled", str(other))]


def test_scripting_api_reports_load_errors(rig):
    controller, bridge, session, tmp_path = rig
    path = tmp_path / "sample.h5"
    path.touch()
    session.resolve_config_path = lambda name: str(tmp_path / name)
    with pytest.raises(RuntimeError, match="not initialized"):
        controller.loadSLMConfig("unknown", "sample.h5")
    with pytest.raises(FileNotFoundError, match="not found"):
        controller.loadSLMConfig("slm2", "missing.h5")
    assert not bridge.calls
    load = session.load_config
    session.load_config = lambda *a, **k: False
    with pytest.raises(RuntimeError, match="configuration load failed"):
        controller.loadSLMConfig("slm2", "sample.h5")
    session.load_config = lambda *a, **k: True
    with pytest.raises(RuntimeError, match="could not be verified"):
        controller.loadSLMConfig("slm2", "sample.h5")
    session.load_config = load
    session.last_upload_error = RuntimeError("device refused frame")
    with pytest.raises(RuntimeError, match="frame upload failed") as caught:
        controller.loadSLMConfig("slm2", "sample.h5")
    assert caught.value.__cause__ is session.last_upload_error
    with pytest.raises(ValueError):
        controller.setSLMControlMode("invalid")
    controller.setSLMControlMode("fast_config")
    session.activate_compiled_config = lambda *a, **k: False
    with pytest.raises(RuntimeError, match="configuration load failed"):
        controller.loadSLMConfig("slm2", "sample.h5")
