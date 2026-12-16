"""Phase 4 tests: napari-storm (Picasso) HDF5 export contract."""

from __future__ import annotations

import numpy as np
import pytest

from imswitch.improcess.analysis.smlm_export import (
    export_picasso_hdf5,
    read_picasso_hdf5,
    to_picasso_recarray,
)
from imswitch.improcess.model.localization_result import LocalizationResult
from imswitch.improcess.model.localization_schema import localizations_from_columns


def _result(count=6, with_z=False, pixel_size_nm=100.0):
    rng = np.random.default_rng(3)
    columns = {
        "frame": np.arange(count),
        "x_nm": rng.uniform(0, 5000, count),
        "y_nm": rng.uniform(0, 5000, count),
        "sigma_x_nm": np.full(count, 130.0),
        "sigma_y_nm": np.full(count, 140.0),
        "photons": rng.uniform(500, 1500, count),
    }
    if with_z:
        columns["z_nm"] = rng.uniform(-400, 400, count)
        columns["sigma_z_nm"] = np.full(count, 300.0)
    locs = localizations_from_columns(columns)
    return LocalizationResult(
        "storm", locs, pixel_size_nm=pixel_size_nm,
        dims="3D" if with_z else "2D", source_shape=(64, 64),
    )


def test_picasso_recarray_2d_fields_and_units():
    result = _result(pixel_size_nm=100.0)
    recs = to_picasso_recarray(result)
    # napari-storm reads these field names by attribute.
    assert set(recs.dtype.names) == {
        "frame", "x", "y", "photons", "sx", "sy", "lpx", "lpy",
    }
    # x/y are pixels = nm / pixel_size.
    np.testing.assert_allclose(recs.x, result.locs.x_nm / 100.0, rtol=1e-5)
    # Picasso keeps PSF width and localization precision apart, and so do we:
    # sx is the width, lpx the precision. Writing the width into lpx (as this
    # once did) makes every consumer read a spot size as a position error.
    np.testing.assert_allclose(recs.sx, result.locs.sigma_x_nm / 100.0, rtol=1e-5)
    np.testing.assert_allclose(recs.lpx, result.locs.lp_x_nm / 100.0, rtol=1e-5)


def test_picasso_recarray_3d_has_z_in_nm():
    result = _result(with_z=True, pixel_size_nm=100.0)
    recs = to_picasso_recarray(result)
    assert "z" in recs.dtype.names
    assert "lpz" in recs.dtype.names
    # z is stored in nm (napari-storm divides by pixel size on read).
    np.testing.assert_allclose(recs.z, result.locs.z_nm, rtol=1e-5)


def test_export_writes_locs_dataset_and_yaml(tmp_path):
    result = _result()
    path = export_picasso_hdf5(result, tmp_path / "out.hdf5")
    assert path.exists()
    assert path.with_suffix(".yaml").exists()

    import h5py

    with h5py.File(str(path), "r") as h5:
        assert "locs" in h5
        assert h5["locs"].attrs["pixelsize_nm"] == pytest.approx(100.0)
        assert bool(h5["locs"].attrs["zdim_present"]) is False


def test_export_forces_hdf5_suffix(tmp_path):
    result = _result()
    path = export_picasso_hdf5(result, tmp_path / "noext")
    assert path.suffix == ".hdf5"


def test_export_roundtrip_2d(tmp_path):
    result = _result(pixel_size_nm=110.0)
    path = export_picasso_hdf5(result, tmp_path / "rt.hdf5")

    reloaded = read_picasso_hdf5(path)
    assert reloaded.dims == "2D"
    assert reloaded.pixel_size_nm == pytest.approx(110.0)
    np.testing.assert_allclose(reloaded.locs.x_nm, result.locs.x_nm, rtol=1e-4)
    np.testing.assert_allclose(reloaded.locs.y_nm, result.locs.y_nm, rtol=1e-4)
    np.testing.assert_allclose(reloaded.locs.sigma_x_nm, result.locs.sigma_x_nm, rtol=1e-4)
    np.testing.assert_allclose(reloaded.locs.photons, result.locs.photons, rtol=1e-4)


def test_export_roundtrip_3d(tmp_path):
    result = _result(with_z=True, pixel_size_nm=120.0)
    path = export_picasso_hdf5(result, tmp_path / "rt3d.hdf5")

    reloaded = read_picasso_hdf5(path)
    assert reloaded.dims == "3D"
    np.testing.assert_allclose(reloaded.locs.z_nm, result.locs.z_nm, rtol=1e-4)


def test_roundtrip_reads_pixelsize_from_yaml_when_attr_absent(tmp_path):
    result = _result(pixel_size_nm=95.0)
    path = export_picasso_hdf5(result, tmp_path / "yaml.hdf5")

    # Strip the attr so only the yaml sidecar carries the pixel size.
    import h5py

    with h5py.File(str(path), "a") as h5:
        del h5["locs"].attrs["pixelsize_nm"]

    reloaded = read_picasso_hdf5(path)
    assert reloaded.pixel_size_nm == pytest.approx(95.0)


def test_localization_result_save_picasso_format(tmp_path):
    result = _result()
    path = tmp_path / "viasave.hdf5"
    result.save(path, "napari-storm")
    reloaded = read_picasso_hdf5(path)
    np.testing.assert_allclose(reloaded.locs.x_nm, result.locs.x_nm, rtol=1e-4)


def test_read_requires_pixel_size_when_none_available(tmp_path):
    result = _result(pixel_size_nm=100.0)
    path = export_picasso_hdf5(result, tmp_path / "np.hdf5")
    import h5py

    with h5py.File(str(path), "a") as h5:
        del h5["locs"].attrs["pixelsize_nm"]
    path.with_suffix(".yaml").unlink()

    with pytest.raises(ValueError):
        read_picasso_hdf5(path)


# -- the info file: always there, always complete ---------------------------------

def _info(path):
    import yaml

    with open(path.with_suffix(".yaml"), encoding="utf-8") as handle:
        return list(yaml.safe_load_all(handle))


def test_the_info_file_carries_width_height_frames_and_pixel_size(tmp_path):
    result = _result(count=9, pixel_size_nm=108.0)
    info = _info(export_picasso_hdf5(result, tmp_path / "out.hdf5"))

    assert len(info) == 1
    assert info[0]["Pixelsize"] == pytest.approx(108.0)
    assert (info[0]["Width"], info[0]["Height"], info[0]["Frames"]) == (64, 64, 9)
    assert info[0]["Byte Order"] == "<" and "ImSwitch" in info[0]["Generated by"]


def test_width_and_height_come_from_the_data_extent_when_the_camera_frame_is_unknown(tmp_path):
    locs = localizations_from_columns({
        "frame": np.array([0, 4, 2]),
        "x_nm": np.array([10.0, 1999.0, 2000.0]),        # pixel indices 0, 19, 20 at 100 nm
        "y_nm": np.array([50.0, 949.9, 30.0]),           # pixel indices 0, 9, 0
    })
    result = LocalizationResult("no-shape", locs, pixel_size_nm=100.0)
    assert result.source_shape is None

    info = _info(export_picasso_hdf5(result, tmp_path / "out.hdf5"))[0]

    assert (info["Width"], info["Height"], info["Frames"]) == (21, 10, 5)
    assert info["Pixelsize"] == pytest.approx(100.0)


def test_an_empty_table_still_gets_a_complete_info_file(tmp_path):
    locs = localizations_from_columns({"frame": np.array([], dtype=int), "x_nm": np.array([]),
                                       "y_nm": np.array([])})
    result = LocalizationResult("empty", locs, pixel_size_nm=65.0)

    info = _info(export_picasso_hdf5(result, tmp_path / "out.hdf5"))[0]

    assert (info["Width"], info["Height"], info["Frames"]) == (1, 1, 0)
    assert info["Pixelsize"] == pytest.approx(65.0)


def test_the_info_file_is_written_without_pyyaml(tmp_path, monkeypatch):
    import sys

    result = _result(count=7, pixel_size_nm=97.5)
    with_yaml = _info(export_picasso_hdf5(result, tmp_path / "with.hdf5"))

    monkeypatch.setitem(sys.modules, "yaml", None)       # "import yaml" now raises ImportError
    path = export_picasso_hdf5(result, tmp_path / "without.hdf5")
    monkeypatch.undo()

    assert path.with_suffix(".yaml").exists()
    assert _info(path) == with_yaml                      # a YAML reader sees the same document
    assert read_picasso_hdf5(path).pixel_size_nm == pytest.approx(97.5)


def test_the_plain_yaml_writer_keeps_numbers_numbers_and_text_text():
    import yaml

    from imswitch.improcess.analysis.smlm_export import _info_as_yaml

    documents = [
        {"Pixelsize": 1e-07, "Frames": np.int64(3), "Width": 512, "Flag": True,
         "Generated by": 'ImSwitch: "quoted" # not a comment', "Byte Order": "<"},
        {"Pixelsize": np.float32(108.0), "Note": "second step"},
    ]
    parsed = list(yaml.safe_load_all(_info_as_yaml(documents)))

    assert parsed[0] == {"Pixelsize": 1e-07, "Frames": 3, "Width": 512, "Flag": True,
                         "Generated by": 'ImSwitch: "quoted" # not a comment', "Byte Order": "<"}
    assert isinstance(parsed[0]["Pixelsize"], float) and isinstance(parsed[0]["Frames"], int)
    assert parsed[1] == {"Pixelsize": 108.0, "Note": "second step"}


def test_a_failed_info_file_is_a_warning_not_silence_and_not_a_failed_export(tmp_path, monkeypatch, caplog):
    import builtins
    import logging

    real_open = builtins.open

    def refusing(file, *args, **kwargs):
        if str(file).endswith(".yaml"):
            raise PermissionError("read-only folder")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", refusing)
    with caplog.at_level(logging.WARNING):
        path = export_picasso_hdf5(_result(), tmp_path / "out.hdf5")
    monkeypatch.undo()

    assert path.exists() and not path.with_suffix(".yaml").exists()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "out.yaml" in message and "read-only folder" in message and "pixel size" in message
