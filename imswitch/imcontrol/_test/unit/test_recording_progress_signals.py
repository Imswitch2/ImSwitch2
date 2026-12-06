"""Recording progress reaches the GUI thread once per change, not once per poll.

The producer polls its detectors every FRAME_POLL_INTERVAL (0.1 ms); every
progress emit is a queued event the GUI thread has to process.
"""
from imswitch.imcontrol.model import (
    RecMode, RecordingManager, SaveFormat, SaveMode,
)

from ._fake_frame_source import FakeDetector, FakeDetectorsManager


def test_frame_progress_is_reported_only_when_the_count_changes(qtbot, tmp_path):
    cam = FakeDetector('CAM')
    rm = RecordingManager(FakeDetectorsManager([cam]))
    updates = []
    rm.sigRecordingFrameNumUpdated.connect(updates.append)
    rm.startRecording(detectorNames=['CAM'], recMode=RecMode.SpecFrames,
                      savename=str(tmp_path / 'rec'), saveMode=SaveMode.Disk,
                      saveFormat=SaveFormat.HDF5, attrs={'CAM': {}},
                      recFrames=5, stallTimeout=30)
    assert rm.waitForAcquisitionStarted(10)
    cam.push(2)
    qtbot.wait(500)                  # no new frames for half a second
    cam.push(3)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    qtbot.wait(100)

    # (0 before the first frames,) 2, 5, then the reset to 0 at the end
    assert len(updates) <= 5, updates
    assert set(updates) <= {0, 2, 5} and 2 in updates and 5 in updates
    assert updates[-1] == 0
    assert all(a != b for a, b in zip(updates, updates[1:])), updates


def test_elapsed_time_is_reported_once_per_second(qtbot, tmp_path):
    cam = FakeDetector('CAM')
    rm = RecordingManager(FakeDetectorsManager([cam]))
    updates = []
    rm.sigRecordingTimeUpdated.connect(updates.append)
    rm.startRecording(detectorNames=['CAM'], recMode=RecMode.SpecTime,
                      savename=str(tmp_path / 'rec'), saveMode=SaveMode.Disk,
                      saveFormat=SaveFormat.HDF5, attrs={'CAM': {}},
                      recTime=1.2)
    assert rm.waitForAcquisitionStarted(10)
    cam.push(2)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    qtbot.wait(100)

    assert set(updates) == {0, 1}, updates
    assert updates[-1] == 0
    assert len(updates) <= 4, updates
