"""A detector as a frame source: the EVENT_STREAM lease, the frame envelope
and the coalescing inbox between the GUI thread and the engine's worker.

The detectors manager polls every leased detector and the comm channel
delivers ``sigUpdateImage(detectorName, image, init, scale, isCurrent)`` on
the GUI thread; the controller connects that signal to :meth:`on_image`,
which does the little that must happen there -- filter by detector name,
copy the array (the manager hands out its latched buffer), stamp the
envelope -- and pushes into the inbox, never blocking. The engine pulls
from the inbox on its own thread.

What the signal does not carry, this source adds: a sequence number of its
own (the poll has none), the engine clock's time, the detector's exposure
(read tolerantly from its parameters), and the pixel grid -- read from the
detector at each delivery, so a ROI or binning change while armed reaches
the engine's grid check -- as a
:class:`~imswitch.imcommon.model.smartpipeline.FrameIdentity` -- the
manager's ``shape`` is ``(width, height)`` and ``frameStart`` ``(x, y)``,
so both are turned round.

**Duplicates.** The poll can deliver the same acquisition twice (no new
exposure since the last poll); that is counted as a duplicate rather than
ticked twice. A delivered array that carries a ``frame_id`` attribute (a
detector that numbers its exposures) is a duplicate exactly when its id is
the last one's. Without an id -- every shipped detector manager today -- it
is a duplicate when it equals the last delivered frame pixel for pixel
(shape, type and every pixel; a cheap strided sample first, so a changed
frame rarely costs the full comparison; with the copy kept for the next
comparison, 1 to 4 ms per frame on 2048 x 2048 16-bit, on the GUI thread).
Two real exposures are practically never bit-identical (read noise), so a
new event, however small, reaches detection; a simulated camera that
returns exactly the same image twice is ticked once.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Iterator

import numpy as np

from imswitch.imcommon.model.smartpipeline import Frame, FrameIdentity
from imswitch.imcontrol.model.smartpipeline.ports import CoalescingInbox

#: Parameter names a detector may keep its exposure under, and the factor to
#: seconds for the units they declare.
_EXPOSURE_KEYS = ("exposure", "Exposure", "exposure_time", "Exposure time", "ExposureTime")
_SECONDS_PER_UNIT = {"s": 1.0, "sec": 1.0, "seconds": 1.0, "ms": 1e-3, "msec": 1e-3, "us": 1e-6, "µs": 1e-6, "usec": 1e-6}


def exposure_seconds(detector) -> float | None:
    """The detector's exposure in seconds, from whichever parameter holds it,
    or ``None`` when it has none the source recognises."""
    parameters = getattr(detector, "parameters", None) or {}
    for key in _EXPOSURE_KEYS:
        parameter = parameters.get(key)
        if parameter is None:
            continue
        try:
            value = float(getattr(parameter, "value", parameter))
        except (TypeError, ValueError):
            continue
        unit = str(getattr(parameter, "valueUnits", "") or "ms").strip().lower()
        return value * _SECONDS_PER_UNIT.get(unit, 1e-3)
    return None


def frame_identity_of(detector) -> FrameIdentity:
    """The pixel grid of ``detector``'s frames (rows, cols; binning; ROI
    offset as (y, x))."""
    shape = tuple(int(v) for v in (getattr(detector, "shape", None) or ()))
    rows_cols = (shape[1], shape[0]) if len(shape) >= 2 else shape
    binning = getattr(detector, "binning", 1) or 1
    try:
        binning = int(binning)
    except (TypeError, ValueError):
        binning = 1
    start = tuple(int(v) for v in (getattr(detector, "frameStart", None) or (0, 0)))
    offset = (start[1], start[0]) if len(start) >= 2 else (0, 0)
    return FrameIdentity(shape=rows_cols, binning=(binning, binning), offset=offset)


class LeasePurposeMissing(RuntimeError):
    """The detectors manager has no EVENT_STREAM lease purpose."""


class LiveFrameSource:
    """Frames of one detector, for the engine.

    ``start()`` takes the EVENT_STREAM lease (the detector is polled without
    a live view); ``on_image`` is the GUI-thread slot; ``frames()`` is what
    the engine iterates; ``stop()`` ends it from any thread; ``close()``
    releases the lease -- that can block up to the manager's poll-thread
    join and may time out, in which case ``release_pending`` stays true and
    :meth:`retry_release` is for the controller's shutdown poll.
    """

    def __init__(self, detectorsManager, detector: str, *, clock=time.monotonic, max_age_s: float | None = None,
                 duplicate_check: bool = True, logger=None):
        self._manager = detectorsManager
        self.detector = str(detector)
        self._clock = clock
        self._logger = logger
        self._inbox = CoalescingInbox(max_age_s=max_age_s, clock=clock)
        self._duplicate_check = bool(duplicate_check)
        self._lease = None
        self._lock = threading.Lock()
        self._sequence = -1
        self._last_frame = None      # the last frame delivered, for the duplicate check
        self._last_frame_id = None
        self.release_pending = False
        self.identity: FrameIdentity | None = None
        self.duplicates = 0
        self.ignored = 0   # frames of other detectors
        #: A scan-driven detector (an APD): its frames come one per scan,
        #: through :meth:`capture_latest` after the scan completed, never
        #: from the signal (which also carries the partial frames of a scan
        #: in progress); it needs no lease.
        self.scan_driven = False
        #: The last frames delivered, kept for an event's records (the
        #: frames before and after a trigger): references to the copies
        #: already made, at most ``keep_frames`` of them; 0 keeps none.
        self._history: deque = deque(maxlen=1)
        self._history_cond = threading.Condition()
        self._ended = False
        #: Monotonic time of the last frame delivered (None before the first).
        self.last_frame_t: float | None = None
        self.keep_frames = 0

    @property
    def keep_frames(self) -> int:
        return int(self._history.maxlen) if self._keep else 0

    @keep_frames.setter
    def keep_frames(self, count: int) -> None:
        count = max(0, int(count))
        self._keep = count > 0
        with self._history_cond:
            self._history = deque(self._history, maxlen=max(1, count))

    def _remember(self, frame: Frame) -> None:
        if not self._keep:
            return
        with self._history_cond:
            self._history.append(frame)
            self._history_cond.notify_all()

    def recent_frames(self) -> list:
        """The frames kept (oldest first)."""
        with self._history_cond:
            return list(self._history)

    def frames_after(self, wall_time: float, count: int, timeout_s: float) -> list:
        """The first ``count`` frames taken after ``wall_time`` (wall clock),
        waiting at most ``timeout_s`` for them; fewer when they do not come."""
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        with self._history_cond:
            while True:
                found = [f for f in self._history if (f.metadata or {}).get("wall_time", 0.0) > wall_time]
                if len(found) >= count:
                    return found[:count]
                left = deadline - time.monotonic()
                if left <= 0 or self._ended:
                    return found
                self._history_cond.wait(min(left, 0.2))

    # -- the lease --------------------------------------------------------------

    @property
    def leased(self) -> bool:
        return self._lease is not None

    @property
    def stats(self):
        return self._inbox.stats

    def start(self) -> None:
        """Take the EVENT_STREAM lease; raises whatever the manager raises
        (an unknown, unplugged or faulted detector)."""
        from imswitch.imcontrol.model.managers._acquisition_leases import LeasePurpose

        purpose = getattr(LeasePurpose, "EVENT_STREAM", None)
        if purpose is None:
            raise LeasePurposeMissing("the detectors manager has no EVENT_STREAM lease purpose")
        with self._lock:
            if self._lease is not None or self.scan_driven:
                return
            detector = self._manager[self.detector]
            if bool(getattr(detector, "isScanDriven", False)):
                self.scan_driven = True
                self.identity = None
                return
            self.identity = frame_identity_of(detector)
            self._lease = self._manager.acquire([self.detector], purpose)
            self.release_pending = False

    def _release(self) -> bool:
        with self._lock:
            lease, self._lease = self._lease, None
        if lease is None:
            return True
        try:
            self._manager.release(lease)
        except TimeoutError:
            with self._lock:
                self._lease = lease
            self.release_pending = True
            if self._logger is not None:
                self._logger.warning("Smart pipeline: the detector poll did not stop in time; will retry")
            return False
        except ValueError:
            pass   # already released (the manager's shutdown ended the leases)
        self.release_pending = False
        return True

    def retry_release(self) -> bool:
        """Try the pending release again; ``True`` once the lease is gone."""
        return self._release()

    # -- frames ----------------------------------------------------------------

    def on_image(self, detectorName, image, init=False, scale=None, isCurrentDetector=False) -> bool:
        """The ``sigUpdateImage`` slot (GUI thread). Returns whether the
        frame was queued for the engine."""
        if str(detectorName) != self.detector:
            self.ignored += 1
            return False
        if self.scan_driven or self._lease is None:
            return False
        array = np.asarray(image)
        if array.ndim < 2:
            return False
        if self._duplicate_check and self._is_duplicate(array, getattr(image, "frame_id", None)):
            self.duplicates += 1
            self._inbox.stats.duplicates += 1
            return False
        self._sequence += 1
        detector = None
        try:
            detector = self._manager[self.detector]
        except Exception:
            pass
        # The grid as the detector has it now, not as it was at the lease: a
        # ROI origin or binning changed since arming must reach the engine's
        # grid check (an image of the same size would pass it otherwise).
        # Read after the frame was taken, so a frame of the old grid may be
        # stamped with the new one and refused -- never the other way round.
        identity = None
        if detector is not None:
            try:
                identity = frame_identity_of(detector)
            except Exception:  # noqa: BLE001 - unreadable now: the grid read at the lease
                identity = None
        if identity is None:
            identity = self.identity if self.identity is not None else FrameIdentity.of_image(array)
        frame = Frame(
            image=np.array(array, copy=True), detector=self.detector, sequence=self._sequence, t=self._clock(),
            exposure_s=exposure_seconds(detector) if detector is not None else None, identity=identity,
            scale=tuple(float(v) for v in (scale or ())), unit="um" if scale else "px",
            metadata={"init": bool(init), "current": bool(isCurrentDetector), "wall_time": time.time()},
        )
        self._remember(frame)
        self.last_frame_t = time.monotonic()
        return self._inbox.push(frame)

    def _is_duplicate(self, array: np.ndarray, frame_id=None) -> bool:
        """Whether ``array`` is the acquisition delivered last (see the module's *Duplicates*)."""
        if frame_id is not None:
            duplicate = self._last_frame_id is not None and frame_id == self._last_frame_id
            self._last_frame_id = frame_id
            self._last_frame = None
            return duplicate
        last, self._last_frame_id = self._last_frame, None
        duplicate = False
        if last is not None and last.shape == array.shape and last.dtype == array.dtype:
            step = max(1, min(array.shape[-2:]) // 32)
            duplicate = (np.array_equal(array[..., ::step, ::step], last[..., ::step, ::step])
                         and np.array_equal(array, last))
        if not duplicate:
            self._last_frame = np.array(array, copy=True)
        return duplicate

    def capture_latest(self, *, metadata: dict | None = None) -> bool:
        """The detector's latest frame as a tick, with the scan geometry it
        carries (a scan-driven detector, after its scan completed)."""
        detector = self._manager[self.detector]
        # The broker-safe reader (never the bare one, which can steal a
        # recording's frames); is_save=False is the frame with its geometry.
        reader = getattr(detector, "getLatestFrameShared", None)
        latest = reader(is_save=False) if callable(reader) else None
        if latest is None:
            return False
        array = np.asarray(latest)
        if array.ndim < 2:
            return False
        geometry = getattr(latest, "geometry", None)
        geometry = geometry.to_dict() if geometry is not None and hasattr(geometry, "to_dict") else None
        scale = getattr(detector, "scale", None) or ()
        try:
            scale = tuple(float(v) for v in scale)
        except (TypeError, ValueError):
            scale = ()
        # A camera's frame taken after a scan is a camera frame: its grid is
        # the camera's, checked by the engine like any other (only a
        # scan-driven frame's grid is the scan's).
        identity = None if self.scan_driven else frame_identity_of(detector)
        self._sequence += 1
        frame = Frame(
            image=np.array(array, copy=True), detector=self.detector, sequence=self._sequence, t=self._clock(),
            scale=scale, unit="um" if scale else "px", identity=identity,
            metadata={"scan_driven": self.scan_driven, "geometry": geometry, "wall_time": time.time(),
                      **dict(metadata or {})},
        )
        return self._inbox.push(frame)

    def frames(self) -> Iterator[Frame]:
        return self._inbox.frames()

    def stop(self) -> None:
        self._inbox.stop()
        with self._history_cond:
            self._ended = True        # no more frames: a wait for them ends now
            self._history_cond.notify_all()

    def close(self) -> None:
        self._inbox.close()
        self._release()


__all__ = ["LeasePurposeMissing", "LiveFrameSource", "exposure_seconds", "frame_identity_of"]


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
