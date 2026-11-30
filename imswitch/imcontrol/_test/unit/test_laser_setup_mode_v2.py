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
    controller = _controller(LaserPowerMode.SEPARATED)
    # 405 has no explicit Scan override and therefore currently follows Live.
    options = {
        'powerMode': 'separated',
        'sections': [
            {'id': 'live', 'included': False, 'bindingKind': 'snapshot'},
            {'id': 'scan', 'included': True, 'bindingKind': 'snapshot'},
        ],
    }

    state = controller.prepareSetupModeState(_full_state(), captureOptions=options)

    assert state['capturedPowerMode'] == 'separated'
    assert state['live']['included'] is False
    assert state['scan']['powerBinding']['value'] == {'405': 1.0, '488': 20.0}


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


def test_coupled_capture_records_coupled_mode_without_nested_live_scan():
    controller = _controller(LaserPowerMode.COUPLED)
    options = {
        'powerMode': 'coupled',
        'sections': [
            {'id': 'coupled', 'included': True, 'bindingKind': 'snapshot'},
        ],
    }

    state = controller.prepareSetupModeState(
        _full_state(enabled=True, p405=3.0, p488=4.0), captureOptions=options
    )

    assert state['capturedPowerMode'] == 'coupled'
    assert 'coupled' in state
    assert 'live' not in state
    assert 'scan' not in state
    assert state['coupled']['powerBinding']['value'] == {'405': 3.0, '488': 4.0}


def test_separated_live_only_capture_marks_scan_not_included():
    controller = _controller(LaserPowerMode.SEPARATED)
    options = {
        'powerMode': 'separated',
        'sections': [
            {'id': 'live', 'included': True, 'bindingKind': 'snapshot'},
            {'id': 'scan', 'included': False, 'bindingKind': 'snapshot'},
        ],
    }

    state = controller.prepareSetupModeState(_full_state(), captureOptions=options)

    assert state['capturedPowerMode'] == 'separated'
    assert state['live']['included'] is True
    assert state['scan'] == {'included': False}


def test_old_scan_power_state_normalizes_as_separated():
    controller = _controller(LaserPowerMode.SEPARATED)
    old = _full_state(enabled=False, p405=1.0, p488=2.0)
    old['scanPowers'] = {'488': 25.0}

    normalized, warnings = controller._normalizeSetupModeState(old)

    assert warnings == []
    assert normalized['capturedPowerMode'] == 'separated'
    assert normalized['scan']['powerBinding']['powers'] == {'405': 1.0, '488': 25.0}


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


def test_update_live_only_preserves_old_scan_payload_exactly():
    controller = _controller(LaserPowerMode.SEPARATED)
    old = _separated_state(live=True, scan=True)
    old['scan']['futureField'] = {'keep': True}
    candidate = controller.prepareSetupModeState(
        _full_state(p405=3.0, p488=4.0, scan_powers={'405': 30.0, '488': 40.0}),
        captureOptions=controller.getSetupModeUpdateCaptureOptions(old),
        previousState=old,
    )

    merged = controller.mergeSetupModeState(old, candidate, selectedParts=['live'])

    assert merged['scan'] == old['scan']
    assert merged['live'] != old['live']


def test_update_scan_only_preserves_old_live_payload_exactly():
    controller = _controller(LaserPowerMode.SEPARATED)
    old = _separated_state(live=True, scan=True)
    old['live']['futureField'] = {'keep': True}
    candidate = controller.prepareSetupModeState(
        _full_state(p405=3.0, p488=4.0, scan_powers={'405': 30.0, '488': 40.0}),
        captureOptions=controller.getSetupModeUpdateCaptureOptions(old),
        previousState=old,
    )

    merged = controller.mergeSetupModeState(old, candidate, selectedParts=['scan'])

    assert merged['live'] == old['live']
    assert merged['scan'] != old['scan']


def test_coupled_update_options_remain_visually_flat():
    controller = _controller(LaserPowerMode.COUPLED)
    options = controller.getSetupModeUpdateCaptureOptions(None)

    assert options['powerMode'] == 'coupled'
    assert len(options['sections']) == 1
    assert options['sections'][0]['id'] == 'coupled'
    assert options['sections'][0]['label'] is None
    assert options['sections'][0]['checkable'] is False


def test_changed_power_mode_update_uses_current_separated_semantics():
    controller = _controller(LaserPowerMode.SEPARATED)
    old = {
        'laserSetupModeStateVersion': 2,
        'capturedPowerMode': 'coupled',
        'laserOrder': ['405', '488'],
        'coupled': {
            'powerBinding': {
                'kind': 'preset',
                'presetName': '3D',
                'fallbackPowers': {'405': 10.0, '488': 20.0},
            },
            'lasers': {},
            'modulation': {},
        },
    }

    options = controller.getSetupModeUpdateCaptureOptions(old)
    scan = next(section for section in options['sections'] if section['id'] == 'scan')

    assert options['powerMode'] == 'separated'
    assert options['notice']
    assert scan['bindingKind'] == 'preset'
    assert scan['presetName'] == '3D'
    assert scan['fallbackPowers'] == {'405': 10.0, '488': 20.0}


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


def test_granular_live_and_scan_powers_do_not_restore_other_lasers():
    controller = _controller()
    saved = controller.prepareSetupModeState(_full_state())
    state = controller.selectSetupModeStateItems(
        saved, selectedItems=['laser/405/live_power', 'laser/488/scan_power']
    )
    assert state['livePowers'] == {'405': 1.0}
    assert state['scanPowers'] == {'488': 20.0}
    assert state['enabled'] == {}

    controller._testCalls.clear()
    warnings = controller.applySetupModeState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['laser/405/live_power', 'laser/488/scan_power'],
    )
    assert warnings == []
    assert controller._testCalls == [('value', '405', 1.0), ('scan', '488', 20.0)]


def test_granular_coupled_scan_power_is_saved_dormant_without_live_changes():
    controller = _controller(power_mode=LaserPowerMode.COUPLED)
    saved = controller.prepareSetupModeState(_full_state())
    scan = controller.selectSetupModeStateItems(
        saved, selectedItems=['laser/488/scan_power']
    )
    assert scan['scanPowers'] == {'488': 20.0}
    controller._testCalls.clear()
    warnings = controller.applySetupModeState(
        scan, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['laser/488/scan_power'],
    )
    assert warnings == []
    assert controller._testCalls == [('scan', '488', 20.0)]


def test_granular_laser_does_not_enable_after_failed_power_restore():
    controller = _controller()
    controller.setLaserValue = Mock(side_effect=RuntimeError('bad setpoint'))
    state = {
        'granularLaserSetupModeVersion': 1,
        'livePowers': {'405': 99}, 'scanPowers': {},
        'enabled': {'405': True},
    }
    warnings = controller.applySetupModeState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['laser/405/live_power', 'laser/405/enabled'],
    )
    assert any('bad setpoint' in text for text in warnings)
    assert any('kept OFF' in text for text in warnings)
    assert ('active', '405', True) not in controller._testCalls


def test_follow_laser_compares_raw_setpoint_not_recaptured_preset():
    from imswitch.imcontrol.controller.setup_mode_bindings import compareBinding, ComparisonStatus
    controller = _controller()
    controller._setupInfo.laserPresets = {'Imaging': {'488': {'value': 50.0}, '405': {'value': 10.0}}}
    state = controller.prepareSetupModeState(_full_state(), captureOptions={
        'powerMode': 'separated', 'sections': [
            {'id': 'live', 'included': True, 'bindingKind': 'preset', 'presetName': 'Imaging'},
            {'id': 'scan', 'included': False},
        ]})
    assert state['live']['powerBinding'] == {'kind': 'follow', 'reference': 'Imaging',
                                            'fallback': {'405': 10.0, '488': 50.0}}
    key = 'laser/488/live_power'
    entry = controller.getSetupModeBindingItems(state)[key]
    actual = controller.getSetupModeObservedItemValues(_full_state(p488=40.0))
    assert compareBinding(entry.binding, actual[key], entry.spec).status == ComparisonStatus.MISMATCH
    actual = controller.getSetupModeObservedItemValues(_full_state(p488=50.0))
    assert compareBinding(entry.binding, actual[key], entry.spec).status == ComparisonStatus.MATCH
    del controller._setupInfo.laserPresets['Imaging']
    entry = controller.getSetupModeBindingItems(state)[key]
    assert compareBinding(entry.binding, actual[key], entry.spec).status == ComparisonStatus.UNVERIFIED
    powers, warnings = controller._resolveSetupModePowerBinding(state['live']['powerBinding'])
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
    assert candidate['scan']['powerBinding']['fallback'] == {'405': 1.0, '488': 70.0}


def test_coupled_whole_state_does_not_compare_dormant_scan_overrides():
    controller = _controller(LaserPowerMode.COUPLED)
    saved = controller.prepareSetupModeState(_full_state())
    assert 'laser/488/scan_power' in controller.getSetupModeStateItemValues(saved)
    assert 'laser/488/scan_power' not in controller.getSetupModeBindingItems(saved)
    assert 'laser/488/scan_power' not in controller.getSetupModeExpectedItemValues(saved)


def test_manager_grouped_binding_edit_preserves_other_laser_state():
    controller = _controller(LaserPowerMode.SEPARATED)
    controller._setupInfo.laserPresets = {'Imaging': {'context': 'live', 'powers': {'488': {'value': 40.0}}}}
    controller.getLaserInfo = Mock(return_value={'min': 0, 'max': 100})
    old = controller.prepareSetupModeState(_full_state(enabled=True))
    rows = controller.getSetupModeFullBindingEditors(old)
    assert set(rows) == {'power-binding/live', 'power-binding/scan'}
    followed = controller.patchSetupModeFullBindingValues(old, {
        'power-binding/live': {'kind': 'follow', 'reference': 'Imaging'}})
    assert followed['live']['powerBinding'] == {
        'kind': 'follow', 'reference': 'Imaging', 'fallback': {'405': 1.0, '488': 40.0}}
    assert followed['scan'] == old['scan']
    assert followed['live']['lasers'] == old['live']['lasers']
    fixed = controller.patchSetupModeFullBindingValues(followed, {
        'power-binding/live': {'kind': 'fixed', 'value': {'405': 1.0, '488': 30.0}}})
    assert fixed['live']['powerBinding'] == {'kind': 'fixed', 'value': {'405': 1.0, '488': 30.0}}
    assert not controller._testCalls


def test_scoped_laser_capture_ignores_whole_component_follow_policy():
    controller = _controller(LaserPowerMode.SEPARATED)
    controller._setupInfo.laserPresets = {'Imaging': {'context': 'live', 'powers': {'488': {'value': 40.0}}}}
    opts = {'powerMode': 'separated', 'sections': [
        {'id': 'live', 'bindingKind': 'preset', 'presetName': 'Imaging'},
        {'id': 'scan', 'included': False}]}
    old = controller.prepareSetupModeState(_full_state(), captureOptions=opts)
    state, warnings = controller.prepareScopedSetupModeState(_full_state(p488=25.0),
        captureOptions=opts, previousState=old, selectedItems=['laser/488/live_power'])
    assert not warnings
    assert state['livePowers'] == {'488': 25.0}
    assert state['scanPowers'] == {}
    assert controller.getSetupModeFullBindingEditors(state) == {}


def test_missing_reference_fallback_respects_current_device_limits():
    controller = _controller()
    state = _separated_state(live=True, scan=True, live_enabled=True)
    for section in ('live', 'scan'):
        state[section]['powerBinding'] = {'kind': 'follow', 'reference': 'deleted',
                                          'fallback': {'405': 250.0, '488': 20.0}}
    warnings = controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('fallback' in warning for warning in warnings)
    assert any('outside valid range' in warning for warning in warnings)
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


def test_granular_zero_power_does_not_enable_emission():
    controller = _controller()
    state = {'granularLaserSetupModeVersion': 1, 'livePowers': {'405': 0.0},
             'scanPowers': {}, 'enabled': {'405': True}}
    controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['laser/405/live_power', 'laser/405/enabled'])
    assert ('active', '405', False) in controller._testCalls
    assert ('active', '405', True) not in controller._testCalls


def test_update_missing_legacy_reference_without_fallback_retains_binding():
    controller = _controller()
    state = _separated_state(live=True, scan=False)
    state['live']['powerBinding'] = {'kind': 'preset', 'presetName': 'deleted'}
    updated = controller.prepareSetupModeState(_full_state(p488=99.0), previousState=state)
    assert updated['live']['powerBinding'] == {'kind': 'follow', 'reference': 'deleted'}
    with pytest.raises(ValueError, match='unavailable'):
        controller._resolveSetupModePowerBinding(updated['live']['powerBinding'])


@pytest.mark.parametrize('changedSection', ['live', 'scan'])
def test_update_preview_marks_only_changed_followed_laser_section(changedSection):
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController

    controller = _controller()
    controller._setupInfo.laserPresets = {
        'Live': {'405': {'value': 1.0}, '488': {'value': 2.0}},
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
    assert candidate[changedSection]['powerBinding'] == saved[changedSection]['powerBinding']
    # Live also captures numerical laser metadata, so its definition diff may
    # already be nonempty. Scan has no such metadata to reveal the mismatch.
    if changedSection == 'scan':
        assert candidate == saved
    backend = SetupModeController.__new__(SetupModeController)
    backend._logger = Mock()
    backend._getModeAwareControllers = lambda: {'Laser': controller}
    diff = backend.diffModeComponentsStructured({'Laser': saved}, {'Laser': candidate},
        runtimeStateByComponent={'Laser': raw}, stateScopes={'Laser': {'kind': 'all'}})['Laser']
    assert diff['changed']
    assert [section['id'] for section in diff['sections'] if section['changed']] == [changedSection]
    lines = next(section['lines'] for section in diff['sections'] if section['id'] == changedSection)
    assert any('(expected)' in line for line in lines)
    assert any('(current)' in line for line in lines)
    assert not controller._testCalls
