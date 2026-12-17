"""Re-grid a recorded point-detector trajectory from its per-window measurements.

The recorder bins every window at its commanded centre. A galvo follows its
command a few tens of microseconds late, so the two directions of a
bidirectional scan land shifted against each other. This reconstructor bins
the recorded windows again: each at the commanded path at ``t - lag`` (the
lag fixed by hand, or fitted from the recording), then optionally closes the
holes that are surrounded by measured pixels. The numerics are in
:mod:`imswitch.improcess.analysis.trajectory_regrid`; reading the recording
in :mod:`.loader`.

Needs the recording made with *Record measurements*; says so when it was not.
Output: the image (NaN where no window was binned), the coverage (seconds per
pixel) and the mask of interpolated pixels as further layers. Simulated only.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import numpy as np
from qtpy import QtWidgets

from imswitch.imcommon.algorithms.spatial_frame import content_digest_uid
from imswitch.improcess.analysis.trajectory_regrid import (
    fit_lag, regrid,
)
from imswitch.improcess.model.contrast import finite_range
from imswitch.improcess.model.core_dims import WHOLE_INPUT
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.model.result import DisplayLayerSpec, ProcessingResult
from imswitch.improcess.model.result_io import save_image_result
from imswitch.improcess.reconstructors.base import (
    ReconstructionContext,
    Reconstructor,
    SourceInspection,
)

from .loader import TrajectoryRegridError, read_trajectory_recording

if TYPE_CHECKING:
    from imswitch.improcess.model import DataObj

LAG_NONE, LAG_FIT, LAG_FIXED = "none", "fit", "fixed"
LAG_MODES = (LAG_NONE, LAG_FIT, LAG_FIXED)
LAG_LABELS = ("None (as recorded)", "Fit from the recording", "Fixed, per axis")
INTERPOLATION_NOTE = "pixels marked as filled are interpolated from their neighbours, not measured"


class TrajectoryRegridResult(ProcessingResult):
    """The re-gridded image (``Y, X``, NaN where nothing was binned), with its
    coverage and the mask of interpolated pixels as further layers."""

    kind = "image"
    publishes_table_rows = True

    def __init__(self, *args, coverage, filled, info: dict, unit: str = "", **kwargs):
        super().__init__(*args, **kwargs)
        self.coverage = np.asarray(coverage)
        self.filled = np.asarray(filled, dtype=bool)
        #: What was done and found: lag mode and values, fit quality, counts.
        self.info = dict(info)
        self.value_unit = unit
        self.attrs = {"measurement:unit": unit, "trajectory-regrid": dict(info)}

    def list_summary(self) -> str | None:
        lag = self.info["lag_us"]
        return (f"lag {lag[0]:.1f} / {lag[1]:.1f} µs ({self.info['lag_mode']}), "
                f"{self.info['pixels_filled']} px filled")

    def display_layers(self) -> list[DisplayLayerSpec]:
        common = dict(axis_labels=list(self.axis_labels), axis_scales=list(self.axis_scales),
                      scale_unit=self.scale_unit)
        layers = [DisplayLayerSpec(
            name=self.name, data=self.data, display_levels=finite_range(self.data),
            colormap="hotgray", component="image",
            metadata={"component": "image", "unit": self.value_unit, **self.info}, **common)]
        layers.append(DisplayLayerSpec(
            name=f"{self.name} coverage (s)", data=self.coverage, colormap="gray",
            display_levels=finite_range(self.coverage), visible=False, role="overlay",
            component="coverage", metadata={"component": "coverage", "unit": "s"}, **common))
        if self.filled.any():
            layers.append(DisplayLayerSpec(
                name=f"{self.name} interpolated", data=self.filled.astype(np.uint8),
                kind="labels", visible=False, role="overlay", component="filled",
                metadata={"component": "filled", "note": INTERPOLATION_NOTE}, **common))
        return layers

    def write_files(self, plan, document) -> None:
        save_image_result(self, plan.primary, plan.fmt, document=document)

    def table_columns(self) -> list[str]:
        return ["recording", "frame", "lag mode", "lag x (µs)", "lag y (µs)", "lag fit",
                "pixels compared", "residual", "windows binned", "pixels measured",
                "pixels filled"]

    def table_records(self) -> list[dict[str, Any]]:
        info = self.info
        fits = {fit["axis"]: fit for fit in info.get("fits", [])}
        verdict = "; ".join(
            f"{info['devices'][axis]}: " + ("ok" if fit["ok"] else fit["refused"])
            for axis, fit in sorted(fits.items())) or "-"
        compared = [fit["pixels"] for fit in fits.values() if fit["ok"]]
        residual = [fit["residual"] for fit in fits.values() if fit["ok"]]
        return [{
            "recording": info["source"],
            "frame": "mean of all" if info["frame"] < 0 else info["frame"],
            "lag mode": info["lag_mode"],
            "lag x (µs)": round(info["lag_us"][0], 2),
            "lag y (µs)": round(info["lag_us"][1], 2),
            "lag fit": verdict,
            "pixels compared": max(compared) if compared else "",
            "residual": f"{min(residual):.3g}" if residual else "",
            "windows binned": info["windows_binned"],
            "pixels measured": info["pixels_measured"],
            "pixels filled": info["pixels_filled"],
        }]


class _ParamsWidget(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        defaults = TrajectoryRegridReconstructor.default_params()
        form = QtWidgets.QFormLayout(self)
        self.lag_mode = QtWidgets.QComboBox(self)
        for mode, label in zip(LAG_MODES, LAG_LABELS):
            self.lag_mode.addItem(label, mode)
        self.lag_mode.setCurrentIndex(LAG_MODES.index(defaults["lag_mode"]))
        self.lag_mode.setToolTip(
            "The galvo follows its command late, so a window was measured where the path was "
            "a little earlier. 'Fit' finds the lag that makes the passes in the two "
            "directions agree; it needs a bidirectional scan and says why when it cannot.")
        form.addRow("Galvo lag", self.lag_mode)
        self.lag_x = self._spin(defaults["lag_x_us"], -2000.0, 2000.0, " µs")
        self.lag_y = self._spin(defaults["lag_y_us"], -2000.0, 2000.0, " µs")
        form.addRow("Fixed lag, first axis", self.lag_x)
        form.addRow("Fixed lag, second axis", self.lag_y)
        self.max_lag = self._spin(defaults["max_lag_us"], 1.0, 2000.0, " µs")
        form.addRow("Largest lag to try", self.max_lag)
        self.fill_px = QtWidgets.QSpinBox(self)
        self.fill_px.setRange(0, 3)
        self.fill_px.setValue(defaults["fill_px"])
        self.fill_px.setSuffix(" px")
        self.fill_px.setToolTip(
            "Fill a hole at most this many pixels thick that is enclosed by measured "
            "pixels. Filled pixels are interpolated, not measured, and are marked. "
            "0: no filling.")
        form.addRow("Fill holes up to", self.fill_px)
        self.frame = QtWidgets.QSpinBox(self)
        self.frame.setRange(-1, 100000)
        self.frame.setValue(defaults["frame"])
        self.frame.setSpecialValueText("mean of all")
        self.frame.setToolTip("Which recorded frame to re-grid, or the mean of all frames.")
        form.addRow("Frame", self.frame)

    def _spin(self, value, low, high, suffix):
        box = QtWidgets.QDoubleSpinBox(self)
        box.setRange(low, high)
        box.setDecimals(1)
        box.setSuffix(suffix)
        box.setValue(value)
        return box

    def get_values(self) -> dict:
        return {
            "lag_mode": str(self.lag_mode.currentData()),
            "lag_x_us": float(self.lag_x.value()),
            "lag_y_us": float(self.lag_y.value()),
            "max_lag_us": float(self.max_lag.value()),
            "fill_px": int(self.fill_px.value()),
            "frame": int(self.frame.value()),
        }


def _source_identity(data_obj) -> str | None:
    path = getattr(data_obj, "dataPath", None)
    if not path:
        return None
    try:
        stat = os.stat(path)
        return content_digest_uid("data", path, stat.st_size, int(stat.st_mtime))
    except OSError:
        return content_digest_uid("data", path)


class TrajectoryRegridReconstructor(Reconstructor):
    """Re-grid a trajectory scan from its recorded windows."""

    name = "Re-grid trajectory"
    id = "trajectory-regrid"
    #: Reads the measurement arrays beside the image, not only pixels.
    core_dims_in = WHOLE_INPUT
    reads_recording_file = True
    output_kind = "image"
    file_extensions = ["hdf5", "h5", "zarr"]
    description = ("Free-trajectory point scan: bin the recorded windows again with a "
                   "fitted or fixed galvo lag and a small gap fill")
    default_save_subdir = "trajectory_regrid"

    @classmethod
    def default_params(cls) -> dict:
        return {"lag_mode": LAG_NONE, "lag_x_us": 0.0, "lag_y_us": 0.0,
                "max_lag_us": 200.0, "fill_px": 0, "frame": -1}

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField("lag_mode", "select", LAG_NONE, label="Galvo lag", options=LAG_MODES,
                       option_labels=LAG_LABELS,
                       help="None bins at the commanded centre, as recorded. Fit finds the "
                            "lag per axis that makes the passes in the two directions agree "
                            "(needs a bidirectional scan; refused with the reason "
                            "otherwise). Fixed uses the two values below."),
            ParamField("lag_x_us", "float", 0.0, label="Fixed lag, first axis",
                       min=-2000.0, max=2000.0, decimals=1, suffix="µs"),
            ParamField("lag_y_us", "float", 0.0, label="Fixed lag, second axis",
                       min=-2000.0, max=2000.0, decimals=1, suffix="µs"),
            ParamField("max_lag_us", "float", 200.0, label="Largest lag to try",
                       min=1.0, max=2000.0, decimals=1, suffix="µs",
                       help="The fit searches -max to +max."),
            ParamField("fill_px", "int", 0, label="Fill holes up to", min=0, max=3,
                       suffix="px",
                       help="Fill NaN holes at most this thick that are enclosed by measured "
                            "pixels (normalized convolution). Filled pixels are "
                            "interpolated and marked; 0 fills nothing."),
            ParamField("frame", "int", -1, label="Frame", min=-1, max=100000,
                       help="The recorded frame to re-grid; -1 is the mean of all frames."),
        )

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        return _ParamsWidget(parent)

    def make_metadata_dialog(self, parent: QtWidgets.QWidget):
        return None

    # ------------------------------------------------------------ inspection
    def check_input(self, data_obj, params):
        problems = super().check_input(data_obj, params)
        if data_obj is None or problems:
            return problems
        try:
            read_trajectory_recording(data_obj)
        except TrajectoryRegridError as error:
            problems.append(f"{self.name}: {error}")
        except Exception as error:      # a file that cannot be opened is its own refusal
            problems.append(f"{self.name}: the recording could not be read ({error}).")
        return problems

    def inspect_source(self, data_obj: "DataObj"):
        kind = getattr(data_obj, "sourceKind", "image")
        try:
            recording = read_trajectory_recording(data_obj)
        except Exception as error:
            return SourceInspection(source_kind=kind, warning=str(error))
        return SourceInspection(source_kind=kind, metadata={
            "trajectory_windows": int(recording.values.shape[1]),
            "trajectory_frames": recording.frames,
            "trajectory_measurement": recording.measurement,
            "trajectory_active_windows": (
                "all" if recording.active is None else len(recording.active)),
        })

    # --------------------------------------------------------------- process
    def process(self, data_obj: "DataObj", params: dict,
                context: ReconstructionContext | None = None) -> TrajectoryRegridResult:
        p = dict(self.default_params())
        p.update(params or {})
        mode = str(p["lag_mode"])
        if mode not in LAG_MODES:
            raise TrajectoryRegridError(f"The galvo lag is {', '.join(LAG_MODES)}, not {mode!r}.")
        if context is not None:
            context.report("read", 0, 1, "reading the recorded windows")
        recording = read_trajectory_recording(data_obj)
        frame = int(p["frame"])
        values = recording.frame_values(frame)
        args = (values, recording.seconds, recording.centres_um, recording.grid,
                recording.measurement, recording.active)

        fits: list[dict] = []
        lag_s = [0.0, 0.0]
        if mode == LAG_FIXED:
            lag_s = [float(p["lag_x_us"]) * 1e-6, float(p["lag_y_us"]) * 1e-6]
        elif mode == LAG_FIT:
            if context is not None:
                context.report("fit", 0, 2, "fitting the galvo lag")
            for axis in (0, 1):
                if context is not None:
                    context.check_cancelled()
                fit = fit_lag(*args, max_lag_s=float(p["max_lag_us"]) * 1e-6, axis=axis)
                fits.append({"axis": axis, "ok": fit.ok, "refused": fit.refused,
                             "lag_us": fit.lag_s * 1e6, "pixels": fit.pixels,
                             "residual": fit.residual, "residual_at_zero": fit.residual_at_zero})
                lag_s[axis] = fit.lag_s
            if not any(fit["ok"] for fit in fits):
                raise TrajectoryRegridError(
                    "The galvo lag could not be fitted. " + " ".join(
                        f"{recording.grid.devices[fit['axis']]}: {fit['refused']}"
                        for fit in fits) + " Use 'Fixed' or 'None'.")
        if context is not None:
            context.report("regrid", 1, 2, "binning the windows")
        image, coverage, filled = regrid(
            *args, lag_s=tuple(lag_s), fill_px=int(p["fill_px"]))
        measured = np.isfinite(image) & ~filled
        if not measured.any():
            raise TrajectoryRegridError(
                "No window landed in the grid (every window is inactive, missing or outside it).")

        grid = recording.grid
        info = {
            "source": str(data_obj.name), "frame": frame, "lag_mode": mode,
            "lag_us": [lag_s[0] * 1e6, lag_s[1] * 1e6], "devices": list(grid.devices),
            "max_lag_us": float(p["max_lag_us"]), "fits": fits, "fill_px": int(p["fill_px"]),
            "pixels_measured": int(measured.sum()), "pixels_filled": int(filled.sum()),
            "windows_binned": int(np.isfinite(values).sum() if recording.active is None else
                                  sum(int(np.isfinite(values[a:b]).sum())
                                      for a, b in recording.active)),
            "measurement": recording.measurement, "unit": recording.unit,
            "active_windows": "all" if recording.active is None else recording.active,
            "filled_pixels": (INTERPOLATION_NOTE if filled.any() else "none"),
            "grid": {"devices": list(grid.devices), "first_um": list(grid.first_um),
                     "pixel_um": grid.pixel_um, "shape": list(grid.shape)},
        }
        dataset_uid = _source_identity(data_obj)
        identity: dict[str, Any] = {"identity_kind": "derived"}
        if dataset_uid is not None:
            identity.update(
                dataset_uid=dataset_uid,
                result_uid=content_digest_uid("result", dataset_uid, "trajectory-regrid",
                                              repr(sorted(p.items()))),
                # its own pixel grid: not the recorder's raw one
                coordinate_space_uid=content_digest_uid("space", dataset_uid, "regrid",
                                                        grid.image_shape, grid.pixel_um))
        if context is not None:
            context.report("finalize", 2, 2, "done")
        return TrajectoryRegridResult(
            f"{data_obj.name} re-gridded", image, ["Y", "X"],
            axis_scales=[grid.pixel_um, grid.pixel_um], scale_unit="µm",
            coverage=coverage, filled=filled, info=info,
            unit="counts/s" if recording.measurement == "counts" else "V", **identity)


__all__ = ["TrajectoryRegridReconstructor", "TrajectoryRegridResult"]
