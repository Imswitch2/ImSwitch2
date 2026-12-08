"""Exclusive background Session reconciliation and GUI-owner commit."""
from collections import deque
import logging
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from imswitch.improcess.controller.ProcessingQueueController import ProcessingQueueController
from imswitch.improcess.controller.ProcessingSessionController import ProcessingSessionController
from imswitch.improcess.model.processing_session import ProcessingSession


class _Signal:
    def __init__(self):
        self.calls = []

    def emit(self, *args):
        self.calls.append(args)


class _Workspace:
    def __init__(self):
        self.active = False
        self.cancelling = False
        self.progress = None

    def setReconciliationActive(self, active):
        self.active = active

    def setReconciliationProgress(self, *args):
        self.progress = args

    def setReconciliationCancelling(self):
        self.cancelling = True


class _Harness:
    # Use the actual controller methods, without constructing its unrelated
    # reconstruction viewer, communication channel and acquisition probes.
    for _name in (
        'openSession', 'refresh', 'isReconciling', '_reconciliation_blocker',
        '_begin_reconciliation', '_validate_reconciliation', '_poll_reconciliation',
        '_end_reconciliation', 'cancelReconciliation', '_apply_session_save_settings',
        'closeSession', 'closeEvent', 'shutdownComplete', '_resultSaved',
    ):
        locals()[_name] = getattr(ProcessingSessionController, _name)
    del _name

    def __init__(self, session=None, workspace=None):
        self._session = session
        self._sessionMode = 'review'
        self._reconcileTask = None
        self._reconcileContext = None
        self._reconcileClosing = False
        self._reconcileInvalidated = False
        self._saveThread = None
        self._saveRequests = deque()
        self._addQueue = None
        self._autoSave = True
        self._saveFormat = 'tiff'
        self._resultStore = None
        self._main = SimpleNamespace()
        self._logger = logging.getLogger(__name__)
        self._dataWorkspace = workspace if workspace is not None else _Workspace()
        self._reconcileTimer = SimpleNamespace(start=lambda: None, stop=lambda: None)
        self.messages = []
        self.events = []
        self.associated = []
        self._widget = SimpleNamespace(
            setStatus=self.messages.append,
            requestSessionCloseChoice=lambda *args, **kwargs: 'keep',
        )
        self._processingQueueController = SimpleNamespace(
            queue=SimpleNamespace(current=None, paused=True),
            canCloseSession=lambda: True,
            sessionClosed=lambda: self.events.append('session closed'),
            sessionReconciliationFinished=lambda: self.events.append('scheduler released'),
        )
        self.sigCatalogChanged = _Signal()
        self.sigDatasetsAdded = _Signal()

    def _queue_controller(self):
        return self._processingQueueController

    def _activate_session(self, candidate):
        self.events.append('activated')
        self._session = candidate

    def _deactivate_session(self, **kwargs):
        self.events.append('deactivated')
        self._session = None

    def _results_associated_with_session(self, session):
        return self.associated

    def _rebuild_loaded_result_index(self):
        self.events.append('indexed')

    def _render(self):
        self.events.append('rendered')

    def _start_add_reconstructions(self, datasets):
        assert not self.isReconciling()
        self.events.append(('restore', [ds.id for ds in datasets]))

    def _stopDirectoryWatcher(self):
        self.events.append('watch stopped')


def _image(path):
    with h5py.File(path, 'w') as f:
        f.create_dataset('Camera', data=np.ones((2, 4, 5), np.uint16)).attrs['axes'] = ['Z', 'Y', 'X']


def _active(tmp_path):
    raw = tmp_path / 'raw'
    raw.mkdir()
    _image(raw / 'first.h5')
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    return session


def _wait(ctl, *, commit=True):
    task = ctl._reconcileTask
    deadline = monotonic() + 10
    while not task.done() and monotonic() < deadline:
        sleep(0.01)
    assert task.done()
    if commit:
        ctl._poll_reconciliation()
        assert not ctl.isReconciling()
    return task


def test_open_commits_and_restores_only_after_discovery(tmp_path):
    raw = tmp_path / 'raw'
    raw.mkdir()
    _image(raw / 'first.h5')
    results = tmp_path / 'results'
    ctl = _Harness()
    assert ctl.openSession(raw, results, settings={'auto_save': False, 'save_format': 'hdf5'},
                           restore_mode='all')
    _wait(ctl, commit=False)
    assert ctl._session is None and ctl._autoSave
    assert not results.exists() and ctl._dataWorkspace.active
    assert not ctl.openSession(raw, results)
    ctl._poll_reconciliation()
    assert ctl._session.manifest_path.exists()
    assert ctl._autoSave is False and ctl._saveFormat == 'hdf5'
    assert ctl.events == ['activated', 'scheduler released', ('restore', [ctl._session.datasets[0].id])]
    assert not ctl._dataWorkspace.active


def test_refresh_commits_in_place_and_emits_only_new_dataset_ids(tmp_path):
    active = _active(tmp_path)
    first_id = active.datasets[0].id
    active.set_favorite([first_id], True)
    _image(active.raw_root / 'second.h5')
    ctl = _Harness(active)
    ctl.refresh()
    _wait(ctl)
    assert ctl._session is active
    assert active.dataset_by_id(first_id).favorite and len(active.datasets) == 2
    added = tuple(ds.id for ds in active.datasets if ds.id != first_id)
    assert ctl.sigDatasetsAdded.calls == [(added,)]
    assert ctl.sigCatalogChanged.calls == [()]
    assert ctl.events == ['indexed', 'rendered', 'scheduler released']
    assert ctl._processingQueueController.queue.paused  # not resumed by the lock
    assert not ctl._dataWorkspace.active


@pytest.mark.parametrize('invalidate', ['favorite', 'saved-result', 'cancel'])
def test_stale_or_cancelled_refresh_never_overwrites_active_catalog(tmp_path, invalidate):
    active = _active(tmp_path)
    _image(active.raw_root / 'second.h5')
    ctl = _Harness(active)
    ctl.refresh()
    _wait(ctl, commit=False)
    if invalidate == 'favorite':
        active.set_favorite([active.datasets[0].id], True)
    elif invalidate == 'saved-result':
        # A save from an outside panel can happen even while Data is locked.
        ctl._resultSaved(None, object())
    else:
        ctl.cancelReconciliation()
        assert ctl._dataWorkspace.cancelling
    manifest = active.manifest_path.read_bytes()
    ctl._poll_reconciliation()
    assert ctl._session is active and len(active.datasets) == 1
    assert active.manifest_path.read_bytes() == manifest
    assert ctl.sigCatalogChanged.calls == []
    assert not ctl._dataWorkspace.active
    assert 'cancelled' in ctl.messages[-1] if invalidate == 'cancel' else 'changed during discovery' in ctl.messages[-1]


def test_failed_open_leaves_existing_session_and_settings_untouched(tmp_path):
    active = _active(tmp_path)
    ctl = _Harness(active)
    target = tmp_path / 'target-results'
    assert ctl.openSession(tmp_path / 'missing', target, settings={'auto_save': False})
    _wait(ctl)
    assert ctl._session is active and ctl._autoSave is True
    assert not target.exists()
    assert 'Raw-data folder does not exist' in ctl.messages[-1]
    assert not ctl._dataWorkspace.active


@pytest.mark.parametrize('choice', ['cancel', 'keep', 'commit-error'])
def test_switch_confirmed_before_candidate_manifest_is_written(tmp_path, monkeypatch, choice):
    active = _active(tmp_path)
    ctl = _Harness(active)
    ctl.associated = [SimpleNamespace()]
    target = tmp_path / 'new-raw'
    target.mkdir()
    results = tmp_path / 'new-results'
    _image(target / 'new.h5')
    assert ctl.openSession(target, results)
    task = _wait(ctl, commit=False)
    assert not results.exists()
    ctl._widget.requestSessionCloseChoice = lambda *a, **k: 'cancel' if choice == 'cancel' else 'keep'
    if choice == 'commit-error':
        def fail():
            raise OSError('cannot persist manifest')
        monkeypatch.setattr(task.result(), 'save_manifest', fail)
    ctl._poll_reconciliation()
    if choice == 'keep':
        assert ctl._session.raw_root == target
        assert ctl._session.manifest_path.exists()
        assert 'deactivated' in ctl.events and 'activated' in ctl.events
    else:
        assert ctl._session is active
        assert not results.exists()
        assert 'deactivated' not in ctl.events and 'activated' not in ctl.events
    assert not ctl._dataWorkspace.active


@pytest.mark.parametrize('blocker', ['monitor', 'save', 'restore', 'queue', 'direct', 'live'])
def test_busy_operations_refuse_discovery(tmp_path, blocker):
    ctl = _Harness()
    if blocker == 'monitor':
        ctl._sessionMode = 'follow'
    elif blocker == 'save':
        ctl._saveThread = object()
    elif blocker == 'restore':
        ctl._addQueue = []
    elif blocker == 'queue':
        ctl._processingQueueController.queue.current = object()
    elif blocker == 'direct':
        ctl._main.reconstructorManager = SimpleNamespace(isReconstructionRunning=lambda: True)
    elif blocker == 'live':
        ctl._main.liveModeController = SimpleNamespace(isLiveReconstructionRunning=lambda: True)
    assert not ctl.openSession(tmp_path, tmp_path / 'results')
    assert not ctl.isReconciling() and not ctl._dataWorkspace.active
    assert ctl.messages


def test_queue_scheduler_does_not_start_waiting_work_during_reconciliation():
    class Queue:
        @property
        def paused(self):
            pytest.fail('scheduler reached queue while Session discovery was active')

    queue = SimpleNamespace(
        _closing=False, _sessionController=SimpleNamespace(isReconciling=lambda: True), queue=Queue(),
    )
    ProcessingQueueController._process_next(queue)
    resumed = []
    ProcessingQueueController.sessionReconciliationFinished(
        SimpleNamespace(_process_next=lambda: resumed.append(True))
    )
    assert resumed == [True]


def test_data_workspace_stays_responsive_and_cancel_waits_for_worker(qtbot, monkeypatch, tmp_path):
    from qtpy import QtCore, QtWidgets
    from imswitch.improcess.view.DataWorkspaceFrame import DataWorkspaceFrame

    class QueueFrame(QtWidgets.QWidget):
        sigQueueCountChanged = QtCore.Signal(int)
        sigWaitingSelectionStateChanged = QtCore.Signal(object)

    class Footer(QtWidgets.QWidget):
        def setQueueSelectionState(self, *_):
            pass

        def setSelectionCount(self, *_):
            pass

        def setTimeLapseSelection(self, *_):
            pass

        def setContext(self, *_):
            pass

    workspace = DataWorkspaceFrame(QtWidgets.QWidget(), QtWidgets.QWidget(), QueueFrame(),
                                   QtWidgets.QWidget(), Footer())
    qtbot.addWidget(workspace)
    workspace.show()
    ctl = _Harness(workspace=workspace)
    timer = QtCore.QTimer(workspace)
    timer.setInterval(10)
    timer.timeout.connect(lambda: ctl._poll_reconciliation())
    ctl._reconcileTimer = timer
    workspace.sigCancelReconciliation.connect(ctl.cancelReconciliation)
    entered, release = Event(), Event()
    original = ProcessingSession.reconcile_all

    def slow(self, **kwargs):
        kwargs['on_progress']('Inspecting recordings', 1, 2)
        entered.set()
        assert release.wait(10)
        return original(self, **kwargs)

    monkeypatch.setattr(ProcessingSession, 'reconcile_all', slow)
    raw = tmp_path / 'raw'
    raw.mkdir()
    try:
        assert ctl.openSession(raw, tmp_path / 'results')
        qtbot.waitUntil(entered.is_set, timeout=5000)
        qtbot.waitUntil(lambda: workspace.reconciliationBar.maximum() == 2, timeout=5000)
        assert workspace.reconciliationBar.value() == 1
        assert not workspace.tabs.isEnabled() and not workspace.actionsFrame.isEnabled()
        assert workspace.reconciliationCancel.isEnabled()
        # A separate widget/event loop remains responsive while I/O is blocked.
        outside = QtWidgets.QPushButton('Other control')
        qtbot.addWidget(outside)
        clicked = []
        outside.clicked.connect(lambda: clicked.append(True))
        QtCore.QTimer.singleShot(0, outside.click)
        qtbot.waitUntil(lambda: clicked == [True], timeout=1000)
        workspace.reconciliationCancel.click()
        assert workspace.reconciliationLabel.text() == 'Cancelling…'
        assert not workspace.reconciliationCancel.isEnabled()
        assert ctl.isReconciling() and not workspace.tabs.isEnabled()
    finally:
        release.set()
        qtbot.waitUntil(lambda: not ctl.isReconciling(), timeout=10000)
    assert workspace.tabs.isEnabled() and workspace.actionsFrame.isEnabled()
    assert workspace.reconciliationRow.isHidden()
    assert ctl._session is None and not (tmp_path / 'results').exists()


def test_shutdown_cancels_without_activating_candidate(tmp_path):
    raw = tmp_path / 'raw'
    raw.mkdir()
    ctl = _Harness()
    assert ctl.openSession(raw, tmp_path / 'results')
    ctl.closeEvent()
    _wait(ctl)
    assert ctl.shutdownComplete()
    assert ctl._session is None and not (tmp_path / 'results').exists()
    assert 'activated' not in ctl.events and 'scheduler released' not in ctl.events
