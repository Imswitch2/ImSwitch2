"""A detector quarantined by a stop fault comes back by itself.

On the rig the PMT's teardown timed out once (a native NI-DAQ stop that took
5 s), the PMT was marked FAULTED, and every later scan left it out ("PMT is
not in this scan") with nothing telling the user why or how to get it back:
the only recovery, retryStop, ran at shutdown. Now the next scan retries the
stop of a faulted detector when that is safe and takes it back once it
succeeds; one whose NI-DAQ task is stuck in the driver stays out, named with
the reason, until the driver lets go of the task.
"""
import logging
import sys
import threading

import pytest

from imswitch.imcontrol.model.managers._scan_execution import ScanExecutionCoordinator

from .test_detectors_manager_leases import manager  # noqa: F401  (fixture)
from imswitch.imcontrol.model.managers._acquisition_leases import LeasePurpose


@pytest.fixture
def coordinator(manager):  # noqa: F811
    for name, detector in manager._subManagers.items():
        detector.isScanDriven = name != 'FOCUSCAM'
    manager._selectedDetectors = {'CAM', 'APD'}
    manager._queuedSelectionChanges = {}
    return ScanExecutionCoordinator(manager, None, logger=logging.getLogger('test'))


def _faultBySlowStop(manager, monkeypatch, name):  # noqa: F811
    module = sys.modules['imswitch.imcontrol.model.managers.DetectorsManager']
    monkeypatch.setattr(module, 'DETECTOR_STOP_TIMEOUT_MS', 20)
    release = threading.Event()
    manager[name].stopAcquisition = lambda: release.wait(5)
    manager.release(manager.acquire([name], LeasePurpose.SCAN))
    assert manager.isDetectorFaulted(name)
    return release


def test_a_detector_faulted_by_a_slow_stop_is_back_in_the_next_scan(
        manager, coordinator, monkeypatch):  # noqa: F811
    release = _faultBySlowStop(manager, monkeypatch, 'APD')
    # its stop is still in the driver: left out, not retried on top of it
    assert coordinator.composeParticipants() == ['CAM']
    release.set()
    manager._detectorStopOperations['APD']['thread'].join(2)
    assert sorted(coordinator.composeParticipants()) == ['APD', 'CAM']
    assert not manager.isDetectorFaulted('APD')


def test_a_detector_whose_stop_still_fails_stays_out_and_says_why(
        manager, coordinator, caplog):  # noqa: F811
    manager['APD'].failStop = True
    manager.release(manager.acquire(['APD'], LeasePurpose.SCAN))
    with caplog.at_level(logging.WARNING):
        assert coordinator.composeParticipants() == ['CAM']
        assert coordinator.composeParticipants() == ['CAM']
    assert manager.isDetectorFaulted('APD')
    left = [r.getMessage() for r in caplog.records if 'left out of this scan' in r.getMessage()]
    assert len(left) == 1 and 'APD' in left[0]     # named once, not every repeat


def test_a_stuck_input_task_keeps_its_detector_out_until_it_is_released(
        manager, coordinator):  # noqa: F811
    assert manager.quarantineDetector('APD', 'its NI-DAQ task "APD" did not stop')
    assert manager.isDetectorFaulted('APD')
    assert 'did not stop' in manager.faultReason('APD')
    assert coordinator.composeParticipants() == ['CAM']      # not "recovered" past it
    assert manager.releaseQuarantine('APD')
    assert not manager.isDetectorFaulted('APD')
    assert sorted(coordinator.composeParticipants()) == ['APD', 'CAM']
    assert not manager.quarantineDetector('timer', 'not a detector')
