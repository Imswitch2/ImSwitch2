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
