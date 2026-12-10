"""M3A: Session Review/Follow observation is opt-in and runtime-only.

These tests exercise Session mode policy without requiring real raw files or
launching the full ImProcess main window. Run with a Qt-capable environment.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("qtpy")

from imswitch.improcess.controller.ProcessingSessionController import (
    ProcessingSessionController,
)
from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame
from imswitch.improcess._test.test_session_async_reconciliation import _Harness, _active, _image, _wait
from imswitch.improcess.live.discovery_retry import UnresolvedDiscoveryRetry


class _Signal:
    def __init__(self):
        self.calls = []

    def emit(self, *args):
        self.calls.append(args)

    def connect(self, slot):
        self.calls.append(("connected", slot))


class _FakeWatcher:
    instances = []
    fail_start = False

    def __init__(self, root, include_tiff_files=False, parent=None, **kwargs):
        self.root = root
        self.include_tiff_files = include_tiff_files
        self.sigFoldersChanged = _Signal()
        self.sigEntryFound = _Signal()
        self.sigEntryChanged = _Signal()
        self.sigEntryRemoved = _Signal()
        self.started = False
        self.deleted = False
        self.__class__.instances.append(self)

    @property
    def running(self):
        return self.started

    def seed_session_baseline(self, snapshot, *, catalog_folders):
        self.observed_entries = set(snapshot.entries)
        self.catalog_folders = catalog_folders

    def start(self, *, poll_immediately=True):
        assert not poll_immediately  # no second recursive GUI scan at startup
        if self.fail_start:
            raise RuntimeError("could not start timer")
        self.started = True

    def stop(self):
        self.started = False

    def deleteLater(self):
        self.deleted = True


class _MonitorHarness(_Harness):
    for _name in (
        'setSessionMode', '_startDirectoryWatcher', '_finish_monitor_startup',
        '_stopDirectoryWatcher', '_disableSessionAuto', '_admit_resolved_arrivals',
    ):
        locals()[_name] = getattr(ProcessingSessionController, _name)
    del _name

    def __init__(self, session):
        super().__init__(session)
        self._directoryWatcher = None
        self._widget.setSessionMode = lambda mode: self.events.append(('ui', mode))
        self._widget.setWatchingActive = lambda active: self.events.append(('watching', active))
        self._watchPendingPaths = set()
        self._watchUnresolvedPaths = set()
        self._watchRetrySchedule = UnresolvedDiscoveryRetry()
        self._watchRetryTimer = SimpleNamespace(stop=lambda: None)
        self._watchReconcileTimer = SimpleNamespace(stop=lambda: None)
        self._watchNeedsFullReconcile = False
        self._watchAutoArrivals = {}
        self._watchLapseChildren = {}
        self._processingQueueController.setAutoEnabled = lambda enabled: self.events.append(('auto', enabled))
        self._processingQueueController.setProcessWhileAcquiring = lambda enabled: None
        self._processingQueueController.notifyPendingAutoChanged = lambda: self.events.append('pending changed')
        self.sigAutoAcquisitionsAdmitted = _Signal()

    def _sync_folder_controls(self):
        pass

    def _sync_auto_availability(self):
        self.events.append(('auto-available', self._sessionMode))

    def _syncWatchRetryTimer(self):
        pass

    def _sessionFoldersChanged(self, folders):
        pass

    def _sessionPathFound(self, path):
        pass

    def _sessionPathChanged(self, path):
        pass

    def _sessionPathRemoved(self, path):
        pass


@pytest.fixture
def fake_watcher(monkeypatch):
    import imswitch.improcess.controller.ProcessingSessionController as module
    _FakeWatcher.instances = []
    monkeypatch.setattr(module, "DirectoryWatcher", _FakeWatcher)
    return _FakeWatcher


@pytest.mark.parametrize("catalog_changed", [False, True])
def test_review_is_passive_and_follow_reconciles_baseline_once(tmp_path, fake_watcher, catalog_changed):
    session = _active(tmp_path)
    original_dataset = session.datasets[0]
    if catalog_changed:
        _image(session.raw_root / 'new-from-review.h5')
    # A historically unreadable source belongs to the initial baseline too.
    unreadable = session.raw_root / 'unreadable.h5'
    unreadable.touch()
    ctl = _MonitorHarness(session)
    ctl.setSessionMode('follow')
    assert ctl.isReconciling() and ctl._dataWorkspace.active
    assert ctl._sessionMode == 'review' and ctl._directoryWatcher is None
    assert not fake_watcher.instances
    _wait(ctl, commit=False)
    assert session.datasets == [original_dataset]
    ctl._poll_reconciliation()
    assert ctl._sessionMode == 'follow'
    assert len(fake_watcher.instances) == 1
    assert ctl._directoryWatcher.started and ctl._directoryWatcher.include_tiff_files
    assert ctl._watchUnresolvedPaths == {str(unreadable)}
    # Unreadable files may change the filesystem snapshot even without adding a row.
    added = tuple(ds.id for ds in session.datasets if ds.id != original_dataset.id)
    assert bool(added) == catalog_changed
    assert ctl.sigDatasetsAdded.calls == ([(added,)] if catalog_changed else [])
    assert ('auto', True) not in ctl.events
    assert not ctl._watchAutoArrivals and not ctl.sigAutoAcquisitionsAdmitted.calls
    assert not ctl._dataWorkspace.active

    # Repeated Follow is idempotent and Review stops the actual observer.
    ctl.setSessionMode('follow')
    assert not ctl.isReconciling() and len(fake_watcher.instances) == 1
    assert ('watching', True) in ctl.events
    watcher = ctl._directoryWatcher
    ctl.setSessionMode('review')
    assert ctl._directoryWatcher is None and watcher.deleted
    assert ctl._sessionMode == 'review' and not ctl._watchUnresolvedPaths


def test_monitor_unchanged_catalog_does_not_render_or_persist(tmp_path, fake_watcher):
    session = _active(tmp_path)
    datasets = session.datasets
    manifest = session.manifest_path.stat().st_mtime_ns
    ctl = _MonitorHarness(session)
    ctl.setSessionMode('follow')
    _wait(ctl)
    assert ctl._sessionMode == 'follow' and session.datasets is datasets
    assert session.manifest_path.stat().st_mtime_ns == manifest
    assert 'rendered' not in ctl.events and not ctl.sigCatalogChanged.calls


@pytest.mark.parametrize('outcome', ['cancel', 'stale', 'baseline-error', 'start-error', 'commit-error'])
def test_monitor_startup_failure_keeps_review_catalog_and_pending_tokens(
    tmp_path, fake_watcher, monkeypatch, outcome,
):
    from imswitch.improcess.controller import session_reconcile_worker as worker
    session = _active(tmp_path)
    _image(session.raw_root / 'new.h5')
    ctl = _MonitorHarness(session)
    recipe = {'auto_directory': str(session.raw_root)}
    missing = str(session.raw_root / 'missing.h5')
    ctl._watchAutoArrivals[missing] = recipe
    if outcome == 'baseline-error':
        def denied(*args, **kwargs):
            raise PermissionError('baseline unreadable')
        monkeypatch.setattr(worker, 'capture_session_watch_snapshot', denied)
    elif outcome == 'start-error':
        monkeypatch.setattr(fake_watcher, 'fail_start', True)
    ctl.setSessionMode('follow')
    task = _wait(ctl, commit=False)
    if outcome == 'commit-error':
        def denied_commit():
            raise OSError('manifest write failed')
        monkeypatch.setattr(task.result(), 'save_manifest', denied_commit)
    if outcome == 'cancel':
        ctl.cancelReconciliation()
    elif outcome == 'stale':
        session.set_favorite([session.datasets[0].id], True)
    manifest = session.manifest_path.read_bytes()
    ctl._poll_reconciliation()
    assert ctl._session is session and len(session.datasets) == 1
    assert session.manifest_path.read_bytes() == manifest
    assert ctl._sessionMode == 'review' and ctl._directoryWatcher is None
    assert not ctl.isReconciling() and not ctl._dataWorkspace.active
    assert ctl._watchAutoArrivals == {missing: recipe}
    assert not ctl.sigAutoAcquisitionsAdmitted.calls
    assert all(w.deleted for w in fake_watcher.instances)


def test_monitor_admits_only_existing_tokens_and_prunes_missing(tmp_path, fake_watcher):
    session = _active(tmp_path)
    admitted = session.raw_root / 'admitted.h5'
    historical = session.raw_root / 'historical.h5'
    _image(admitted)
    _image(historical)
    ctl = _MonitorHarness(session)
    recipe = {'auto_directory': str(session.raw_root)}
    ctl._watchAutoArrivals[str(admitted)] = recipe
    ctl._watchAutoArrivals[str(session.raw_root / 'missing.h5')] = recipe
    ctl.setSessionMode('follow')
    _wait(ctl)
    dataset = next(ds for ds in session.datasets if ds.primary_path == str(admitted))
    assert ctl.sigAutoAcquisitionsAdmitted.calls == [((dataset.id,), recipe)]
    assert not ctl._watchAutoArrivals
    assert ('auto', True) not in ctl.events


def test_monitor_start_refuses_busy_queue(tmp_path, fake_watcher):
    ctl = _MonitorHarness(_active(tmp_path))
    ctl._processingQueueController.queue.current = object()
    ctl.setSessionMode('follow')
    assert ctl._sessionMode == 'review' and not ctl.isReconciling()
    assert not fake_watcher.instances


def test_review_ignores_stale_queued_watcher_events():
    fake = SimpleNamespace(
        _session=object(), _sessionMode="review",
        _watchPendingPaths=set(), _watchUnresolvedPaths=set(),
        _pathBelongsToResults=lambda path: False,
        _watchReconcileTimer=SimpleNamespace(start=lambda: pytest.fail("timer started")),
    )
    ProcessingSessionController._sessionPathFound(fake, "/tmp/later.h5")
    ProcessingSessionController._sessionPathChanged(fake, "/tmp/later.h5")
    ProcessingSessionController._sessionPathRemoved(fake, "/tmp/later.h5")
    assert fake._watchPendingPaths == set()


def test_auto_toggle_is_available_only_while_watching(tmp_path):
    calls = []
    queue = SimpleNamespace(
        autoPolicy=SimpleNamespace(enabled=False),
        setAutoEnabled=lambda enabled: calls.append(("auto", enabled)),
        setProcessWhileAcquiring=lambda enabled: calls.append(("while", enabled)),
    )
    fake = SimpleNamespace(
        _session=SimpleNamespace(raw_root=tmp_path), _sessionMode="review",
        _browseDirectory=tmp_path, _autoDirectory=None,
        _main=SimpleNamespace(_activeReconstructor=SimpleNamespace(result_role="derived")),
        _directoryWatcher=SimpleNamespace(poll_now=lambda: True),
        _queue_controller=lambda: queue, _sync_auto_availability=lambda: None,
        _sync_folder_controls=lambda: None,
        _widget=SimpleNamespace(setStatus=lambda _msg: None),
    )
    fake._auto_target_allowed = lambda path: ProcessingSessionController._auto_target_allowed(fake, path)
    ProcessingSessionController.setAutoProcessingEnabled(fake, True)
    assert calls == [("auto", False), ("while", False)]
    assert fake._autoDirectory is None
    calls.clear()
    fake._sessionMode = "follow"
    ProcessingSessionController.setAutoProcessingEnabled(fake, True)
    assert calls == [("auto", True)]
    assert fake._autoDirectory == tmp_path


def test_session_watching_toggle_and_refresh_visibility(qtbot):
    frame = ProcessingSessionFrame()
    qtbot.addWidget(frame)
    assert not frame.watchToggle.isEnabled()
    frame.setSessionActive(True, "example")
    assert not frame.refreshBtn.isHidden()
    seen = []
    frame.sigSessionModeChanged.connect(seen.append)
    frame.watchToggle.setChecked(True)
    assert seen == ["follow"]
    frame.setSessionMode("follow")
    assert frame.watchToggle.isChecked()
    assert frame.refreshBtn.isHidden()
    frame.setSessionMode("review")
    assert not frame.watchToggle.isChecked()
    assert not frame.refreshBtn.isHidden()
    assert seen == ["follow"]  # controller update does not re-emit
    frame.setSessionActive(False)
    assert not frame.watchToggle.isEnabled()


def test_opening_session_resets_follow_without_persisting(monkeypatch, tmp_path):
    import imswitch.improcess.controller.ProcessingSessionController as module

    monkeypatch.setattr(module, "SessionResultStore", lambda *_args, **_kwargs: object())
    observed = []
    widget = SimpleNamespace(
        setSessionMode=lambda mode: observed.append(("mode", mode)),
        setSessionActive=lambda active, label="": observed.append(("active", active)),
        setStatus=lambda status: None,
    )
    session = SimpleNamespace(raw_root=tmp_path, results_root=tmp_path / "results", datasets=[])
    fake = SimpleNamespace(
        _sessionMode="follow", _session=object(), _saveFormat="tiff",
        _watchAutoArrivals={}, _watchLapseChildren={},
        _autoCalibrationSeenJobs=set(),
        _widget=widget, _stopDirectoryWatcher=lambda: observed.append(("stop",)),
        _disableSessionAuto=lambda: observed.append(("auto-off",)),
        _sync_auto_availability=lambda: observed.append(("auto-available",)),
        _loaded_result_signature=lambda: (), _rebuild_loaded_result_index=lambda: None,
        _main=SimpleNamespace(_currentDataObj=None),
        _sync_current_dataset=lambda _obj: None, _render=lambda: None,
        _followActiveReconstruction=False, _reconstruction=None,
        sigCatalogChanged=_Signal(),
    )
    ProcessingSessionController._activate_session(fake, session)
    assert fake._sessionMode == "review"
    assert fake._session is session
    assert fake._browseDirectory == tmp_path
    assert fake._autoDirectory is None
    assert ("mode", "review") in observed
    assert ("auto-off",) in observed
    assert ("active", True) in observed


def test_legacy_live_saving_remains_session_owned_in_review(tmp_path):
    from imswitch.improcess.controller.LiveModeController import LiveModeController

    root = tmp_path / "raw"
    root.mkdir()
    fake = SimpleNamespace(
        _session_controller=SimpleNamespace(session=SimpleNamespace(raw_root=root))
    )
    assert LiveModeController._root_has_processing_session(fake, str(root))
    assert not LiveModeController._root_has_processing_session(fake, str(tmp_path / "other"))
    fake._session_controller.session = None
    assert not LiveModeController._root_has_processing_session(fake, str(root))


def test_monitor_baseline_index_includes_manifest_directory_and_pending_retry(tmp_path):
    root = tmp_path / 'raw'
    scan = root / 'folder' / 'scan.h5'
    manifest = root / 'tiling' / 'tiles.json'
    scan.parent.mkdir(parents=True)
    manifest.parent.mkdir(parents=True)
    scan.touch()
    manifest.touch()
    session = SimpleNamespace(raw_root=root, datasets=[
        SimpleNamespace(primary_path=str(scan), source_refs=[]),
        SimpleNamespace(kind='tiling', primary_path=str(manifest),
                        source_refs=[], acquisition_state='pending'),
    ])
    known, pending = ProcessingSessionController._watch_reconcile_index(session)
    assert {root, scan, scan.parent, manifest, manifest.parent} <= known
    assert pending == {manifest.parent}
    assert root / 'unknown.h5' not in known
    manifest.unlink()
    known, pending = ProcessingSessionController._watch_reconcile_index(session)
    assert manifest.parent in known and not pending
