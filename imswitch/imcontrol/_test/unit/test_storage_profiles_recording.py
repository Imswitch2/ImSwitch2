"""Recordings and snaps are written with the storage profile the computer chose.

For every built-in profile and every format that can hold it: a short stream
and a snapshot are written through the real ``RecordingManager`` and read back
bit-identical with h5py / zarr / tifffile; the codec found in the file is the
profile's; the file says how it was written (``recording:storage_profile`` and
``recording:storage_written``). A profile that cannot be written is refused
before any file exists, and the existing storer tests (which never name a
profile) pass unchanged: that is the proof that "Default" is what was written
before profiles.
"""
import importlib
import importlib.util
import json
import os
import sys

import h5py
import numpy as np
import pytest
import tifffile
import zarr

from imswitch.imcontrol.model import (
    RecMode, RecordingManager, SaveFormat, SaveMode, storage_profiles as sp,
)
from imswitch.imcontrol.model.Options import Options, RecordingOptions

from ._fake_frame_source import FakeDetector, FakeDetectorsManager

rm_module = importlib.import_module('imswitch.imcontrol.model.managers.RecordingManager')

SHAPE = (6, 8)
FRAMES = 40                     # more than one chunk of the default rule (32)
HAVE_HDF5PLUGIN = importlib.util.find_spec('hdf5plugin') is not None
HAVE_IMAGECODECS = importlib.util.find_spec('imagecodecs') is not None
ZARR3 = int(zarr.__version__.split('.')[0]) >= 3

_EXT = {SaveFormat.HDF5: 'hdf5', SaveFormat.ZARR: 'zarr', SaveFormat.TIFF: 'ome.tiff'}
_HDF5_FILTERS = {1: 'gzip', 2: 'shuffle', 32000: 'lzf', 32015: 'zstd', 32004: 'lz4'}

# (profile, format) -> (codec found in the file, codec the file says it wrote).
# Only what is writable with the packages every installation has.
PLAIN = {
    ('Default', 'HDF5'): ('gzip+shuffle', 'gzip'),
    # the zarr library's own default: Blosc lz4 in zarr 2, zstd in zarr 3
    ('Default', 'ZARR'): ('zstd' if ZARR3 else 'blosc/lz4', None),
    ('Default', 'TIFF'): ('NONE', 'none'),
    ('Uncompressed', 'HDF5'): ('none', 'none'),
    ('Uncompressed', 'ZARR'): ('none', 'none'),
    ('Uncompressed', 'TIFF'): ('NONE', 'none'),
    ('Compatible (gzip)', 'HDF5'): ('gzip+shuffle', 'gzip'),
    ('Compatible (gzip)', 'ZARR'): ('gzip', 'gzip'),
    ('Compatible (gzip)', 'TIFF'): ('ADOBE_DEFLATE', 'deflate'),
    ('Fast (lz4)', 'ZARR'): ('blosc/lz4', 'blosc(lz4)'),
    ('Small (zstd)', 'ZARR'): ('blosc/zstd', 'blosc(zstd)'),
}
PLUGIN = {
    ('Fast (lz4)', 'HDF5'): ('lz4+shuffle', 'lz4'),
    ('Small (zstd)', 'HDF5'): ('zstd+shuffle', 'zstd'),
    ('Small (zstd)', 'TIFF'): ('ZSTD', 'zstd'),
}
plain_cases = [pytest.param(name, fmt, id=f'{name}-{fmt}') for name, fmt in PLAIN]


@pytest.fixture(autouse=True)
def _no_user_profile_file(tmp_path, monkeypatch):
    """Profiles come from the built-ins unless a test writes its own file."""
    monkeypatch.setattr(sp, 'default_user_profiles_path',
                        lambda: str(tmp_path / 'no_user_profiles' / 'storage_profiles.json'))


def _frames(count=FRAMES, seed=1):
    return np.random.default_rng(seed).integers(0, 4096, (count, *SHAPE), dtype=np.uint16)


def _manager(profile=None):
    cam = FakeDetector('CAM', shape=SHAPE)
    rm = RecordingManager(FakeDetectorsManager([cam]))
    if profile is not None:
        rm.setStorageProfile(profile)
    return rm, cam


def _record(qtbot, tmp_path, rm, cam, fmt, frames, saveMode=SaveMode.Disk, name='rec'):
    failures = []
    rm.sigRecordingFailed.connect(failures.append)
    rm.startRecording(detectorNames=['CAM'], recMode=RecMode.SpecFrames,
                      recFrames=len(frames), savename=str(tmp_path / name),
                      saveMode=saveMode, saveFormat=fmt, attrs={'CAM': {}})
    assert rm.waitForAcquisitionStarted(10)
    with cam._lock:
        cam._queue.extend(frames)
    qtbot.waitUntil(rm.shutdownComplete, timeout=15000)
    qtbot.wait(100)
    assert failures == []


def _text(value):
    value = np.asarray(value).reshape(-1)[0] if np.ndim(value) else value
    return value.decode() if isinstance(value, bytes) else str(value)


def _hdf5_codec(dataset):
    plist = dataset.id.get_create_plist()
    names = [_HDF5_FILTERS.get(plist.get_filter(i)[0], str(plist.get_filter(i)[0]))
             for i in range(plist.get_nfilters())]
    codecs = [n for n in names if n != 'shuffle']
    codec = codecs[0] if codecs else 'none'
    return codec + ('+shuffle' if 'shuffle' in names and codecs else '')


def _zarr_codec(array):
    compressor = (array.compressors[0] if array.compressors else None) if ZARR3 else array.compressor
    if compressor is None:
        return 'none'
    if ZARR3:                       # zarr 3 codecs are classes: BloscCodec, GzipCodec, ...
        name = type(compressor).__name__.lower().removesuffix('codec')
        cname = getattr(compressor, 'cname', None)
        return f"blosc/{getattr(cname, 'value', cname)}" if name == 'blosc' else name
    config = compressor.get_config() if hasattr(compressor, 'get_config') else {}
    name = config.get('id', type(compressor).__name__.lower())
    return f"{name}/{config['cname']}" if name == 'blosc' else name


def _read(path, fmt, nameOfFile=None):
    """``(frames, codec found in the file, storage attrs, chunk frames or None)``."""
    if fmt == 'HDF5':
        with h5py.File(path, 'r') as file:
            data = file['CAM/data']
            attrs = {key: _text(data.attrs[key]) for key in
                     ('recording:storage_profile', 'recording:storage_written')}
            return np.asarray(data), _hdf5_codec(data), attrs, data.chunks[0]
    if fmt == 'ZARR':
        array = zarr.open(path, mode='r')['CAM/data']
        attrs = {key: array.attrs[key] for key in
                 ('recording:storage_profile', 'recording:storage_written')}
        return np.asarray(array), _zarr_codec(array), attrs, array.chunks[0]
    with tifffile.TiffFile(path) as tif:
        frames = tif.asarray()
        codec = tif.pages[0].compression.name
        xml = tif.ome_metadata
    import xml.etree.ElementTree as ET
    values = {el.attrib.get('K'): el.text for el in ET.fromstring(xml).iter()
              if el.tag.endswith('}M') or el.tag == 'M'}
    attrs = {key: values[key] for key in
             ('recording:storage_profile', 'recording:storage_written')}
    return frames, codec, attrs, None


def _check_attrs(attrs, profileName, fmt, writtenCodec, chunkFrames):
    profile = sp.resolve_profile(profileName)
    assert sp.StorageProfile.from_dict(json.loads(attrs['recording:storage_profile'])) == profile
    written = json.loads(attrs['recording:storage_written'])
    assert written['profile'] == profileName and written['format'] == fmt
    if writtenCodec is None:                         # the library's own default
        assert written['codec'].startswith('library default')
    else:
        assert written['codec'] == writtenCodec
    if chunkFrames is not None:
        assert written['chunking']['chunk_frames'] == chunkFrames


# -- streams -------------------------------------------------------------------

def _stream_case(qtbot, tmp_path, name, fmt, codec, writtenCodec):
    saveFormat = SaveFormat[fmt]
    rm, cam = _manager(name)
    frames = _frames()
    _record(qtbot, tmp_path, rm, cam, saveFormat, frames)
    path = tmp_path / f'rec_CAM.{_EXT[saveFormat]}'
    data, found, attrs, chunkFrames = _read(str(path), fmt)
    np.testing.assert_array_equal(data, frames)
    assert found == codec
    _check_attrs(attrs, name, fmt, writtenCodec, chunkFrames)


@pytest.mark.parametrize('name, fmt', plain_cases)
def test_stream_is_written_with_the_profile_and_reads_back_identical(
        qtbot, tmp_path, name, fmt):
    codec, writtenCodec = PLAIN[(name, fmt)]
    _stream_case(qtbot, tmp_path, name, fmt, codec, writtenCodec)


@pytest.mark.parametrize('name, fmt', list(PLUGIN))
def test_stream_with_optional_codecs(qtbot, tmp_path, name, fmt):
    pytest.importorskip('hdf5plugin' if fmt == 'HDF5' else 'imagecodecs')
    if fmt == 'HDF5':
        import hdf5plugin  # noqa: F401  (registers the filters for reading)
    codec, writtenCodec = PLUGIN[(name, fmt)]
    _stream_case(qtbot, tmp_path, name, fmt, codec, writtenCodec)


# -- snapshots -----------------------------------------------------------------

def _snap_case(tmp_path, name, fmt, codec, writtenCodec):
    saveFormat = SaveFormat[fmt]
    rm, _cam = _manager(name)
    image = _frames(1)[0]
    [path] = rm.snapImagePrev('CAM', str(tmp_path / 'snap'), saveFormat, image,
                              {'CAM': {}})
    data, found, attrs, chunkFrames = _read(path, fmt)
    np.testing.assert_array_equal(np.squeeze(data), image)
    assert found == codec
    _check_attrs(attrs, name, fmt, writtenCodec, chunkFrames)
    if chunkFrames is not None:
        assert chunkFrames == 1                      # a snapshot: one frame per chunk, as before


@pytest.mark.parametrize('name, fmt', plain_cases)
def test_snapshot_is_written_with_the_profile_and_reads_back_identical(
        tmp_path, name, fmt):
    codec, writtenCodec = PLAIN[(name, fmt)]
    _snap_case(tmp_path, name, fmt, codec, writtenCodec)


@pytest.mark.parametrize('name, fmt', list(PLUGIN))
def test_snapshot_with_optional_codecs(tmp_path, name, fmt):
    pytest.importorskip('hdf5plugin' if fmt == 'HDF5' else 'imagecodecs')
    if fmt == 'HDF5':
        import hdf5plugin  # noqa: F401
    codec, writtenCodec = PLUGIN[(name, fmt)]
    _snap_case(tmp_path, name, fmt, codec, writtenCodec)


# -- Default is what was written before ----------------------------------------

def test_default_hdf5_is_gzip_level_4_shuffled_with_computed_chunks(qtbot, tmp_path):
    rm, cam = _manager()                               # never names a profile
    _record(qtbot, tmp_path, rm, cam, SaveFormat.HDF5, _frames())
    with h5py.File(tmp_path / 'rec_CAM.hdf5', 'r') as file:
        data = file['CAM/data']
        assert (data.compression, data.compression_opts, data.shuffle) == ('gzip', 4, True)
        assert data.chunks == (rm_module._chunkFrames(np.uint16, SHAPE), *SHAPE) == (32, 6, 8)


def test_default_hdf5_snapshot_chunks_are_one_frame(tmp_path):
    rm, _cam = _manager()
    [path] = rm.snapImagePrev('CAM', str(tmp_path / 's'), SaveFormat.HDF5, _frames(1)[0],
                              {'CAM': {}})
    with h5py.File(path, 'r') as file:
        data = file['CAM/data']
        assert (data.compression, data.shuffle, data.chunks) == ('gzip', True, (1, *SHAPE))


def test_default_tiff_stream_is_one_uncompressed_series(qtbot, tmp_path):
    rm, cam = _manager()
    _record(qtbot, tmp_path, rm, cam, SaveFormat.TIFF, _frames(5))
    with tifffile.TiffFile(tmp_path / 'rec_CAM.ome.tiff') as tif:
        assert {page.compression.name for page in tif.pages} == {'NONE'}
        assert tif.series[0].shape == (5, *SHAPE) and len(tif.series) == 1


def test_chunk_rule_of_the_profile_is_the_recorders_rule():
    assert sp.TARGET_CHUNK_BYTES == rm_module.TARGET_CHUNK_BYTES
    assert sp.MAX_CHUNK_FRAMES == rm_module.WRITE_BATCH_FRAMES
    for dtype in (np.uint8, np.uint16, np.float32):
        for shape in [(), (64, 64), (512, 512), (1024, 1024), (2048, 2048), (4, 128, 512, 512),
                      (0, 4), (3, 1, 1)]:
            assert sp.default_chunk_frames(dtype, shape) == rm_module._chunkFrames(dtype, shape)


# -- RAM mode, user profiles, chunk overrides ----------------------------------

def test_hdf5_in_ram_mode_is_uncompressed_and_says_so(qtbot, tmp_path):
    rm, cam = _manager('Compatible (gzip)')
    memory = []
    rm.sigMemoryRecordingAvailable.connect(lambda *args: memory.append(args))
    frames = _frames(10)
    _record(qtbot, tmp_path, rm, cam, SaveFormat.HDF5, frames, saveMode=SaveMode.RAM)
    [(_name, buffer, _path, _saved)] = memory
    with h5py.File(buffer, 'r') as file:
        data = file['CAM/data']
        assert data.compression is None and not data.shuffle
        np.testing.assert_array_equal(np.asarray(data), frames)
        written = json.loads(_text(data.attrs['recording:storage_written']))
        asked = json.loads(_text(data.attrs['recording:storage_profile']))
    assert written['codec'] == 'none (RAM mode)'
    assert asked['codec'] == 'gzip'                   # what was asked for is kept as asked


def test_disk_and_ram_hdf5_is_compressed_in_the_file(qtbot, tmp_path):
    rm, cam = _manager('Compatible (gzip)')
    _record(qtbot, tmp_path, rm, cam, SaveFormat.HDF5, _frames(10), saveMode=SaveMode.DiskAndRAM)
    with h5py.File(tmp_path / 'rec_CAM.hdf5', 'r') as file:
        assert file['CAM/data'].compression == 'gzip'


def _write_user_profiles(tmp_path, monkeypatch, *profiles):
    path = str(tmp_path / 'user_profiles.json')
    sp.save_user_profiles(path, profiles)
    monkeypatch.setattr(sp, 'default_user_profiles_path', lambda: path)


def test_a_user_profile_is_used_by_name(qtbot, tmp_path, monkeypatch):
    _write_user_profiles(tmp_path, monkeypatch,
                         sp.StorageProfile('Lab lzf', 'lzf', chunk_frames=4),
                         sp.StorageProfile('Lab zlib', 'zlib', level=9, chunk_frames=3))
    frames = _frames(10)
    rm, cam = _manager('Lab lzf')
    _record(qtbot, tmp_path, rm, cam, SaveFormat.HDF5, frames, name='h')
    with h5py.File(tmp_path / 'h_CAM.hdf5', 'r') as file:
        data = file['CAM/data']
        assert (data.compression, data.chunks) == ('lzf', (4, *SHAPE))
        np.testing.assert_array_equal(np.asarray(data), frames)
        assert json.loads(_text(data.attrs['recording:storage_written']))[
            'chunking']['chunk_frames'] == 4
    rm.setStorageProfile('Lab zlib')
    if ZARR3:                       # zarr 3 has no zlib codec: refused, never written as gzip
        with pytest.raises(sp.StorageRefusedError, match='zarr 3 has no zlib codec'):
            _record(qtbot, tmp_path, rm, cam, SaveFormat.ZARR, frames, name='z')
    else:
        _record(qtbot, tmp_path, rm, cam, SaveFormat.ZARR, frames, name='z')
        array = zarr.open(str(tmp_path / 'z_CAM.zarr'), mode='r')['CAM/data']
        assert array.chunks == (3, *SHAPE) and _zarr_codec(array) == 'zlib'
        np.testing.assert_array_equal(np.asarray(array), frames)
    rm.setStorageProfile('Lab zlib')
    _record(qtbot, tmp_path, rm, cam, SaveFormat.TIFF, frames, name='t')
    with tifffile.TiffFile(tmp_path / 't_CAM.ome.tiff') as tif:
        assert tif.pages[0].compression.name == 'ADOBE_DEFLATE'
        np.testing.assert_array_equal(tif.asarray(), frames)


def test_profile_is_adopted_by_the_next_recording_not_the_running_one(qtbot, tmp_path):
    rm, cam = _manager('Uncompressed')
    _record(qtbot, tmp_path, rm, cam, SaveFormat.HDF5, _frames(5), name='a')
    rm.setStorageProfile('Compatible (gzip)')
    _record(qtbot, tmp_path, rm, cam, SaveFormat.HDF5, _frames(5), name='b')
    with h5py.File(tmp_path / 'a_CAM.hdf5', 'r') as a, h5py.File(tmp_path / 'b_CAM.hdf5', 'r') as b:
        assert (a['CAM/data'].compression, b['CAM/data'].compression) == (None, 'gzip')


def test_setting_an_empty_name_means_default():
    rm, _cam = _manager('Uncompressed')
    assert rm.storageProfileName == 'Uncompressed'
    rm.setStorageProfile('')
    assert rm.storageProfileName == 'Default'
    rm.setStorageProfile(None)
    assert rm.storageProfileName == 'Default'


# -- refusals: before anything exists ------------------------------------------

def _no_files(tmp_path):
    return sorted(p.name for p in tmp_path.iterdir() if p.name != 'no_user_profiles')


def test_a_missing_hdf5_plugin_refuses_the_recording_before_a_file_exists(
        qtbot, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'hdf5plugin', None)
    rm, cam = _manager('Fast (lz4)')
    with pytest.raises(RuntimeError, match=r"'Fast \(lz4\)'.*hdf5plugin.*pip install hdf5plugin.*\. Choose another storage profile"):
        rm.startRecording(detectorNames=['CAM'], recMode=RecMode.UntilStop,
                          savename=str(tmp_path / 'rec'), saveMode=SaveMode.Disk,
                          saveFormat=SaveFormat.HDF5, attrs={'CAM': {}})
    assert _no_files(tmp_path) == []
    assert rm.shutdownComplete()
    # the refusal left the manager usable: nothing armed, no ticket held
    rm.setStorageProfile('Default')
    _record(qtbot, tmp_path, rm, cam, SaveFormat.HDF5, _frames(5))
    assert _no_files(tmp_path) == ['rec_CAM.hdf5']


def test_a_missing_imagecodecs_refuses_the_tiff_snap_before_a_file_exists(
        tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'imagecodecs', None)
    rm, _cam = _manager('Small (zstd)')
    with pytest.raises(RuntimeError, match='imagecodecs'):
        rm.snapImagePrev('CAM', str(tmp_path / 's'), SaveFormat.TIFF, _frames(1)[0],
                         {'CAM': {}})
    assert _no_files(tmp_path) == []


def test_a_codec_the_format_cannot_hold_refuses_the_recording(qtbot, tmp_path):
    rm, cam = _manager('Fast (lz4)')                  # TIFF has no LZ4
    with pytest.raises(RuntimeError, match='TIFF has no LZ4'):
        rm.startRecording(detectorNames=['CAM'], recMode=RecMode.UntilStop,
                          savename=str(tmp_path / 'rec'), saveMode=SaveMode.Disk,
                          saveFormat=SaveFormat.TIFF, attrs={'CAM': {}})
    assert _no_files(tmp_path) == []


def test_an_unknown_profile_name_refuses_and_lists_the_known_ones(tmp_path):
    rm, _cam = _manager('Deleted profile')
    with pytest.raises(RuntimeError, match=r"no storage profile called 'Deleted profile'.*Compatible"):
        rm.startRecording(detectorNames=['CAM'], recMode=RecMode.UntilStop,
                          savename=str(tmp_path / 'rec'), saveMode=SaveMode.Disk,
                          saveFormat=SaveFormat.HDF5, attrs={'CAM': {}})
    assert _no_files(tmp_path) == []


def test_snap_is_refused_before_any_detector_is_armed(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'hdf5plugin', None)

    class _Detectors:
        def acquire(self, *args, **kwargs):
            raise AssertionError('a detector was armed for a snap that must be refused')

        def __getitem__(self, name):
            raise AssertionError('a detector was read')

    rm = RecordingManager(_Detectors())
    rm.setStorageProfile('Small (zstd)')
    with pytest.raises(RuntimeError, match='hdf5plugin'):
        rm.snap(['CAM'], str(tmp_path / 's'), SaveMode.Disk, SaveFormat.HDF5, {})


def test_a_snap_kept_only_in_memory_needs_no_profile(monkeypatch):
    """No file is written, so an unusable profile has nothing to refuse."""
    monkeypatch.setitem(sys.modules, 'hdf5plugin', None)
    rm, cam = _manager('Small (zstd)')
    assert rm.resolveStorageProfile(SaveFormat.HDF5, SaveMode.RAM).name == 'Small (zstd)'


# -- the option ----------------------------------------------------------------

def test_the_option_defaults_to_default_and_old_option_files_still_load():
    assert RecordingOptions().storageProfile == 'Default'
    old = '{"setupFileName": "x.json", "recording": {"outputFolder": "/r", ' \
          '"includeDateInOutputFolder": false}}'
    options = Options.from_json(old, infer_missing=True)
    assert options.recording.storageProfile == 'Default'
    assert options.recording.outputFolder == '/r'


def test_the_option_round_trips_through_the_options_file():
    options = Options(setupFileName='x.json',
                      recording=RecordingOptions(storageProfile='Lab zstd'))
    assert Options.from_json(options.to_json(), infer_missing=True).recording.storageProfile \
        == 'Lab zstd'


def test_unnamed_storers_use_default():
    storer = rm_module.HDF5Storer('x', FakeDetectorsManager([]))
    assert storer.profile is sp.DEFAULT_PROFILE
    chosen = sp.builtin_profile('Uncompressed')
    assert rm_module.ZarrStorer('x', FakeDetectorsManager([]), profile=chosen).profile is chosen
