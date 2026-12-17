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
