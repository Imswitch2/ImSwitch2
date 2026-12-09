"""Cache-only positioner synchronization: no extra hardware I/O or movement."""
import importlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from qtpy import QtCore

from imswitch.imcommon.model import dirtools
from imswitch.imcommon.model.SharedAttributes import SharedAttributes
from imswitch.imcontrol.controller.controllers.PositionerController import PositionerController
from imswitch.imcontrol.model.SetupInfo import PositionerInfo
from imswitch.imcontrol.model.managers.positioners.PositionerManager import PositionerManager
from imswitch.imcontrol.model.managers.positioners.NidaqPositionerManager import NidaqPositionerManager
from imswitch.imcontrol.view.widgets import PositionerWidget

pytestmark = pytest.mark.nohardware


class _ReadbackPositioner(PositionerManager):
    def __init__(self, name, *, live=False, hide=False, positioning=True):
        super().__init__(PositionerInfo(
            managerName='TestPositioner', axes=['Z'], forPositioning=positioning,
            forScanning=True, liveUpdate=live, hide=hide,
        ), name, {'Z': 0.0})
        self.reads = 0
        self.moves = []

    @property
    def position(self):
        self.reads += 1
        return self._position

    def setPosition(self, position, axis):
        self.moves.append((position, axis))
        self._position[axis] = position

    def move(self, dist, axis):
        self.setPosition(self._position[axis] + dist, axis)


class _Managers(dict):
    def __iter__(self):
        return iter(self.items())

    def execOnAll(self, func, condition=lambda p: True):
        return {name: func(p) for name, p in self.items() if condition(p)}


class _Channel(QtCore.QObject):
    sigScanStarting = QtCore.Signal()
    sigScanEnded = QtCore.Signal()
    sigSetSpeed = QtCore.Signal(object)

    def __init__(self):
        super().__init__()
        self.sharedAttrs = SharedAttributes()


def _key(name):
    return ('Positioner', name, 'Z', 'Position')


def _text(ctrl, name):
    return ctrl._widget.pars[f'Position{name}--Z'].text()


@pytest.fixture
def make_controller(qtbot, monkeypatch):
    module = importlib.import_module(PositionerController.__module__)
    monkeypatch.setattr(module, 'getWidgetStatePersistence', Mock())
    controllers = []

    def make(*managers):
        widget = PositionerWidget({})
        qtbot.addWidget(widget)
        channel = _Channel()
        ctrl = PositionerController(
            setupInfo=None, commChannel=channel,
            master=SimpleNamespace(positionersManager=_Managers(
                (manager.name, manager) for manager in managers
            )), widget=widget, factory=None, moduleCommChannel=None,
        )
        controllers.append(ctrl)
        # Startup intentionally still uses the original hardware refresh.
        for manager in managers:
            if isinstance(manager, _ReadbackPositioner):
                manager.reads = 0
        return ctrl, channel

    yield make
    for ctrl in controllers:
        if not ctrl._trackedPositionSyncClosed:
            ctrl.closeEvent()


def test_cache_accessor_is_a_copy_and_bypasses_readback():
    stage = _ReadbackPositioner('Stage')
    snapshot = stage.getTrackedPosition()
    snapshot['Z'] = 99
    assert stage.getTrackedPosition() == {'Z': 0.0}
    assert stage.reads == 0


def test_direct_move_polls_widget_and_metadata_without_feedback(make_controller, qtbot):
    stage = _ReadbackPositioner('Stage')
    ctrl, channel = make_controller(stage)
    seen = []
    channel.sharedAttrs.sigAttributeSet.connect(lambda key, val: seen.append((key, val)))
    assert ctrl._trackedPositionTimer.interval() == 300
    assert ctrl._trackedPositionTimer.isActive()
    assert not ctrl._liveUpdateTimer.isActive()

    stage.setPosition(12.345, 'Z')
    assert channel.sharedAttrs[_key('Stage')] == 0
    qtbot.waitUntil(lambda: channel.sharedAttrs[_key('Stage')] == 12.345, timeout=1500)
    assert '12.35' in _text(ctrl, 'Stage')
    assert seen == [(_key('Stage'), 12.345)]
    assert stage.moves == [(12.345, 'Z')]
    assert stage.reads == 0
    ctrl._refreshTrackedPositions()
    assert len(seen) == 1

    # External attribute commands must still work normally.
    channel.sharedAttrs[_key('Stage')] = 7.0
    assert stage.moves[-1] == (7.0, 'Z')
    assert '7.00' in _text(ctrl, 'Stage')


def test_rapid_updates_are_coalesced_and_label_uses_display_precision(make_controller, monkeypatch):
    stage = _ReadbackPositioner('Stage')
    ctrl, channel = make_controller(stage)
    label = ctrl._widget.pars['PositionStage--Z']
    set_text = Mock(wraps=label.setText)
    monkeypatch.setattr(label, 'setText', set_text)
    for value in (1, 2, 3.001):
        stage.setPosition(value, 'Z')
    assert channel.sharedAttrs[_key('Stage')] == 0
    ctrl._refreshTrackedPositions()
    assert channel.sharedAttrs[_key('Stage')] == 3.001
    assert set_text.call_count == 1
    stage.setPosition(3.002, 'Z')
    ctrl._refreshTrackedPositions()
    assert channel.sharedAttrs[_key('Stage')] == 3.002
    assert set_text.call_count == 1
    assert stage.reads == 0
    assert len(stage.moves) == 4


def test_scan_suspension_nested_terminal_and_close(make_controller):
    stage = _ReadbackPositioner('Stage')
    ctrl, channel = make_controller(stage)
    channel.sigScanStarting.emit()
    channel.sigScanStarting.emit()
    assert not ctrl._trackedPositionTimer.isActive()
    stage.setPosition(2, 'Z')
    ctrl._refreshTrackedPositions()  # even a queued tick must be suppressed
    assert channel.sharedAttrs[_key('Stage')] == 0
    channel.sigScanEnded.emit()
    assert not ctrl._trackedPositionTimer.isActive()
    assert channel.sharedAttrs[_key('Stage')] == 0
    stage.updateTrackedPosition({'Z': 5})  # terminal tracking/restoration
    channel.sigScanEnded.emit()
    assert channel.sharedAttrs[_key('Stage')] == 5
    assert '5.00' in _text(ctrl, 'Stage')
    assert ctrl._trackedPositionTimer.isActive()
    assert stage.reads == 0
    assert stage.moves == [(2, 'Z')]
    channel.sigScanEnded.emit()  # unmatched end must not underflow
    assert ctrl._trackedPositionScanDepth == 0
    ctrl.closeEvent()
    stage.updateTrackedPosition({'Z': 6})
    channel.sigScanStarting.emit()
    channel.sigScanEnded.emit()
    ctrl._refreshTrackedPositions()
    assert not ctrl._trackedPositionTimer.isActive()
    assert channel.sharedAttrs[_key('Stage')] == 5


def test_live_update_and_hidden_devices_keep_existing_behavior(make_controller):
    live = _ReadbackPositioner('Live', live=True)
    hidden = _ReadbackPositioner('Hidden', hide=True)
    scan_only = _ReadbackPositioner('ScanOnly', positioning=False)
    ctrl, channel = make_controller(live, hidden, scan_only)
    live.setPosition(2, 'Z')
    hidden.setPosition(3, 'Z')
    scan_only.setPosition(4, 'Z')
    ctrl._refreshTrackedPositions()
    assert channel.sharedAttrs[_key('Live')] == 0
    assert live.reads == 0
    for name in ('Hidden', 'ScanOnly'):
        with pytest.raises(KeyError):
            channel.sharedAttrs[_key(name)]
    assert ctrl._liveUpdateTimer.isActive()
    channel.sigScanStarting.emit()
    assert ctrl._liveUpdateTimer.isActive()  # existing hardware timer unchanged
    channel.sigScanEnded.emit()
    assert channel.sharedAttrs[_key('Live')] == 2  # one terminal cache refresh
    assert live.reads == 0
    ctrl._refreshLiveUpdatedPositioners()
    assert live.reads == 1
    ctrl._liveUpdateEnabled['Live'] = False
    ctrl._updateLiveTimerState()
    live.setPosition(6, 'Z')
    ctrl._refreshTrackedPositions()
    assert channel.sharedAttrs[_key('Live')] == 6
    assert live.reads == 1


def test_failed_nidaq_write_does_not_publish_new_position(make_controller, monkeypatch, tmp_path):
    monkeypatch.setattr(dirtools.UserFileDirs, 'Config', str(tmp_path))
    daq = SimpleNamespace(setAnalog=Mock(return_value=True), isSimulated=True)
    stage = NidaqPositionerManager(PositionerInfo(
        managerName='NidaqPositionerManager', axes=['Z'],
        forPositioning=True, forScanning=True, analogChannel=0,
        managerProperties={'conversionFactor': 1.0, 'minVolt': 0, 'maxVolt': 10},
    ), 'Nidaq', nidaqManager=daq)
    ctrl, channel = make_controller(stage)
    stage.setPosition(2, 'Z')
    ctrl._refreshTrackedPositions()
    assert channel.sharedAttrs[_key('Nidaq')] == 2
    daq.setAnalog.return_value = False
    stage.setPosition(8, 'Z')
    ctrl._refreshTrackedPositions()
    assert channel.sharedAttrs[_key('Nidaq')] == 2
    assert '2.00' in _text(ctrl, 'Nidaq')
    assert daq.setAnalog.call_count == 2
