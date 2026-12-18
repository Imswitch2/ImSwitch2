"""The trajectory-regrid reconstructor on recordings written as the recorder does."""

import json

import h5py
import numpy as np
import pytest

from imswitch.improcess._test.test_trajectory_regrid import (
    GRID, NX, NY, TRUE_LAG_S, pixel_truth, raster,
)
from imswitch.improcess.analysis.trajectory_regrid import regrid
from imswitch.improcess.model import DataObj
from imswitch.improcess.reconstructors import _AVAILABLE_RECONSTRUCTOR_CLASSES
from imswitch.improcess.reconstructors.trajectory_regrid import (
    TrajectoryRegridError, TrajectoryRegridReconstructor, read_trajectory_recording,
)


def write_recording(path, *, measurements=True, structured=True, active=True, frames=2,
                    unit="V", values=None):
    """A detector group as RecordingManager writes it (mirrors the keys of
    ``TrajectoryDetectorMixin.recordingAuxiliary`` and ``Provenance``)."""
    vals, seconds, centres, windows = raster()
    if values is not None:
        vals = values
    reduction = {
        "reduction": "gridded from a trajectory", "pattern": "points",
        "grid": GRID.__dict__ and {"devices": list(GRID.devices), "first_um": list(GRID.first_um),
                                   "pixel_um": GRID.pixel_um, "shape": list(GRID.shape)},
        "unit": unit, "coverage_unit": "s", "windows": len(seconds),
        "raw_measurements_stored": measurements,
    }
    if active:
        reduction["active_windows"] = windows
    image, coverage, _ = regrid(vals, seconds, centres, GRID, "mean" if unit == "V" else "counts",
                                windows, fill_px=0)
    with h5py.File(path, "w") as file:
        group = file.create_group("det") if structured else file
        if structured:
            data = group.create_dataset("data", data=image[None])
            name = "det"
        else:
            data = file.create_dataset("APD", data=image[None])
            name = "APD"
        data.attrs["measurement:unit"] = unit
        data.attrs["measurement:reduction"] = json.dumps(reduction)
        group.create_dataset("coverage", data=coverage)
        if measurements:
            group.create_dataset("measurement_seconds", data=seconds)
            group.create_dataset("measurement_centre_um", data=centres)
            rows = np.vstack([vals] * frames)
            if frames > 1:
                rows[1] = np.nan                         # a frame that did not arrive
            group.create_dataset("measurements", data=rows)
    return name


def open_recording(tmp_path, **kwargs):
    path = tmp_path / "scan.hdf5"
    name = write_recording(path, **kwargs)
    return DataObj(path.name, name, path=str(path))


def test_the_loader_reads_the_arrays_and_the_active_windows(tmp_path):
    recording = read_trajectory_recording(open_recording(tmp_path))
    vals, seconds, centres, windows = raster()
    assert recording.measurement == "mean" and recording.grid == GRID
    assert recording.values.shape == (2, len(seconds))
    assert np.array_equal(recording.seconds, seconds)
    assert np.array_equal(recording.centres_um, centres)
    assert recording.active == windows
    assert np.array_equal(recording.frame_values(0), vals)
    assert np.array_equal(recording.frame_values(-1), vals)      # the frame that did not arrive is skipped
    with pytest.raises(TrajectoryRegridError, match="did not arrive"):
        recording.frame_values(1)
    with pytest.raises(TrajectoryRegridError, match="2 frames"):
        recording.frame_values(5)


def test_the_loader_reads_a_flat_file_and_no_active_key(tmp_path):
    recording = read_trajectory_recording(
        open_recording(tmp_path, structured=False, active=False, unit="counts/s"))
    assert recording.active is None and recording.measurement == "counts"


def test_a_recording_without_measurements_is_refused_with_the_reason(tmp_path):
    data_obj = open_recording(tmp_path, measurements=False)
    with pytest.raises(TrajectoryRegridError, match="Record measurements"):
        read_trajectory_recording(data_obj)
    plugin = TrajectoryRegridReconstructor()
    assert any("Record measurements" in problem for problem in plugin.check_input(data_obj, {}))
    assert "Record measurements" in plugin.inspect_source(data_obj).warning
    with pytest.raises(TrajectoryRegridError, match="Record measurements"):
        plugin.process(data_obj, {})


def test_a_plain_image_is_not_a_trajectory(tmp_path):
    path = tmp_path / "plain.hdf5"
    with h5py.File(path, "w") as file:
        file.create_dataset("CAM", data=np.zeros((1, 4, 4)))
    with pytest.raises(TrajectoryRegridError, match="not a gridded trajectory"):
        read_trajectory_recording(DataObj(path.name, "CAM", path=str(path)))


def test_registered_with_its_siblings():
    assert _AVAILABLE_RECONSTRUCTOR_CLASSES["trajectory-regrid"] is TrajectoryRegridReconstructor
    assert TrajectoryRegridReconstructor.name == "Re-grid trajectory"


def test_no_lag_reproduces_the_recorded_image(tmp_path):
    data_obj = open_recording(tmp_path)
    result = TrajectoryRegridReconstructor().process(data_obj, {"frame": 0})
    with h5py.File(tmp_path / "scan.hdf5") as file:
        recorded = file["det/data"][0]
    assert np.allclose(result.data, recorded, equal_nan=True)
    assert result.info["lag_us"] == [0.0, 0.0] and result.info["pixels_filled"] == 0
    assert result.axis_labels == ["Y", "X"] and result.scale_unit == "µm"


def test_fit_mode_recovers_the_lag_and_improves_the_image(tmp_path):
    data_obj = open_recording(tmp_path)
    plugin = TrajectoryRegridReconstructor()
    raw = plugin.process(data_obj, {"frame": -1})
    fitted = plugin.process(data_obj, {"lag_mode": "fit", "frame": -1, "fill_px": 1})
    lag_x, lag_y = fitted.info["lag_us"]
    assert lag_x == pytest.approx(TRUE_LAG_S * 1e6, rel=0.10)
    assert lag_y == 0.0                                   # the slow axis never reverses: refused, kept at 0
    assert not fitted.info["fits"][1]["ok"] and "bidirectional" in fitted.info["fits"][1]["refused"]
    truth = pixel_truth()
    both = np.isfinite(raw.data) & np.isfinite(fitted.data) & ~fitted.filled
    error = lambda image: float(np.sqrt(np.mean((image[both] - truth[both]) ** 2)))
    print(f"reconstructor: lag {lag_x:.2f} us, RMSE {error(raw.data):.2f} -> {error(fitted.data):.2f}")
    assert error(fitted.data) < 0.5 * error(raw.data)
    row = fitted.table_records()[0]
    assert row["lag x (µs)"] == pytest.approx(lag_x, abs=0.01) and row["pixels compared"] > 100
    assert fitted.display_layers()[0].colormap == "hotgray"
    assert fitted.attrs["trajectory-regrid"]["lag_mode"] == "fit"


def test_filled_pixels_are_marked_and_only_inside_the_scanned_region(tmp_path):
    vals, _, _, _ = raster()
    sparse = vals.copy()
    sparse[np.arange(len(sparse)) % 12 != 0] = np.nan       # 1 window in 12: holes appear
    data_obj = open_recording(tmp_path, values=sparse, frames=1)
    plugin = TrajectoryRegridReconstructor()
    plain = plugin.process(data_obj, {"frame": 0})
    filled = plugin.process(data_obj, {"frame": 0, "fill_px": 1})
    assert filled.filled.sum() == filled.info["pixels_filled"]
    assert np.array_equal(np.isnan(plain.data) & ~np.isnan(filled.data), filled.filled)
    measured = ~filled.filled & np.isfinite(filled.data)
    assert np.array_equal(filled.data[measured], plain.data[measured])
    assert filled.filled.sum() > 0 and np.isnan(filled.data).any()   # some holes closed, not everything
    assert "interpolated" in filled.info["filled_pixels"]
    assert any(layer.name.endswith("interpolated") for layer in filled.display_layers())


def test_fit_that_cannot_run_is_refused_not_silently_zero(tmp_path):
    vals, seconds, centres, windows = raster(bidirectional=False)
    path = tmp_path / "uni.hdf5"
    with h5py.File(path, "w") as file:
        group = file.create_group("det")
        data = group.create_dataset("data", data=np.zeros((1, NY, NX)))
        data.attrs["measurement:reduction"] = json.dumps({
            "grid": {"devices": ["x", "y"], "first_um": [0, 0], "pixel_um": 1.0, "shape": [NX, NY]},
            "unit": "V", "active_windows": windows})
        group.create_dataset("measurement_seconds", data=seconds)
        group.create_dataset("measurement_centre_um", data=centres)
        group.create_dataset("measurements", data=vals[None])
    data_obj = DataObj(path.name, "det", path=str(path))
    with pytest.raises(TrajectoryRegridError, match="could not be fitted.*bidirectional"):
        TrajectoryRegridReconstructor().process(data_obj, {"lag_mode": "fit"})
    # a fixed lag needs no fit
    result = TrajectoryRegridReconstructor().process(data_obj, {"lag_mode": "fixed", "lag_x_us": 40.0})
    assert result.info["lag_us"] == [40.0, 0.0]
