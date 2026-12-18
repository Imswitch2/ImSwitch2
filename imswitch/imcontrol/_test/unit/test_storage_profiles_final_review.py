"""Final-review findings of the storage-profiles bundle, as regression tests."""
import json
import os
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcontrol._test.unit._fake_frame_source import FakeDetector, FakeDetectorsManager
from imswitch.imcontrol.model import RecMode, RecordingManager, SaveFormat, SaveMode
from imswitch.imcontrol.model import metadata_template as mt
from imswitch.imcontrol.model import storage_profiles as sp
from imswitch.imcommon.model.SharedAttributes import SharedAttributes


@pytest.fixture
def userfile(tmp_path, monkeypatch):
    path = tmp_path / 'storage_profiles.json'
    monkeypatch.setattr(sp, 'default_user_profiles_path', lambda: str(path))
    return path


def _template(tmp_path, **field):
    path = tmp_path / 'metadata_template.json'
    path.write_text(json.dumps({'fields': [{'key': 'sample', 'required': True, **field}]}))
    return mt.load_template(str(path))


def _record(qtbot, rm, cam, tmp_path, names, saveMode=SaveMode.Disk, fmt=SaveFormat.HDF5):
    rm.startRecording(detectorNames=names, recMode=RecMode.SpecFrames, recFrames=2,
                      savename=str(tmp_path / 'rec'), saveMode=saveMode, saveFormat=fmt,
                      attrs={'CAM': {}})
    assert rm.waitForAcquisitionStarted(10)
    with cam._lock:
        cam._queue.extend([np.zeros((8, 8), np.uint16)] * 2)
    qtbot.waitUntil(rm.shutdownComplete, timeout=15000)


# --- blocker -----------------------------------------------------------------

def test_a_generator_selection_records_with_the_default_profile(qtbot, tmp_path, userfile):
    cam = FakeDetector('CAM', shape=(8, 8))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    _record(qtbot, rm, cam, tmp_path, (n for n in ['CAM']))


def test_a_generator_selection_is_checked_against_the_chunk_cap(tmp_path, userfile):
    userfile.write_text(json.dumps({'version': 1, 'profiles': [
        {'name': 'Huge', 'codec': 'none', 'chunk_frames': 600000}]}))
    cam = FakeDetector('CAM', shape=(64, 64))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    rm.setStorageProfile('Huge')
    with pytest.raises(sp.StorageRefusedError, match='CAM'):
        rm.startRecording(detectorNames=(n for n in ['CAM']), recMode=RecMode.SpecFrames,
                          recFrames=2, savename=str(tmp_path / 'g'), saveMode=SaveMode.Disk,
                          saveFormat=SaveFormat.HDF5, attrs={'CAM': {}})


# --- 1: a refused snap reaches scripts; the button says it on the panel -------

def _controller_shell(monkeypatch, refuse):
    import importlib
    module = importlib.import_module('imswitch.imcontrol.controller.controllers.RecordingController')
    shown = []
    widget = SimpleNamespace(getSnapSaveMode=lambda: SaveMode.Disk.value,
                             getSaveSnapFormat=lambda: SaveFormat.HDF5.value,
                             getRecFolder=lambda: os.getcwd())
    me = SimpleNamespace(
        _widget=widget,
        _master=SimpleNamespace(recordingManager=SimpleNamespace(snap=refuse)),
        updateRecAttrs=lambda **k: None, getDetectorNamesToCapture=lambda: ['CAM'],
        getFileName=lambda: 'f',
        _commChannel=SimpleNamespace(sharedAttrs=SimpleNamespace(getHDF5Attributes=lambda: {})),
        _RecordingController__logger=SimpleNamespace(warning=lambda *a: None))
    monkeypatch.setattr(module.RecordingController, '_showRecordingStatus',
                        lambda self, text, level='info': shown.append(text))
    for name in ('snap', 'snapFromPanel', '_showSnapRefusal'):
        setattr(me, name, getattr(module.RecordingController, name).__get__(me))
    return module, me, shown


def test_a_script_and_a_pipeline_see_a_refused_snap(monkeypatch):
    def refuse(*a, **k):
        raise sp.StorageRefusedError('Fill in sample under File > Session notes')
    module, me, shown = _controller_shell(monkeypatch, refuse)
    with pytest.raises(sp.StorageRefusedError, match='Session notes'):
        module.RecordingController.snapImage(me)          # api.imcontrol.snapImage()
    with pytest.raises(sp.StorageRefusedError):
        me.snap(detectorNames=['CAM'])                    # Smart Pipeline
    assert shown == []


def test_the_snap_button_says_a_refusal_on_the_status_line(monkeypatch):
    def refuse(*a, **k):
        raise sp.StorageRefusedError('Fill in sample under File > Session notes')
    _, me, shown = _controller_shell(monkeypatch, refuse)
    me.snapFromPanel()
    assert shown == ['Fill in sample under File > Session notes']


def test_a_genuine_write_failure_is_not_reported_as_a_refusal(monkeypatch):
    def fail(*a, **k):
        raise RuntimeError('disk full')
    _, me, shown = _controller_shell(monkeypatch, fail)
    with pytest.raises(RuntimeError, match='disk full'):
        me.snapFromPanel()
    assert shown == []


# --- 2: recordings that write no file are not refused by the template ---------

def test_a_recording_kept_only_in_memory_is_not_refused_by_the_template(qtbot, tmp_path, userfile):
    template = _template(tmp_path)
    cam = FakeDetector('CAM', shape=(8, 8))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    rm.addStartCheck(lambda: mt.refusal(template, {}))
    _record(qtbot, rm, cam, tmp_path, ['CAM'], saveMode=SaveMode.RAM)


def test_a_recording_that_writes_a_file_is_still_refused_by_the_template(tmp_path, userfile):
    template = _template(tmp_path)
    rm = RecordingManager(FakeDetectorsManager([FakeDetector('CAM', shape=(8, 8))]))
    rm.addStartCheck(lambda: mt.refusal(template, {}))
    for mode in (SaveMode.Disk, SaveMode.DiskAndRAM):
        with pytest.raises(sp.StorageRefusedError, match='sample'):
            rm.resolveStorageProfile(SaveFormat.HDF5, mode)
    for mode in (SaveMode.RAM, SaveMode.Numpy):
        rm.resolveStorageProfile(SaveFormat.HDF5, mode)


# --- 3: the template is asked once per series ---------------------------------

def test_a_lapse_asks_the_template_once_and_keeps_the_outcome(qtbot, tmp_path, userfile):
    cam = FakeDetector('CAM', shape=(8, 8))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    asked = []
    rm.addStartCheck(lambda: asked.append(1) or '')
    for index in range(3):
        rm.startRecording(detectorNames=['CAM'], recMode=RecMode.SpecFrames, recFrames=1,
                          savename=str(tmp_path / f'lapse{index}'), saveMode=SaveMode.Disk,
                          saveFormat=SaveFormat.HDF5, attrs={'CAM': {}},
                          recLapseTotal=3, recLapseIndex=index)
        assert rm.waitForAcquisitionStarted(10)
        with cam._lock:
            cam._queue.extend([np.zeros((8, 8), np.uint16)])
        qtbot.waitUntil(rm.shutdownComplete, timeout=15000)
    assert len(asked) == 1


def test_a_series_save_that_was_checked_is_not_asked_again(tmp_path, userfile):
    rm = RecordingManager(FakeDetectorsManager([FakeDetector('CAM', shape=(8, 8))]))
    asked = []
    rm.addStartCheck(lambda: asked.append(1) or '')
    rm.resolveStorageProfile(SaveFormat.HDF5, SaveMode.Disk)
    rm.resolveStorageProfile(SaveFormat.HDF5, SaveMode.Disk, startChecked=True)
    rm.snapImagePrev('CAM', str(tmp_path / 't'), SaveFormat.HDF5,
                     np.zeros((8, 8), np.uint16), {'CAM': {}}, startChecked=True)
    assert len(asked) == 1


# --- nit: TIFF has no chunks ----------------------------------------------------

def test_a_tiff_recording_is_not_refused_for_a_chunk_size_tiff_does_not_have(tmp_path, userfile):
    userfile.write_text(json.dumps({'version': 1, 'profiles': [
        {'name': 'Huge', 'codec': 'none', 'chunk_frames': 600000}]}))
    rm = RecordingManager(FakeDetectorsManager([FakeDetector('CAM', shape=(64, 64))]))
    rm.setStorageProfile('Huge')
    rm.resolveStorageProfile(SaveFormat.TIFF, SaveMode.Disk, ['CAM'])
    with pytest.raises(sp.StorageRefusedError):
        rm.resolveStorageProfile(SaveFormat.HDF5, SaveMode.Disk, ['CAM'])


# --- nits ---------------------------------------------------------------------

def test_only_a_json_boolean_makes_a_template_field_required(tmp_path):
    path = tmp_path / 't.json'
    path.write_text(json.dumps({'fields': [
        {'key': 'a', 'required': 'false'}, {'key': 'b', 'required': True},
        {'key': 'c', 'required': False}, {'key': 'd'}]}))
    template = mt.load_template(str(path))
    assert [f.key for f in template.required] == ['b']
    assert [f.key for f in template.fields] == ['a', 'b', 'c', 'd']
    assert len(template.problems) == 1 and "'false'" in template.problems[0]


def test_the_template_check_survives_attributes_set_on_another_thread(tmp_path):
    template = _template(tmp_path)
    attrs = SharedAttributes()
    for i in range(2000):
        attrs._data[('Positioner', f'k{i}')] = i
    attrs._data[('notes', 'sample')] = 'S1'
    stop = threading.Event()
    import sys
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)          # make the thread switch inside the copy

    def writer():
        i = 0
        while not stop.is_set():
            attrs._data[('Laser', i)] = i                 # grows the dict ...
            if i % 2:
                attrs._data.pop(('Laser', i - 1), None)   # ... and shrinks it
                attrs._data.pop(('Laser', i), None)
            i += 1
    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    errors = []
    try:
        for _ in range(300):
            try:
                assert mt.refusal(template, attrs.snapshot()) == ''
            except RuntimeError as error:
                errors.append(str(error))
    finally:
        stop.set()
        thread.join()
        sys.setswitchinterval(interval)
    assert not errors, errors[:1]


def test_the_session_field_getter_reads_a_stable_copy():
    import inspect
    from imswitch.imcontrol.controller import CommunicationChannel
    assert 'snapshot()' in inspect.getsource(CommunicationChannel.CommunicationChannel.getSessionField)
