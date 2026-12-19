"""Driver reads of a point detector's finite input task, in chunks (scan
timing plan, S3).

The APD and PMT workers consume a scan line by line -- a line, a line
period, the samples to throw away -- and each consumption was one driver
read. At a 1 µs pixel a 512-pixel line is half a millisecond, so a scan
made some two thousand driver reads a second per detector. A
:class:`ReadAhead` fetches at least ``chunk`` samples per driver read and
hands them out in the sizes the worker asks for, in order, so the worker's
bookkeeping (what it has consumed, where a line starts) is unchanged.

``chunk`` is derived, not chosen: one live-update interval of samples
(``liveUpdateIntervalMs``, the detector's own setting): lines read faster
than the view redraws are not seen, and the recording takes the whole
frame. A fetch never runs past the samples the worker will consume
(:func:`raster_samples_consumed`), nor past the task's own sample count,
which a finite task never delivers beyond -- such a read would only wait
for its timeout. A request beyond either is fetched as asked.
"""

from __future__ import annotations

import time
from typing import Callable, Optional

import numpy as np

#: A simulated detector's end-of-scan deadline when nothing is measured yet:
#: its samples made at least this fast (a virtual STED sample, about ten
#: times slower than a 1 MHz scan, before it was computed per scan sample).
SLOWEST_SIMULATED_RATE = 1e5


def read_ahead_samples(interval_s, rate_hz) -> int:
    """The samples one driver read should fetch at least: one live-update
    interval at the detector's sample rate; 0 (read what is asked) when
    either is not positive."""
    try:
        samples = float(interval_s) * float(rate_hz)
    except (TypeError, ValueError):
        return 0
    return max(0, int(samples))


def raster_samples_consumed(*, phase_delay, throw_startzero, scan_pads_initpos,
                            throw_init_smooth, loop_dims, samples_d_scanstep,
                            samples_d2_period) -> int:
    """The samples a raster scan worker (APD and PMT ``ScanWorker.run``)
    consumes in all, from its plan: the throws before the first line (the
    phase delay, the start padding, a higher axis's longer first move), then
    -- a 2-D scan -- the smooth start and every line's period but the last
    line's flyback; a scan of more dimensions realigns after every step of
    an outer axis to where the next step would begin, so it ends where its
    last outer step ends. Nothing after that is read: the last flyback, the
    final moves and the end padding, which also holds the phase delay
    (review 2026-10-16). A fetch past this point would wait on samples no
    line needs -- and, from a task one sample short, for its timeout."""
    pads = [int(p) for p in (scan_pads_initpos or [])]
    higher = max(pads[1:]) - pads[0] if len(pads) > 1 and max(pads[1:]) > pads[0] else 0
    start = int(phase_delay) + int(throw_startzero) + int(higher)
    dims = [int(d) for d in loop_dims]
    if len(dims) <= 2:
        lines = dims[1] if len(dims) > 1 else 1
        return (start + int(throw_init_smooth) + max(0, lines - 1) * int(samples_d2_period)
                + int(samples_d_scanstep[1]))
    outer = len(dims) - 1
    return start + dims[outer] * int(samples_d_scanstep[outer])


class SimulatedPace:
    """How fast a simulated detector makes its samples, and when it may
    hand them out.

    A real detector's samples arrive as the scan runs; a simulated one
    computes them -- a virtual STED sample at about the scan's own pace, a
    large one slower -- and its last frame lands after scan-done by as long
    as the rest takes. :meth:`backlog_s` is that time, for the detector's
    end-of-scan deadline (``finishTimeoutS``), so the frame is not cut off.
    Computed faster than the scan runs, a read waits (:meth:`hold`) until
    the scan clock has made its samples, as a real driver read does: the
    image fills as the scan runs, not as fast as it is computed (a long
    dwell finished the image long before the scan; reported 2026-12-02).
    """

    def __init__(self):
        self.samples = 0
        self.seconds = 0.0
        #: When the scan clock made sample 0: the first read's start.
        self._t0 = None

    def make(self, produce: Callable[[], object], count: int):
        """``produce()`` (``count`` samples), timed."""
        started = time.perf_counter()
        if self._t0 is None:
            self._t0 = started
        try:
            return produce()
        finally:
            self.seconds += time.perf_counter() - started
            self.samples += int(count)

    #: Longest single wait in :meth:`hold`, s: a stop is noticed this fast.
    _HOLD_SLICE_S = 0.02

    def hold(self, end: int, rate_hz, stopped: Optional[Callable[[], bool]] = None) -> None:
        """Wait until the scan clock (``rate_hz``, from the first read) has
        made sample ``end``; at once when it has, or when ``stopped()``."""
        try:
            rate = float(rate_hz)
        except (TypeError, ValueError):
            return
        if rate <= 0 or self._t0 is None:
            return
        target = self._t0 + int(end) / rate
        while True:
            now = time.perf_counter()
            if now >= target or (stopped is not None and stopped()):
                return
            time.sleep(min(self._HOLD_SLICE_S, target - now))

    def backlog_s(self, remaining: int) -> float:
        """Seconds the ``remaining`` samples take at the pace so far."""
        remaining = max(0, int(remaining))
        if self.samples <= 0 or self.seconds <= 0:
            return remaining / SLOWEST_SIMULATED_RATE
        return remaining * self.seconds / self.samples


def simulated_finish_timeout_s(worker, default_s: float) -> Optional[float]:
    """The end-of-scan deadline a simulated detector's ``worker`` asks for:
    the default, plus twice what its unmade samples take at its pace. None
    when it is not simulating (or not scanning)."""
    pace = getattr(worker, '_simulatedPace', None) if worker is not None else None
    reader = getattr(worker, '__dict__', {}).get('_readAhead')
    if pace is None or reader is None:
        return None
    try:
        limit = worker._readLimit()
    except Exception:
        return None
    if limit is None:
        return None
    return float(default_s) + 2.0 * pace.backlog_s(int(limit) - int(reader.fetched))


class ReadAhead:
    """The samples of one finite task, fetched ``chunk`` or more at a time
    by ``fetch(count, kind) -> array`` and handed out by :meth:`take`.
    ``total``: the samples the task delivers in all (``None``: unknown, so
    a fetch is never longer than what is asked)."""

    def __init__(self, fetch: Callable[[int, str], object], total: Optional[int], chunk: int):
        self._fetch = fetch
        self._total = None if total is None else int(total)
        self._chunk = max(0, int(chunk))
        self._fetched = 0
        self._buffer = None
        self._pos = 0
        #: How many driver reads were made: what the batching saves.
        self.fetches = 0

    @property
    def fetched(self) -> int:
        """Samples fetched from the source so far (consumed or not)."""
        return self._fetched

    def available(self) -> int:
        return 0 if self._buffer is None else len(self._buffer) - self._pos

    def take(self, count, kind='line'):
        """The next ``count`` samples, fetching as needed."""
        count = int(count)
        if count <= 0:
            return np.empty(0) if self._buffer is None else self._buffer[:0]
        while self.available() < count:
            need = count - self.available()
            want = max(need, self._chunk)
            if self._total is not None:
                left = self._total - self._fetched
                # never past the task's end; a request beyond it is fetched
                # as asked, and the driver says what is wrong
                want = need if left < need else min(want, left)
            data = np.atleast_1d(np.asarray(self._fetch(want, kind)))
            self.fetches += 1
            if len(data) == 0:
                raise RuntimeError(f'The input task returned no samples for a read of {want}.')
            # samples, not values: a multi-channel read is (samples, channels)
            self._fetched += int(len(data))
            if self.available() == 0:
                self._buffer, self._pos = data, 0
            else:
                self._buffer = np.concatenate((self._buffer[self._pos:], data))
                self._pos = 0
        out = self._buffer[self._pos:self._pos + count]
        self._pos += count
        return out


__all__ = ['ReadAhead', 'raster_samples_consumed', 'read_ahead_samples']
