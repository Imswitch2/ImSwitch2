"""Overlay recordings of different detectors by where their pixels are in the sample.

The first selected result defines the grid; every other one is resampled
onto it through the two placements (:mod:`imswitch.improcess.analysis.placement_overlay`),
which ImControl recorded with each file. Two outputs:

* **Overlay (channels)**: all inputs as channels of one image on the first
  input's grid, ready for *Make composite* -- a camera image and a point
  scan seen together;
* **Second input on the first's grid**: only the resampled second input, to
  compare pixel by pixel, subtract or measure with the first's ROIs.

Either way the output is on the first input's pixel grid (same coordinate
space and placement), so ROIs drawn on it measure the same pixels. Inputs
must be placed in the same sample frame (same setup and reference
detector); anything else is refused with the reason rather than drawn at a
guessed position.
"""

from __future__ import annotations

from typing import Callable

import numpy as np
from qtpy import QtWidgets

from imswitch.improcess.analysis.placement_overlay import INTERPOLATION_ORDERS, resample_onto
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.contrast import finite_range
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.model.result import ProcessingResult, ViewMode
from imswitch.improcess.model.result_placement import placement_of
from imswitch.improcess.processors._axis_split import axis_labels_for_result, shape_for_result
from imswitch.improcess.processors.base import Processor

OUTPUTS = ("overlay", "second")
_OUTPUT_LABELS = {"overlay": "Overlay (channels)", "second": "Second input on the first's grid"}
OUTSIDE = ("nan", "zero")
_INTERPOLATION_HELP = "How pixels between the moving image's pixels are estimated; labels always use nearest"
_OUTSIDE_HELP = "Where an input has no pixels: NaN keeps 'no data' visible, 0 is for tools that cannot take NaN"


def _labels(result) -> list[str]:
    return [str(label).upper() for label in axis_labels_for_result(result)]


def _is_labels(result) -> bool:
    return str(getattr(result, "kind", "") or "").lower() == "labels" or type(result).__name__ == "LabelsResult"


def overlay_problem(results) -> str:
    """Why ``results`` cannot be overlaid ("" when they can)."""
    results = list(results or [])
    if len(results) < 2:
        return "Select two or more results recorded with placements (the first one defines the grid)"
    first = placement_of(results[0])
    for result in results:
        name = getattr(result, "name", "a result")
        placement = placement_of(result)
        if placement is None:
            why = getattr(result, "sample_placement_problem", "") or "it has no placement"
            return f"'{name}' cannot be placed in the sample: {why}"
        labels = _labels(result)
        if labels[-2:] != ["Y", "X"]:
            return f"'{name}' does not end in Y, X axes ({labels})"
        if "C" in labels:
            return f"'{name}' already has a channel axis; split its channels first"
        if not placement.related_to(first):
            return (f"'{name}' was placed in another sample frame ({placement.frame or 'unknown setup'}) than "
                    f"'{results[0].name}' ({first.frame or 'unknown setup'}); recordings of different setups "
                    "or reference detectors are not overlaid")
    reference_lead = (_labels(results[0])[:-2], tuple(shape_for_result(results[0]))[:-2])
    for result in results[1:]:
        lead = (_labels(result)[:-2], tuple(shape_for_result(result))[:-2])
        if lead != reference_lead:
            return (f"'{result.name}' has other axes before Y, X ({lead[0]} {lead[1]}) than "
                    f"'{results[0].name}' ({reference_lead[0]} {reference_lead[1]})")
    return ""


class PlacementOverlayProcessor(Processor):
    """Results of different detectors on the first one's pixel grid, by their placements."""

    name = "Overlay by placement"
    id = "placement-overlay"
    category = "Registration"
    min_inputs = 2
    max_inputs = None
    kinds = ("image", "labels")
    output_kind = "image"
    #: The output is on the first input's grid by construction.
    preserves_grid = True

    @classmethod
    def default_params(cls) -> dict:
        return {"output": "overlay", "interpolation": "linear", "outside": "nan"}

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField("output", "select", "overlay", label="Output", options=OUTPUTS,
                       help="All inputs as channels, or only the second input on the first's grid"),
            ParamField("interpolation", "select", "linear", label="Interpolation",
                       options=tuple(INTERPOLATION_ORDERS), help=_INTERPOLATION_HELP),
            ParamField("outside", "select", "nan", label="Outside", options=OUTSIDE, help=_OUTSIDE_HELP),
        )

    @property
    def applies_to(self) -> Callable[[ProcessingResult], bool]:
        return lambda result: len(shape_for_result(result)) >= 2

    def check_inputs(self, results) -> tuple[bool, str]:
        ok, reason = super().check_inputs(results)
        if not ok:
            return ok, reason
        problem = overlay_problem(results)
        return (not problem), problem

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        widget = QtWidgets.QWidget(parent)
        layout = QtWidgets.QFormLayout(widget)
        output = QtWidgets.QComboBox()
        for key in OUTPUTS:
            output.addItem(_OUTPUT_LABELS[key], key)
        layout.addRow("Output:", output)
        interpolation = QtWidgets.QComboBox()
        interpolation.addItems(list(INTERPOLATION_ORDERS))
        interpolation.setCurrentText("linear")
        interpolation.setToolTip(_INTERPOLATION_HELP)
        layout.addRow("Interpolation:", interpolation)
        outside = QtWidgets.QComboBox()
        outside.addItems(list(OUTSIDE))
        outside.setToolTip(_OUTSIDE_HELP)
        layout.addRow("Outside:", outside)
        note = QtWidgets.QLabel("The first selected result defines the grid. Results are placed by the "
                                "detector placements recorded with them (Transforms menu in ImControl).")
        note.setWordWrap(True)
        layout.addRow(note)

        def get_values():
            return {"output": output.currentData(), "interpolation": interpolation.currentText(),
                    "outside": outside.currentText()}

        def set_values(values):
            if "output" in values:
                output.setCurrentIndex(max(0, output.findData(values["output"])))
            if "interpolation" in values:
                interpolation.setCurrentText(str(values["interpolation"]))
            if "outside" in values:
                outside.setCurrentText(str(values["outside"]))

        widget.get_values = get_values
        widget.set_values = set_values
        return widget

    def apply(self, result: ProcessingResult, params: dict) -> ProcessingResult:
        results = list(params.get("results", []) or []) or [result, *list(params.get("additional_results", []) or [])]
        problem = overlay_problem(results)
        if problem:
            raise ValueError(problem)
        params = {**self.default_params(), **{k: v for k, v in params.items() if k in self.default_params()}}
        if params["output"] not in OUTPUTS:
            raise ValueError(f"output must be one of {OUTPUTS}, got {params['output']!r}")
        target = results[0]
        target_placement = placement_of(target)
        target_yx = tuple(shape_for_result(target))[-2:]
        moving = results[1:] if params["output"] == "overlay" else results[1:2]
        channels, notes, sources = [], [], []
        if params["output"] == "overlay":
            channels.append(np.asarray(target.data).astype(np.float32, copy=False))
            sources.append({"name": target.name, "detector": target_placement.detector, "coverage": 1.0,
                            "pixel_map": np.eye(3).tolist(), "placement_source": target_placement.source})
        for item in moving:
            placement = placement_of(item)
            resampled = resample_onto(np.asarray(item.data), placement, target_yx, target_placement,
                                      interpolation=params["interpolation"], outside=params["outside"],
                                      labels=_is_labels(item) and params["output"] == "second")
            if resampled.coverage == 0.0:
                raise ValueError(f"'{item.name}' does not overlap '{target.name}' in the sample: "
                                 "no pixel of the first input's grid has data from it")
            if resampled.coverage < 1.0:
                notes.append(f"'{item.name}' covers {resampled.coverage:.0%} of the grid; the rest is "
                             f"{'NaN' if params['outside'] == 'nan' else '0'}")
            channels.append(resampled.data)
            sources.append({"name": item.name, "detector": placement.detector, "coverage": resampled.coverage,
                            "pixel_map": resampled.pixel_map.tolist(), "placement_source": placement.source})
        labels = list(axis_labels_for_result(target))
        scales = list(getattr(target, "axis_scales", None) or [1.0] * len(labels))
        metadata = {"placement_overlay": {"grid_of": target.name, "frame": target_placement.frame,
                                          "interpolation": params["interpolation"], "outside": params["outside"],
                                          "inputs": sources, "notes": notes}}
        if params["output"] == "overlay":
            data = np.stack(channels, axis=0)
            metadata["channel_names"] = [str(s["detector"] or s["name"]) for s in sources]
            return ArrayProcessingResult(
                f"Overlay of {', '.join(str(r.name) for r in results)}", data, ["C", *labels],
                view_modes=[ViewMode("Channels", tuple(range(data.ndim)))], display_levels=finite_range(data),
                axis_scales=[1.0, *scales], scale_unit=getattr(target, "scale_unit", "px"), metadata=metadata)
        data = channels[0]
        return ArrayProcessingResult(
            f"{moving[0].name} on {target.name}'s grid", data, labels, display_levels=finite_range(data),
            axis_scales=scales, scale_unit=getattr(target, "scale_unit", "px"), metadata=metadata)


__all__ = ["PlacementOverlayProcessor", "overlay_problem"]
