"""One Stop for every ImControl activity (docs/gui.rst, "Stop").

Every Stop in ImControl -- a scan panel's, the Recording panel's, the Tiling
panel's, ``api.imcontrol.stopAcquisition()`` -- asks the one
:class:`StopCoordinator` instead of stopping its own activity its own way:

* the **first** request is *graceful*: each running activity finishes the
  unit it is in (a scan its frame, a timelapse its timepoint, tiling its
  tile) so what it has is valid data, and starts nothing further;
* a **further** request while that graceful stop is pending is *now*: each
  activity is stopped immediately, by exactly the stop it always had.

Activities take part by registering a :class:`StopParticipant` while they
run (:meth:`StopCoordinator.register`) and ending it when they end, however
they end. The coordinator knows nothing about scans, recordings or tiling:
a new panel joins by registering itself.

Pure Python and thread-safe: no Qt. Requests may come from any thread; each
participant's callbacks are called on the requesting thread, outside the
coordinator's lock, and are expected to hand work to their own thread where
they need to.
"""

import itertools
import threading

IDLE = 'idle'
GRACEFUL = 'graceful'
NOW = 'now'

#: ``parent`` value asking the coordinator to nest a participant under the
#: most recently registered running participant that drives others (a
#: recording driving a scan series, tiling driving its tile scans).
AUTO = object()

_ORDER = {IDLE: 0, GRACEFUL: 1, NOW: 2}


class StopParticipant:
    """One running activity, as the coordinator sees it.

    ``end()`` must be called when the activity has ended -- finished, failed
    or stopped -- and is idempotent. ``reportFailure()`` is for a participant
    whose stop runs asynchronously and fails after its callback returned.
    """

    def __init__(self, coordinator, name, unit, requestGraceful, requestNow,
                 parent, drives, serial, alive=None):
        self._coordinator = coordinator
        self.name = str(name)
        self.unit = unit or None
        self._requestGraceful = requestGraceful
        self._requestNow = requestNow
        self.parent = parent
        self.drives = bool(drives)
        self.serial = serial
        self._alive = alive
        self.ended = False
        self.gracefulRequested = False
        self.nowRequested = False
        self.nowFailed = False
        self.failureMessage = ''

    def __repr__(self):
        return (f'StopParticipant({self.name!r}, unit={self.unit!r},'
                f' ended={self.ended}, parent={getattr(self.parent, "name", None)!r})')

    @property
    def supportsGraceful(self) -> bool:
        """False when the activity has no unit to finish: graceful == now."""
        return self._requestGraceful is not None and self.unit is not None

    @property
    def depth(self) -> int:
        depth, parent = 0, self.parent
        while parent is not None:
            depth += 1
            parent = parent.parent
        return depth

    @property
    def stopping(self) -> bool:
        """Whether the pending stop (graceful or now) includes this activity."""
        return self._coordinator._isStopping(self)

    def end(self) -> None:
        self._coordinator._end(self)

    def reportFailure(self, stage, message='') -> None:
        self._coordinator._reportFailure(self, stage, message)


class StopState:
    """A snapshot of the coordinator for a panel or a script."""

    __slots__ = ('stage', 'message', 'unit', 'failed', 'failureMessage', 'names')

    def __init__(self, stage, message='', unit=None, failed=False,
                 failureMessage='', names=()):
        self.stage = stage
        self.message = message
        self.unit = unit
        self.failed = failed
        self.failureMessage = failureMessage
        self.names = tuple(names)

    def buttonText(self, stopWord='Stop') -> str:
        """What a Stop button says in this state."""
        if self.stage == GRACEFUL:
            what = f'this {self.unit}' if self.unit else 'this unit'
            return f'Stopping after {what}… (click again to stop now)'
        if self.stage == NOW:
            return 'Stop failed' if self.failed else 'Stopping…'
        return stopWord

    def asDict(self) -> dict:
        return {
            'stage': self.stage, 'message': self.message, 'unit': self.unit,
            'failed': self.failed, 'failureMessage': self.failureMessage,
            'activities': list(self.names),
        }


class StopCoordinator:
    """The two-stage Stop shared by every ImControl activity."""

    def __init__(self, logger=None):
        self._logger = logger
        self._lock = threading.RLock()
        self._participants = []
        self._stopping = []
        self._stage = IDLE
        self._listeners = []
        self._serials = itertools.count(1)

    # ------------------------------------------------------------------
    # Participants
    # ------------------------------------------------------------------

    def register(self, name, *, requestNow, requestGraceful=None, unit=None,
                 parent=None, drives=False, alive=None) -> StopParticipant:
        """Take part in Stop while an activity runs.

        ``requestNow()`` is the activity's immediate stop -- the one it always
        had. ``requestGraceful()`` finishes the current ``unit`` (``'frame'``,
        ``'timepoint'``, ``'tile'``...) and starts nothing further; an activity
        without one (or without a unit) is stopped now on the first request.
        Either may return False or raise to say it failed: a failed graceful
        stop escalates to the immediate stop, a failed immediate stop can be
        retried by asking again.

        ``parent`` is the participant that started this one (``AUTO``: the
        latest running participant registered with ``drives=True``). Outer
        activities are asked first, so they start nothing further before an
        inner one ends its unit.

        ``alive()``, if given, is a backstop for an activity that ended by a
        path that forgot ``end()``: a participant whose ``alive()`` returns
        False is ended the next time the coordinator is asked anything, so a
        stale one can never hold a stop pending (and every start refused).
        """
        if not callable(requestNow):
            raise TypeError('A stop participant needs an immediate stop.')
        with self._lock:
            if parent is AUTO:
                parent = next(
                    (p for p in reversed(self._participants)
                     if p.drives and not p.ended), None)
            participant = StopParticipant(
                self, name, unit, requestGraceful, requestNow, parent, drives,
                next(self._serials), alive)
            self._participants.append(participant)
            if self._stage != IDLE:
                self._log('warning', f'{participant.name} started while a stop is pending; '
                                     'it is not part of that stop.')
        self._notify()
        return participant

    def participants(self):
        self._prune()
        with self._lock:
            return tuple(p for p in self._participants if not p.ended)

    def _prune(self):
        """End participants whose ``alive()`` says they have ended."""
        with self._lock:
            candidates = [p for p in self._participants
                          if not p.ended and p._alive is not None]
        for participant in candidates:
            try:
                alive = participant._alive()
            except Exception:
                alive = True
            if alive is False:
                self._log('warning', f'{participant.name} ended without telling '
                                     'the common Stop; forgetting it.')
                self._end(participant)

    def hasParticipants(self) -> bool:
        return bool(self.participants())

    def _end(self, participant):
        with self._lock:
            if participant.ended:
                return
            participant.ended = True
            if participant in self._participants:
                self._participants.remove(participant)
            self._resetIfDone()
        self._notify()

    def _resetIfDone(self):
        if self._stage != IDLE and all(p.ended for p in self._stopping):
            self._stage = IDLE
            self._stopping = []

    def _isStopping(self, participant) -> bool:
        with self._lock:
            return self._stage != IDLE and participant in self._stopping

    # ------------------------------------------------------------------
    # Stop
    # ------------------------------------------------------------------

    @property
    def stage(self) -> str:
        self._prune()
        with self._lock:
            return self._stage

    def request_stop(self, now=False) -> str:
        """The common Stop. Returns the stage it left the coordinator in.

        Idle -> graceful (or now with ``now=True``, or when nothing running
        has a unit to finish); graceful -> now; now -> now again, retrying
        each activity whose immediate stop failed. ``'idle'`` back means
        nothing was running.
        """
        self._prune()
        with self._lock:
            live = [p for p in self._participants if not p.ended]
            if self._stage == IDLE:
                if not live:
                    return IDLE
                self._stopping = list(live)
                wantsGraceful = not now and any(p.supportsGraceful for p in live)
                target = GRACEFUL if wantsGraceful else NOW
            else:
                target = NOW
            self._stage = target
            calls = []
            for p in self._ordered(p for p in self._stopping if not p.ended):
                if target == GRACEFUL and p.supportsGraceful:
                    if not p.gracefulRequested:
                        p.gracefulRequested = True
                        calls.append((p, GRACEFUL))
                elif not p.nowRequested or p.nowFailed:
                    p.nowRequested = True
                    p.nowFailed = False
                    p.failureMessage = ''
                    calls.append((p, NOW))
        self._notify()
        escalate = False
        for participant, kind in calls:
            if participant.ended:
                continue
            ok, message = self._call(participant, kind)
            if ok:
                continue
            if kind == GRACEFUL:
                self._log('error', f'The graceful stop of {participant.name} failed'
                                   f'{": " + message if message else ""}; stopping now instead.')
                escalate = True
            else:
                self._markNowFailed(participant, message)
        if escalate:
            return self.request_stop(now=True)
        with self._lock:
            self._resetIfDone()
            # The stage this request asked for (others may have moved it on
            # since), or idle when what it stopped has already ended.
            stage = IDLE if self._stage == IDLE else target
        self._notify()
        return stage

    def _call(self, participant, kind):
        callback = (participant._requestGraceful if kind == GRACEFUL
                    else participant._requestNow)
        try:
            result = callback()
        except Exception as error:
            self._log('error', f'Stop ({kind}) of {participant.name} raised', exc_info=True)
            return False, str(error) or type(error).__name__
        if result is False:
            return False, ''
        return True, ''

    def _markNowFailed(self, participant, message):
        with self._lock:
            participant.nowFailed = True
            participant.failureMessage = message
        self._log('error', f'The immediate stop of {participant.name} failed'
                           f'{": " + message if message else ""}; Stop can be clicked again.')
        self._notify()

    def _reportFailure(self, participant, stage, message=''):
        if participant.ended:
            return
        if stage == GRACEFUL:
            self._log('error', f'The graceful stop of {participant.name} failed'
                               f'{": " + message if message else ""}; stopping now instead.')
            self.request_stop(now=True)
        else:
            self._markNowFailed(participant, message)

    @staticmethod
    def _ordered(participants):
        return sorted(participants, key=lambda p: (p.depth, p.serial))

    # ------------------------------------------------------------------
    # What panels and scripts see
    # ------------------------------------------------------------------

    def state(self) -> StopState:
        self._prune()
        with self._lock:
            stage = self._stage
            stopping = [p for p in self._stopping if not p.ended]
            if stage == IDLE:
                return StopState(IDLE, names=[p.name for p in self._participants if not p.ended])
            roots = self._ordered(p for p in stopping if p.parent is None or p.parent.ended
                                  or p.parent not in stopping) or self._ordered(stopping)
            failed = [p for p in stopping if p.nowFailed]
            unit = next((p.unit for p in roots if p.supportsGraceful), None)
            if stage == GRACEFUL:
                parts = [f'{p.name} after this {p.unit}' if p.supportsGraceful
                         else f'{p.name} now' for p in roots]
                message = 'Stopping ' + '; '.join(parts) if parts else 'Stopping'
            elif failed:
                message = 'Stop failed: ' + '; '.join(
                    f'{p.name}' + (f' ({p.failureMessage})' if p.failureMessage else '')
                    for p in failed) + '. Click Stop to try again.'
            else:
                message = 'Stopping ' + ', '.join(p.name for p in roots) + ' now'
            return StopState(
                stage, message, unit=unit, failed=bool(failed),
                failureMessage='; '.join(p.failureMessage for p in failed if p.failureMessage),
                names=[p.name for p in stopping])

    def message(self) -> str:
        return self.state().message

    def refusal(self, what='It') -> str:
        """Why nothing may start now ('' when it may): a stop is pending."""
        state = self.state()
        if state.stage == IDLE:
            return ''
        return f'{what} was not started: {state.message[0].lower()}{state.message[1:]} is in progress.'

    # ------------------------------------------------------------------
    # Listeners
    # ------------------------------------------------------------------

    def addListener(self, callback) -> None:
        """``callback()`` after every change, on the thread that made it."""
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def removeListener(self, callback) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def _notify(self):
        with self._lock:
            listeners = tuple(self._listeners)
        for callback in listeners:
            try:
                callback()
            except Exception:
                self._log('error', 'A stop-state listener failed', exc_info=True)

    def _log(self, level, message, **kwargs):
        if self._logger is not None:
            getattr(self._logger, level)(message, **kwargs)


def stop_coordinator_of(commChannel):
    """The channel's :class:`StopCoordinator`, or None (a test double)."""
    coordinator = getattr(commChannel, '__dict__', {}).get('stopCoordinator')
    if coordinator is None:
        try:
            coordinator = getattr(commChannel, 'stopCoordinator', None)
        except Exception:
            return None
    return coordinator if isinstance(coordinator, StopCoordinator) else None


def request_common_stop(commChannel, fallback=None, *, now=False):
    """What every Stop button calls: the common Stop, or -- when nothing is
    registered with it (an activity that does not take part, a test double)
    -- the panel's own ``fallback`` stop. Returns the stage."""
    coordinator = stop_coordinator_of(commChannel)
    if coordinator is not None and coordinator.hasParticipants():
        stopAcquisition = getattr(commChannel, 'stopAcquisition', None)
        if callable(stopAcquisition):
            return stopAcquisition(now=now)
        return coordinator.request_stop(now=now)
    if coordinator is not None and coordinator.stage != IDLE:
        return coordinator.request_stop(now=now)
    if fallback is not None:
        fallback()
    return IDLE


def start_refusal(commChannel, what='It') -> str:
    """'' if a start may go ahead, else why not (a stop is pending)."""
    coordinator = stop_coordinator_of(commChannel)
    return coordinator.refusal(what) if coordinator is not None else ''


__all__ = [
    'AUTO', 'GRACEFUL', 'IDLE', 'NOW', 'StopCoordinator', 'StopParticipant',
    'StopState', 'request_common_stop', 'start_refusal', 'stop_coordinator_of',
]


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
