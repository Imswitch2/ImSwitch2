"""Preferences > After recording…: the list editor and its save path.

Offscreen widgets; the controller methods are run on a stub of the main
controller, as the Recordings folder dialog's are.
"""
import json
import threading
from types import SimpleNamespace

import pytest
from qtpy import QtWidgets

from imswitch.imcommon.model import dirtools
from imswitch.imcontrol.model import recording_actions as ra

_APP = None


@pytest.fixture(scope='module')
def qapp():
    global _APP
    _APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    return _APP


@pytest.fixture
def dialog(qapp):
    from imswitch.imcontrol.view.AfterRecordingDialog import AfterRecordingDialog
    widget = AfterRecordingDialog()
    yield widget
    widget.deleteLater()


def test_it_shows_the_saved_actions_and_gives_them_back_unchanged(dialog, tmp_path):
    script = tmp_path / 's.py'
    script.write_text('pass')
    actions = [
        ra.AfterRecordingAction(kind=ra.KIND_COPY, destination='/nas/{setup}/{date}',
                                appliesTo=ra.APPLIES_RECORDINGS, extra={'note': 'keep'}),
        ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(script), enabled=False),
        ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS, appliesTo=ra.APPLIES_SNAPS),
    ]
    dialog.setActions(actions)
    assert dialog.table.rowCount() == 3
    assert dialog.actions() == actions


def test_adding_editing_and_removing_rows(dialog, tmp_path):
    dialog.setActions([])
    row = dialog.addAction()
    dialog.table.cellWidget(row, 1).setCurrentIndex(dialog.table.cellWidget(row, 1).findData(ra.KIND_SCRIPT))
    dialog.table.cellWidget(row, 3).setText(str(tmp_path / 'x.py'))
    dialog.table.cellWidget(row, 2).setCurrentIndex(dialog.table.cellWidget(row, 2).findData(ra.APPLIES_SNAPS))
    dialog.addAction(ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path)))
    first = dialog.actions()[0]
    assert (first.kind, first.script, first.destination, first.appliesTo) == (
        ra.KIND_SCRIPT, str(tmp_path / 'x.py'), '', ra.APPLIES_SNAPS)
    dialog.table.selectRow(0)
    dialog.removeSelected()
    assert [a.kind for a in dialog.actions()] == [ra.KIND_COPY]


def test_every_row_says_why_it_cannot_run(dialog, tmp_path, qtbot):
    dialog.setActions([
        ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(tmp_path / 'missing.py')),
        ra.AfterRecordingAction(kind='teleport'),
        ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'ok')),
    ])
    qtbot.waitUntil(lambda: dialog.table.cellWidget(2, 6).text() == ''
                    and 'does not exist' in dialog.table.cellWidget(0, 6).text(), timeout=5000)  # the checks
    problems = [dialog.table.cellWidget(r, 6).text() for r in range(3)]
    assert 'does not exist' in problems[0]
    assert 'teleport' in problems[1]
    assert dialog.table.cellWidget(2, 3).isEnabled()
    # the unknown kind is kept in the list and survives a round trip
    assert [a.kind for a in dialog.actions()] == [ra.KIND_SCRIPT, 'teleport', ra.KIND_COPY]


def test_an_entry_that_was_not_an_action_is_kept_and_not_enabled(dialog):
    raw = ra.AfterRecordingAction.fromDict('what is this')
    dialog.setActions([raw])
    assert dialog.actions() == [raw] and 'not an action' in dialog.table.cellWidget(0, 6).text()
    assert dialog.actions()[0].toDict() == 'what is this'


def test_file_problems_are_shown(dialog):
    dialog.setActions([], problems=['Could not read the file.'])
    dialog.show()
    assert 'Could not read' in dialog.statusLabel.text() and dialog.statusLabel.isVisible()


def test_save_asks_the_controller_and_does_not_close_by_itself(dialog, tmp_path):
    asked = []
    dialog.sigSaveRequested.connect(asked.append)
    dialog.setActions([ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path))])
    dialog.show()
    dialog.buttons.accepted.emit()
    assert asked == [[ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path))]]
    assert dialog.result() != QtWidgets.QDialog.Accepted


def _controller(dialog, method):
    from imswitch.imcontrol.controller import ImConMainController as module
    stub = SimpleNamespace()
    stub._ImConMainController__mainView = SimpleNamespace(
        afterRecordingDialog=dialog, showAfterRecordingDialog=dialog.show)
    stub._ImConMainController__options = SimpleNamespace(setupFileName='rig.json')
    stub._heldScriptRuns = lambda: 0
    stub._ImConMainController__logger = SimpleNamespace(
        error=lambda *_a, **_k: None, info=lambda *_a, **_k: None)
    return getattr(module.ImConMainController, method).__get__(stub)


def test_the_controller_loads_into_the_dialog_and_saves_to_the_user_folder(dialog, tmp_path, monkeypatch):
    monkeypatch.setattr(dirtools.UserFileDirs, 'Config', str(tmp_path / 'config'))
    _controller(dialog, 'openAfterRecording')()
    assert dialog.table.rowCount() == 0
    dest = tmp_path / 'nas'
    _controller(dialog, 'saveAfterRecording')(
        [ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(dest))])
    saved = json.loads((tmp_path / 'config' / ra.ACTIONS_FILENAME).read_text())
    assert saved['actions'][0]['destination'] == str(dest)
    assert dialog.result() == QtWidgets.QDialog.Accepted
    dialog.setResult(0)
    _controller(dialog, 'openAfterRecording')()
    assert dialog.actions()[0].destination == str(dest)


def test_a_file_that_cannot_be_written_keeps_the_dialog_open_with_the_reason(dialog, tmp_path, monkeypatch):
    blocker = tmp_path / 'config'
    blocker.write_text('a file where the folder should be')
    monkeypatch.setattr(dirtools.UserFileDirs, 'Config', str(blocker))
    _controller(dialog, 'saveAfterRecording')([ra.AfterRecordingAction(kind=ra.KIND_OPEN_IN_IMPROCESS)])
    assert 'Could not save' in dialog.statusLabel.text()
    assert dialog.result() != QtWidgets.QDialog.Accepted


def test_the_discard_button_shows_the_held_count_and_asks_for_the_discard(dialog, qtbot):
    assert not dialog.discardButton.isEnabled()
    dialog.setHeldRuns(3)
    assert dialog.discardButton.text() == 'Discard held script runs (3)'
    with qtbot.waitSignal(dialog.sigDiscardHeldRequested, timeout=1000):
        dialog.discardButton.click()


def test_the_stopped_early_box_is_shown_for_scripts_and_opening_and_round_trips(dialog, tmp_path):
    script = tmp_path / 's.py'
    script.write_text('pass')
    actions = [ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(script), includeStoppedEarly=True),
               ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path))]
    dialog.setActions(actions)
    dialog.show()
    box = lambda row: dialog.table.cellWidget(row, 5).stoppedEarly  # noqa: E731
    assert box(0).isChecked() and box(0).isVisible() and not box(1).isVisible()
    assert dialog.actions() == actions
    box(0).setChecked(False)
    assert dialog.actions()[0].includeStoppedEarly is False


def test_destinations_are_checked_on_a_worker_not_on_the_gui_thread(dialog, tmp_path, qtbot, monkeypatch):
    import threading
    seen = []
    real = ra.destinationProblems

    def spy(folder):
        seen.append(threading.current_thread().name)
        return real(folder)

    monkeypatch.setattr(ra, 'destinationProblems', spy)
    blocker = tmp_path / 'file'
    blocker.write_text('not a folder')
    dialog.setActions([ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(blocker / 'sub'))])
    label = dialog.table.cellWidget(0, 6)
    assert 'checking' in label.text()  # at once, before any answer
    qtbot.waitUntil(lambda: 'not a folder' in label.text(), timeout=5000)
    assert seen == ['AfterRecordingDestinationCheck']
    assert 'checking' not in label.text()


def test_a_destination_that_does_not_answer_is_said_not_waited_for(dialog, tmp_path, qtbot, monkeypatch):
    import threading
    release = threading.Event()
    monkeypatch.setattr(ra, 'destinationProblems', lambda folder: release.wait(10) and [])
    dialog.checkTimeoutMs = 100
    dialog.setActions([ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path / 'nas'))])
    label = dialog.table.cellWidget(0, 6)
    qtbot.waitUntil(lambda: 'not reachable (still checking)' in label.text(), timeout=5000)
    release.set()
    qtbot.waitUntil(lambda: label.text() == '', timeout=5000)  # the late answer replaces it


def test_the_while_acquiring_box_belongs_to_copy_rows_and_round_trips(dialog, tmp_path):
    actions = [ra.AfterRecordingAction(kind=ra.KIND_COPY, destination=str(tmp_path), copyWhileAcquiring=True),
               ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script=str(tmp_path / 's.py'))]
    dialog.setActions(actions)
    dialog.show()
    box = lambda row: dialog.table.cellWidget(row, 5).whileAcquiring  # noqa: E731
    assert box(0).isChecked() and box(0).isVisible() and not box(1).isVisible()
    assert dialog.actions() == actions


# N3: the dialog starts one probe thread per distinct destination text and per
# dialog opening; on a dead share none of them ends, and nothing reuses them.
def test_reviewer_N3_probe_threads_do_not_pile_up_on_a_dead_share(qtbot, monkeypatch, tmp_path):
    from imswitch.imcontrol.view.AfterRecordingDialog import AfterRecordingDialog
    release = threading.Event()
    monkeypatch.setattr(ra, 'destinationProblems', lambda folder: release.wait(20) and [])
    try:
        for n in range(5):  # opened five times (or five edits of the folder)
            dialog = AfterRecordingDialog()
            dialog.checkTimeoutMs = 50
            dialog.setActions([ra.AfterRecordingAction(kind=ra.KIND_COPY, destination='/nas/x')],
                              setup='s.json')
            qtbot.wait(600)
            dialog.deleteLater()
        alive = [t for t in threading.enumerate() if t.name == 'AfterRecordingDestinationCheck']
        assert len(alive) <= 1, f'{len(alive)} probe threads hang on one dead destination'
    finally:
        release.set()


def test_a_script_file_is_looked_for_on_a_worker_and_a_hung_share_reads_not_reachable(dialog, tmp_path, qtbot,
                                                                                      monkeypatch):
    seen, release = [], threading.Event()

    def hung(script):
        seen.append(threading.current_thread().name)
        release.wait(10)
        return []

    monkeypatch.setattr(ra, 'scriptProblems', hung)
    dialog.checkTimeoutMs = 100
    dialog.setActions([ra.AfterRecordingAction(kind=ra.KIND_SCRIPT, script='/nas/hook.py')])
    label = dialog.table.cellWidget(0, 6)
    assert 'checking' in label.text()
    qtbot.waitUntil(lambda: 'not reachable (still checking)' in label.text(), timeout=5000)
    assert seen == ['AfterRecordingDestinationCheck']
    release.set()
    qtbot.waitUntil(lambda: label.text() == '', timeout=5000)
