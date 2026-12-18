"""Phase 3: OME-NGFF (Zarr) storer -- multiscales metadata, flat chunk keys,
and that the legacy ``data`` array name (reader contract) is preserved."""
import json
import os
import re

import numpy as np
import pytest
import zarr

from imswitch.imcontrol.model.managers.RecordingManager import SaveMode, ZarrStorer
from imswitch.imcontrol.model.managers.recording_metadata import (
    MODE_SCAN, MODE_SNAP, MODE_TIMELAPSE, build_ome_image_meta,
)


class _StubDetector:
    dtype = np.dtype(np.uint16)
    pixelSizeUm = [1.0, 0.2, 0.1]


class _StubDetectorManager:
    def __getitem__(self, name):
        return _StubDetector()


@pytest.fixture
def detman():
    return _StubDetectorManager()


def _multiscales(group):
    return dict(group.attrs)['ome']['multiscales'][0]


def _zarr_json(path):
    with open(path, encoding='utf-8') as handle:
        return json.load(handle)


def test_snap_writes_ngff_multiscales(detman, tmp_path):
    storer = ZarrStorer(str(tmp_path / 'snap'), detman)
    storer.omeMeta = {'Cam': build_ome_image_meta(
        'Cam', MODE_SNAP, 1, pixel_size_yx_um=(0.2, 0.1), dtype=np.uint16)}
    img = np.random.randint(1, 4096, (48, 32), np.uint16)
    storer.snap({'Cam': img})

    zp = str(tmp_path / 'snap.zarr')
    g = zarr.open(zp, mode='r')['Cam']
    # standard OME-NGFF: multiscales pointing at the (preserved) data array
    ms = _multiscales(g)
    assert [a['name'] for a in ms['axes']] == ['t', 'y', 'x']      # 2D snap padded to 3D
    assert ms['datasets'][0]['path'] == 'data'
    assert ms['datasets'][0]['coordinateTransformations'][0]['scale'] == [1.0, 0.2, 0.1]
    assert _zarr_json(os.path.join(zp, 'Cam', 'data', 'zarr.json'))['dimension_names'] == [
        't', 'y', 'x']
    # the root is a bioformats2raw collection that lists the detector group
    root = zarr.open(zp, mode='r')
    assert dict(root.attrs)['ome'] == {'version': '0.5', 'bioformats2raw.layout': 3}
    assert dict(root['OME'].attrs)['ome'] == {'version': '0.5', 'series': ['Cam']}
    # legacy reader contract: the image array is still named 'data', shape (1,Y,X)
    assert 'data' in g and g['data'].shape == (1, 48, 32)
    np.testing.assert_array_equal(np.asarray(g['data'])[0], img)


def test_streaming_ngff_and_flat_chunk_keys(detman, tmp_path):
    path = str(tmp_path / 'rec.zarr')
    storer = ZarrStorer(str(tmp_path / 'rec'), detman)
    storer.omeMeta = {'Cam': build_ome_image_meta(
        'Cam', MODE_TIMELAPSE, 2, pixel_size_yx_um=(0.2, 0.1),
        t_interval_s=0.05, dtype=np.uint16)}
    storer.openStream({'Cam': path}, ['Cam'], {'Cam': (48, 32)}, {'Cam': {}},
                      singleMultiDetectorFile=False, singleLapseFile=False,
                      saveMode=SaveMode.Disk)
    for _ in range(4):
        storer.writeFrames('Cam', np.random.randint(1, 4096, (8, 48, 32), np.uint16))
    storer.finalizeStream({'Cam': 32}, {'Cam': path}, None, SaveMode.Disk)

    g = zarr.open(path, mode='r')['Cam']
    ms = _multiscales(g)
    assert [a['name'] for a in ms['axes']] == ['t', 'y', 'x']
    assert ms['datasets'][0]['coordinateTransformations'][0]['scale'] == [0.05, 0.2, 0.1]
    assert g['data'].shape == (32, 48, 32)
    assert _zarr_json(os.path.join(path, 'Cam', 'data', 'zarr.json'))['dimension_names'] == [
        't', 'y', 'x']

    # flat v2-style chunk keys (0.0.0), not nested v3 c/0/0/0 folders
    data_dir = os.path.join(path, 'Cam', 'data')
    chunk_keys = [os.path.relpath(os.path.join(dp, f), data_dir)
                  for dp, _, fs in os.walk(data_dir) for f in fs if f != 'zarr.json']
    assert chunk_keys, 'expected chunk files'
    assert not any(k.startswith('c' + os.sep) for k in chunk_keys), chunk_keys
    assert all('.' in os.path.basename(k) for k in chunk_keys), chunk_keys


def test_zstack_ngff_dimension_names_and_scale(detman, tmp_path):
    path = str(tmp_path / 'z.zarr')
    storer = ZarrStorer(str(tmp_path / 'z'), detman)
    storer.omeMeta = {'Cam': build_ome_image_meta(
        'Cam', MODE_SCAN, 4, scan_dims=(32, 32, 4),
        pixel_size_yx_um=(0.2, 0.1), z_step_um=0.7, dtype=np.uint16)}
    storer.openStream({'Cam': path}, ['Cam'], {'Cam': (48, 32)}, {'Cam': {}},
                      singleMultiDetectorFile=False, singleLapseFile=False,
                      saveMode=SaveMode.Disk)
    storer.writeFrames('Cam', np.random.randint(1, 4096, (4, 48, 32), np.uint16))
    storer.finalizeStream({'Cam': 4}, {'Cam': path}, None, SaveMode.Disk)

    g = zarr.open(path, mode='r')['Cam']
    ms = _multiscales(g)
    assert [a['name'] for a in ms['axes']] == ['z', 'y', 'x']
    assert ms['datasets'][0]['coordinateTransformations'][0]['scale'] == [0.7, 0.2, 0.1]
    assert g['data'].attrs['axes'] == ['Z', 'Y', 'X']
    assert _zarr_json(os.path.join(path, 'Cam', 'data', 'zarr.json'))['dimension_names'] == [
        'z', 'y', 'x']


def test_a_time_axis_without_a_known_interval_is_marked_as_such(detman, tmp_path):
    """NGFF's scale of 1.0 for ``t`` cannot say "unknown"; the marker does,
    so ImProcess does not write the 1.0 back as one second."""
    storer = ZarrStorer(str(tmp_path / 'snap'), detman)
    storer.omeMeta = {'Cam': build_ome_image_meta(
        'Cam', MODE_SNAP, 1, pixel_size_yx_um=(0.2, 0.1), dtype=np.uint16)}
    storer.snap({'Cam': np.ones((48, 32), np.uint16)})
    wrapped = zarr.open(str(tmp_path / 'snap.zarr'), mode='r')['Cam']
    assert [a['name'] for a in _multiscales(wrapped)['axes']] == ['t', 'y', 'x']
    assert dict(wrapped.attrs)['time_interval_known'] is False

    for name, mode, kwargs in (
            ('lapse', MODE_TIMELAPSE, {'t_interval_s': 0.05}),              # a stated interval
            ('z', MODE_SCAN, {'scan_dims': (32, 32, 4), 'z_step_um': 0.7})):  # no t axis
        path = str(tmp_path / f'{name}.zarr')
        storer = ZarrStorer(str(tmp_path / name), detman)
        storer.omeMeta = {'Cam': build_ome_image_meta(
            'Cam', mode, 4, pixel_size_yx_um=(0.2, 0.1), dtype=np.uint16, **kwargs)}
        storer.openStream({'Cam': path}, ['Cam'], {'Cam': (48, 32)}, {'Cam': {}},
                          singleMultiDetectorFile=False, singleLapseFile=False,
                          saveMode=SaveMode.Disk)
        storer.writeFrames('Cam', np.ones((4, 48, 32), np.uint16))
        storer.finalizeStream({'Cam': 4}, {'Cam': path}, None, SaveMode.Disk)
        assert 'time_interval_known' not in dict(zarr.open(path, mode='r')['Cam'].attrs), name


# ---- the store as an OME-Zarr collection -----------------------------------

def _stream(storer, path, names, *, shared_lapse=False, single_file=True, frames=2):
    storer.openStream({n: path for n in names}, list(names),
                      {n: (6, 5) for n in names}, {n: {} for n in names},
                      singleMultiDetectorFile=single_file,
                      singleLapseFile=shared_lapse, saveMode=SaveMode.Disk)
    for n in names:
        storer.writeFrames(n, np.ones((frames, 6, 5), np.uint16))
    return storer


def _collection(path):
    root = zarr.open(path, mode='r')
    return dict(root.attrs)['ome'], dict(root['OME'].attrs)['ome']


def _ome_xml(path):
    with open(os.path.join(path, 'OME', 'METADATA.ome.xml'), encoding='utf-8') as handle:
        return handle.read()


def _lapse_storer(detman, path, names=('Cam',)):
    storer = ZarrStorer(path, detman)
    storer.omeMeta = {n: build_ome_image_meta(
        n, MODE_TIMELAPSE, 2, pixel_size_yx_um=(0.2, 0.1), dtype=np.uint16)
        for n in names}
    return storer


def test_a_recorded_store_is_a_valid_ome_zarr_collection_of_its_detectors(
        detman, tmp_path):
    path = str(tmp_path / 'two.zarr')
    names = ('Cam A', 'Cam B')
    storer = _stream(_lapse_storer(detman, path, names), path, names)
    storer.finalizeStream({n: 2 for n in names}, {n: path for n in names},
                          None, SaveMode.Disk)

    root, listing = _collection(path)
    assert root == {'version': '0.5', 'bioformats2raw.layout': 3}
    assert listing == {'version': '0.5', 'series': ['Cam A', 'Cam B']}

    yaozarrs = pytest.importorskip(
        'yaozarrs', reason='yaozarrs is needed to validate OME-Zarr')
    yaozarrs.validate_zarr_store(path)
    for name in names:
        yaozarrs.validate_zarr_store(os.path.join(path, name))


def test_the_store_holds_one_ome_xml_image_per_series_entry_in_order(
        detman, tmp_path):
    path = str(tmp_path / 'two.zarr')
    names = ('Cam A', 'Cam B')
    storer = _stream(_lapse_storer(detman, path, names), path, names, frames=3)
    storer.finalizeStream({n: 3 for n in names}, {n: path for n in names},
                          None, SaveMode.Disk)

    xml = _ome_xml(path)
    assert 'TiffData' not in xml and '<MetadataOnly' in xml
    assert re.findall(r'<Image ID="Image:(\d)" Name="([^"]+)"', xml) == [
        ('0', 'Cam A'), ('1', 'Cam B')]
    assert xml.count('SizeT="3"') == 2
    ome_types = pytest.importorskip(
        'ome_types', reason='ome-types is needed to validate OME-XML')
    ome_types.validate_xml(xml)


def test_a_single_file_lapse_lists_every_timepoint_and_stays_valid(
        detman, tmp_path):
    path = str(tmp_path / 'lapse.zarr')
    for _ in range(3):
        storer = _stream(_lapse_storer(detman, path), path, ('Cam',),
                         shared_lapse=True)
        storer.finalizeStream({'Cam': 2}, {'Cam': path}, None, SaveMode.Disk)

    _root, listing = _collection(path)
    assert listing['series'] == ['scan0/Cam', 'scan1/Cam', 'scan2/Cam']
    assert _ome_xml(path).count('<Image ') == 3
    yaozarrs = pytest.importorskip(
        'yaozarrs', reason='yaozarrs is needed to validate OME-Zarr')
    yaozarrs.validate_zarr_store(path)
    ome_types = pytest.importorskip(
        'ome_types', reason='ome-types is needed to validate OME-XML')
    ome_types.validate_xml(_ome_xml(path))


def test_an_unfinished_image_is_not_listed(detman, tmp_path):
    """The series is written when an image is complete: a store that is
    still being written, or a timepoint that is aborted, lists nothing."""
    path = str(tmp_path / 'lapse.zarr')
    done = _stream(_lapse_storer(detman, path), path, ('Cam',), shared_lapse=True)
    done.finalizeStream({'Cam': 2}, {'Cam': path}, None, SaveMode.Disk)

    running = _stream(_lapse_storer(detman, path), path, ('Cam',), shared_lapse=True)
    assert _collection(path)[1]['series'] == ['scan0/Cam']
    running.abortStream({'Cam': path}, {'Cam': path}, SaveMode.Disk)

    assert _collection(path)[1]['series'] == ['scan0/Cam']
    assert _ome_xml(path).count('<Image ') == 1
    assert sorted(zarr.open(path, mode='r').keys()) == ['OME', 'scan0']


def test_a_store_with_the_old_series_shape_is_carried_over_when_appended_to(
        detman, tmp_path):
    """Before, the root held ``ome.series = [{"path": ...}]``. A lapse that
    goes on in such a store ends up with one list of path strings."""
    path = str(tmp_path / 'lapse.zarr')
    first = _stream(_lapse_storer(detman, path), path, ('Cam',), shared_lapse=True)
    first.finalizeStream({'Cam': 2}, {'Cam': path}, None, SaveMode.Disk)
    root = zarr.open(path, mode='r+')
    del root['OME']
    root.attrs['ome'] = {'version': '0.5', 'series': [{'path': 'scan0/Cam'}]}

    second = _stream(_lapse_storer(detman, path), path, ('Cam',), shared_lapse=True)
    second.finalizeStream({'Cam': 2}, {'Cam': path}, None, SaveMode.Disk)

    root, listing = _collection(path)
    assert root == {'version': '0.5', 'bioformats2raw.layout': 3}
    assert listing['series'] == ['scan0/Cam', 'scan1/Cam']
    # The first timepoint has no OME-XML, so the store gets no document
    # rather than one whose images do not match the series.
    assert not os.path.exists(os.path.join(path, 'OME', 'METADATA.ome.xml'))


def test_readers_do_not_take_the_collection_group_for_a_detector(detman, tmp_path):
    from imswitch.imcommon.model.zarr_compat import (
        data_group_names, is_ome_collection_group,
    )
    from imswitch.improcess.model.image_sources import dataset_names

    storer = ZarrStorer(str(tmp_path / 'snap'), detman)
    storer.omeMeta = {'Cam': build_ome_image_meta(
        'Cam', MODE_SNAP, 1, pixel_size_yx_um=(0.2, 0.1), dtype=np.uint16)}
    storer.snap({'Cam': np.ones((6, 5), np.uint16)})
    root = zarr.open(str(tmp_path / 'snap.zarr'), mode='r')

    assert sorted(root.keys()) == ['Cam', 'OME']
    assert data_group_names(root) == ['Cam']
    assert dataset_names(root) == ['Cam']

    # A group that is merely called OME in a store without the marker is data.
    plain = zarr.open_group(str(tmp_path / 'plain.zarr'), mode='w')
    plain.create_group('OME')
    assert not is_ome_collection_group(plain, 'OME')
    assert data_group_names(plain) == ['OME']


def test_a_store_above_the_image_cap_stops_rewriting_the_xml_and_warns_once(
        detman, tmp_path, monkeypatch, caplog):
    """Every rewrite reads and merges the whole document on the writer
    thread; past the cap the series and per-image metadata keep growing."""
    monkeypatch.setattr(ZarrStorer, 'OME_XML_MAX_IMAGES', 2)
    path = str(tmp_path / 'lapse.zarr')
    with caplog.at_level('WARNING'):
        for _ in range(4):
            storer = _stream(_lapse_storer(detman, path), path, ('Cam',),
                             shared_lapse=True)
            storer.finalizeStream({'Cam': 2}, {'Cam': path}, None, SaveMode.Disk)

    assert _collection(path)[1]['series'] == [f'scan{i}/Cam' for i in range(4)]
    assert _ome_xml(path).count('<Image ') == 2
    capped = [r for r in caplog.records if 'is no longer updated' in r.getMessage()]
    assert len(capped) == 1
    assert 'ome' in dict(zarr.open(path, mode='r')['scan3']['Cam'].attrs)


def test_collection_metadata_can_never_fail_a_recording(
        detman, tmp_path, monkeypatch, caplog):
    path = str(tmp_path / 'one.zarr')
    storer = _stream(_lapse_storer(detman, path), path, ('Cam',))

    def broken(*args, **kwargs):
        raise RuntimeError('boom')
    monkeypatch.setattr(storer, '_publish_collection', broken)
    with caplog.at_level('WARNING'):
        storer.finalizeStream({'Cam': 2}, {'Cam': path}, None, SaveMode.Disk)

    assert any('collection metadata not written' in r.getMessage()
               for r in caplog.records)
    assert zarr.open(path, mode='r')['Cam']['data'].shape[0] == 2


@pytest.mark.parametrize('name', ['OME', 'ome', 'Ome'])
def test_a_detector_named_like_the_collection_group_is_refused_with_a_reason(
        detman, tmp_path, name):
    path = str(tmp_path / 'clash.zarr')
    storer = _lapse_storer(detman, path, (name,))
    with pytest.raises(ValueError, match=rf"'{name}'.*collide.*OME"):
        _stream(storer, path, (name,))
    assert not os.path.exists(path)


def test_a_detector_named_ome_is_fine_inside_a_single_file_lapse(detman, tmp_path):
    path = str(tmp_path / 'lapse.zarr')
    storer = _stream(_lapse_storer(detman, path, ('OME',)), path, ('OME',),
                     shared_lapse=True)
    storer.finalizeStream({'OME': 2}, {'OME': path}, None, SaveMode.Disk)
    assert _collection(path)[1]['series'] == ['scan0/OME']
