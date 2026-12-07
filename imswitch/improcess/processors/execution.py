"""One processor run that can be cancelled and can stream what it prints.

Qt-free, like :mod:`~imswitch.improcess.processors.run`, which it wraps: the GUI
runs it on a worker thread (:mod:`~imswitch.improcess.controller.processor_runner`),
and a test or a headless caller can run it anywhere.

Cancellation is the one ImScripting uses (``imcommon.model.cancellation``): a
:class:`CancelToken` published to the run's thread. A processor that loops can
call ``imswitch.imcommon.model.checkpoint()`` to stop at a point of its choosing;
one that does not is interrupted by the runner, which injects
``OperationCancelled`` into the thread after a grace period. That is a
``BaseException``, so an ``except Exception`` in the code being run cannot
swallow it.
"""

from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass, field

from imswitch.imcommon.model import (
    CancelToken,
    OperationCancelled,
    clearCurrentCancelToken,
    routeThisThreadsOutputTo,
    setCurrentCancelToken,
)
from imswitch.improcess.processors.run import run_processor


_progress_local = threading.local()


def report_progress(event) -> None:
    """Send a structured progress event to the active GUI processor runner.

    Safe to call from processor.apply(), including drop-in plugins. Outside a
    worker's execution context this is a no-op. No Qt objects cross the API.
    """
    callback = getattr(_progress_local, "callback", None)
    if callback is not None:
        callback(event)


@dataclass(frozen=True)
class RunOutcome:
    """How a run ended: what it made, what failed, or that it was cancelled.

    A cancelled run has neither results nor failures: what it had made is
    discarded, because nothing half-finished should reach the results list.
    """

    results: list = field(default_factory=list)
    failures: list = field(default_factory=list)
    cancelled: bool = False


class _CallbackSink:
    """Hands each piece of what the run prints to ``callback``."""

    def __init__(self, callback):
        self._callback = callback

    def write(self, text):
        if text:
            self._callback(text)
        return len(text)

    def flush(self):
        pass


class _UnroutedLogger:
    """A logger whose records go to the real stream even while the run's output is captured.

    The framework logs a failed run (``logger.exception``) from the run's own
    thread, and the log handler writes to ``stderr``: captured, the traceback
    would appear in the panel's output, above the one-line error the panel shows.
    """

    def __init__(self, logger):
        self._logger = logger

    def __getattr__(self, name):
        target = getattr(self._logger, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            with routeThisThreadsOutputTo(None):
                return target(*args, **kwargs)

        return call


def execute_run(processor, inputs, params: dict, logger, *, token=None, on_output=None, on_progress=None) -> RunOutcome:
    """:func:`~imswitch.improcess.processors.run.run_processor` with cancel and output.

    ``token`` (a fresh one if not given) is published to this thread for the
    duration, so ``checkpoint()`` inside the processor honours it. ``on_output``,
    if given, is called with what the processor prints and writes to ``stderr``
    as it does so, from this thread, and only for this thread's output; without
    it the output goes where it always went.

    A run that was asked to stop is reported as cancelled even if it finished
    first: the person pressed Cancel and does not expect a result.
    """
    token = token if token is not None else CancelToken()
    previous_progress_callback = getattr(_progress_local, "callback", None)
    _progress_local.callback = on_progress
    setCurrentCancelToken(token)
    try:
        routed = (
            routeThisThreadsOutputTo(_CallbackSink(on_output))
            if on_output is not None
            else contextlib.nullcontext()
        )
        with routed:
            results, failures = run_processor(
                processor, inputs, params,
                _UnroutedLogger(logger) if on_output is not None else logger,
            )
    except OperationCancelled:
        return RunOutcome(cancelled=True)
    finally:
        clearCurrentCancelToken()
        _progress_local.callback = previous_progress_callback
    if token.isStopRequested():
        return RunOutcome(cancelled=True)
    return RunOutcome(results=list(results), failures=list(failures))


def _preview_outputs(output) -> list:
    """What a preview's ``apply`` returned, as a flat list, with nothing attached.

    Deliberately not :func:`~imswitch.improcess.processors.base.normalize_processor_output`:
    that records the run's footprint and identity on each result, and a
    preview is not a step anyone took. Anything ``apply`` returns is accepted
    (a panel's own preview job may return a plain object).
    """
    from imswitch.improcess.processors.base import ProcessorOutput

    if output is None:
        return []
    if isinstance(output, ProcessorOutput):
        return list(output.results)
    if isinstance(output, (list, tuple)):
        return list(output)
    return [output]


def execute_preview(processor, inputs, params: dict, logger, *, token=None, on_output=None, on_progress=None) -> RunOutcome:
    """Run ``processor.apply`` once for a preview: same arguments as :func:`execute_run`.

    The difference is what is *not* done. No provenance or footprint is
    attached, no ROI restriction or auto-indexing is applied around the call
    (a preview is handed exactly the input it should compute on, typically one
    plane), and ``params`` is copied first, so a processor that keeps or edits
    what it is given cannot change the caller's parameters. A failure is a
    ``(input, message)`` failure, as for a run; a cancelled preview is reported
    as cancelled.
    """
    from imswitch.improcess.processors.run import Failure

    token = token if token is not None else CancelToken()
    inputs = list(inputs) if isinstance(inputs, (list, tuple)) else [inputs]
    source = inputs[0] if inputs else None
    previous_progress_callback = getattr(_progress_local, "callback", None)
    _progress_local.callback = on_progress
    setCurrentCancelToken(token)
    try:
        routed = (
            routeThisThreadsOutputTo(_CallbackSink(on_output))
            if on_output is not None
            else contextlib.nullcontext()
        )
        with routed:
            outputs = _preview_outputs(processor.apply(source, dict(params or {})))
    except OperationCancelled:
        return RunOutcome(cancelled=True)
    except Exception as exc:  # noqa: BLE001 - a preview reports, it never raises
        if logger is not None:
            logger.debug(
                "Preview of %s failed", getattr(processor, "id", type(processor).__name__),
                exc_info=True,
            )
        return RunOutcome(failures=[(source, Failure(exc))])
    finally:
        clearCurrentCancelToken()
        _progress_local.callback = previous_progress_callback
    if token.isStopRequested():
        return RunOutcome(cancelled=True)
    return RunOutcome(results=outputs)


__all__ = ["RunOutcome", "execute_preview", "execute_run", "report_progress"]
