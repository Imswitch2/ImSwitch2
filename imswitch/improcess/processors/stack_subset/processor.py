"""Crop/substack a result by axis ranges."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Callable

import numpy as np
from qtpy import QtWidgets

from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.lazy_array import LazySubsetArray
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.processors._axis_split import (
    axis_labels_for_result,
    axis_scales_for_result,
    shape_for_result,
)
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.processors.base import Processor, ProcessorInputError


class StackSubsetProcessor(Processor):
    """Create a cropped/substack result while preserving axis dimensionality."""

    name = "Crop/Substack"
    id = "stack-subset"
    category = "Dimensions and channels"
    kinds = ("image", "composite")
    output_kind = "image"

    @classmethod
    def default_params(cls) -> dict:
        return {'ranges': [], 'copy': False}

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField(
                'ranges', 'json', [], label='Ranges',
                help='One object per axis to crop: {"axis": 0, "start": 0, "stop": 10, "step": 1}; axis is the 0-based index, stop is exclusive, step optional',
            ),
            ParamField('copy', 'bool', False, label='Copy data'),
        )

    @property
    def applies_to(self) -> Callable[[ProcessingResult], bool]:
        return lambda result: len(shape_for_result(result)) >= 2

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        """The same range table and ROI chooser the toolbar dialog shows.

        It used to be a text field taking ``Z=0:10,T=0:5:2`` while the toolbar
        opened a per-axis table -- two ways to do one thing, which is how only
        one of them came to offer cropping from an ROI. ``setResult`` is what
        the panel calls when its input changes; the table has to know the
        axes and their sizes, which the generic panel has no way to guess.
        """
        from imswitch.improcess.view.StackSubsetDialog import StackSubsetRangesWidget

        return StackSubsetRangesWidget(parent=parent)

    def apply(self, result: ProcessingResult, params: dict) -> ProcessingResult:
        ranges = normalize_subset_ranges(
            params.get("ranges", []),
            labels=axis_labels_for_result(result),
            shape=shape_for_result(result),
            input_name=str(getattr(result, "name", "")),
        )
        return subset_result(
            result,
            ranges,
            copy=bool(params.get("copy", False)),
        )


def subset_result(
    result: ProcessingResult,
    ranges: Sequence[dict],
    *,
    copy: bool = False,
) -> ArrayProcessingResult:
    """Return a sliced result, preserving rank and axis metadata."""
    data = result.data
    shape = shape_for_result(result)
    labels = axis_labels_for_result(result)
    scales = axis_scales_for_result(result)
    slices = [slice(None)] * len(shape)
    range_metadata = []

    for spec in ranges:
        axis = int(spec["axis"])
        step = int(spec.get("step", 1))
        slices[axis] = slice(int(spec["start"]), int(spec["stop"]), step)
        if step != 1:
            scales[axis] = float(scales[axis]) * step
        range_metadata.append(
            {
                "axis": axis,
                "label": labels[axis],
                "start": int(spec["start"]),
                "stop": int(spec["stop"]),
                "step": step,
            }
        )

    if copy:
        subset = np.array(data[tuple(slices)], copy=True)
    elif isinstance(data, np.ndarray):
        subset = data[tuple(slices)]
    elif hasattr(data, "__getitem__"):
        subset = LazySubsetArray(data, tuple(slices), source_shape=shape)
    else:
        subset = np.asarray(data)[tuple(slices)]

    # A subset stays on the same pixel grid only while the *spatial* axes are
    # untouched: trimming Z or T keeps every pixel where it was, but cropping
    # in Y/X moves the origin, so coordinates from the source no longer point
    # at the same features.
    spatial_axes = range(max(0, len(shape) - 2), len(shape))
    same_grid = all(
        (slices[axis].start or 0) == 0
        and (slices[axis].stop is None or slices[axis].stop == shape[axis])
        and (slices[axis].step in (None, 1))
        for axis in spatial_axes
        if axis < len(slices) and isinstance(slices[axis], slice)
    )

    subset_result = ArrayProcessingResult(
        name=f"{result.name} (subset)",
        data=subset,
        axis_labels=labels,
        view_modes=list(getattr(result, "view_modes", [])),
        display_levels=getattr(result, "display_levels", None),
        axis_scales=scales,
        scale_unit=getattr(result, "scale_unit", "px"),
        metadata={
            "source_result": result.name,
            "operation": StackSubsetProcessor.id,
            "ranges": range_metadata,
            "copied": bool(copy),
        },
    )
    return subset_result.adopt_identity_from(result, same_grid=same_grid)


def planes_result(
    result: ProcessingResult,
    axis: int,
    planes: Sequence[int],
    *,
    name: str,
    operation: str,
    metadata: Mapping | None = None,
) -> ArrayProcessingResult:
    """The planes ``planes`` of ``result`` along ``axis``, in that order, as a
    new result: a substack made of any planes rather than a range.

    Rank, axis labels, calibration, view modes and display levels are those of
    the source, and the result stays on its pixel grid (Y/X are untouched),
    as :func:`subset_result` does for a range. A dask source stays lazy; any
    other source is read one plane at a time, so only the chosen planes are
    ever loaded.
    """
    shape = shape_for_result(result)
    labels = axis_labels_for_result(result)
    scales = axis_scales_for_result(result)
    planes = [int(plane) for plane in planes]
    if not planes:
        raise ValueError("A substack needs at least one plane")
    if any(plane < 0 or plane >= shape[axis] for plane in planes):
        raise ProcessorInputError(
            f"Plane outside axis {labels[axis]} of {getattr(result, 'name', '')!r} "
            f"(it has {shape[axis]})"
        )
    data = result.data
    from imswitch.improcess.model.lazy_array import is_dask_array

    if isinstance(data, np.ndarray) or is_dask_array(data):
        key = [slice(None)] * len(shape)
        key[axis] = planes
        subset = data[tuple(key)]
    else:
        def plane(index):
            key = [slice(None)] * len(shape)
            key[axis] = slice(index, index + 1)
            return np.asarray(data[tuple(key)])

        subset = np.concatenate([plane(index) for index in planes], axis=axis)

    output = ArrayProcessingResult(
        name=name,
        data=subset,
        axis_labels=labels,
        view_modes=list(getattr(result, "view_modes", [])),
        display_levels=getattr(result, "display_levels", None),
        axis_scales=scales,
        scale_unit=getattr(result, "scale_unit", "px"),
        metadata={
            "source_result": result.name,
            "operation": operation,
            "axis": labels[axis],
            "planes": planes,
            **dict(metadata or {}),
        },
    )
    if hasattr(result, "getDisplayColormap") and hasattr(output, "setDisplayColormap"):
        try:
            output.setDisplayColormap(result.getDisplayColormap())
        except Exception:
            pass
    return output.adopt_identity_from(result, same_grid=True)


def normalize_subset_ranges(
    ranges,
    *,
    labels: Sequence[str],
    shape: Sequence[int],
    input_name: str = "",
) -> tuple[dict, ...]:
    """Normalize user/GUI range specs to validated axis/start/stop/step dicts."""
    normalized = []
    if isinstance(ranges, Mapping):
        iterable = [
            {"axis": axis, "start": value[0], "stop": value[1], "step": value[2] if len(value) > 2 else 1}
            for axis, value in ranges.items()
        ]
    else:
        iterable = list(ranges or [])

    seen_axes = set()
    for spec in iterable:
        axis = _resolve_spec_axis(spec, labels)
        if axis in seen_axes:
            raise ValueError(f"Duplicate subset range for axis {axis}")
        seen_axes.add(axis)
        size = int(shape[axis])
        start = 0 if spec.get("start") is None else int(spec.get("start"))
        stop = size if spec.get("stop") is None else int(spec.get("stop"))
        step = 1 if spec.get("step") is None else int(spec.get("step"))
        if step < 1:
            raise ValueError("Subset step must be at least 1")
        if start < 0 or stop > size or start >= stop:
            label = labels[axis] if axis < len(labels) else str(axis)
            where = f" of '{input_name}'" if input_name else ""
            raise ProcessorInputError(
                f"Invalid subset range for axis {label}: start={start}, stop={stop}, "
                f"but the axis{where} has {size} pixels. The range was probably set "
                "for a different image; choose the image in the panel again."
            )
        normalized.append({"axis": axis, "start": start, "stop": stop, "step": step})
    return tuple(normalized)


def _resolve_spec_axis(spec, labels: Sequence[str]) -> int:
    """The axis a range is for: its **label** when it has one, else its index.

    The panel's table is built for the result it was last shown, while a run
    may be given a component of it with a different axis order (MoNaLISA's
    whole result has a Base axis its signal component lacks), so an index
    alone points at the wrong axis there. A label survives; the index is the
    fallback for specs written by hand.
    """
    label = spec.get("label")
    if label is None:
        return _resolve_axis(spec.get("axis"), labels)
    if str(label).lower() not in [str(item).lower() for item in labels]:
        raise ProcessorInputError(
            f"This image has no axis {label!r} to crop (its axes are {list(labels)}); "
            "the range was set for a different image."
        )
    return _resolve_axis(label, labels)


def _resolve_axis(axis, labels: Sequence[str]) -> int:
    if axis is None:
        raise ValueError("Subset range is missing an axis")
    if isinstance(axis, int):
        index = axis
    else:
        text = str(axis)
        if text.isdigit():
            index = int(text)
        elif text.lower().startswith("axis") and text[4:].isdigit():
            index = int(text[4:])
        else:
            lowered = [label.lower() for label in labels]
            try:
                index = lowered.index(text.lower())
            except ValueError as exc:
                raise ValueError(f"Unknown subset axis {axis!r}") from exc
    if index < 0 or index >= len(labels):
        raise ProcessorInputError(f"Subset axis index {index} outside result rank {len(labels)}")
    return index


__all__ = [
    "LazySubsetArray",
    "StackSubsetProcessor",
    "normalize_subset_ranges",
    "planes_result",
    "subset_result",
]
