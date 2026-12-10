"""A recording that fails after frames were written keeps its file.

The writer used to delete the whole file on any failure (a write error such
as a full disk, a failed finalize, a stalled detector), every frame recorded
before it with it. A truncated recording is worth more than none: the file
is now finalized as far as possible and kept, marked
recording:completion_outcome = stopped_early with a recording:stop_reason
naming the failure, and the recording is still reported as failed, with
where the frames were kept. A failed recording without any confirmed frames
leaves no file (or discards only its own point of a shared lapse file).
"""
import os
import threading

import h5py
import numpy as np
import pytest
import zarr

from imswitch.imcontrol.model import (
    RecMode, RecordingManager, SaveFormat, SaveMode,
)
from imswitch.imcontrol.model.managers.RecordingManager import (
    HDF5Storer, TiffStorer, ZarrStorer,
)
from imswitch.improcess.model import DataObj

from ._fake_frame_source import FakeDetector, FakeDetectorsManager

FORMATS = [
    (SaveFormat.HDF5, HDF5Storer, 'hdf5', 'CAM/data'),
    (SaveFormat.ZARR, ZarrStorer, 'zarr', 'CAM/data'),
    (SaveFormat.TIFF, TiffStorer, 'ome.tiff', None),
]


def _diskFillingStorer(base):
    """``base`` whose disk fills up once ``diskFull`` is set: the next write
    puts one frame of its batch on disk, then fails."""

    class DiskFilling(base):
        instances = []
        diskFull = threading.Event()

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.framesWritten = 0
            DiskFilling.instances.append(self)

        def writeFrames(self, detectorName, frames):
            if DiskFilling.diskFull.is_set():
                super().writeFrames(detectorName, frames[:1])
                raise OSError(28, 'No space left on device')
            super().writeFrames(detectorName, frames)
            self.framesWritten += len(frames)

    return DiskFilling


def _start(tmp_path, fmt, storer, **kwargs):
    cam = FakeDetector('CAM', shape=(6, 8))
    rm = RecordingManager(FakeDetectorsManager([cam]), storerMap={fmt: storer})
    failures, ended = [], []
    rm.sigRecordingFailed.connect(failures.append)
    rm.sigRecordingEnded.connect(lambda: ended.append(True))
    options = dict(recMode=RecMode.UntilStop)
    options.update(kwargs)
    rm.startRecording(detectorNames=['CAM'], savename=str(tmp_path / 'rec'),
                      saveMode=SaveMode.Disk, saveFormat=fmt,
                      attrs={'CAM': {}}, **options)
    assert rm.waitForAcquisitionStarted(10)
    return rm, cam, failures, ended


def _untilItFails(qtbot, rm, cam):
    """The camera keeps delivering, as a real one would: the producer learns
    of a dead writer when it next hands it frames."""
    def failed():
        if not rm.shutdownComplete():
            cam.push(1)
            return False
        return True
    qtbot.waitUntil(failed, timeout=10000)
    qtbot.wait(200)


def _load(path, dataset):
    """Frames, lifecycle and attributes of the recording, as ImProcess reads it."""
    dataObj = DataObj('rec', dataset, path=str(path))
    dataObj.checkAndLoadData()
    try:
        return (np.asarray(dataObj.data), dataObj.recording_lifecycle,
                dict(dataObj.attrs or {}))
    finally:
        dataObj.checkAndUnloadData()


@pytest.mark.parametrize('fmt, base, ext, dataset', FORMATS)
def test_a_write_failure_after_frames_keeps_them_marked_as_stopped_early(
        qtbot, tmp_path, fmt, base, ext, dataset):
    storer = _diskFillingStorer(base)
    rm, cam, failures, ended = _start(tmp_path, fmt, storer)
    cam.push(12)
    qtbot.waitUntil(lambda: storer.instances[-1].framesWritten == 12,
                    timeout=10000)
    storer.diskFull.set()
    cam.push(5)
    _untilItFails(qtbot, rm, cam)

    path = tmp_path / f'rec_CAM.{ext}'
    # Still a failure, and the message says where the frames are.
    assert ended == []
    assert len(failures) == 1
    assert 'No space left on device' in failures[0]
    assert f'kept in {path}' in failures[0]
    assert 'stopped early' in failures[0]

    data, lifecycle, _attrs = _load(path, dataset)
    # The backend confirms the first frame of the failed batch was committed.
    # Keep it as well as the earlier acknowledged batch, for every format.
    expected = 13
    assert data.shape == (expected, 6, 8)
    np.testing.assert_array_equal(data[:12, 0, 0], np.arange(12))
    assert lifecycle.writer_state == 'finalized'
    assert lifecycle.completion_outcome == 'stopped_early'
    assert lifecycle.actual_frames == expected
    assert 'No space left on device' in lifecycle.stop_reason
    assert not [issue for issue in lifecycle.issues if issue.severity == 'error']


@pytest.mark.parametrize('fmt, base, ext, dataset', FORMATS)
def test_a_failure_during_first_batch_keeps_the_committed_frame(
        qtbot, tmp_path, fmt, base, ext, dataset):
    storer = _diskFillingStorer(base)
    storer.diskFull.set()
    rm, cam, failures, ended = _start(tmp_path, fmt, storer)
    cam.push(5)
    _untilItFails(qtbot, rm, cam)

    assert ended == []
    assert len(failures) == 1
    path = tmp_path / f'rec_CAM.{ext}'
    assert path.exists() and 'kept' in failures[0]
    data, lifecycle, _attrs = _load(path, dataset)
    assert data.shape[-2:] == (6, 8)
    assert data.size == 6 * 8
    assert lifecycle.completion_outcome == 'stopped_early'
    assert lifecycle.actual_frames == 1


def _firstWriteFailingStorer(base):
    class FirstWriteFailing(base):
        fail = False

        def writeFrames(self, detectorName, frames):
            if self.fail:
                raise OSError('first write failed')
            super().writeFrames(detectorName, frames)

    return FirstWriteFailing


@pytest.mark.parametrize('fmt, base, ext, dataset', FORMATS)
def test_a_first_write_failure_without_committed_frames_removes_output(
        qtbot, tmp_path, fmt, base, ext, dataset):
    storer = _firstWriteFailingStorer(base)
    storer.fail = True
    rm, cam, failures, ended = _start(tmp_path, fmt, storer)
    cam.push(5)
    _untilItFails(qtbot, rm, cam)

    assert ended == []
    assert len(failures) == 1 and 'first write failed' in failures[0]
    assert 'kept in' not in failures[0]
    assert not (tmp_path / f'rec_CAM.{ext}').exists()


def test_a_failed_first_point_discards_the_hdf5_stage_and_claim(qtbot, tmp_path):
    storer = _firstWriteFailingStorer(HDF5Storer)
    storer.fail = True
    rm, cam, failures, ended = _start(
        tmp_path, SaveFormat.HDF5, storer, recMode=RecMode.CameraLapse,
        recFrames=5, singleLapseFile=True, recLapseTotal=2, recLapseIndex=0)
    cam.push(5)
    _untilItFails(qtbot, rm, cam)

    assert ended == []
    assert len(failures) == 1 and 'first write failed' in failures[0]
    assert rm.publishPendingHdf5Lapse() == ()
    assert not list(tmp_path.glob('rec_CAM.hdf5*'))
    assert rm._hdf5Publication.available(str(tmp_path / 'rec_CAM.hdf5'))


@pytest.mark.parametrize('fmt, base, ext', [(SaveFormat.HDF5, HDF5Storer, 'hdf5'),
                                            (SaveFormat.ZARR, ZarrStorer, 'zarr')])
def test_a_failed_first_write_of_a_later_point_keeps_the_earlier_point(
        qtbot, tmp_path, fmt, base, ext):
    storer = _firstWriteFailingStorer(base)
    options = dict(recMode=RecMode.CameraLapse, recFrames=5,
                   singleLapseFile=True, recLapseTotal=2, stallTimeout=30)
    rm, cam, failures, ended = _start(tmp_path, fmt, storer,
                                     recLapseIndex=0, **options)
    cam.push(5)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    qtbot.wait(200)
    assert not failures

    failures.clear()
    ended.clear()
    storer.fail = True
    rm.startRecording(detectorNames=['CAM'], savename=str(tmp_path / 'rec'),
                      saveMode=SaveMode.Disk, saveFormat=fmt, attrs={'CAM': {}},
                      recLapseIndex=1, **options)
    assert rm.waitForAcquisitionStarted(10)
    cam.push(5)
    _untilItFails(qtbot, rm, cam)
    assert ended == []
    assert len(failures) == 1 and 'first write failed' in failures[0]

    path = tmp_path / f'rec_CAM.{ext}'
    if fmt == SaveFormat.HDF5:
        assert not path.exists()
        assert path.with_name(path.name + '.partial').exists()
        rm.publishPendingHdf5Lapse()
        with h5py.File(path, 'r') as file:
            assert 'scan1' not in file
            data = file['scan0/CAM/data'][:]
            outcome = _text(file['scan0/CAM/data'].attrs['recording:completion_outcome'])
    else:
        file = zarr.open(str(path), mode='r')
        assert 'scan1' not in file
        data = np.asarray(file['scan0/CAM/data'])
        outcome = file['scan0/CAM/data'].attrs['recording:completion_outcome']
    assert data.shape == (5, 6, 8)
    np.testing.assert_array_equal(data[:, 0, 0], np.arange(5))
    assert outcome == 'complete'


def test_a_stalled_detector_keeps_the_frames_it_delivered(qtbot, tmp_path):
    rm, cam, failures, ended = _start(
        tmp_path, SaveFormat.HDF5, HDF5Storer,
        recMode=RecMode.SpecFrames, recFrames=20, stallTimeout=0.5)
    cam.push(7)                     # and then nothing more
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    qtbot.wait(200)

    path = tmp_path / 'rec_CAM.hdf5'
    assert ended == []
    assert len(failures) == 1
    assert 'stalled' in failures[0] and f'kept in {path}' in failures[0]
    data, lifecycle, _attrs = _load(path, 'CAM/data')
    assert data.shape == (7, 6, 8)
    assert lifecycle.completion_outcome == 'stopped_early'
    assert (lifecycle.planned_frames, lifecycle.actual_frames) == (20, 7)
    assert 'stalled' in lifecycle.stop_reason


def test_a_file_that_cannot_be_finalized_is_left_readable(qtbot, tmp_path):
    """Finalizing fails, and so does the retry that would mark it stopped
    early: the file is left in place, closed with its frames visible."""

    class _FinalizeFailing(HDF5Storer):
        def finalizeStream(self, *args, **kwargs):
            raise OSError('finalize failed')

    rm, cam, failures, ended = _start(
        tmp_path, SaveFormat.HDF5, _FinalizeFailing,
        recMode=RecMode.SpecFrames, recFrames=6)
    cam.push(6)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    qtbot.wait(200)

    path = tmp_path / 'rec_CAM.hdf5'
    assert ended == []
    assert len(failures) == 1
    assert 'finalize failed' in failures[0] and f'kept in {path}' in failures[0]
    with h5py.File(path, 'r') as file:
        assert file['CAM/data'].shape == (6, 6, 8)
        assert int(file['CAM/frames_committed'][0]) == 6
        assert int(file['CAM/stream_complete'][0]) == 1
    data, lifecycle, _attrs = _load(path, 'CAM/data')
    assert data.shape == (6, 6, 8)
    assert lifecycle.writer_state == 'finalized'
    assert lifecycle.completion_outcome == 'stopped_early'


@pytest.mark.parametrize('fmt, base, ext', [(SaveFormat.HDF5, HDF5Storer, 'hdf5'),
                                            (SaveFormat.ZARR, ZarrStorer, 'zarr')])
def test_a_failing_timepoint_keeps_the_earlier_ones_of_a_lapse_file(
        qtbot, tmp_path, fmt, base, ext):
    """A single-file lapse: the failing timepoint keeps its frames beside the
    complete earlier one."""
    storer = _diskFillingStorer(base)
    for index, failing in enumerate((False, True)):
        options = dict(recMode=RecMode.CameraLapse, recFrames=10,
                       singleLapseFile=True, recLapseTotal=2,
                       recLapseIndex=index, stallTimeout=30)
        if index == 0:
            rm, cam, failures, ended = _start(tmp_path, fmt, storer, **options)
        else:
            # The same operation owns the HDF5 reservation across points.
            failures.clear()
            ended.clear()
            rm.startRecording(detectorNames=['CAM'], savename=str(tmp_path / 'rec'),
                              saveMode=SaveMode.Disk, saveFormat=fmt,
                              attrs={'CAM': {}}, **options)
            assert rm.waitForAcquisitionStarted(10)
        if failing:
            cam.push(4)
            qtbot.waitUntil(lambda: storer.instances[-1].framesWritten == 4,
                            timeout=10000)
            storer.diskFull.set()
            cam.push(6)
            _untilItFails(qtbot, rm, cam)
        else:
            cam.push(10)
            qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
            qtbot.wait(200)
        assert bool(failures) == failing

    path = tmp_path / f'rec_CAM.{ext}'
    if fmt == SaveFormat.HDF5:
        assert not path.exists()
        rm.publishPendingHdf5Lapse()
        with h5py.File(path, 'r') as file:
            shapes = [file[f'scan{i}/CAM/data'].shape for i in (0, 1)]
            outcomes = [_text(file[f'scan{i}/CAM/data'].attrs[
                'recording:completion_outcome']) for i in (0, 1)]
    else:
        root = zarr.open(str(path), mode='r')
        shapes = [root[f'scan{i}/CAM/data'].shape for i in (0, 1)]
        outcomes = [root[f'scan{i}/CAM/data'].attrs[
            'recording:completion_outcome'] for i in (0, 1)]
    assert shapes == [(10, 6, 8), (5, 6, 8)]
    assert outcomes == ['complete', 'stopped_early']


def _text(value):
    value = np.asarray(value).reshape(-1)[0] if np.ndim(value) else value
    return value.decode() if isinstance(value, bytes) else str(value)


def test_a_writer_that_stops_draining_is_not_aborted(qtbot, tmp_path,
                                                      monkeypatch):
    """Finishing gives up on a writer that makes no progress, and reports the
    failure; the writer is left to finish, not aborted, so the frames it
    holds reach the file, marked as stopped early, once it can write again."""
    import importlib
    recording = importlib.import_module(
        'imswitch.imcontrol.model.managers.RecordingManager')
    monkeypatch.setattr(recording, 'WRITER_STALL_TIMEOUT_S', 0.3)
    hung = threading.Event()
    resume = threading.Event()
    finalized = threading.Event()

    class _HangingDisk(HDF5Storer):
        def writeFrames(self, detectorName, frames):
            if hung.is_set():
                resume.wait(10)
            super().writeFrames(detectorName, frames)

        def finalizeStream(self, *args, **kwargs):
            super().finalizeStream(*args, **kwargs)
            finalized.set()

    rm, cam, failures, ended = _start(
        tmp_path, SaveFormat.HDF5, _HangingDisk,
        recMode=RecMode.SpecFrames, recFrames=8, stallTimeout=30)
    try:
        cam.push(4)
        qtbot.wait(700)                  # written: older than the flush latency
        hung.set()
        cam.push(4)
        qtbot.waitUntil(lambda: bool(failures), timeout=10000)

        path = tmp_path / 'rec_CAM.hdf5'
        assert not rm.shutdownComplete()   # the writer is still at work
        assert ended == []
        assert len(failures) == 1
        assert 'no progress' in failures[0]
        assert f'left in place at {path}' in failures[0]
    finally:
        resume.set()
    assert finalized.wait(10)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    data, lifecycle, _attrs = _load(path, 'CAM/data')
    assert data.shape == (8, 6, 8)
    assert lifecycle.completion_outcome == 'stopped_early'
    assert 'made no progress' in lifecycle.stop_reason


@pytest.mark.parametrize('fmt, base, ext, dataset', FORMATS)
def test_user_interruption_preserves_disk_frames(qtbot, tmp_path, fmt, base, ext, dataset):
    rm, cam, failures, ended = _start(tmp_path, fmt, base,
                                     recMode=RecMode.SpecFrames, recFrames=20)
    cam.push(7)
    qtbot.waitUntil(lambda: rm._RecordingManager__recordingWorker._writerThread is not None
                    and rm._RecordingManager__recordingWorker._writerThread._currentFrames['CAM'] == 7,
                    timeout=10000)
    rm.abortRecording(wait=True)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    path = tmp_path / f'rec_CAM.{ext}'
    data, lifecycle, _attrs = _load(path, dataset)
    assert data.shape == (7, 6, 8)
    assert lifecycle.completion_outcome == 'stopped_early'
    assert lifecycle.actual_frames == 7
    assert ended == []
