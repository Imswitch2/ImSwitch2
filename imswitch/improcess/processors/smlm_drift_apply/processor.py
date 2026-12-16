"""Subtract a drift that was estimated elsewhere from a localization table.

Two channels of one acquisition share a drift, and so do a table and the
bead channel recorded with it: estimate once (``smlm-drift-comet``,
``smlm-drift``, napari-storm, Picasso), apply here. The drift comes from

* a **drift file**: napari-storm's drift HDF5 (``.h5`` / ``.hdf5``, what
  *Save drift…* in the COMET panel and napari-storm's post-processing tab
  write) or Picasso's drift text file (``.txt``, one row per frame, in camera
  pixels: this table's pixel size converts it), or
* **another result in the list** that is drift-corrected: check it together
  with the table to correct. Of the two checked results the one that carries
  a drift is the source; if both do, the second is.

The drift is a function of the frame, so both tables must count frames on
the same clock (recorded simultaneously, or with the same frame numbering).
Nothing can check that; what is checked is that the frames overlap the range
the drift was estimated over. Rows outside that range take the drift at its
nearer end, and the run says how many.

The kernel is :mod:`imswitch.improcess.analysis.smlm_comet`
(:class:`~imswitch.improcess.analysis.smlm_comet.DriftModel`,
:func:`~imswitch.improcess.analysis.smlm_comet.correct_localizations`).
"""

from __future__ import annotations

from typing import Callable

import numpy as np
from qtpy import QtWidgets

from imswitch.improcess.analysis.smlm_comet import (
    DRIFT_FILE_SUFFIXES,
    correct_localizations,
    load_drift,
)
from imswitch.improcess.model.localization_result import LocalizationResult
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.processors.base import Processor, ProcessorInputError
from imswitch.improcess.processors.smlm_drift.result import (
    DriftCorrectedLocalizationResult,
)

#: The file dialog's filter for the two drift file formats.
DRIFT_FILE_FILTER = (
    "Drift files (*.h5 *.hdf5 *.txt);;napari-storm drift (*.h5 *.hdf5);;"
    "Picasso drift (*.txt);;All files (*)"
)


def _carries_drift(result) -> bool:
    return isinstance(result, DriftCorrectedLocalizationResult)


def drift_roles(results) -> tuple:
    """``(target, source)`` of the checked results; ``source`` is ``None`` for one.

    Of two, the one that carries a drift is the source, whichever was
    checked first; if both do, the second is. Raises ``ValueError`` when
    neither does.
    """
    results = list(results or [])
    if len(results) == 1:
        return results[0], None
    if len(results) != 2:
        raise ValueError("Apply drift takes the table to correct and at most one drift source")
    first, second = results
    if _carries_drift(second):
        return first, second
    if _carries_drift(first):
        return second, first
    raise ValueError(
        f"Neither '{getattr(first, 'name', 'input 1')}' nor "
        f"'{getattr(second, 'name', 'input 2')}' is a drift-corrected result: "
        "check the table to correct and one result that carries a drift, or "
        "check the table alone and name a drift file"
    )


class SmlmApplyDriftProcessor(Processor):
    """Apply a drift from a file or from another drift-corrected result."""

    name = "Apply drift from…"
    id = "smlm-drift-apply"
    category = "SMLM"
    kinds = ("localization",)
    output_kind = "localization"
    run_label = "Apply drift"
    #: The table to correct, and optionally the drift-corrected result whose
    #: drift it takes (:func:`drift_roles`); without one, ``drift_file``.
    min_inputs = 1
    max_inputs = 2

    @classmethod
    def default_params(cls) -> dict:
        return {"drift_file": "", "correct_z": True}

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField(
                "drift_file", "path", "", label="Drift file",
                help="napari-storm drift HDF5 (.h5 / .hdf5) or Picasso drift text (.txt). "
                     "Not used when a drift-corrected result is checked as the source.",
            ),
            ParamField(
                "correct_z", "bool", True, label="Correct z",
                help="Also subtract the drift's z component, when it has one.",
            ),
        )

    @property
    def applies_to(self) -> Callable[[ProcessingResult], bool]:
        return lambda result: isinstance(result, LocalizationResult)

    def check_inputs(self, results) -> tuple[bool, str]:
        ok, reason = super().check_inputs(results)
        if not ok:
            return ok, reason
        try:
            drift_roles(results)
        except ValueError as exc:
            return False, str(exc)
        return True, ""

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        return ApplyDriftParamWidget(parent)

    def apply(self, result: ProcessingResult, params: dict) -> ProcessingResult:
        inputs = list(params.get("results") or [result])
        try:
            target, source = drift_roles(inputs)
        except ValueError as exc:
            raise ProcessorInputError(str(exc)) from exc
        if not isinstance(target, LocalizationResult):
            raise TypeError("Apply drift requires a LocalizationResult input")
        if target.count == 0:
            raise ProcessorInputError("Cannot correct an empty localization table")

        drift_file = str(params.get("drift_file", "") or "").strip()
        if source is not None:
            try:
                model = source.drift_as_model()
            except ValueError as exc:
                raise ProcessorInputError(str(exc)) from exc
            origin = {"drift_source": str(source.name), "drift_source_kind": "result"}
            if drift_file:
                print(f"The drift is taken from '{source.name}'; the drift file is not used.")
        elif drift_file:
            try:
                model = load_drift(drift_file, pixel_size_nm=target.pixel_size_nm)
            except (ValueError, OSError, KeyError) as exc:
                raise ProcessorInputError(f"Cannot read the drift file: {exc}") from exc
            origin = {"drift_source": drift_file, "drift_source_kind": "file"}
        else:
            raise ProcessorInputError(
                "No drift to apply: name a drift file, or check a drift-corrected "
                "result together with the table to correct"
            )
        if model.clock != "frame":
            raise ProcessorInputError(
                "This drift is on a trace clock (MINFLUX); a localization table "
                "needs one on frames"
            )

        frames = np.asarray(target.locs.frame, dtype=np.float64)
        outside = model.clamped_rows(frames)
        low, high = model.frame_range
        if outside == len(frames):
            raise ProcessorInputError(
                f"'{target.name}' spans frames {int(frames.min())} to {int(frames.max())}, "
                f"outside the range the drift was estimated over ({low:g} to {high:g}): "
                "the two do not share a frame clock"
            )
        if outside:
            print(
                f"Warning: {outside:,} of {len(frames):,} localizations lie outside the "
                f"frames the drift was estimated over ({low:g} to {high:g}); they take "
                "the drift at the nearer end."
            )

        with_z = bool(params.get("correct_z", True)) and model.has_z
        table = correct_localizations(target.locs, model, with_z=with_z)
        trace_frames, drift = model.per_frame(int(frames.min()), int(frames.max()))
        extremes = [abs(drift[:, 0]).max(), abs(drift[:, 1]).max()]
        if with_z:
            extremes.append(abs(drift[:, 2]).max())
        print(
            f"Applied the drift of {origin['drift_source']} to {target.count:,} "
            f"localizations (max {max(extremes):.1f} nm"
            f"{', x y z' if with_z else ', x y'})."
        )
        own_params = {key: value for key, value in dict(params).items() if key != "results"}
        return DriftCorrectedLocalizationResult(
            name=f"{target.name} (drift applied)",
            locs=table,
            drift_frames=trace_frames,
            drift_x_nm=drift[:, 0],
            drift_y_nm=drift[:, 1],
            drift_z_nm=drift[:, 2] if with_z else None,
            drift_model=model,
            pixel_size_nm=target.pixel_size_nm,
            z_step_nm=target.z_step_nm,
            dims=target.dims,
            source_name=target.source_name,
            source_shape=target.source_shape,
            preview_pixel_size_nm=target.preview_pixel_size_requested_nm,
            metadata={
                **target.metadata,
                "drift_method": "applied",
                "drift_params": own_params,
                **origin,
                "drift_source_method": str(model.provenance.get("method", "")) or None,
                "drift_interpolation": model.interpolation,
                "drift_frame_range": [float(low), float(high)],
                "drift_rows_outside_range": int(outside),
                "drift_z_corrected": bool(with_z),
                "drift_max_nm": float(max(extremes)),
            },
        )


class ApplyDriftParamWidget(QtWidgets.QWidget):
    """The drift file (with **Browse…**) and whether z is corrected too."""

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        layout = QtWidgets.QFormLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        row = QtWidgets.QWidget()
        rowLayout = QtWidgets.QHBoxLayout(row)
        rowLayout.setContentsMargins(0, 0, 0, 0)
        self.fileEdit = QtWidgets.QLineEdit()
        self.fileEdit.setPlaceholderText("napari-storm drift .h5 or Picasso drift .txt")
        self.fileEdit.setToolTip(
            "The drift to subtract: napari-storm drift HDF5 (Save drift… in the "
            "COMET panel, napari-storm's post-processing tab) or Picasso's drift "
            "text file, which is in camera pixels and is converted with this "
            "table's pixel size. Not used when a drift-corrected result is "
            "checked as the source."
        )
        self.browseButton = QtWidgets.QPushButton("Browse…")
        self.browseButton.clicked.connect(self.browse)
        rowLayout.addWidget(self.fileEdit, 1)
        rowLayout.addWidget(self.browseButton)
        layout.addRow("Drift file:", row)

        self.zCheck = QtWidgets.QCheckBox("Correct z")
        self.zCheck.setChecked(True)
        self.zCheck.setToolTip("Also subtract the drift's z component, when it has one")
        layout.addRow("", self.zCheck)

        self.hintLabel = QtWidgets.QLabel(
            "Check the table to correct. For the drift, either name a file, or "
            "also check the drift-corrected result to take it from. Both tables "
            "must count frames on the same clock."
        )
        self.hintLabel.setWordWrap(True)
        layout.addRow(self.hintLabel)

    def browse(self) -> None:
        path, _chosen = QtWidgets.QFileDialog.getOpenFileName(
            self, "Drift file", self.fileEdit.text().strip(), DRIFT_FILE_FILTER
        )
        if path:
            self.fileEdit.setText(path)

    def get_values(self) -> dict:
        return {
            "drift_file": self.fileEdit.text().strip(),
            "correct_z": bool(self.zCheck.isChecked()),
        }


__all__ = [
    "DRIFT_FILE_FILTER",
    "DRIFT_FILE_SUFFIXES",
    "ApplyDriftParamWidget",
    "SmlmApplyDriftProcessor",
    "drift_roles",
]
