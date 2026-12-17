"""AfterRecordingController: a real snap and a real recording, copied to a
folder, with the outcome on the status line; and what closing does while
copies are queued."""
import os
import threading
import time
from types import SimpleNamespace

import pytest

from imswitch.imcommon.model import dirtools
from imswitch.imcontrol.controller.controllers.AfterRecordingController import AfterRecordingController
from imswitch.imcontrol.model import (
    DetectorsManager, RecMode, RecordingManager, SaveFormat, SaveMode,
)
from imswitch.imcontrol.model import recording_actions as ra
from imswitch.imcontrol.model.stop_coordinator import StopCoordinator
from . import detectorInfosBasic

NAME = next(iter(detectorInfosBasic))


@pytest.fixture(scope='module')
def qapp():
    from qtpy import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def rig(tmp_path, monkeypatch):
    config = tmp_path / 'config'
    config.mkdir()
    monkeypatch.setattr(dirtools.UserFileDirs, 'Config', str(config))
    manager = RecordingManager(DetectorsManager(detectorInfosBasic, updatePeriod=100))
    controller = AfterRecordingController(
        None, None, SimpleNamespace(recordingManager=manager), widget=None, factory=None,
        moduleCommChannel=None, setupName='bench.json')
    lines = []
    persistent = []
    controller.setStatusLine(lambda text, error: lines.append((text, error)), persistent.append)
    return SimpleNamespace(manager=manager, controller=controller, lines=lines, persistent=persistent,
                           tmp=tmp_path, nas=tmp_path / 'nas')


def _save(rig, *actions):
    ra.saveActions(list(actions))


def _wait(qtbot, condition, timeout=20000):
    qtbot.waitUntil(lambda: bool(condition()), timeout=timeout)


def test_a_snap_is_copied_verified_and_the_status_line_says_so(qtbot, rig):
    _save(rig, ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(rig.nas)))
    rig.manager.snap([NAME], str(rig.tmp / 'snap'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    _wait(qtbot, lambda: rig.lines)
    assert os.listdir(rig.nas) == [f'snap_{NAME}.h5']
    text, error = rig.lines[0]
    assert 'verified' in text and not error
    assert os.path.exists(rig.tmp / f'snap_{NAME}.h5')  # the original stays


def test_a_recording_is_copied_from_a_worker_thread_not_the_gui_thread(qtbot, rig):
    seen = set()
    original = rig.controller.runner._copy._copy

    def spy(job, **kwargs):
        seen.add(threading.current_thread().name)
        return original(job, **kwargs)

    rig.controller.runner._copy._copy = spy
    _save(rig, ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(rig.nas),
                                       appliesTo=ra.APPLIES_RECORDINGS))
    with qtbot.waitSignal(rig.manager.sigRecordingEndedDetailed, timeout=30000):
        rig.manager.startRecording(
            detectorNames=[NAME], recMode=RecMode.SpecFrames, savename=str(rig.tmp / 'rec'),
            saveMode=SaveMode.Disk, saveFormat=SaveFormat.ZARR, attrs={NAME: {}}, recFrames=3)
    _wait(qtbot, lambda: os.path.isdir(rig.nas / f'rec_{NAME}.zarr'))  # held until the gate is released
    _wait(qtbot, lambda: any('verified' in text for text, _ in rig.lines))
    assert seen == {'AfterRecordingCopy'}


def test_a_failure_is_shown_on_the_status_line_as_an_error(qtbot, rig):
    _save(rig, ra.AfterRecordingAction(kind='teleport'))
    rig.manager.snap([NAME], str(rig.tmp / 'snap'), SaveMode.Disk, SaveFormat.TIFF, {NAME: {}})
    _wait(qtbot, lambda: rig.lines)
    text, error = rig.lines[0]
    assert error and 'teleport' in text


def test_closing_waits_for_queued_copies_then_reports_the_rest(qtbot, rig, monkeypatch):
    release = threading.Event()
    queue = rig.controller.runner._copy
    original = queue._copy

    def slow(job, **kwargs):
        release.wait(30)
        return original(job, **kwargs)

    queue._copy = slow
    _save(rig, ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(rig.nas)))
    rig.manager.snap([NAME], str(rig.tmp / 'snap'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    _wait(qtbot, lambda: rig.controller.runner.copyPending())
    rig.controller.closeEvent()
    assert rig.controller.shutdownComplete() is False  # still inside the bounded wait
    monkeypatch.setattr(time, 'monotonic', lambda t=time.monotonic() + 60: t)
    assert rig.controller.shutdownComplete() is True
    release.set()
    qtbot.waitUntil(lambda: any('closed before 1 file' in text for text, _ in rig.lines), timeout=5000)
    assert not (rig.nas / f'snap_{NAME}.h5').exists()


def test_open_in_improcess_goes_over_the_module_channel_only_when_improcess_is_loaded(qtbot, rig):
    from imswitch.imcommon.controller import ModuleCommunicationChannel
    channel = ModuleCommunicationChannel()
    rig.controller._moduleCommChannel = channel
    sent = []
    channel.sigOpenInImProcess.connect(sent.append)
    _save(rig, ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS, appliesTo=ra.APPLIES_SNAPS))

    rig.manager.snap([NAME], str(rig.tmp / 'one'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    _wait(qtbot, lambda: rig.lines)  # ImProcess not registered: said once, nothing sent
    assert sent == [] and 'not loaded' in rig.lines[0][0]
    rig.manager.snap([NAME], str(rig.tmp / 'two'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    qtbot.wait(200)
    assert len(rig.lines) == 1  # not said again

    channel.register(SimpleNamespace(__name__='imswitch.improcess'))
    rig.manager.snap([NAME], str(rig.tmp / 'three'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    _wait(qtbot, lambda: sent)
    assert [os.path.basename(p) for p in sent[0]] == [f'three_{NAME}.h5']


# -- scripts through the real module channel and the busy state the app exposes ----------------


def _scriptRig(rig, tmp_path, scripting=True):
    from imswitch.imcommon.controller import ModuleCommunicationChannel
    channel = ModuleCommunicationChannel()
    if scripting:  # the Scripting module answers sigRunScriptFile
        channel.register(SimpleNamespace(__name__='imswitch.imscripting'))
    rig.controller._moduleCommChannel = channel
    channel.sigScriptRunStarted.connect(rig.controller._onScriptStarted)
    channel.sigScriptRunFinished.connect(rig.controller._onScriptFinished)
    rig.recordingPanel = SimpleNamespace(recording=False, lapseCurrent=-1)
    rig.tiling = SimpleNamespace(running=False, isTilingRunning=lambda: rig.tiling.running)
    rig.controller.setControllers({'Recording': rig.recordingPanel, 'Tiling': rig.tiling})
    script = tmp_path / 'on_file.py'
    script.write_text('pass\n')
    _save(rig, ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(script)))
    runs = []
    channel.sigRunScriptFile.connect(lambda path, inputs, requestId: runs.append((path, inputs, requestId)))
    rig.channel, rig.runs = channel, runs
    return script


def _result(requestId, status='succeeded'):
    return SimpleNamespace(id=f'run-{requestId}', request_id=requestId, error=None,
                           status=SimpleNamespace(value=status))


def test_the_states_the_controller_checks_hold_a_script(qtbot, rig, monkeypatch):
    from imswitch.imcontrol.model.devices.acquisition_gate import AcquisitionGate, set_acquisition_gate
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HELD_POLL_MS', 20)
    gate = AcquisitionGate()
    previous = set_acquisition_gate(gate)
    try:
        _scriptRig(rig, rig.tmp)
        controller = rig.controller
        assert controller._busyReason() is None
        ticket = gate.admit('scan')
        assert 'scan' in controller._busyReason()
        gate.release(ticket)
        rig.recordingPanel.recording = True
        assert 'recording' in controller._busyReason()
        rig.recordingPanel.recording = False
        rig.recordingPanel.lapseCurrent = 2  # between two timepoints of a lapse
        assert 'lapse' in controller._busyReason()
        rig.recordingPanel.lapseCurrent = -1
        rig.tiling.running = True
        assert 'tiling' in controller._busyReason()
        rig.tiling.running = False
        controller._onScriptStarted(_result('someone-elses'))
        assert 'script' in controller._busyReason()
        controller._onScriptFinished(_result('someone-elses'))
        assert controller._busyReason() is None
        # activities that only take part in the common Stop (no gate ticket)
        from types import SimpleNamespace as NS
        coordinator = StopCoordinator()
        controller._commChannel = NS(stopCoordinator=coordinator)
        participant = coordinator.register('Timelapse', requestNow=lambda: True)
        assert 'Timelapse' in controller._busyReason()
        participant.end()
        assert controller._busyReason() is None
        # BFTimelapse and Autofocus register nowhere: asked directly
        running = [True]
        bf = NS(isRunning=lambda: running[0])
        controller.setControllers({'BFTimelapse': bf})
        assert 'brightfield' in controller._busyReason()
        running[0] = False
        controller.setControllers({'Autofocus': NS(isFocusing=lambda: True)})
        assert 'autofocus' in controller._busyReason()
        controller.setControllers({'Autofocus': NS(isFocusing=lambda: False)})
        assert controller._busyReason() is None
    finally:
        set_acquisition_gate(previous)


def test_a_snap_during_a_lapse_runs_its_script_only_after_the_lapse(qtbot, rig, monkeypatch):
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HELD_POLL_MS', 20)
    script = _scriptRig(rig, rig.tmp)
    rig.recordingPanel.lapseCurrent = 1  # a lapse is running
    for n in range(2):
        rig.manager.snap([NAME], str(rig.tmp / f'tp{n}'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    _wait(qtbot, lambda: rig.lines)
    qtbot.wait(200)
    assert rig.runs == []  # never between timepoints
    rig.recordingPanel.lapseCurrent = -1  # the lapse has ended
    _wait(qtbot, lambda: rig.runs)
    path, inputs, requestId = rig.runs[0]
    assert path == str(script) and inputs['kind'] == 'snap'
    # merged: one run, every timepoint's file, in the order they were written
    assert [os.path.basename(p) for p in inputs['paths']] == [f'tp0_{NAME}.h5', f'tp1_{NAME}.h5']
    qtbot.wait(200)
    assert len(rig.runs) == 1


def test_a_script_is_held_while_a_common_stop_activity_runs(qtbot, rig, monkeypatch):
    """Timelapse, Smart Pipeline, event-triggered runs register with the common
    Stop and hold no gate ticket between their timepoints; their snaps announce
    files, and the hook script must wait for them."""
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HELD_POLL_MS', 20)
    _scriptRig(rig, rig.tmp)
    coordinator = StopCoordinator()
    rig.controller._commChannel = SimpleNamespace(stopCoordinator=coordinator)
    participant = coordinator.register('Timelapse', requestNow=lambda: True, unit='timepoint',
                                       drives=True)
    assert coordinator.hasParticipants()
    rig.manager.snap([NAME], str(rig.tmp / 'tp0'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    qtbot.wait(300)
    assert rig.runs == [], f'hook script started during a running Timelapse: {rig.runs}'
    participant.end()
    _wait(qtbot, lambda: rig.runs)


def test_no_script_module_is_reported_not_a_silent_permanent_hold(qtbot, rig, monkeypatch):
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HELD_POLL_MS', 20)
    _scriptRig(rig, rig.tmp, scripting=False)  # a module channel with no EditorController behind it
    for n in range(2):
        rig.manager.snap([NAME], str(rig.tmp / f's{n}'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    _wait(qtbot, lambda: rig.lines)
    qtbot.wait(300)
    errors = [text for text, error in rig.lines if error]
    assert rig.controller.runner.heldScripts() == 0 and rig.runs == []
    assert errors and 'Scripting module is not loaded' in errors[0] and 'not run' in errors[0]


def test_the_discard_button_drops_held_runs_and_says_so(qtbot, rig, monkeypatch):
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HELD_POLL_MS', 20)
    _scriptRig(rig, rig.tmp)
    rig.recordingPanel.lapseCurrent = 1
    rig.manager.snap([NAME], str(rig.tmp / 'a'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    _wait(qtbot, lambda: rig.controller.runner.heldScripts() == 1)
    assert rig.controller.discardHeld() == 1
    assert rig.controller.runner.heldScripts() == 0
    assert any('discarded' in text for text, _ in rig.lines)
    rig.recordingPanel.lapseCurrent = -1
    qtbot.wait(200)
    assert rig.runs == []


def test_a_running_hook_script_is_a_common_stop_activity_with_a_persistent_status_line(qtbot, rig, monkeypatch):
    """S5: Stop ends it, it is listed, and the status line says it runs until it ends. The
    acquisition gate is deliberately not used (a script that records or scans must be able to)."""
    from imswitch.imcontrol.model.devices.acquisition_gate import AcquisitionGate, set_acquisition_gate
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HELD_POLL_MS', 20)
    previous = set_acquisition_gate(AcquisitionGate())
    try:
        script = _scriptRig(rig, rig.tmp)
        coordinator = StopCoordinator()
        rig.controller._commChannel = SimpleNamespace(stopCoordinator=coordinator)
        stops = []
        rig.channel.sigStopScriptRun.connect(stops.append)
        rig.manager.snap([NAME], str(rig.tmp / 'a'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
        _wait(qtbot, lambda: rig.runs)
        requestId = rig.runs[0][2]
        assert [p.name for p in coordinator.participants()] == ['After-recording script']
        assert rig.persistent[-1] == f'After-recording script running: {script.name}'
        # our own entry is not an acquisition: it does not hold the next script, the run in flight does
        assert rig.controller._busyReason() is None
        coordinator.request_stop(now=True)
        assert stops == [requestId]
        rig.channel.sigScriptRunFinished.emit(_result(requestId, 'cancelled'))
        assert coordinator.participants() == () and rig.persistent[-1] is None
    finally:
        set_acquisition_gate(previous)


def test_the_persistent_status_label_shows_until_cleared(qapp):
    from qtpy import QtWidgets
    from imswitch.imcontrol.view.ImConMainView import ImConMainView

    class Probe(QtWidgets.QMainWindow):
        showPersistentStatus = ImConMainView.showPersistentStatus
        _hideStatusBarIfIdle = ImConMainView._hideStatusBarIfIdle

    window = Probe()
    window.show()
    window.showPersistentStatus('After-recording script running: hook.py')
    assert window._persistentStatusLabel.isVisible() and window.statusBar().isVisible()
    window.statusBar().showMessage('Copied x', 1)
    window.statusBar().clearMessage()
    assert window._persistentStatusLabel.isVisible()
    window.showPersistentStatus(None)
    assert not window._persistentStatusLabel.isVisible()
    window.close()


def test_S5_an_acquisition_that_starts_while_the_hook_runs_is_an_error_line_once(qtbot, rig, monkeypatch):
    """The hook script is not refused anything, but the operator is told that Stop ends both."""
    from imswitch.imcontrol.model.devices.acquisition_gate import AcquisitionGate, set_acquisition_gate
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HELD_POLL_MS', 20)
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HOOK_WATCH_MS', 20)
    previous = set_acquisition_gate(AcquisitionGate())
    try:
        script = _scriptRig(rig, rig.tmp)
        coordinator = StopCoordinator()
        rig.controller._commChannel = SimpleNamespace(stopCoordinator=coordinator)
        rig.manager.snap([NAME], str(rig.tmp / 'a'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
        _wait(qtbot, lambda: rig.runs)
        requestId = rig.runs[0][2]
        qtbot.wait(150)
        assert not [t for t, error in rig.lines if error], 'nothing else runs: no warning'
        other = coordinator.register('Timelapse', requestNow=lambda: True)  # another participant registers
        expected = (f'An acquisition started while the after-recording script {script.name} runs; '
                    f'it may move hardware. Stop ends both.')
        _wait(qtbot, lambda: (expected, True) in rig.lines)
        rig.recordingPanel.recording = True  # and a recording starts: said once per run, not again
        qtbot.wait(200)
        assert rig.lines.count((expected, True)) == 1
        other.end()
        rig.channel.sigScriptRunFinished.emit(_result(requestId))
        assert rig.persistent[-1] is None
    finally:
        set_acquisition_gate(previous)


def test_S5_a_recording_that_starts_while_the_hook_runs_is_told_too(qtbot, rig, monkeypatch):
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HELD_POLL_MS', 20)
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.AfterRecordingController.HOOK_WATCH_MS', 20)
    _scriptRig(rig, rig.tmp)
    rig.manager.snap([NAME], str(rig.tmp / 'a'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    _wait(qtbot, lambda: rig.runs)
    rig.recordingPanel.recording = True
    _wait(qtbot, lambda: any('An acquisition started while the after-recording script' in t and e
                             for t, e in rig.lines))


def test_N1_the_copy_outcome_feeds_the_next_job_on_the_gui_thread(qtbot, rig, monkeypatch):
    """A batch released together reaches the worker one file at a time; the next is handed over from
    the GUI thread (through the controller's signal), and only if nothing acquires."""
    seen = []
    runner = rig.controller.runner
    original = runner._feedCopy

    def spy():
        seen.append(threading.current_thread() is threading.main_thread())
        return original()

    runner._feedCopy = spy
    _save(rig, ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(rig.nas)))
    for n in range(3):
        rig.manager.snap([NAME], str(rig.tmp / f's{n}'), SaveMode.Disk, SaveFormat.HDF5, {NAME: {}})
    _wait(qtbot, lambda: len(os.listdir(rig.nas)) == 3 if rig.nas.exists() else False)
    qtbot.wait(100)
    assert seen and all(seen[1:]) , 'the feed after an outcome runs on the GUI thread'


def test_the_hold_reads_the_public_state_of_the_real_bftimelapse_and_autofocus_controllers():
    """A rename of a private flag must break this test, not silently stop holding scripts."""
    from imswitch.imcontrol.controller.controllers.AutofocusController import AutofocusController
    from imswitch.imcontrol.controller.controllers.BFTimelapseController import BFTimelapseController

    # BFTimelapse: drive the real initiate() with the parts it touches stubbed (as other tests build controllers)
    bf = BFTimelapseController.__new__(BFTimelapseController)
    timer = SimpleNamespace(start=lambda ms: None, stop=lambda: None)
    bf._BFTimelapseController__timerThread = SimpleNamespace(timer=timer, quit=lambda: None, wait=lambda: None)
    bf._BFTimelapseController__running = False
    bf._widget = SimpleNamespace(interval_edit=SimpleNamespace(text=lambda: '5'),
                                 initiateButton=SimpleNamespace(setText=lambda text: None))
    assert bf.isRunning() is False
    bf.initiate()
    assert bf.isRunning() is True
    bf.initiate()
    assert bf.isRunning() is False

    # Autofocus: the real focus() path sets and clears the flag; the public reader follows it
    af = AutofocusController.__new__(AutofocusController)
    assert af.isFocusing() is False  # a controller that never started one
    import inspect
    source = inspect.getsource(AutofocusController)
    assert 'self._focusing = True' in source  # the flag isFocusing() reads is the one focus() sets
    af._focusing = True
    assert af.isFocusing() is True

    controller = AfterRecordingController.__new__(AfterRecordingController)
    controller._controllers = {'BFTimelapse': bf, 'Autofocus': af}
    controller._commChannel = None
    controller._otherScripts = set()
    controller._hookParticipant = None
    controller._moduleCommChannel = None
    from imswitch.imcontrol.model.devices.acquisition_gate import AcquisitionGate, set_acquisition_gate
    previous = set_acquisition_gate(AcquisitionGate())
    try:
        assert 'autofocus' in controller._busyReason()
        af._focusing = False
        assert controller._busyReason() is None
        bf.initiate()
        assert 'brightfield' in controller._busyReason()
    finally:
        set_acquisition_gate(previous)
