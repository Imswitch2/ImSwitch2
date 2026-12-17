"""Runs the after-recording actions for each announced set of files. Qt-free.

The runner owns no thread of its own except the copy worker; the caller
(``AfterRecordingController``) hands it records on the GUI thread and
receives readable messages through ``report(level, text)``, where level is
``'info'``, ``'warning'`` or ``'error'``. The rule that holds for every kind:
an action that cannot run says why through ``report``; nothing is dropped
silently.
"""
from __future__ import annotations

import uuid
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple

from .recording_actions import (
    KIND_COPY, KIND_OPEN_IN_IMPROCESS, KIND_SCRIPT, AfterRecordingAction, FilesWritten, LoadResult, expandDestination, validate,
)
from .recording_copy import CopyJob, CopyOutcome, CopyQueue

Report = Callable[[str, str], None]


class ActionRunner:
    def __init__(self, *, loadActions: Callable[[], LoadResult], setup: Optional[str],
                 report: Report, copyQueue: Optional[CopyQueue] = None,
                 openInImProcess: Optional[Callable[[List[str]], bool]] = None,
                 runScript: Optional[Callable[[str, Dict[str, Any], str], None]] = None,
                 isBusy: Callable[[], Optional[str]] = lambda: None):
        self._loadActions = loadActions
        #: ``open(paths) -> bool``: False when ImProcess is not loaded.
        self._open = openInImProcess
        #: ``runScript(path, inputs, requestId)`` asks for a script run.
        self._runScript = runScript
        #: ``isBusy() -> reason or None``: why scripts must wait (read-only).
        self._isBusy = isBusy
        #: Script runs waiting for the instrument to be idle, in order.
        self._held: Deque[Tuple[AfterRecordingAction, FilesWritten]] = deque()
        self._scriptRequest: Optional[str] = None  # the run in flight
        self._holdReported = False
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
        for action in loaded.actions:
            if not action.enabled or not action.appliesToKind(record.kind):
                continue
            problems = validate(action, setup=self._setup)
            if problems:
                self._reportOnce('error', f'After recording: {action.describe()} was not '
                                          f'run. {" ".join(problems)}')
                continue
            try:
                self._run(action, record)
            except Exception as error:  # noqa: BLE001 -- one action must not stop the rest
                self._report('error', f'After recording: {action.describe()} failed: '
                                      f'{type(error).__name__}: {error}')

    def _run(self, action: AfterRecordingAction, record: FilesWritten) -> None:
        if action.kind == KIND_COPY:
            folder = expandDestination(action.destination, setup=self._setup)
            for path in record.paths:
                if not self._copy.submit(CopyJob(path, folder, action.describe())):
                    self._report('error', f'After recording: {path} was not copied to '
                                          f'{folder}: ImSwitch is closing.')
        elif action.kind == KIND_SCRIPT:
            self._held.append((action, record))
            self.releaseScripts()
        elif action.kind == KIND_OPEN_IN_IMPROCESS:
            if self._open is None or not self._open(list(record.paths)):
                self._reportOnce('warning', 'After recording: "open in ImProcess" is set, '
                                            'but ImProcess is not loaded, so nothing is opened.')

    # -- scripts --------------------------------------------------------------
    #
    # A script can move hardware, so a script action never starts while
    # anything acquires: a recording, a lapse (also between its timepoints),
    # a tiling run or a scan. The runs wait here, in the order their files
    # were written, and start one at a time once ``isBusy()`` says nothing is
    # running; the caller asks again (``releaseScripts``) as the state changes.

    def heldScripts(self) -> int:
        return len(self._held)

    def releaseScripts(self) -> None:
        """Start the next held script run if nothing acquires and no run of
        ours is in flight. Cheap; safe to call as often as you like."""
        if self._closing or not self._held or self._scriptRequest is not None:
            return
        busy = self._isBusy()
        if busy:
            if not self._holdReported:
                self._holdReported = True
                self._report('info', f'After recording: {len(self._held)} script run(s) are '
                                     f'held until {busy} has ended; scripts can move hardware.')
            return
        action, record = self._held.popleft()
        if not self._held:
            self._holdReported = False
        problems = validate(action, setup=self._setup)
        if problems or self._runScript is None:
            self._report('error', f'After recording: {action.describe()} was not run. '
                                  f'{" ".join(problems) or "No script runner is available."}')
            return self.releaseScripts()
        inputs = {'paths': list(record.paths), 'kind': record.kind}
        # The id is ours before the request leaves: a run refused at once
        # finishes before the call returns.
        requestId = uuid.uuid4().hex
        self._scriptRequest = requestId
        self._report('info', f'After recording: running {action.script} on '
                             f'{len(record.paths)} {record.kind} file(s).')
        try:
            self._runScript(action.script, inputs, requestId)
        except Exception as error:  # noqa: BLE001
            if self._scriptRequest == requestId:
                self._scriptRequest = None
            self._report('error', f'After recording: could not start {action.describe()}: '
                                  f'{type(error).__name__}: {error}')
            self.releaseScripts()

    def scriptFinished(self, requestId: Optional[str], ok: bool, detail: str = '') -> None:
        """A script run ended (any run; only ours is acted on)."""
        if requestId is None or requestId != self._scriptRequest:
            return
        self._scriptRequest = None
        self._report('info' if ok else 'error',
                     'After recording: the script run ended.' if ok else
                     f'After recording: the script run did not succeed: {detail or "failed"}')
        self.releaseScripts()

    # -- copy -----------------------------------------------------------------

    def _onCopyOutcome(self, outcome: CopyOutcome) -> None:
        self._report('info' if outcome.ok else 'error', outcome.message())

    def copyPending(self) -> List[CopyJob]:
        return self._copy.pending()

    # -- closing --------------------------------------------------------------

    def beginClose(self) -> None:
        """No new work is taken; copies already queued may finish."""
        self._closing = True
        self._copy.close()
        if self._held:
            self._report('error', f'ImSwitch closed before {len(self._held)} script run(s) '
                                  f'were started; they were not run.')
            self._held.clear()

    def finishClose(self) -> List[CopyJob]:
        """Give up on what is still queued; returns the copies not made, after
        reporting them."""
        left = self._copy.shutdown(0)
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
