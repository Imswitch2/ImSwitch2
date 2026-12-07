"""The plane a processor preview computes on, and which processors may preview.

A processor panel's **Preview** runs the processor on the 2-D plane the viewer
shows now (the current slider positions, so for multi-channel data the channel
on screen), never on the whole stack. This module is the Qt-free half of that:

* :func:`can_preview` -- whether a processor opted in (``supports_preview``)
  and keeps the pixel grid (``preserves_grid``), so one plane's output can be
  drawn over the plane it came from;
* :func:`find_display_layer` -- the viewer layer showing a result;
* :func:`displayed_plane` -- a snapshot (a copy) of the plane on screen as a
  small 2-D result, with what is needed to draw the preview over it;
* :func:`preview_instance` -- a fresh processor to run, so a preview cannot
  change anything the panel's processor keeps.

Only the Y-X plane is previewed: the opted-in processors filter in Y/X, and a
preview of an X-Z view would compute something a full run never does.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

import numpy as np

#: The class attribute a processor sets to offer **Preview** in its panel.
PREVIEW_ATTRIBUTE = "supports_preview"
#: Axis labels of the spatial plane, when a result names them.
SPATIAL_AXES = ("Y", "X")


def can_preview(processor) -> tuple[bool, str]:
    """``(ok, reason)``: whether ``processor`` offers a single-plane preview.

    It must opt in with ``supports_preview = True``, keep the pixel grid
    (``preserves_grid = True``: the preview is drawn over the plane it came
    from) and take one input.
    """
    name = getattr(processor, "name", "This processor")
    if not getattr(processor, PREVIEW_ATTRIBUTE, False):
        return False, f"{name} does not offer a preview."
    if getattr(processor, "preserves_grid", None) is not True:
        return False, f"{name} changes the pixel grid, so it cannot be previewed over the image."
    if getattr(processor, "max_inputs", 1) != 1:
        return False, f"{name} takes several inputs, so it cannot be previewed."
    return True, ""


def preview_instance(processor):
    """A processor of the same class to run the preview with.

    A fresh instance where the class can be built without arguments (every
    registered processor can), else a shallow copy: whatever ``apply`` keeps
    on itself (a cached model, the last parameters) then stays off the panel's
    processor.
    """
    try:
        return type(processor)()
    except Exception:
        return copy.copy(processor)


@dataclass(frozen=True)
class PlaneSnapshot:
    """One plane of a result as shown on screen, ready to preview."""

    #: The plane as a 2-D result (a copy), axes in the input's own order.
    result: object
    #: ``(label, index)`` of every axis the plane was cut at, e.g. ``(("Z", 3),)``.
    position: tuple = ()
    #: Whether the layer shows the plane transposed relative to ``result``.
    transposed: bool = False
    #: The viewer's slider positions the snapshot was taken at.
    step: tuple = ()
    #: Scale and translate of the plane on screen (world units, 2 values each).
    scale: tuple = (1.0, 1.0)
    translate: tuple = (0.0, 0.0)
    metadata: dict = field(default_factory=dict)

    def describe(self) -> str:
        """``"Z 3, C 1"`` -- where the plane sits, for the status line."""
        return ", ".join(f"{label} {index}" for label, index in self.position)


def _labels(result) -> list[str]:
    from imswitch.improcess.processors._axis_split import axis_labels_for_result

    return [str(label) for label in axis_labels_for_result(result)]


def _metadata(layer) -> dict:
    metadata = getattr(layer, "metadata", None)
    return metadata if isinstance(metadata, dict) else {}


def find_display_layer(viewer, result, *, exclude_names=()):
    """The viewer layer showing ``result``, or None.

    Matched by the result's id, which the render path writes onto each layer
    (``result_uid``), and for one component of a result (a display layer
    offered as an input) also by the component's name. Falls back to the
    active image layer when it has exactly the input's shape.
    """
    from imswitch.imcommon.algorithms.layer_selection import active_image_layer, is_image_layer

    if viewer is None or result is None:
        return None
    source = getattr(result, "source_result", None)
    component = getattr(result, "component", None)
    uids = {getattr(result, "result_uid", None)}
    if source is not None:
        uids.add(getattr(source, "result_uid", None))
    uids.discard(None)
    try:
        layers = list(viewer.layers)
    except Exception:
        layers = []
    candidates = [
        layer for layer in layers
        if is_image_layer(layer, exclude_names=exclude_names)
        and _metadata(layer).get("result_uid") in uids
    ]
    if component is not None:
        named = [layer for layer in candidates if _metadata(layer).get("component") == component]
        candidates = named or candidates
    if candidates:
        return candidates[0]
    active = active_image_layer(viewer, exclude_names=exclude_names)
    data = getattr(result, "data", None)
    if active is not None and data is not None and tuple(np.shape(active.data)) == tuple(np.shape(data)):
        return active
    return None


def _layer_labels(layer, result_labels, result_shape) -> list[str]:
    """The axis label of each dimension of ``layer``."""
    shape = tuple(np.shape(layer.data))
    recorded = _metadata(layer).get("axes")
    if recorded and len(recorded) == len(shape):
        return [str(item.get("label", index)) for index, item in enumerate(recorded)]
    labels = _metadata(layer).get("axis_labels")
    if labels and len(labels) == len(shape):
        return [str(label) for label in labels]
    if shape == tuple(result_shape):
        return list(result_labels)
    return [f"D{index}" for index in range(len(shape) - 2)] + list(result_labels[-2:])


def spatial_plane_axes(labels) -> tuple[str, str]:
    """The result's Y/X axes, else its last two."""
    labels = list(labels)
    if all(axis in labels for axis in SPATIAL_AXES):
        return SPATIAL_AXES
    return labels[-2], labels[-1]


def displayed_plane(result, layer, current_step) -> PlaneSnapshot:
    """Copy the plane of ``result`` that ``layer`` shows at ``current_step``.

    Raises ``ValueError`` with a plain sentence when the view cannot be
    previewed (not the Y-X plane, or the layer does not show this input).
    """
    data = getattr(result, "data", None)
    if data is None or len(np.shape(data)) < 2:
        raise ValueError("The selected input is not an image.")
    shape = tuple(int(size) for size in np.shape(data))
    labels = _labels(result)
    plane_axes = spatial_plane_axes(labels)
    layer_shape = tuple(int(size) for size in np.shape(layer.data))
    layer_labels = _layer_labels(layer, labels, shape)
    on_screen = tuple(_metadata(layer).get("plane_axes") or layer_labels[-2:])
    if set(on_screen) != set(plane_axes):
        raise ValueError(
            f"Preview works on the {plane_axes[0]}-{plane_axes[1]} view; "
            f"the viewer shows {on_screen[0]}-{on_screen[1]}."
        )

    step = tuple(int(value) for value in (current_step or ()))
    # napari lines a layer up with the viewer's trailing dimensions.
    offset = max(0, len(step) - len(layer_shape))
    shown_at = {}
    for axis, label in enumerate(layer_labels):
        if label in plane_axes:
            continue
        world = offset + axis
        shown_at[label] = step[world] if world < len(step) else 0

    indexer = []
    position = []
    for axis, label in enumerate(labels):
        if label in plane_axes:
            indexer.append(slice(None))
            continue
        if label in shown_at:
            index = shown_at[label]
        elif shape[axis] == 1:
            index = 0
        else:
            raise ValueError(f"The image on screen does not show the input's {label} axis.")
        index = min(max(int(index), 0), shape[axis] - 1)
        indexer.append(index)
        position.append((label, index))

    plane = np.array(data[tuple(indexer)], copy=True)
    kept = [label for label in labels if label in plane_axes]
    transposed = tuple(kept) != tuple(on_screen)
    screen_shape = plane.shape[::-1] if transposed else plane.shape
    if tuple(screen_shape) != tuple(layer_shape[-2:]):
        raise ValueError("The image on screen does not match the selected input.")

    from imswitch.improcess.model.array_result import ArrayProcessingResult
    from imswitch.improcess.processors._axis_split import axis_scales_for_result

    scales = axis_scales_for_result(result)
    plane_scales = [scales[labels.index(label)] for label in kept]
    plane_result = ArrayProcessingResult(
        name=f"{getattr(result, 'name', 'image')} (preview plane)",
        data=plane,
        axis_labels=kept,
        axis_scales=plane_scales,
        scale_unit=getattr(result, "scale_unit", "px") or "px",
        metadata=dict(getattr(result, "metadata", None) or {}),
    )
    return PlaneSnapshot(
        result=plane_result,
        position=tuple(position),
        transposed=transposed,
        step=step,
        scale=tuple(_trailing(getattr(layer, "scale", None), 1.0)),
        translate=tuple(_trailing(getattr(layer, "translate", None), 0.0)),
        metadata={"plane_axes": list(on_screen)},
    )


def _trailing(values, default: float) -> list[float]:
    try:
        values = [float(value) for value in values]
    except Exception:
        values = []
    return values[-2:] if len(values) >= 2 else [default, default]


def preview_plane_data(outcome_result, snapshot: PlaneSnapshot) -> np.ndarray:
    """The preview's pixels in screen order, checked to cover the plane."""
    data = np.asarray(getattr(outcome_result, "data", outcome_result))
    expected = np.shape(snapshot.result.data)
    if data.shape != tuple(expected):
        raise ValueError("The preview did not keep the image's size, so it cannot be drawn over it.")
    return data.T if snapshot.transposed else data


__all__ = [
    "PREVIEW_ATTRIBUTE",
    "PlaneSnapshot",
    "can_preview",
    "displayed_plane",
    "find_display_layer",
    "preview_instance",
    "preview_plane_data",
    "spatial_plane_axes",
]
