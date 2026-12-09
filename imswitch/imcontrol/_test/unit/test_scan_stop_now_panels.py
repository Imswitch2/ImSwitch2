"""Stop now, on every panel (plan scan-stop-now, Lenny 2026-10-18): the
common Stop's second click (docs/gui.rst, "Stop"; its first click lets the
frame finish -- test_common_stop.py).

On the simulated NI-DAQ with the mock APD: a scan that would run for
seconds is stopped from its panel mid-iteration. It ends within a fraction
of that time, does not repeat, drops its unfinished frame, brings its
outputs to rest -- and the Expert panel tracks the drive where the stop left
it, not "unknown".
"""
import time

import numpy as np
import pytest
from qtpy import QtTest

from ._scan_stop_rig import stop_now
from .test_scan_controller_advanced_orders import AdvancedRig
from .test_scan_controller_expert import ExpertRig, _ms_resolft


def _simulator(rig):
    return rig.master.nidaqManager._NidaqManager__scanSimulator


def _until(predicate, timeout_s):
    deadline = time.monotonic() + timeout_s
    while not predicate() and time.monotonic() < deadline:
        QtTest.QTest.qWait(20)
    return predicate()


@pytest.fixture
def advanced(qtbot):
    # The virtual sample is built once per process, on the first scan: start
    # cold, so the stop bound below does not depend on which test ran first
    # (the build, ~1 s, must happen while the scan is armed, not inside the run).
    from imswitch.imcontrol.model.managers.detectors import _mock_sample
    with _mock_sample._cacheLock:
        _mock_sample._views.clear()
        _mock_sample._densities.clear()
    rig = AdvancedRig()
    yield rig
    rig.close()


def test_the_advanced_panel_stops_a_running_scan_now(advanced):
    rig = advanced
    rig.load(lengths=[20.0, 20.0, 0.0], steps=[1.0, 1.0, 1.0], dwell=10e-3)  # seconds of scan
    rig.widget.repeatBox.setChecked(True)               # it would go on, unstopped
    assert not rig.widget.stopButton.isEnabled()
    rig.ended.clear()
    rig.scan.runScanAdvanced()
    assert _until(lambda: _simulator(rig).progress > 0.0, 5.0)
    assert rig.widget.stopButton.isEnabled() and not rig.widget.scanButton.isEnabled()
    started = time.monotonic()
    stop_now(rig.widget.stopButton)                     # the panel's own Stop, twice
    assert _until(lambda: bool(rig.ended), 5.0)
    assert time.monotonic() - started < 1.0             # not the rest of the iteration
    nidaq = rig.master.nidaqManager
    assert nidaq.runStopped and not nidaq.busy
    stop = nidaq.lastStop()
    devices, signals, _shift = nidaq._lastAnalogWrite
    for device, signal in zip(devices, signals):         # back where the scan started
        assert stop['left'][device] == pytest.approx(float(np.asarray(signal)[0]))
    assert rig.master.detectorsManager['APD']._rawReady is False   # its frame is dropped
    QtTest.QTest.qWait(300)
    assert rig.ended == [1]                              # no repeat after the stop
    assert rig.widget.scanButton.isEnabled() and not rig.widget.stopButton.isEnabled()


def test_the_expert_panel_stops_on_the_nidaq_and_tracks_where_the_stop_left_z(qtbot):
    rig = ExpertRig()
    try:
        z = rig.master.positionersManager['Z']
        z.updateTrackedPosition({'Z': 3.0})
        rig.scan.setProgram(_ms_resolft(rig, timepoints=60))   # long enough to stop
        rig.ended.clear()
        rig.scan.runScanAdvanced()
        assert _until(lambda: _simulator(rig).progress > 0.0, 5.0)
        stop_now(rig.widget.stopButton)
        assert _until(lambda: bool(rig.ended), 5.0)
        nidaq = rig.master.nidaqManager
        stop = nidaq.lastStop()
        assert stop is not None and 'Z' in stop['left']
        # Z is ramped back to its waveform's first sample -- with this
        # program's jump approach, its first position, 1 µm -- and the panel
        # tracks it there (µm = volts x 1 µm/V), not "unknown"
        devices, signals, _shift = nidaq._lastAnalogWrite
        first = float(np.asarray(signals[devices.index('Z')])[0])
        assert stop['left']['Z'] == pytest.approx(first) and first == pytest.approx(1.0)
        assert float(z.position['Z']) == pytest.approx(first * 1.0)
        assert 'Z' not in rig.scan._unknownPositions
    finally:
        rig.close()


def test_the_simple_point_scan_stop_ends_the_frame_now(qtbot):
    from .test_scan_cloak_contract import CloakRig
    rig = CloakRig('SimplePointScan')
    try:
        rig.view.setLive(True)
        rig.view.startButton.click()
        assert _until(lambda: rig.view.isRunning() and _simulator(rig).progress > 0.0, 5.0)
        rig.view.stopButton.click()
        assert 'after this frame' in rig.view.messageLabel.text()
        rig.view.stopButton.click()
        assert 'Stopped' in rig.view.messageLabel.text()
        assert rig.waitForEnd(timeoutS=2.0)
        assert rig.master.nidaqManager.runStopped
    finally:
        rig.close()


@pytest.mark.parametrize('panel', ['advanced', 'expert'])
def test_a_stop_between_two_repeat_frames_ends_the_run_stopped_not_failed(
        panel, qtbot, caplog, monkeypatch):
    """The rig logged 'Scan failed' for a Stop that landed in the re-arm gap
    between two Live frames (#83, the Simple panel): the abort failed the
    held run. On every panel the pending re-arm ends it, stopped."""
    rig = AdvancedRig() if panel == 'advanced' else ExpertRig()
    try:
        if panel == 'advanced':
            rig.load(lengths=[2.0, 2.0, 0.0], steps=[1.0, 1.0, 1.0], dwell=1e-3)
        else:
            rig.scan.setProgram(_ms_resolft(rig))
        arm, scanFailed = rig.scan._armRepeatScan, rig.scan.scanFailed
        stoppedInGap, failed, started = [], [], []

        def armThenStop():
            arm()                                       # the next frame is pending
            if not stoppedInGap:
                stoppedInGap.append(rig.scan._repeatPending)
                stop_now(rig.widget.stopButton)

        def countFailed(*args, **kwargs):
            failed.append(1)
            return scanFailed(*args, **kwargs)

        monkeypatch.setattr(rig.scan, '_armRepeatScan', armThenStop)
        monkeypatch.setattr(rig.scan, 'scanFailed', countFailed)
        rig.channel.sigScanStarted.connect(lambda *a: started.append(1))
        rig.widget.repeatBox.setChecked(True)
        rig.ended.clear()
        rig.scan.runScanAdvanced()
        assert _until(lambda: bool(rig.ended), 10.0)
        QtTest.QTest.qWait(300)                         # no frame after the stop
        assert stoppedInGap == [True]
        assert rig.ended == [1] and started == [1]
        assert failed == [] and 'Scan failed' not in caplog.text
        assert rig.scan.runWasStopped()
        assert not rig.scan.isRunning and rig.scan.shutdownComplete()
        assert rig.widget.scanButton.isEnabled() and not rig.widget.stopButton.isEnabled()
    finally:
        rig.close()
