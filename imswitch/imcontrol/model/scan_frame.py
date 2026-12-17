"""Scan geometry that travels with a point-scan frame to the viewer.

A point-detector frame (APD, PMT, Time Tagger) is shown in napari with a pixel
size but no position: world coordinates are micrometres from the first pixel
of whatever frame is on screen. Mapping something drawn over it back to the
scanners needs the geometry of *that* frame -- not of the scan the panel is
set to now, and not of a scan that was built but has not yet delivered pixels
(docs/simple-point-scan-plan.md, D1).

So the geometry rides on the frame itself. A scan controller that wants this
puts a :class:`FrameGeometry` (as a plain dict) into the ``scanInfoDict`` the
detectors receive, under :data:`FRAME_GEOMETRY_KEY`. A scan-driven manager
then publishes that generation's frames as :class:`ScanFrame` -- an
``ndarray`` view carrying the geometry -- so every existing subscriber still
receives an array, and the image controller files the geometry with the
layer in the same call that sets its pixels.

Scans without the key (every scan the existing panels run) are published
exactly as before.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence, Tuple

import numpy as np

# The geometry itself is shared with ImProcess, which places recordings with it.
from imswitch.imcommon.model.scan_geometry import (  # noqa: F401 - re-exported
    AxisGeometry,
    FrameGeometry,
    frame_geometry_from_scan,
)

#: ``scanInfoDict`` key under which a controller hands detectors the geometry.
FRAME_GEOMETRY_KEY = 'frame_geometry'

#: napari ``layer.metadata`` key for the geometry of the pixels on screen.
SCAN_GEOMETRY_METADATA_KEY = 'imswitch.scanGeometry'


def frame_geometry_from_scan_info(scanInfoDict: Mapping[str, Any]) -> Optional[FrameGeometry]:
    """The geometry a controller put into ``scanInfoDict``, or ``None``."""
    data = (scanInfoDict or {}).get(FRAME_GEOMETRY_KEY)
    if not data:
        return None
    if isinstance(data, FrameGeometry):
        return data
    return FrameGeometry.from_dict(data)


class ScanFrame(np.ndarray):
    """An ``ndarray`` view whose pixels belong to one :class:`FrameGeometry`.

    Only the exact published object carries the geometry. Anything derived
    from it -- a slice, arithmetic, a display rotation -- is a plain array as
    far as geometry goes (``geometry is None``): a rotated view would otherwise
    claim the unrotated geometry.
    """

    geometry: Optional[FrameGeometry]
    #: Where the scan is writing in this frame: the index of the plane being
    #: filled in its leading axes (z, t, line steps), or None.
    live_plane: Optional[tuple]

    def __array_finalize__(self, obj):
        self.geometry = None
        self.live_plane = None


#: What a point detector calls the axis that advances every scanned line
#: (``displayAxisNames``): faster than a whole image is completed.
LINE_STEPS_AXIS = 'line steps'


def with_frame_geometry(array: np.ndarray, geometry: Optional[FrameGeometry]) -> np.ndarray:
    """``array`` as a :class:`ScanFrame` carrying ``geometry``.

    With no geometry the array is returned unchanged, so a scan without one
    publishes exactly what it did before. The pixels are not copied.
    """
    if geometry is None:
        return array
    frame = np.asarray(array).view(ScanFrame)
    frame.geometry = geometry
    return frame


def with_live_plane(array: np.ndarray, plane: Optional[tuple]) -> np.ndarray:
    """``array`` carrying the index of the plane a scan is writing in it.

    Published with the frame rather than kept on the detector, so the viewer
    reads the plane of exactly this frame. A :class:`ScanFrame` keeps its
    geometry; with no plane the array is returned unchanged. No pixels are
    copied.
    """
    if plane is None:
        return array
    geometry = frame_geometry_of(array)
    frame = np.asarray(array).view(ScanFrame)
    frame.geometry = geometry
    frame.live_plane = tuple(int(v) for v in plane)
    return frame


def live_plane_of(obj: Any) -> Optional[tuple]:
    """The plane a frame was published as being written, or ``None``."""
    if isinstance(obj, ScanFrame):
        return obj.live_plane
    return None


def frame_geometry_of(obj: Any) -> Optional[FrameGeometry]:
    """The geometry an object was published with, or ``None``."""
    if isinstance(obj, ScanFrame):
        return obj.geometry
    return None


@dataclass(frozen=True)
class DisplayedScanGeometry:
    """What a live layer needs to map its pixels back to the scanners.

    ``raw_shape`` is the published frame's shape before the detector's display
    transform, ``display_transform`` that transform.
    """

    geometry: FrameGeometry
    display_transform: Any
    raw_shape: Tuple[int, ...]


__all__ = [
    'AxisGeometry',
    'DisplayedScanGeometry',
    'FRAME_GEOMETRY_KEY',
    'FrameGeometry',
    'LINE_STEPS_AXIS',
    'SCAN_GEOMETRY_METADATA_KEY',
    'ScanFrame',
    'frame_geometry_from_scan',
    'frame_geometry_from_scan_info',
    'frame_geometry_of',
    'live_plane_of',
    'with_frame_geometry',
    'with_live_plane',
]
