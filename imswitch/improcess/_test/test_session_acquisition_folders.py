"""P1: logical folder boundaries, manual mosaics and transitional safety."""
from pathlib import Path
import json
import os
from types import SimpleNamespace

import h5py
import numpy as np
import pytest
import tifffile

from imswitch.improcess.model.DataObj import DataObj
from imswitch.improcess.model.acquisition_folders import auto_source_supported, walk_sources
from imswitch.improcess.model.processing_session import ProcessingSession, SavedReconstruction
from imswitch.improcess.model.tiling_source import open_tiling_source


def _image(path, **attrs):
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(path, 'w') as f:
        d = f.create_dataset('CAM', data=np.ones((4, 5), np.uint16))
        d.attrs['axes'] = ['Y', 'X']
        d.attrs.update(attrs)
    return path


def _run(folder, count=2, *, completed=True, pixels=False):
    folder.mkdir(parents=True, exist_ok=True)
    tiles = []
    for i in range(count):
        path = folder / f'tile_{i:03}.ome.tiff'
        if pixels:
            tifffile.imwrite(path, np.full((8, 8), 10 + i, np.uint16))
        else:
            path.touch()
        tiles.append({'filename': path.name, 'grid': [0, i], 'stage_um': [i * 2, 0],
                      'pixel_xy': [i * 8, 0], 'correction_px': [0, 0]})
    manifest = folder / 'tiles.json'
    data = {'format': 'imswitch-tiling/1', 'pixel_size_um': {'y': .25, 'x': .25},
            'tile_step_um': 2, 'tile_shape_px': {'height': 8, 'width': 8, 'depth': 1},
            'z_step_um': 0, 'tiles': tiles}
    if completed is not None:
        data['completed'] = completed
    manifest.write_text(json.dumps(data), encoding='utf-8')
    return manifest


def test_441_tiles_are_one_metadata_only_entry(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    manifest = _run(raw / 'Cell1' / 'renamed acquisition', 441)
    for name in ['TileConfiguration.txt', 'mosaic.tiff', 'tilt_validation.png', 'tilt_compensation.csv']:
        (manifest.parent / name).touch()
    # No image reader (including metadata header inspection) should touch tiles.
    def forbidden(*args, **kwargs):
        pytest.fail('A tile payload was opened during Session discovery')
    monkeypatch.setattr(DataObj, 'getDatasetNames', forbidden)
    from imswitch.improcess.model import processing_session as module
    monkeypatch.setattr(module, '_open_raw_source', forbidden)
    monkeypatch.setattr(tifffile, 'imread', forbidden)
    session = ProcessingSession(raw, raw / 'results')
    session.refresh()
    assert len(session.datasets) == 1
    ds = session.datasets[0]
    assert ds.kind == 'tiling' and ds.tile_count == 441
    assert ds.acquisition_state == 'ready' and ds.manual_available
    assert ds.folder_path == raw / 'Cell1'
    assert ds.acquisition_root == manifest.parent
    assert [Path(ref.path) for ref in ds.source_refs] == [manifest]
    assert manifest.parent not in session.organizational_folders
    assert not ds.matches_source(str(manifest.parent / 'tile_000.ome.tiff'))
    assert ds.matches_source(str(manifest), 'tiling-manifest')


def test_pending_invalid_ready_preserves_identity_and_curation(tmp_path):
    raw = tmp_path / 'raw'
    folder = raw / 'tiling_20261204_153000'
    folder.mkdir(parents=True)
    (folder / 'tile_000.ome.tiff').touch()
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    initial = session.datasets[0]
    assert initial.acquisition_state == 'pending' and not initial.manual_available
    session.set_favorite([initial.id], True)
    session.set_auto_process_ignored([initial.id], True)
    manifest = folder / 'tiles.json'
    manifest.write_text('{')
    assert session.reconcile_path(folder, reconcile_saved_results=False)
    assert session.datasets[0].acquisition_state == 'pending'
    _run(folder)
    assert session.reconcile_path(manifest, reconcile_saved_results=False)
    ds = session.datasets[0]
    assert ds.id == initial.id and ds.source_key == initial.source_key
    assert ds.favorite and ds.auto_process_ignored and ds.manual_available
    assert ds.acquisition_state == 'ready'
    ds.saved_reconstructions.append(SavedReconstruction('saved.tif', 'mosaic'))
    assert session.reconcile_path(folder, reconcile_saved_results=False)
    assert session.datasets[0].saved_reconstructions[0].name == 'mosaic'


@pytest.mark.parametrize('completed,missing,expected', [(False, False, 'incomplete'),
    (None, False, 'unverified'), (None, True, 'incomplete'),
    (False, True, 'incomplete'), (True, True, 'pending')])
def test_manifest_readiness_is_not_just_readability(tmp_path, completed, missing, expected):
    raw = tmp_path / 'raw'
    manifest = _run(raw / 'renamed', completed=completed)
    if missing:
        (manifest.parent / 'tile_001.ome.tiff').unlink()
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    ds = session.datasets[0]
    assert ds.acquisition_state == expected and ds.manual_available
    from imswitch.improcess.execution.readiness import probe_tiling, ReadinessState
    assert probe_tiling(ds).state == (ReadinessState.ACQUIRING if expected == "pending"
                                     else ReadinessState.INVALID)


def test_renamed_run_missing_manifest_after_reopen_remains_atomic(tmp_path):
    raw = tmp_path / 'raw'
    manifest = _run(raw / 'renamed')
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    ds = session.datasets[0]
    session.set_favorite([ds.id], True)
    manifest.unlink()
    reopened = ProcessingSession(raw, session.results_root)
    reopened.refresh()
    assert len(reopened.datasets) == 1
    assert reopened.datasets[0].id == ds.id
    assert reopened.datasets[0].favorite and not reopened.datasets[0].manual_available


def test_nested_folders_and_tiled_series_boundaries(tmp_path):
    raw = tmp_path / 'raw'
    org = raw / 'Tiling experiments' / 'Cell1'
    empty = org / 'empty'
    empty.mkdir(parents=True)
    normal = _image(raw / 'root.h5')
    nested = _image(org / 'recording.h5')
    for t in range(2):
        _image(org / f'lapse_time{t}_CAM.h5', **{
            'recording:num_timepoints': 2, 'recording:lapse_index': t,
            'recording:single_lapse_file': False, 'recording:detector_name': 'CAM'})
    series = org / 'renamed series'
    _run(series / 't00')
    _run(series / 't01')
    (series / 'timelapse.json').write_text(json.dumps({'kind': 'tiling', 'timepoints': 2}))
    store = org / 'recording.zarr'
    _image(store / 'internal.h5')
    results = raw / 'results'
    _image(results / 'nested' / 'result.h5')
    session = ProcessingSession(raw, results)
    # Check Zarr boundary without opening a dummy store.
    folders = set()
    paths = list(walk_sources(raw, raw, results, folders))
    assert store in paths and store / 'internal.h5' not in paths
    assert empty in folders and series not in folders
    session.refresh()
    assert sorted(ds.kind for ds in session.datasets) == ['scan', 'scan', 'tiling-timelapse', 'time-lapse']
    tiled = next(ds for ds in session.datasets if ds.kind == 'tiling-timelapse')
    assert tiled.planned_timepoints == 2 and not tiled.manual_available
    assert tiled.primary_path == str(series / 'timelapse.json')
    assert session.reconcile_path(series / 't00' / 'tiles.json', reconcile_saved_results=False)
    assert sum(ds.kind == 'tiling-timelapse' for ds in session.datasets) == 1
    assert not any(ds.kind == 'tiling' for ds in session.datasets)
    plugin = SimpleNamespace(accepted_source_kinds=("image",))
    assert auto_source_supported(next(ds for ds in session.datasets if ds.primary_path == str(normal)), plugin)
    assert auto_source_supported(next(ds for ds in session.datasets if ds.primary_path == str(nested)), plugin)
    assert not auto_source_supported(tiled, plugin)


def test_cleanup_protects_folder_acquisitions(tmp_path):
    raw = tmp_path / 'raw'
    manifest = _run(raw / 'run')
    normal = _image(raw / 'scan.h5')
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    ds = next(ds for ds in session.datasets if ds.kind == 'tiling')
    deletable, paths, skipped = session.raw_cleanup_plan(d.id for d in session.datasets)
    assert [d.id for d in skipped] == [ds.id]
    assert len(deletable) == 1 and list(map(Path, paths)) == [normal]
    assert manifest.exists()


def test_manual_mosaic_and_saved_provenance(tmp_path):
    from imswitch.improcess.controller.ProcessingQueueController import ProcessingQueueController
    from imswitch.improcess.reconstructors.run import run_reconstruction
    from imswitch.improcess.model.session_result_store import SessionResultStore
    from imswitch.improcess.reconstructors.tiling.reconstructor import TilingReconstructor
    raw = tmp_path / 'raw'
    manifest = _run(raw / 'Cell1' / 'run', pixels=True)
    other = _run(raw / 'Cell2' / 'run', pixels=True)
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    ds = next(ds for ds in session.datasets if ds.primary_path == str(manifest))
    adapter = SimpleNamespace(_planned_timepoints=ProcessingQueueController._planned_timepoints,
                              _source_kind=ProcessingQueueController._source_kind)
    source, = ProcessingQueueController._data_objs_for_source(adapter, ds)
    quick = open_tiling_source(manifest)
    assert source.sourceFingerprint == quick.sourceFingerprint
    assert source.sourceReady and source.data is None
    assert source.sourceFingerprint is not None
    recon = TilingReconstructor()
    params = {'refine': False, 'blend': True, 'max_shift_px': None, 'project': False}
    result = run_reconstruction(recon, source, params).result
    assert result.data.shape == (8, 16)
    np.testing.assert_allclose(result.data[:, :8], 10)
    np.testing.assert_allclose(result.data[:, 8:], 11)
    assert session.dataset_for_result(result).id == ds.id
    receipt = SessionResultStore(session).save(result, ds)
    reopened = ProcessingSession(raw, session.results_root)
    reopened.refresh()
    owner = reopened.dataset_by_id(ds.id)
    assert len(owner.saved_reconstructions) == 1
    assert Path(owner.saved_reconstructions[0].path).name.startswith('run_')
    assert not next(d for d in reopened.datasets if d.primary_path == str(other)).saved_reconstructions


def test_staged_timestamp_and_pending_folder_fallback(tmp_path):
    from imswitch.improcess.controller.ProcessingSessionController import ProcessingSessionController
    raw = tmp_path / 'raw'
    pending = raw / 'tiling_153000'
    pending.mkdir(parents=True)
    stage = raw / 'recording.hdf5.partial'
    stage.touch()
    os.utime(stage, (200, 200))
    os.utime(pending, (100, 100))
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    assert ProcessingSessionController._dataset_timestamp(session.datasets[0]) == 100
    assert ProcessingSessionController._path_timestamp(stage) == 200
    stage.unlink()
    assert ProcessingSessionController._path_timestamp(stage) is None


def test_monitor_catchup_updates_tiling_readiness_without_reopening_other_sources(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    _image(raw / 'ordinary.h5')
    manifest = _run(raw / 'renamed acquisition')
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    before = next(ds for ds in session.datasets if ds.kind == 'tiling')
    session.set_favorite([before.id], True)

    def forbidden(*args, **kwargs):
        pytest.fail('unrelated image metadata was reopened')
    monkeypatch.setattr(DataObj, 'getDatasetNames', forbidden)
    from imswitch.improcess.model import processing_session as module
    monkeypatch.setattr(module, '_open_raw_source', forbidden)
    assert not session.reconcile_since_refresh()
    payload = manifest.parent / 'tile_001.ome.tiff'
    payload.unlink()
    assert session.reconcile_since_refresh()
    ds = session.dataset_by_id(before.id)
    assert ds.favorite and ds.acquisition_state == 'pending'
    assert not session.reconcile_since_refresh()
    payload.touch()
    assert session.reconcile_since_refresh()
    assert session.dataset_by_id(before.id).acquisition_state == 'ready'
    assert not session.reconcile_since_refresh()
