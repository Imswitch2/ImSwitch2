"""A recording's laser metadata carries the Scan power (``ScanValue``)."""

from imswitch.imcommon.model import SharedAttributes
from imswitch.imcontrol._test.unit.test_laser_power_contexts import _controller
from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.model import (
    LaserPowerContext,
    LaserScanPowerControl,
    LaserScanState,
)


def _ctrl(live=5.0):
    ctrl = _controller(live=live)
    ctrl._commChannel.sharedAttrs = SharedAttributes()
    # What LaserController.__init__ publishes first for each laser.
    ctrl.setSharedAttr('488', 'Value', live)
    return ctrl


def _attr(ctrl, name, attr):
    return ctrl._commChannel.sharedAttrs[('Laser', name, attr)]


def _has(ctrl, name, attr):
    return ('Laser', name, attr) in dict(ctrl._commChannel.sharedAttrs)


def test_scan_value_equals_live_while_following():
    ctrl = _ctrl()
    ctrl._publishScanPower('488')

    assert _attr(ctrl, '488', 'ScanValue') == 5.0
    assert _attr(ctrl, '488', 'ScanValueFollowsLive') is True
    assert _attr(ctrl, '488', 'ScanPowerControl') == 'direct'


def test_scan_value_follows_live_changes_and_value_stays_live():
    ctrl = _ctrl()
    ctrl._setLaserValue('488', 12.0)

    assert _attr(ctrl, '488', 'Value') == 12.0
    assert _attr(ctrl, '488', 'ScanValue') == 12.0
    assert _attr(ctrl, '488', 'ScanValueFollowsLive') is True


def test_explicit_scan_value_is_independent_of_live():
    ctrl = _ctrl()
    ctrl.setLaserPowerSetting('488', 30.0, LaserPowerContext.SCAN)

    assert _attr(ctrl, '488', 'ScanValue') == 30.0
    assert _attr(ctrl, '488', 'ScanValueFollowsLive') is False
    assert _attr(ctrl, '488', 'Value') == 5.0

    ctrl._setLaserValue('488', 7.0)
    assert _attr(ctrl, '488', 'Value') == 7.0
    assert _attr(ctrl, '488', 'ScanValue') == 30.0
    assert _attr(ctrl, '488', 'ScanValueFollowsLive') is False


def test_clearing_scan_value_follows_live_again_on_restore():
    ctrl = _ctrl()
    ctrl.setLaserPowerSetting('488', 30.0, LaserPowerContext.SCAN)
    state = {
        'lasers': {'488': {'enabled': False, 'value': 8.0, 'isBinary': False}},
        'laserOrder': ['488'], 'currentPreset': None, 'modulation': {},
    }
    ctrl.applyComponentState(
        state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE
    )

    assert _attr(ctrl, '488', 'Value') == 8.0
    assert _attr(ctrl, '488', 'ScanValue') == 8.0
    assert _attr(ctrl, '488', 'ScanValueFollowsLive') is True


def test_state_restore_republishes_explicit_scan_power():
    ctrl = _ctrl()
    state = {
        'lasers': {'488': {'enabled': False, 'value': 8.0, 'isBinary': False}},
        'scanPowers': {'488': 28.0},
        'laserOrder': ['488'], 'currentPreset': None, 'modulation': {},
    }
    ctrl.applyComponentState(
        state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE
    )

    assert _attr(ctrl, '488', 'Value') == 8.0
    assert _attr(ctrl, '488', 'ScanValue') == 28.0
    assert _attr(ctrl, '488', 'ScanValueFollowsLive') is False


def test_binary_laser_publishes_no_scan_attributes():
    ctrl = _ctrl()
    ctrl._publishAllScanPowers()

    for attr in ('ScanValue', 'ScanValueFollowsLive', 'ScanPowerControl'):
        assert not _has(ctrl, 'binary', attr)
        assert _has(ctrl, '488', attr)


def test_scan_power_control_republished_when_scan_state_changes():
    ctrl = _ctrl()
    ctrl._refreshAllLaserRows = lambda: None
    ctrl.scanLaserStateChanged({
        '488': LaserScanState(power_control=LaserScanPowerControl.AO),
    })
    assert _attr(ctrl, '488', 'ScanPowerControl') == 'ao'

    ctrl.scanLaserStateChanged({})
    assert _attr(ctrl, '488', 'ScanPowerControl') == 'direct'


def test_published_scan_value_coming_back_through_attr_changed_is_ignored():
    ctrl = _ctrl()
    ctrl.setLaserPowerSetting('488', 30.0, LaserPowerContext.SCAN)
    laser = ctrl._master.lasersManager['488']
    laser.calls.clear()

    for attr, value in (
        ('ScanValue', 99.0), ('ScanValueFollowsLive', True),
        ('ScanPowerControl', 'ao'),
    ):
        ctrl.attrChanged(('Laser', '488', attr), value)

    assert laser.calls == []
    assert ctrl._livePowerValues['488'] == 5.0
    assert ctrl._scanPowerValues == {'488': 30.0}
    assert ctrl.getLaserPowerSetting('488', 'scan') == 30.0


def test_recording_attributes_contain_the_keys():
    ctrl = _ctrl()
    ctrl.setLaserPowerSetting('488', 30.0, LaserPowerContext.SCAN)

    attrs = ctrl._commChannel.sharedAttrs.getHDF5Attributes()
    assert attrs['Laser:488:Value'] == 5.0
    assert attrs['Laser:488:ScanValue'] == 30.0
    assert attrs['Laser:488:ScanValueFollowsLive'] is False
    assert attrs['Laser:488:ScanPowerControl'] == 'direct'
    assert 'Laser:binary:ScanValue' not in attrs
