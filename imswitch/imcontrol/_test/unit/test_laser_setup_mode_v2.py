from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.controller.controllers.LaserController import LaserController
from imswitch.imcontrol.model import LaserPowerContext, LaserPowerMode


class _Laser:
    def __init__(self, *, binary=False, units='mW'):
        self.isBinary = binary
        self.valueUnits = units
        self.valueRangeMin = 0
        self.valueRangeMax = 200


class _Lasers:
    def __init__(self):
        self._items = {
            '405': _Laser(),
            '488': _Laser(),
        }

    def __iter__(self):
        return iter(self._items.items())

    def __getitem__(self, name):
        return self._items[name]


class _Widget:
    def __init__(self):
        self.laserModules = {}
        self.active = {'405': False, '488': False}
        self.values = {'405': 1.0, '488': 2.0}

    def isLaserActive(self, name):
        return self.active[name]

    def getValue(self, name):
        return self.values[name]

    def setValue(self, name, value, emitSignal=False):
        self.values[name] = value

    def setLaserActive(self, name, active, emitSignal=False):
        self.active[name] = bool(active)

    def setModulationEnabled(self, *args, **kwargs):
        pass

    def setCurrentPreset(self, *args, **kwargs):
        pass


class _SetupModesBackend:
    def __init__(self, states):
        self.states = states

    def getSetupModeComponentStates(self, componentName):
        return [
            {'modeName': name, 'state': state}
            for name, state in self.states.items()
        ]

    def replaceSetupModeComponentState(self, modeName, componentName, componentState):
        self.states[modeName] = componentState


def _controller(power_mode=LaserPowerMode.SEPARATED):
    controller = LaserController.__new__(LaserController)
    controller._powerMode = power_mode
    controller._master = SimpleNamespace(lasersManager=_Lasers())
    controller._widget = _Widget()
    # This fixture models confirmed emission via its fake widget.
    controller.getLaserActive = controller._widget.isLaserActive
    controller._logger = Mock()
    controller._setupInfo = SimpleNamespace(laserPresets={})
    controller._livePowerValues = {'405': 1.0, '488': 2.0}
    controller._scanPowerValues = {'488': 20.0}
    controller._currentPowerContext = LaserPowerContext.LIVE
    controller._selectedPresetByContext = {
        LaserPowerContext.LIVE: None,
        LaserPowerContext.SCAN: None,
    }
    controller._selectedCoupledPreset = None
    controller._setupModeController = None
    controller.is_scanning = False
    controller._scanLaserState = {}

    controller._refreshPresetControls = Mock()
    controller._refreshAllLaserRows = Mock()
    controller._emitLaserPowerChanged = Mock()
    controller.setSharedAttr = Mock()

    calls = []

    def set_active(name, active):
        calls.append(('active', name, bool(active)))
        controller._widget.active[name] = bool(active)

    def set_value(name, value):
        calls.append(('value', name, value))
        controller._livePowerValues[name] = value
        controller._widget.values[name] = value

    def set_scan(name, value):
        calls.append(('scan', name, value))
        controller._scanPowerValues[name] = value

    controller.setLaserActive = set_active
    controller.setLaserValue = set_value
    controller._setScanPowerValue = set_scan
    controller.toggleModulation = Mock()
    controller.frequencyChanged = Mock()
    controller.dutyCycleChanged = Mock()
    controller._testCalls = calls
    return controller


def _full_state(*, enabled=False, p405=1.0, p488=2.0, scan_powers=None):
    return {
        'lasers': {
            '405': {'enabled': enabled, 'value': p405, 'isBinary': False, 'valueUnits': 'mW'},
            '488': {'enabled': enabled, 'value': p488, 'isBinary': False, 'valueUnits': 'mW'},
        },
        'laserOrder': ['405', '488'],
        'modulation': {},
        # Canonical runtime snapshots carry explicit Scan overrides. 405 has
        # none and therefore follows its captured Live value.
        'scanPowers': {'488': 20.0} if scan_powers is None else dict(scan_powers),
    }


def _separated_state(*, live=True, scan=True, live_enabled=False, scan_powers=None):
    state = {
        'laserSetupModeStateVersion': 2,
        'capturedPowerMode': 'separated',
        'laserOrder': ['405', '488'],
        'live': {'included': live},
        'scan': {'included': scan},
    }
    if live:
        state['live'].update({
            'powerBinding': {'kind': 'snapshot', 'powers': {'405': 1.0, '488': 2.0}},
            'lasers': {
                '405': {'enabled': live_enabled, 'isBinary': False, 'valueUnits': 'mW'},
                '488': {'enabled': live_enabled, 'isBinary': False, 'valueUnits': 'mW'},
            },
            'modulation': {},
        })
    if scan:
        state['scan']['powerBinding'] = {
            'kind': 'snapshot',
            'powers': scan_powers or {'405': 10.0, '488': 20.0},
        }
    return state


def test_separated_snapshot_freezes_effective_scan_values():
    controller = _controller()
    state = controller.prepareSetupModeState(_full_state(), captureOptions={
        'sections': [{'id': 'laser/scan', 'included': True, 'bindingKind': 'snapshot'}]})
    assert state['capturedPowerMode'] == 'separated'
    assert state['items'] == {'laser/scan': {'kind': 'fixed', 'value': {'405': {'value': 1.0, 'valueUnits': 'mW'}, '488': 20.0}}}


def test_separated_scan_only_apply_never_touches_live():
    controller = _controller(LaserPowerMode.SEPARATED)
    controller._widget.active['405'] = True
    controller._widget.active['488'] = True

    warnings = controller.applyComponentState(
        _separated_state(live=False, scan=True),
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert warnings == []
    assert controller._testCalls == [
        ('scan', '405', 10.0),
        ('scan', '488', 20.0),
    ]
    assert controller._widget.active == {'405': True, '488': True}


def test_coupled_saved_to_separated_updates_scan_only():
    controller = _controller(LaserPowerMode.SEPARATED)
    state = {
        'laserSetupModeStateVersion': 2,
        'capturedPowerMode': 'coupled',
        'laserOrder': ['405', '488'],
        'coupled': {
            'powerBinding': {'kind': 'snapshot', 'powers': {'405': 12.0, '488': 34.0}},
            'lasers': {
                '405': {'enabled': True, 'isBinary': False, 'valueUnits': 'mW'},
                '488': {'enabled': True, 'isBinary': False, 'valueUnits': 'mW'},
            },
            'modulation': {},
        },
    }

    warnings = controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    )

    assert controller._testCalls == [
        ('scan', '405', 12.0),
        ('scan', '488', 34.0),
    ]
    assert any('Scan only' in warning for warning in warnings)


def test_separated_scan_to_coupled_forces_off_before_each_setpoint_and_stays_off():
    controller = _controller(LaserPowerMode.COUPLED)
    controller._widget.active = {'405': True, '488': True}

    warnings = controller.applyComponentState(
        _separated_state(live=False, scan=True),
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert controller._testCalls == [
        ('active', '405', False),
        ('value', '405', 10.0),
        ('active', '488', False),
        ('value', '488', 20.0),
    ]
    assert controller._widget.active == {'405': False, '488': False}
    assert any('kept OFF' in warning for warning in warnings)


def test_separated_live_only_to_coupled_does_nothing():
    controller = _controller(LaserPowerMode.COUPLED)

    warnings = controller.applyComponentState(
        _separated_state(live=True, scan=False, live_enabled=True),
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert controller._testCalls == []
    assert any('only separated Live' in warning for warning in warnings)


def test_follow_preset_uses_current_values_and_missing_entries_fallback():
    controller = _controller()
    controller._setupInfo.laserPresets = {
        '3D': {'context': 'scan', 'powers': {'488': {'value': 77.0}}}
    }
    binding = {
        'kind': 'preset',
        'presetName': '3D',
        'presetContextAtCapture': 'scan',
        'fallbackPowers': {'405': 10.0, '488': 20.0},
    }

    powers, warnings = controller._resolveSetupModePowerBinding(binding)

    assert powers == {'405': 10.0, '488': 77.0}
    assert any('405' in warning for warning in warnings)


def test_missing_followed_preset_uses_saved_fallback():
    controller = _controller()
    binding = {
        'kind': 'preset',
        'presetName': 'Deleted',
        'fallbackPowers': {'405': 10.0, '488': 20.0},
    }

    powers, warnings = controller._resolveSetupModePowerBinding(binding)

    assert powers == {'405': 10.0, '488': 20.0}
    assert any('fallback' in warning for warning in warnings)


def test_high_power_hazard_resolves_current_followed_live_preset():
    controller = _controller(LaserPowerMode.SEPARATED)
    controller._setupInfo.laserPresets = {
        'Screening': {
            'context': 'live',
            'powers': {'405': {'value': 80.0}, '488': {'value': 2.0}},
        }
    }
    state = _separated_state(live=True, scan=False, live_enabled=True)
    state['live']['powerBinding'] = {
        'kind': 'preset',
        'presetName': 'Screening',
        'fallbackPowers': {'405': 1.0, '488': 2.0},
    }

    hazards = controller.getComponentStateHazards(
        state,
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        context={'laserPowerThresholdMw': 50.0},
    )

    assert [hazard['details']['laserName'] for hazard in hazards] == ['405']
    assert hazards[0]['details']['value'] == 80.0


def test_preset_reference_rewrite_preserves_fallback():
    controller = _controller()
    state = _separated_state(live=False, scan=True)
    state['scan']['powerBinding'] = {
        'kind': 'preset',
        'presetName': '3D',
        'fallbackPowers': {'405': 10.0, '488': 20.0},
    }
    backend = _SetupModesBackend({'RESOLFT': state})
    controller._setupModeController = backend

    assert controller._setupModePresetReferences('3D') == ['RESOLFT']
    controller._rewriteSetupModePresetReferences('3D', '3D tuned')

    binding = backend.states['RESOLFT']['scan']['powerBinding']
    assert binding['presetName'] == '3D tuned'
    assert binding['fallbackPowers'] == {'405': 10.0, '488': 20.0}


def test_coupled_capture_records_one_power_group_and_independent_enables():
    controller = _controller(LaserPowerMode.COUPLED)
    state = controller.prepareSetupModeState(_full_state(enabled=True, p405=3.0, p488=4.0))
    assert state['capturedPowerMode'] == 'coupled'
    assert state['items'] == {
        'laser/scan': {'kind': 'fixed', 'value': {'405': {'value': 3.0, 'valueUnits': 'mW'}, '488': {'value': 4.0, 'valueUnits': 'mW'}}},
        'laser/enabled': {'405': True, '488': True},
    }
    assert 'dormantScanPowers' not in state
    assert [(item.id, item.label) for item in controller.getSetupModeStateItems()] == [
        ('laser/scan', 'Powers'), ('laser/enabled', 'Live ON/OFF')]


def test_separated_live_only_capture_does_not_capture_scan_or_enables():
    controller = _controller()
    state = controller.prepareSetupModeState(_full_state(enabled=True), captureOptions={
        'sections': [{'id': 'laser/live', 'included': True, 'bindingKind': 'snapshot'}]})
    assert state['items'] == {'laser/live': {'kind': 'fixed', 'value': {'405': {'value': 1.0, 'valueUnits': 'mW'}, '488': {'value': 2.0, 'valueUnits': 'mW'}}}}
    assert state['binaryCapabilities'] == {}


def test_old_scan_power_state_normalizes_as_separated():
    controller = _controller(LaserPowerMode.SEPARATED)
    old = _full_state(enabled=False, p405=1.0, p488=2.0)
    old['scanPowers'] = {'488': 25.0}

    normalized, warnings = controller._normalizeSetupModeState(old)

    assert warnings == []
    assert normalized['capturedPowerMode'] == 'separated'
    assert normalized['scan']['powerBinding']['powers'] == {'405': {'value': 1.0, 'valueUnits': 'mW'}, '488': 25.0}


def test_native_coupled_apply_restores_saved_on_state_after_power():
    controller = _controller(LaserPowerMode.COUPLED)
    state = {
        'laserSetupModeStateVersion': 2,
        'capturedPowerMode': 'coupled',
        'laserOrder': ['405'],
        'coupled': {
            'powerBinding': {'kind': 'snapshot', 'powers': {'405': 12.0}},
            'lasers': {
                '405': {'enabled': True, 'isBinary': False, 'valueUnits': 'mW'},
            },
            'modulation': {},
        },
    }

    warnings = controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    )

    assert warnings == []
    assert controller._testCalls == [
        ('active', '405', False),
        ('value', '405', 12.0),
        ('active', '405', True),
    ]


def test_separated_live_only_apply_leaves_existing_scan_state_unchanged():
    controller = _controller(LaserPowerMode.SEPARATED)
    before = dict(controller._scanPowerValues)

    controller.applyComponentState(
        _separated_state(live=True, scan=False, live_enabled=False),
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
    )

    assert controller._scanPowerValues == before
    assert not any(call[0] == 'scan' for call in controller._testCalls)


def test_separated_live_and_scan_to_coupled_uses_scan_and_ignores_live():
    controller = _controller(LaserPowerMode.COUPLED)
    state = _separated_state(
        live=True, scan=True, live_enabled=True,
        scan_powers={'405': 30.0, '488': 40.0},
    )

    warnings = controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    )

    assert controller._testCalls == [
        ('active', '405', False),
        ('value', '405', 30.0),
        ('active', '488', False),
        ('value', '488', 40.0),
    ]
    assert any('saved Live state was not applied' in warning for warning in warnings)


def test_explicit_zero_scan_power_survives_cross_mode_conversion():
    controller = _controller(LaserPowerMode.COUPLED)
    state = _separated_state(
        live=False, scan=True, scan_powers={'405': 0.0, '488': 20.0}
    )

    controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    )

    assert ('value', '405', 0.0) in controller._testCalls


def test_scan_only_cross_mode_application_has_no_high_power_hazard():
    controller = _controller(LaserPowerMode.COUPLED)
    state = _separated_state(
        live=False, scan=True, scan_powers={'405': 100.0, '488': 120.0}
    )

    hazards = controller.getComponentStateHazards(
        state,
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        context={'laserPowerThresholdMw': 50.0},
    )

    assert hazards == []


def test_update_live_only_preserves_scan_and_enables_exactly():
    controller = _controller()
    old = controller.prepareSetupModeState(_full_state())
    candidate = controller.prepareSetupModeState(
        _full_state(enabled=True, p405=3.0, p488=4.0, scan_powers={'405': 30.0, '488': 40.0}),
        captureOptions=controller.getSetupModeUpdateCaptureOptions(old), previousState=old)
    merged = controller.mergeSetupModeState(old, candidate, selectedParts=['laser/live'])
    assert merged['items']['laser/scan'] == old['items']['laser/scan']
    assert merged['items']['laser/enabled'] == old['items']['laser/enabled']
    assert merged['items']['laser/live'] == candidate['items']['laser/live']


@pytest.mark.parametrize('selected', ['laser/scan', 'laser/enabled'])
def test_selective_update_preserves_every_unselected_group(selected):
    controller = _controller()
    old = controller.prepareSetupModeState(_full_state())
    candidate = controller.prepareSetupModeState(
        _full_state(enabled=True, p405=3.0, p488=4.0, scan_powers={'405': 30.0, '488': 40.0}),
        captureOptions=controller.getSetupModeUpdateCaptureOptions(old), previousState=old)
    merged = controller.mergeSetupModeState(old, candidate, selectedParts=[selected])
    for key in old['items']:
        assert merged['items'][key] == (candidate['items'][key] if key == selected else old['items'][key])
    assert not controller._testCalls


def test_coupled_update_has_separate_power_and_enable_choices():
    controller = _controller(LaserPowerMode.COUPLED)
    state = controller.prepareSetupModeState(_full_state())
    options = controller.getSetupModeUpdateCaptureOptions(state)
    assert options['powerMode'] == 'coupled'
    assert [row['id'] for row in options['sections']] == ['laser/scan', 'laser/enabled']
    assert all(row['checkable'] for row in options['sections'])
    assert options['sections'][1]['snapshotOnly']


def test_changed_power_mode_update_preserves_coupled_binding_as_scan_only():
    controller = _controller(LaserPowerMode.SEPARATED)
    old = {'laserSetupModeStateVersion': 2, 'capturedPowerMode': 'coupled',
           'coupled': {'powerBinding': {'kind': 'preset', 'presetName': '3D',
                                        'fallbackPowers': {'405': 10.0, '488': 20.0}}}}
    options = controller.getSetupModeUpdateCaptureOptions(old)
    assert options['powerMode'] == 'separated'
    assert [row['id'] for row in options['sections']] == ['laser/scan']
    assert options['sections'][0]['presetName'] == '3D'
    assert options['sections'][0]['fallbackPowers'] == {'405': 10.0, '488': 20.0}


def test_missing_followed_preset_keeps_existing_fallback_during_update():
    controller = _controller(LaserPowerMode.SEPARATED)
    options = {
        'bindingKind': 'preset',
        'presetName': 'deleted',
        'fallbackPowers': {'405': 10.0, '488': 20.0},
    }

    binding = controller._makeSetupModePowerBinding(
        options, {'405': 99.0, '488': 99.0}, LaserPowerContext.SCAN
    )

    assert binding['fallback'] == {'405': 10.0, '488': 20.0}


def test_grouped_power_only_apply_leaves_enable_untouched():
    controller = _controller()
    state = controller.prepareSetupModeState(_full_state(), selectedItems=['laser/live', 'laser/scan'])
    controller._widget.active = {'405': True, '488': False}
    assert not controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert controller._testCalls == [('value', '405', 1.0), ('value', '488', 2.0),
                                     ('scan', '405', 1.0), ('scan', '488', 20.0)]
    assert controller._widget.active == {'405': True, '488': False}


def test_coupled_power_capture_applies_shared_live_setpoints_not_dormant_scan():
    controller = _controller(LaserPowerMode.COUPLED)
    state = controller.prepareSetupModeState(_full_state(), selectedItems=['laser/scan'])
    assert not controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert controller._testCalls == [('value', '405', 1.0), ('value', '488', 2.0)]
    assert controller._scanPowerValues == {'488': 20.0}


def test_grouped_laser_does_not_enable_after_failed_power_restore():
    controller = _controller()
    controller.setLaserValue = Mock(side_effect=RuntimeError('bad setpoint'))
    state = controller.prepareSetupModeState(_full_state(enabled=True),
                                            selectedItems=['laser/live', 'laser/enabled'])
    warnings = controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('bad setpoint' in text for text in warnings)
    assert ('active', '405', True) not in controller._testCalls
    assert ('active', '488', True) not in controller._testCalls


def test_follow_laser_compares_raw_setpoint_not_recaptured_preset():
    from imswitch.imcontrol.controller.setup_mode_bindings import compareBinding, ComparisonStatus
    controller = _controller()
    controller._setupInfo.laserPresets = {'Imaging': {'context': 'live',
        'powers': {'488': {'value': 50.0}, '405': {'value': 10.0}}}}
    state = controller.prepareSetupModeState(_full_state(), captureOptions={
        'sections': [{'id': 'laser/live', 'bindingKind': 'preset', 'presetName': 'Imaging'}]})
    key = 'laser/live'
    assert state['items'][key] == {'kind': 'follow', 'reference': 'Imaging',
                                  'fallback': {'405': 10.0, '488': 50.0}}
    entry = controller.getSetupModeBindingItems(state)[key]
    actual = controller.getSetupModeObservedItemValues(_full_state(p405=10.0, p488=40.0))
    assert compareBinding(entry.binding, actual[key], entry.spec).status == ComparisonStatus.MISMATCH
    actual = controller.getSetupModeObservedItemValues(_full_state(p405=10.0, p488=50.0))
    assert compareBinding(entry.binding, actual[key], entry.spec).status == ComparisonStatus.MATCH
    del controller._setupInfo.laserPresets['Imaging']
    entry = controller.getSetupModeBindingItems(state)[key]
    assert compareBinding(entry.binding, actual[key], entry.spec).status == ComparisonStatus.UNVERIFIED
    powers, warnings = controller._resolveSetupModePowerBinding(state['items'][key])
    assert powers['488'] == 50.0 and warnings


def test_new_laser_reference_does_not_inherit_another_presets_fallback():
    controller = _controller()
    controller._setupInfo.laserPresets = {'New': {'488': {'value': 70.0}}}
    old = _separated_state(live=False, scan=True)
    old['scan']['powerBinding'] = {'kind': 'follow', 'reference': 'Old',
                                   'fallback': {'405': 99.0, '488': 10.0}}
    candidate = controller.prepareSetupModeState(_full_state(), previousState=old, captureOptions={
        'powerMode': 'separated', 'sections': [{'id': 'live', 'included': False},
        {'id': 'scan', 'included': True, 'bindingKind': 'preset', 'presetName': 'New',
         'fallbackPowers': {'405': 99.0, '488': 10.0}}]})
    assert candidate['items']['laser/scan']['fallback'] == {'405': {'value': 1.0, 'valueUnits': 'mW'}, '488': 70.0}


def test_coupled_state_does_not_compare_dormant_scan_overrides():
    controller = _controller(LaserPowerMode.COUPLED)
    saved = controller.prepareSetupModeState(_full_state())
    assert set(controller.getSetupModeStateItemValues(saved)) == {'laser/scan', 'laser/enabled'}
    assert set(controller.getSetupModeBindingItems(saved)) == {'laser/scan'}
    observed = controller.getSetupModeObservedItemValues(_full_state(scan_powers={'488': 99.0}))
    assert observed['laser/scan'] == {'405': 1.0, '488': 2.0}


def test_manager_grouped_binding_edit_preserves_other_laser_state():
    controller = _controller()
    controller._setupInfo.laserPresets = {'Imaging': {'context': 'live', 'powers': {'488': {'value': 40.0}}}}
    old = controller.prepareSetupModeState(_full_state(enabled=True))
    followed = controller.patchSetupModeStateItemValues(old, {
        'laser/live': {'kind': 'follow', 'reference': 'Imaging'}})
    assert followed['items']['laser/live'] == {
        'kind': 'follow', 'reference': 'Imaging', 'fallback': {'405': {'value': 1.0, 'valueUnits': 'mW'}, '488': 40.0}}
    assert followed['items']['laser/scan'] == old['items']['laser/scan']
    assert followed['items']['laser/enabled'] == old['items']['laser/enabled']
    fixed = controller.patchSetupModeStateItemValues(followed, {
        'laser/live': {'kind': 'fixed', 'value': {'405': 1.0, '488': 30.0}}})
    assert fixed['items']['laser/live'] == {'kind': 'fixed', 'value': {'405': {'value': 1.0, 'valueUnits': 'mW'}, '488': {'value': 30.0, 'valueUnits': 'mW'}}}
    assert not controller._testCalls


def test_scoped_laser_capture_can_follow_live_without_owning_scan_or_enables():
    controller = _controller()
    controller._setupInfo.laserPresets = {'Imaging': {'context': 'live', 'powers': {'488': {'value': 40.0}}}}
    opts = {'sections': [{'id': 'laser/live', 'bindingKind': 'preset', 'presetName': 'Imaging'}]}
    state, warnings = controller.prepareScopedSetupModeState(_full_state(p488=25.0),
        captureOptions=opts, selectedItems=['laser/live'])
    assert not warnings
    assert state['items'] == {'laser/live': {'kind': 'follow', 'reference': 'Imaging',
                                            'fallback': {'405': {'value': 1.0, 'valueUnits': 'mW'}, '488': 40.0}}}


def test_missing_reference_fallback_respects_current_device_limits():
    controller = _controller()
    state = _separated_state(live=True, scan=True, live_enabled=True)
    for section in ('live', 'scan'):
        state[section]['powerBinding'] = {'kind': 'follow', 'reference': 'deleted',
                                          'fallback': {'405': 250.0, '488': 20.0}}
    warnings = controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('fallback' in warning for warning in warnings)
    assert any('outside its range' in warning for warning in warnings)
    assert ('active', '405', False) in controller._testCalls
    assert ('active', '405', True) not in controller._testCalls
    assert ('value', '405', 250.0) not in controller._testCalls
    assert ('scan', '405', 250.0) not in controller._testCalls
    assert ('active', '488', True) in controller._testCalls
    assert ('scan', '488', 20.0) in controller._testCalls


def test_saved_binary_metadata_cannot_enable_replaced_analog_laser():
    controller = _controller()
    state = _separated_state(live=True, scan=False, live_enabled=True)
    state['live']['lasers']['405']['isBinary'] = True
    state['live']['powerBinding'] = {'kind': 'fixed', 'value': {'488': 2.0}}
    warnings = controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('binary capability' in warning for warning in warnings)
    assert ('active', '405', False) in controller._testCalls
    assert ('active', '405', True) not in controller._testCalls


def test_follow_hazard_uses_current_units_not_stale_snapshot():
    controller = _controller()
    state = _separated_state(live=True, scan=False, live_enabled=True)
    state['live']['lasers']['405']['valueUnits'] = '%'
    state['live']['powerBinding'] = {'kind': 'follow', 'reference': 'deleted',
                                     'fallback': {'405': 80.0, '488': 2.0}}
    hazards = controller.getComponentStateHazards(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert [hazard['details']['laserName'] for hazard in hazards] == ['405']


def test_stale_invalid_fallback_does_not_override_valid_reference():
    controller = _controller()
    controller._setupInfo.laserPresets = {'Imaging': {'405': {'value': 10.0}}}
    binding = {'kind': 'follow', 'reference': 'Imaging', 'fallback': {'405': 'invalid'}}
    assert controller._resolveSetupModePowerBinding(binding) == ({'405': 10.0}, [])
    del controller._setupInfo.laserPresets['Imaging']
    with pytest.raises(ValueError, match='finite number'):
        controller._resolveSetupModePowerBinding(binding)


def test_grouped_zero_power_does_not_enable_emission():
    controller = _controller()
    state = controller.prepareSetupModeState(_full_state(enabled=True, p405=0.0),
                                            selectedItems=['laser/live', 'laser/enabled'])
    warnings = controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert ('active', '405', False) in controller._testCalls
    assert ('active', '405', True) not in controller._testCalls
    assert any('Zero' in text for text in warnings)


def test_update_missing_legacy_reference_without_fallback_retains_binding():
    controller = _controller()
    state = _separated_state(live=True, scan=False)
    state['live']['powerBinding'] = {'kind': 'preset', 'presetName': 'deleted'}
    updated = controller.prepareSetupModeState(_full_state(p488=99.0), previousState=state)
    assert updated['items']['laser/live'] == {'kind': 'follow', 'reference': 'deleted'}
    with pytest.raises(ValueError, match='unavailable'):
        controller._resolveSetupModePowerBinding(updated['items']['laser/live'])


@pytest.mark.parametrize('changedSection', ['live', 'scan'])
def test_update_preview_marks_only_changed_followed_laser_section(changedSection):
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController

    controller = _controller()
    controller._setupInfo.laserPresets = {
        'Live': {'context': 'live', 'powers': {'405': {'value': 1.0}, '488': {'value': 2.0}}},
        'Scan': {'405': {'value': 1.0}, '488': {'value': 20.0}},
    }
    raw = _full_state()
    saved = controller.prepareSetupModeState(raw, captureOptions={
        'powerMode': 'separated', 'sections': [
            {'id': 'live', 'included': True, 'bindingKind': 'preset', 'presetName': 'Live'},
            {'id': 'scan', 'included': True, 'bindingKind': 'preset', 'presetName': 'Scan'},
        ]})
    if changedSection == 'live':
        raw['lasers']['488']['value'] = 3.0
    else:
        raw['scanPowers']['488'] = 30.0
    options = controller.getSetupModeUpdateCaptureOptions(saved)
    candidate = controller.prepareSetupModeState(raw, previousState=saved, captureOptions=options)
    assert candidate['items'][f'laser/{changedSection}'] == saved['items'][f'laser/{changedSection}']
    assert candidate == saved
    backend = SetupModeController.__new__(SetupModeController)
    backend._logger = Mock()
    backend._getModeAwareControllers = lambda: {'Laser': controller}
    diff = backend.diffModeComponentsStructured({'Laser': saved}, {'Laser': candidate},
        runtimeStateByComponent={'Laser': raw}, stateScopes={'Laser': {'kind': 'all'}})['Laser']
    assert diff['changed']
    assert [section['id'] for section in diff['sections'] if section['changed']] == [f'laser/{changedSection}']
    lines = next(section['lines'] for section in diff['sections'] if section['id'] == f'laser/{changedSection}')
    assert any('(expected)' in line for line in lines)
    assert any('(current)' in line for line in lines)
    assert not controller._testCalls


def test_grouped_enable_only_does_not_change_powers_and_revalidates():
    controller = _controller()
    raw = _full_state(enabled=True)
    raw['lasers']['405']['enabled'] = False
    state = controller.prepareSetupModeState(raw, selectedItems=['laser/enabled'])
    assert controller.requiresSetupModeRevalidation(state, selectedItems=['laser/enabled'])
    assert not controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert controller._testCalls == [('active', '405', False), ('active', '488', True)]


def test_grouped_enable_only_update_is_independent():
    controller = _controller()
    saved = controller.prepareSetupModeState(_full_state())
    raw = _full_state(p405=15.0, enabled=True)
    candidate = controller.prepareSetupModeState(raw, previousState=saved)
    diff = controller.describeSetupModeUpdate(saved, candidate)
    assert {s['id'] for s in diff['sections'] if s['changed']} == {'laser/live', 'laser/scan', 'laser/enabled'}
    updated = controller.mergeSetupModeState(saved, candidate, selectedParts=['laser/enabled'])
    assert updated['items']['laser/enabled'] == {'405': True, '488': True}
    for key in ('laser/live', 'laser/scan'):
        assert updated['items'][key] == saved['items'][key]


def test_grouped_hazards_include_current_uncontrolled_settings():
    controller = _controller()
    controller._widget.active['405'] = True
    live = controller.prepareSetupModeState(_full_state(p405=80.0), selectedItems=['laser/live'])
    hazards = controller.getComponentStateHazards(live, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert [h['details']['laserName'] for h in hazards] == ['405']
    controller._widget.active['405'] = False
    assert not controller.getComponentStateHazards(live, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert controller.getComponentStateHazards(live, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
                                               context={'setupModeSequence': True})
    controller._livePowerValues['405'] = 80.0
    enable = controller.prepareSetupModeState(_full_state(enabled=True), selectedItems=['laser/enabled'])
    hazards = controller.getComponentStateHazards(enable, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert [h['details']['laserName'] for h in hazards] == ['405']


def test_grouped_refused_disable_prevents_power_write():
    controller = _controller()
    controller._widget.active['405'] = True
    controller.setLaserActive = Mock()  # OFF request refused
    state = controller.prepareSetupModeState(_full_state(p405=30.0, enabled=True),
                                            selectedItems=['laser/live', 'laser/enabled'])
    warnings = controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('OFF state was not accepted' in w for w in warnings)
    assert ('value', '405', 30.0) not in controller._testCalls
    assert not any(c.args == ('405', True) for c in controller.setLaserActive.call_args_list)


def test_grouped_capture_all_can_add_previously_unowned_controls():
    controller = _controller()
    old = controller.prepareSetupModeState(_full_state(), selectedItems=['laser/live'])
    new, warnings = controller.prepareScopedSetupModeState(_full_state(), previousState=old)
    assert not warnings
    assert set(new['items']) == {'laser/live', 'laser/scan', 'laser/enabled'}


def test_grouped_laser_editors_use_device_fields_and_global_enable_snapshot():
    controller = _controller()
    controller._master.lasersManager._items['UV'] = _Laser(binary=True, units='')
    controller._master.lasersManager._items['488'].valueUnits = '%'
    specs = {item.id: item for item in controller.getSetupModeStateItems()}
    assert set(specs) == {'laser/live', 'laser/scan', 'laser/enabled'}
    for key in ('laser/live', 'laser/scan'):
        editor = specs[key].editor
        assert editor['kind'] == 'compound_binding'
        assert editor['fixedEditor']['presentation'] == 'dialog'
        fields = {field['key']: field for field in editor['fixedEditor']['fields']}
        assert set(fields) == {'405', '488'}
        assert fields['488']['unit'] == ' %'
        assert fields['405']['maximum'] == 200
    enabled = specs['laser/enabled'].editor
    assert enabled['presentation'] == 'dialog'
    assert {field['key'] for field in enabled['fields']} == {'405', '488', 'UV'}
    assert all(field['kind'] == 'bool' for field in enabled['fields'])
    assert not controller._testCalls


def test_manager_grouped_enable_edit_does_not_change_other_items_or_hardware():
    controller = _controller()
    saved = controller.prepareSetupModeState(_full_state())
    edited = controller.patchSetupModeStateItemValues(saved, {'laser/enabled': {
        '405': True, '488': False}})
    assert edited['items']['laser/enabled'] == {'405': True, '488': False}
    assert saved['items']['laser/enabled'] == {'405': False, '488': False}
    for key in ('laser/live', 'laser/scan'):
        assert edited['items'][key] == saved['items'][key]
    assert edited['binaryCapabilities'] == saved['binaryCapabilities']
    with pytest.raises(ValueError, match='every captured laser'):
        controller.patchSetupModeStateItemValues(saved, {'laser/enabled': {'405': True}})
    assert not controller._testCalls


def test_legacy_whole_laser_scope_exposes_only_captured_groups():
    controller = _controller()
    old = _separated_state(live=False, scan=True)
    assert controller.getSetupModeExplicitItemScope(old) == ['laser/scan']
    assert controller.getSetupModeExplicitItemScope({'granularLaserSetupModeVersion': 1}) is None
    summary = controller.describeComponentState(old)
    assert summary == ['Scan powers: Fixed', '  405: 10.0 mW', '  488: 20.0 mW']
    assert not controller._testCalls


def test_manager_catalog_uses_independent_grouped_items_even_with_all_permission():
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController

    controller = _controller()
    saved = controller.prepareSetupModeState(_full_state(), selectedItems=['laser/live'])
    backend = SetupModeController.__new__(SetupModeController)
    backend._logger = Mock()
    backend._getModeAwareControllers = lambda: {'Laser': controller}
    backend._loadModeByName = lambda name: {'name': name, 'groupId': 'general',
        'includedComponents': ['Laser'], 'controlScopes': {'Laser': {'kind': 'all'}},
        'state': {'Laser': saved}}
    backend.getSetupModeGroup = lambda groupId: {'id': groupId, 'ownedState': {'Laser': {'kind': 'all'}}}
    backend.getSetupModeGroupOwnership = lambda groupId: {'Laser': {'kind': 'all'}}
    backend._includedComponentsForMode = lambda mode: mode['includedComponents']
    choices = backend.getSetupModeGroupCaptureChoices('general')
    assert choices['Laser']['presetItemsOnly']
    assert choices['Laser']['scope'] == {'kind': 'all'}
    rows = backend.getSetupModePresetControls('Test', includeInactive=True)
    assert {row['itemId'] for row in rows} == {'laser/live', 'laser/scan', 'laser/enabled'}
    assert [row['itemId'] for row in rows if row['selected']] == ['laser/live']
    assert rows[0]['valueText'] == 'Fixed · 2 lasers'
    assert all(row['editable'] and not row['fullBinding'] for row in rows)
    assert not controller._testCalls


@pytest.mark.parametrize('mode', [LaserPowerMode.COUPLED, LaserPowerMode.SEPARATED])
def test_grouped_disconnected_readback_cannot_certify_hardware_groups(mode):
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController
    controller = _controller(mode)
    raw = _full_state()
    saved = controller.prepareSetupModeState(raw)
    controller._master.lasersManager['405'].isUsable = False
    backend = SetupModeController.__new__(SetupModeController)
    entries = backend._bindingControlComparisons(controller, saved, raw,
        {'kind': 'all'}, controller.getSetupModeBindingItems(saved))
    assert entries['laser/enabled'].status.value == 'unverified'
    if mode is LaserPowerMode.COUPLED:
        assert entries['laser/scan'].status.value == 'unverified'
    else:
        assert entries['laser/live'].status.value == 'unverified'
        assert entries['laser/scan'].status.value == 'match'
    assert controller.prepareSetupModeState(raw) == saved
    assert not controller._testCalls


def test_grouped_enable_snapshot_changed_binary_capability_is_unverified():
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController
    controller = _controller()
    raw = _full_state()
    saved = controller.prepareSetupModeState(raw, selectedItems=['laser/enabled'])
    controller._master.lasersManager['405'].isBinary = True
    backend = SetupModeController.__new__(SetupModeController)
    assert backend._compareBindingControls(controller, saved, raw, {'kind': 'all'}, {}) == 'unverified'


def test_cross_mode_update_does_not_report_scan_label_or_dormant_live_as_change():
    controller = _controller()
    raw = _full_state(scan_powers={'405': 1.0, '488': 2.0})
    saved = controller.prepareSetupModeState(raw, selectedItems=['laser/scan'])
    controller._powerMode = LaserPowerMode.COUPLED
    candidate = controller.prepareSetupModeState(raw, previousState=saved,
        captureOptions=controller.getSetupModeUpdateCaptureOptions(saved))
    assert candidate['capturedPowerMode'] == 'coupled'
    diff = controller.describeSetupModeUpdate(saved, candidate)
    assert not diff['changed']
    assert [s['label'] for s in diff['sections']] == ['Powers']
    saved['items']['laser/live'] = {'kind': 'fixed', 'value': {'405': 10, '488': 20}}
    assert not controller.describeSetupModeUpdate(saved, candidate)['changed']
    raw['lasers']['488']['value'] = 3.0
    candidate = controller.prepareSetupModeState(raw, previousState=saved,
        captureOptions=controller.getSetupModeUpdateCaptureOptions(saved))
    assert [s['id'] for s in controller.describeSetupModeUpdate(saved, candidate)['sections']
            if s['changed']] == ['laser/scan']


def test_capture_rejects_new_wrong_context_reference_but_retains_existing_follow():
    controller = _controller()
    controller._setupInfo.laserPresets = {'Scan': {'context': 'scan', 'powers': {'488': {'value': 20}}}}
    options = {'sections': [{'id': 'laser/live', 'bindingKind': 'preset', 'presetName': 'Scan'}]}
    with pytest.raises(ValueError, match='Unavailable Laser preset'):
        controller.prepareSetupModeState(_full_state(), captureOptions=options)
    old = controller.prepareSetupModeState(_full_state(), selectedItems=['laser/live'])
    old['items']['laser/live'] = {'kind': 'follow', 'reference': 'Scan',
                                  'fallback': {'405': 1, '488': 20}}
    assert controller.prepareSetupModeState(_full_state(), previousState=old,
        captureOptions=controller.getSetupModeUpdateCaptureOptions(old))['items'] == old['items']


def test_manager_accepts_current_coupled_choices_for_previously_separated_powers():
    controller = _controller()
    saved = controller.prepareSetupModeState(_full_state(), selectedItems=['laser/scan'])
    controller._powerMode = LaserPowerMode.COUPLED
    controller._setupInfo.laserPresets = {'Live': {'context': 'live', 'powers': {'488': {'value': 50}}}}
    edited = controller.patchSetupModeStateItemValues(saved, {
        'laser/scan': {'kind': 'follow', 'reference': 'Live'}})
    assert edited['items']['laser/scan']['reference'] == 'Live'
    # Editing only the binding cannot remove the separated -> coupled dark policy.
    assert edited['capturedPowerMode'] == 'separated'
    assert controller._groupedLaserApplyTargets(edited)[4]
    assert not controller._testCalls


@pytest.mark.parametrize('invalid', [False, [], '', None, {'405': 1}])
def test_malformed_enable_snapshot_is_rejected_before_hardware_writes(invalid):
    controller = _controller()
    saved = controller.prepareSetupModeState(_full_state())
    saved['items']['laser/enabled'] = invalid
    with pytest.raises(ValueError, match='Invalid saved Live ON/OFF snapshot'):
        controller.applySetupModeState(saved, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert not controller._testCalls


def test_grouped_snapshot_does_not_acquire_new_laser_enable_or_power_ownership():
    controller = _controller(LaserPowerMode.COUPLED)
    saved = controller.prepareSetupModeState(_full_state())
    controller._master.lasersManager._items['561'] = _Laser()
    controller._widget.active['561'] = True
    controller._livePowerValues['561'] = 55.0
    warnings = controller.applySetupModeState(saved, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('no saved value for: 561' in w for w in warnings)
    assert any('no saved state for: 561' in w for w in warnings)
    assert all(call[1] != '561' for call in controller._testCalls)
    assert controller._widget.active['561'] is True
    assert controller._livePowerValues['561'] == 55.0


def test_grouped_cross_mode_scan_does_not_reenable_affected_lasers():
    controller = _controller()
    saved = controller.prepareSetupModeState(_full_state(enabled=True, scan_powers={'405': 90, '488': 100}),
        selectedItems=['laser/scan', 'laser/enabled'])
    controller._powerMode = LaserPowerMode.COUPLED
    controller._widget.active = {'405': True, '488': True}
    assert not controller.getComponentStateHazards(saved, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    warnings = controller.applySetupModeState(saved, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('kept OFF' in w for w in warnings)
    assert controller._testCalls == [('active', '405', False), ('value', '405', 90),
                                     ('active', '488', False), ('value', '488', 100)]
    assert controller._widget.active == {'405': False, '488': False}


@pytest.mark.parametrize('mode', [LaserPowerMode.COUPLED, LaserPowerMode.SEPARATED])
@pytest.mark.parametrize('failure_latch', ['_failedLasers', '_laserStateUnknown'])
def test_grouped_startup_failure_latch_is_not_hidden_by_usable_manager(mode, failure_latch):
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController
    controller = _controller(mode)
    raw = _full_state()
    saved = controller.prepareSetupModeState(raw)
    controller._master.lasersManager['405'].isUsable = True
    setattr(controller, failure_latch, {'405': 'Startup failure'} if failure_latch == '_failedLasers' else {'405'})
    backend = SetupModeController.__new__(SetupModeController)
    comparisons = backend._bindingControlComparisons(controller, saved, raw,
        {'kind': 'all'}, controller.getSetupModeBindingItems(saved))
    assert comparisons['laser/enabled'].status.value == 'unverified'
    power_item = 'laser/scan' if mode is LaserPowerMode.COUPLED else 'laser/live'
    assert comparisons[power_item].status.value == 'unverified'
    if mode is LaserPowerMode.SEPARATED:
        assert comparisons['laser/scan'].status.value == 'match'
    warnings = controller.applyComponentState(saved, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('405' in warning and 'unavailable' in warning for warning in warnings)
    assert all(call[1] != '405' or call[0] == 'scan' for call in controller._testCalls)
    assert any(call[1] == '488' for call in controller._testCalls)



def test_legacy_named_restore_refuses_unavailable_hardware_but_keeps_scan_setpoints():
    from imswitch.imcontrol.controller.setup_mode_apply_refusal import ComponentStateRefusal
    controller = _controller()
    controller._failedLasers = {'405': 'startup failed'}
    state = _separated_state(live_enabled=True)
    failures = controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any(isinstance(f, ComponentStateRefusal) and f.device == '405'
               and f.code == 'device_unavailable' for f in failures)
    assert ('scan', '405', 10.0) in controller._testCalls
    assert all(call[1] != '405' or call[0] == 'scan' for call in controller._testCalls)


def test_grouped_explicit_command_rejection_is_not_hidden_by_matching_cache():
    from imswitch.imcontrol.controller.setup_mode_apply_refusal import ComponentStateRefusal
    controller = _controller()
    original = controller.setLaserValue
    def reject(name, value):
        if name == '405':
            controller._noteSetupModeLaserRefusal(name, 'Power write was refused')
        else:
            original(name, value)
    controller.setLaserValue = reject
    state = controller.prepareSetupModeState(_full_state(enabled=True),
                                            selectedItems=['laser/live', 'laser/enabled'])
    warnings = controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any(isinstance(w, ComponentStateRefusal) and w.device == '405' for w in warnings)
    assert ('active', '405', True) not in controller._testCalls
    assert '_setupModeLaserCommand' not in controller.__dict__


def test_setup_mode_power_limits_use_calibrated_percent_range():
    controller = _controller()
    manager = controller._master.lasersManager['405']
    manager.usesCalibrationLookup = lambda: True
    manager.valueRangeMin = 20
    manager.valueRangeMax = 50
    assert controller._validateSetupModeDevicePower('405', 80) == 80
    with pytest.raises(ValueError, match='outside its range'):
        controller._validateSetupModeDevicePower('405', 110)


def test_runtime_enable_uncertainty_prevents_certifying_cached_on_off():
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController
    controller = _controller()
    raw = _full_state()
    saved = controller.prepareSetupModeState(raw)
    controller._laserEnableUnverified = {'405'}
    backend = SetupModeController.__new__(SetupModeController)
    comparisons = backend._bindingControlComparisons(controller, saved, raw,
        {'kind': 'all'}, controller.getSetupModeBindingItems(saved))
    assert comparisons['laser/enabled'].status.value == 'unverified'
    assert comparisons['laser/live'].status.value == 'match'
    assert comparisons['laser/scan'].status.value == 'match'
    controller._laserEnableUnverified.clear()
    comparisons = backend._bindingControlComparisons(controller, saved, raw,
        {'kind': 'all'}, controller.getSetupModeBindingItems(saved))
    assert comparisons['laser/enabled'].status.value == 'match'
