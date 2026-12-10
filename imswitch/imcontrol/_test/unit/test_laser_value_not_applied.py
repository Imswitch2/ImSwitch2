"""A laser power the manager reports as not applied (``setValue`` or the
zero-power switch-off returning False) is not shown as applied: the panel and
the shared attributes that scripts and the mock optics read keep the last
applied state."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from imswitch.imcontrol.model.devices.status import DeviceNotConnectedError

from imswitch.imcontrol.controller.controllers.LaserController import LaserController
from imswitch.imcontrol.model import LaserPowerContext, LaserPowerMode


class _Laser:
    isBinary = False
    valueUnits = 'mW'
    valueRangeMin = 0
    valueRangeMax = 100

    def __init__(self, valueApplies=True, offApplies=True):
        self.valueApplies = valueApplies
        self.offApplies = offApplies
        self.calls = []

    def usesCalibrationLookup(self):
        return False

    def setValue(self, value):
        self.calls.append(('value', value))
        return None if self.valueApplies else False

    def setEnabled(self, enabled):
        self.calls.append(('enabled', enabled))
        return None if self.offApplies else False


class _Lasers(dict):
    def __iter__(self):
        return iter(self.items())


def _controller(laser):
    controller = LaserController.__new__(LaserController)
    controller.__dict__.update(
        _master=SimpleNamespace(lasersManager=_Lasers({'488': laser})),
        _widget=Mock(),
        _logger=Mock(),
        _commChannel=SimpleNamespace(sharedAttrs={
            ('Laser', '488', 'Value'): 20, ('Laser', '488', 'Enabled'): True}),
        settingAttr=False,
        is_scanning=False,
        _powerMode=LaserPowerMode.COUPLED,
        _currentPowerContext=LaserPowerContext.LIVE,
        _livePowerValues={'488': 20},
        _scanPowerValues={},
        _resumableLiveEnabledSnapshot=None,
        _lastAcceptedLaserEnabled={'488': True},
        _laserEnableUnverified=set(),
        _scanLaserState={},
        _setupInfo=SimpleNamespace(lasers={}),
    )
    controller.__dict__['_refreshLaserRow'] = lambda *a, **k: None
    return controller


def test_power_not_applied_keeps_the_last_applied_value():
    laser = _Laser(valueApplies=False)
    controller = _controller(laser)

    controller.setLaserValue('488', 60)

    assert laser.calls == [('value', 60)]
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Value')] == 20
    assert controller.getLaserPowerSetting('488') == 20
    controller._widget.setValue.assert_called_with('488', 20, emitSignal=False)
    assert controller._logger.warning.called


def test_zero_power_that_did_not_apply_is_not_shown_as_off():
    laser = _Laser(valueApplies=False, offApplies=False)
    controller = _controller(laser)

    controller.setLaserValue('488', 0)

    # The switch-off is still attempted: it is the safe direction.
    assert laser.calls == [('value', 0), ('enabled', False)]
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Value')] == 20
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Enabled')] is True
    controller._widget.setLaserActive.assert_not_called()


def test_zero_power_applied_but_switch_off_refused_still_shows_on():
    laser = _Laser(offApplies=False)
    controller = _controller(laser)

    controller.setLaserValue('488', 0)

    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Value')] == 0
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Enabled')] is True
    controller._widget.setLaserActive.assert_not_called()


def test_zero_power_whose_value_failed_but_switch_off_worked_is_shown_off():
    laser = _Laser(valueApplies=False)
    controller = _controller(laser)

    controller.setLaserValue('488', 0)

    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Value')] == 20
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Enabled')] is False
    controller._widget.setLaserActive.assert_called_with('488', False, emitSignal=False)



def test_setup_mode_explicit_power_refusal_even_when_cache_matches():
    import pytest
    laser = _Laser(valueApplies=False)
    controller = _controller(laser)
    with pytest.raises(RuntimeError, match='refused'):
        controller._restoreSetupModeLaserPower('488', 20)
    assert laser.calls == [('value', 20)]
    assert controller.getLaserPowerSetting('488') == 20


def test_named_off_retries_even_if_checkbox_already_off():
    import pytest
    laser = _Laser(offApplies=False)
    controller = _controller(laser)
    controller._widget.isLaserActive.return_value = False
    for _ in range(2):
        with pytest.raises(RuntimeError, match='refused'):
            controller._restoreSetupModeLaserActive('488', False)
    assert laser.calls == [('enabled', False), ('enabled', False)]


@pytest.mark.parametrize('error', [TimeoutError('no reply'), DeviceNotConnectedError('disconnected')])
def test_enable_communication_failure_retains_last_accepted_state(error):
    laser = _Laser()
    controller = _controller(laser)
    controller.setSharedAttr('488', 'Enabled', True)
    laser.setEnabled = Mock(side_effect=error)
    if isinstance(error, DeviceNotConnectedError):
        controller.toggleLaser('488', False)
    else:
        with pytest.raises(TimeoutError):
            controller.toggleLaser('488', False)
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Enabled')] is True
    controller._widget.setLaserActive.assert_called_with('488', True, emitSignal=False)
    controller._widget.setLaserEnableUnverified.assert_called_with('488', True)
    assert '488' in controller._laserEnableUnverified


def test_rejected_shared_attribute_edit_restores_controller_published_value():
    laser = _Laser(offApplies=False)
    controller = _controller(laser)
    key = ('Laser', '488', 'Enabled')
    controller.setSharedAttr('488', 'Enabled', True)

    # SharedAttributes stores the requested value before emitting its signal.
    controller._commChannel.sharedAttrs[key] = False
    controller._widget.setLaserActive.side_effect = (
        lambda name, active, emitSignal=True:
        controller.toggleLaser(name, active) if emitSignal else None)
    controller.attrChanged(key, False)

    assert laser.calls == [('enabled', False)]
    assert controller._commChannel.sharedAttrs[key] is True
    assert controller._lastAcceptedLaserEnabled['488'] is True


def test_named_enable_restore_refusal_does_not_publish_off():
    laser = _Laser(offApplies=False)
    controller = _controller(laser)
    controller.setSharedAttr('488', 'Enabled', True)
    with pytest.raises(RuntimeError, match='ON/OFF command was refused'):
        controller._restoreSetupModeLaserActive('488', False)
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Enabled')] is True
    assert '488' in controller._laserEnableUnverified


def test_scan_handoff_darkens_unknown_emission_even_if_last_state_was_off():
    laser = _Laser(offApplies=False)
    controller = _controller(laser)
    controller.setSharedAttr('488', 'Enabled', False)
    controller.toggleLaser('488', True)
    controller._widget.isLaserActive.return_value = False
    controller._scanOwnedDevices = Mock(return_value=['488'])
    controller._scanLiveSuppressed = False
    laser.offApplies = True
    controller._suppressParticipatingLiveForScan(['488'])
    assert laser.calls == [('enabled', True), ('enabled', False)]
    assert controller._scanLiveEnabledSnapshot == {'488': False}
    assert '488' not in controller._laserEnableUnverified


def test_failed_resume_does_not_replace_last_accepted_on_with_off():
    laser = _Laser(offApplies=False)
    controller = _controller(laser)
    controller._powerMode = LaserPowerMode.SEPARATED
    controller._resumableLiveEnabledSnapshot = {'488': True}
    controller.setSharedAttr('488', 'Enabled', True)
    controller._widget.setLaserActive.side_effect = (
        lambda name, active, emitSignal=True:
        controller.toggleLaser(name, active) if emitSignal else None)
    controller._widget.isLaserActive.return_value = True
    controller.powerContextChanged = Mock()
    assert controller.resumeLiveIllumination() is False
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Enabled')] is True
    assert '488' in controller._laserEnableUnverified
