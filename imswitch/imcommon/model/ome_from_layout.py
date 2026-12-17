"""Image axes and their scales, as a recording's acquisition layout declares them.

An :class:`~imswitch.imcommon.model.acquisition_layout.AcquisitionLayout` says
what every stored axis of a recording *is*: which loop of the acquisition it
unfolds, how many positions it has and, where the producer knew it, the step
between them. This module turns that declaration into what OME needs -- the
letters of the leading axes and the physical size of one step along each --
without looking at a frame count, a scan dimension tuple or a camera exposure.

It is pure: no Qt, no manager, no I/O. The recorder uses it for the container
metadata (OME-XML, OME-NGFF, the HDF5 element size) and for the payload
locator, so the two cannot name one array differently.

The rules, in short:

- A stored axis has the letter of its loop kind (``scan_z``/``plane`` ``Z``,
  ``condition`` ``C``, ``time`` ``T``, ``scan_y``/``scan_x`` ``Y``/``X``).
- A frame axis that unfolds exactly one counted loop takes that loop's letter
  where the letter is Z, C or T.
- A frame axis that unfolds several loops (a camera triggered at every
  position of a 3D scan), or only a ``repeat``/``cycle``/``tcspc_bin`` loop
  or a lateral scan loop, is a sequence: ``T``, with no interval claimed, and
  the loops it unfolds named in :attr:`LayoutAxes.frame_loops`. It is never Z.
- A step is only claimed where the loop declares one in micrometres (Z) or
  seconds (T) *and* the stored frames cover the loop product. A sparse
  selection of positions has no regular spacing to claim.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Tuple

from imswitch.imcommon.model.acquisition_layout import (
    AcquisitionLayout,
    AcquisitionLoop,
    recorded_frame_count,
)

#: OME letter of each storage axis or loop kind that has exactly one.
LAYOUT_AXIS_LETTERS = {
    'detector_y': 'Y', 'detector_x': 'X',
    'scan_y': 'Y', 'scan_x': 'X', 'scan_z': 'Z', 'plane': 'Z',
    'condition': 'C', 'time': 'T',
}

#: Loop kinds a frame axis may take its letter from when it unfolds just one.
_FRAME_AXIS_LETTERS = {'scan_z': 'Z', 'plane': 'Z', 'condition': 'C', 'time': 'T'}

SOURCE_UNKNOWN = 'unknown'

_METRE_UNITS = {'um': 1.0, 'µm': 1.0, 'μm': 1.0, 'micrometer': 1.0,
                'micrometre': 1.0, 'micron': 1.0, 'microns': 1.0}
_SECOND_UNITS = {'s': 1.0, 'sec': 1.0, 'second': 1.0, 'seconds': 1.0,
                 'ms': 1e-3, 'millisecond': 1e-3, 'milliseconds': 1e-3}


@dataclass(frozen=True)
class LayoutAxes:
    """The axes a layout declares for one stored array.

    ``letters`` ends in ``YX``. ``steps`` and ``sources`` have one entry per
    leading axis (``letters[:-2]``): the spatial step in micrometres for Z,
    the interval in seconds for T, ``None`` where the layout does not declare
    one; and where that number came from (``'layout:<loop kind>.step'``) or
    ``'unknown'``. ``frame_loops`` names the loops a multi-loop frame axis
    unfolds, empty otherwise.
    """

    letters: str
    steps: Tuple[Optional[float], ...]
    sources: Tuple[str, ...]
    frame_loops: Tuple[str, ...] = ()

    def step_of(self, letter: str) -> Optional[float]:
        index = self.letters.find(letter)
        if 0 <= index < len(self.steps):
            return self.steps[index]
        return None


def layout_stored_rank(layout: AcquisitionLayout, n_frames: int) -> int:
    """How many axes the layout's array has when ``n_frames`` frames are stored.

    The ``frame`` axis is the recorder's wrapper around a single frame, so it
    does not count when at most one frame is stored.
    """
    return sum(1 for axis in layout.storage_axes
               if axis != 'frame' or int(n_frames) > 1)


def _unit_factor(unit: Optional[str], table) -> Optional[float]:
    return table.get(str(unit or '').strip().lower())


def _loop_step(loop: AcquisitionLoop, letter: str) -> Optional[float]:
    """The loop's declared step in um (Z) or s (T), or None."""
    if loop.step is None:
        return None
    if letter == 'Z':
        factor = _unit_factor(loop.unit, _METRE_UNITS)
    elif letter == 'T':
        factor = _unit_factor(loop.unit, _SECOND_UNITS)
    else:
        return None
    step = abs(float(loop.step)) * factor if factor is not None else None
    return step if step is not None and step > 0 and math.isfinite(step) else None


def _covers_loop_product(layout: AcquisitionLayout) -> bool:
    """Whether the recorded events are the full product of the loops."""
    if layout.recorded_event_spans is None:
        return True
    try:
        return recorded_frame_count(layout) == math.prod(
            int(loop.count) for loop in layout.event_loops)
    except ValueError:
        return False


def axes_from_layout(layout: Optional[AcquisitionLayout], n_frames: int,
                     logical_rank: Optional[int] = None) -> Optional[LayoutAxes]:
    """The axes ``layout`` declares for an array of ``n_frames`` stored frames.

    ``logical_rank`` is the rank of the array being described; ``None`` takes
    the rank the layout itself implies (:func:`layout_stored_rank`). Returns
    ``None`` -- the caller keeps its own naming -- when there is no layout,
    when a stored axis has no OME letter (``cycle``, ``tile``, ...), when the
    rank does not match the layout, or when the result does not end in ``YX``
    with distinct letters.
    """
    if layout is None:
        return None
    n_frames = int(n_frames)
    covers = _covers_loop_product(layout)
    letters = []
    steps = []
    sources = []
    frame_loops: Tuple[str, ...] = ()
    for axis in layout.storage_axes:
        step: Optional[float] = None
        source = SOURCE_UNKNOWN
        if axis == 'frame':
            if n_frames <= 1:
                continue                        # the writer's wrapper, dropped
            unfolding = [loop for loop in layout.event_loops
                         if loop.storage_axis is None and int(loop.count) > 1]
            letter = 'T'
            if len(unfolding) == 1:
                loop = unfolding[0]
                letter = _FRAME_AXIS_LETTERS.get(loop.kind, 'T')
                if letter != 'T' or loop.kind == 'time':
                    step = _loop_step(loop, letter) if covers else None
                    if step is not None:
                        source = f'layout:{loop.kind}.step'
                if letter == 'T' and loop.kind != 'time':
                    frame_loops = (loop.id,)
            else:
                frame_loops = tuple(loop.id for loop in unfolding)
        else:
            letter = LAYOUT_AXIS_LETTERS.get(axis)
            if letter is None:
                return None
            loop = next((candidate for candidate in layout.event_loops
                         if candidate.storage_axis == axis
                         or candidate.kind == axis), None)
            if loop is not None:
                step = _loop_step(loop, letter)
                if step is not None:
                    source = f'layout:{loop.kind}.step'
        letters.append(letter)
        steps.append(step)
        sources.append(source)

    text = ''.join(letters)
    rank = layout_stored_rank(layout, n_frames) if logical_rank is None \
        else int(logical_rank)
    if len(text) != rank or len(set(text)) != len(text) or not text.endswith('YX'):
        return None
    return LayoutAxes(text, tuple(steps[:-2]), tuple(sources[:-2]), frame_loops)
