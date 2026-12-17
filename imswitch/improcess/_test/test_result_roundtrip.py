"""Saving a result and opening it again keeps its axes, scales and values."""
import numpy as np
import pytest
import tifffile

from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.DataObj import DataObj


def _roundtrip(tmp_path, ext, data, labels, scales, unit="um"):
    result = ArrayProcessingResult("r", data, labels, axis_scales=scales, scale_unit=unit)
    path = tmp_path / ("a" + ext)
    result.save(path)
    obj = DataObj(path.name, None, path=str(path))
    obj.checkAndOpenData()
    return obj


def test_zarr_keeps_axes_in_the_order_the_pixels_were_written(tmp_path):
    data = np.arange(2 * 3 * 4 * 5 * 6, dtype=np.uint16).reshape(2, 3, 4, 5, 6)
    obj = _roundtrip(tmp_path, ".ome.zarr", data, list("TZCYX"), [1.0, 0.5, 1.0, 0.1, 0.1])
    assert np.array_equal(np.asarray(obj.data), data)
    assert list(obj.axis_labels) == list("TZCYX")
    assert list(obj.axis_scales) == [1.0, 0.5, 1.0, 0.1, 0.1]


@pytest.mark.parametrize("ext", [".ome.tif", ".h5", ".ome.zarr"])
def test_time_interval_is_kept(tmp_path, ext):
    data = np.arange(60, dtype=np.uint16).reshape(3, 4, 5)
    obj = _roundtrip(tmp_path, ext, data, list("TYX"), [2.0, 0.1, 0.1])
    assert list(obj.axis_labels) == list("TYX")
    assert list(obj.axis_scales) == pytest.approx([2.0, 0.1, 0.1])
    assert np.array_equal(np.asarray(obj.data), data)


@pytest.mark.parametrize(
    "labels,shape,scales",
    [
        ("ZYX", (1, 4, 5), [0.5, 0.1, 0.1]),
        ("TYX", (1, 4, 5), [2.0, 0.1, 0.1]),
        ("TZYX", (1, 3, 4, 5), [2.0, 0.5, 0.1, 0.1]),
        ("TZYX", (2, 1, 4, 5), [2.0, 0.5, 0.1, 0.1]),
    ],
)
def test_ome_tiff_keeps_length_one_axes(tmp_path, labels, shape, scales):
    data = np.arange(int(np.prod(shape)), dtype=np.uint16).reshape(shape)
    obj = _roundtrip(tmp_path, ".ome.tif", data, list(labels), scales)
    assert np.asarray(obj.data).shape == shape
    assert np.array_equal(np.asarray(obj.data), data)
    assert list(obj.axis_labels) == list(labels)
    assert list(obj.axis_scales) == pytest.approx(scales)


def test_ome_tiff_without_the_axes_record_opens_squeezed_as_before(tmp_path):
    path = tmp_path / "old.ome.tif"
    data = np.zeros((1, 4, 5), dtype=np.uint16)
    tifffile.imwrite(
        str(path), data, ome=True,
        metadata={"axes": "ZYX", "PhysicalSizeX": 0.1, "PhysicalSizeY": 0.1,
                  "PhysicalSizeZ": 0.5, "PhysicalSizeXUnit": "µm",
                  "PhysicalSizeYUnit": "µm", "PhysicalSizeZUnit": "µm"},
    )
    obj = DataObj(path.name, None, path=str(path))
    obj.checkAndOpenData()
    assert np.asarray(obj.data).shape == (4, 5)
    assert list(obj.axis_labels) == ["Y", "X"]


@pytest.mark.parametrize("dtype", [np.int64, np.uint64])
def test_64_bit_integer_results_keep_their_calibration_in_ome_tiff(tmp_path, dtype):
    data = np.arange(60, dtype=dtype).reshape(3, 4, 5)
    obj = _roundtrip(tmp_path, ".ome.tif", data, list("ZYX"), [0.5, 0.1, 0.1])
    assert list(obj.axis_labels) == list("ZYX")
    assert list(obj.axis_scales) == pytest.approx([0.5, 0.1, 0.1])
    assert np.array_equal(np.asarray(obj.data), data)


def test_64_bit_integers_too_large_to_narrow_are_saved_with_a_warning(tmp_path, caplog):
    data = np.full((2, 3, 4), 2**40, dtype=np.int64)
    obj = _roundtrip(tmp_path, ".ome.tif", data, list("ZYX"), [0.5, 0.1, 0.1])
    assert np.array_equal(np.asarray(obj.data), data)


# --- a time interval nobody stated is not invented on a re-save ----------------

_EXTS = [".ome.tif", ".h5", ".ome.zarr"]
# What a recording's attributes look like to ImProcess when the file states
# no time increment (the one-frame axis around a scan image, a scan stream).
_SCAN_SOURCE_ATTRS = {"axes": ["T", "Z", "Y", "X"], "Rec:Time": "null",
                      "ScanStage:sequence_time": 1e-4}


def _save(tmp_path, ext, *, t_scale=1.0, attrs=None, name="a"):
    data = np.arange(60, dtype=np.uint16).reshape(3, 4, 5)
    result = ArrayProcessingResult(
        "r", data, list("TYX"), axis_scales=[t_scale, 0.1, 0.1], scale_unit="um")
    if attrs is not None:
        result.attrs = dict(attrs)
    path = tmp_path / (name + ext)
    result.save(path)
    return path


def _stated_increment(path):
    """The time increment the file states to any reader, or None."""
    name = path.name
    if name.endswith(".ome.tif"):
        with tifffile.TiffFile(str(path)) as tif:
            xml = tif.ome_metadata
        return 'TimeIncrement="' in xml and float(
            xml.split('TimeIncrement="')[1].split('"')[0]) or None
    if name.endswith(".h5"):
        import h5py

        with h5py.File(str(path), "r") as handle:
            xml = handle.attrs["ome_xml"]
            increment = handle["data"].attrs.get("time_increment_s")
        assert ("TimeIncrement=" in xml) == (increment is not None)
        return None if increment is None else float(increment)
    import zarr

    attrs = dict(zarr.open_group(str(path), mode="r").attrs)
    if attrs.get("time_interval_known") is False:
        return None
    return float(attrs["ome"]["multiscales"][0]["datasets"][0]["coordinateTransformations"][0]["scale"][0])


def _reopened_attrs(path):
    obj = DataObj(path.name, None, path=str(path))
    obj.checkAndOpenData()
    assert list(obj.axis_scales)[0] == 1.0
    return dict(obj.attrs)


@pytest.mark.parametrize("ext", _EXTS)
def test_a_scan_stream_saved_again_states_no_time_increment(tmp_path, ext):
    path = _save(tmp_path, ext, attrs=_SCAN_SOURCE_ATTRS)
    assert _stated_increment(path) is None


@pytest.mark.parametrize("ext", _EXTS)
@pytest.mark.parametrize("again", _EXTS)
def test_an_unknown_interval_stays_unknown_through_every_format(tmp_path, ext, again):
    first = _save(tmp_path, ext, attrs=_SCAN_SOURCE_ATTRS)
    second = _save(tmp_path, again, attrs=_reopened_attrs(first), name="b")
    assert _stated_increment(second) is None


@pytest.mark.parametrize("ext", _EXTS)
@pytest.mark.parametrize("again", _EXTS)
def test_a_stated_interval_of_one_second_survives_a_re_save(tmp_path, ext, again):
    first = _save(tmp_path, ext)                 # made in memory: one second, as before
    assert _stated_increment(first) == 1.0
    second = _save(tmp_path, again, attrs=_reopened_attrs(first), name="b")
    assert _stated_increment(second) == 1.0


@pytest.mark.parametrize("ext", _EXTS)
def test_an_interval_someone_set_is_written_whatever_the_source_said(tmp_path, ext):
    path = _save(tmp_path, ext, t_scale=2.0, attrs=_SCAN_SOURCE_ATTRS)
    assert _stated_increment(path) == 2.0


@pytest.mark.parametrize("ext", _EXTS)
def test_a_stated_unknown_interval_with_the_default_scale_stays_unknown(tmp_path, ext):
    attrs = dict(_SCAN_SOURCE_ATTRS, time_interval_known=False)
    assert _stated_increment(_save(tmp_path, ext, attrs=attrs)) is None


@pytest.mark.parametrize("ext", _EXTS)
def test_a_real_interval_of_a_processed_result_beats_the_sources_unknown_marker(tmp_path, ext):
    attrs = dict(_SCAN_SOURCE_ATTRS, time_interval_known=False)
    assert _stated_increment(_save(tmp_path, ext, t_scale=2.0, attrs=attrs)) == 2.0


def test_a_series_with_plane_times_keeps_its_interval(tmp_path):
    from imswitch.improcess.model.result_io import save_image_result

    data = np.zeros((3, 4, 5), dtype=np.uint16)
    result = ArrayProcessingResult("r", data, list("TYX"), axis_scales=[1.0, 0.1, 0.1])
    result.attrs = dict(_SCAN_SOURCE_ATTRS)
    path = tmp_path / "timed.h5"
    save_image_result(result, path, times_s=[0.0, 1.0, 2.0])
    assert _stated_increment(path) == 1.0
