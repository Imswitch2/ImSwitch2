"""Laser power values that do not come from the panel's spin box (presets,
scripts, remote calls, restored state) are checked against the laser's range
before anything reaches the hardware."""

import math
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from imswitch.imcontrol.controller.controllers.LaserController import LaserController
from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.model import LaserPowerContext, LaserPowerMode


class _Laser:
    isBinary = False
    valueUnits = 'mW'

    def __init__(self, low=0, high=50, lookup=False):
        self.valueRangeMin = low
        self.valueRangeMax = high
        self._lookup = lookup
        self.calls = []

    def usesCalibrationLookup(self):
        return self._lookup

    def setValue(self, value):
        self.calls.append(('value', value))

    def setEnabled(self, enabled):
        self.calls.append(('enabled', enabled))


class _Lasers(dict):
    def __iter__(self):
        return iter(self.items())


def _controller(lasers, presets=None):
    controller = LaserController.__new__(LaserController)
    controller.__dict__.update(
        _master=SimpleNamespace(lasersManager=_Lasers(lasers)),
        _widget=Mock(),
        _logger=Mock(),
        _commChannel=SimpleNamespace(sharedAttrs={}),
        _setupInfo=SimpleNamespace(laserPresets=presets or {}, lasers={}),
        settingAttr=False,
        is_scanning=False,
        _powerMode=LaserPowerMode.SEPARATED,
        _currentPowerContext=LaserPowerContext.LIVE,
        _livePowerValues={},
        _scanPowerValues={},
        _selectedPresetByContext={},
        _scanLaserState={},
        _resumableLiveEnabledSnapshot=None,
    )
    controller.__dict__['_refreshLaserRow'] = lambda *a, **k: None
    controller.__dict__['_refreshPresetControls'] = lambda *a, **k: None
    return controller


@pytest.mark.parametrize('value', [150, 50.5, -1, math.nan, math.inf, '20', None, True])
def test_live_power_outside_range_or_not_a_number_is_refused(value):
    laser = _Laser()
    controller = _controller({'488': laser})
    with pytest.raises(ValueError, match='488'):
        controller.setLaserValue('488', value)
    assert laser.calls == []
    assert controller._livePowerValues == {}
    assert controller._commChannel.sharedAttrs == {}


@pytest.mark.parametrize('value', [0, 12.5, 50])
def test_live_power_inside_range_is_sent(value):
    laser = _Laser()
    controller = _controller({'488': laser})
    controller.setLaserValue('488', value)
    assert ('value', value) in laser.calls


def test_scan_power_outside_range_is_refused_and_not_stored():
    laser = _Laser()
    controller = _controller({'488': laser})
    with pytest.raises(ValueError, match='outside its range 0..50 mW'):
        controller.setLaserPowerSetting('488', 80, 'scan')
    assert controller._scanPowerValues == {}
    controller.setLaserPowerSetting('488', 30, 'scan')
    assert controller._scanPowerValues == {'488': 30}
    assert laser.calls == []


def test_lookup_table_laser_is_checked_against_percent():
    laser = _Laser(low=0, high=5, lookup=True)   # raw range 0..5 V, UI in %
    controller = _controller({'488': laser})
    controller.setLaserValue('488', 80)
    assert ('value', 80) in laser.calls
    with pytest.raises(ValueError, match='0..100 %'):
        controller.setLaserValue('488', 120)


def test_stale_preset_value_is_skipped_with_a_warning_naming_the_preset():
    above = _Laser(high=50)
    fine = _Laser(high=100)
    presets = {'bright': {'488': {'value': 150}, '561': {'value': 40}}}
    controller = _controller({'488': above, '561': fine}, presets)
    controller._powerMode = LaserPowerMode.COUPLED

    assert controller.loadLaserPreset('bright') is True

    assert above.calls == []                 # never sent
    assert ('value', 40) in fine.calls       # the rest of the preset still applies
    warnings = ' '.join(str(c.args[0]) for c in controller._logger.warning.call_args_list)
    assert 'Laser preset "bright"' in warnings and '150' in warnings


def test_restored_scan_power_outside_range_is_dropped():
    laser = _Laser(high=50)
    controller = _controller({'488': laser})
    warnings = controller.applyComponentState(
        {'lasers': {}, 'laserOrder': [], 'currentPreset': None, 'modulation': {},
         'scanPowers': {'488': 99}},
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    assert '488' not in controller._scanPowerValues
    assert any('99' in w for w in warnings)
