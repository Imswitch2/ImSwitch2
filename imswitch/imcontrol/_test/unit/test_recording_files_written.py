"""RecordingManager.sigFilesWritten: the trigger of the after-recording actions.

Real HDF5 / TIFF / Zarr files in tmp_path. The contract: one record, with the
paths of closed files on disk, after a successful recording or a snap; nothing
for an aborted recording, a RAM-only one, or a point of a single-file lapse
before its file is complete.
"""
import os

import h5py
import numpy as np
import pytest
import zarr

from imswitch.imcontrol.model import (
    DetectorsManager, RecMode, RecordingManager, SaveFormat, SaveMode,
)
from imswitch.imcontrol.model.recording_actions import FILES_RECORDING, FILES_SNAP
from . import detectorInfosBasic

NAME = next(iter(detectorInfosBasic))


def _manager():
    manager = RecordingManager(DetectorsManager(detectorInfosBasic, updatePeriod=100))
    records = []
    manager.sigFilesWritten.connect(records.append)
    return manager, records


def _record(qtbot, manager, tmp_path, saveFormat, saveMode=SaveMode.Disk, **kwargs):
    with qtbot.waitSignal(manager.sigRecordingEndedDetailed, timeout=30000):
        manager.startRecording(
            detectorNames=[NAME], recMode=kwargs.pop('recMode', RecMode.SpecFrames),
            savename=str(tmp_path / 'rec'), saveMode=saveMode, saveFormat=saveFormat,
            attrs={NAME: {}}, recFrames=kwargs.pop('recFrames', 5), **kwargs)
    qtbot.waitUntil(manager.shutdownComplete, timeout=10000)


@pytest.mark.parametrize('saveFormat,suffix,formatName', [
    (SaveFormat.HDF5, '.hdf5', 'hdf5'), (SaveFormat.TIFF, '.ome.tiff', 'tiff'),
    (SaveFormat.ZARR, '.zarr', 'zarr')])
def test_a_successful_recording_announces_its_closed_files(qtbot, tmp_path, saveFormat,
                                                           suffix, formatName):
    manager, records = _manager()
    _record(qtbot, manager, tmp_path, saveFormat)
    qtbot.waitUntil(lambda: bool(records), timeout=5000)
    assert len(records) == 1
    record = records[0]
    assert record.kind == FILES_RECORDING and record.detectors == (NAME,)
    assert record.saveFormat == formatName
    assert len(record.paths) == 1
    assert os.path.basename(record.paths[0]).startswith('rec')
    assert record.paths[0].endswith(suffix)
    assert all(os.path.exists(p) for p in record.paths)
    path = record.paths[0]
    if saveFormat == SaveFormat.HDF5:
        with h5py.File(path, 'r') as file:  # closed: opens for reading at once
            assert file[f'{NAME}/data'].shape[0] == 5
    elif saveFormat == SaveFormat.ZARR:
        assert os.path.isdir(path) and zarr.open_group(path, mode='r')


def test_an_aborted_recording_announces_nothing(qtbot, tmp_path):
    manager, records = _manager()
    manager.startRecording(
        detectorNames=[NAME], recMode=RecMode.UntilStop, savename=str(tmp_path / 'rec'),
        saveMode=SaveMode.Disk, saveFormat=SaveFormat.HDF5, attrs={NAME: {}})
    assert manager.waitForAcquisitionStarted(10)
    qtbot.wait(300)
    manager.abortRecording()
    qtbot.waitUntil(manager.shutdownComplete, timeout=10000)
    qtbot.wait(300)
    assert records == []


def test_a_ram_only_recording_writes_no_file_and_announces_nothing(qtbot, tmp_path):
    manager, records = _manager()
    _record(qtbot, manager, tmp_path, SaveFormat.HDF5, saveMode=SaveMode.RAM)
    qtbot.wait(300)
    assert records == [] and not list(tmp_path.iterdir())


def test_disk_and_ram_announces_the_disk_file(qtbot, tmp_path):
    manager, records = _manager()
    _record(qtbot, manager, tmp_path, SaveFormat.HDF5, saveMode=SaveMode.DiskAndRAM)
    qtbot.waitUntil(lambda: bool(records), timeout=5000)
    assert all(os.path.exists(p) for p in records[0].paths)


@pytest.mark.parametrize('saveFormat,suffix', [(SaveFormat.HDF5, '.h5'),
                                               (SaveFormat.TIFF, '.ome.tiff')])
def test_a_snap_announces_the_files_it_wrote(tmp_path, saveFormat, suffix):
    manager, records = _manager()
    manager.snap([NAME], str(tmp_path / 'snap'), SaveMode.Disk, saveFormat, {NAME: {}})
    assert len(records) == 1 and records[0].kind == FILES_SNAP
    assert [os.path.basename(p) for p in records[0].paths] == [f'snap_{NAME}{suffix}']
    assert records[0].detectors == (NAME,)
    assert os.path.getsize(records[0].paths[0]) > 0


def test_a_ram_only_snap_announces_nothing(tmp_path):
    manager, records = _manager()
    manager.snap([NAME], str(tmp_path / 'snap'), SaveMode.RAM, SaveFormat.HDF5, {NAME: {}})
    assert records == []


def test_a_stored_tile_snap_announces_its_path(tmp_path):
    manager, records = _manager()
    paths = manager.snapImagesPrev({NAME: np.zeros((4, 4), np.uint16)}, str(tmp_path / 'tile'),
                                   SaveFormat.TIFF, {NAME: {}})
    assert len(records) == 1 and list(records[0].paths) == paths and records[0].kind == FILES_SNAP


@pytest.mark.parametrize('saveFormat,suffix', [(SaveFormat.HDF5, 'hdf5'), (SaveFormat.ZARR, 'zarr')])
def test_a_single_file_lapse_announces_its_file_once_it_is_complete(qtbot, tmp_path,
                                                                    saveFormat, suffix):
    manager, records = _manager()
    for index in range(2):
        _record(qtbot, manager, tmp_path, saveFormat, recMode=RecMode.CameraLapse,
                recFrames=1, singleLapseFile=True, recLapseTotal=2, recLapseIndex=index,
                recLapseIntervalS=3600)
        qtbot.wait(200)
        if index == 0:
            assert records == []  # the first point: the lapse file is not complete
    if saveFormat == SaveFormat.HDF5:
        assert records == []  # staged until published
        manager.publishPendingHdf5Lapse()
    qtbot.waitUntil(lambda: bool(records), timeout=5000)
    assert len(records) == 1 and os.path.exists(records[0].paths[0])
    assert records[0].paths[0].endswith(f'.{suffix}')


def test_separate_lapse_files_are_announced_per_point(qtbot, tmp_path):
    manager, records = _manager()
    for index in range(2):
        _record(qtbot, manager, tmp_path, SaveFormat.TIFF, recMode=RecMode.CameraLapse,
                recFrames=1, singleLapseFile=False, recLapseTotal=2, recLapseIndex=index,
                recLapseIntervalS=3600)
        qtbot.waitUntil(lambda n=index + 1: len(records) == n, timeout=5000)
    assert len({r.paths for r in records}) == 2


# -- stopped early: announced, flagged ---------------------------------------------------------------


def _stoppedEarlyManager():
    manager, records = _manager()
    manager.sigRecordingStartedDetailed.connect(
        lambda generation: manager._noteSessionStoppedEarly(generation, 'ended before the planned frames'))
    return manager, records


@pytest.mark.parametrize('saveFormat', [SaveFormat.HDF5, SaveFormat.ZARR])
def test_a_recording_that_stopped_early_is_announced_with_the_flag(qtbot, tmp_path, saveFormat):
    manager, records = _stoppedEarlyManager()
    _record(qtbot, manager, tmp_path, saveFormat)
    qtbot.waitUntil(lambda: bool(records), timeout=5000)
    assert len(records) == 1 and records[0].stoppedEarly is True
    assert os.path.exists(records[0].paths[0])


def test_a_complete_recording_is_not_flagged(qtbot, tmp_path):
    manager, records = _manager()
    _record(qtbot, manager, tmp_path, SaveFormat.HDF5)
    qtbot.waitUntil(lambda: bool(records), timeout=5000)
    assert records[0].stoppedEarly is False


def test_a_stopped_early_hdf5_lapse_is_announced_flagged_when_published(qtbot, tmp_path):
    manager, records = _manager()
    _record(qtbot, manager, tmp_path, SaveFormat.HDF5, recMode=RecMode.CameraLapse,
            recFrames=1, singleLapseFile=True, recLapseTotal=2, recLapseIndex=0,
            recLapseIntervalS=3600)
    qtbot.wait(200)
    assert records == []
    manager.publishPendingHdf5Lapse()  # early STOP after point 0 of 2
    qtbot.waitUntil(lambda: bool(records), timeout=5000)
    assert len(records) == 1 and records[0].stoppedEarly is True
    assert records[0].paths[0].endswith('.hdf5') and os.path.exists(records[0].paths[0])


def test_a_stopped_early_zarr_lapse_is_announced_flagged_by_the_terminal(qtbot, tmp_path):
    manager, records = _manager()
    _record(qtbot, manager, tmp_path, SaveFormat.ZARR, recMode=RecMode.CameraLapse,
            recFrames=1, singleLapseFile=True, recLapseTotal=2, recLapseIndex=0,
            recLapseIntervalS=3600)
    qtbot.wait(200)
    assert records == []
    record = manager.announceStoppedLapseFile()  # the operation terminal after an early STOP
    assert record is not None and record.stoppedEarly is True and records == [record]
    assert os.path.isdir(record.paths[0])


def test_a_complete_zarr_lapse_is_not_announced_a_second_time_by_the_terminal(qtbot, tmp_path):
    manager, records = _manager()
    for index in range(2):
        _record(qtbot, manager, tmp_path, SaveFormat.ZARR, recMode=RecMode.CameraLapse,
                recFrames=1, singleLapseFile=True, recLapseTotal=2, recLapseIndex=index,
                recLapseIntervalS=3600)
        qtbot.wait(200)
    qtbot.waitUntil(lambda: bool(records), timeout=5000)
    assert manager.announceStoppedLapseFile() is None
    assert len(records) == 1 and records[0].stoppedEarly is False


def test_zarr_snap_and_disk_and_ram_snap_announce_their_files(tmp_path):
    manager, records = _manager()
    manager.snap([NAME], str(tmp_path / 'z'), SaveMode.Disk, SaveFormat.ZARR, {NAME: {}})
    manager.snap([NAME], str(tmp_path / 'd'), SaveMode.DiskAndRAM, SaveFormat.TIFF, {NAME: {}})
    assert len(records) == 2 and all(os.path.exists(p) for r in records for p in r.paths)
