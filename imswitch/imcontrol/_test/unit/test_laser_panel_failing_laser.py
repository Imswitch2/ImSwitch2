"""One laser that fails its start-up initialisation must not take the Laser
panel (and every other laser) with it: it is greyed out and named, reported
through the start-up report, and refuses commands; the others work."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from imswitch.imcontrol.model.devices import (
    DeviceConnectionState,
    DeviceId,
    DeviceManagerStatusMixin,
    startupIssues,
)
from imswitch.imcontrol.model.devices.supervisor import DeviceSupervisor
from imswitch.imcontrol.model.managers.MultiManager import MultiManager


class _Laser(DeviceManagerStatusMixin):
    """A laser answering every call, unless told to fail one."""
    isBinary = False
    isModulated = False
    valueRangeMin, valueRangeMax, valueRangeStep = 0, 100, 1
    valueUnits, valueDecimals, wavelength = 'mW', 1, 488
    rawValueUnits = 'mW'  # the panel also asks for the uncalibrated unit
    freqRangeMin = freqRangeMax = freqRangeInit = 0

    def __init__(self, name, fail=()):
        self.name = name
        self.fail = set(fail)
        self.calls = []
        self._setConnected('ok')

    def usesCalibrationLookup(self):
        return False

    def _do(self, what, *args):
        self.calls.append((what,) + args)
        if what in self.fail:
            raise TimeoutError(f'No reply for {what}')
        return True

    def setEnabled(self, enabled):
        return self._do('setEnabled', enabled)

    def setValue(self, value, *a, **k):
        return self._do('setValue', value)

    def setScanModeActive(self, active):
        return self._do('setScanModeActive', active)

    def setModulationEnabled(self, enabled):
        return self._do('setModulationEnabled', enabled)


class _Group(MultiManager):
    def __init__(self, lasers):
        super().__init__({}, 'lasers')
        self._subManagers.update(lasers)


class _Attrs(dict):
    sigAttributeSet = MagicMock()


def _build(qtbot, lasers):
    from imswitch.imcontrol.controller.controllers.LaserController import LaserController
    from imswitch.imcontrol.model.SetupInfo import SetupInfo as ViewSetupInfo
    from imswitch.imcontrol.view.widgets.LaserWidget import LaserWidget

    widget = LaserWidget(None)
    qtbot.addWidget(widget)
    comm = MagicMock()
    comm.sharedAttrs = _Attrs()
    group = _Group(lasers)
    controller = LaserController(
        setupInfo=ViewSetupInfo(), commChannel=comm,
        master=SimpleNamespace(lasersManager=group, deviceLifecycleService=None),
        widget=widget, factory=None, moduleCommChannel=MagicMock())
    return controller, widget


def _enabled(widget, name):
    return widget.laserModules[name].enableButton.isEnabled()


def test_all_good_is_unchanged(qtbot):
    a, b = _Laser('488'), _Laser('561')
    controller, widget = _build(qtbot, {'488': a, '561': b})
    assert controller._failedLasers == {}
    assert a.calls[0] == ('setEnabled', False) and ('setValue', 0) in a.calls
    assert _enabled(widget, '488') and _enabled(widget, '561')
    assert widget.laserModules['488'].toolTip() == ''
    assert startupIssues(DeviceSupervisor(
        SimpleNamespace(lasersManager=_Group({'488': a, '561': b}))).getHardwareStatuses()) == ()


@pytest.mark.parametrize('failing_call', ['setEnabled', 'setValue'])
def test_a_laser_failing_its_startup_call_is_greyed_named_and_reported(qtbot, failing_call):
    bad, good = _Laser('561', fail={failing_call}), _Laser('488')
    controller, widget = _build(qtbot, {'561': bad, '488': good})   # must not raise

    assert set(controller._failedLasers) == {'561'}
    reason = controller._failedLasers['561']
    assert '561' in reason and 'No reply for' in reason
    module = widget.laserModules['561']
    assert not _enabled(widget, '561') and '561' in module.toolTip()
    assert 'Hardware' in module.toolTip()                      # how to reconnect
    # the other laser is initialised and live
    assert good.calls[0] == ('setEnabled', False) and _enabled(widget, '488')
    assert widget.laserModules['488'].toolTip() == ''
    # reported through the start-up report
    statuses = DeviceSupervisor(
        SimpleNamespace(lasersManager=_Group({'561': bad, '488': good}))).getHardwareStatuses()
    issues = startupIssues(statuses)
    assert [i.name for i in issues] == ['561'] and bad.connectionState is DeviceConnectionState.ERROR

    if failing_call == 'setEnabled':
        assert 'could not be switched off at start-up; its state is unknown' in reason
        assert '561' in controller._laserStateUnknown
        # nothing claims it is off: no Enabled=False is published for it
        assert ('Laser', '561', 'Enabled') not in controller._commChannel.sharedAttrs
    else:
        assert '561' not in controller._laserStateUnknown


def test_slot_calls_on_a_failed_laser_are_refused_without_raising(qtbot):
    bad, good = _Laser('561', fail={'setEnabled'}), _Laser('488')
    controller, widget = _build(qtbot, {'561': bad, '488': good})
    bad.fail.clear()
    bad.calls.clear()
    controller.toggleLaser('561', True)
    controller.valueChanged('561', 20)
    controller.toggleModulation('561', True)
    controller.frequencyChanged('561', 5)
    controller.dutyCycleChanged('561', 5)
    assert bad.calls == []                         # nothing reached the laser
    good.calls.clear()
    controller.toggleLaser('488', True)
    controller.valueChanged('488', 20)
    assert ('setEnabled', True) in good.calls and ('setValue', 20) in good.calls
    # a real error from a working laser is not hidden
    good.fail.add('setEnabled')
    with pytest.raises(TimeoutError):
        controller.toggleLaser('488', True)


def test_reconnect_brings_the_failed_laser_back(qtbot):
    bad = _Laser('561', fail={'setEnabled'})
    controller, widget = _build(qtbot, {'561': bad, '488': _Laser('488')})
    assert not _enabled(widget, '561')
    bad.fail.clear()
    bad._setConnected('reconnected')
    controller._deviceLifecycleChanged(SimpleNamespace(
        affected_device_ids=(DeviceId('laser', '561'),), deactivated_device_ids=()))
    assert controller._failedLasers == {} and _enabled(widget, '561')
    assert widget.laserModules['561'].toolTip() == ''
    bad.calls.clear()
    controller.toggleLaser('561', True)
    assert bad.calls == [('setEnabled', True)]


def test_a_failed_reconnect_leaves_it_greyed(qtbot):
    bad = _Laser('561', fail={'setEnabled'})
    controller, widget = _build(qtbot, {'561': bad})
    controller._deviceLifecycleChanged(SimpleNamespace(
        affected_device_ids=(DeviceId('laser', '561'),), deactivated_device_ids=()))
    assert '561' in controller._failedLasers and not _enabled(widget, '561')


def test_shutdown_attempts_every_laser_even_when_one_raises(qtbot):
    bad = _Laser('561', fail={'setEnabled'})
    mid = _Laser('405', fail={'setScanModeActive', 'setValue', 'setEnabled'})
    good = _Laser('488')
    controller, widget = _build(qtbot, {'561': bad, '405': mid, '488': good})
    for laser in (bad, mid, good):
        laser.calls.clear()
    controller.closeEvent()                         # must not raise
    for laser in (bad, mid, good):
        assert ('setEnabled', False) in laser.calls, laser.name
    assert ('setValue', 0) in good.calls and ('setScanModeActive', False) in good.calls
    bad.fail.clear()
    bad.calls.clear()
    controller.closeEvent()                         # a late success is fine
    assert bad.calls[0] == ('setEnabled', False)


def test_rejected_off_keeps_last_accepted_toggle_with_uncertainty_indicator(qtbot):
    laser = _Laser('488')
    controller, widget = _build(qtbot, {'488': laser})
    controller.setLaserActive('488', True)
    button = widget.laserModules['488'].enableButton
    assert button.isChecked() and button.text() == 'On'

    original = laser.setEnabled
    laser.setEnabled = lambda enabled: False
    controller.setLaserActive('488', False)
    assert button.isChecked() and button.text() == 'On ?'
    assert 'unverified' in button.toolTip()
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Enabled')] is True

    laser.setEnabled = original
    controller.setLaserActive('488', False)
    assert not button.isChecked() and button.text() == 'Off'
    assert controller._commChannel.sharedAttrs[('Laser', '488', 'Enabled')] is False


def test_a_laser_that_lost_its_connection_while_running_is_switched_off_at_shutdown(qtbot):
    # One serial timeout marks a laser not usable. It was treated as absent
    # ("dark") at close and got no switch-off at all, while it may be on.
    lost, good = _Laser('561'), _Laser('488')
    controller, widget = _build(qtbot, {'561': lost, '488': good})
    lost._setConnectionError(TimeoutError('No reply'))
    lost.calls.clear()

    controller.closeEvent()

    assert lost.calls[0] == ('setEnabled', False)      # emission off first
    assert ('setValue', 0) in lost.calls


def test_a_lost_laser_that_does_not_answer_the_switch_off_is_asked_once(qtbot):
    lost = _Laser('561')
    controller, widget = _build(qtbot, {'561': lost})
    lost._setConnectionError(TimeoutError('No reply'))
    lost.fail = {'setEnabled', 'setValue', 'setScanModeActive'}
    lost.calls.clear()

    controller.closeEvent()                             # must not raise

    assert lost.calls == [('setEnabled', False)]        # no further timeouts


def test_a_laser_that_was_never_there_is_not_asked_at_shutdown(qtbot):
    absent = _Laser('561')
    controller, widget = _build(qtbot, {'561': absent})
    absent._absent = True
    absent._setConnectionError(OSError('port not found'))
    absent.calls.clear()

    controller.closeEvent()

    assert absent.calls == []
