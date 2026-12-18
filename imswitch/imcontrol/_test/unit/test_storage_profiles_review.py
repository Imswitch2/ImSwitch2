"""Storage profiles, from an independent review of the bundle.

Each test pins one way a profile that was accepted at start used to fail (or
mislead) later: a chunk the HDF5 library cannot hold, a profile edited between
the timepoints of a lapse, snaps and tilings that were refused one by one with
nothing on screen, recordings the reader side could not open, and a record that
said something other than what was written.
"""
import json
import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcontrol.model import RecMode, RecordingManager, SaveFormat, SaveMode
from imswitch.imcontrol.model import storage_profiles as sp

from ._fake_frame_source import FakeDetector, FakeDetectorsManager
from .test_tiling_workflow_run import harness  # noqa: F401 - fixture


@pytest.fixture
def userfile(tmp_path, monkeypatch):
    path = tmp_path / 'storage_profiles.json'
    monkeypatch.setattr(sp, 'default_user_profiles_path', lambda: str(path))
    return path


def _write(path, **profile):
    path.write_text(json.dumps({'version': 1, 'profiles': [profile]}))


def _file(tmp_path, name):
    import glob
    [path] = glob.glob(str(tmp_path / f'{name}*.hdf5'))
    return path


def _record(qtbot, rm, cam, tmp_path, name, frames=3, **kwargs):
    rm.startRecording(detectorNames=[cam.name], recMode=RecMode.SpecFrames, recFrames=frames,
                      savename=str(tmp_path / name), saveMode=SaveMode.Disk,
                      saveFormat=SaveFormat.HDF5, attrs={cam.name: {}}, **kwargs)
    assert rm.waitForAcquisitionStarted(10)
    with cam._lock:
        cam._queue.extend([np.zeros(cam._shape, np.uint16)] * frames)
    qtbot.waitUntil(rm.shutdownComplete, timeout=20000)
    qtbot.wait(100)


# --- 1. the chunk cap -------------------------------------------------------------

@pytest.mark.parametrize('shape, chunk_frames', [((64, 64), 600000), ((2048, 2048), 512)])
def test_a_chunk_that_hdf5_cannot_hold_is_refused_before_the_recording_starts(
        qtbot, tmp_path, userfile, shape, chunk_frames):
    _write(userfile, name='Huge', codec='gzip', chunk_frames=chunk_frames)
    cam = FakeDetector('CAM', shape=shape)
    rm = RecordingManager(FakeDetectorsManager([cam]))
    rm.setStorageProfile('Huge')
    with pytest.raises(RuntimeError, match=r'at most 1 GiB.*Lower chunk_frames to \d+'):
        rm.startRecording(detectorNames=['CAM'], recMode=RecMode.SpecFrames, recFrames=10,
                          savename=str(tmp_path / 'rec'), saveMode=SaveMode.Disk,
                          saveFormat=SaveFormat.HDF5, attrs={'CAM': {}})
    assert os.listdir(tmp_path) == [userfile.name]          # nothing was created
    assert not rm.waitForAcquisitionStarted(0.01)            # no detector was armed


def test_a_chunk_below_the_cap_is_accepted_and_written(qtbot, tmp_path, userfile):
    _write(userfile, name='Big', codec='gzip', chunk_frames=64)
    cam = FakeDetector('CAM', shape=(16, 16))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    rm.setStorageProfile('Big')
    _record(qtbot, rm, cam, tmp_path, 'ok')
    import h5py
    with h5py.File(_file(tmp_path, 'ok')) as f:
        assert f['CAM/data'].chunks[0] == 64


def test_the_cap_is_a_per_chunk_byte_limit_and_the_default_rule_never_hits_it():
    frame = (2048, 2048)                       # 8 MiB as uint16
    assert sp.chunk_size_problem(sp.StorageProfile('p', chunk_frames=128), np.uint16, frame) == ''
    assert 'at most 1 GiB' in sp.chunk_size_problem(
        sp.StorageProfile('p', chunk_frames=129), np.uint16, frame)
    # Default rule: 4 MiB target, 1..32 frames; a 2 GiB frame is one frame, never refused.
    for shape in ((8, 8), frame, (32768, 32768)):
        assert sp.chunk_size_problem(sp.DEFAULT_PROFILE, np.uint16, shape) == ''
    # A single frame bigger than the cap is the camera's size, not the profile's choice.
    assert sp.chunk_size_problem(sp.StorageProfile('p', chunk_frames=1), np.uint16, (32768, 32768)) == ''


def test_the_writers_chunks_never_exceed_the_cap_even_when_unchecked():
    profile = sp.StorageProfile('p', 'gzip', chunk_frames=600000)
    kwargs = sp.hdf5_dataset_kwargs(profile, np.uint16, (2048, 2048))
    assert kwargs['chunks'][0] * 2048 * 2048 * 2 <= sp.MAX_CHUNK_BYTES
    zarr_kwargs = sp.zarr_array_kwargs(profile, np.uint16, (2048, 2048))
    assert zarr_kwargs['chunks'][0] == kwargs['chunks'][0]
    by_bytes = sp.StorageProfile('q', 'gzip', chunk_bytes=1 << 40)
    assert sp.hdf5_dataset_kwargs(by_bytes, np.uint16, (8192, 8192))['chunks'][0] == 8


# --- 2. a lapse keeps the profile it started with ------------------------------------

def test_a_profile_edited_during_a_lapse_does_not_change_the_files_of_the_same_lapse(
        qtbot, tmp_path, userfile):
    import h5py
    _write(userfile, name='Mine', codec='gzip')
    cam = FakeDetector('CAM', shape=(16, 16))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    rm.setStorageProfile('Mine')
    for index in range(3):
        _record(qtbot, rm, cam, tmp_path, f'lapse_{index}', recLapseTotal=3, recLapseIndex=index)
        if index == 0:
            _write(userfile, name='Mine', codec='none')     # saved in the editor
        if index == 1:
            userfile.unlink()                              # ... and then deleted
    codecs = []
    for index in range(3):
        with h5py.File(_file(tmp_path, f'lapse_{index}')) as f:
            codecs.append(f['CAM/data'].compression)
    assert codecs == ['gzip'] * 3


def test_the_next_lapse_and_a_single_recording_resolve_the_profile_again(
        qtbot, tmp_path, userfile):
    import h5py
    _write(userfile, name='Mine', codec='gzip')
    cam = FakeDetector('CAM', shape=(16, 16))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    rm.setStorageProfile('Mine')
    _record(qtbot, rm, cam, tmp_path, 'a', recLapseTotal=2, recLapseIndex=0)
    _record(qtbot, rm, cam, tmp_path, 'b', recLapseTotal=2, recLapseIndex=1)
    _write(userfile, name='Mine', codec='none')
    _record(qtbot, rm, cam, tmp_path, 'c', recLapseTotal=2, recLapseIndex=0)    # a new lapse
    _record(qtbot, rm, cam, tmp_path, 'd')                                      # no lapse
    with h5py.File(_file(tmp_path, 'c')) as c, h5py.File(_file(tmp_path, 'd')) as d:
        assert c['CAM/data'].compression is None and d['CAM/data'].compression is None


# --- 4. the readers open zstd/lz4 files ------------------------------------------------

def test_the_filter_registration_is_optional_and_attempted_once(monkeypatch):
    from imswitch.imcommon.model import hdf5_filters
    monkeypatch.setattr(hdf5_filters, '_attempted', False)
    monkeypatch.setitem(sys.modules, 'hdf5plugin', None)       # "not installed"
    assert hdf5_filters.register_hdf5_filters() is False
    monkeypatch.setattr(hdf5_filters, '_attempted', False)
    monkeypatch.setitem(sys.modules, 'hdf5plugin', SimpleNamespace())
    assert hdf5_filters.register_hdf5_filters() is True


@pytest.mark.parametrize('module', [
    'imswitch.improcess.model.hdf5_access',
])
def test_readers_import_the_filters_without_hdf5plugin_being_installed(module):
    """In a fresh process a reader module imports, and attempts the filter import."""
    code = textwrap.dedent(f'''
        import sys
        sys.modules['hdf5plugin'] = None      # not installed
        import {module}
        from imswitch.imcommon.model import hdf5_filters
        assert hdf5_filters._attempted and not hdf5_filters._available
    ''')
    done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                          env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'})
    assert done.returncode == 0, done.stderr[-2000:]


def test_a_reader_opens_an_lz4_recording_in_a_fresh_process(tmp_path):
    """Needs hdf5plugin; the point is that the *reader* never imports it itself."""
    pytest.importorskip('hdf5plugin')
    import h5py
    import hdf5plugin
    path = tmp_path / 'lz4.h5'
    with h5py.File(str(path), 'w') as f:
        f.create_dataset('d', data=np.arange(100, dtype=np.uint16).reshape(10, 10),
                         chunks=(1, 10), **hdf5plugin.LZ4())
    code = textwrap.dedent(f'''
        from imswitch.improcess.model.hdf5_access import open_raw_hdf5
        with open_raw_hdf5({str(path)!r}) as f:
            assert int(f['d'][3, 4]) == 34
    ''')
    done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                          env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'})
    assert done.returncode == 0, done.stderr[-2000:]


def test_bead_calibration_reader_registers_the_filters():
    import inspect
    from imswitch.imcontrol.model import bead_calibration
    assert inspect.getsource(bead_calibration).count('register_hdf5_filters()') >= 2


# --- 5. the record says what was written --------------------------------------------------

@pytest.mark.parametrize('codec, shuffle', [
    ('default', False), ('default', True), ('default', None),
    ('gzip', False), ('gzip', None), ('lzf', False), ('lzf', True),
])
def test_storage_written_states_the_shuffle_that_was_written(codec, shuffle):
    profile = sp.StorageProfile('p', codec, shuffle=shuffle)
    written = sp.hdf5_dataset_kwargs(profile, np.uint16, (4, 4))['shuffle']
    record = profile.describe_for('HDF5', dtype=np.uint16, frame_shape=(4, 4))
    assert record['shuffle'] is written


def test_the_default_profile_is_still_described_as_gzip_with_shuffle():
    record = sp.DEFAULT_PROFILE.describe_for('HDF5')
    assert record['shuffle'] is True
    assert record['notes'] == ['Default: gzip with shuffle, as before storage profiles']


# --- 3. refusals are checked in advance and said ---------------------------------------------

def test_tiling_is_refused_once_at_start_with_the_reason(harness, monkeypatch):  # noqa: F811
    from qtpy import QtWidgets
    from imswitch.imcontrol.view.widgets.TilingWidget import MODE_FREE_RUNNING
    from imswitch.imcontrol.model.workflows.spiral import SPIRAL

    calls, boxes, started = [], [], []

    def refuse(saveFormat, saveMode=None, detectorNames=None):
        calls.append((saveFormat.name, saveMode))
        raise RuntimeError('storage profile \'Fast (lz4)\' cannot be written as TIFF: no lz4.')

    harness.ctrl._master.recordingManager = SimpleNamespace(resolveStorageProfile=refuse)
    monkeypatch.setattr(QtWidgets.QMessageBox, 'warning',
                        staticmethod(lambda parent, title, text: boxes.append((title, text))))
    monkeypatch.setattr(
        'imswitch.imcontrol.controller.controllers.TilingController.threading.Thread',
        lambda **kw: started.append(kw))

    class _Widget:
        def __getattr__(self, name):
            values = {
                'getNTilesX': 3, 'getNTilesY': 2, 'getPattern': SPIRAL,
                'getTileStepUm': 50.0, 'getBlendOverlaps': True,
                'getIntensityCorrection': False, 'getSettleTimeMs': 150.0,
                'getRegisterTiles': True, 'getTileOrientation': (True, False, False),
                'getSaveTiles': True, 'getMode': MODE_FREE_RUNNING,
                'getScanSource': 'scanA', 'getDetector': 'CAM',
            }
            if name in values:
                return lambda: values[name]
            return lambda *a, **k: None

    harness.ctrl._widget = _Widget()
    harness.ctrl.startTiling()
    assert calls == [('TIFF', SaveMode.Disk)]            # once, not per tile
    assert started == []                                  # the stage never moved
    assert harness.ctrl._scanning is False
    [(title, text)] = boxes
    assert title == 'Tiling not started' and 'cannot be written as TIFF' in text


def test_a_triggered_scan_saver_is_refused_at_arming():
    from imswitch.imcontrol.controller.controllers.EventTriggeredBaseController import (
        EventTriggeredControllerBase, ScanInitiationMode)
    asked = []

    def refuse(saveFormat, saveMode=None, detectorNames=None):
        asked.append((saveFormat, saveMode))
        raise RuntimeError('Choose another storage profile.')

    me = SimpleNamespace(
        _eventSaver=None, _eventIndex=0, _pendingEvent=None, _logsDir='/nonexistent',
        _state=SimpleNamespace(scanInitiationMode=ScanInitiationMode.ScanWidget),
        _master=SimpleNamespace(recordingManager=SimpleNamespace(
            snapImagePrev=lambda *a: None, resolveStorageProfile=refuse)),
        _commChannel=SimpleNamespace(getSnapSaveFormat=lambda: SaveFormat.TIFF),
        _logger=None)
    me._snapSaveFormat = lambda: EventTriggeredControllerBase._snapSaveFormat(me)
    with pytest.raises(RuntimeError, match='Choose another storage profile'):
        EventTriggeredControllerBase._setupEventSaver(me)
    assert asked == [(SaveFormat.TIFF, SaveMode.Disk)]
    assert me._eventSaver is None
