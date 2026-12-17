"""Where the pixels of a point scan are, in the scanners' micrometres.

The one rule for this, shared by ImControl (live point-scan frames carry it,
the bead calibration reads it from recordings) and ImProcess (a recording's
placement in the sample frame): a scan built by the galvo designer puts its
pixels at fixed positions that follow from the scan's centre, length and step
per device, and from whether the fast axis was swept or stepped.

Pure Python and numpy: no Qt, napari or either app package, so both apps can
use it (AGENTS.md: the packages do not import each other).

:class:`FrameGeometry` and :class:`AxisGeometry` describe one scan generation;
:func:`frame_geometry_from_scan` builds one from the designer's parameters;
:func:`scan_geometry_from_attributes` from a recording's ``ScanStage:*``
metadata and image shape.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any, Mapping, Optional, Sequence, Tuple

import numpy as np

__all__ = [
    "AxisGeometry",
    "FrameGeometry",
    "ScanGeometryError",
    "default_fast_axis_swept",
    "frame_geometry_from_scan",
    "pixels_for_length_step",
    "scan_geometry_from_attributes",
]


class ScanGeometryError(ValueError):
    """A recording's scan metadata does not say where its pixels are."""


def pixels_for_length_step(length, step) -> int:
    """Canonical pixel/step count for one scan axis: ``round(length / step)``.

    Single source of truth for ``pixels = axis_length / axis_step_size`` so the
    GUI display, ``getDimsScan()``, the digital ``Nx``/``Ny``, and the scan
    signal designers cannot drift onto different rounding rules again (they
    previously used a mix of ``round`` / ``int`` / ``ceil``, so the GUI pixel
    count, the recorded OME dimensions, and the real number of scanned lines all
    disagreed for non-divisible ratios). Returns at least 1 for any active axis
    (``step != 0``), matching the designers' "always run one position" guard.
    """
    step = float(step)
    if step == 0:
        return 1
    return max(1, int(round(float(length) / step)))


@dataclass(frozen=True)
class AxisGeometry:
    """One scanned axis: which device moved, and where its pixels are.

    ``first_um`` is the centre of the first pixel along the axis, in the
    device's own micrometres; pixel ``j`` is centred at
    ``first_um + j * step_um``.
    """

    device: str
    step_um: float
    count: int
    first_um: float

    def position_um(self, index: float) -> float:
        """Centre of (fractional) pixel ``index`` along this axis."""
        return self.first_um + float(index) * self.step_um


@dataclass(frozen=True)
class FrameGeometry:
    """Where the pixels of one scan generation are.

    ``axes`` are the scanned axes in scan order, fast axis first -- the order
    of ``scanInfoDict['img_dims']``. A published frame's last ``len(axes)``
    array dimensions are these axes reversed (rows are the second axis,
    columns the first).
    """

    axes: Tuple[AxisGeometry, ...]
    run: Optional[int] = None
    iteration: Optional[int] = None

    def to_dict(self) -> dict:
        return {
            'axes': [asdict(axis) for axis in self.axes],
            'run': self.run,
            'iteration': self.iteration,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> 'FrameGeometry':
        return cls(
            axes=tuple(
                AxisGeometry(
                    device=str(axis['device']),
                    step_um=float(axis['step_um']),
                    count=int(axis['count']),
                    first_um=float(axis['first_um']),
                )
                for axis in data.get('axes', ())
            ),
            run=data.get('run'),
            iteration=data.get('iteration'),
        )


def frame_geometry_from_scan(
    analogParameterDict: Mapping[str, Sequence[Any]],
    scanInfoDict: Mapping[str, Any],
    *,
    run: Optional[int] = None,
    iteration: Optional[int] = None,
) -> FrameGeometry:
    """Pixel positions of a scan built by the galvo designer.

    Follows the designer's own conventions, for any length -- a length need
    not be a whole number of steps:

    * a smoothly swept fast axis sweeps ``centre +- length / 2`` at one step
      per dwell, so its first pixel is centred at ``centre - length/2 +
      step/2``;
    * a stepped axis visits ``axis_pixel_positions``, centred on the axis
      centre: ``centre - (N - 1)/2 * step``; a virtual ('mock') stepped axis
      is re-zeroed by the designer, so its first pixel is at 0.

    ``scanInfoDict['axis_names']`` and ``['smooth_axes']`` say which devices
    are active, in scan order; ``img_dims`` gives their pixel counts.
    """
    targets = list(analogParameterDict['target_device'])
    names = list(scanInfoDict['axis_names'])
    dims = list(scanInfoDict['img_dims'])
    smooth = list(scanInfoDict.get('smooth_axes', [False] * len(names)))
    axes = []
    for position, name in enumerate(names):
        index = targets.index(name)
        length = float(analogParameterDict['axis_length'][index])
        step = float(analogParameterDict['axis_step_size'][index])
        centre = float(analogParameterDict['axis_centerpos'][index])
        count = int(dims[position])
        if count != pixels_for_length_step(length, step):
            raise ValueError(
                f'{name}: scan info has {count} pixels, but length {length} '
                f'at step {step} gives {pixels_for_length_step(length, step)}'
            )
        swept = position == 0 and bool(smooth[position])
        if swept:
            first = centre - length / 2.0 + step / 2.0
        elif 'mock' in name.lower():
            first = 0.0
        else:
            first = centre - (count - 1) / 2.0 * step
        axes.append(AxisGeometry(device=name, step_um=step, count=count,
                                 first_um=first))
    return FrameGeometry(axes=tuple(axes), run=run, iteration=iteration)


# --------------------------------------------------------------------------
# from a recording
# --------------------------------------------------------------------------

def _seq(value) -> list:
    """A recorded list: a JSON string, a numpy array or a list (bytes decoded)."""
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        text = value.decode() if isinstance(value, bytes) else value
        try:
            loaded = json.loads(text)
        except (ValueError, TypeError):
            return [text]
        return list(loaded) if isinstance(loaded, list) else [loaded]
    return [v.decode() if isinstance(v, bytes) else v for v in np.asarray(value, dtype=object).ravel().tolist()]


def default_fast_axis_swept(fast_device: str) -> bool:
    """Whether a fast axis was swept when nothing records it: the scan
    designer's default without device properties (``is_smooth_scan_axis``):
    swept unless the device is a virtual 'mock' axis."""
    return 'mock' not in str(fast_device).lower()


def _check_layout(attrs: Mapping[str, Any], names: Sequence[str], label: str) -> None:
    """Refuse a layout whose rows are not the slow axis, or a scan that is not forward."""
    text = attrs.get("AcquisitionLayout:json")
    if not text:
        return
    try:
        layout = json.loads(text if isinstance(text, str) else bytes(text).decode())
    except (ValueError, TypeError):
        return
    loops = {loop.get("device"): loop for loop in layout.get("event_loops") or []}
    storage = list(layout.get("storage_axes") or [])
    fast, slow = names[0], names[1]
    if fast in loops and slow in loops and storage:
        fast_axis, slow_axis = loops[fast].get("storage_axis"), loops[slow].get("storage_axis")
        if fast_axis in storage and slow_axis in storage and storage.index(slow_axis) > storage.index(fast_axis):
            raise ScanGeometryError(f"{label}: the recording stores {fast} along rows; "
                                    "rows must be the slow axis")
    for step in layout.get("traversal") or []:
        if str(step.get("order", "forward")) != "forward" or step.get("parity_loops"):
            raise ScanGeometryError(f"{label}: bidirectional/snake scans are not supported")


def scan_geometry_from_attributes(attrs: Mapping[str, Any], image_shape: Sequence[int], *,
                                  fast_axis_swept: bool | None = None,
                                  swept_by_device: Mapping[str, bool] | None = None,
                                  label: str = "the recording") -> tuple[dict, list[str]]:
    """The scan geometry of a 2-D point-scan image (``{"axes": [...]}``, fast
    axis first) from a recording's ``ScanStage:*`` metadata, and notes.

    ``image_shape`` is ``(rows, cols)`` (the last two of a stack's shape): rows
    are the slow axis, columns the fast one. When a length is not a whole
    number of steps, the fast axis' first pixel depends on whether it was
    swept: ``fast_axis_swept`` when given, else ``ScanStage:smooth_axes``
    when recorded, else ``swept_by_device`` (what the setup declares per
    device), else the designer's default -- and in the last case a note says
    which was assumed and how far the other choice would move the scan.
    Raises :class:`ScanGeometryError` naming what is missing; ``label`` (a
    file name) starts every message.
    """
    def required(key):
        value = attrs.get(key)
        if value is None:
            raise ScanGeometryError(
                f"{label} has no {key!r}; pass the scan geometry explicitly "
                "(scan_geometry={'axes': [{'device', 'step_um', 'first_um'}, ...]}, fast axis first)")
        return _seq(value)

    devices = [str(d) for d in required("ScanStage:target_device")]
    lengths = [float(v) for v in required("ScanStage:axis_length")]
    steps = [float(v) for v in required("ScanStage:axis_step_size")]
    centres = [float(v) for v in required("ScanStage:axis_centerpos")]
    names = [str(d) for d in _seq(attrs.get("ScanStage:scan_axis_devices")) if str(d) != "None"]
    if not names:
        names = [str(d) for d in required("ScanStage:scan_dim_target_device") if str(d) != "None"]
    if len(names) != 2:
        raise ScanGeometryError(f"{label}: the scan moved {len(names)} axes ({names}); a 2-D scan of two axes is needed")
    rows, cols = (int(n) for n in tuple(image_shape)[-2:])
    _check_layout(attrs, names, label)
    analog = {"target_device": devices, "axis_length": lengths, "axis_step_size": steps, "axis_centerpos": centres}
    candidates = {}
    for swept in (True, False):
        info = {"axis_names": names, "img_dims": [cols, rows], "smooth_axes": [swept, False]}
        try:
            candidates[swept] = frame_geometry_from_scan(analog, info).to_dict()
        except (ValueError, KeyError, IndexError) as error:
            raise ScanGeometryError(f"{label}: the scan metadata does not fit the image "
                                    f"({rows} x {cols}): {error}") from None
    notes: list[str] = []
    firsts = {s: [a["first_um"] for a in g["axes"]] for s, g in candidates.items()}
    if fast_axis_swept is None:
        recorded = _seq(attrs.get("ScanStage:smooth_axes"))
        declared = (swept_by_device or {}).get(names[0])
        if recorded:
            fast_axis_swept = bool(recorded[0])
        elif declared is not None:
            fast_axis_swept = bool(declared)
        else:
            fast_axis_swept = default_fast_axis_swept(names[0])
        if not recorded and declared is None and not np.allclose(firsts[True], firsts[False], atol=1e-9):
            shift = float(np.max(np.abs(np.subtract(firsts[True], firsts[False]))))
            notes.append(f"{label}: the fast axis length is not a whole number of steps; its first pixel "
                         f"is placed as for a {'swept (galvo)' if fast_axis_swept else 'stepped'} fast axis "
                         f"({names[0]}), which the recording does not state. The other choice moves the "
                         f"scan by {shift:.3g} µm")
    geometry = candidates[bool(fast_axis_swept)]
    geometry.pop("run", None)
    geometry.pop("iteration", None)
    return geometry, notes
