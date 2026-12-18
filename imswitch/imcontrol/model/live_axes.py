"""What to call the axes of a live frame in the viewer, and the z step to draw.

Qt-free. The viewer needs the names to find z, y and x in 3D (see
``imcommon.view.guitools.napari_camera``) and to label its sliders; the step so
a z-stack is not drawn as cubes of one pixel.

A frame's last two axes are ``y`` and ``x``. The ones before come from the
detector's own names (``displayAxisNames``: an APD or PMT scan: line steps, z),
else from the scan geometry published with the frame, else a lone leading axis
is called ``z``. A z axis whose step is not known keeps the scale 1 and says so:
``z (px)``.
"""
from __future__ import annotations

from typing import Optional, Sequence, Tuple

Z_UNKNOWN_STEP = 'z (px)'


def _name(raw) -> str:
    text = str(raw)
    return text.lower() if text.lower() in ('x', 'y', 'z') else text


def _geometry_axis(geometry, ndim: int, index: int):
    """The scanned axis a frame dimension is, or None. A frame's last
    ``len(axes)`` dimensions are the geometry's axes reversed."""
    if geometry is None:
        return None
    position = ndim - 1 - index
    axes = tuple(geometry.axes)
    return axes[position] if 0 <= position < len(axes) else None


def live_axes(ndim: int, names: Optional[Sequence[str]], scale: Optional[Sequence[float]],
              geometry=None) -> Tuple[Tuple[str, ...], Optional[Tuple[float, ...]]]:
    """``(labels, scale)`` for a frame of ``ndim`` axes.

    ``names``: the detector's name for every axis (length ``ndim``) or None.
    ``scale``: the step per axis, the last given standing for the last axes
    (shorter than ``ndim`` when the leading steps are unknown); returned
    complete when a z step could be taken from ``geometry``, else as it came.
    ``geometry``: the frame's ``FrameGeometry`` or None.
    """
    ndim = int(ndim)
    extra = max(0, ndim - 2)
    labels = []
    for index in range(extra):
        axis = _geometry_axis(geometry, ndim, index)
        if names and len(names) == ndim:
            label = _name(names[index])
        elif axis is not None:
            label = _name(axis.device)
        elif extra == 1:
            label = 'z'
        else:
            label = f'dimension {index}'
        labels.append(label)
    labels += ['y', 'x'][-min(ndim, 2):]

    given = tuple(float(v) for v in scale) if scale is not None else None
    covered = min(ndim, len(given)) if given is not None else 0     # the last `covered` axes
    full = list((1.0,) * (ndim - covered) + (given[-covered:] if covered else ()))
    filled = False
    for index, label in enumerate(labels):
        if label != 'z':
            continue
        if index >= ndim - covered and full[index] != 1.0:
            continue                                  # a step was given
        axis = _geometry_axis(geometry, ndim, index)
        step = float(axis.step_um) if axis is not None else 0.0
        if step > 0:
            full[index] = step
            filled = True
        else:
            labels[index] = Z_UNKNOWN_STEP            # stays 1, and says so
    return tuple(labels), (tuple(full) if filled else scale)


def drop_axes(labels: Sequence[str], axes: Sequence[int]) -> Tuple[str, ...]:
    """``labels`` without the axes ``axes`` (the ones the view sums)."""
    gone = {int(a) for a in axes}
    return tuple(label for index, label in enumerate(labels) if index not in gone)
