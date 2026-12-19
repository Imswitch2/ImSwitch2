"""A scanner's position feedback read for counter detectors (APDs).

A PMT reads the feedback channels in its own analog-input task, beside its
signal (#167). A counter has no analog input in its task, so the feedback
gets a task of its own: one per scan, on the scanners' card, clocked by the
analog output's sample clock -- one reading of every feedback channel per
waveform sample, taken as that sample is played: the scanner's position at
each update. The trajectory's windows are whole waveform samples
(``window_start``, ``window_ticks``); a window's position is its mean over
the window, from the readings at its edges and between them (the trapezoid
rule: the first reading and the one after its last at half weight). A plain
mean of its own readings would be half a sample early -- 5 µs at 100 kHz.

Every APD in the scan measures the same windows: the means are worked out
once, by whichever detector asks first, and shared (:func:`shared_feedback`).
A card runs one analog-input task at a time: when an analog detector takes
part in the scan, it reads the feedback in its own task (#167) and the
counters bin at the command; so do they when the feedback is not on the card
that plays the scanners' command, whose clock their task follows
(:func:`counter_feedback_plan` says which, and why).

Simulated, the readings are the command a ``simulatedLagUs`` later, as the
PMT's are; the simulated beam lags by the same time (:func:`lagged_signals`),
so the feedback says where the virtual beam was.
"""
from __future__ import annotations

import threading
from typing import Callable, Mapping, Optional, Sequence

import numpy as np

#: The task's name: one per scan, whichever detector made it.
FEEDBACK_TASK = 'PositionFeedbackTask'


def card_of(channel) -> Optional[str]:
    """The NI device a physical channel is on (``Dev1/ai2`` -> ``Dev1``); an
    integer channel is on Dev1, as the setup reads it."""
    if isinstance(channel, int) and not isinstance(channel, bool):
        return 'Dev1'
    text = str(channel or '').strip().lstrip('/')
    return text.split('/', 1)[0] if '/' in text else None


def counter_feedback_plan(feedback: Sequence[Mapping], analog_detectors: Mapping[str, str]):
    """Whether counters may read ``feedback`` in a task of their own:
    ``(True, None)``, or ``(False, reason)`` when an analog detector takes
    part (``analog_detectors``: name -> card), which reads the feedback in
    its own task, or the channels are not all on the card that plays the
    scanners' command (``command_card``, where known)."""
    if analog_detectors:
        names = ', '.join(sorted(analog_detectors))
        return False, (f'{names} takes part in this scan and reads the position feedback in '
                       'its own analog-input task, and a card runs one at a time')
    cards = {card_of(entry['channel']) for entry in feedback}
    if len(cards) != 1 or None in cards:
        return False, ('the feedback channels are not all on one card '
                       f'({", ".join(sorted(str(e["channel"]) for e in feedback))})')
    card = next(iter(cards))
    played = sorted({e.get('command_card') for e in feedback} - {None, card})
    if played:
        return False, (f'the feedback is on {card} and the command on {", ".join(played)}: '
                       f'the counters\' feedback task runs on the clock of the card that '
                       'plays the command')
    return True, None


def lagged_signals(signalDict, feedback: Sequence[Mapping], rate_hz: float):
    """``signalDict`` with each read-back scanner's waveform played a
    ``simulated_lag_s`` late: where the simulated beam is, which is what its
    simulated feedback reports. Unchanged without a lag."""
    lags = {e['device']: int(round(float(e.get('simulated_lag_s', 0.0)) * float(rate_hz)))
            for e in feedback}
    scan = (signalDict or {}).get('scanSignalsDict') or {}
    if not any(lag > 0 and device in scan for device, lag in lags.items()):
        return signalDict
    moved = {}
    for device, volts in scan.items():
        lag = lags.get(device, 0)
        volts = np.asarray(volts)
        if lag > 0 and len(volts):
            index = np.clip(np.arange(len(volts)) - lag, 0, len(volts) - 1)
            volts = volts[index]
        moved[device] = volts
    out = dict(signalDict)
    out['scanSignalsDict'] = moved
    return out


def simulated_readings(signalDict, feedback: Sequence[Mapping], rate_hz: float):
    """``fetch(start, count)``: the simulated feedback volts, ``(count,
    channels)``, the command a ``simulated_lag_s`` later; NaN for a scanner
    without a command or a command factor (nothing to say where it is)."""
    scan = (signalDict or {}).get('scanSignalsDict') or {}
    columns = []
    for entry in feedback:
        volts = scan.get(entry['device'])
        factor = entry.get('command_um_per_volt')
        if volts is None or factor is None or not len(volts):
            columns.append(None)
            continue
        um = np.asarray(volts, float) * float(factor)
        lag = int(round(float(entry.get('simulated_lag_s', 0.0)) * float(rate_hz)))
        columns.append(((um - entry['offset_um']) / entry['um_per_volt'], lag))

    def fetch(start, count):
        rows = np.arange(int(start), int(start) + int(count))
        out = np.full((len(rows), len(feedback)), np.nan)
        for k, column in enumerate(columns):
            if column is None:
                continue
            values, lag = column
            out[:, k] = values[np.clip(rows - lag, 0, len(values) - 1)]
        return out
    return fetch


class FeedbackWindows:
    """Every window's position, in µm, from readings fetched as needed.

    ``fetch(start, count)`` returns the next ``count`` readings, ``(count,
    channels)`` volts, from reading ``start`` on; reading ``k`` is the
    position as waveform sample ``k`` is played, and there are ``total``.
    ``start`` and ``ticks`` are the windows in waveform samples, in time
    order. A window's position is the trapezoid mean of readings ``start``
    to ``start + ticks`` (the last one clipped to the final reading); a
    window of no samples has none (NaN). Thread-safe: detectors on several
    threads ask for the windows they have read, and each reading is fetched
    once."""

    def __init__(self, feedback: Sequence[Mapping], start, ticks, fetch: Callable,
                 total: Optional[int] = None):
        self.feedback = list(feedback)
        self.start = np.asarray(start, dtype=np.int64)
        self.ticks = np.asarray(ticks, dtype=np.int64)
        if np.any(np.diff(self.start) < 0):
            raise ValueError('The trajectory\'s windows must be in time order.')
        self.end = self.start + self.ticks
        self.total = int(total) if total is not None else (
            int(self.end.max()) + 1 if len(self.end) else 0)
        self._fetch = fetch
        self._scale = np.array([float(e['um_per_volt']) for e in self.feedback])
        self._offset = np.array([float(e['offset_um']) for e in self.feedback])
        self.means_um = np.full((len(self.start), len(self.feedback)), np.nan)
        self._done = 0                 # windows worked out
        self._fetched = 0              # readings fetched
        self._buffer = np.empty((0, len(self.feedback)))
        self._bufferStart = 0          # the reading the buffer starts at
        self._lock = threading.Lock()
        self.closed = False

    @property
    def complete(self) -> bool:
        return self._done >= len(self.start)

    def means(self, windows: slice) -> np.ndarray:
        """The positions of ``windows`` (``(n, channels)`` µm), reading as far
        as the last of them needs."""
        first, stop, _ = windows.indices(len(self.start))
        with self._lock:
            if stop > max(first, self._done):
                self._workOut(stop)
            return self.means_um[windows].copy()

    def _workOut(self, stop):
        last = self.total - 1
        need = min(int(self.end[self._done:stop].max()) + 1, self.total)
        while self._fetched < need:
            if self.closed:
                raise RuntimeError('The position feedback task was closed before its '
                                   'readings arrived.')
            data = np.asarray(self._fetch(self._fetched, need - self._fetched), dtype=float)
            data = data.reshape(len(data), -1) if data.ndim < 2 else data
            if len(data) == 0:
                raise RuntimeError('The position feedback task returned no readings.')
            self._buffer = np.vstack([self._buffer, data]) if len(self._buffer) else data
            self._fetched += len(data)
        rows = slice(self._done, stop)
        sums = np.vstack([np.zeros((1, self._buffer.shape[1])),
                          np.cumsum(self._buffer, axis=0)])
        lo = self.start[rows]
        hi = np.minimum(self.end[rows], last)          # the reading after the window
        a, b = lo - self._bufferStart, hi - self._bufferStart
        span = (hi - lo).astype(float)[:, None]
        inner = sums[b + 1] - sums[a] - 0.5 * (self._buffer[a] + self._buffer[b])
        with np.errstate(invalid='ignore', divide='ignore'):
            volts = np.where(span > 0, inner / np.where(span > 0, span, 1), self._buffer[a])
        volts[self.ticks[rows] <= 0] = np.nan           # a window of no samples
        self.means_um[rows] = volts * self._scale + self._offset
        self._done = stop
        # keep only what later windows may still need
        keep = int(self.start[stop]) if stop < len(self.start) else self._fetched
        drop = max(0, min(keep, self._fetched) - self._bufferStart)
        self._buffer = self._buffer[drop:]
        self._bufferStart += drop


class SharedFeedback:
    """One scan's feedback windows and the task behind them, shared by the
    detectors that read it (``holders``). The task is closed when every
    window has been worked out, or when the last holder lets go: one APD
    stopped on its own leaves the others reading (a stopped scan closes the
    task with all the others, NidaqManager.stopScan)."""

    def __init__(self, windows: FeedbackWindows, close: Callable[[], None]):
        self.windows = windows
        self._close = close
        self._closeLock = threading.Lock()
        self._holders = set()

    @property
    def users(self) -> int:
        return len(self._holders)

    def hold(self, holder):
        with self._closeLock:
            self._holders.add(id(holder))

    def release(self, holder):
        """``holder`` is done with it; closes the task if it was the last,
        or once every window is worked out. A failed close raises and is
        tried again at the next release."""
        with self._closeLock:
            self._holders.discard(id(holder))
            if self.windows.closed or (self._holders and not self.windows.complete):
                return
            # outside the windows' lock: a detector may be blocked in a read,
            # which closing the task ends
            self._close()
            self.windows.closed = True


_registryLock = threading.Lock()


def shared_feedback(owner, key, holder, make: Callable[[], SharedFeedback]) -> SharedFeedback:
    """The scan's :class:`SharedFeedback`, held for ``holder``, made by
    ``make()`` for the first detector that asks. ``owner`` is the NI-DAQ
    manager; ``key`` an object of this scan only (its trajectory
    description), compared by identity."""
    with _registryLock:
        registry = owner.__dict__.setdefault('_positionFeedbackShares', [])
        registry[:] = [(k, s) for k, s in registry if not s.windows.closed]
        for known, share in registry:
            if known is key:
                share.hold(holder)
                return share
        share = make()
        share.hold(holder)
        registry.append((key, share))
        return share
