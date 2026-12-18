"""Image axes and their scales, as a recording's acquisition layout declares them.

An :class:`~imswitch.imcommon.model.acquisition_layout.AcquisitionLayout` says
what every stored axis of a recording *is*: which loop of the acquisition it
unfolds, how many positions it has and, where the producer knew it, the step
between them. This module turns that declaration into what OME needs -- the
letters of the axes and the physical size of one step along each -- without
looking at a frame count, a scan dimension tuple or a camera exposure.

It is pure: no Qt, no manager, no I/O. The recorder uses it for the container
metadata (OME-XML, OME-NGFF, the HDF5 element size) and for the payload
locator, so the two cannot name one array differently.

The rules, in short:

- A stored axis has the letter of its loop kind (``scan_z``/``plane`` ``Z``,
  ``condition`` ``C``, ``time`` ``T``, ``scan_y``/``scan_x`` ``Y``/``X``).
- The ``frame`` axis of an *assembled image* (a point detector) whose loops
  all have a storage axis of their own is the writer's one-frame wrapper, not
  an acquisition loop. It takes a letter no declared axis uses (preferring one
  that keeps the OME order ``T, C, Z``), so it can never collide with, or
  rename, a declared loop.
- A frame axis that unfolds exactly one counted loop takes that loop's letter
  where the letter is Z, C or T.
- A frame axis that unfolds several loops (a camera triggered at every
  position of a 3D scan), or only a ``repeat``/``cycle``/``tcspc_bin`` loop
  or a lateral scan loop, is a sequence: ``T``, with no interval claimed, and
  the loops it unfolds named in :attr:`LayoutAxes.frame_loops`. It is never Z.
- The letters must be in OME order (``T, C, Z, Y, X``). A layout in any other
  order is *unresolved*: ``None`` is returned and the caller says so.
- A step is only claimed where the loop declares one in a length (Z, Y, X) or
  time (T) unit and the stored frames cover the loop product, or are a regular
  stride through it (then the step times the stride). An irregular selection
  of positions has no spacing to claim. Where no step is claimed the source is
  ``'unknown'``, and the recorder leaves the value out of OME-XML.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Tuple

from imswitch.imcommon.model.acquisition_layout import (
    PAYLOAD_ASSEMBLED_IMAGE,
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

#: OME order of the letters (NGFF: time, channel, space).
_ORDER = {'T': 0, 'C': 1, 'Z': 2, 'Y': 3, 'X': 4}

SOURCE_UNKNOWN = 'unknown'

#: Micrometres per unit of a declared length.
_LENGTH_UNITS_UM = {
    'um': 1.0, '\u00b5m': 1.0, '\u03bcm': 1.0, 'micrometer': 1.0,
    'micrometre': 1.0, 'micrometers': 1.0, 'micrometres': 1.0,
    'micron': 1.0, 'microns': 1.0,
    'nm': 1e-3, 'nanometer': 1e-3, 'nanometre': 1e-3,
    'nanometers': 1e-3, 'nanometres': 1e-3,
    'mm': 1e3, 'millimeter': 1e3, 'millimetre': 1e3,
    'millimeters': 1e3, 'millimetres': 1e3,
}
#: Seconds per unit of a declared time.
_TIME_UNITS_S = {
    's': 1.0, 'sec': 1.0, 'second': 1.0, 'seconds': 1.0,
    'ms': 1e-3, 'millisecond': 1e-3, 'milliseconds': 1e-3,
    'us': 1e-6, '\u00b5s': 1e-6, '\u03bcs': 1e-6,
    'microsecond': 1e-6, 'microseconds': 1e-6,
    'min': 60.0, 'minute': 60.0, 'minutes': 60.0,
    'h': 3600.0, 'hr': 3600.0, 'hour': 3600.0, 'hours': 3600.0,
}


@dataclass(frozen=True)
class LayoutAxes:
    """The axes a layout declares for one stored array.

    ``letters`` ends in ``YX``. ``steps`` and ``sources`` have one entry per
    letter: the step in micrometres (Z, Y, X) or seconds (T) and ``None`` where
    the layout does not declare one (C has none); and where that number came
    from (``'layout:<loop kind>.step'``) or ``'unknown'``. ``frame_loops``
    names the loops a multi-loop frame axis unfolds, empty otherwise.
    ``wrapper`` is the index of the writer's one-frame wrapper axis, or None.
    """

    letters: str
    steps: Tuple[Optional[float], ...]
    sources: Tuple[str, ...]
    frame_loops: Tuple[str, ...] = ()
    wrapper: Optional[int] = None

    @property
    def leading_steps(self) -> Tuple[Optional[float], ...]:
        """``steps`` of the axes before ``YX``."""
        return self.steps[:-2]

    @property
    def leading_sources(self) -> Tuple[str, ...]:
        """``sources`` of the axes before ``YX``."""
        return self.sources[:-2]

    def step_of(self, letter: str) -> Optional[float]:
        index = self.letters.find(letter)
        if 0 <= index < len(self.steps):
            return self.steps[index]
        return None

    def source_of(self, letter: str) -> str:
        index = self.letters.find(letter)
        if 0 <= index < len(self.sources):
            return self.sources[index]
        return SOURCE_UNKNOWN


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
    """The loop's declared step in um (Z, Y, X) or s (T), or None."""
    if loop.step is None:
        return None
    if letter in ('Z', 'Y', 'X'):
        factor = _unit_factor(loop.unit, _LENGTH_UNITS_UM)
    elif letter == 'T':
        factor = _unit_factor(loop.unit, _TIME_UNITS_S)
    else:
        return None
    if factor is None:
        return None
    step = abs(float(loop.step)) * factor
    return step if step > 0 and math.isfinite(step) else None


def _covers_loop_product(layout: AcquisitionLayout) -> bool:
    """Whether the recorded events are the full product of the loops."""
    if layout.recorded_event_spans is None:
        return True
    try:
        return recorded_frame_count(layout) == math.prod(
            int(loop.count) for loop in layout.event_loops)
    except ValueError:
        return False


def _selection_stride(layout: AcquisitionLayout) -> Optional[int]:
    """The constant stride through the one unfolded loop, or None.

    1 where the recorded events are all of them; the stride of a single plain
    span when exactly one counted loop is selected from; None for every other
    selection (several spans, a period, repeats, or several counted loops),
    which has no regular spacing to claim.
    """
    if _covers_loop_product(layout):
        return 1
    spans = layout.recorded_event_spans or ()
    counted = [loop for loop in layout.event_loops if int(loop.count) > 1]
    if len(spans) != 1 or len(counted) != 1:
        return None
    span = spans[0]
    if span.period is not None or span.repeats != 1 or int(span.stride) < 1:
        return None
    return int(span.stride)


def _step_with_source(loop: AcquisitionLoop, letter: str, stride: int):
    step = _loop_step(loop, letter)
    if step is None:
        return None, SOURCE_UNKNOWN
    return step * stride, f'layout:{loop.kind}.step'


def axes_from_layout(layout: Optional[AcquisitionLayout], n_frames: int,
                     logical_rank: Optional[int] = None) -> Optional[LayoutAxes]:
    """The axes ``layout`` declares for an array of ``n_frames`` stored frames.

    ``logical_rank`` is the rank of the array being described; ``None`` takes
    the rank the layout itself implies (:func:`layout_stored_rank`). Returns
    ``None`` -- the caller keeps its own naming and says the axes are
    unresolved -- when there is no layout, when a stored axis has no OME
    letter (``cycle``, ``tile``, ...), when the rank does not match the
    layout, when the letters are not distinct, in OME order and ending in
    ``YX``, or when the layout is malformed. It never raises.
    """
    if layout is None:
        return None
    try:
        return _axes_from_layout(layout, int(n_frames), logical_rank)
    except Exception:  # noqa: BLE001 - metadata never costs the recording
        return None


def _axes_from_layout(layout, n_frames, logical_rank):
    covers_stride = _selection_stride(layout)
    unfolding = [loop for loop in layout.event_loops
                 if loop.storage_axis is None and int(loop.count) > 1]
    others = {LAYOUT_AXIS_LETTERS.get(axis) for axis in layout.storage_axes
              if axis != 'frame'}
    letters = []
    steps = []
    sources = []
    frame_loops: Tuple[str, ...] = ()
    wrapper = None
    for axis in layout.storage_axes:
        step: Optional[float] = None
        source = SOURCE_UNKNOWN
        if axis == 'frame':
            if n_frames <= 1:
                continue                        # the writer's wrapper, dropped
            if (not unfolding
                    and layout.payload_kind == PAYLOAD_ASSEMBLED_IMAGE):
                # Every loop has an axis of its own: this one frame is the
                # writer's wrapper and must not be named like a loop.
                free = [letter for letter in 'TCZ' if letter not in others]
                if not free:
                    return None
                present = [_ORDER[o] for o in others if o in _ORDER]
                ordered = [letter for letter in free
                           if all(_ORDER[letter] < rank for rank in present)]
                letter = (ordered or free)[0]
                wrapper = len(letters)
            else:
                letter = 'T'
                if len(unfolding) == 1 and covers_stride is not None:
                    loop = unfolding[0]
                    letter = _FRAME_AXIS_LETTERS.get(loop.kind, 'T')
                    if letter != 'T' or loop.kind == 'time':
                        step, source = _step_with_source(
                            loop, letter, covers_stride)
                    if letter == 'T' and loop.kind != 'time':
                        frame_loops = (loop.id,)
                elif len(unfolding) == 1:
                    loop = unfolding[0]
                    letter = _FRAME_AXIS_LETTERS.get(loop.kind, 'T')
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
                step, source = _step_with_source(loop, letter, 1)
        letters.append(letter)
        steps.append(step)
        sources.append(source)

    text = ''.join(letters)
    rank = layout_stored_rank(layout, n_frames) if logical_rank is None \
        else int(logical_rank)
    if len(text) != rank or len(set(text)) != len(text) or not text.endswith('YX'):
        return None
    declared = [letter for index, letter in enumerate(text) if index != wrapper]
    orders = [_ORDER[letter] for letter in declared]
    if orders != sorted(orders):
        return None                             # not T < C < Z < Y < X
    return LayoutAxes(text, tuple(steps), tuple(sources), frame_loops, wrapper)
