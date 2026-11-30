"""One Stop for every ImControl panel (docs/gui.rst, "Stop").

Real controllers on the simulated rigs (NI-DAQ simulator, mock cameras and
APDs, mock TriggerScope): the first click on any panel's Stop lets the
running activity finish its unit -- a scan its frame, a scan timelapse its
timepoint, tiling its tile -- and starts nothing further; a second click
stops now, exactly as the panels' Stop always did. Every wait is on an event
or a signal, never a fixed sleep.
"""
import time

import h5py
import numpy as np
import pytest
from qtpy import QtTest

from imswitch.imcontrol._test import optionsBasic
from imswitch.imcontrol.controller.controllers.RecordingController import RecordingController
from imswitch.imcontrol.model.stop_coordinator import GRACEFUL, IDLE, NOW
from imswitch.imcontrol.view.widgets.RecordingWidget import RecordingWidget

from ._scan_stop_rig import wait_until
from .test_scan_controller_advanced_orders import AdvancedRig

GRACEFUL_TEXT = 'Stopping after this frame… (click again to stop now)'


def _simulator(rig):
    return rig.master.nidaqManager._NidaqManager__scanSimulator


@pytest.fixture
def advanced(qtbot):
    rig = AdvancedRig()
    yield rig
    rig.close()


def _startLong(rig, *, repeat=False, lengths=(8.0, 8.0, 0.0), dwell=5e-3):
    rig.load(lengths=list(lengths), steps=[1.0, 1.0, 1.0], dwell=dwell)
    rig.widget.repeatBox.setChecked(repeat)
    rig.ended.clear()
    starts = []
    rig.channel.sigScanStarted.connect(lambda *a: starts.append(1))
    rig.scan.runScanAdvanced()
    assert wait_until(lambda: _simulator(rig).progress > 0.0, 5.0)
    return starts


# ---------------------------------------------------------------------------
# A plain Advanced scan
# ---------------------------------------------------------------------------

def test_first_click_finishes_the_frame_and_repeats_no_more(advanced):
    rig = advanced
    starts = _startLong(rig, repeat=True)
    rig.widget.stopButton.click()
    coordinator = rig.channel.stopCoordinator
    assert coordinator.stage == GRACEFUL
    # The panel says so, and the button takes the second click.
    assert rig.widget.stopButton.text() == GRACEFUL_TEXT
    assert rig.widget.stopButton.isEnabled()
    assert rig.widget.repeatBox.isChecked()             # the user's setting is left alone
    assert wait_until(lambda: bool(rig.ended), 20.0)
    QtTest.QTest.qWait(300)                             # no repeat frame after it
    assert rig.ended == [1] and starts == [1]
    nidaq = rig.master.nidaqManager
    assert not nidaq.runStopped                         # the frame ran to its end
    assert not rig.scan.runWasStopped()
    assert coordinator.stage == IDLE and not coordinator.participants()
    assert rig.widget.stopButton.text() == 'Stop' and not rig.widget.stopButton.isEnabled()
    assert rig.widget.scanButton.isEnabled()


def test_second_click_stops_now(advanced):
    rig = advanced
    _startLong(rig, lengths=(20.0, 20.0, 0.0), dwell=10e-3)   # seconds of scan
    rig.widget.stopButton.click()
    started = time.monotonic()
    rig.widget.stopButton.click()
    assert rig.channel.stopCoordinator.stage == NOW
    assert wait_until(lambda: bool(rig.ended), 10.0)
    assert time.monotonic() - started < 2.0             # not the rest of the frame
    assert rig.master.nidaqManager.runStopped and rig.scan.runWasStopped()
    assert wait_until(lambda: rig.channel.stopCoordinator.stage == IDLE, 5.0)
    assert rig.widget.stopButton.text() == 'Stop'


def test_the_api_is_the_same_stop(advanced):
    rig = advanced
    assert rig.channel.stopAcquisition() == IDLE         # nothing running: nothing to wait for
    _startLong(rig, lengths=(20.0, 20.0, 0.0), dwell=10e-3)
    assert rig.channel.getStopState()['activities'] == ['Scan']
    assert rig.channel.stopAcquisition() == GRACEFUL
    state = rig.channel.getStopState()
    assert state['stage'] == GRACEFUL and state['unit'] == 'frame'
    assert state['message'] == 'Stopping Scan after this frame'
    assert rig.widget.stopButton.text() == GRACEFUL_TEXT  # the panel shows a script's stop
    assert rig.channel.stopAcquisition() == NOW
    assert wait_until(lambda: bool(rig.ended), 10.0)
    assert rig.scan.runWasStopped()
    assert wait_until(lambda: rig.channel.getStopState()['stage'] == IDLE, 5.0)


def test_stop_now_from_the_api_skips_the_graceful_stage(advanced):
    rig = advanced
    _startLong(rig, lengths=(20.0, 20.0, 0.0), dwell=10e-3)
    assert rig.channel.stopAcquisition(now=True) == NOW
    assert wait_until(lambda: bool(rig.ended), 10.0)
    assert rig.scan.runWasStopped()


def test_a_stop_in_the_repeat_gap_ends_the_run_as_done(advanced):
    rig = advanced
    rig.load(lengths=[2.0, 2.0, 0.0], steps=[1.0, 1.0, 1.0], dwell=1e-3)
    rig.widget.repeatBox.setChecked(True)
    arm = rig.scan._armRepeatScan
    inGap = []

    def armThenStop():
        arm()
        if not inGap:
            inGap.append(rig.scan._repeatPending)
            rig.widget.stopButton.click()
    rig.scan._armRepeatScan = armThenStop
    starts = []
    rig.channel.sigScanStarted.connect(lambda *a: starts.append(1))
    rig.ended.clear()
    rig.scan.runScanAdvanced()
    assert wait_until(lambda: bool(rig.ended), 10.0)
    QtTest.QTest.qWait(300)
    assert inGap == [True] and starts == [1] and rig.ended == [1]
    assert not rig.scan.runWasStopped() and rig.scan.shutdownComplete()


def test_nothing_starts_while_a_stop_is_pending_and_a_panel_joins_by_registering(advanced):
    """A panel this code does not know -- here a stand-in timelapse --
    takes part by registering: Stop reaches it, and while its stop is
    pending a scan start is refused, naming what is being stopped."""
    rig = advanced
    coordinator = rig.channel.stopCoordinator
    asked = []
    timelapse = coordinator.register(
        'Timelapse', unit='timepoint',
        requestGraceful=lambda: asked.append(GRACEFUL),
        requestNow=lambda: asked.append(NOW))
    rejected = []
    rig.channel.sigScanRequestRejected.connect(rejected.append)
    try:
        assert rig.channel.stopAcquisition() == GRACEFUL and asked == [GRACEFUL]
        rig.load(lengths=[2.0, 2.0, 0.0], steps=[1.0, 1.0, 1.0], dwell=1e-3)
        rig.ended.clear()
        rig.scan.runScanAdvanced()
        assert rejected and rejected[-1] == (
            'The scan was not started: stopping Timelapse after this timepoint is in progress.')
        assert not rig.scan.isRunning and rig.scan.shutdownComplete()
        assert rig.channel.stopAcquisition() == NOW and asked == [GRACEFUL, NOW]
    finally:
        timelapse.end()
    assert coordinator.stage == IDLE
    rig.scan.runScanAdvanced()                          # and now it starts
    assert wait_until(lambda: bool(rig.ended), 10.0)


def test_a_failed_graceful_stop_escalates_to_the_immediate_stop(advanced, caplog):
    rig = advanced
    _startLong(rig, lengths=(20.0, 20.0, 0.0), dwell=10e-3)

    def broken(untickRepeat=True):
        raise RuntimeError('cannot finish')
    rig.scan.finishScanRunAfterCurrent = broken
    rig.widget.stopButton.click()
    assert 'graceful stop of Scan failed' in caplog.text
    assert rig.channel.stopCoordinator.stage == NOW
    assert wait_until(lambda: bool(rig.ended), 10.0)
    assert rig.scan.runWasStopped()


# ---------------------------------------------------------------------------
# SimpleMoNaLISA: a recorded scan timelapse (the maintainer's example)
# ---------------------------------------------------------------------------

def _plain(value):
    if isinstance(value, bytes):
        return value.decode()
    return value.item() if hasattr(value, 'item') else value


class _MoNaLISALapse:
    """SimpleMoNaLISA's ACQUIRE with Save and Timepoints, recorded by the
    real Recording controller to HDF5 (the mock camera cropped so a
    timepoint takes a few seconds, not minutes)."""

    def __init__(self, tmp_path, *, timepoints=3, interval_s=0.0):
        from .test_scan_cloak_contract import CloakRig, _moNaLISAPrepareRun
        self.rig = rig = CloakRig('SimpleMoNaLISA')
        self._finishLive = _moNaLISAPrepareRun(rig)
        self.recWidget = RecordingWidget(optionsBasic)
        self.rec = rig.factory.createController(RecordingController, self.recWidget)
        rig.main.controllers['Recording'] = self.rec
        self.events = []
        for name in ('sigScanStarted', 'sigScanDone', 'sigScanEnded',
                     'sigRecordingEnded', 'sigRecordingFailed'):
            getattr(rig.channel, name).connect(
                lambda *a, n=name: self.events.append(n))
        rig.master.detectorsManager['Camera'].crop(0, 0, 64, 64)
        self.folder = tmp_path
        self.rec.setRecFolder(str(tmp_path))
        self.rec.setRecFileFormat('HDF5')
        rig.channel.recordingWorkflow.set_scan_series_settings(
            timepoints=timepoints, interval_s=interval_s, single_file=True)
        rig.view.saveAcquireCheck.setChecked(True)
        rig.view.seriesEnabledCheck.setChecked(True)

    def count(self, name):
        return self.events.count(name)

    def start(self):
        result = self.rig.scan.runScan()
        assert result.accepted, result.reason
        assert wait_until(lambda: self.count('sigScanStarted') == 1, 10.0)

    def waitForEnd(self, timeoutS=30.0):
        return wait_until(lambda: self.count('sigRecordingEnded')
                          or self.count('sigRecordingFailed'), timeoutS)

    def timepointsInFile(self):
        """{timepoint group: (completion outcome, planned timepoints)}."""
        with h5py.File(self._file(), 'r') as handle:
            return {
                group: (handle[group]['Camera/data'].attrs['recording:completion_outcome'],
                        int(handle[group]['Camera/data'].attrs['recording:num_timepoints']))
                for group in handle if 'Camera/data' in handle[group]
            }

    def outcomesInFile(self):
        """Every completion outcome the (closed, readable) file records."""
        outcomes = []
        with h5py.File(self._file(), 'r') as handle:
            def visit(_name, node):
                outcome = node.attrs.get('recording:completion_outcome')
                if outcome is not None:
                    outcomes.append(outcome)
            visit('', handle)
            handle.visititems(visit)
        return [o.decode() if isinstance(o, bytes) else str(o) for o in outcomes]

    def lapseMarkers(self):
        """{timepoint group: the lapse-level outcome its data records}."""
        keys = ('recording:lapse_completion_outcome', 'recording:actual_timepoints',
                'recording:stop_kind')
        with h5py.File(self._file(), 'r') as handle:
            return {
                group: tuple(_plain(handle[group]['Camera/data'].attrs.get(key))
                             for key in keys)
                for group in handle if 'Camera/data' in handle[group]
            }

    def _file(self):
        files = sorted(self.folder.glob('*.hdf5'))
        assert len(files) == 1, files
        return files[0]

    def close(self):
        try:
            self._finishLive()
        finally:
            self.rig.close()


@pytest.fixture
def lapse(qtbot, tmp_path):
    lapse = _MoNaLISALapse(tmp_path)
    yield lapse
    lapse.close()


def test_monalisa_first_stop_finishes_the_timepoint_and_starts_no_more(lapse):
    rig, view = lapse.rig, lapse.rig.view
    lapse.start()
    assert not view.scanStopButton.isHidden()
    view.scanStopButton.click()                          # the ACQUIRE row's STOP
    coordinator = rig.channel.stopCoordinator
    assert coordinator.stage == GRACEFUL
    text = 'Stopping after this timepoint… (click again to stop now)'
    assert view.scanStopButton.text() == text and view.scanStopButton.isEnabled()
    assert view.stopButton.text() == text and view.stopButton.isEnabled()
    assert lapse.recWidget.recButton.text() == text      # the Recording panel shows it too
    assert 'after this timepoint' in view.messageLabel.text()

    assert lapse.waitForEnd()
    QtTest.QTest.qWait(500)                             # nothing further starts
    assert lapse.count('sigRecordingFailed') == 0 and lapse.count('sigRecordingEnded') == 1
    assert lapse.count('sigScanStarted') == 1 and lapse.count('sigScanDone') == 1
    assert lapse.count('sigScanEnded') == 1
    assert not rig.master.nidaqManager.runStopped        # its last frame was taken
    assert coordinator.stage == IDLE and not coordinator.participants()
    assert view.scanStopButton.isHidden() and view.stopButton.text() == 'STOP'
    assert lapse.recWidget.recButton.text() == 'REC'
    assert not lapse.recWidget.recButton.isChecked() and view.startButton.isEnabled()
    # The file is closed with the one complete timepoint of the three planned.
    assert lapse.timepointsInFile() == {'scan0': (b'complete', 3)}
    # ... and says that the lapse was stopped by the user after it, so a
    # reader takes the one timepoint as the whole, valid series.
    assert lapse.lapseMarkers() == {'scan0': ('stopped_early', 1, 'graceful')}
    from imswitch.improcess.model.lapse_source import (
        discover_time_lapse, plan_time_lapse, read_lapse_headers,
    )
    index = discover_time_lapse(lapse._file(), 'scan0/Camera')
    assert index.planned_count == 3 and index.stopped_after == 1
    plan = plan_time_lapse(index, read_lapse_headers(index))
    assert [slot.state for slot in plan.slots] == ['complete']


def test_monalisa_second_stop_aborts_at_once(lapse):
    rig, view = lapse.rig, lapse.rig.view
    lapse.start()
    view.scanStopButton.click()
    started = time.monotonic()
    view.scanStopButton.click()                          # second click: now
    assert rig.channel.stopCoordinator.stage == NOW
    assert lapse.waitForEnd()
    assert time.monotonic() - started < 3.0             # not the rest of the timepoint (~3.4 s)
    assert lapse.count('sigRecordingFailed') == 0       # ended, its frames kept
    assert rig.master.nidaqManager.runStopped
    assert lapse.count('sigScanStarted') == 1
    assert wait_until(lambda: rig.channel.stopCoordinator.stage == IDLE, 10.0)
    assert view.stopButton.text() == 'STOP' and lapse.recWidget.recButton.text() == 'REC'
    # The writer ended and closed the file, marked as stopped early -- the
    # timepoint itself; the lapse carries no graceful marker.
    assert set(lapse.outcomesInFile()) == {'stopped_early'}
    with h5py.File(lapse._file(), 'r') as handle:
        marked = []
        handle.visititems(lambda name, node: marked.append(name) if
                          'recording:lapse_completion_outcome' in node.attrs else None)
    assert marked == []


def test_monalisa_stop_between_timepoints_ends_the_timelapse_at_once(qtbot, tmp_path):
    lapse = _MoNaLISALapse(tmp_path, timepoints=3, interval_s=30.0)
    try:
        rig, view = lapse.rig, lapse.rig.view
        lapse.start()
        assert wait_until(lambda: lapse.count('sigScanDone') == 1, 30.0)
        assert not lapse.count('sigRecordingEnded')      # waiting for timepoint 2
        view.scanStopButton.click()                      # nothing to finish: it ends
        assert lapse.waitForEnd(10.0)
        assert lapse.count('sigRecordingFailed') == 0
        assert lapse.count('sigScanStarted') == 1 and lapse.count('sigScanEnded') == 1
        assert wait_until(lambda: rig.channel.stopCoordinator.stage == IDLE, 5.0)
        assert lapse.timepointsInFile() == {'scan0': (b'complete', 3)}
        assert lapse.lapseMarkers() == {'scan0': ('stopped_early', 1, 'graceful')}
        assert view.startButton.isEnabled()
    finally:
        lapse.close()


# ---------------------------------------------------------------------------
# The Recording panel: its own scan timelapse, stopped from REC
# ---------------------------------------------------------------------------

@pytest.fixture
def recorded(advanced, tmp_path):
    rig = advanced
    widget = RecordingWidget(optionsBasic)
    rec = rig.factory.createController(RecordingController, widget)
    rig.main.controllers['Recording'] = rec
    rec.setRecFolder(str(tmp_path))
    rec.setRecFileFormat('HDF5')
    rec.setDetectorToRecord('APD')
    rec.setRecModeScanTimelapse(3, 0.0, True)
    rig.load(lengths=[12.0, 12.0, 0.0], steps=[1.0, 1.0, 1.0], dwell=5e-3)
    events = []
    for name in ('sigScanStarted', 'sigScanEnded', 'sigRecordingEnded', 'sigRecordingFailed'):
        getattr(rig.channel, name).connect(lambda *a, n=name: events.append(n))
    return rig, rec, widget, events


def _recordingEnded(events):
    return 'sigRecordingEnded' in events or 'sigRecordingFailed' in events


def test_the_recording_panels_stop_ends_its_timelapse_after_the_timepoint(recorded):
    rig, rec, widget, events = recorded
    widget.recButton.click()                             # REC: start
    assert wait_until(lambda: 'sigScanStarted' in events, 10.0)
    widget.recButton.click()                             # REC again: the common Stop
    assert widget.recButton.isChecked()                  # still recording ...
    assert widget.recButton.text() == (
        'Stopping after this timepoint… (click again to stop now)')
    assert rig.widget.stopButton.text() == widget.recButton.text()   # ... the scan panel agrees
    assert wait_until(lambda: _recordingEnded(events), 30.0)
    QtTest.QTest.qWait(300)
    assert 'sigRecordingFailed' not in events
    assert events.count('sigScanStarted') == 1 and events.count('sigScanEnded') == 1
    assert not rig.master.nidaqManager.runStopped
    assert not widget.recButton.isChecked() and widget.recButton.text() == 'REC'
    assert rig.channel.stopCoordinator.stage == IDLE


def test_the_recording_panels_second_click_stops_now(recorded):
    rig, rec, widget, events = recorded
    widget.recButton.click()
    assert wait_until(lambda: 'sigScanStarted' in events, 10.0)
    widget.recButton.click()
    widget.recButton.click()                             # now: REC off, as it always was
    assert not widget.recButton.isChecked()
    assert wait_until(lambda: _recordingEnded(events), 10.0)
    assert 'sigRecordingFailed' not in events
    assert wait_until(lambda: rig.channel.stopCoordinator.stage == IDLE, 10.0)
    assert rig.master.nidaqManager.runStopped


def test_a_recording_is_not_started_while_a_stop_is_pending(recorded):
    rig, rec, widget, events = recorded
    blocker = rig.channel.stopCoordinator.register(
        'Timelapse', unit='timepoint', requestGraceful=lambda: True,
        requestNow=lambda: True)
    try:
        rig.channel.stopAcquisition()
        widget.recButton.click()
        assert not widget.recButton.isChecked() and not rec.isRecording()
        assert 'stopping Timelapse after this timepoint' in rec._lastRecordingFailure
    finally:
        blocker.end()


# ---------------------------------------------------------------------------
# TriggerScope: the firmware finishes its scan; force stop is "now"
# ---------------------------------------------------------------------------

def _triggerScope(withForceStop):
    from imswitch.imcontrol.model.stop_coordinator import StopCoordinator
    from .test_triggerscope_scan_lifecycle import _Controller, _setup

    class Raster(_Controller):
        def abortScan(self):
            self._requestTriggerScopeStop()

        def forceStopScan(self):
            self.forced = True
            self._failTriggerScopeScan()

    controller, master, commChannel, detector, events = _setup()
    if withForceStop:
        controller.__class__ = Raster
    else:
        controller.abortScan = controller._requestTriggerScopeStop
    commChannel.stopCoordinator = StopCoordinator()
    return controller, master, commChannel, events


def test_triggerscope_first_stop_lets_the_firmware_scan_finish():
    controller, master, channel, events = _triggerScope(withForceStop=True)
    controller._widget.repeat = True
    assert controller.runScanAdvanced(sigScanStartingEmitted=False) is True
    coordinator = channel.stopCoordinator
    assert [p.name for p in coordinator.participants()] == ['TriggerScope scan']
    assert coordinator.request_stop() == GRACEFUL
    assert controller._scanStopRequested and controller._widget.abortPending
    master.scanManager.sigScanDone.emit()                # the firmware's scan ends
    names = [event[0] for event in events]
    assert names.count('firmware-command') == 1          # no repeat
    assert 'scan-ended' in names and not getattr(controller, 'forced', False)
    assert coordinator.stage == IDLE and not coordinator.participants()


def test_triggerscope_second_stop_is_the_force_stop():
    controller, master, channel, events = _triggerScope(withForceStop=True)
    controller.runScanAdvanced(sigScanStartingEmitted=False)
    coordinator = channel.stopCoordinator
    coordinator.request_stop()
    # ImSwitch's side ends at once (the firmware may still be scanning), so
    # the stop has nothing left to wait for.
    assert coordinator.request_stop() == IDLE
    assert controller.forced and not controller.isRunning
    assert 'scan-ended' in [event[0] for event in events]
    assert coordinator.stage == IDLE


def test_triggerscope_without_a_force_stop_graceful_is_now():
    controller, master, channel, events = _triggerScope(withForceStop=False)
    controller.runScanAdvanced(sigScanStartingEmitted=False)
    coordinator = channel.stopCoordinator
    coordinator.request_stop()
    coordinator.request_stop()                           # the same stop again: nothing more
    assert controller.isRunning                          # the firmware is still scanning
    master.scanManager.sigScanDone.emit()
    assert coordinator.stage == IDLE


def test_triggerscope_start_is_refused_during_a_pending_stop():
    controller, master, channel, events = _triggerScope(withForceStop=True)
    blocker = channel.stopCoordinator.register(
        'Recording', unit='timepoint', requestGraceful=lambda: True, requestNow=lambda: True)
    channel.stopCoordinator.request_stop()
    assert controller.runScanAdvanced(sigScanStartingEmitted=False) is False
    assert 'stopping Recording after this timepoint' in controller._lastScanStartRejection
    assert master.scanManager.calls == []
    blocker.end()


# ---------------------------------------------------------------------------
# Tiling: the tile being acquired is finished, then the run ends
# ---------------------------------------------------------------------------

def test_tiling_finishes_its_tile_and_ends(monkeypatch):
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.TilingController import TilingController
    from imswitch.imcontrol.model.stop_coordinator import StopCoordinator
    from .test_tiling_stage_frame import _OffsetFrameStage, _runScanWithStage

    coordinator = StopCoordinator()
    shown = []
    captured = {}

    class _Detector:
        pixelSizeUm = [1.0, 1.0]

        def getLatestFrameShared(self):
            ctrl = captured['ctrl']
            if len(ctrl._gridPositions) == 1 and coordinator.stage == IDLE:
                # Stop pressed while the second tile is being acquired: from
                # the worker thread, like a script's stopAcquisition().
                assert coordinator.request_stop() == GRACEFUL
                ctrl._onCommonStopStateChanged()
                assert shown[-1][0] == 'graceful'
                assert 'after this tile' in shown[-1][1]
            return np.ones((4, 4), dtype=np.uint16)

    original = TilingController._runScan

    def runWithStop(ctrl, *args, **kwargs):
        captured['ctrl'] = ctrl
        ctrl._commChannel = SimpleNamespace(stopCoordinator=coordinator)
        ctrl._widget = SimpleNamespace(
            setStopState=lambda state, message='': shown.append((state, message)))
        ctrl._closed = False
        ctrl._refreshTargets = lambda: None              # dev: the target overlay
        ctrl.sigOverviewUpdated = ctrl.sigProgressUpdated = ctrl.sigRunningChanged = \
            SimpleNamespace(emit=lambda *a: None)
        ctrl.sigCellTargetingEnabled = ctrl.sigRegistrationSummary = \
            SimpleNamespace(emit=lambda *a: None)
        ctrl._registerStopParticipant()
        assert [p.name for p in coordinator.participants()] == ['Tiling']
        return original(ctrl, *args, **kwargs)

    monkeypatch.setattr(TilingController, '_runScan', runWithStop)
    positioner = _OffsetFrameStage({'X': 0.0, 'Y': 0.0})
    ctrl, _detectors = _runScanWithStage(monkeypatch, positioner, _Detector())
    assert len(ctrl._gridPositions) == 2                 # the tile in flight was finished
    assert positioner.hardware == pytest.approx({'X': 0.0, 'Y': 0.0})   # back at the origin
    assert coordinator.stage == IDLE and not coordinator.participants()
    ctrl._onCommonStopStateChanged()
    assert shown[-1][0] == 'idle'


def test_tiling_is_not_started_while_a_stop_is_pending():
    import threading
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.TilingController import TilingController
    from imswitch.imcontrol.model.stop_coordinator import StopCoordinator

    coordinator = StopCoordinator()
    blocker = coordinator.register('Scan', unit='frame', requestGraceful=lambda: True,
                                   requestNow=lambda: True)
    coordinator.request_stop()
    warnings = []
    ctrl = TilingController.__new__(TilingController)
    ctrl.__dict__.update(
        _setupInfo=SimpleNamespace(tiling=SimpleNamespace()),
        _commChannel=SimpleNamespace(stopCoordinator=coordinator),
        _scanning=False, _cellTargetingRunning=False, _closed=False,
        _activityLock=threading.Lock(), _scanThread=None,
        _logger=SimpleNamespace(warning=warnings.append, error=warnings.append),
    )
    TilingController.startTiling(ctrl)
    assert ctrl._scanning is False and ctrl._scanThread is None
    assert warnings == ['Tiling was not started: stopping Scan after this frame is in progress.']
    blocker.end()


def test_the_raster_panels_stop_shows_the_pending_stop_and_recovers(qtbot):
    from types import SimpleNamespace

    from imswitch.imcontrol.view.widgets.TriggerScopeRasterWidget import (
        TriggerScopeRasterWidget,
    )
    widget = TriggerScopeRasterWidget(SimpleNamespace())
    qtbot.addWidget(widget)
    widget.setScanButtonChecked(True)
    widget.setAbortPending(True)                         # the controller's own state
    widget.setStopState('graceful', 'Stopping after this scan… (click again to stop now)')
    assert widget.abortScanBtn.text() == (
        'Stopping after this scan… (click again to force stop)')
    assert widget.abortScanBtn.isEnabled()
    widget.setStopState('idle')
    assert widget.abortScanBtn.text() == 'Force stop / disarm'
    widget.setScanButtonChecked(False)
    assert widget.abortScanBtn.text() == 'Stop after scan' and not widget.abortScanBtn.isEnabled()
