"""P2: one global catalog; navigation is not selection or Auto admission."""
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest

from imswitch.improcess.model.session_navigation import (
    dataset_directory, direct_children, matches_auto_directory,
    nearest_directory, relative_display, session_directories,
)
from imswitch.improcess.model.processing_session import SessionDataset


def _dataset(root, name, path, *, kind="scan", **kwargs):
    return SessionDataset(name, Path(path).stem, kind, str(root / path), "CAM", **kwargs)


def _catalog(root):
    folders = {root, root / "A", root / "A" / "nested", root / "B", root / "empty"}
    datasets = [
        _dataset(root, "root", "scan.h5"),
        _dataset(root, "a", "A/scan.h5"),
        _dataset(root, "b", "B/scan.h5"),
        _dataset(root, "lapse", "A/nested/scan0_CAM.zarr", kind="time-lapse"),
        _dataset(root, "tiling", "A/tiling_123456/tiles.json", kind="tiling"),
        _dataset(root, "series", "B/timelapse_20261205_123456/timelapse.json", kind="tiling-timelapse"),
        _dataset(root, "deleted", "gone/inner/scan.h5", raw_deleted=True),
    ]
    return SimpleNamespace(raw_root=root, datasets=datasets, organizational_folders=folders,
                           dataset_by_id=lambda did: next((ds for ds in datasets if ds.id == did), None))


def test_directory_projection_does_not_expose_acquisition_members(tmp_path):
    session = _catalog(tmp_path)
    folders = session_directories(session)
    assert direct_children(tmp_path, folders) == [tmp_path / name for name in ("A", "B", "empty", "gone")]
    assert direct_children(tmp_path / "A", folders) == [tmp_path / "A" / "nested"]
    assert direct_children(tmp_path / "empty", folders) == []
    assert tmp_path / "A/tiling_123456" not in folders
    assert tmp_path / "B/timelapse_20261205_123456" not in folders
    assert tmp_path / "A/nested/scan0_CAM.zarr" not in folders
    assert dataset_directory(session, session.dataset_by_id("tiling")) == tmp_path / "A"
    assert dataset_directory(session, session.dataset_by_id("series")) == tmp_path / "B"
    assert dataset_directory(session, session.dataset_by_id("deleted")) == tmp_path / "gone/inner"
    assert nearest_directory(tmp_path, tmp_path / "A/nested/missing", folders) == tmp_path / "A/nested"
    assert nearest_directory(tmp_path, tmp_path.parent, folders) == tmp_path
    assert relative_display(tmp_path, tmp_path / "A/nested") == "/ A/nested"
    assert relative_display(tmp_path, tmp_path) == "/"
    assert matches_auto_directory(session, session.dataset_by_id("tiling"), tmp_path / "A")
    assert not matches_auto_directory(session, session.dataset_by_id("lapse"), tmp_path / "A")
    assert not matches_auto_directory(session, session.dataset_by_id("a"), tmp_path)
    assert not matches_auto_directory(session, session.dataset_by_id("root"), None)


def _controller_class():
    pytest.importorskip("qtpy")
    from imswitch.improcess.controller.ProcessingSessionController import ProcessingSessionController
    return ProcessingSessionController


def _bind(fake, cls, *names):
    for name in names:
        setattr(fake, name, MethodType(getattr(cls, name), fake))
    return fake


def _entry(ds, **_kwargs):
    return {"id": ds.id, "label": ds.label, "search": ds.label, "state": "raw",
            "dimension": "XY", "info": "2D", "status": "No result", "timestamp": 1}


def _projection_controller(root, widget):
    cls = _controller_class()
    session = _catalog(root)
    fake = SimpleNamespace(_session=session, _browseDirectory=root, _autoDirectory=root,
                           _selectedDatasetId=None, _selectedReconKey=None,
                           _widget=widget, _queue_states=lambda: {}, _dataset_entry=_entry,
                           _stagedHdf5Paths=set(), _renderSelected=lambda: None)
    return _bind(fake, cls, "_render", "browseDirectory", "_sync_folder_controls", "_renderDataset",
                 "_selected_dataset_ids", "_current_selected_dataset")


def test_controller_projects_only_immediate_acquisitions(tmp_path):
    stages = tmp_path / "A/rec.hdf5.partial"
    stages.parent.mkdir()
    stages.touch()
    views, folders, updated = [], [], []
    widget = SimpleNamespace(setDatasets=views.append,
        setFolderNavigation=lambda root, path, children: folders.append((path, children)),
        updateDataset=updated.append, selectedDatasetIds=lambda: [], currentDatasetId=lambda: None)
    fake = _projection_controller(tmp_path, widget)
    fake._stagedHdf5Paths.add(str(stages))
    fake._render()
    assert [row["id"] for row in views[-1]] == ["root"]
    assert fake.browseDirectory(tmp_path / "A")
    assert [row["id"] for row in views[-1]] == ["a", "tiling", None]
    assert views[-1][-1]["timestamp"] == stages.stat().st_mtime
    assert folders[-1][1] == [tmp_path / "A/nested"]
    fake._renderDataset("b")
    assert updated == []
    fake._renderDataset("a")
    assert [item["id"] for item in updated] == ["a"]
    assert fake._autoDirectory == tmp_path
    assert not fake.browseDirectory(tmp_path / "A/tiling_123456")
    assert not fake.browseDirectory(tmp_path.parent)
    assert fake.browseDirectory(tmp_path / "empty")
    assert views[-1] == []
    # Clearing a visible selection must not fall back to a hidden old ID.
    fake._selectedDatasetId = "a"
    assert fake._selected_dataset_ids() == []
    assert fake._current_selected_dataset() is None


def _auto_controller(root):
    cls = _controller_class()
    notices, calls = [], []
    queue = SimpleNamespace(autoPolicy=SimpleNamespace(enabled=False),
                            captureAutoRecipe=lambda: {"reconstructor_id": "monalisa"})
    queue.setAutoEnabled = lambda v: (calls.append(("auto", v)), setattr(queue.autoPolicy, "enabled", v))
    queue.setProcessWhileAcquiring = lambda v: calls.append(("live", v))
    fake = SimpleNamespace(_session=_catalog(root), _sessionMode="follow", _browseDirectory=root,
        _autoDirectory=None, _queue_controller=lambda: queue,
        _widget=SimpleNamespace(setStatus=notices.append), _sync_folder_controls=lambda: None,
        _sync_auto_availability=lambda: None, _watchAutoArrivals={},
        _main=SimpleNamespace(_activeReconstructor=SimpleNamespace(result_role="derived")),
        _directoryWatcher=SimpleNamespace(poll_now=lambda: calls.append(("drain", queue.autoPolicy.enabled)) or True))
    _bind(fake, cls, "_auto_target_allowed", "_auto_switch_has_pending_input", "moveAutoToBrowseDirectory",
          "setAutoProcessingEnabled", "_capture_scoped_auto_recipe")
    return fake, queue, notices, calls


def test_auto_is_explicit_root_only_until_recursive_monitor(tmp_path):
    fake, queue, notices, calls = _auto_controller(tmp_path)
    fake._browseDirectory = tmp_path / "A"
    fake.setAutoProcessingEnabled(True)
    assert not queue.autoPolicy.enabled and fake._autoDirectory is None
    assert "Session root" in notices[-1]
    calls.clear()
    fake._browseDirectory = tmp_path
    fake.setAutoProcessingEnabled(True)
    assert calls == [("drain", False), ("auto", True)]
    assert fake._autoDirectory == tmp_path
    fake._browseDirectory = tmp_path / "B"
    fake.moveAutoToBrowseDirectory()
    assert fake._autoDirectory == tmp_path and queue.autoPolicy.enabled
    assert fake._capture_scoped_auto_recipe(queue, str(tmp_path / "B/new.h5")) is None
    (tmp_path / "tiling_123456").mkdir()
    assert fake._capture_scoped_auto_recipe(queue, str(tmp_path / "tiling_123456")) is None
    assert fake._capture_scoped_auto_recipe(queue, str(tmp_path / "new.h5"))["auto_directory"] == str(tmp_path)
    fake.setAutoProcessingEnabled(False)
    assert fake._autoDirectory is None and not queue.autoPolicy.enabled


def test_switch_contract_keeps_live_and_blocks_pending_admitted_work(tmp_path):
    fake, queue, notices, calls = _auto_controller(tmp_path)
    fake.setAutoProcessingEnabled(True)
    # Exercise the switch contract with a permitted nested target; P3 will
    # enable that target after recursive watcher support is in place.
    fake._auto_target_allowed = lambda _path: True
    fake._browseDirectory = tmp_path / "A"
    fake._watchAutoArrivals[str(tmp_path / "pending.h5")] = {}
    fake.moveAutoToBrowseDirectory()
    assert fake._autoDirectory == tmp_path
    assert "incoming data" in notices[-1]
    fake._watchAutoArrivals.clear()
    queue.hasAutoWorkAwaitingInput = lambda ids: False
    calls.clear()
    fake.moveAutoToBrowseDirectory()
    assert fake._autoDirectory == tmp_path / "A"
    assert calls == [("drain", True)]  # no Auto/Live toggle, no job cancellation


def test_queue_guard_uses_readiness_not_job_status_text():
    pytest.importorskip("qtpy")
    from imswitch.improcess.controller.ProcessingQueueController import ProcessingQueueController
    from imswitch.improcess.execution.readiness import Readiness, ReadinessState
    from imswitch.improcess.model.processing_queue import ProcessingJob, ProcessingOrigin, ProcessingQueue
    queue = ProcessingQueue()
    job = ProcessingJob("a", "A", "monalisa", {}, origin=ProcessingOrigin.AUTO)
    queue.enqueue(job)
    fake = SimpleNamespace(queue=queue, _incrementalRunner=None, _autoTimepointStates={}, _readinessCached={})
    guard = lambda ids: ProcessingQueueController.hasAutoWorkAwaitingInput(fake, ids)
    assert guard({"a"}) and not guard({"other"})
    fake._readinessCached[job.id] = Readiness(ReadinessState.READY)
    assert not guard({"a"})
    queue.take_ready(0)
    assert not guard({"a"})
    fake._incrementalRunner = object()
    assert guard({"a"})


def test_widget_folder_navigation_and_filters(qtbot, tmp_path):
    from qtpy import QtCore
    from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame
    frame = ProcessingSessionFrame()
    qtbot.addWidget(frame)
    frame.setSessionActive(True, "Experiment")
    frame.setFolderNavigation(tmp_path, tmp_path, [tmp_path / "A", tmp_path / "B"])
    root_entry = _entry(_dataset(tmp_path, "root", "scan.h5"))
    frame.setDatasets([root_entry])
    assert frame.selectedDatasetIds() == []
    assert not frame.upFolderBtn.isEnabled()
    frame.datasetSearchEdit.setText("does not match")
    assert frame.datasetList.topLevelItemCount() == 2
    folder = frame.datasetList.topLevelItem(0)
    assert folder.text(1) == "A"
    assert not folder.flags() & QtCore.Qt.ItemIsSelectable
    opened = []
    loaded = []
    frame.sigBrowseDirectoryRequested.connect(opened.append)
    frame.sigLoadRawRequested.connect(lambda: loaded.append(True))
    frame._dataset_double_clicked(folder, 1)
    assert opened == [str(tmp_path / "A")] and not loaded
    frame.datasetSearchEdit.clear()
    assert frame.selectDataset("root")
    assert frame.selectedDatasetIds() == ["root"]
    frame.setFolderNavigation(tmp_path, tmp_path / "A", [])
    frame.setDatasets([_entry(_dataset(tmp_path, "a", "A/scan.h5"))])
    assert frame.selectedDatasetIds() == [] and frame.currentDatasetId() is None
    assert frame.selectedActionAvailability() == (False, False)
    assert frame.upFolderBtn.isEnabled()
    frame.setAutoDirectory(tmp_path, can_move=False)
    assert not frame.autoFolderJumpBtn.isHidden()
    assert not frame.autoHereBtn.isEnabled()
    frame.autoFolderJumpBtn.click()
    assert opened[-1] == str(tmp_path)
    frame.setAutoDirectory(None)
    assert frame.autoFolderLabel.isHidden() and frame.autoHereBtn.isHidden()


def test_follow_cross_folder_respects_filters_and_does_not_move_auto(qtbot, tmp_path):
    from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame
    frame = ProcessingSessionFrame()
    qtbot.addWidget(frame)
    frame.setSessionActive(True, "Experiment")
    fake = _projection_controller(tmp_path, frame)
    cls = _controller_class()
    result = object()
    fake._followActiveReconstruction = True
    fake._syncingFromActiveReconstruction = False
    fake._session.dataset_for_result = lambda r: fake._session.dataset_by_id("b") if r is result else None
    fake._reconstruction_entries = lambda ds: [{"loaded": result, "key": "result-b"}]
    fake._render()
    cls._currentResultChanged(fake, result)
    assert fake._browseDirectory == tmp_path / "B" and fake._autoDirectory == tmp_path
    assert fake._selectedDatasetId == "b" and fake._selectedReconKey == "result-b"
    assert frame.selectedDatasetIds() == ["b"]
    fake.browseDirectory(tmp_path / "A")
    frame.datasetSearchEdit.setText("never matches")
    cls._currentResultChanged(fake, result)
    assert fake._browseDirectory == tmp_path / "B"
    assert fake._selectedDatasetId is None and fake._selectedReconKey is None
    assert frame.selectedDatasetIds() == []
    assert frame.datasetSearchEdit.text() == "never matches"
    assert fake._autoDirectory == tmp_path
    fake._followActiveReconstruction = False
    fake.browseDirectory(tmp_path / "A")
    cls._currentResultChanged(fake, result)
    assert fake._browseDirectory == tmp_path / "A"


def test_navigation_row_only_when_needed(qtbot, tmp_path):
    from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame
    frame = ProcessingSessionFrame()
    qtbot.addWidget(frame)
    child = tmp_path / "A"
    frame.setSessionActive(True, "Experiment")
    assert frame.navigationRow.isHidden()
    frame.setFolderNavigation(tmp_path, tmp_path, [])
    assert frame.navigationRow.isHidden()
    frame.setFolderNavigation(tmp_path, tmp_path, [child])
    assert frame.navigationRow.isHidden()
    frame.setAutoDirectory(tmp_path)
    assert frame.navigationRow.isHidden()
    frame.setFolderNavigation(tmp_path, child, [])
    assert not frame.navigationRow.isHidden()
    assert not frame.upFolderBtn.isHidden()
    assert not frame.browsePathLabel.isHidden()
    frame.setAutoDirectory(None)
    assert not frame.navigationRow.isHidden()
    frame.setFolderNavigation(tmp_path, tmp_path, [child])
    assert frame.navigationRow.isHidden()
    # P3 will permit Auto in nested folders. At root, keep only the
    # remote Auto target and its controls visible in that case.
    frame.setAutoDirectory(child)
    assert not frame.navigationRow.isHidden()
    assert frame.upFolderBtn.isHidden() and frame.browsePathLabel.isHidden()
    assert not frame.autoFolderJumpBtn.isHidden()
    assert not frame.autoHereBtn.isHidden()
    frame.setSessionActive(False)
    assert frame.navigationRow.isHidden()
