"""Computes a panel's preview off the GUI thread, newest request first.

A preview answers "what would these settings do to what I am looking at", so
only the newest request matters: with *Live* on, every pause in typing asks
again, and a result for settings the person has already changed is worse than
none. :class:`PreviewRunner` therefore keeps at most one computation running
and one waiting:

* :meth:`request` returns at once with a request id. If nothing runs, the
  request starts; otherwise it replaces whatever was waiting and the running
  one is asked to stop (its result, if it still arrives, is dropped).
* :attr:`sigFinished` reports ``(request_id, RunOutcome)`` for the newest
  request only, on the GUI thread, so the panel builds or updates its layer
  there.
* :meth:`cancel` drops everything outstanding (the view changed, the panel ran
  for real, the panel closed); :meth:`shutdown` waits for the thread, for
  application exit.

The thread, cancellation and interruption are :class:`ProcessorRunner`'s; what
runs on it is :func:`~imswitch.improcess.processors.execution.execute_preview`,
which records no provenance. A stale computation stuck in C code (a large
filter) finishes that call before it notices it was cancelled; its result is
dropped, and the newest request starts as soon as it has.
"""

from __future__ import annotations

from qtpy import QtCore

from imswitch.improcess.controller.processor_runner import ProcessorRunner
from imswitch.improcess.processors.execution import execute_preview


class PreviewRunner(QtCore.QObject):
    """Newest-wins background previews for one panel."""

    sigStarted = QtCore.Signal(int)
    """A request id whose computation has just started."""
    sigFinished = QtCore.Signal(int, object)
    """``(request_id, RunOutcome)`` of the newest request, never of a stale one."""

    def __init__(self, parent=None, *, runner: ProcessorRunner | None = None):
        super().__init__(parent)
        self._runner = runner if runner is not None else ProcessorRunner(self)
        self._runner.sigFinished.connect(self._onRunnerFinished)
        self._lastId = 0
        #: The request whose result is wanted; None after :meth:`cancel`.
        self._wanted: int | None = None
        #: The request computing now, and the one waiting for it to end.
        self._running: int | None = None
        self._waiting: tuple | None = None

    def isBusy(self) -> bool:
        """Whether a computation runs or waits."""
        return self._runner.isRunning() or self._waiting is not None

    def wantedRequest(self) -> int | None:
        return self._wanted

    def runningRequest(self) -> int | None:
        return self._running

    def request(self, processor, inputs, params: dict, logger) -> int:
        """Ask for a preview; returns its id. Supersedes every earlier request."""
        self._lastId += 1
        request_id = self._lastId
        self._wanted = request_id
        job = (request_id, processor, list(inputs), dict(params or {}), logger)
        if self._runner.isRunning():
            self._waiting = job
            self._runner.cancel()
        else:
            self._start(job)
        return request_id

    def cancel(self) -> None:
        """Drop every outstanding request; nothing more is reported for them."""
        self._wanted = None
        self._waiting = None
        self._runner.cancel()

    def shutdown(self, wait_ms: int) -> bool:
        """Drop everything and wait at most ``wait_ms`` for the thread to end."""
        self._wanted = None
        self._waiting = None
        return self._runner.shutdown(wait_ms)

    def _start(self, job) -> None:
        request_id, processor, inputs, params, logger = job
        if not self._runner.start(processor, inputs, params, logger, execute=execute_preview):
            # Not expected (it was idle); keep the job rather than lose it.
            self._waiting = job
            return
        self._running = request_id
        self.sigStarted.emit(request_id)

    def _onRunnerFinished(self, outcome) -> None:
        finished, self._running = self._running, None
        waiting, self._waiting = self._waiting, None
        if waiting is not None:
            self._start(waiting)
            return
        if finished is not None and finished == self._wanted:
            self._wanted = None
            self.sigFinished.emit(finished, outcome)


__all__ = ["PreviewRunner"]
