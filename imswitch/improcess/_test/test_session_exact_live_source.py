"""Session's catalog owns acquisition identity for both finite and Follow jobs."""

from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from imswitch.improcess.execution.queue_finite import (
    make_finite_source, prepare_logical_live_job,
)
from imswitch.improcess.execution.readiness import references_for_scope
from imswitch.improcess.live.discovery import JobQueue
from imswitch.improcess.live.job import LiveJobState
from imswitch.improcess.live.source_type import (
    LAYOUT_SINGLE, LAYOUT_MULTIFILE_LAPSE, LAYOUT_SINGLE_LAPSE_FILE,
)
from imswitch.improcess.model.timepoint_scope import TimepointScope


_RECON = SimpleNamespace(accepts_raw_source=lambda source_type: source_type.frames_per_stack == 2)


def _attrs(detector, index, total, frames, *, writing=False, committed=None):
    return {
        "recording:detector_name": detector,
        "recording:mode": "ScanLapse" if total > 1 else "ScanOnce",
        "recording:num_timepoints": total,
        "recording:lapse_index": index,
        "recording:frames_per_stack": frames,
        "recording:expected_frames": frames,
        "recording:frames_committed": frames if committed is None else committed,
        "writing": writing,
    }


def _h5_detector(parent, detector, value, *, index=0, total=1, frames=2):
    group = parent.create_group(detector)
    arr = group.create_dataset("data", data=np.full((frames, 2, 3), value, np.uint16),
                               chunks=(1, 2, 3))
    arr.attrs.update(_attrs(detector, index, total, frames))
    group.create_dataset("frames_committed", data=[frames])
    group.create_dataset("stream_complete", data=[1])


def _h5(path, value, *, index=0, total=1):
    with h5py.File(path, "w", libver="latest") as root:
        _h5_detector(root, "A", 99, index=index, total=total, frames=1)
        _h5_detector(root, "B", value, index=index, total=total)


def _ref(path, dataset, index=None):
    return SimpleNamespace(path=str(path), dataset=dataset, timepoint_index=index)


def _source(refs, *, anchor=None):
    anchor = anchor or refs[0]
    return SimpleNamespace(primary_path=anchor.path, primary_dataset=anchor.dataset,
                           source_refs=refs)


def _prepare(source, *, total=None, scope=None, origin=0):
    return prepare_logical_live_job(source, _RECON, is_lapse=total is not None,
                                    scope=scope, total=total, origin=origin)


def _read(resolution, source, *, scope=None, total=None, origin=0):
    assert resolution.state == LiveJobState.READY, resolution.reason
    prepared = resolution.prepared
    reader, detector = make_finite_source(prepared, source, scope, total, origin=origin)
    assert detector == "B"
    try:
        info = reader.open(prepared.seed_path)
        assert info.detector_name == "B"
        chunks = []
        for _ in range(30):
            chunks.extend(reader.poll())
            if reader.is_complete():
                break
        assert reader.is_complete()
        return info, np.concatenate([chunk.data for chunk in chunks])
    finally:
        reader.close()


def test_exact_scan_not_first_recording_or_first_detector(tmp_path):
    folder = tmp_path / "cell" / "nested"
    folder.mkdir(parents=True)
    wrong = folder / "a.hdf5"
    target = folder / "b.hdf5"
    _h5(wrong, 5)
    _h5(target, 42)
    source = _source([_ref(target, "B")])
    # The legacy path still selects its original seed; Session must not use it.
    assert JobQueue.resolve_entry(str(folder)).seed_path == str(wrong)
    resolution = _prepare(source)
    assert resolution.prepared.seed_path == str(target)
    assert resolution.prepared.source_type.layout == LAYOUT_SINGLE
    refs, _ = references_for_scope(source, None, None, is_lapse=False)
    assert refs[0].path == resolution.prepared.seed_path
    info, pixels = _read(resolution, source)
    assert info.frames_per_stack == 2
    np.testing.assert_array_equal(pixels, np.full((2, 2, 3), 42))


@pytest.mark.parametrize("token", ["scan", "time"])
@pytest.mark.parametrize("scope", [TimepointScope.all(), TimepointScope.range(1, 2)])
def test_multifile_exact_family_t0_and_scope(tmp_path, token, scope):
    # Earlier "scan0" in the basename used to confuse legacy template parsing.
    wrong = tmp_path / "a_scan0.hdf5"
    _h5(wrong, 91, total=3)
    paths = [tmp_path / f"experiment_scan0_{token}{i}_CAM.hdf5" for i in range(3)]
    for i, path in enumerate(paths):
        _h5(path, i + 10, index=i, total=3)
    refs = [_ref(path, "B", i) for i, path in enumerate(paths)]
    source = _source(list(reversed(refs)), anchor=refs[2])
    resolution = _prepare(source, scope=scope, total=3)
    assert resolution.prepared.seed_path == str(paths[0])
    assert resolution.prepared.source_type.layout == LAYOUT_MULTIFILE_LAPSE
    info, pixels = _read(resolution, source, scope=scope, total=3)
    finite_refs, (start, stop) = references_for_scope(source, scope, 3, is_lapse=True)
    assert {ref.path for ref in finite_refs} == set(map(str, paths[start:stop]))
    assert info.planned_timepoints == stop - start
    np.testing.assert_array_equal(pixels[:, 0, 0], np.repeat(np.arange(start, stop) + 10, 2))


@pytest.mark.parametrize("scope", [TimepointScope.all(), TimepointScope.single(1)])
def test_single_file_second_lapse_uses_physical_origin_and_detector(tmp_path, scope):
    path = tmp_path / "shared.hdf5"
    with h5py.File(path, "w", libver="latest") as root:
        _h5_detector(root.create_group("scan0"), "A", 1, total=2, frames=1)
        for t in range(3):
            group = root.create_group(f"scan{t + 12}")
            _h5_detector(group, "A", 99, index=t, total=3, frames=1)
            _h5_detector(group, "B", t + 20, index=t, total=3)
        _h5_detector(root.create_group("scan15"), "B", 99, total=2)
    refs = [_ref(path, f"scan{12+t}/B", t) for t in range(3)]
    source = _source(refs, anchor=refs[2])
    resolution = _prepare(source, total=3, scope=scope, origin=12)
    assert resolution.prepared.source_type.layout == LAYOUT_SINGLE_LAPSE_FILE
    assert resolution.prepared.source_type.num_timepoints == 3
    info, pixels = _read(resolution, source, scope=scope, total=3, origin=12)
    start, stop = scope.bounds(3)
    assert info.planned_timepoints == stop - start
    np.testing.assert_array_equal(pixels[:, 0, 0], np.repeat(np.arange(start, stop) + 20, 2))


def test_missing_seed_does_not_fall_back_to_neighbor(tmp_path):
    _h5(tmp_path / "a_scan0.hdf5", 99, total=3)
    path = tmp_path / "b_scan1.hdf5"
    _h5(path, 12, index=1, total=3)
    source = _source([_ref(path, "B", 1)])
    assert _prepare(source, total=3).state == LiveJobState.PENDING
    assert _prepare(source, total=3, scope=TimepointScope.single(1)).state == LiveJobState.PENDING


def test_catalog_member_metadata_mismatch_is_not_streamed(tmp_path):
    path = tmp_path / "b_scan0.hdf5"
    _h5(path, 12, index=1, total=3)
    source = _source([_ref(path, "B", 0)])
    assert _prepare(source, total=3).state == LiveJobState.UNSUPPORTED


def test_new_member_with_wrong_metadata_is_rejected_before_pixels(tmp_path):
    first = tmp_path / "b_scan0.hdf5"
    _h5(first, 12, total=3)
    source = _source([_ref(first, "B", 0)])
    resolution = _prepare(source, total=3)
    assert resolution.state == LiveJobState.READY, resolution.reason
    reader, _ = make_finite_source(resolution.prepared, source, None, 3)
    try:
        reader.open(str(first))
        # Same filename family but a different declared lapse membership.
        _h5(tmp_path / "b_scan1.hdf5", 99, index=0, total=3)
        with pytest.raises(ValueError, match="Logical lapse member mismatch"):
            for _ in range(10):
                for chunk in reader.poll():
                    assert not np.any(chunk.data == 99)
    finally:
        reader.close()


def test_incompatible_hdf5_handle_remains_terminal(tmp_path):
    path = tmp_path / "raw.hdf5"
    _h5(path, 12)
    source = _source([_ref(path, "B")])
    with h5py.File(path, "r"):
        assert _prepare(source).state == LiveJobState.FAILED


def test_growing_zarr_follows_exact_detector_and_new_timepoint(tmp_path):
    import zarr

    def store(index, writing, committed):
        path = tmp_path / f"experiment_time{index}_CAM.zarr"
        root = zarr.open_group(str(path), mode="w")
        for detector, frames, value in [("A", 1, 99), ("B", 2, 10 + index)]:
            group = root.create_group(detector)
            data = group.create_array("data", data=np.full((frames, 2, 3), value, np.uint16),
                                      chunks=(1, 2, 3))
            data.attrs.update(_attrs(detector, index, 2, frames, writing=writing,
                                     committed=min(committed, frames)))
        return path, root

    first, root = store(0, True, 1)
    source = _source([_ref(first, "B", 0)])
    resolution = _prepare(source, total=2)
    assert resolution.state == LiveJobState.READY, resolution.reason
    reader, _ = make_finite_source(resolution.prepared, source, None, 2)
    try:
        info = reader.open(str(first))
        assert info.detector_name == "B"
        chunks = reader.poll()
        assert sum(len(c.data) for c in chunks) == 1
        assert not reader.is_complete()
        root["B/data"].attrs.update({"writing": False, "recording:frames_committed": 2})
        store(1, False, 2)
        for _ in range(30):
            chunks.extend(reader.poll())
            if reader.is_complete():
                break
        assert reader.is_complete()
        np.testing.assert_array_equal(np.concatenate([c.data for c in chunks])[:, 0, 0], [10, 10, 11, 11])
    finally:
        reader.close()
