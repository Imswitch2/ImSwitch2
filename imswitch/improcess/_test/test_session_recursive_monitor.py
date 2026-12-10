"""P3: exact physical watcher events, logical arrivals and manifest readiness."""
from pathlib import Path
from types import MethodType, SimpleNamespace
import importlib
import os

import pytest

from imswitch.improcess.live.discovery import DirectoryWatcher
from imswitch.improcess.live.discovery_retry import UnresolvedDiscoveryRetry
from imswitch.improcess.controller.ProcessingSessionController import ProcessingSessionController as SC
from imswitch.improcess.controller.ProcessingQueueController import ProcessingQueueController as QC
from imswitch.improcess.execution.readiness import ReadinessState, probe_tiling
from imswitch.improcess.model.processing_session import ProcessingSession
from imswitch.improcess.model.processing_queue import ProcessingQueue, ExecutionRequirement, ProcessingOrigin
from imswitch.improcess._test.test_session_acquisition_folders import _image, _run


def _watcher(raw, results, **kwargs):
    return DirectoryWatcher(str(raw), include_tiff_files=True,
                            session_results_root=results, **kwargs)


def test_recursive_snapshot_does_not_enter_acquisitions(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    org = raw / 'Cell1' / 'nested'
    org.mkdir(parents=True)
    results = raw / 'results'
    results.mkdir()
    run = org / 'tiling_123456'
    run.mkdir()
    for i in range(441):
        (run / f'tile_{i:03}.tiff').touch()
    series = org / 'timelapse_20261205_123456'
    (series / 't0').mkdir(parents=True)
    (series / 't0' / 'tiles.json').touch()
    store = org / 'image.zarr'
    (store / 'chunks').mkdir(parents=True)
    (results / 'ignore.h5').touch()
    original_iterdir = Path.iterdir

    def no_payload_listing(path):
        assert path not in {run, series, store, results}, f'Unexpected descent into {path}'
        return original_iterdir(path)

    monkeypatch.setattr(Path, 'iterdir', no_payload_listing)
    watcher = _watcher(raw, results)
    assert set(watcher.scan_once()) == {str(run), str(series), str(store)}
    before = (raw / 'Cell1').stat()
    (org / 'new.h5').touch()
    empty = org / 'empty'
    empty.mkdir()
    os.utime(raw / 'Cell1', ns=(before.st_atime_ns, before.st_mtime_ns))
    folders = []
    found = []
    changed = []
    watcher.sigFoldersChanged.connect(folders.append)
    watcher.sigEntryFound.connect(found.append)
    watcher.sigEntryChanged.connect(changed.append)
    assert watcher.poll_now()
    assert found == [str(org / 'new.h5')]
    assert empty in folders[-1] and run not in folders[-1]
    (run / 'more.tiff').touch()
    (store / 'chunks' / 'data').touch()
    assert watcher.poll_now()
    assert changed == []  # no tile or chunk discovery
    (run / 'tiles.json').write_text('{}')
    # Updating detail tracking must not reset an unseen manifest change.
    watcher.set_detail_paths({str(store): [str(store / 'zarr.json')]})
    assert watcher.poll_now()
    assert changed == [str(run)]
    empty.rmdir()
    assert watcher.poll_now()
    assert empty not in folders[-1]
    assert str(run) in watcher.observed_entries
    assert watcher.scan_updates() == ([], [], [])


def test_recursive_snapshot_failure_is_not_deletion(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    org = raw / 'A'
    org.mkdir(parents=True)
    file = org / 'scan.h5'
    file.touch()
    watcher = _watcher(raw, tmp_path / 'results')
    assert watcher.scan_once() == [str(file)]
    removed = []
    watcher.sigEntryRemoved.connect(removed.append)
    original = Path.iterdir

    def denied(path):
        if path == org:
            raise PermissionError('temporary access denial')
        return original(path)

    with monkeypatch.context() as m:
        m.setattr(Path, 'iterdir', denied)
        assert not watcher.poll_now()
        assert watcher.observed_entries == {str(file)} and not removed
    file.unlink()
    assert watcher.poll_now()
    assert removed == [str(file)]


class _Timer:
    def start(self): pass
    def stop(self): pass
    def isActive(self): return False


class _Signal:
    def __init__(self): self.calls = []
    def emit(self, *args): self.calls.append(args)


def _bind(fake, cls, *methods):
    for name in methods:
        setattr(fake, name, MethodType(getattr(cls, name), fake))
    return fake


def _monitor_harness(tmp_path, plugin, monkeypatch):
    raw = tmp_path / 'raw'
    for p in (raw / 'A' / 'deep', raw / 'B'):
        p.mkdir(parents=True)
    session = ProcessingSession(raw, raw / 'results')
    session.refresh()
    watcher = _watcher(raw, session.results_root,
                       known_acquisition_folders=session._known_folder_boundaries)
    assert watcher.poll_now()  # passive baseline
    notices = []
    emitted = _Signal()
    fake = SimpleNamespace(
        _session=session, _sessionMode='follow', _browseDirectory=raw / 'A',
        _autoDirectory=None, _directoryWatcher=watcher,
        _watchAutoArrivals={}, _watchPendingPaths=set(), _watchUnresolvedPaths=set(),
        _watchAcquisitionRetryPaths=set(), _watchNeedsFullReconcile=False,
        _observedStagedPublicPaths=set(), _stagedHdf5Paths=set(),
        _watchRetrySchedule=UnresolvedDiscoveryRetry(), _watchRetryTimer=_Timer(),
        _watchReconcileTimer=_Timer(), _render=lambda: None,
        _sync_folder_controls=lambda: None, _sync_auto_availability=lambda: None,
        _main=SimpleNamespace(_activeReconstructor=plugin),
        _widget=SimpleNamespace(setStatus=notices.append),
        _logger=SimpleNamespace(exception=lambda *_: pytest.fail('Reconciliation failed')),
        sigCatalogChanged=_Signal(), sigDatasetsAdded=_Signal(),
        sigAutoAcquisitionsAdmitted=emitted,
    )
    _bind(fake, SC, '_auto_target_allowed', '_auto_switch_has_pending_input',
          'moveAutoToBrowseDirectory', 'setAutoProcessingEnabled', '_disableSessionAuto',
          '_pathBelongsToResults', '_sessionKnowsRootEntry', '_is_known_lapse_member',
          '_sessionFoldersChanged', '_sessionPathFound', '_sessionPathChanged',
          '_sessionPathRemoved', '_flushWatcherReconcile', '_retryUnresolvedPaths',
          '_syncWatchRetryTimer', '_dataset_ids_for_watch_path', '_admit_resolved_arrivals',
          '_stopped_marker_arrived', '_collect_staged_hdf5', '_refresh_staged_hdf5',
          'reportAutoSkipped')
    fake._source_paths = SC._source_paths
    fake._is_hdf5_stage = SC._is_hdf5_stage
    queue = SimpleNamespace(queue=ProcessingQueue(), autoPolicy=SimpleNamespace(enabled=False),
                            _processWhileAcquiring=False, _incrementalRunner=None,
                            _autoTimepointStates={}, _readinessCached={}, _readinessDue={},
                            _readinessInspected={}, _sessionController=SimpleNamespace(
                                session=session, isDatasetProcessed=lambda _: False,
                                reportAutoSkipped=fake.reportAutoSkipped),
                            _main=fake._main, _emit_changed=lambda: None, _process_next=lambda: None)
    queue._job_for_dataset = QC._job_for_dataset
    queue._source_kind = QC._source_kind
    queue.setAutoEnabled = lambda v: setattr(queue.autoPolicy, 'enabled', v)
    queue.setProcessWhileAcquiring = lambda v: setattr(queue, '_processWhileAcquiring', v)
    queue.captureAutoRecipe = lambda: {'reconstructor_id': plugin.id, 'params': {'frozen': 1},
                                       'execution_requirement': 'follow'}
    _bind(queue, QC, 'enqueueAutoArrivals', '_probe_auto_readiness', '_resolve_job_source',
          'hasAutoWorkAwaitingInput')
    queue._inspection_lapse_readiness_source = QC._inspection_lapse_readiness_source
    fake._queue_controller = lambda: queue
    module = importlib.import_module('imswitch.improcess.controller.ProcessingQueueController')
    monkeypatch.setattr(module, 'get_registry', lambda: SimpleNamespace(
        get_reconstructor=lambda *_a, **_kw: plugin))
    emitted.emit = lambda ids, recipe: (emitted.calls.append((ids, recipe)),
                                        queue.enqueueAutoArrivals(ids, recipe))
    # The fake is not a QObject: PyQt cannot connect its bound @Slot methods
    # directly. Forward through plain callables, keeping the real slot bodies.
    watcher.sigFoldersChanged.connect(lambda folders: fake._sessionFoldersChanged(folders))
    watcher.sigEntryFound.connect(lambda path: fake._sessionPathFound(path))
    watcher.sigEntryChanged.connect(lambda path: fake._sessionPathChanged(path))
    watcher.sigEntryRemoved.connect(lambda path: fake._sessionPathRemoved(path))

    def poll():
        assert watcher.poll_now()
        if fake._watchPendingPaths or fake._watchNeedsFullReconcile:
            fake._flushWatcherReconcile()

    return raw, session, fake, queue, notices, poll


def test_monitor_global_auto_local_and_no_backfill(tmp_path, monkeypatch):
    plugin = SimpleNamespace(id='monalisa', accepted_source_kinds=('image',), result_role='derived')
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    preexisting = _image(raw / 'A' / 'old.h5')
    ctl.setAutoProcessingEnabled(True)  # drains unseen existing file first
    assert ctl._autoDirectory == raw / 'A'
    assert not ctl._watchAutoArrivals
    paths = [_image(raw / name) for name in ('A/new.h5', 'A/deep/new.h5', 'B/new.h5', 'new.h5')]
    ctl._browseDirectory = raw / 'B'  # navigation does not change Auto
    poll()
    assert {ds.primary_path for ds in session.datasets} == {str(p) for p in [preexisting, *paths]}
    assert len(queue.queue.waiting) == 1
    assert session.dataset_by_id(queue.queue.waiting[0].dataset_id).primary_path == str(paths[0])
    assert ctl._autoDirectory == raw / 'A'
    assert queue.queue.waiting[0].params == {'frozen': 1}


@pytest.mark.parametrize('token', ['time', 'scan'])
def test_multifile_arrival_uses_t0_even_if_catalog_anchor_moves(tmp_path, monkeypatch, token):
    plugin = SimpleNamespace(id='monalisa', accepted_source_kinds=('image',), result_role='derived')
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    ctl.setAutoProcessingEnabled(True)
    for t in (0, 1):
        _image(raw / 'A' / f'movie_{token}{t}_CAM.h5', **{
            'recording:num_timepoints': 3, 'recording:lapse_index': t,
            'recording:single_lapse_file': False, 'recording:detector_name': 'CAM'})
    poll()
    (lapse,) = session.datasets
    assert lapse.kind == 'time-lapse'
    assert len(queue.queue.waiting) == 1
    assert queue.queue.waiting[0].dataset_id == lapse.id
    queue.queue.remove_waiting([queue.queue.waiting[0].id])  # explicit abandon
    _image(raw / 'A' / f'movie_{token}2_CAM.h5', **{
        'recording:num_timepoints': 3, 'recording:lapse_index': 2,
        'recording:single_lapse_file': False, 'recording:detector_name': 'CAM'})
    poll()
    assert len(session.datasets) == 1
    assert not queue.queue.waiting and not ctl._watchAutoArrivals


def test_pending_tiling_finite_job_and_switch_guard(tmp_path, monkeypatch):
    plugin = SimpleNamespace(id='tiling-mosaic', accepted_source_kinds=('image','tiling-manifest'),
                             result_role='derived')
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    ctl.setAutoProcessingEnabled(True)
    run = raw / 'A' / 'tiling_123456'
    run.mkdir()
    (run / 'tile_000.ome.tiff').touch()
    poll()
    (dataset,) = session.datasets
    (job,) = queue.queue.waiting
    assert dataset.kind == 'tiling' and dataset.acquisition_state == 'pending'
    assert job.execution_requirement == ExecutionRequirement.FINITE
    assert probe_tiling(dataset).state == ReadinessState.ACQUIRING
    ctl._browseDirectory = raw / 'B'
    ctl.moveAutoToBrowseDirectory()
    assert ctl._autoDirectory == raw / 'A' and 'incoming data' in notices[-1]
    manifest = run / 'tiles.json'
    manifest.write_text('{')
    poll()
    assert probe_tiling(dataset).state == ReadinessState.UNKNOWN
    assert len(queue.queue.waiting) == 1 and str(run) in ctl._watchUnresolvedPaths
    _run(run, pixels=True)
    poll()
    owner = session.dataset_by_id(dataset.id)
    assert owner.acquisition_state == 'ready'
    assert probe_tiling(owner).state == ReadinessState.READY
    assert len(queue.queue.waiting) == 1 and len(ctl.sigAutoAcquisitionsAdmitted.calls) == 1
    assert str(run) not in ctl._watchUnresolvedPaths
    queue._readinessDue.clear()  # simulate next throttled probe
    ctl.moveAutoToBrowseDirectory()
    assert ctl._autoDirectory == raw / 'B' and len(queue.queue.waiting) == 1
    # A new empty organizational folder and its deletion update navigation,
    # but do not grant an arrival. Removing the Auto folder disarms only Auto.
    (raw / 'B').rmdir()
    poll()
    assert ctl._autoDirectory is None and not queue.autoPolicy.enabled
    assert len(queue.queue.waiting) == 1


def test_abandoned_tiling_is_not_resubmitted_and_series_stays_unsupported(tmp_path, monkeypatch):
    plugin = SimpleNamespace(id='tiling-mosaic', accepted_source_kinds=('image','tiling-manifest'), result_role='derived')
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    ctl.setAutoProcessingEnabled(True)
    run = raw / 'A' / 'tiling_123456'
    run.mkdir()
    poll()
    queue.queue.remove_waiting([queue.queue.waiting[0].id])
    _run(run)
    series = raw / 'A' / 'timelapse_20261205_123456'
    _run(series / 't0')
    (series / 'timelapse.json').write_text('{"kind":"tiling", "timepoints":2}')
    poll()
    assert sorted(ds.kind for ds in session.datasets) == ['tiling', 'tiling-timelapse']
    assert not queue.queue.waiting
    assert len(ctl.sigAutoAcquisitionsAdmitted.calls) == 1


def test_incompatible_tiling_is_catalogued_but_not_queued(tmp_path, monkeypatch):
    plugin = SimpleNamespace(id='monalisa', accepted_source_kinds=('image',), result_role='derived')
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    ctl.setAutoProcessingEnabled(True)
    _run(raw / 'A' / 'tiling_123456')
    poll()
    assert len(session.datasets) == 1 and session.datasets[0].kind == 'tiling'
    assert not queue.queue.waiting and 'Auto skipped' in notices[-1]


def test_scheduler_skips_pending_and_executes_ready_mosaic(tmp_path, monkeypatch):
    import numpy as np
    from imswitch.improcess.reconstructors.tiling.reconstructor import TilingReconstructor
    from imswitch.improcess.reconstructors.run import run_reconstruction
    from imswitch.improcess.model.tiling_source import open_tiling_source
    plugin = TilingReconstructor()
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    ctl.setAutoProcessingEnabled(True)
    pending = raw / 'A' / 'tiling_000001'
    pending.mkdir()
    poll()
    interrupted = _run(raw / 'A' / 'tiling_000002', completed=False)
    delayed = _run(raw / 'A' / 'tiling_000003', pixels=True)
    delayed_payload = delayed.parent / 'tile_001.ome.tiff'
    delayed_bytes = delayed_payload.read_bytes()
    delayed_payload.unlink()
    ready = _run(raw / 'A' / 'tiling_000004', pixels=True)
    poll()
    assert len(queue.queue.waiting) == 4
    queue._closing = False
    queue._offlineThread = None
    queue._clear_readiness = lambda _: None
    queue._emit_progress_changed = lambda: None
    queue._display_error_for_source_failure = QC._display_error_for_source_failure
    queue._finish_current = lambda error, **kw: queue.queue.fail_current(error)
    outputs = []

    def offline(job, source, reconstructor, **kwargs):
        data = open_tiling_source(source.primary_path)
        assert kwargs['ready_manifest_fingerprint'] == data.sourceFingerprint
        assert Path(source.primary_path) == (ready if not outputs else delayed)
        result = run_reconstruction(reconstructor, data, {
            'refine': False, 'blend': True, 'max_shift_px': None, 'project': False}).result
        outputs.append(result.data)
        queue.queue.complete_current()

    queue._start_offline = offline
    QC._process_next(queue)
    assert len(queue.queue.history) == 1
    assert 'interrupted' in queue.queue.history[0].error.lower()
    QC._process_next(queue)
    assert len(outputs) == 1
    np.testing.assert_allclose(outputs[0][:, :8], 10)
    np.testing.assert_allclose(outputs[0][:, 8:], 11)
    assert len(queue.queue.waiting) == 2
    assert Path(session.dataset_by_id(queue.queue.waiting[0].dataset_id).primary_path).parent == pending
    delayed_payload.write_bytes(delayed_bytes)
    queue._readinessDue.clear()
    QC._process_next(queue)
    assert len(outputs) == 2 and len(queue.queue.waiting) == 1
    np.testing.assert_array_equal(outputs[0], outputs[1])


def test_ready_manifest_replaced_before_worker_is_rejected(tmp_path, monkeypatch):
    from imswitch.improcess.reconstructors.tiling.reconstructor import TilingReconstructor
    plugin = TilingReconstructor()
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    ctl.setAutoProcessingEnabled(True)
    manifest = _run(raw / 'A' / 'tiling_123456', pixels=True)
    poll()
    source = session.datasets[0]
    status = probe_tiling(source)
    assert status.state == ReadinessState.READY
    manifest.write_text(manifest.read_text() + '\n')
    errors = []
    queue._logger = SimpleNamespace(info=lambda *a: None, exception=lambda *a: None)
    queue._planned_timepoints = QC._planned_timepoints
    queue._finish_current = lambda error, **kwargs: errors.append(error)
    QC._start_offline(queue, queue.queue.waiting[0], source, plugin,
                      ready_manifest_fingerprint=status.manifest_fingerprint)
    assert len(errors) == 1 and 'changed after Auto readiness' in errors[0]


@pytest.mark.parametrize("staged", [False, True])
@pytest.mark.parametrize("abandon,disable_auto", [(False, True), (True, True), (True, False)])
def test_unresolved_auto_arrivals_can_be_removed_before_publication(
        tmp_path, monkeypatch, staged, abandon, disable_auto):
    plugin = SimpleNamespace(id='monalisa', accepted_source_kinds=('image',), result_role='derived')
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    _bind(ctl, SC, 'pendingAutoArrivals', 'abandonPendingAutoArrivals')
    queue._sessionController.pendingAutoArrivals = ctl.pendingAutoArrivals
    queue._sessionController.abandonPendingAutoArrivals = ctl.abandonPendingAutoArrivals
    queue._currentProgress = queue._lastTerminalStatus = {}
    snapshots = []
    queue.notifyPendingAutoChanged = lambda: snapshots.append(QC.queueSnapshot(queue))
    queue._emit_changed = queue.notifyPendingAutoChanged
    ctl.setAutoProcessingEnabled(True)
    public = raw / 'A' / 'scan.h5'
    physical = Path(str(public) + '.partial') if staged else public
    physical.touch()
    poll()
    (row,) = QC.queueSnapshot(queue)['pending_arrivals']
    assert row['path'] == str(public) and not queue.queue.waiting
    assert snapshots[-1]['pending_arrivals'] == (row,)
    assert ctl._auto_switch_has_pending_input(raw / 'A')
    if abandon:
        assert QC.removeWaiting(queue, [row['id']]) == 1
        assert QC.removeWaiting(queue, [row['id']]) == 0
        assert not QC.queueSnapshot(queue)['pending_arrivals']
        assert not ctl._auto_switch_has_pending_input(raw / 'A')
    if disable_auto:
        ctl.setAutoProcessingEnabled(False)
    if staged:
        physical.unlink()
    _image(public)
    poll()
    assert len(session.datasets) == 1
    assert not QC.queueSnapshot(queue)['pending_arrivals']
    assert len(queue.queue.waiting) == (0 if abandon else 1)


def test_completed_tiling_waits_for_payload_without_manifest_change(tmp_path, monkeypatch):
    plugin = SimpleNamespace(id='tiling-mosaic', accepted_source_kinds=('image','tiling-manifest'),
                             result_role='derived')
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    ctl.setAutoProcessingEnabled(True)
    manifest = _run(raw / 'A' / 'tiling_123456')
    payload = manifest.parent / 'tile_001.ome.tiff'
    payload.unlink()
    poll()
    (ds,) = session.datasets
    (job,) = queue.queue.waiting
    assert ds.acquisition_state == 'pending'
    assert str(manifest.parent) in ctl._watchUnresolvedPaths
    assert queue._probe_auto_readiness(job, ds).state == ReadinessState.ACQUIRING
    ctl._browseDirectory = raw / 'B'
    ctl.moveAutoToBrowseDirectory()
    assert ctl._autoDirectory == raw / 'A'
    payload.touch()
    poll()  # no manifest change, so watcher does not need to see the file
    assert session.datasets[0].acquisition_state == 'pending'
    assert queue._probe_auto_readiness(job, ds).state == ReadinessState.ACQUIRING
    queue._readinessDue.clear()
    assert queue._probe_auto_readiness(job, ds).state == ReadinessState.READY
    # Force the existing throttled discovery retry without sleeping.
    ctl._watchRetrySchedule.due = lambda: (str(manifest.parent),)
    ctl._retryUnresolvedPaths()
    ctl._flushWatcherReconcile()
    assert session.datasets[0].acquisition_state == 'ready'
    assert str(manifest.parent) not in ctl._watchUnresolvedPaths
    assert len(queue.queue.waiting) == 1
    ctl.moveAutoToBrowseDirectory()
    assert ctl._autoDirectory == raw / 'B'


def test_pending_arrival_queue_row_is_removable_not_reorderable(qtbot):
    from imswitch.improcess.view.ProcessingQueueFrame import ProcessingQueueFrame
    frame = ProcessingQueueFrame()
    qtbot.addWidget(frame)
    row = {'id': 'arrival:/session/scan.h5', 'label': 'scan.h5', 'path': '/session/scan.h5'}
    frame.setProcessingQueue({'pending_arrivals': (row,)})
    item = frame.queueList.topLevelItem(0)
    assert item.text(1) == 'AWAITING SOURCE'
    item.setSelected(True)
    assert frame.removeWaitingBtn.isEnabled()
    assert not frame.moveUpBtn.isEnabled() and not frame.moveDownBtn.isEnabled()
    frame.setProcessingQueue({'pending_arrivals': (row,)})
    assert frame.queueList.topLevelItem(0).isSelected()
    with qtbot.waitSignal(frame.sigRemoveWaitingRequested) as signal:
        frame.requestRemoveSelected()
    assert signal.args == [(row['id'],)]


def test_interrupted_published_scan_does_not_block_auto(tmp_path, monkeypatch):
    import h5py
    import numpy as np
    from imswitch.improcess.execution.readiness import inspect_physical_reference, PhysicalReference

    plugin = SimpleNamespace(id='monalisa', accepted_source_kinds=('image',), result_role='derived')
    raw, session, ctl, queue, notices, poll = _monitor_harness(tmp_path, plugin, monkeypatch)
    ctl.setAutoProcessingEnabled(True)
    path = raw / 'A' / 'interrupted.hdf5'
    with h5py.File(path, 'w') as f:
        group = f.create_group('CAM')
        data = group.create_dataset('data', data=np.ones((2, 4, 5), np.uint16))
        data.attrs.update({'recording:planned_frames': 5, 'recording:actual_frames': 2,
                           'recording:completion_outcome': 'stopped_early',
                           'recording:stop_reason': 'Interrupted', 'writing': False})
        group.create_dataset('frames_committed', data=[2])
        group.create_dataset('stream_complete', data=[1])
    poll()
    (dataset,) = session.datasets
    (job,) = queue.queue.waiting
    assert inspect_physical_reference(PhysicalReference(str(path), 'CAM', 0)) is not None
    assert queue._probe_auto_readiness(job, dataset).state == ReadinessState.INVALID
    assert not queue.hasAutoWorkAwaitingInput({dataset.id})
    queue._closing = False
    queue._offlineThread = None
    queue._clear_readiness = lambda _: None
    queue._emit_progress_changed = lambda: None
    queue._display_error_for_source_failure = QC._display_error_for_source_failure
    queue._finish_current = lambda error, **kw: queue.queue.fail_current(error)
    QC._process_next(queue)
    assert not queue.queue.waiting
    assert 'stopped early' in queue.queue.history[-1].error.lower()
    assert path.is_file() and session.dataset_by_id(dataset.id) is not None


def test_seeded_monitor_reports_only_post_baseline_changes(tmp_path, qtbot, monkeypatch):
    from imswitch.improcess.model.session_watch_snapshot import capture_session_watch_snapshot
    raw = tmp_path / 'raw'
    raw.mkdir()
    results = tmp_path / 'results'
    old = raw / 'old.h5'
    old.touch()
    changed = raw / 'growing.h5'
    changed.touch()
    removed = raw / 'removed.h5'
    removed.touch()
    baseline = capture_session_watch_snapshot(raw, results)
    late = raw / 'late.h5'
    late.touch()
    changed.write_bytes(b'changed')
    removed.unlink()
    new_folder = raw / 'new-folder'
    new_folder.mkdir()
    watcher = _watcher(raw, results)
    found, modified, deleted, folders = [], [], [], []
    watcher.sigEntryFound.connect(found.append)
    watcher.sigEntryChanged.connect(modified.append)
    watcher.sigEntryRemoved.connect(deleted.append)
    watcher.sigFoldersChanged.connect(folders.append)
    watcher.seed_session_baseline(baseline, catalog_folders={raw})
    assert watcher.observed_entries == {str(old), str(changed), str(removed)}
    with monkeypatch.context() as m:
        def forbidden():
            pytest.fail('Monitor startup performed a synchronous second scan')
        m.setattr(watcher, '_snapshot', forbidden)
        watcher.start(poll_immediately=False)
        assert watcher.running and not found and not modified and not deleted
        watcher.stop()
    assert watcher.poll_now()
    assert found == [str(late)]
    assert modified == [str(changed)]
    assert deleted == [str(removed)]
    assert folders == [{raw, new_folder}]
    assert watcher.poll_now()
    assert found == [str(late)]  # no second admission/event for the same entry
