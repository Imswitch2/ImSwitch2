"""The Recording panel says why a recording did not start, failed or stopped
early, in a status line under REC.

Every one of these reached only the log before: a refused start (a memory
save mode the format cannot honour, a pending Stop), a writer failure that
kept the frames written before it, a recording stopped by a frame-shape
change. The line is cleared when the next recording starts, never widens the
panel with a long path, and takes updates from any thread.
"""
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("qtpy")
from qtpy import QtWidgets  # noqa: E402

from imswitch.imcontrol.controller.controllers.RecordingController import (  # noqa: E402
    RecordingController,
)
from imswitch.imcontrol.model import (  # noqa: E402
    Options, RecMode, RecordingManager, SaveFormat, SaveMode,
)
from imswitch.imcontrol.view.widgets.RecordingWidget import RecordingWidget  # noqa: E402

from ._fake_frame_source import FakeDetector, FakeDetectorsManager  # noqa: E402

_LOG = SimpleNamespace(warning=lambda *_a, **_k: None, info=lambda *_a, **_k: None,
                       error=lambda *_a, **_k: None, debug=lambda *_a, **_k: None)


@pytest.fixture
def widget(qapp):
    widget = RecordingWidget(options=Options(setupFileName="mock.json"))
    yield widget
    widget.deleteLater()


@pytest.fixture
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _controller(widget, manager=None):
    ctrl = RecordingController.__new__(RecordingController)
    ctrl._RecordingController__logger = _LOG
    ctrl._widget = widget
    ctrl.recording = False
    ctrl.recMode = RecMode.UntilStop
    ctrl._finalizingRecCycle = False
    ctrl._commChannel = SimpleNamespace()
    ctrl._recordingAcquisitionStartAllowed = lambda: True
    ctrl._master = SimpleNamespace(recordingManager=manager or SimpleNamespace(
        startRecording=lambda **_k: pytest.fail('a refused recording was started')))
    return ctrl


def _shown(widget):
    return widget.getRecordingStatus()


def test_the_line_is_hidden_until_there_is_something_to_say(widget):
    assert _shown(widget) == ('', '')
    assert widget.recStatusLabel.isHidden()


def test_a_refused_start_shows_its_reason(widget):
    widget.setRecSaveMode(SaveMode.RAM.value)
    widget.setSaveFormatByName('TIFF')
    ctrl = _controller(widget)

    ctrl.toggleREC(True)

    text, level = _shown(widget)
    assert text.startswith('Recording not started:')
    assert '"Save in memory" needs the HDF5 format' in text
    assert level == 'warning'
    assert not widget.recStatusLabel.isHidden()
    assert ctrl._lastRecordingFailure in text       # the same words as the log


def test_a_writer_failure_shows_where_the_frames_were_kept(widget):
    reports = []
    manager = SimpleNamespace(
        reportRecordingFailure=lambda *args: reports.append(args), record=False)
    ctrl = _controller(widget, manager)
    ctrl._recordingFailureHandled = False
    ctrl._recordingOperationActive = True
    ctrl._recordingManagerGeneration = 3
    ctrl._scanStartPublished = False
    ctrl.recordingCycleEnded = lambda: None
    message = (
        'OSError: [Errno 28] No space left on device The frames written '
        'before the failure were kept in /data/rec_CAM.hdf5, marked as '
        'stopped early.')

    ctrl.recordingFailed(message)

    text, level = _shown(widget)
    assert text == f'Recording failed: {message}'
    assert level == 'error'
    assert len(reports) == 1


def test_a_successful_start_clears_the_line(widget):
    widget.setRecordingStatus('Recording failed: the disk is full', 'error')
    ctrl = _controller(widget)

    ctrl.recordingStarted()

    assert _shown(widget) == ('', '')
    assert widget.recStatusLabel.isHidden()


def test_a_recording_that_stopped_itself_says_why(widget):
    manager = SimpleNamespace(
        stoppedEarlyReason=lambda generation: (
            'The frame shape changed.' if generation == 4 else None),
        payloadLocators=lambda generation: {})
    ctrl = _controller(widget, manager)

    ctrl._showRecordingOutcome(4)

    assert _shown(widget) == ('Recording stopped early: The frame shape changed.',
                              'warning')


def test_a_finished_recording_says_where_it_went(widget, tmp_path):
    path = tmp_path / 'rec_CAM.hdf5'
    path.write_bytes(b'')
    manager = SimpleNamespace(
        stoppedEarlyReason=lambda generation: None,
        payloadLocators=lambda generation: {'CAM': SimpleNamespace(path=str(path))})
    ctrl = _controller(widget, manager)
    ctrl.recordingArgs = {'saveMode': SaveMode.Disk}

    ctrl._showRecordingOutcome(4)

    assert _shown(widget) == (f'Saved to {path}', 'info')


def test_the_manager_tells_why_a_frame_shape_change_stopped_it(qtbot, tmp_path):
    cam = FakeDetector('CAM', shape=(6, 8))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    generation = rm.startRecording(
        detectorNames=['CAM'], recMode=RecMode.UntilStop,
        savename=str(tmp_path / 'rec'), saveMode=SaveMode.Disk,
        saveFormat=SaveFormat.HDF5, attrs={'CAM': {}})
    assert rm.waitForAcquisitionStarted(10)
    cam.push(3)
    time.sleep(0.3)
    cam.setFrameShape((4, 4))
    cam.push(2)
    qtbot.waitUntil(rm.shutdownComplete, timeout=10000)

    reason = rm.stoppedEarlyReason(generation)
    assert reason is not None and 'frame shape' in reason
    assert rm.stoppedEarlyReason(generation + 1) is None


def test_a_long_path_wraps_instead_of_widening_the_panel(widget):
    widget.show()
    before = widget.minimumSizeHint().width()
    longPath = '/' + '/'.join(['a_very_long_folder_name_for_a_recording'] * 12)

    widget.setRecordingStatus(f'Recording failed: kept in {longPath}/rec.hdf5', 'error')

    assert not widget.recStatusLabel.isHidden()
    assert widget.minimumSizeHint().width() == before
    assert widget.recStatusLabel.toolTip().endswith('/rec.hdf5')   # the full text


def test_an_update_from_a_worker_thread_lands_on_the_gui_thread(qtbot, widget):
    seen = []
    original = widget._applyRecordingStatus

    def apply(text, level):
        seen.append(threading.current_thread() is threading.main_thread())
        original(text, level)

    widget._sigRecordingStatusRequested.disconnect()
    widget._sigRecordingStatusRequested.connect(apply)
    worker = threading.Thread(
        target=widget.setRecordingStatus, args=('Recording failed: stalled', 'error'))
    worker.start()
    worker.join()

    qtbot.waitUntil(lambda: _shown(widget)[0] == 'Recording failed: stalled')
    assert seen == [True]


@pytest.mark.parametrize('mode, field, text, reason', [
    (RecMode.SpecFrames, 'numExpositionsEdit', '0', 'at least 1'),
    (RecMode.SpecFrames, 'numExpositionsEdit', '-5', 'at least 1'),
    (RecMode.SpecFrames, 'numExpositionsEdit', '', 'must be a number'),
    (RecMode.SpecTime, 'timeToRec', '0', 'above 0'),
    (RecMode.SpecTime, 'timeToRec', '-1', 'above 0'),
    (RecMode.SpecTime, 'timeToRec', 'abc', 'must be a number'),
])
def test_an_empty_recording_length_is_refused_with_its_reason(widget, mode, field, text, reason):
    getattr(widget, field).setText(text)
    ctrl = _controller(widget)
    ctrl.recMode = mode

    ctrl.toggleREC(True)

    shown, level = _shown(widget)
    assert shown.startswith('Recording not started:') and reason in shown
    assert level == 'warning'
