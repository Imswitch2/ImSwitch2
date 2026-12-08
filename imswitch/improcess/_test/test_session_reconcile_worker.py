"""Detached discovery does not publish or mutate the live Session."""
from contextlib import contextmanager
from threading import Event, get_ident
from time import monotonic, sleep

import h5py
import numpy as np
import pytest

from imswitch.improcess.controller.session_reconcile_worker import (
    ReconciliationCancelled, SessionReconcileTask,
)
from imswitch.improcess.model import processing_session as model
from imswitch.improcess.model.hdf5_access import raw_hdf5_open_handle_count
from imswitch.improcess.model.processing_session import ProcessingSession


def _image(path):
    with h5py.File(path, "w") as f:
        f.create_dataset("Camera", data=np.zeros((2, 4, 5), np.uint16)).attrs["axes"] = ["Z", "Y", "X"]
    return path


def _wait(task):
    deadline = monotonic() + 10
    while not task.done() and monotonic() < deadline:
        sleep(0.01)
    assert task.done()


def test_detached_refresh_reuses_curation_and_commits_only_on_adoption(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    _image(raw / "first.h5")
    active = ProcessingSession(raw, tmp_path / "results")
    active.refresh()
    dataset_id = active.datasets[0].id
    active.set_favorite([dataset_id], True)
    active.set_auto_process_ignored([dataset_id], True)
    original_manifest = active.manifest_path.read_bytes()
    original_revision = active.catalog_revision
    _image(raw / "second.h5")

    threads = []
    original_open = model.open_source_container

    @contextmanager
    def opened(path):
        threads.append(get_ident())
        with original_open(path) as container:
            yield container

    monkeypatch.setattr(model, "open_source_container", opened)
    task = SessionReconcileTask(raw, active.results_root)
    task.start()
    _wait(task)
    candidate = task.result()
    assert threads and all(tid != get_ident() for tid in threads)
    assert task.progress == ("Finalizing catalog", 1, 1)
    assert len(active.datasets) == 1 and len(candidate.datasets) == 2
    assert active.catalog_revision == original_revision
    assert active.manifest_path.read_bytes() == original_manifest
    assert candidate.dataset_by_id(dataset_id).favorite
    assert candidate.dataset_by_id(dataset_id).auto_process_ignored
    assert all(raw_hdf5_open_handle_count(path) == 0 for path in raw.iterdir())

    active.adopt_reconciled(candidate)
    assert len(active.datasets) == 2 and active.catalog_revision > original_revision
    assert active.dataset_by_id(dataset_id).favorite
    assert active.manifest_path.read_bytes() != original_manifest
    assert active.reconcile_since_refresh() is False


def test_failed_manifest_commit_leaves_live_catalog_unchanged(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    _image(raw / "first.h5")
    active = ProcessingSession(raw, tmp_path / "results")
    active.refresh()
    old_datasets = active.datasets
    old_manifest = active.manifest_path.read_bytes()
    _image(raw / "second.h5")
    candidate = ProcessingSession(raw, active.results_root)
    candidate.reconcile_all(save_manifest=False)

    def fail():
        raise OSError("disk full")

    monkeypatch.setattr(candidate, "save_manifest", fail)
    with pytest.raises(OSError, match="disk full"):
        active.adopt_reconciled(candidate)
    assert active.datasets is old_datasets
    assert active.manifest_path.read_bytes() == old_manifest


def test_cancel_between_source_inspections_closes_handle_and_never_publishes(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    first = _image(raw / "first.h5")
    second = _image(raw / "second.h5")
    results = tmp_path / "results"
    entered, release = Event(), Event()
    opened = []
    original_open = model.open_source_container

    @contextmanager
    def held(path):
        opened.append(path)
        with original_open(path) as container:
            entered.set()
            assert release.wait(10)
            yield container

    monkeypatch.setattr(model, "open_source_container", held)
    task = SessionReconcileTask(raw, results)
    task.start()
    try:
        assert entered.wait(10)
        assert task.progress == ("Inspecting recordings", 0, 2)
        task.cancel()
        assert not task.done()
    finally:
        release.set()
        _wait(task)
    with pytest.raises(ReconciliationCancelled):
        task.result()
    assert opened == [first]
    assert raw_hdf5_open_handle_count(first) == raw_hdf5_open_handle_count(second) == 0
    assert not results.exists()


def test_missing_raw_root_returns_failure_without_creating_results(tmp_path):
    results = tmp_path / "results"
    task = SessionReconcileTask(tmp_path / "missing", results)
    task.start()
    _wait(task)
    with pytest.raises(FileNotFoundError, match="Raw-data folder does not exist"):
        task.result()
    assert not results.exists()


def test_revision_detects_curation_after_detached_discovery(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    _image(raw / "first.h5")
    active = ProcessingSession(raw, tmp_path / "results")
    active.refresh()
    revision = active.catalog_revision
    candidate = ProcessingSession(raw, active.results_root)
    candidate.reconcile_all(save_manifest=False)
    dataset_id = active.datasets[0].id
    active.set_favorite([dataset_id], True)
    assert active.catalog_revision != revision
    assert not candidate.dataset_by_id(dataset_id).favorite


def test_monitor_catchup_reuses_unchanged_metadata_and_preserves_early_baseline(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    raw.mkdir()
    first = _image(raw / 'first.h5')
    active = ProcessingSession(raw, tmp_path / 'results')
    active.refresh()
    old = active.datasets[0]
    active.set_favorite([old.id], True)
    manifest = active.manifest_path.read_bytes()
    historical = _image(raw / 'historical.h5')
    late = raw / 'during-catchup.h5'
    entered, release = Event(), Event()
    original = ProcessingSession.reconcile_since_refresh
    opened = []
    real_open = model.open_source_container

    @contextmanager
    def counted(path):
        opened.append((path, get_ident()))
        with real_open(path) as container:
            yield container

    def held(self, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(self, **kwargs)

    monkeypatch.setattr(ProcessingSession, 'reconcile_since_refresh', held)
    monkeypatch.setattr(model, 'open_source_container', counted)
    task = SessionReconcileTask(raw, active.results_root, monitor_candidate=active.detached_copy())
    task.start()
    try:
        assert entered.wait(10)
        assert set(task.monitor_baseline.entries) == {str(first), str(historical)}
        _image(late)
        assert not task.done()
        assert active.datasets == [old]
    finally:
        release.set()
        _wait(task)
    candidate = task.result()
    assert task.monitor_changed and len(candidate.datasets) == 3
    assert {path for path, _ in opened} == {historical, late}
    assert all(tid != get_ident() for _, tid in opened)
    assert str(late) not in task.monitor_baseline.entries
    assert late in task.monitor_index[0]
    assert active.manifest_path.read_bytes() == manifest
    assert candidate.dataset_by_id(old.id).favorite
    assert all(raw_hdf5_open_handle_count(path) == 0 for path in raw.iterdir())
    active.adopt_reconciled(candidate)
    assert len(active.datasets) == 3


def test_monitor_cancel_during_baseline_discards_detached_work(tmp_path, monkeypatch):
    from imswitch.improcess.controller import session_reconcile_worker as worker
    raw = tmp_path / 'raw'
    raw.mkdir()
    active = ProcessingSession(raw, tmp_path / 'results')
    active.refresh()
    manifest = active.manifest_path.read_bytes()
    entered, release = Event(), Event()
    original = worker.capture_session_watch_snapshot

    def held(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(worker, 'capture_session_watch_snapshot', held)
    task = SessionReconcileTask(raw, active.results_root, monitor_candidate=active.detached_copy())
    task.start()
    try:
        assert entered.wait(10)
        task.cancel()
        assert not task.done()
    finally:
        release.set()
        _wait(task)
    with pytest.raises(ReconciliationCancelled):
        task.result()
    assert active.manifest_path.read_bytes() == manifest
    assert not active.datasets
