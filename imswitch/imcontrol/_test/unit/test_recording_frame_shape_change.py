"""A frame-shape change under a running recording (ROI or binning changed)
stops it and keeps what it recorded, marked as stopped early with the reason.

Before, the writer failed on the first frame of the new shape and its failure
path deleted the whole HDF5/Zarr file, every earlier frame with it; a TIFF was
kept but its OME-XML described the new frame size for all planes.
"""
import time

import h5py
import numpy as np
import pytest
import tifffile
import zarr

from imswitch.imcontrol.model import (
    RecMode, RecordingManager, SaveFormat, SaveMode,
)

from ._fake_frame_source import FakeDetector, FakeDetectorsManager


def _record(qtbot, tmp_path, fmt, change):
    cam = FakeDetector('CAM', shape=(6, 8))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    failures, ended = [], []
    rm.sigRecordingFailed.connect(failures.append)
    rm.sigRecordingEnded.connect(lambda: ended.append(True))
    rm.startRecording(detectorNames=['CAM'], recMode=RecMode.UntilStop,
                      savename=str(tmp_path / 'rec'), saveMode=SaveMode.Disk,
                      saveFormat=fmt, attrs={'CAM': {}})
    assert rm.waitForAcquisitionStarted(10)
    change(cam)
    # The recording ends by itself; nobody pressed Stop.
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    qtbot.wait(200)
    return failures, ended


def _change_between_reads(cam):
    cam.push(40)
    time.sleep(0.5)                  # read and written
    cam.setFrameShape((4, 4))        # the user applies a new ROI
    cam.push(3)


def _change_within_one_read(cam):
    cam.push(5)
    cam.setFrameShape((4, 4))
    cam.push(3)                      # both shapes reach the recording at once


def _text(value):
    value = np.asarray(value).reshape(-1)[0] if np.ndim(value) else value
    return value.decode() if isinstance(value, bytes) else str(value)


def _stored(path, fmt):
    """(frames shape, completion outcome, stop reason) of the CAM recording."""
    if fmt == SaveFormat.HDF5:
        with h5py.File(path, 'r') as file:
            data = file['CAM/data']
            attrs = dict(data.attrs)
            return data.shape, _text(attrs['recording:completion_outcome']), \
                _text(attrs['recording:stop_reason'])
    if fmt == SaveFormat.ZARR:
        data = zarr.open(path, mode='r')['CAM/data']
        return data.shape, data.attrs['recording:completion_outcome'], \
            data.attrs['recording:stop_reason']
    with tifffile.TiffFile(path) as tif:
        ome = tif.pages[0].description
        shape = tif.series[0].shape
    assert 'Size' in ome
    outcome = 'stopped_early' if 'stopped_early' in ome else 'complete'
    reason = ome if 'frame shape' in ome else ''
    return shape, outcome, reason


@pytest.mark.parametrize('fmt, ext', [(SaveFormat.HDF5, 'hdf5'),
                                      (SaveFormat.ZARR, 'zarr'),
                                      (SaveFormat.TIFF, 'ome.tiff')])
def test_a_roi_change_stops_the_recording_and_keeps_the_frames_before_it(
        qtbot, tmp_path, fmt, ext):
    failures, ended = _record(qtbot, tmp_path, fmt, _change_between_reads)

    assert failures == []
    assert ended
    shape, outcome, reason = _stored(str(tmp_path / f'rec_CAM.{ext}'), fmt)
    assert shape == (40, 6, 8)
    assert outcome == 'stopped_early'
    assert 'frame shape' in reason and '(4, 4)' in reason


def test_a_roi_change_inside_one_read_keeps_the_frames_before_it(qtbot, tmp_path):
    failures, ended = _record(qtbot, tmp_path, SaveFormat.HDF5,
                              _change_within_one_read)

    assert failures == []
    shape, outcome, _reason = _stored(str(tmp_path / 'rec_CAM.hdf5'),
                                      SaveFormat.HDF5)
    assert shape == (5, 6, 8)
    assert outcome == 'stopped_early'


def test_a_recording_whose_frames_keep_their_shape_is_complete(qtbot, tmp_path):
    cam = FakeDetector('CAM', shape=(6, 8))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    rm.startRecording(detectorNames=['CAM'], recMode=RecMode.SpecFrames,
                      savename=str(tmp_path / 'rec'), saveMode=SaveMode.Disk,
                      saveFormat=SaveFormat.HDF5, attrs={'CAM': {}},
                      recFrames=4, stallTimeout=30)
    assert rm.waitForAcquisitionStarted(10)
    cam.push(4)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)

    with h5py.File(tmp_path / 'rec_CAM.hdf5', 'r') as file:
        attrs = dict(file['CAM/data'].attrs)
    assert _text(attrs['recording:completion_outcome']) == 'complete'
    assert 'recording:stop_reason' not in attrs
    assert np.asarray(attrs['recording:actual_frames']) == 4
