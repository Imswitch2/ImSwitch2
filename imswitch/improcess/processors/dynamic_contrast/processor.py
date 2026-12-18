"""Dynamic contrast: maps of temporal intensity fluctuations, D-FFOCT colour map."""

from __future__ import annotations

from typing import Callable

import numpy as np
from qtpy import QtWidgets

from imswitch.improcess.analysis.dynamic_contrast import (
    DETREND_MODES,
    MAP_NAMES,
    dynamic_contrast_maps,
    dynamic_contrast_rgb,
    frame_rate_from_axis,
)
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.contrast import finite_range
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.processors._axis_split import (
    axis_labels_for_result,
    axis_scales_for_result,
    shape_for_result,
)
from imswitch.improcess.processors.base import OutputSpec, Processor
from imswitch.improcess.processors.make_rgb.result import RGBResult

_OUTPUTS = ("rgb", *MAP_NAMES)
_OUTPUT_LABELS = {
    "rgb": "Colour map (D-FFOCT)",
    "std": "Standard deviation",
    "mean_frequency_hz": "Mean frequency (Hz)",
    "bandwidth_hz": "Bandwidth (Hz)",
    "sofi2": "SOFI2 (lag 1)",
    "speckle_contrast": "Speckle contrast (std/mean)",
}
_RATE_FROM = ("auto", "parameter")
_RATE_FROM_LABELS = {"auto": "The recording, else the parameter", "parameter": "The parameter"}
_RATE_FROM_HELP = ("Auto: the stack's frame interval or rate, else its T axis scale in seconds, "
                   "else the Frame rate below; Parameter: always the Frame rate below")
_NOT_TIME = ("z", "c", "channel", "y", "x")
_INTERVAL_KEYS = ("frame_interval_s", "time_interval_s", "exposure_interval_s")
_RATE_KEYS = ("frame_rate_hz", "fps")


class DynamicContrastProcessor(Processor):
    """Per-pixel temporal fluctuation maps and the D-FFOCT colour map."""

    name = "Dynamic contrast (temporal fluctuations)"
    id = "dynamic-contrast"
    category = "Visualization"
    kinds = ("image",)
    output_kind = "rgb"

    @classmethod
    def default_params(cls) -> dict:
        return {
            'output': 'rgb', 'frame_rate_from': 'auto', 'frame_rate_hz': 10.0,
            'segment': 64, 'detrend': 'linear',
            'f_low': 0.0, 'f_high': 0.0, 'value_percentile': 99.5,
        }

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField(
                'output', 'select', 'rgb', label='Output',
                help='The D-FFOCT colour map, or one of the maps behind it',
                options=_OUTPUTS, option_labels=tuple(_OUTPUT_LABELS[o] for o in _OUTPUTS),
            ),
            ParamField(
                'frame_rate_from', 'select', 'auto', label='Frame rate from',
                help=_RATE_FROM_HELP, options=_RATE_FROM,
                option_labels=tuple(_RATE_FROM_LABELS[o] for o in _RATE_FROM),
            ),
            ParamField(
                'frame_rate_hz', 'float', 10.0, label='Frame rate',
                help='Used when the stack records no frame interval or time scale',
                min=0.001, max=100000.0, decimals=3, suffix='Hz',
            ),
            ParamField(
                'segment', 'int', 64, label='Segment length',
                help='Welch segment in frames; frequency resolution is rate / segment',
                min=8, max=4096,
            ),
            ParamField(
                'detrend', 'select', 'linear', label='Detrend',
                help='Remove a linear trend per pixel so slow bleaching is not read as dynamics',
                options=DETREND_MODES,
            ),
            ParamField(
                'f_low', 'float', 0.0, label='Hue: lowest frequency',
                help='Frequency shown as blue', min=0.0, max=100000.0, decimals=3, suffix='Hz',
            ),
            ParamField(
                'f_high', 'float', 0.0, label='Hue: highest frequency',
                help='Frequency shown as red; 0 = half the frame rate',
                min=0.0, max=100000.0, decimals=3, suffix='Hz',
            ),
            ParamField(
                'value_percentile', 'float', 99.5, label='Brightness percentile',
                help='Percentile of the standard deviation map shown as full brightness',
                min=50.0, max=100.0, decimals=1, suffix='%',
            ),
        )

    @property
    def applies_to(self) -> Callable[[ProcessingResult], bool]:
        return self._is_time_stack

    def output_spec(self, params: dict | None = None, input_specs=None) -> OutputSpec:
        kind = "rgb" if (params or {}).get("output", "rgb") == "rgb" else "image"
        return OutputSpec(ports=("out",), kind=kind)

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        widget = QtWidgets.QWidget(parent)
        layout = QtWidgets.QFormLayout(widget)

        output_combo = QtWidgets.QComboBox()
        for option in _OUTPUTS:
            output_combo.addItem(_OUTPUT_LABELS[option], option)
        output_combo.setToolTip("The D-FFOCT colour map, or one of the maps behind it")
        layout.addRow("Output:", output_combo)

        def spin(minimum, maximum, value, decimals, suffix, tip):
            box = QtWidgets.QDoubleSpinBox()
            box.setDecimals(decimals)
            box.setRange(minimum, maximum)
            box.setValue(value)
            box.setSuffix(suffix)
            box.setToolTip(tip)
            return box

        rate_from_combo = QtWidgets.QComboBox()
        for option in _RATE_FROM:
            rate_from_combo.addItem(_RATE_FROM_LABELS[option], option)
        rate_from_combo.setToolTip(_RATE_FROM_HELP)
        layout.addRow("Frame rate from:", rate_from_combo)

        rate_spin = spin(0.001, 100000.0, 10.0, 3, " Hz",
                         "Used when the stack records no frame interval or time scale")
        layout.addRow("Frame rate:", rate_spin)

        segment_spin = QtWidgets.QSpinBox()
        segment_spin.setRange(8, 4096)
        segment_spin.setValue(64)
        segment_spin.setToolTip("Welch segment in frames; frequency resolution is rate / segment")
        layout.addRow("Segment length:", segment_spin)

        detrend_combo = QtWidgets.QComboBox()
        detrend_combo.addItems(list(DETREND_MODES))
        detrend_combo.setCurrentText("linear")
        detrend_combo.setToolTip(
            "Remove a linear trend per pixel so slow bleaching is not read as dynamics")
        layout.addRow("Detrend:", detrend_combo)

        low_spin = spin(0.0, 100000.0, 0.0, 3, " Hz", "Frequency shown as blue")
        layout.addRow("Hue: lowest frequency:", low_spin)
        high_spin = spin(0.0, 100000.0, 0.0, 3, " Hz",
                         "Frequency shown as red; 0 = half the frame rate")
        layout.addRow("Hue: highest frequency:", high_spin)

        percentile_spin = spin(50.0, 100.0, 99.5, 1, " %",
                               "Percentile of the standard deviation map shown as full brightness")
        layout.addRow("Brightness percentile:", percentile_spin)

        def get_values():
            return {
                "output": output_combo.currentData(),
                "frame_rate_from": rate_from_combo.currentData(),
                "frame_rate_hz": float(rate_spin.value()),
                "segment": int(segment_spin.value()),
                "detrend": detrend_combo.currentText(),
                "f_low": float(low_spin.value()),
                "f_high": float(high_spin.value()),
                "value_percentile": float(percentile_spin.value()),
            }

        widget.get_values = get_values
        return widget

    # -- the run -------------------------------------------------------------------------

    def apply(self, result: ProcessingResult, params: dict) -> ProcessingResult:
        params = {**self.default_params(), **params}
        labels = axis_labels_for_result(result)
        scales = axis_scales_for_result(result)
        t_axis = self._time_axis(labels, len(labels))
        data = result.data
        # Time first; a lazy stack already in that order is read block by block.
        stack = data if t_axis == 0 else np.moveaxis(np.asarray(data), t_axis, 0)
        fs, fs_source = self.resolve_frame_rate(result, labels, scales, t_axis, params)

        maps = dynamic_contrast_maps(
            stack, fs, segment=int(params["segment"]), detrend=str(params["detrend"]),
        )
        output = str(params["output"])
        if output not in _OUTPUTS:
            raise ValueError(f"output must be one of {_OUTPUTS}, got {output!r}")
        spatial_labels = [label for i, label in enumerate(labels) if i != t_axis]
        spatial_scales = [scale for i, scale in enumerate(scales) if i != t_axis]
        unit = getattr(result, "scale_unit", "px")
        info = {
            "operation": self.id, "frame_rate_hz": fs, "frame_rate_source": fs_source,
            "frequency_resolution_hz": maps.frequency_resolution_hz,
            "segment": maps.nperseg, "detrend": params["detrend"],
        }
        recorded = dict(params, frame_rate_hz=fs, frame_rate_source=fs_source,
                        frequency_resolution_hz=maps.frequency_resolution_hz)

        if output == "rgb":
            f_high = float(params["f_high"])
            rgb = dynamic_contrast_rgb(
                maps, f_low=float(params["f_low"]), f_high=f_high if f_high > 0 else None,
                value_percentile=float(params["value_percentile"]),
            )
            return RGBResult(
                name=f"{result.name} (dynamic contrast)",
                data=rgb,
                axis_labels=[*spatial_labels, "RGB"],
                source_result=result.name,
                source_channel_axis=labels[t_axis],
                axis_scales=[*spatial_scales, 1.0],
                scale_unit=unit,
                params=recorded,
            )
        data = maps.named(output)
        return ArrayProcessingResult(
            name=f"{result.name} ({_OUTPUT_LABELS[output]})",
            data=data,
            axis_labels=spatial_labels,
            display_levels=finite_range(data),
            axis_scales=spatial_scales,
            scale_unit=unit,
            metadata={**info, "map": output},
        )

    @staticmethod
    def resolve_frame_rate(result, labels, scales, t_axis, params) -> tuple[float, str]:
        """Frame rate in Hz and where it came from.

        With ``frame_rate_from`` = ``parameter``, the ``frame_rate_hz``
        parameter. With ``auto``, in order: a frame interval (s) or rate (Hz)
        in the result's metadata; the scale of an axis labelled T (seconds
        per frame) unless it is exactly 1, which is a plain frame index; the
        parameter. An unlabelled first axis is never read as seconds: its
        scale may be a z step.
        """
        if str(params.get("frame_rate_from", "auto")) == "parameter":
            return float(params["frame_rate_hz"]), "parameter"
        metadata = getattr(result, "metadata", None) or {}
        for key in _INTERVAL_KEYS:
            try:
                interval = float(metadata.get(key))
            except (TypeError, ValueError):
                continue
            if interval > 0 and np.isfinite(interval):
                return 1.0 / interval, key
        for key in _RATE_KEYS:
            try:
                rate = float(metadata.get(key))
            except (TypeError, ValueError):
                continue
            if rate > 0 and np.isfinite(rate):
                return rate, key
        labelled_t = t_axis < len(labels) and str(labels[t_axis]).lower() == "t"
        if labelled_t:
            from_axis = frame_rate_from_axis(scales[t_axis] if t_axis < len(scales) else None)
            if from_axis is not None:
                return from_axis, "T axis scale"
        return float(params["frame_rate_hz"]), "parameter"

    @staticmethod
    def _time_axis(labels: list[str], ndim: int) -> int:
        lowered = [str(label).lower() for label in labels]
        return lowered.index("t") if "t" in lowered else 0

    @classmethod
    def _is_time_stack(cls, result: ProcessingResult) -> bool:
        """A 3-D stack with an axis labelled T, or an unlabelled first axis
        (not one labelled Z, C, Y or X: a Z stack is not a time series)."""
        shape = shape_for_result(result)
        if len(shape) != 3:
            return False
        lowered = [str(label).lower() for label in axis_labels_for_result(result)]
        if "t" in lowered:
            return shape[lowered.index("t")] >= 4
        if lowered and lowered[0] in _NOT_TIME:
            return False
        return shape[0] >= 4
