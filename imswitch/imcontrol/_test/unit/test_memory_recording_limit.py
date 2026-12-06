"""A recording kept only in memory ("Save in memory") has a hard limit.

It grew in a BytesIO until the computer ran out of memory and ImSwitch died
with the data. Now a recording whose planned size does not fit is refused
before it starts, saying the size, the limit and what to do; one of unknown
length (Run until STOP) stops when it reaches the limit, keeping the frames
it recorded, marked stopped_early with the reason. The limit is
``memory.memoryRecordingMB`` when set (the recordings still held in memory
count against it), else a share of the memory available at the start.
Recordings to disk, and "Save on disk and keep in memory" (the frames are in
the file; memory gets a handle onto it), are not limited.
"""
import importlib
import time
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from imswitch.imcommon.model import memory_limits
from imswitch.imcommon.model.memory_limits import MIB
from imswitch.imcontrol.model import (
    RecMode, RecordingManager, SaveFormat, SaveMode,
)

from ._fake_frame_source import FakeDetector, FakeDetectorsManager

manager_module = importlib.import_module(
    'imswitch.imcontrol.model.managers.RecordingManager')

# (64, 64) uint16: 8 KiB per frame, 128 frames per MiB.
SHAPE = (64, 64)
FRAME_BYTES = 64 * 64 * 2


def _limit(mib):
    memory_limits.configure(SimpleNamespace(memoryRecordingMB=mib),
                            logger=SimpleNamespace(info=lambda *_a: None,
                                                   warning=lambda *_a: None))


def _manager():
    cam = FakeDetector('CAM', shape=SHAPE)
    return RecordingManager(FakeDetectorsManager([cam])), cam


def _start(rm, tmp_path, saveMode, name='rec', **kwargs):
    options = dict(recMode=RecMode.UntilStop)
    options.update(kwargs)
    return rm.startRecording(detectorNames=['CAM'], savename=str(tmp_path / name),
                             saveMode=saveMode, saveFormat=SaveFormat.HDF5,
                             attrs={'CAM': {}}, **options)


def _text(value):
    value = np.asarray(value).reshape(-1)[0] if np.ndim(value) else value
    return value.decode() if isinstance(value, bytes) else str(value)


def _memoryDataset(rm):
    (buffer,) = [b for b in rm._memRecordings.values() if not b.closed]
    with h5py.File(buffer, 'r') as file:
        data = file['CAM/data']
        return data.shape, dict(data.attrs)


def test_a_recording_that_cannot_fit_is_refused_before_it_starts(tmp_path):
    _limit(1)
    rm, _cam = _manager()

    with pytest.raises(RuntimeError) as refused:
        _start(rm, tmp_path, SaveMode.RAM, recMode=RecMode.SpecFrames,
               recFrames=200, stallTimeout=30)

    message = str(refused.value)
    assert '1.6 MiB' in message                       # 200 x 8 KiB
    assert '1.0 MiB' in message                       # the limit
    assert 'memory.memoryRecordingMB in imcontrol_options.json' in message
    assert 'Save on disk' in message
    assert rm.shutdownComplete() and not rm.record
    assert all(b.closed or not b.getbuffer().nbytes for b in rm._memRecordings.values())


def test_a_recording_that_fits_starts(qtbot, tmp_path):
    _limit(1)
    rm, cam = _manager()
    _start(rm, tmp_path, SaveMode.RAM, recMode=RecMode.SpecFrames,
           recFrames=100, stallTimeout=30)
    assert rm.waitForAcquisitionStarted(10)
    cam.push(100)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)

    shape, attrs = _memoryDataset(rm)
    assert shape == (100,) + SHAPE
    assert _text(attrs['recording:completion_outcome']) == 'complete'


def test_a_recording_until_stop_stops_at_the_limit_and_keeps_its_frames(qtbot, tmp_path):
    _limit(1)
    rm, cam = _manager()
    failures = []
    rm.sigRecordingFailed.connect(failures.append)
    generation = _start(rm, tmp_path, SaveMode.RAM)
    assert rm.waitForAcquisitionStarted(10)

    cam.push(300)                     # 2.3 MiB: more than may be held
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)   # nobody pressed Stop
    qtbot.wait(100)

    assert failures == []
    shape, attrs = _memoryDataset(rm)
    assert shape == (128,) + SHAPE    # exactly what fits in 1 MiB
    assert _text(attrs['recording:completion_outcome']) == 'stopped_early'
    reason = _text(attrs['recording:stop_reason'])
    assert 'memory limit of 1.0 MiB' in reason
    assert rm.stoppedEarlyReason(generation) == reason


def test_the_recordings_still_held_in_memory_count_against_the_limit(qtbot, tmp_path):
    _limit(1)
    rm, cam = _manager()
    _start(rm, tmp_path, SaveMode.RAM, name='first', recMode=RecMode.SpecFrames,
           recFrames=100, stallTimeout=30)
    assert rm.waitForAcquisitionStarted(10)
    cam.push(100)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    assert rm.heldMemoryRecordingBytes() >= 100 * FRAME_BYTES

    with pytest.raises(RuntimeError, match='earlier recordings kept in memory hold'):
        _start(rm, tmp_path, SaveMode.RAM, name='second', recMode=RecMode.SpecFrames,
               recFrames=40, stallTimeout=30)

    # ImProcess drops the first one (VFileCollection closes its bytes).
    for buffer in rm._memRecordings.values():
        buffer.close()
    assert rm.heldMemoryRecordingBytes() == 0
    _start(rm, tmp_path, SaveMode.RAM, name='second', recMode=RecMode.SpecFrames,
           recFrames=40, stallTimeout=30)
    assert rm.waitForAcquisitionStarted(10)
    cam.push(40)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)


@pytest.mark.parametrize('saveMode', [SaveMode.Disk, SaveMode.DiskAndRAM])
def test_recordings_with_their_frames_on_disk_are_not_limited(qtbot, tmp_path, saveMode):
    _limit(1)
    rm, cam = _manager()
    # Planned beyond the limit: not refused.
    _start(rm, tmp_path, saveMode, name='planned', recMode=RecMode.SpecFrames,
           recFrames=300, stallTimeout=30)
    assert rm.waitForAcquisitionStarted(10)
    cam.push(300)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)
    # Until Stop, past the limit: not stopped.
    _start(rm, tmp_path, saveMode, name='open')
    assert rm.waitForAcquisitionStarted(10)
    cam.push(300)
    time.sleep(0.5)
    assert rm.record
    rm.endRecording()
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)

    for name in ('planned', 'open'):
        with h5py.File(tmp_path / f'{name}_CAM.hdf5', 'r') as file:
            assert file['CAM/data'].shape == (300,) + SHAPE
            assert _text(file['CAM/data'].attrs['recording:completion_outcome']) == 'complete'


def test_without_the_setting_the_limit_is_a_share_of_the_available_memory(monkeypatch):
    rm, _cam = _manager()
    monkeypatch.setattr(manager_module, '_availableMemoryBytes', lambda: 16 * 1024 * MIB)
    room, why = rm.memoryRecordingRoom()
    assert room == 8 * 1024 * MIB
    assert '16.0 GiB of memory is available' in why
    assert 'memory.memoryRecordingMB' in why

    # A small machine still gets the floor, but never all that is available.
    monkeypatch.setattr(manager_module, '_availableMemoryBytes', lambda: 600 * MIB)
    assert rm.memoryRecordingRoom()[0] == 512 * MIB
    monkeypatch.setattr(manager_module, '_availableMemoryBytes', lambda: 100 * MIB)
    assert rm.memoryRecordingRoom()[0] == 90 * MIB

    monkeypatch.setattr(manager_module, '_availableMemoryBytes', lambda: None)
    room, why = rm.memoryRecordingRoom()
    assert room == manager_module.MEMORY_RECORDING_FALLBACK_BYTES
    assert 'could not be read' in why


def test_the_setting_overrides_the_available_memory(monkeypatch):
    rm, _cam = _manager()
    monkeypatch.setattr(manager_module, '_availableMemoryBytes', lambda: 16 * 1024 * MIB)
    _limit(300)
    assert rm.memoryRecordingRoom()[0] == 300 * MIB


def test_the_setting_is_read_from_the_options_file():
    from imswitch.imcontrol.model.Options import Options

    options = Options.from_json(
        '{"setupFileName": "x.json", "memory": {"memoryRecordingMB": 2048}}',
        infer_missing=True)
    memory_limits.configure(options.memory)
    assert memory_limits.configuredBytes('memoryRecordingBytes') == 2048 * MIB
    assert Options.from_json('{"setupFileName": "x.json"}',
                             infer_missing=True).memory.memoryRecordingMB is None


def test_the_memory_limits_dialog_keeps_the_setting_it_does_not_show(qapp, monkeypatch):
    from imswitch.imcontrol.controller import ImConMainController as module
    from imswitch.imcontrol.model.Options import MemoryOptions, Options
    from imswitch.imcontrol.view.MemoryLimitsDialog import MemoryLimitsDialog

    dialog = MemoryLimitsDialog()
    stub = SimpleNamespace(
        _ImConMainController__mainView=SimpleNamespace(memoryLimitsDialog=dialog),
        _ImConMainController__masterController=SimpleNamespace(
            recordingManager=SimpleNamespace(record=False)),
        _ImConMainController__logger=SimpleNamespace(
            error=lambda *_a, **_k: None, info=lambda *_a, **_k: None,
            warning=lambda *_a, **_k: None))
    saved = []
    options = Options(setupFileName='x.json', memory=MemoryOptions(memoryRecordingMB=2048))
    monkeypatch.setattr(module.configfiletools, 'loadOptions', lambda: (options, False))
    monkeypatch.setattr(module.configfiletools, 'saveOptions', saved.append)

    module.ImConMainController.saveMemoryLimits(stub, {'writerQueueMB': 100})

    assert saved[0].memory.memoryRecordingMB == 2048
    assert saved[0].memory.writerQueueMB == 100
    dialog.deleteLater()


# --- the Recording panel says so ---------------------------------------------

def _panelController(qapp, rm):
    from imswitch.imcontrol.controller.controllers.RecordingController import (
        RecordingController,
    )
    from imswitch.imcontrol.model import Options
    from imswitch.imcontrol.view.widgets.RecordingWidget import RecordingWidget

    widget = RecordingWidget(options=Options(setupFileName='mock.json'))
    ctrl = RecordingController.__new__(RecordingController)
    ctrl._RecordingController__logger = SimpleNamespace(
        warning=lambda *_a, **_k: None, info=lambda *_a, **_k: None,
        error=lambda *_a, **_k: None, debug=lambda *_a, **_k: None)
    ctrl._widget = widget
    ctrl._master = SimpleNamespace(recordingManager=rm)
    ctrl._commChannel = SimpleNamespace(
        sigRecordingFailed=SimpleNamespace(emit=lambda *_a: None))
    ctrl.recMode = RecMode.SpecFrames
    ctrl.recording = True
    ctrl._recordingOperationActive = True
    ctrl._recordingFailureHandled = False
    ctrl._recordingGenerationBeforeOperation = rm.recordingGeneration
    ctrl._scanStartPublished = False
    ctrl._recordingScanSource = None
    ctrl.recordingCycleEnded = lambda: None
    return ctrl, widget


def test_the_refusal_shows_in_the_recording_panel(qapp, tmp_path):
    _limit(1)
    rm, _cam = _manager()
    ctrl, widget = _panelController(qapp, rm)
    ctrl.recordingArgs = dict(detectorNames=['CAM'], recMode=RecMode.SpecFrames,
                              savename=str(tmp_path / 'rec'), saveMode=SaveMode.RAM,
                              saveFormat=SaveFormat.HDF5, attrs={'CAM': {}},
                              recFrames=200)

    assert ctrl._startManagerRecording() is False

    text, level = widget.getRecordingStatus()
    assert text.startswith('Recording not started: This recording would hold about 1.6 MiB')
    assert level == 'error'
    widget.deleteLater()


def test_the_early_stop_shows_in_the_recording_panel(qapp, qtbot, tmp_path):
    _limit(1)
    rm, cam = _manager()
    ctrl, widget = _panelController(qapp, rm)
    generation = _start(rm, tmp_path, SaveMode.RAM)
    assert rm.waitForAcquisitionStarted(10)
    cam.push(300)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)

    ctrl._showRecordingOutcome(generation)

    text, level = widget.getRecordingStatus()
    assert text.startswith('Recording stopped early: The memory limit of 1.0 MiB')
    assert level == 'warning'
    widget.deleteLater()
