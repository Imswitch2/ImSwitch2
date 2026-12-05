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
    assert relative_display(tmp_path, tmp_path / "A/nested") == "A/nested"
    assert relative_display(tmp_path, tmp_path) == "Root"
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
                 "_selected_dataset_ids", "_current_selected_dataset", "_auto_target_allowed")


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
    for directory in (root / "A" / "nested", root / "B", root / "empty"):
        directory.mkdir(parents=True, exist_ok=True)
    notices, calls = [], []
    queue = SimpleNamespace(autoPolicy=SimpleNamespace(enabled=False),
                            captureAutoRecipe=lambda: {"reconstructor_id": "monalisa"},
                            hasAutoWorkAwaitingInput=lambda _ids: False)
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


def test_auto_is_explicit_and_exact_folder_scoped(tmp_path):
    fake, queue, notices, calls = _auto_controller(tmp_path)
    fake._browseDirectory = tmp_path / "A"
    fake.setAutoProcessingEnabled(True)
    assert calls == [("drain", False), ("auto", True)]
    assert fake._autoDirectory == tmp_path / "A"
    assert fake._capture_scoped_auto_recipe(queue, str(tmp_path / "new.h5")) is None
    assert fake._capture_scoped_auto_recipe(queue, str(tmp_path / "A/nested/new.h5")) is None
    assert fake._capture_scoped_auto_recipe(queue, str(tmp_path / "A/new.h5"))["auto_directory"] == str(tmp_path / "A")
    tiling = tmp_path / "A/tiling_123456"
    tiling.mkdir()
    assert fake._capture_scoped_auto_recipe(queue, str(tiling))["auto_directory"] == str(tmp_path / "A")
    assert fake._capture_scoped_auto_recipe(queue, str(tmp_path / "A/nested")) is None
    fake._browseDirectory = tmp_path / "B"
    fake.moveAutoToBrowseDirectory()
    assert fake._autoDirectory == tmp_path / "B" and queue.autoPolicy.enabled
    fake.setAutoProcessingEnabled(False)
    assert fake._autoDirectory is None and not queue.autoPolicy.enabled


def test_switch_contract_keeps_live_and_blocks_pending_admitted_work(tmp_path):
    fake, queue, notices, calls = _auto_controller(tmp_path)
    fake.setAutoProcessingEnabled(True)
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
    # At root, keep only the remote Auto target and its controls visible.
    frame.setAutoDirectory(child)
    assert not frame.navigationRow.isHidden()
    assert frame.upFolderBtn.isHidden() and frame.browsePathLabel.isHidden()
    assert not frame.autoFolderJumpBtn.isHidden()
    assert not frame.autoHereBtn.isHidden()
    frame.setSessionActive(False)
    assert frame.navigationRow.isHidden()


def test_compact_auto_destination_controls(qtbot, tmp_path):
    from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame
    frame = ProcessingSessionFrame()
    qtbot.addWidget(frame)
    child = tmp_path / "Cell_1"
    deep = tmp_path / "Cell_2" / ("long_folder_" * 12)
    frame.setSessionActive(True, "Experiment")
    frame.setFolderNavigation(tmp_path, child, [])
    frame.setAutoDirectory(tmp_path)
    assert frame.browsePathLabel.fullText() == "Cell_1"
    assert frame.autoFolderLabel.text() == "Auto: Root"
    assert frame.autoFolderJumpBtn.text() == ""
    assert frame.autoFolderJumpBtn.autoRaise()
    assert frame.autoFolderJumpBtn.iconSize().width() == 16
    assert not frame.autoFolderJumpBtn.icon().isNull()
    assert not frame.autoFolderSeparator.isHidden()
    assert frame.autoFolderJumpBtn.toolTip() == f"Go to Auto folder: {tmp_path}"
    assert frame.autoHereBtn.toolTip() == "Redirect automatic reconstruction to the current folder"
    # The green style is scoped to the label, not to the tooltip or button.
    assert frame.autoFolderLabel.styleSheet().startswith("QLabel#sessionAutoFolderStatus {")
    assert frame.autoFolderJumpBtn.objectName() == "sessionAutoFolderJump"
    jump_style = frame.autoFolderJumpBtn.styleSheet()
    assert jump_style.startswith("QToolButton#sessionAutoFolderJump {")
    assert "background: transparent" in jump_style
    assert "border: 1px solid transparent" in jump_style
    frame.setAutoDirectory(child)
    assert frame.autoFolderLabel.text() == "● Auto here"
    from qtpy import QtWidgets
    assert type(frame.autoFolderLabel) is QtWidgets.QLabel
    assert frame.autoFolderLabel.sizePolicy().horizontalPolicy() == QtWidgets.QSizePolicy.Fixed
    frame.autoFolderLabel.resize(1, frame.autoFolderLabel.sizeHint().height())
    assert frame.autoFolderLabel.text() == "● Auto here"
    assert frame.autoFolderJumpBtn.isHidden() and frame.autoHereBtn.isHidden()
    frame.setAutoDirectory(deep, can_move=False, reason="Waiting for acquisition")
    assert frame.autoFolderLabel.text() == f"Auto: {deep.relative_to(tmp_path).as_posix()}"
    assert str(deep) in frame.autoFolderJumpBtn.toolTip()
    frame.autoFolderLabel.resize(1, frame.autoFolderLabel.sizeHint().height())
    assert frame.autoFolderLabel.text() == f"Auto: {deep.relative_to(tmp_path).as_posix()}"
    assert frame.autoHereBtn.toolTip() == "Waiting for acquisition"
    assert not frame.autoHereBtn.isEnabled()
    # Short paths should use their natural width with unused space on the right.
    frame.setAutoDirectory(tmp_path)
    frame.resize(800, 500)
    frame.show()
    qtbot.waitUntil(lambda: frame.autoHereBtn.geometry().width() > 0)
    assert frame.autoHereBtn.geometry().right() < frame.navigationRow.width() - 10
    # The real layout must reserve the full status width, even in a narrow dock.
    for target, expected in ((child, "● Auto here"), (tmp_path, "Auto: Root"),
                             (tmp_path / "Cell_2" / "Longer_condition",
                              "Auto: Cell_2/Longer_condition")):
        frame.setAutoDirectory(target)
        frame.resize(240, 500)
        qtbot.waitUntil(lambda: frame.autoFolderLabel.width() >=
                        frame.autoFolderLabel.sizeHint().width())
        assert frame.autoFolderLabel.text() == expected
    frame.setFolderNavigation(tmp_path, tmp_path, [child])
    frame.setAutoDirectory(child)
    assert frame.autoFolderSeparator.isHidden()
    assert not frame.autoFolderJumpBtn.isHidden()
    assert frame.autoFolderLabel.text() == "Auto: Cell_1"


def test_browse_path_uses_available_width_without_spreading_auto_controls(qtbot, tmp_path):
    from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame
    frame = ProcessingSessionFrame()
    qtbot.addWidget(frame)
    child = tmp_path / ("long_folder_" * 25)
    frame.setSessionActive(True, "Experiment")
    frame.setFolderNavigation(tmp_path, child, [])
    frame.setAutoDirectory(tmp_path)
    frame.resize(450, 500)
    frame.show()
    label = frame.browsePathLabel
    qtbot.waitUntil(lambda: label.width() > 0 and frame.autoHereBtn.isVisible())
    assert label.text() != label.fullText()
    first_width = label.width()
    first_row_width = frame.navigationRow.width()
    frame.resize(frame.width() + 160, 500)
    qtbot.waitUntil(lambda: label.width() > first_width)
    gained = frame.navigationRow.width() - first_row_width
    # With a still-elided path, added row space must go to the path, not
    # the spacer or the Auto controls.
    assert gained > 0
    assert label.width() - first_width >= gained - 2
    assert frame.autoFolderLabel.text() == "Auto: Root"
    frame.resize(frame.width() + label.sizeHint().width(), 500)
    qtbot.waitUntil(lambda: label.text() == label.fullText())
    assert label.width() == label.maximumWidth()
    assert label.toolTip() == str(child)
    # Shrinking and changing paths must recompute the displayed text.
    frame.resize(450, 500)
    qtbot.waitUntil(lambda: label.text() != label.fullText())
    frame.setFolderNavigation(tmp_path, tmp_path / "Cell_1", [])
    frame.resize(800, 500)
    qtbot.waitUntil(lambda: label.text() == "Cell_1")
    assert frame.autoHereBtn.geometry().right() < frame.navigationRow.width() - 10
    # Auto visibility changes also free or reserve path space.
    frame.setFolderNavigation(tmp_path, child, [])
    frame.resize(450, 500)
    qtbot.waitUntil(lambda: label.text() != label.fullText())
    old_width = label.width()
    frame.setAutoDirectory(None)
    qtbot.waitUntil(lambda: label.width() > old_width)
