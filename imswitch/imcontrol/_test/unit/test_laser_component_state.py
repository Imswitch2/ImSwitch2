"""
Unit tests for LaserController unified state persistence (Phase 2a).

Tests the StatefulComponentMixin implementation on LaserController:
- getComponentState / applyComponentState round-trip
- STARTUP_RESTORE safety (no laser enable)
- SETUP_MODE_APPLY enables lasers
- describeComponentState returns human-readable summaries
- getComponentStateHazards detects high-power lasers
- Laser appears in setup mode component discovery
- GuiLayout is excluded from setup mode discovery
"""

import pytest
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock, patch, call

from imswitch.imcontrol.controller.controllers.LaserController import LaserController
from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.model import LaserPowerContext, LaserPowerMode


class _SingleLaserManager:
    def __init__(self, laser):
        self.laser = laser

    def __getitem__(self, name):
        return self.laser


@pytest.fixture
def mock_laser_manager():
    """Mock lasersManager with two lasers: 488nm (analog) and UV (binary)."""
    manager = MagicMock()
    
    # Create laser manager instances
    laser_488 = Mock()
    laser_488.isBinary = False
    laser_488.valueUnits = "mW"
    laser_488.valueRangeMin = 0
    laser_488.valueRangeMax = 200
    laser_488.usesCalibrationLookup = Mock(return_value=False)
    laser_488.valueDecimals = 1
    laser_488.valueRangeStep = 1.0
    laser_488.wavelength = 488
    laser_488.isModulated = True
    laser_488.freqRangeMin = 0
    laser_488.freqRangeMax = 10000
    laser_488.freqRangeInit = 1000
    laser_488.setEnabled = Mock()
    laser_488.setValue = Mock()
    laser_488.setModulationFrequency = Mock()
    laser_488.setModulationDutyCycle = Mock()
    laser_488._laserInfo = Mock()
    laser_488._laserInfo.managerProperties = {}
    
    laser_uv = Mock()
    laser_uv.isBinary = True
    laser_uv.valueUnits = ""
    laser_uv.valueRangeMin = 0
    laser_uv.valueRangeMax = 1
    laser_uv.usesCalibrationLookup = Mock(return_value=False)
    laser_uv.valueDecimals = 0
    laser_uv.valueRangeStep = None
    laser_uv.wavelength = 365
    laser_uv.isModulated = False
    laser_uv.freqRangeMin = 0
    laser_uv.freqRangeMax = 0
    laser_uv.freqRangeInit = 0
    laser_uv.setEnabled = Mock()
    laser_uv.setValue = Mock()
    laser_uv._laserInfo = Mock()
    laser_uv._laserInfo.managerProperties = {}
    
    # Make manager iterable
    lasers = {'488nm': laser_488, 'UV': laser_uv}
    manager.__iter__ = Mock(side_effect=lambda: iter(lasers.items()))
    manager.__getitem__ = Mock(side_effect=lasers.__getitem__)
    
    return manager


@pytest.fixture
def mock_widget():
    """Mock LaserWidget."""
    widget = MagicMock()
    widget.getCurrentPreset = Mock(return_value=None)
    widget.setCurrentPreset = Mock()
    widget.isLaserActive = Mock(side_effect=lambda name: False)
    widget.getValue = Mock(side_effect=lambda name: 50.0 if name == '488nm' else 0)
    widget.setValue = Mock()
    widget.setLaserActive = Mock()
    widget.setModulationEnabled = Mock()
    widget.setModulationFrequency = Mock()
    widget.setModulationDutyCycle = Mock()
    widget.addLaser = Mock()
    widget.addPreset = Mock()
    widget.setLaserEditable = Mock()
    
    # Mock laser modules with modulation controls
    module_488 = Mock()
    module_488.supportsModulation = True
    module_488.isModulationEnabled = Mock(return_value=True)
    module_488.getFrequency = Mock(return_value=2000)
    module_488.getDutyCycle = Mock(return_value=50)
    widget.laserModules = {'488nm': module_488, 'UV': None}
    
    return widget


@pytest.fixture
def mock_setupinfo():
    """Mock setupInfo."""
    setupinfo = Mock()
    setupinfo.laserPresets = {'Default': {}}
    setupinfo.deviceCategorySettings = {'lasers': {'powerMode': 'separated'}}
    setupinfo.lasers = {
        '488nm': Mock(getAnalogChannel=Mock(return_value='ao0')),
        'UV': Mock(getAnalogChannel=Mock(return_value=None), getDigitalLine=Mock(return_value='port0/line0'))
    }
    return setupinfo


@pytest.fixture
def mock_master(mock_laser_manager):
    """Mock master controller."""
    master = Mock()
    master.lasersManager = mock_laser_manager
    return master


@pytest.fixture
def mock_commchannel():
    """Mock communication channel."""
    commchannel = Mock()
    commchannel.sharedAttrs = Mock()
    commchannel.sharedAttrs.sigAttributeSet = Mock()
    commchannel.sharedAttrs.sigAttributeSet.connect = Mock()
    commchannel.sharedAttrs.__setitem__ = Mock()
    commchannel.sigScanStarting = Mock()
    commchannel.sigScanStarting.connect = Mock()
    commchannel.sigScanBuilt = Mock()
    commchannel.sigScanBuilt.connect = Mock()
    commchannel.sigScanEnded = Mock()
    commchannel.sigScanEnded.connect = Mock()
    return commchannel


@pytest.fixture
def laser_controller(mock_setupinfo, mock_commchannel, mock_master, mock_widget):
    """Create LaserController mock with necessary attributes and methods."""
    # Create a lightweight mock that has the methods we're testing
    controller = Mock(spec=LaserController)
    controller._setupInfo = mock_setupinfo
    controller._commChannel = mock_commchannel
    controller._master = mock_master
    controller._widget = mock_widget
    controller._logger = Mock()
    controller._livePowerValues = {}
    controller._scanPowerValues = {}
    controller._powerMode = LaserPowerMode.COUPLED
    controller._currentPowerContext = LaserPowerContext.LIVE
    controller._scanLaserState = {}
    controller._selectedPresetByContext = {
        LaserPowerContext.LIVE: None,
        LaserPowerContext.SCAN: None,
    }
    controller._selectedCoupledPreset = None

    # Bind the actual methods from LaserController to the mock
    controller.getComponentState = lambda: LaserController.getComponentState(controller)
    controller.applyComponentState = lambda state, applyMode: LaserController.applyComponentState(
        controller, state, applyMode=applyMode
    )
    controller.describeComponentState = lambda state: LaserController.describeComponentState(controller, state)
    controller.getComponentStateHazards = lambda state, applyMode, context=None: LaserController.getComponentStateHazards(
        controller, state, applyMode=applyMode, context=context
    )
    
    # Bind helper methods
    controller._savedLaserItemsInDisplayOrder = lambda lasers, state: LaserController._savedLaserItemsInDisplayOrder(
        controller, lasers, state
    )
    controller._currentLaserDisplayOrder = lambda: LaserController._currentLaserDisplayOrder(controller)
    controller._fmt = lambda value: LaserController._fmt(controller, value)
    controller._onOff = lambda value: LaserController._onOff(controller, value)
    controller._asFloat = lambda value: LaserController._asFloat(controller, value)
    controller._isMilliwattUnit = lambda units: LaserController._isMilliwattUnit(controller, units)
    controller._laserModuleSupportsModulation = lambda module: LaserController._laserModuleSupportsModulation(
        controller, module
    )
    controller._laserModuleModulationEnabled = lambda module: LaserController._laserModuleModulationEnabled(
        controller, module
    )
    controller._normalizeSetupModeState = lambda state, warnAmbiguous=True: LaserController._normalizeSetupModeState(
        controller, state, warnAmbiguous=warnAmbiguous
    )
    controller._setupModeApplyPlan = lambda state: LaserController._setupModeApplyPlan(
        controller, state
    )
    # Keep the real binding resolver and validation in these hardware-mocked
    # tests. A Mock for any of these helpers masks the setup-mode contract.
    for helper in ('_selectedSetupModePowerEntries', '_normalizeSetupModePowers',
                   '_setupModePresetPowers', '_validateSetupModeDevicePower',
                   '_captureSavedLaserPower', '_resolveSavedLaserPower'):
        setattr(controller, helper, getattr(LaserController, helper).__get__(controller))
    for helper in ('_canonicalPowerBinding', '_normalizeSetupModePower', '_legacyPowerBindingView',
                   '_savedPowerEntry', '_serializePresetPowers'):
        setattr(controller, helper, getattr(LaserController, helper))
    controller._resolveSetupModePowerBinding = lambda binding, **kw: LaserController._resolveSetupModePowerBinding(
        controller, binding, **kw
    )
    controller._applySetupModeLiveSection = lambda section, powers, **kw: LaserController._applySetupModeLiveSection(
        controller, section, powers, **kw
    )
    controller._applySetupModeScanPowers = lambda powers: LaserController._applySetupModeScanPowers(
        controller, powers
    )
    controller._applySetupModeStateV2 = lambda state: LaserController._applySetupModeStateV2(
        controller, state
    )
    controller._setSetupModePresetSelection = lambda context, binding: LaserController._setSetupModePresetSelection(
        controller, context, binding
    )
    controller._setupModeHazardState = lambda state: LaserController._setupModeHazardState(
        controller, state
    )
    controller._isSeparatedPowerMode = lambda: False
    controller._presetContext = lambda name: LaserController._presetContext(controller, name)
    controller._presetDefinition = lambda name: LaserController._presetDefinition(controller, name)
    controller._normalizePresetPowers = lambda raw: LaserController._normalizePresetPowers(controller, raw)
    controller._selectedPresetName = lambda context: LaserController._selectedPresetName(controller, context)
    controller._setSelectedPresetName = lambda context, name: LaserController._setSelectedPresetName(controller, context, name)
    controller._livePowerValue = lambda name: LaserController._livePowerValue(controller, name)
    controller.getLaserPowerSetting = lambda name, context=LaserPowerContext.LIVE.value: LaserController.getLaserPowerSetting(
        controller, name, context
    )

    # Mock action methods
    controller.setLaserValue = Mock()
    controller.setLaserActive = Mock()
    # These sequencing tests mock the accepted action, not the command-result
    # capture or cached-state verification (covered by setup_mode_v2 tests).
    controller._restoreSetupModeLaserActive = lambda name, active: controller.setLaserActive(name, active)
    controller._restoreSetupModeLaserPower = lambda name, value: controller.setLaserValue(
        name, controller._validateSetupModeDevicePower(name, value))
    controller.toggleModulation = Mock()
    controller.frequencyChanged = Mock()
    controller.dutyCycleChanged = Mock()
    
    return controller


def test_get_component_state(laser_controller, mock_widget):
    """Test getComponentState returns correct structure."""
    mock_widget.isLaserActive.side_effect = lambda name: name == '488nm'
    mock_widget.getValue.side_effect = lambda name: 100.0 if name == '488nm' else 0
    laser_controller._selectedPresetByContext[LaserPowerContext.LIVE] = 'Default'
    
    state = laser_controller.getComponentState()
    
    assert isinstance(state, dict)
    assert 'lasers' in state
    assert 'laserOrder' in state
    assert 'currentPreset' in state
    assert 'modulation' in state
    
    assert state['currentPreset'] is None
    assert state['livePreset'] == 'Default'
    assert state['laserOrder'] == ['488nm', 'UV']
    
    # Check 488nm laser state
    assert '488nm' in state['lasers']
    laser_488_state = state['lasers']['488nm']
    assert laser_488_state['enabled'] is True
    assert laser_488_state['value'] == 100.0
    assert laser_488_state['isBinary'] is False
    assert laser_488_state['valueUnits'] == 'mW'
    
    # Check UV laser state
    assert 'UV' in state['lasers']
    laser_uv_state = state['lasers']['UV']
    assert laser_uv_state['enabled'] is False
    assert laser_uv_state['value'] is None
    assert laser_uv_state['isBinary'] is True
    
    # Check modulation
    assert '488nm' in state['modulation']
    assert state['modulation']['488nm']['enabled'] is True
    assert state['modulation']['488nm']['frequency'] == 2000
    assert state['modulation']['488nm']['dutyCycle'] == 50


def test_get_component_state_skips_missing_modulation_controls(
    laser_controller, mock_widget
):
    """Manager metadata must not make absent modulation widgets snapshot."""
    mock_widget.laserModules['488nm'] = SimpleNamespace(supportsModulation=False)

    state = laser_controller.getComponentState()

    assert '488nm' not in state['modulation']


def test_set_laser_value_zero_forces_non_binary_laser_off():
    laser = Mock()
    laser.isBinary = False
    laser.setValue = Mock()
    laser.setEnabled = Mock()

    widget = Mock()
    widget.setValue = Mock()
    widget.setLaserActive = Mock()

    controller = LaserController.__new__(LaserController)
    controller._master = Mock(lasersManager=_SingleLaserManager(laser))
    controller._widget = widget
    controller._commChannel = SimpleNamespace(sharedAttrs={})
    controller.settingAttr = False
    controller.is_scanning = False
    controller._powerMode = LaserPowerMode.COUPLED
    controller._currentPowerContext = LaserPowerContext.LIVE
    controller._livePowerValues = {}
    controller._scanPowerValues = {}
    controller._scanLaserState = {}
    controller._setupInfo = SimpleNamespace(lasers={})

    LaserController._setLaserValue(controller, '488nm', 0)

    laser.setValue.assert_called_once_with(0)
    laser.setEnabled.assert_called_once_with(False)
    widget.setValue.assert_called_once_with('488nm', 0, emitSignal=False)
    widget.setLaserActive.assert_called_once_with(
        '488nm', False, emitSignal=False
    )
    assert controller._commChannel.sharedAttrs[('Laser', '488nm', 'Value')] == 0
    assert controller._commChannel.sharedAttrs[('Laser', '488nm', 'Enabled')] is False


def test_set_laser_value_nonzero_does_not_force_laser_off():
    laser = Mock()
    laser.isBinary = False
    laser.setValue = Mock()
    laser.setEnabled = Mock()

    widget = Mock()
    widget.setValue = Mock()
    widget.setLaserActive = Mock()

    controller = LaserController.__new__(LaserController)
    controller._master = Mock(lasersManager=_SingleLaserManager(laser))
    controller._widget = widget
    controller._commChannel = SimpleNamespace(sharedAttrs={})
    controller.settingAttr = False
    controller.is_scanning = False
    controller._powerMode = LaserPowerMode.COUPLED
    controller._currentPowerContext = LaserPowerContext.LIVE
    controller._livePowerValues = {}
    controller._scanPowerValues = {}
    controller._scanLaserState = {}
    controller._setupInfo = SimpleNamespace(lasers={})

    LaserController._setLaserValue(controller, '488nm', 1)

    laser.setValue.assert_called_once_with(1)
    laser.setEnabled.assert_not_called()
    widget.setLaserActive.assert_not_called()


@pytest.mark.parametrize('previous, requested', [(False, True), (True, False)])
def test_toggle_laser_keeps_last_accepted_state_when_manager_rejects_command(previous, requested):
    laser = Mock()
    laser.setEnabled = Mock(return_value=False)

    widget = Mock()
    controller = LaserController.__new__(LaserController)
    controller._master = Mock(lasersManager=_SingleLaserManager(laser))
    controller._widget = widget
    controller._logger = Mock()
    controller._commChannel = SimpleNamespace(sharedAttrs={})
    controller.settingAttr = False
    controller.is_scanning = False
    controller._powerMode = LaserPowerMode.COUPLED
    controller._currentPowerContext = LaserPowerContext.LIVE
    controller._resumableLiveEnabledSnapshot = None
    controller.setSharedAttr('488nm', 'Enabled', previous)

    LaserController.toggleLaser(controller, '488nm', requested)

    laser.setEnabled.assert_called_once_with(requested)
    widget.setLaserActive.assert_called_once_with('488nm', previous, emitSignal=False)
    widget.setLaserEnableUnverified.assert_called_once_with('488nm', True)
    assert controller._commChannel.sharedAttrs[('Laser', '488nm', 'Enabled')] is previous
    assert '488nm' in controller._laserEnableUnverified

    # Retrying the same last accepted state still reaches the manager, even
    # though the widget would otherwise not emit a changed-value signal.
    laser.setEnabled.return_value = True
    controller.setLaserActive('488nm', previous)
    assert laser.setEnabled.call_args_list == [call(requested), call(previous)]
    assert controller._commChannel.sharedAttrs[('Laser', '488nm', 'Enabled')] is previous
    assert '488nm' not in controller._laserEnableUnverified
    widget.setLaserEnableUnverified.assert_called_with('488nm', False)


def test_apply_component_state_startup_restore_no_enable(laser_controller, mock_widget):
    """Test STARTUP_RESTORE mode does NOT enable lasers."""
    state = {
        'lasers': {
            '488nm': {'enabled': True, 'value': 75.0, 'isBinary': False, 'valueUnits': 'mW'},
            'UV': {'enabled': True, 'value': None, 'isBinary': True, 'valueUnits': ''}
        },
        'laserOrder': ['488nm', 'UV'],
        'currentPreset': None,
        'modulation': {
            '488nm': {'frequency': 3000, 'dutyCycle': 60}
        }
    }
    
    warnings = laser_controller.applyComponentState(state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    
    # Should set power value but NOT enable
    laser_controller.setLaserValue.assert_called()
    laser_controller.setLaserActive.assert_not_called()
    
    # Should warn that enable states were not restored
    assert any('enable states not restored' in w.lower() for w in warnings)


def test_apply_component_state_setup_mode_does_enable(laser_controller, mock_widget):
    """Test SETUP_MODE_APPLY mode DOES enable lasers."""
    state = {
        'lasers': {
            '488nm': {'enabled': True, 'value': 75.0, 'isBinary': False, 'valueUnits': 'mW'},
            'UV': {'enabled': False, 'value': None, 'isBinary': True, 'valueUnits': ''}
        },
        'laserOrder': ['488nm', 'UV'],
        'currentPreset': None,
        'modulation': {}
    }
    
    warnings = laser_controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    
    # Setup-mode restore goes dark first, then re-enables only the saved ON laser.
    laser_controller.setLaserValue.assert_called()
    assert laser_controller.setLaserActive.call_args_list == [
        call('488nm', False),
        call('488nm', True),
        call('UV', False),
    ]
    
    # No warnings expected for valid state
    assert warnings == []


def test_apply_component_state_off_target_disables_before_power_write(laser_controller):
    events = []
    laser_controller.setLaserActive.side_effect = (
        lambda name, enabled: events.append(('active', name, enabled))
    )
    laser_controller.setLaserValue.side_effect = (
        lambda name, value: events.append(('value', name, value))
    )
    state = {
        'lasers': {
            '488nm': {
                'enabled': False, 'value': 150.0, 'isBinary': False, 'valueUnits': 'mW'
            }
        },
        'modulation': {},
    }

    warnings = laser_controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    )

    assert events[:2] == [
        ('active', '488nm', False),
        ('value', '488nm', 150.0),
    ]
    assert warnings == []


def test_apply_component_state_skips_power_if_disable_fails(laser_controller):
    laser_controller.setLaserActive.side_effect = RuntimeError('cannot disable')
    state = {
        'lasers': {
            '488nm': {
                'enabled': False, 'value': 150.0, 'isBinary': False, 'valueUnits': 'mW'
            }
        },
        'modulation': {},
    }

    warnings = laser_controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    )

    laser_controller.setLaserValue.assert_not_called()
    assert any('disable' in warning.lower() for warning in warnings)


def test_apply_component_state_on_target_enables_after_power_write(laser_controller):
    events = []
    laser_controller.setLaserActive.side_effect = (
        lambda name, enabled: events.append(('active', name, enabled))
    )
    laser_controller.setLaserValue.side_effect = (
        lambda name, value: events.append(('value', name, value))
    )
    state = {
        'lasers': {
            '488nm': {
                'enabled': True, 'value': 75.0, 'isBinary': False, 'valueUnits': 'mW'
            }
        },
        'modulation': {},
    }

    warnings = laser_controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    )

    assert events == [
        ('active', '488nm', False),
        ('value', '488nm', 75.0),
        ('active', '488nm', True),
    ]
    assert warnings == []


def test_apply_component_state_restores_modulation_enabled(laser_controller, mock_widget):
    state = {
        'lasers': {
            '488nm': {
                'enabled': False, 'value': 20.0, 'isBinary': False, 'valueUnits': 'mW'
            }
        },
        'modulation': {
            '488nm': {'enabled': True, 'frequency': 3000, 'dutyCycle': 60}
        },
    }

    warnings = laser_controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    )

    laser_controller.frequencyChanged.assert_called_once_with('488nm', 3000)
    laser_controller.dutyCycleChanged.assert_called_once_with('488nm', 60)
    laser_controller.toggleModulation.assert_called_once_with('488nm', True)
    mock_widget.setModulationEnabled.assert_called_once_with(
        '488nm', True, emitSignal=False
    )
    assert warnings == []


def test_apply_component_state_setup_mode_zero_value_overrides_enabled(laser_controller):
    """A saved non-binary laser at value 0 must not be re-enabled."""
    state = {
        'lasers': {
            '488nm': {'enabled': True, 'value': 0.0, 'isBinary': False, 'valueUnits': 'mW'},
        },
        'laserOrder': ['488nm'],
        'currentPreset': None,
        'modulation': {}
    }

    warnings = laser_controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
    )

    laser_controller.setLaserValue.assert_called_with('488nm', 0.0)
    laser_controller.setLaserActive.assert_called_once_with('488nm', False)
    assert warnings == []


def test_apply_component_state_missing_laser_warning(laser_controller):
    """Test warning is returned for laser not in current setup."""
    state = {
        'lasers': {
            'NonExistent': {'enabled': False, 'value': 10.0, 'isBinary': False, 'valueUnits': 'mW'}
        },
        'laserOrder': ['NonExistent'],
        'currentPreset': None,
        'modulation': {}
    }
    
    warnings = laser_controller.applyComponentState(state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    
    assert any('NonExistent' in w and 'not present' in w for w in warnings)


def test_apply_preset_skips_unavailable_and_binary_lasers(mock_laser_manager, mock_widget):
    """Preset loading should only apply power values for present non-binary lasers."""
    controller = Mock(spec=LaserController)
    controller._master = Mock(lasersManager=mock_laser_manager)
    controller._widget = mock_widget
    controller._logger = Mock()
    controller.setLaserPowerSetting = Mock()
    controller._savedPowerEntry = LaserController._savedPowerEntry
    controller._resolveSavedLaserPower = LaserController._resolveSavedLaserPower.__get__(controller)

    preset = {
        '488nm': SimpleNamespace(value=12.5),
        'UV': SimpleNamespace(value=1.0),
        'MissingLaser': SimpleNamespace(value=42.0),
    }

    LaserController.applyPreset(controller, preset)

    controller.setLaserPowerSetting.assert_called_once_with(
        '488nm', 12.5, LaserPowerContext.LIVE
    )
    assert controller._logger.warning.call_count == 2


def test_set_laser_value_writes_manager_and_updates_widget_silently(
    mock_laser_manager, mock_widget
):
    """Programmatic value changes should not depend on widget signals."""
    controller = Mock(spec=LaserController)
    controller._master = Mock(lasersManager=mock_laser_manager)
    controller._widget = mock_widget
    controller.setSharedAttr = Mock()
    controller._refuseFailedLaser = Mock(return_value=False)
    controller._setLaserValue = lambda laserName, value: LaserController._setLaserValue(
        controller, laserName, value
    )

    LaserController.setLaserValue(controller, '488nm', 37.5)

    mock_laser_manager['488nm'].setValue.assert_called_with(37.5)
    mock_widget.setValue.assert_called_with('488nm', 37.5, emitSignal=False)
    controller.setSharedAttr.assert_called_with('488nm', 'Value', 37.5)


def test_describe_component_state(laser_controller):
    """Test describeComponentState returns human-readable summary."""
    state = {
        'lasers': {
            '488nm': {'enabled': True, 'value': 100.0, 'isBinary': False, 'valueUnits': 'mW'},
            'UV': {'enabled': False, 'value': None, 'isBinary': True, 'valueUnits': ''}
        },
        'laserOrder': ['488nm', 'UV'],
        'currentPreset': 'Default',
        'scanPowers': {'488nm': 0.0},
        'modulation': {}
    }
    
    summary = laser_controller.describeComponentState(state)
    
    assert isinstance(summary, list)
    assert len(summary) > 0
    
    # Should include preset line
    assert any('preset: Default' in line for line in summary)
    
    # Should distinguish Live and Scan state.
    assert any('Live:' in line for line in summary)
    assert any('Scan:' in line for line in summary)

    # Should include laser states
    assert any('488nm' in line and 'ON' in line and '100' in line and 'mW' in line for line in summary)
    assert any('UV' in line and 'OFF' in line for line in summary)
    assert any('488nm' in line and '0' in line and '(override)' in line for line in summary)


def test_get_component_state_hazards_high_power(laser_controller):
    """Test getComponentStateHazards detects high-power laser in SETUP_MODE_APPLY."""
    state = {
        'lasers': {
            '488nm': {'enabled': True, 'value': 150.0, 'isBinary': False, 'valueUnits': 'mW'},
            'UV': {'enabled': True, 'value': None, 'isBinary': True, 'valueUnits': ''}
        },
        'laserOrder': ['488nm', 'UV'],
        'currentPreset': None,
        'modulation': {}
    }
    
    context = {'laserPowerThresholdMw': 50.0}
    hazards = laser_controller.getComponentStateHazards(
        state,
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        context=context
    )
    
    assert len(hazards) == 1
    hazard = hazards[0]
    assert hazard['kind'] == 'high_laser_power'
    assert hazard['severity'] == 'warning'
    assert '488nm' in hazard['message']
    assert '150' in hazard['message']
    assert hazard['details']['laserName'] == '488nm'
    assert hazard['details']['value'] == 150.0
    assert hazard['details']['threshold'] == 50.0


def test_get_component_state_hazards_startup_restore_none(laser_controller):
    """Test getComponentStateHazards returns empty for STARTUP_RESTORE (no enable)."""
    state = {
        'lasers': {
            '488nm': {'enabled': True, 'value': 150.0, 'isBinary': False, 'valueUnits': 'mW'}
        },
        'laserOrder': ['488nm'],
        'currentPreset': None,
        'modulation': {}
    }
    
    context = {'laserPowerThresholdMw': 50.0}
    hazards = laser_controller.getComponentStateHazards(
        state,
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE,
        context=context
    )
    
    assert hazards == []


def test_get_component_state_hazards_disabled_laser_not_flagged(laser_controller):
    """Test disabled high-power laser is not flagged as hazard."""
    state = {
        'lasers': {
            '488nm': {'enabled': False, 'value': 150.0, 'isBinary': False, 'valueUnits': 'mW'}
        },
        'laserOrder': ['488nm'],
        'currentPreset': None,
        'modulation': {}
    }
    
    context = {'laserPowerThresholdMw': 50.0}
    hazards = laser_controller.getComponentStateHazards(
        state,
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        context=context
    )
    
    assert hazards == []


def test_component_registration():
    """Test LaserController has correct canonical name attribute."""
    # Test that the class has the correct componentName attribute
    assert hasattr(LaserController, 'componentName')
    assert LaserController.componentName == 'Laser'
    assert LaserController.stateSchemaVersion == 1
    assert LaserController.legacyStateNames == ()


def test_setup_mode_discovery_includes_laser():
    """Test that Laser appears in setup mode component discovery."""
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController
    from imswitch.imcontrol.controller.basecontrollers import StatefulComponentMixin
    
    # Create a mock Laser controller that is an instance of StatefulComponentMixin
    laser_controller = Mock(spec=StatefulComponentMixin)
    gui_layout_controller = Mock(spec=StatefulComponentMixin)
    
    # Mock registry
    with patch('imswitch.imcontrol.controller.SetupModeController.getWidgetStatePersistence') as mock_registry:
        mock_registry_instance = Mock()
        mock_registry_instance.getRegisteredControllers = Mock(return_value=['Laser', 'GuiLayout'])
        mock_registry.return_value = mock_registry_instance
        
        setup_mode_controller = SetupModeController(
            controllers={'Laser': laser_controller, 'GuiLayout': gui_layout_controller}
        )
        
        components = setup_mode_controller.getSetupModeComponents()
        
        # Laser should be in the list
        assert 'Laser' in components
        # GuiLayout should NOT be in the list
        assert 'GuiLayout' not in components


def test_round_trip_state_persistence(laser_controller, mock_widget):
    """Test round-trip: getComponentState -> applyComponentState preserves state structure."""
    # Setup initial state
    mock_widget.isLaserActive.side_effect = lambda name: name == '488nm'
    mock_widget.getValue.side_effect = lambda name: 80.0 if name == '488nm' else 0
    laser_controller._selectedPresetByContext[LaserPowerContext.LIVE] = 'TestPreset'
    
    # Capture state
    state = laser_controller.getComponentState()
    
    # Verify the captured state has correct structure and values
    assert 'lasers' in state
    assert '488nm' in state['lasers']
    assert state['lasers']['488nm']['value'] == 80.0
    assert state['lasers']['488nm']['enabled'] is True
    assert state['livePreset'] == 'TestPreset'
    assert state['currentPreset'] is None
    
    # Apply state in STARTUP_RESTORE mode should succeed without errors
    warnings = laser_controller.applyComponentState(state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    
    # Enable states not restored warning should be present
    assert any('enable states not restored' in w.lower() for w in warnings)
