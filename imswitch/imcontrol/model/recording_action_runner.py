"""Runs the after-recording actions for each announced set of files. Qt-free.

The runner owns no thread of its own except the copy worker; the caller
(``AfterRecordingController``) hands it records on the GUI thread and
receives readable messages through ``report(level, text)``, where level is
``'info'``, ``'warning'`` or ``'error'``. The rule that holds for every kind:
an action that cannot run says why through ``report``; nothing is dropped
silently.
"""
from __future__ import annotations

from typing import Callable, List, Optional, Set

from .recording_actions import (
    KIND_COPY, KIND_OPEN_IN_IMPROCESS, AfterRecordingAction, FilesWritten, LoadResult, expandDestination, validate,
)
from .recording_copy import CopyJob, CopyOutcome, CopyQueue

Report = Callable[[str, str], None]


class ActionRunner:
    def __init__(self, *, loadActions: Callable[[], LoadResult], setup: Optional[str],
                 report: Report, copyQueue: Optional[CopyQueue] = None,
                 openInImProcess: Optional[Callable[[List[str]], bool]] = None):
        self._loadActions = loadActions
        #: ``open(paths) -> bool``: False when ImProcess is not loaded.
        self._open = openInImProcess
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
        elif action.kind == KIND_OPEN_IN_IMPROCESS:
            if self._open is None or not self._open(list(record.paths)):
                self._reportOnce('warning', 'After recording: "open in ImProcess" is set, '
                                            'but ImProcess is not loaded, so nothing is opened.')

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
