"""Session catalog discovery owns one bounded reader per physical source."""
from collections import Counter
from dataclasses import asdict
import os
from pathlib import Path

import h5py
import numpy as np
import pytest
import tifffile
import zarr

from imswitch.improcess.model import processing_session as session_module
from imswitch.improcess.model.hdf5_access import open_raw_hdf5, raw_hdf5_open_handle_count
from imswitch.improcess.model.image_sources import dataset_names
from imswitch.improcess.model.lapse_source import NotATimeLapse, discover_time_lapse
from imswitch.improcess.model.processing_session import ProcessingSession


def _attrs(index, count, single):
    return {
        'axes': ['Z', 'Y', 'X'],
        'recording:num_timepoints': count,
        'recording:lapse_index': index,
        'recording:single_lapse_file': single,
        'recording:detector_name': 'Camera',
    }


@pytest.mark.parametrize('kind', ['scan', 'multi-detector', 'single-file-lapse', 'multifile-lapse'])
def test_session_opens_each_hdf5_file_once(tmp_path, monkeypatch, kind):
    raw = tmp_path / 'raw'
    raw.mkdir()
    pixels = np.ones((2, 4, 5), np.uint16)
    if kind == 'multifile-lapse':
        paths = [raw / f'exp_time{i}_Camera.h5' for i in range(3)]
        for i, path in enumerate(paths):
            with h5py.File(path, 'w') as f:
                f.create_dataset('Camera', data=pixels).attrs.update(_attrs(i, 3, False))
    else:
        paths = [raw / 'exp_Camera.h5']
        with h5py.File(paths[0], 'w') as f:
            if kind == 'single-file-lapse':
                for i in range(3):
                    f.create_dataset(f'scan{i}/Camera/data', data=pixels).attrs.update(_attrs(i, 3, True))
            else:
                f.create_dataset('Camera', data=pixels).attrs['axes'] = ['Z', 'Y', 'X']
                if kind == 'multi-detector':
                    f.create_dataset('OtherCamera', data=pixels).attrs['axes'] = ['Z', 'Y', 'X']

    opened = []
    real_open = h5py.h5f.open

    def counted(path, *args, **kwargs):
        # Count actual native file opens, not Python wrappers around FileIDs.
        opened.append(Path(os.fsdecode(path)))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(h5py.h5f, 'open', counted)
    real_getitem = h5py.Dataset.__getitem__

    def metadata_only(dataset, key):
        if dataset.ndim >= 2:
            pytest.fail(f'Discovery read image pixels from {dataset.name}')
        return real_getitem(dataset, key)

    monkeypatch.setattr(h5py.Dataset, '__getitem__', metadata_only)
    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    assert Counter(opened) == Counter(paths)
    assert all(raw_hdf5_open_handle_count(path) == 0 for path in paths)
    assert len(session.datasets) == (2 if kind == 'multi-detector' else 1)
    for ds in session.datasets:
        is_lapse = kind.endswith('lapse')
        assert ds.kind == ('time-lapse' if is_lapse else 'scan')
        assert ds.decoded_bytes == pixels.nbytes * (3 if is_lapse else 1)
        assert len(ds.source_refs) == (3 if is_lapse else 1)
        if is_lapse:
            assert ds.planned_timepoints == 3
            assert [ref.timepoint_index for ref in ds.source_refs] == [0, 1, 2]

    # Reconciliation must keep the same catalog and not retain handles.
    before = [asdict(ds) for ds in session.datasets]
    opened.clear()
    session.refresh()
    assert [asdict(ds) for ds in session.datasets] == before
    assert Counter(opened) == Counter(paths)
    assert all(raw_hdf5_open_handle_count(path) == 0 for path in paths)


@pytest.mark.parametrize('is_lapse', [False, True])
def test_lapse_discovery_borrows_but_does_not_close_container(tmp_path, is_lapse):
    path = tmp_path / 'exp_time0_Camera.h5'
    with h5py.File(path, 'w') as f:
        ds = f.create_dataset('Camera', data=np.ones((2, 4, 5), np.uint16))
        ds.attrs.update(_attrs(0, 3 if is_lapse else 1, False))
    with open_raw_hdf5(path) as container:
        if is_lapse:
            borrowed = discover_time_lapse(path, 'Camera', container=container)
            owned = discover_time_lapse(path, 'Camera')
            assert borrowed.anchor == owned.anchor
            assert borrowed.channels == owned.channels
            assert borrowed.anchor_shape == owned.anchor_shape
        else:
            with pytest.raises(NotATimeLapse):
                discover_time_lapse(path, 'Camera', container=container)
        assert container.id.valid
        assert dataset_names(container) == ['Camera']
    assert raw_hdf5_open_handle_count(path) == 0


def test_session_closes_container_when_enumeration_fails_and_retries(tmp_path, monkeypatch):
    raw = tmp_path / 'raw'
    raw.mkdir()
    path = raw / 'scan.h5'
    with h5py.File(path, 'w') as f:
        f.create_dataset('Camera', data=np.ones((4, 5), np.uint16))
    session = ProcessingSession(raw, tmp_path / 'results')

    def inaccessible(container):
        assert container.id.valid
        raise OSError('temporary header failure')

    with monkeypatch.context() as m:
        m.setattr(session_module, 'dataset_names', inaccessible)
        session.refresh()
        assert not session.datasets
        assert raw_hdf5_open_handle_count(path) == 0
    assert session.reconcile_since_refresh()
    assert len(session.datasets) == 1
    assert raw_hdf5_open_handle_count(path) == 0


@pytest.mark.parametrize('fmt', ['tiff', 'tiff-multiseries', 'zarr'])
def test_session_reuses_container_for_other_image_formats(tmp_path, monkeypatch, fmt):
    raw = tmp_path / 'raw'
    raw.mkdir()
    path = raw / ('image.tiff' if fmt.startswith('tiff') else 'image.zarr')
    pixels = np.ones((4, 5), np.uint16)
    if fmt.startswith('tiff'):
        if fmt == 'tiff-multiseries':
            with tifffile.TiffWriter(path) as writer:
                writer.write(pixels)
                writer.write(np.ones((6, 7), np.uint16))
        else:
            tifffile.imwrite(path, pixels)
        original = tifffile.TiffFile.__init__
        opened = []

        def counted(self, *args, **kwargs):
            original(self, *args, **kwargs)
            if Path(self.filehandle.path) == path:
                opened.append(self)

        monkeypatch.setattr(tifffile.TiffFile, '__init__', counted)
    else:
        root = zarr.open_group(str(path), mode='w')
        root.create_array('Camera', data=pixels)
        original = zarr.open
        opened = []

        def counted(store, *args, **kwargs):
            if isinstance(store, (str, Path)) and Path(store) == path:
                opened.append(store)
            return original(store, *args, **kwargs)

        monkeypatch.setattr(zarr, 'open', counted)

    session = ProcessingSession(raw, tmp_path / 'results')
    session.refresh()
    assert len(opened) == 1
    expected_bytes = [pixels.nbytes, 6 * 7 * pixels.dtype.itemsize] if fmt == 'tiff-multiseries' else [pixels.nbytes]
    assert sorted(ds.decoded_bytes for ds in session.datasets) == expected_bytes
    if fmt.startswith('tiff'):
        assert opened[0].filehandle.closed
