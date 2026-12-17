"""A result's place in the sample: from its recording, kept with its grid.

A result loaded from a recording gets the recording's placement
(:func:`attach_recorded_placement`): the 3x3 from its YX pixels to sample µm
(:class:`~imswitch.imcommon.algorithms.transforms.recorded_placement.SamplePlacement`).
It belongs to the pixel grid, so it travels where ``coordinate_space_uid``
does (:meth:`ProcessingResult.adopt_identity_from` with ``same_grid``) and
nowhere else: a filter keeps it, a crop or a resample does not, unless the
step says what its new grid is. It is saved beside the pixels and restored
on reopening (:func:`restore_saved_placement`).

:class:`PlacementTransforms` relates the grids of placed results in one
sample frame: it is the :class:`~imswitch.imcommon.algorithms.spatial_frame.TransformRegistry`
that ``compatibility`` and ``roi_ops.frame_mapping`` already ask for.

Qt- and napari-free.
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

import numpy as np

from imswitch.imcommon.algorithms.spatial_frame import TransformEdge
from imswitch.imcommon.algorithms.transforms.placement import PlacementError
from imswitch.imcommon.algorithms.transforms.recorded_placement import SamplePlacement, placement_from_attributes

__all__ = [
    "PlacementTransforms",
    "attach_recorded_placement",
    "placement_of",
    "restore_saved_placement",
]

#: ``TransformEdge.source`` of an edge made from two placements.
EDGE_SOURCE = "placement"


def _is_yx(result) -> bool:
    labels = [str(label).upper() for label in (getattr(result, "axis_labels", None) or [])]
    return len(labels) >= 2 and labels[-2:] == ["Y", "X"]


def placement_of(result) -> SamplePlacement | None:
    """``result``'s placement, or ``None`` (also for objects that have none)."""
    placement = getattr(result, "sample_placement", None)
    return placement if isinstance(placement, SamplePlacement) else None


def attach_recorded_placement(result, attrs: Mapping[str, Any], *, label: str = "the recording") -> None:
    """Give ``result`` the placement its recording states, or the reason it has none.

    Only for a result whose last two axes are Y and X (the recorded rows and
    columns); anything else is not a recorded image plane.
    """
    if not _is_yx(result):
        result.sample_placement = None
        result.sample_placement_problem = f"{label}: its last two axes are not Y, X"
        return
    shape = tuple(getattr(result.data, "shape", ()) or ())
    placement, why = placement_from_attributes(attrs, shape, label=label)
    result.sample_placement = placement
    result.sample_placement_problem = "" if placement is not None else why


def restore_saved_placement(result, attrs: Mapping[str, Any]) -> None:
    """Restore the placement an ImProcess save wrote beside the pixels, if any."""
    value = (attrs or {}).get("sample_placement")
    if value is None:
        return
    if isinstance(value, bytes):
        value = value.decode()
    try:
        data = json.loads(value) if isinstance(value, str) else dict(value)
        placement = SamplePlacement.from_dict(data)
    except (ValueError, TypeError, KeyError, PlacementError) as error:
        result.sample_placement_problem = f"the saved placement could not be read: {error}"
        return
    if _is_yx(result):
        result.sample_placement = placement


class PlacementTransforms:
    """Edges between the pixel grids of placed results in one sample frame.

    ``edge(src, dst)`` is the 3x3 from the pixels of grid ``src`` to those of
    grid ``dst`` (a :class:`TransformEdge` with ``source="placement"``), or
    ``None`` when either grid is unplaced or they are in different frames.
    """

    def __init__(self, results: Iterable[Any] = ()):
        self._placements: dict[str, SamplePlacement] = {}
        #: Grids two results placed differently: not related to anything, and why.
        self.conflicts: dict[str, str] = {}
        for result in results:
            self.add(result)

    def add(self, result) -> None:
        placement = placement_of(result)
        space = getattr(result, "coordinate_space_uid", None)
        if placement is None or not space:
            return
        space = str(space)
        if space in self.conflicts:
            return
        known = self._placements.get(space)
        if known is not None and known.as_array().tolist() != placement.as_array().tolist():
            # One grid cannot be in two places: trust neither.
            del self._placements[space]
            self.conflicts[space] = (f"two results on one pixel grid are placed differently "
                                     f"({known.detector or '?'} and {placement.detector or '?'})")
            return
        self._placements[space] = placement

    def placement(self, space: str) -> SamplePlacement | None:
        return self._placements.get(str(space))

    def edge(self, src_space: str, dst_space: str) -> TransformEdge | None:
        source, target = self.placement(src_space), self.placement(dst_space)
        if source is None or target is None or not source.related_to(target):
            return None
        matrix = source.pixels_to(target)
        return TransformEdge(str(src_space), str(dst_space), tuple(float(v) for v in np.asarray(matrix).ravel()),
                             source=EDGE_SOURCE)
