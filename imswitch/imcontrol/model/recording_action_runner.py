"""Runs the after-recording actions for each announced set of files. Qt-free.

The runner owns no thread of its own except the copy worker; the caller
(``AfterRecordingController``) hands it records on the GUI thread and
receives readable messages through ``report(level, text)``, where level is
``'info'``, ``'warning'`` or ``'error'``. The rule that holds for every kind:
an action that cannot run says why through ``report``; nothing is dropped
silently.

While anything acquires (``isBusy()``), the three kinds wait, so that nothing
competes with the acquisition: a script can move hardware, a copy takes disk
and network bandwidth the next recording needs, and opening data in ImProcess
takes memory and CPU. A copy action opts out with ``copyWhileAcquiring``.
Waiting runs are **merged** per (action, kind of files): when released, a
script is started once with every path in order, a copy job is made per
path, and ImProcess is asked once to open all of them.

Copies are fed to the copy worker **one at a time**: the runner keeps the
released jobs and hands the next one over only when the previous one has
ended (``onCopyOutcome``, moved to the GUI thread by ``callLater``), asking
``isBusy()`` again before each. A recording that starts in the middle of a
200-file batch therefore has to share the disk with one file, not with the
rest of the batch.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .recording_actions import (
    KIND_COPY, KIND_OPEN_IN_IMPROCESS, KIND_SCRIPT, AfterRecordingAction, FilesWritten, LoadResult,
    callWithTimeout, expandDestination, scriptProblems, validate,
)
from .recording_copy import CopyJob, CopyOutcome, CopyQueue

Report = Callable[[str, str], None]

#: A hold is said on the status line again this often (seconds) while it lasts.
HOLD_REPEAT_S = 60.0

#: A script file is looked for on a worker; the release waits this long (seconds) for its answer.
SCRIPT_CHECK_TIMEOUT_S = 1.0

#: "Open in ImProcess" opens at most this many files at once; of a bigger
#: merged batch the last ones are opened and the rest are reported.
MAX_OPEN_FILES = 20


@dataclass
class _Waiting:
    """Files waiting for one (action, kind of files)."""
    action: AfterRecordingAction
    kind: str
    paths: List[str] = field(default_factory=list)
    #: ``copy``: the destination folder as it was expanded when the files were written.
    folder: str = ''

    def add(self, paths) -> None:
        self.paths = list(dict.fromkeys([*self.paths, *paths]))


def _key(action: AfterRecordingAction, kind: str) -> Tuple[str, str]:
    return json.dumps(action.toDict(), sort_keys=True, default=str), kind


def _names(paths: List[str], limit: int = 5) -> str:
    shown = ', '.join(paths[:limit])
    return shown + (f' and {len(paths) - limit} more' if len(paths) > limit else '')


class ActionRunner:
    def __init__(self, *, loadActions: Callable[[], LoadResult], setup: Optional[str],
                 report: Report, copyQueue: Optional[CopyQueue] = None,
                 openInImProcess: Optional[Callable[[List[str]], bool]] = None,
                 runScript: Optional[Callable[[str, Dict[str, Any], str], None]] = None,
                 isBusy: Callable[[], Optional[str]] = lambda: None,
                 isScriptModuleLoaded: Callable[[], bool] = lambda: True,
                 callLater: Callable[[Callable[[], None]], None] = lambda function: function(),
                 clock: Callable[[], float] = time.monotonic):
        self._loadActions = loadActions
        #: ``open(paths) -> bool``: False when ImProcess is not loaded.
        self._open = openInImProcess
        #: ``runScript(path, inputs, requestId)`` asks for a script run.
        self._runScript = runScript
        #: ``isBusy() -> reason or None``: why runs must wait (read-only).
        self._isBusy = isBusy
        #: ``isScriptModuleLoaded() -> bool``: whether anything answers a script request.
        self._scriptModuleLoaded = isScriptModuleLoaded
        #: ``callLater(function)`` runs ``function`` on the caller's (GUI) thread;
        #: a copy's outcome arrives on the copy worker.
        self._callLater = callLater
        self._clock = clock
        self._holdReportedAt: Optional[float] = None
        #: Waiting for the instrument to be idle, merged per (action, kind), in order.
        self._heldScripts: 'OrderedDict[Tuple[str, str], _Waiting]' = OrderedDict()
        self._heldCopies: 'OrderedDict[Tuple[str, str], _Waiting]' = OrderedDict()
        self._heldOpens: 'OrderedDict[Tuple[str, str], _Waiting]' = OrderedDict()
        #: Released copy jobs not yet handed to the copy worker, in order, and the one it has.
        self._copyJobs: 'deque[Tuple[AfterRecordingAction, CopyJob]]' = deque()
        self._copyInFlight: Optional[CopyJob] = None
        self._copyLock = threading.RLock()
        self._scriptRequest: Optional[str] = None  # the run in flight
        self._scriptPaths: List[str] = []  # its files
        self._setup = setup
        self._report = report
        self._copy = copyQueue or CopyQueue(self._onCopyOutcome)
        if copyQueue is not None:
            copyQueue._onOutcome = self._onCopyOutcome
        self._problemsReported: Set[str] = set()
        self._closing = False

    # -- entry ----------------------------------------------------------------

    def onFilesWritten(self, record: FilesWritten) -> None:
        """Run every enabled action that applies to ``record``."""
        if self._closing:
            return
        loaded = self._loadActions()
        for problem in loaded.problems:
            self._reportOnce('error', problem)
        seen: Set[Tuple[str, str]] = set()
        for action in loaded.actions:
            if not action.enabled or not action.appliesToKind(record.kind):
                continue
            if _key(action, record.kind) in seen:
                continue  # an identical action runs once
            seen.add(_key(action, record.kind))
            if action.kind == KIND_SCRIPT and self._scriptRequest is not None:
                # Written while one of OUR hook scripts runs (from its request
                # to its end): a script that records or snaps would otherwise
                # start itself again for ever. Copies and opening still apply.
                # Whose recording it was cannot be told (the user may have
                # started one meanwhile), so the message says only what is known.
                self._report('info', f'After recording: {action.describe()} not run: an '
                                     f'after-recording script was running.')
                continue
            if (record.stoppedEarly and action.kind in (KIND_SCRIPT, KIND_OPEN_IN_IMPROCESS)
                    and not action.includeStoppedEarly):
                self._report('info', f'After recording: {action.describe()} not run: the recording '
                                     f'stopped early (tick "Also for recordings stopped early" '
                                     f'on the action to include them).')
                continue
            # No file system is probed here: this runs on the window's thread.
            problems = validate(action, setup=self._setup, probe=False)
            if problems:
                self._reportOnce('error', f'After recording: {action.describe()} was not '
                                          f'run. {" ".join(problems)}')
                continue
            try:
                self._run(action, record)
            except Exception as error:  # noqa: BLE001 -- one action must not stop the rest
                self._report('error', f'After recording: {action.describe()} failed: '
                                      f'{type(error).__name__}: {error}')
        self.releaseHeld()

    def _run(self, action: AfterRecordingAction, record: FilesWritten) -> None:
        if action.kind == KIND_COPY:
            folder = expandDestination(action.destination, setup=self._setup)
            if action.copyWhileAcquiring:
                self._queueCopies(action, folder, list(record.paths))
            else:
                self._wait(self._heldCopies, action, record, folder)
        elif action.kind == KIND_SCRIPT:
            if not self._scriptModuleLoaded():
                self._reportOnce('error', f'After recording: {action.describe()} not run: the '
                                          f'Scripting module is not loaded.')
                return
            self._wait(self._heldScripts, action, record)
        elif action.kind == KIND_OPEN_IN_IMPROCESS:
            self._wait(self._heldOpens, action, record)

    @staticmethod
    def _wait(table, action: AfterRecordingAction, record: FilesWritten, folder: str = '') -> None:
        key = _key(action, record.kind)
        waiting = table.get(key)
        if waiting is None:
            waiting = table[key] = _Waiting(action, record.kind, folder=folder)
        waiting.add(record.paths)

    # -- holding and releasing ---------------------------------------------------

    def heldScripts(self) -> int:
        """Script runs waiting (merged: one per action and kind of files)."""
        return len(self._heldScripts)

    def heldCount(self) -> int:
        """Everything waiting for the instrument to be idle (runs, not files)."""
        return (len(self._heldScripts) + len(self._heldCopies) + len(self._heldOpens)
                + len(self._copyJobs))

    def discardHeld(self) -> int:
        """Drop every held script run (the escape from a hold that will not end);
        returns how many. Said on the status line, never silent."""
        count = len(self._heldScripts)
        files = [p for waiting in self._heldScripts.values() for p in waiting.paths]
        self._heldScripts.clear()
        if not self.heldCount():
            self._holdReportedAt = None
        if count:
            self._report('warning', f'After recording: {count} held script run(s) were discarded '
                                    f'at your request; they were not run on {_names(files)}.')
        return count

    def releaseHeld(self) -> None:
        """Start what was waiting if nothing acquires: queue the copies, open
        the files, start the next script run (one at a time). Cheap; safe to
        call as often as you like."""
        if self._closing or not self.heldCount():
            return
        busy = self._isBusy()
        if busy:
            self._feedCopy()  # only a copy that may run while acquiring goes on
            self._reportHold(busy)
            return
        self._holdReportedAt = None
        while self._heldCopies:
            self._queueCopies(*self._take(self._heldCopies))
        self._feedCopy()
        while self._heldOpens:
            action, _folder, paths = self._take(self._heldOpens)
            self._openMerged(action, paths)
        self._releaseScript()

    @staticmethod
    def _take(table):
        _key_, waiting = table.popitem(last=False)
        return waiting.action, waiting.folder, list(waiting.paths)

    def _reportHold(self, busy: str) -> None:
        now = self._clock()
        if self._holdReportedAt is not None and now - self._holdReportedAt < HOLD_REPEAT_S:
            return
        self._holdReportedAt = now
        parts = []
        copies = len(self._heldCopies) + sum(
            1 for action, _job in self._copyJobs if not action.copyWhileAcquiring)
        for count, what in ((len(self._heldScripts), 'script run(s)'), (copies, 'copy job(s)'),
                            (len(self._heldOpens), '"open in ImProcess" request(s)')):
            if count:
                parts.append(f'{count} {what}')
        if not parts:
            return
        self._report('info', f'After recording: {", ".join(parts)} held until {busy} has ended '
                             f'(scripts can move hardware; copies would compete with the '
                             f'recording for the disk).')

    def _queueCopies(self, action: AfterRecordingAction, folder: str, paths: List[str]) -> None:
        """Keep one job per path for the copy worker, which gets them one at a time."""
        with self._copyLock:
            for path in paths:
                self._copyJobs.append((action, CopyJob(path, folder, action.describe())))
        self._feedCopy()

    def _feedCopy(self) -> None:
        """Give the copy worker the next job if it has none: asks ``isBusy()``
        first unless the action copies while acquiring (a recording that
        started meanwhile then waits for nothing but this one file)."""
        with self._copyLock:
            while not self._closing and self._copyInFlight is None and self._copyJobs:
                action, job = self._copyJobs[0]
                if not action.copyWhileAcquiring:
                    busy = self._isBusy()
                    if busy:
                        self._reportHold(busy)
                        return
                self._copyJobs.popleft()
                self._handOver(job)

    def _handOver(self, job: CopyJob) -> None:
        if self._copy.submit(job):
            self._copyInFlight = job
        else:
            self._report('error', f'After recording: {job.source} was not copied to '
                                  f'{job.destinationFolder}: ImSwitch is closing.')

    def waitForCopies(self, timeout: Optional[float] = None) -> bool:
        """Wait until every released copy has ended (also the ones the worker
        has not been given yet); False on timeout. For tests and shutdown."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._copyLock:
                done = not self._copyJobs and self._copyInFlight is None
            if done and self._copy.waitUntilIdle(0):
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.01)

    def _openMerged(self, action: AfterRecordingAction, paths: Optional[List[str]] = None) -> None:
        paths = list(paths or [])
        notOpened = max(0, len(paths) - MAX_OPEN_FILES)
        if notOpened:
            paths = paths[-MAX_OPEN_FILES:]
        if self._open is None or not self._open(paths):
            self._reportOnce('warning', 'After recording: "open in ImProcess" is set, '
                                        'but ImProcess is not loaded, so nothing is opened.')
            return
        if notOpened:
            self._report('warning', f'After recording: "open in ImProcess" opened the last '
                                    f'{MAX_OPEN_FILES} files; {notOpened} earlier file(s) were '
                                    f'not opened (open them from File > Quick load data).')

    # -- scripts --------------------------------------------------------------
    #
    # A script can move hardware, so a script action never starts while
    # anything acquires: a recording, a lapse (also between its timepoints),
    # a tiling run or a scan. The runs wait here and start one at a time once
    # ``isBusy()`` says nothing is running; the caller asks again
    # (``releaseHeld``) as the state changes. Files written while a run waits
    # join it: it runs once with every path, in the order they were written
    # (the ``paths`` may span several acquisitions).

    def _releaseScript(self) -> None:
        if not self._heldScripts or self._scriptRequest is not None:
            return
        waiting = self._heldScripts.popitem(last=False)[1]
        action, paths = waiting.action, list(waiting.paths)
        problems = validate(action, setup=self._setup, probe=False)
        if not problems:
            # the file system is asked on a worker: a share that hangs must not freeze the window
            finished, found = callWithTimeout(lambda: scriptProblems(action.script),
                                              SCRIPT_CHECK_TIMEOUT_S, 'AfterRecordingScriptCheck')
            if not finished:
                self._report('error', f'After recording: {action.describe()} not run: script not '
                                      f'reachable (no answer within {SCRIPT_CHECK_TIMEOUT_S:g} s); '
                                      f'files: {_names(paths)}.')
                return self._releaseScript()
            problems = [f'The script file {action.script!r} could not be checked: {found}']\
                if isinstance(found, Exception) else list(found)
            if problems:  # the same text every time: said once
                self._reportOnce('error', f'After recording: {action.describe()} was not run. '
                                          f'{" ".join(problems)}')
                return self._releaseScript()
        if not self._scriptModuleLoaded():
            problems.append('The Scripting module is not loaded.')
        if problems or self._runScript is None:
            self._report('error', f'After recording: {action.describe()} was not run on '
                                  f'{_names(paths)}. '
                                  f'{" ".join(problems) or "No script runner is available."}')
            return self._releaseScript()
        inputs = {'paths': paths, 'kind': waiting.kind}
        # The id is ours before the request leaves: a run refused at once
        # finishes before the call returns.
        requestId = uuid.uuid4().hex
        self._scriptRequest = requestId
        self._scriptPaths = paths
        self._report('info', f'After recording: running {action.script} on '
                             f'{len(paths)} {waiting.kind} file(s).')
        try:
            self._runScript(action.script, inputs, requestId)
        except Exception as error:  # noqa: BLE001
            if self._scriptRequest == requestId:
                self._scriptRequest = None
            self._report('error', f'After recording: could not start {action.describe()} on '
                                  f'{_names(paths)}: {type(error).__name__}: {error}')
            self._releaseScript()

    def scriptFinished(self, requestId: Optional[str], ok: bool, detail: str = '') -> None:
        """A script run ended (any run; only ours is acted on)."""
        if requestId is None or requestId != self._scriptRequest:
            return
        self._scriptRequest = None
        paths, self._scriptPaths = self._scriptPaths, []
        self._report('info' if ok else 'error',
                     'After recording: the script run ended.' if ok else
                     f'After recording: the script run did not succeed: {detail or "failed"} '
                     f'(it was run on {len(paths)} file(s): {", ".join(paths)}).')
        self.releaseHeld()

    # -- copy -----------------------------------------------------------------

    def _onCopyOutcome(self, outcome: CopyOutcome) -> None:
        """On the copy worker's thread: say how the job ended, then let the GUI
        thread give the worker its next one."""
        with self._copyLock:
            if self._copyInFlight == outcome.job:
                self._copyInFlight = None
        self._report('info' if outcome.ok else 'error', outcome.message())
        self._callLater(self._feedCopy)

    def copyPending(self) -> List[CopyJob]:
        return self._copy.pending()

    # -- closing --------------------------------------------------------------

    def beginClose(self) -> None:
        """No new work is taken; copies already queued may finish. Held copies
        are queued first when nothing acquires any more; what is still held is
        reported, not run."""
        busy = self._isBusy()
        if not busy:
            while self._heldCopies:
                self._queueCopies(*self._take(self._heldCopies))
        with self._copyLock:
            # everything released goes to the worker now; no outcome will feed it later
            leftover = []
            while self._copyJobs:
                action, job = self._copyJobs.popleft()
                if busy and not action.copyWhileAcquiring:
                    leftover.append(job)
                else:
                    self._handOver(job)
            self._closing = True
        self._copy.close()
        if leftover:
            self._report('error', f'ImSwitch closed before {len(leftover)} copy job(s) were not '
                                  f'made; copy the files by hand: '
                                  f'{_names([job.source for job in leftover], 10)}.')
        for table, what in ((self._heldScripts, 'script run(s) were not started'),
                            (self._heldCopies, 'copy job(s) were not made; copy the files by hand'),
                            (self._heldOpens, '"open in ImProcess" request(s) were not made')):
            if table:
                files = [p for waiting in table.values() for p in waiting.paths]
                self._report('error', f'ImSwitch closed before {len(table)} {what}: {_names(files, 10)}.')
                table.clear()

    def finishClose(self) -> List[CopyJob]:
        """Give up on what is still queued; returns the copies not made, after
        reporting them."""
        left = self._copy.shutdown(0)
        for scratch in self._copy.scratchLeft():
            self._report('error', f'ImSwitch closed while a copy was still writing and the '
                                  f'destination did not answer: the unfinished copy is left on '
                                  f'{os.path.dirname(scratch)} in {os.path.basename(scratch)}: '
                                  f'remove it by hand.')
        if left:
            names = ', '.join(f'{job.source} -> {job.destinationFolder}' for job in left)
            self._report('error', f'ImSwitch closed before {len(left)} file(s) were '
                                  f'copied: {names}. Copy them by hand.')
        return left

    # -- helpers --------------------------------------------------------------

    def _reportOnce(self, level: str, text: str) -> None:
        if text in self._problemsReported:
            return
        self._problemsReported.add(text)
        self._report(level, text)
