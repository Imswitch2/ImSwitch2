from __future__ import annotations

from pathlib import Path
import json
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from imswitch.improcess.model.DataObj import DataObj
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model import processing_session as session_module
from imswitch.improcess.model.processing_session import ProcessingSession, SessionDataset
from imswitch.improcess.model.session_discovery_snapshot import acquisition_family
from imswitch.improcess.model.provenance import PROVENANCE_KEY, record_reconstruction
from imswitch.improcess.model.saved_result import load_saved_result, read_saved_result_metadata


def _h5_image(path: Path, dataset="Camera", *, value=1, attrs=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(path, "w") as handle:
        image = handle.create_dataset(dataset, data=np.full((2, 4, 5), value, np.uint16))
        image.attrs["axes"] = ["Z", "Y", "X"]
        for key, item in (attrs or {}).items():
            image.attrs[key] = item
    return path


def _multi_file_lapse(root: Path, count=3):
    paths = []
    for index in range(count):
        attrs = {
            "recording:num_timepoints": count,
            "recording:lapse_index": index,
            "recording:single_lapse_file": False,
            "recording:detector_name": "Camera",
            "recording:lapse_interval_s": 5.0,
        }
        paths.append(_h5_image(root / f"exp_time{index}_Camera.h5", attrs=attrs, value=index + 1))
    return paths


def _single_file_lapse(path: Path, count=3):
    with h5py.File(path, "w") as handle:
        for index in range(count):
            detector = handle.require_group(f"scan{index}/Camera")
            image = detector.create_dataset("data", data=np.full((2, 4, 5), index + 1, np.uint16))
            image.attrs.update({
                "recording:num_timepoints": count,
                "recording:lapse_index": index,
                "recording:single_lapse_file": True,
                "recording:detector_name": "Camera",
                "recording:lapse_interval_s": 5.0,
                "axes": ["Z", "Y", "X"],
            })
    return path


class _Recon:
    id = "test-recon"
    name = "Test reconstruction"
    version = "1"
    params_version = 1


class _MonalisaLikeRecon:
    id = "monalisa"
    name = "MoNaLISA"
    version = "1"
    params_version = 4


class _InspectionRecon:
    id = "inspection-test"
    name = "Inspection test"
    version = "1"
    params_version = 1
    result_role = "inspection"


def _saved_reconstruction(raw_path: Path, results: Path, name="full", *, recon=None, params=None) -> Path:
    raw = DataObj(raw_path.name, "Camera", path=str(raw_path))
    raw.checkAndOpenData()
    result = ArrayProcessingResult(
        name,
        np.ones((4, 5), dtype=np.float32),
        ["Y", "X"],
        axis_scales=[0.1, 0.1],
        scale_unit="um",
    )
    record_reconstruction(result, recon or _Recon(), dict(params or {}), raw)
    target = results / f"{name}.h5"
    result.save(target, "hdf5")
    return target


def test_discovers_single_hdf5_scan_without_loading_pixels(tmp_path):
    raw = tmp_path / "raw"
    _h5_image(raw / "scan01.h5")

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()

    assert len(session.datasets) == 1
    dataset = session.datasets[0]
    assert dataset.kind == "scan"
    assert dataset.label == "scan01.h5"
    assert dataset.saved_reconstructions == []


def test_discovers_multifile_timelapse_as_one_dataset(tmp_path):
    raw = tmp_path / "raw"
    paths = _multi_file_lapse(raw, 3)

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()

    assert len(session.datasets) == 1
    dataset = session.datasets[0]
    assert dataset.kind == "time-lapse"
    assert dataset.planned_timepoints == 3
    assert {Path(ref.path) for ref in dataset.source_refs} == set(paths)


def test_discovers_single_file_timelapse_as_one_dataset(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    path = _single_file_lapse(raw / "lapse_Camera.h5", 3)

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()

    assert len(session.datasets) == 1
    dataset = session.datasets[0]
    assert dataset.kind == "time-lapse"
    assert dataset.planned_timepoints == 3
    assert all(Path(ref.path) == path for ref in dataset.source_refs)


def test_saved_result_is_associated_by_provenance_and_persists(tmp_path):
    raw_root = tmp_path / "raw"
    results = tmp_path / "results"
    raw_path = _h5_image(raw_root / "scan01.h5")
    saved = _saved_reconstruction(raw_path, results)

    session = ProcessingSession(raw_root, results)
    session.refresh()

    dataset = session.datasets[0]
    assert [Path(item.path) for item in dataset.saved_reconstructions] == [saved]
    assert dataset.status == "reconstructed"

    reopened = ProcessingSession(raw_root, results)
    reopened.refresh()
    assert reopened.datasets[0].status == "reconstructed"
    assert [Path(item.path) for item in reopened.datasets[0].saved_reconstructions] == [saved]


def test_inspection_result_is_not_a_session_processed_result(tmp_path):
    raw_root = tmp_path / "raw"
    results = tmp_path / "results"
    raw_path = _h5_image(raw_root / "scan01.h5")
    _saved_reconstruction(raw_path, results, recon=_InspectionRecon())

    session = ProcessingSession(raw_root, results)
    session.refresh()

    assert len(session.datasets) == 1
    assert session.datasets[0].status == "raw"
    assert session.datasets[0].saved_reconstructions == []


def test_session_sources_have_relative_identity(tmp_path):
    raw_root = tmp_path / "raw"
    raw_path = _h5_image(raw_root / "scan01.h5")

    session = ProcessingSession(raw_root, tmp_path / "results")
    session.refresh()

    dataset = session.datasets[0]
    assert dataset.source_key == "scan|scan01.h5|Camera"
    assert dataset.source_refs[0].relative_path == "scan01.h5"
    assert Path(dataset.source_refs[0].path) == raw_path


def test_favorite_can_restore_from_relative_source_identity(tmp_path):
    raw_root = tmp_path / "raw"
    _h5_image(raw_root / "scan01.h5")
    results = tmp_path / "results"

    session = ProcessingSession(raw_root, results)
    session.refresh()
    dataset = session.datasets[0]
    session.set_favorite([dataset.id], True)

    payload = json.loads(session.manifest_path.read_text(encoding="utf-8"))
    payload["datasets"][0]["id"] = "legacy-or-moved-id"
    session.manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    reopened = ProcessingSession(raw_root, results)
    reopened.refresh()
    assert reopened.datasets[0].favorite is True


def test_auto_exclusion_can_restore_from_relative_source_identity(tmp_path):
    raw_root = tmp_path / "raw"
    _h5_image(raw_root / "scan01.h5")
    results = tmp_path / "results"

    session = ProcessingSession(raw_root, results)
    session.refresh()
    dataset = session.datasets[0]
    session.set_auto_process_ignored([dataset.id], True)

    payload = json.loads(session.manifest_path.read_text(encoding="utf-8"))
    payload["datasets"][0]["id"] = "legacy-or-moved-id"
    session.manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    reopened = ProcessingSession(raw_root, results)
    reopened.refresh()
    assert reopened.datasets[0].auto_process_ignored is True


def test_reconcile_path_adds_new_dataset_without_losing_curation(tmp_path):
    raw_root = tmp_path / "raw"
    first_path = _h5_image(raw_root / "first.h5")
    session = ProcessingSession(raw_root, tmp_path / "results")
    session.refresh()
    first = session.datasets[0]
    session.set_favorite([first.id], True)
    session.set_auto_process_ignored([first.id], True)

    second_path = _h5_image(raw_root / "second.h5")
    assert session.reconcile_path(second_path) is True

    assert {dataset.label for dataset in session.datasets} == {"first.h5", "second.h5"}
    refreshed_first = next(dataset for dataset in session.datasets if dataset.label == "first.h5")
    assert refreshed_first.favorite is True
    assert refreshed_first.auto_process_ignored is True
    assert Path(refreshed_first.primary_path) == first_path


def test_legacy_final_metadata_is_ignored_and_removed_on_refresh(tmp_path):
    raw_root = tmp_path / "raw"
    results = tmp_path / "results"
    raw_path = _h5_image(raw_root / "scan01.h5")
    _saved_reconstruction(raw_path, results)

    session = ProcessingSession(raw_root, results)
    session.refresh()
    payload = json.loads(session.manifest_path.read_text(encoding="utf-8"))
    payload["schema"] = 2
    payload["datasets"][0]["saved_reconstructions"][0]["final"] = True
    session.manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    reopened = ProcessingSession(raw_root, results)
    reopened.refresh()

    assert reopened.datasets[0].status == "reconstructed"
    assert len(reopened.datasets[0].saved_reconstructions) == 1
    migrated = json.loads(reopened.manifest_path.read_text(encoding="utf-8"))
    assert migrated["schema"] == 6
    assert "final" not in migrated["datasets"][0]["saved_reconstructions"][0]


def test_saved_result_restores_monalisa_calibration_metadata(tmp_path):
    raw_root = tmp_path / "raw"
    results = tmp_path / "results"
    raw_path = _h5_image(raw_root / "scan01.h5")
    raw = DataObj(raw_path.name, "Camera", path=str(raw_path))
    raw.checkAndOpenData()
    result = ArrayProcessingResult(
        "monalisa-result", np.ones((4, 5), dtype=np.float32), ["Y", "X"]
    )
    record_reconstruction(result, _MonalisaLikeRecon(), {"preset": "Fast"}, raw)
    snapshot = {
        "detector": "Camera",
        "resolved_localization": {
            "kind": "manual_grid",
            "period_x": 10.0,
            "period_y": 10.0,
            "offset_x": 1.0,
            "offset_y": 2.0,
            "stagger_axis": None,
            "stagger": 0.0,
            "source": "auto",
            "dataset": "Camera",
            "provenance": {},
        },
        "resolved_orientation": "+x+y",
    }
    result.metadata["monalisa_calibration"] = snapshot
    saved = results / "monalisa-result.h5"
    result.save(saved, "hdf5")

    assert read_saved_result_metadata(saved)["monalisa_calibration"] == snapshot
    restored = load_saved_result(saved)
    assert restored.metadata["monalisa_calibration"] == snapshot


def test_restore_saved_hdf5_result_is_lazy_and_keeps_provenance(tmp_path):
    raw_root = tmp_path / "raw"
    results = tmp_path / "results"
    raw_path = _h5_image(raw_root / "scan01.h5")
    saved = _saved_reconstruction(raw_path, results)
    # Coordinate datasets are legal companions of a saved time-series result;
    # the image loader must still choose the canonical ``data`` dataset.
    with h5py.File(saved, "a") as handle:
        handle.create_dataset("t_seconds", data=np.arange(3, dtype=float))

    restored = load_saved_result(saved, session_origin="session-A")

    assert restored.data.shape == (4, 5)
    assert not isinstance(restored.data, np.ndarray)
    assert restored.metadata.get(PROVENANCE_KEY) is not None
    assert restored.name == "full"
    assert Path(restored._session_saved_path) == saved.resolve()
    assert restored._session_origin == "session-A"


def test_zarr_single_scan_and_saved_result(tmp_path):
    zarr = pytest.importorskip("zarr")
    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    raw_path = raw_root / "scan01.zarr"
    root = zarr.open_group(str(raw_path), mode="w")
    if hasattr(root, "create_array"):
        arr = root.create_array("Camera", data=np.ones((2, 4, 5), dtype=np.uint16))
    else:
        arr = root.create_dataset("Camera", data=np.ones((2, 4, 5), dtype=np.uint16))
    arr.attrs["axes"] = ["Z", "Y", "X"]

    session = ProcessingSession(raw_root, tmp_path / "results")
    session.refresh()

    assert len(session.datasets) == 1
    assert session.datasets[0].kind == "scan"


def test_zarr_multifile_timelapse_is_grouped(tmp_path):
    zarr = pytest.importorskip("zarr")
    raw_root = tmp_path / "raw"
    raw_root.mkdir()
    for index in range(3):
        path = raw_root / f"exp_time{index}_Camera.zarr"
        root = zarr.open_group(str(path), mode="w")
        if hasattr(root, "create_array"):
            arr = root.create_array("Camera", data=np.ones((2, 4, 5), dtype=np.uint16))
        else:
            arr = root.create_dataset("Camera", data=np.ones((2, 4, 5), dtype=np.uint16))
        arr.attrs.update({
            "recording:num_timepoints": 3,
            "recording:lapse_index": index,
            "recording:single_lapse_file": False,
            "recording:detector_name": "Camera",
            "recording:lapse_interval_s": 5.0,
            "axes": ["Z", "Y", "X"],
        })

    session = ProcessingSession(raw_root, tmp_path / "results")
    session.refresh()

    assert len(session.datasets) == 1
    assert session.datasets[0].kind == "time-lapse"
    assert session.datasets[0].planned_timepoints == 3


def test_session_autosave_stem_avoids_duplicating_long_raw_name():
    from imswitch.improcess.controller.ProcessingSessionController import (
        ProcessingSessionController,
    )

    class Dataset:
        primary_path = (
            "D:/data/13h03m56s_2D-850_conf_ON0.5ms30mW_RO1ms50mW_"
            "2D_xy35nm_rec_CAM.hdf5"
        )

    class Result:
        name = (
            "13h03m56s_2D-850_conf_ON0.5ms30mW_RO1ms50mW_"
            "2D_xy35nm_rec_CAM.hdf5_monalisa"
        )

    stem = ProcessingSessionController._autosave_stem(
        Dataset(), Result(), Result.name
    )

    assert stem.endswith("_monalisa")
    assert len(stem) <= 55
    assert stem.count("13h03m56s") == 1


def test_multiple_saved_results_remain_simple_reconstruction_collection(tmp_path):
    raw_root = tmp_path / "raw"
    results = tmp_path / "results"
    raw_path = _h5_image(raw_root / "scan01.h5")
    first = _saved_reconstruction(raw_path, results, "full")
    second = _saved_reconstruction(raw_path, results, "full_test")

    session = ProcessingSession(raw_root, results)
    session.refresh()
    dataset = session.datasets[0]

    assert dataset.status == "reconstructed"
    assert {item.name for item in dataset.saved_reconstructions} == {"full", "full_test"}
    assert {Path(item.path) for item in dataset.saved_reconstructions} == {first, second}

    reopened = ProcessingSession(raw_root, results)
    reopened.refresh()
    assert reopened.datasets[0].status == "reconstructed"
    assert {item.name for item in reopened.datasets[0].saved_reconstructions} == {
        "full", "full_test"
    }

def test_trash_reconstruction_hides_it_from_session_but_preserves_file(tmp_path):
    raw_root = tmp_path / "raw"
    results = tmp_path / "results"
    raw_path = _h5_image(raw_root / "scan01.h5")
    first = _saved_reconstruction(raw_path, results, "full")
    second = _saved_reconstruction(raw_path, results, "test")

    session = ProcessingSession(raw_root, results)
    session.refresh()
    dataset = session.datasets[0]
    assert dataset.status == "reconstructed"

    trashed = session.trash_reconstruction(dataset.id, second)
    assert trashed is not None
    assert trashed.exists()
    assert ".trash" in trashed.parts
    assert not second.exists()

    session.refresh()
    dataset = session.datasets[0]
    assert dataset.status == "reconstructed"
    assert [Path(item.path) for item in dataset.saved_reconstructions] == [first]


def test_session_reconstruction_name_uses_preset_and_tooltip_uses_provenance(tmp_path):
    raw_root = tmp_path / "raw"
    results = tmp_path / "results"
    raw_path = _h5_image(raw_root / "scan01.h5")
    _saved_reconstruction(
        raw_path,
        results,
        "scan01_recon",
        recon=_MonalisaLikeRecon(),
        params={
            "preset": "Fast",
            "spot_fwhm": 210.0,
            "spot_fwhm_unit": "nm",
            "reassignment": "off",
            "intensity_correction": False,
            "cell_offsets": False,
            "localization_mode": "Auto",
        },
    )

    session = ProcessingSession(raw_root, results)
    session.refresh()
    saved = session.datasets[0].saved_reconstructions[0]

    assert saved.name == "MoNaLISA - Fast"
    assert saved.display_name == "scan01_recon"
    assert "FWHM: 210 nm" in saved.tooltip
    assert "Reassignment: off" in saved.tooltip
    assert "Localization: Auto" in saved.tooltip


def test_results_subfolder_is_excluded_from_raw_discovery(tmp_path):
    raw_root = tmp_path / "raw"
    results = raw_root / "results"
    _h5_image(raw_root / "scan01.h5")
    _h5_image(results / "looks_like_raw.h5")

    session = ProcessingSession(raw_root, results)
    session.refresh()

    assert [dataset.label for dataset in session.datasets] == ["scan01.h5"]


def test_deleted_raw_dataset_can_remain_as_session_tombstone(tmp_path):
    raw_root = tmp_path / "raw"
    results = raw_root / "results"
    raw_path = _h5_image(raw_root / "scan01.h5")
    saved = _saved_reconstruction(raw_path, results, "full")

    session = ProcessingSession(raw_root, results)
    session.refresh()
    dataset_id = session.datasets[0].id
    session.mark_raw_deleted([dataset_id])
    raw_path.unlink()

    session.refresh()

    assert len(session.datasets) == 1
    dataset = session.datasets[0]
    assert dataset.id == dataset_id
    assert dataset.raw_deleted is True
    assert dataset.status == "reconstructed"
    assert [Path(item.path) for item in dataset.saved_reconstructions] == [saved]


def test_source_metadata_reports_decoded_size_without_materializing(tmp_path):
    raw_path = _h5_image(tmp_path / "scan01.h5")

    _scan_label, decoded = ProcessingSession._source_metadata(raw_path, "Camera")

    assert decoded == 2 * 4 * 5 * np.dtype(np.uint16).itemsize


def test_scan_labels_use_canonical_axis_tags():
    def resolved(*kinds):
        loops = [SimpleNamespace(kind=kind, count=2) for kind in kinds]
        return SimpleNamespace(layout=SimpleNamespace(event_loops=loops))

    assert ProcessingSession._scan_label_from_layout(resolved("scan_x", "scan_y")) == "XY"
    assert ProcessingSession._scan_label_from_layout(resolved("scan_y", "scan_z")) == "YZ"
    assert ProcessingSession._scan_label_from_layout(
        resolved("scan_x", "scan_y", "scan_z")
    ) == "XYZ"


def test_dimension_tag_combines_spatial_axes_and_time():
    common = dict(
        id="dataset",
        label="dataset",
        primary_path="/tmp/data.h5",
        primary_dataset="Camera",
    )

    assert SessionDataset(kind="scan", scan_label="XY", **common).dimension_tag == "XY"
    assert (
        SessionDataset(
            kind="time-lapse", scan_label="XY", planned_timepoints=10, **common
        ).dimension_tag
        == "XYT"
    )
    # A nominal time-lapse with no actual temporal multiplicity stays spatial.
    assert (
        SessionDataset(
            kind="time-lapse", scan_label="XY", planned_timepoints=1, **common
        ).dimension_tag
        == "XY"
    )
    # Old Session manifests used the presentation labels 2D / 3D. Keep those
    # readable so deleted-data tombstones still participate in filtering.
    assert SessionDataset(kind="scan", scan_label="2D", **common).dimension_tag == "XY"
    assert (
        SessionDataset(
            kind="time-lapse", scan_label="3D", planned_timepoints=8, **common
        ).dimension_tag
        == "XYZT"
    )


def test_dimension_display_aliases_are_presentation_only():
    common = dict(
        id="dataset",
        label="dataset",
        primary_path="/tmp/data.h5",
        primary_dataset="Camera",
    )

    xy = SessionDataset(kind="scan", scan_label="XY", **common)
    xyt = SessionDataset(
        kind="time-lapse", scan_label="XY", planned_timepoints=10, **common
    )
    xyz = SessionDataset(kind="scan", scan_label="XYZ", **common)
    yzt = SessionDataset(
        kind="time-lapse", scan_label="YZ", planned_timepoints=10, **common
    )

    assert xy.spatial_display_label == "2D"
    assert xy.dimension_filter_label == "XY (2D)"
    assert xyt.spatial_display_label == "2D"
    assert xyt.dimension_filter_label == "XYT (2D)"
    assert xyz.spatial_display_label == "3D"
    assert xyz.dimension_filter_label == "XYZ (3D)"
    assert yzt.spatial_display_label == "YZ"
    assert yzt.dimension_filter_label == "YZT"


def _recorded_result_for_source(path: Path, dataset_name: str | None, name: str):
    """Small provenance-bearing reconstruction result for Session matching tests."""
    source = DataObj(path.name, dataset_name, path=str(path))
    source.checkAndOpenData()
    try:
        result = ArrayProcessingResult(
            name,
            np.ones((4, 5), dtype=np.float32),
            ["Y", "X"],
            axis_scales=[0.1, 0.1],
            scale_unit="um",
        )
        record_reconstruction(result, _Recon(), {}, source)
        return result
    finally:
        source.checkAndUnloadData()


def _consolidated_result(results, name="multi"):
    from imswitch.improcess.model.provenance import record_consolidation

    merged = ArrayProcessingResult(
        name,
        np.ones((len(results), 4, 5), dtype=np.float32),
        ["T", "Y", "X"],
        axis_scales=[1.0, 0.1, 0.1],
        scale_unit="um",
    )
    record_consolidation(merged, results, _Recon())
    return merged


def _consolidated_for_session_dataset(dataset):
    pieces = []
    for index, ref in enumerate(dataset.source_refs):
        dataset_name = ref.dataset
        if dataset_name is None:
            names = list(DataObj.getDatasetNames(ref.path))
            assert len(names) == 1
            dataset_name = names[0]
        pieces.append(
            _recorded_result_for_source(Path(ref.path), dataset_name, f"t{index}")
        )
    return _consolidated_result(pieces)


def test_multifile_timelapse_consolidation_resolves_to_one_session_dataset(tmp_path):
    raw = tmp_path / "raw"
    _multi_file_lapse(raw, 3)

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    dataset = session.datasets[0]
    merged = _consolidated_for_session_dataset(dataset)

    assert dataset.kind == "time-lapse"
    assert session.dataset_for_result(merged).id == dataset.id


def test_single_file_timelapse_consolidation_resolves_to_one_session_dataset(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    _single_file_lapse(raw / "lapse_Camera.h5", 3)

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    dataset = session.datasets[0]
    merged = _consolidated_for_session_dataset(dataset)

    assert dataset.kind == "time-lapse"
    assert session.dataset_for_result(merged).id == dataset.id


def test_consolidation_across_unrelated_session_datasets_is_not_session_owned(tmp_path):
    raw = tmp_path / "raw"
    first_path = _h5_image(raw / "scan_a.h5")
    second_path = _h5_image(raw / "scan_b.h5")

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    merged = _consolidated_result([
        _recorded_result_for_source(first_path, "Camera", "a"),
        _recorded_result_for_source(second_path, "Camera", "b"),
    ])

    assert len(session.datasets) == 2
    assert session.dataset_for_result(merged) is None


def test_consolidation_with_source_outside_session_is_not_session_owned(tmp_path):
    raw = tmp_path / "raw"
    in_session = _h5_image(raw / "scan_a.h5")
    outside = _h5_image(tmp_path / "outside" / "scan_external.h5")

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    merged = _consolidated_result([
        _recorded_result_for_source(in_session, "Camera", "inside"),
        _recorded_result_for_source(outside, "Camera", "outside"),
    ])

    assert len(session.datasets) == 1
    assert session.dataset_for_result(merged) is None


def test_saved_timelapse_consolidation_is_discovered_under_logical_lapse(tmp_path):
    raw = tmp_path / "raw"
    results = tmp_path / "results"
    _multi_file_lapse(raw, 3)

    session = ProcessingSession(raw, results)
    session.refresh()
    dataset = session.datasets[0]
    merged = _consolidated_for_session_dataset(dataset)
    saved = results / "lapse_multi.h5"
    merged.save(saved, "hdf5")

    session.refresh()
    dataset = session.datasets[0]

    assert [Path(item.path) for item in dataset.saved_reconstructions] == [saved]


def test_session_controller_recognizes_consolidation_and_resolves_multidata_source(tmp_path):
    from imswitch.improcess.controller.ProcessingSessionController import (
        ProcessingSessionController,
    )

    path = _h5_image(tmp_path / "scan.h5")
    first = _recorded_result_for_source(path, "Camera", "first")
    second = _recorded_result_for_source(path, "Camera", "second")
    merged = _consolidated_result([first, second])

    assert ProcessingSessionController._is_session_reconstruction(merged)
    assert ProcessingSessionController._multidata_source(str(path), None) == (
        str(path),
        "Camera",
    )


def test_session_multidata_source_does_not_guess_ambiguous_dataset(tmp_path):
    from imswitch.improcess.controller.ProcessingSessionController import (
        ProcessingSessionController,
    )

    path = tmp_path / "multi.h5"
    with h5py.File(path, "w") as handle:
        handle.create_dataset("A", data=np.ones((2, 2), dtype=np.uint16))
        handle.create_dataset("B", data=np.ones((2, 2), dtype=np.uint16))

    assert ProcessingSessionController._multidata_source(str(path), None) is None


def test_dataset_favorite_persists_across_refresh_and_reopen(tmp_path):
    raw = tmp_path / "raw"
    _h5_image(raw / "good.h5")
    _h5_image(raw / "other.h5")
    results = tmp_path / "results"

    session = ProcessingSession(raw, results)
    session.refresh()
    good = next(dataset for dataset in session.datasets if dataset.label == "good.h5")
    session.set_favorite([good.id], True)

    session.refresh()
    assert session.dataset_by_id(good.id).favorite is True
    assert sum(dataset.favorite for dataset in session.datasets) == 1

    reopened = ProcessingSession(raw, results)
    reopened.refresh()
    assert reopened.dataset_by_id(good.id).favorite is True
    payload = json.loads(reopened.manifest_path.read_text(encoding="utf-8"))
    assert payload["schema"] == 6
    manifest_good = next(entry for entry in payload["datasets"] if entry["id"] == good.id)
    assert manifest_good["favorite"] is True


def test_auto_process_exclusion_persists_across_refresh_and_reopen(tmp_path):
    raw = tmp_path / "raw"
    _h5_image(raw / "ignored.h5")
    _h5_image(raw / "normal.h5")
    results = tmp_path / "results"

    session = ProcessingSession(raw, results)
    session.refresh()
    ignored = next(dataset for dataset in session.datasets if dataset.label == "ignored.h5")
    session.set_auto_process_ignored([ignored.id], True)

    session.refresh()
    assert session.dataset_by_id(ignored.id).auto_process_ignored is True

    reopened = ProcessingSession(raw, results)
    reopened.refresh()
    assert reopened.dataset_by_id(ignored.id).auto_process_ignored is True
    payload = json.loads(reopened.manifest_path.read_text(encoding="utf-8"))
    manifest_ignored = next(
        entry for entry in payload["datasets"] if entry["id"] == ignored.id
    )
    assert manifest_ignored["auto_process_ignored"] is True


def test_raw_cleanup_plan_skips_nonfavorite_dataset_sharing_container_with_kept_data(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    shared = raw / "shared.h5"
    with h5py.File(shared, "w") as handle:
        for name in ("A", "B"):
            image = handle.create_dataset(name, data=np.ones((2, 4, 5), dtype=np.uint16))
            image.attrs["axes"] = ["Z", "Y", "X"]

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    assert len(session.datasets) == 2
    first, second = sorted(session.datasets, key=lambda dataset: dataset.primary_dataset)
    session.set_favorite([first.id], True)

    deletable, paths, skipped = session.raw_cleanup_plan([second.id])

    assert deletable == []
    assert paths == []
    assert [dataset.id for dataset in skipped] == [second.id]


def test_raw_cleanup_plan_allows_shared_container_when_all_owners_are_removed(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    shared = raw / "shared.h5"
    with h5py.File(shared, "w") as handle:
        for name in ("A", "B"):
            image = handle.create_dataset(name, data=np.ones((2, 4, 5), dtype=np.uint16))
            image.attrs["axes"] = ["Z", "Y", "X"]

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    ids = [dataset.id for dataset in session.datasets]

    deletable, paths, skipped = session.raw_cleanup_plan(ids)

    assert {dataset.id for dataset in deletable} == set(ids)
    assert paths == [str(shared)]
    assert skipped == []


def test_saved_result_preserves_reconstruction_recipe_identity(tmp_path):
    from imswitch.improcess.model.provenance import result_recipe_ids

    raw = tmp_path / "raw"
    results = tmp_path / "results"
    path = _h5_image(raw / "scan.h5")
    saved = _saved_reconstruction(
        path, results, "recipe", recon=_Recon(), params={"gain": 3}
    )

    restored = load_saved_result(saved)
    recipe_ids = result_recipe_ids(restored)

    assert len(recipe_ids) == 1
    assert recipe_ids[0].startswith("sha256:")

    session = ProcessingSession(raw, results)
    session.refresh()
    assert session.datasets[0].saved_reconstructions[0].recipe_ids == recipe_ids


def test_register_saved_result_does_not_rescan_existing_result_directory(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from imswitch.improcess.model import processing_session as session_module
    from imswitch.improcess.model.provenance import PROVENANCE_KEY

    raw = tmp_path / "raw"
    results = tmp_path / "results"
    path = _h5_image(raw / "scan.h5")
    session = ProcessingSession(raw, results)
    session.refresh()
    dataset = session.datasets[0]

    result = SimpleNamespace(
        name="reconstruction",
        metadata={
            PROVENANCE_KEY: {
                "nodes": {
                    "recon": {
                        "op": "reconstruct",
                        "label": "Test reconstructor",
                        "params": {},
                        "recipe_id": "sha256:test",
                    }
                },
                "output": {"node": "recon"},
            }
        },
    )

    monkeypatch.setattr(
        session_module,
        "read_provenance",
        lambda _path: (_ for _ in ()).throw(AssertionError("unexpected result rescan")),
    )

    saved = session.register_saved_result(
        dataset.id,
        results / "scan_recon.ome.tif",
        result=result,
        display_name="reconstruction",
        save_manifest=False,
    )

    assert saved is not None
    assert saved.recipe_ids == ("sha256:test",)
    assert dataset.saved_reconstructions == [saved]


def test_reconcile_path_can_skip_historical_result_rescan_on_watcher_hot_path(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    results = tmp_path / "results"
    raw.mkdir()
    session = ProcessingSession(raw, results)
    session.refresh()
    path = _h5_image(raw / "new_scan.h5")

    monkeypatch.setattr(
        session,
        "reconcile_results",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("watcher hot path must not rescan historical results")
        ),
    )

    assert session.reconcile_path(path, reconcile_saved_results=False)
    assert len(session.datasets) == 1


def test_explicit_queue_claim_resolves_partitioned_lapse_when_detector_provenance_does_not(tmp_path):
    """Runtime queue ownership outranks ambiguous partition-local provenance."""
    raw = tmp_path / "raw"
    raw.mkdir()
    path = raw / "lapse_Camera.h5"
    _single_file_lapse(path, 3)

    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    dataset = session.datasets[0]

    # Build valid reconstruction provenance from an actual dataset first.
    # Then simulate the former live provenance: the file path was right, but
    # ``CAM`` named the detector rather than the logical scanN/Camera source.
    result = _recorded_result_for_source(path, "scan0/Camera", "lapse")
    source_nodes = [
        node for node in result.metadata[PROVENANCE_KEY]["nodes"].values()
        if node.get("op") == "source"
    ]
    assert len(source_nodes) == 1
    source_nodes[0]["source"]["dataset"] = "CAM"
    assert session.dataset_for_result(result) is None

    result._session_dataset_id = dataset.id
    result._session_origin = str(session.manifest_path.resolve())
    assert session.dataset_for_result(result).id == dataset.id


def test_monitor_catchup_unchanged_opens_no_metadata_and_does_not_save(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    first = _h5_image(raw / 'first.h5')
    _saved_reconstruction(first, tmp_path / 'results')
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    before = session.datasets

    def forbidden(*args, **kwargs):
        pytest.fail('unchanged Session was rediscovered or written')

    monkeypatch.setattr(session_module, '_open_raw_source', forbidden)
    from imswitch.improcess.model import processing_session as module
    monkeypatch.setattr(module, 'read_provenance', forbidden)
    monkeypatch.setattr(session, 'save_manifest', forbidden)
    assert session.reconcile_since_refresh() is False
    assert session.datasets is before
    (raw / 'empty folder').mkdir()
    assert session.reconcile_since_refresh() is True
    assert raw / 'empty folder' in session.organizational_folders
    assert session.datasets is before
    assert session.reconcile_since_refresh() is False


def test_monitor_catchup_only_reads_changed_sources(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    unchanged = _h5_image(raw / 'unchanged.h5')
    changed = _h5_image(raw / 'changed.h5')
    removed = _h5_image(raw / 'removed.h5')
    results = tmp_path / 'results'
    existing_result = _saved_reconstruction(unchanged, results, 'old')
    session = ProcessingSession(raw, results)
    session.refresh()
    original_id = next(ds.id for ds in session.datasets if Path(ds.primary_path) == changed)
    session.set_favorite([original_id], True)
    session.set_auto_process_ignored([original_id], True)
    removed.unlink()
    with h5py.File(changed, 'a') as handle:
        handle.create_dataset('OtherCamera', data=np.ones((4, 5), np.uint16))
    new = _h5_image(raw / 'nested' / 'new.h5')
    new_result = _saved_reconstruction(new, results, 'new')
    reads = []
    provenance_reads = []
    original_names = session_module._open_raw_source
    from imswitch.improcess.model import processing_session as module
    original_provenance = module.read_provenance

    def names(path):
        reads.append(Path(path))
        return original_names(path)

    def provenance(path):
        provenance_reads.append(Path(path))
        return original_provenance(path)

    monkeypatch.setattr(session_module, '_open_raw_source', names)
    monkeypatch.setattr(module, 'read_provenance', provenance)
    assert session.reconcile_since_refresh()
    assert set(reads) == {changed, new}
    assert provenance_reads == [new_result]
    assert {Path(ds.primary_path) for ds in session.datasets} == {unchanged, changed, new}
    curated = session.dataset_by_id(original_id)
    assert curated.favorite and curated.auto_process_ignored
    assert {Path(item.path) for ds in session.datasets for item in ds.saved_reconstructions} == {existing_result, new_result}
    reads.clear()
    provenance_reads.clear()
    assert not session.reconcile_since_refresh()
    assert not reads and not provenance_reads
    existing_result.unlink()
    assert session.reconcile_since_refresh()
    assert not reads and not provenance_reads
    assert {Path(item.path) for ds in session.datasets for item in ds.saved_reconstructions} == {new_result}


def test_monitor_catchup_reconciles_only_affected_lapse_family(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    unrelated = _h5_image(raw / 'other.h5')
    points = _multi_file_lapse(raw)
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    lapse = next(ds for ds in session.datasets if ds.kind == 'time-lapse')
    session.set_favorite([lapse.id], True)
    points[0].unlink()
    reads = []
    original_names = session_module._open_raw_source

    def names(path):
        reads.append(Path(path))
        return original_names(path)

    monkeypatch.setattr(session_module, '_open_raw_source', names)
    assert session.reconcile_since_refresh()
    assert set(reads) == set(points[1:])
    refreshed = session.dataset_by_id(lapse.id)
    assert refreshed.favorite
    assert {Path(ref.path) for ref in refreshed.source_refs} == set(points[1:])
    assert Path(refreshed.primary_path) == points[1]
    assert not session.reconcile_since_refresh()
    assert unrelated not in reads


def test_monitor_catchup_retries_unreadable_source_without_stat_change(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    path = _h5_image(raw / 'scan.h5')
    session = ProcessingSession(raw, tmp_path / 'results')
    with monkeypatch.context() as m:
        def inaccessible(*args, **kwargs):
            raise OSError('temporary access conflict')
        m.setattr(session_module, '_open_raw_source', inaccessible)
        session.refresh()
        assert not session.datasets
    assert session.reconcile_since_refresh()
    assert Path(session.datasets[0].primary_path) == path
    assert not session.reconcile_since_refresh()


def test_monitor_catchup_preserves_existing_dataset_on_transient_metadata_failure(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    path = _h5_image(raw / 'scan.h5')
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    dataset = session.datasets[0]
    session.set_favorite([dataset.id], True)
    with h5py.File(path, 'a') as handle:
        handle['Camera'].attrs['probe'] = 'changed'

    def inaccessible(*args, **kwargs):
        raise OSError('temporary access conflict')

    with monkeypatch.context() as m:
        m.setattr(session_module, '_open_raw_source', inaccessible)
        assert session.reconcile_since_refresh()
        preserved = session.dataset_by_id(dataset.id)
        assert preserved is not None and preserved.favorite
        assert session._transient_raw_families == {acquisition_family(path)}

    reads = []
    original_names = session_module._open_raw_source

    def names(source):
        reads.append(Path(source))
        return original_names(source)

    monkeypatch.setattr(session_module, '_open_raw_source', names)
    assert not session.reconcile_since_refresh()
    assert reads == [path]
    refreshed = session.dataset_by_id(dataset.id)
    assert refreshed is not None and refreshed.favorite
    assert not session._transient_raw_families


def test_monitor_catchup_reuses_hot_path_metadata_but_associates_existing_result(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    raw.mkdir()
    results = tmp_path / 'results'
    scan = _h5_image(raw / 'scan.h5')
    result = _saved_reconstruction(scan, results)
    scan.unlink()
    session = ProcessingSession(raw, results)
    session.refresh()  # Result exists, but its source is absent.
    _h5_image(scan)
    assert session.reconcile_path(scan, reconcile_saved_results=False)
    assert not session.datasets[0].saved_reconstructions

    def forbidden(*args, **kwargs):
        pytest.fail('known source/result metadata reopened')
    monkeypatch.setattr(session_module, '_open_raw_source', forbidden)
    from imswitch.improcess.model import processing_session as module
    monkeypatch.setattr(module, 'read_provenance', forbidden)
    assert session.reconcile_since_refresh()
    assert Path(session.datasets[0].saved_reconstructions[0].path) == result
    assert not session.reconcile_since_refresh()


def test_monitor_zarr_snapshot_detects_nested_metadata_not_pixel_chunks(tmp_path):
    from imswitch.improcess.model.session_discovery_snapshot import source_stamp, zarr_details

    store = tmp_path / 'recording.zarr'
    group = store / 'scan0' / 'Camera' / 'data'
    chunks = group / 'c'
    chunks.mkdir(parents=True)
    metadata = group / 'zarr.json'
    metadata.write_text('{}')
    paths = zarr_details(store, 'scan0/Camera')
    first = source_stamp(store, paths)
    (chunks / '0').write_bytes(b'pixels')
    assert source_stamp(store, paths) == first
    metadata.write_text('{"shape": [1, 2, 3]}')
    assert source_stamp(store, paths) != first


# -- A manifest this version cannot use is set aside, never overwritten --------


def _kept_manifests(results: Path) -> list[Path]:
    return sorted(results.glob("session.improcess.json.*.unreadable"))


def _session_with_a_favorite(tmp_path):
    raw = tmp_path / "raw"
    results = tmp_path / "results"
    raw.mkdir()
    _h5_image(raw / "scan.hdf5")
    session = ProcessingSession(raw, results)
    session.refresh()
    session.set_favorite([session.datasets[0].id], True)
    return raw, results, session


def test_a_corrupt_manifest_is_kept_aside_before_a_fresh_one_is_written(tmp_path, caplog):
    raw, results, session = _session_with_a_favorite(tmp_path)
    damaged = session.manifest_path.read_text(encoding="utf-8")[:-40]
    session.manifest_path.write_text(damaged, encoding="utf-8")

    with caplog.at_level("WARNING"):
        reopened = ProcessingSession(raw, results)
        reopened.refresh()

    kept = _kept_manifests(results)
    assert len(kept) == 1
    assert kept[0].read_text(encoding="utf-8") == damaged
    assert json.loads(reopened.manifest_path.read_text(encoding="utf-8"))["schema"] == reopened.schema
    assert len(reopened.datasets) == 1          # the set-aside file is not a dataset or a result
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any(str(session.manifest_path) in text and kept[0].name in text for text in warnings)


@pytest.mark.parametrize("schema", [ProcessingSession.schema + 1, "six", None])
def test_a_manifest_of_an_unknown_or_newer_schema_is_kept_aside(tmp_path, caplog, schema):
    raw, results, session = _session_with_a_favorite(tmp_path)
    payload = json.loads(session.manifest_path.read_text(encoding="utf-8"))
    if schema is None:
        payload.pop("schema")
    else:
        payload["schema"] = schema
    payload["from_a_later_version"] = {"kept": True}
    foreign = json.dumps(payload)
    session.manifest_path.write_text(foreign, encoding="utf-8")

    with caplog.at_level("WARNING"):
        reopened = ProcessingSession(raw, results)
        reopened.refresh()

    kept = _kept_manifests(results)
    assert len(kept) == 1
    assert kept[0].read_text(encoding="utf-8") == foreign
    assert any(r.levelname == "WARNING" and kept[0].name in r.getMessage() for r in caplog.records)


def test_a_non_object_manifest_is_kept_aside(tmp_path):
    raw, results, session = _session_with_a_favorite(tmp_path)
    session.manifest_path.write_text("[]", encoding="utf-8")

    reopened = ProcessingSession(raw, results)
    reopened.refresh()

    assert [path.read_text(encoding="utf-8") for path in _kept_manifests(results)] == ["[]"]


def test_a_readable_manifest_of_this_or_an_older_schema_is_used_in_place(tmp_path):
    raw, results, session = _session_with_a_favorite(tmp_path)
    payload = json.loads(session.manifest_path.read_text(encoding="utf-8"))
    payload["schema"] = ProcessingSession.schema - 1
    session.manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    reopened = ProcessingSession(raw, results)
    reopened.refresh()
    reopened.save_manifest()

    assert _kept_manifests(results) == []
    assert reopened.datasets[0].favorite is True


def test_a_manifest_that_cannot_be_set_aside_is_not_written_over(tmp_path, monkeypatch, caplog):
    import imswitch.improcess.model.processing_session as module

    raw, results, session = _session_with_a_favorite(tmp_path)
    session.manifest_path.write_text("{ not json", encoding="utf-8")
    real_replace = module.os.replace

    def replace(src, dst):
        if str(dst).endswith(".unreadable"):
            raise PermissionError("locked")
        return real_replace(src, dst)

    monkeypatch.setattr(module.os, "replace", replace)
    with caplog.at_level("ERROR"):
        reopened = ProcessingSession(raw, results)
        reopened.refresh()

    assert reopened.manifest_path.read_text(encoding="utf-8") == "{ not json"
    assert _kept_manifests(results) == []
    assert len(reopened.datasets) == 1          # the Session still works in memory
    assert any(r.levelname == "ERROR" and "left untouched" in r.getMessage() for r in caplog.records)


def test_discovery_opens_each_raw_source_once_with_the_same_catalog(tmp_path, monkeypatch):
    import tifffile

    from imswitch.improcess._test._lapse_recordings import record_lapse
    from imswitch.improcess.model import lapse_source
    from imswitch.improcess.model.hdf5_access import raw_hdf5_open_handle_count

    raw = tmp_path / "raw"
    _h5_image(raw / "scan.h5")
    with h5py.File(_h5_image(raw / "multi.h5"), "a") as handle:
        handle.create_dataset("Other", data=np.ones((4, 5), np.uint16))
    _multi_file_lapse(raw / "lapse")
    _single_file_lapse(raw / "single_lapse.h5")
    record_lapse(raw / "scan_lapse", 3, fmt="hdf5", frames=2, layout_kind="time")
    record_lapse(raw / "tiff_lapse", 2, fmt="ome.tiff", frames=2)
    tifffile.imwrite(raw / "plain.tif", np.zeros((2, 4, 5), np.uint16))
    sources = [path for path in raw.rglob("*") if path.is_file()]

    opens = []
    real_open = DataObj._open
    monkeypatch.setattr(DataObj, "_open", staticmethod(
        lambda path, *args, **kwargs: opens.append(Path(path)) or real_open(path, *args, **kwargs)
    ))
    monkeypatch.setattr(lapse_source, "_open_container", lambda path: pytest.fail(
        f"{path} reopened for the lapse check"
    ))
    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    monkeypatch.undo()

    assert sorted(opens) == sorted(sources)
    assert not any(raw_hdf5_open_handle_count(path) for path in sources if path.suffix == ".h5")
    # The catalog is what each step finds when it opens the source itself.
    kinds = {}
    for dataset in session.datasets:
        kinds[dataset.kind] = kinds.get(dataset.kind, 0) + 1
        lapse = dataset.kind == "time-lapse"
        if lapse:
            index = lapse_source.discover_time_lapse(dataset.primary_path, dataset.primary_dataset)
            channel = index.channel(index.anchor_detector)
            assert [(str(ref.path), ref.dataset) for ref in dataset.source_refs] == [
                (str(item.path), item.dataset) for item in channel.candidates
            ]
        assert (dataset.scan_label, dataset.decoded_bytes) == ProcessingSession._source_metadata(
            Path(dataset.primary_path), dataset.primary_dataset,
            timepoints=dataset.planned_timepoints if lapse else None,
        )
    assert kinds == {"scan": 4, "time-lapse": 4}
    assert any(dataset.scan_label for dataset in session.datasets)
