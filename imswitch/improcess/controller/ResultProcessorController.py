"""Controller for generic result-based processor panels."""

from .basecontrollers import ImProcessWidgetController
from .preview_runner import PreviewRunner
from .processor_runner import ProcessorRunner
from imswitch.improcess.processors.execution import RunOutcome, execute_preview
from imswitch.improcess.processors.run import (
    restriction_for,
    run_batch,
    run_multi,
    run_processor,
    run_restricted,
    summarize,
)
from imswitch.improcess.view.bulk_confirm import confirm_bulk_publish

# The run helpers moved to ``processors.run`` so headless callers share them.
# The old private names stay importable from here for one release.
_run_multi = run_multi
_run_batch = run_batch
_run_restricted = run_restricted
_restriction_for = restriction_for
_summary = summarize


def call_param_hook(panel, name: str, *args, logger=None) -> None:
    """Call ``name`` on a panel's parameter widget if it declares it.

    The hooks are opt-in, like ``setResult``: ``before_run()`` when a run starts,
    ``output_appended(text)`` for what it prints as it prints it (asking for it
    also asks for the output to be streamed), ``after_run(results, failures)``
    when it ends. A widget that raises here must not stop the run or the
    results being published.
    """
    hook = getattr(getattr(panel, "paramWidget", None), name, None)
    if not callable(hook):
        return
    try:
        hook(*args)
    except Exception:
        if logger is not None:
            logger.exception(
                "The parameter widget of %s failed in %s",
                getattr(getattr(panel, "processor", None), "id", "a processor"),
                name,
            )


def notify_param_widget(panel, results, failures, logger) -> None:
    """Tell a panel's parameter widget how the run went, if it asks to know."""
    call_param_hook(panel, "after_run", results, failures, logger=logger)


def no_results_status(panel) -> str:
    """The status line for a run that ended well and made nothing.

    Usually a surprise worth saying; a widget whose run can legitimately make
    nothing (COMET's pair estimate) says what happened instead, through
    ``no_results_status()``.
    """
    hook = getattr(getattr(panel, "paramWidget", None), "no_results_status", None)
    if callable(hook):
        try:
            text = hook()
        except Exception:
            text = None
        if text:
            return str(text)
    return "The processor produced no results."


def replaces_input(panel, inputs, results, logger=None) -> bool:
    """Whether this run's one result takes its one input's place in the list.

    Opt-in through the parameter widget's ``replaces_input()`` (the SMLM
    filter's *Copy* box, off). Only a run of exactly one input to exactly one
    result can say which entry it supersedes; anything else is published as
    new results, as always.
    """
    hook = getattr(getattr(panel, "paramWidget", None), "replaces_input", None)
    if not callable(hook):
        return False
    try:
        wanted = bool(hook())
    except Exception:
        if logger is not None:
            logger.exception(
                "The parameter widget of %s failed in replaces_input",
                getattr(getattr(panel, "processor", None), "id", "a processor"),
            )
        return False
    return wanted and len(inputs) == 1 and len(results) == 1 and results[0] is not inputs[0]


def finish_run(panel, commChannel, processor, inputs, results, failures, logger) -> None:
    """Report a finished run to the panel and publish what it made.

    Shared by the asynchronous path (called when the worker reports) and the
    inline one, so both publish the same way.
    """
    # Decided before the widget hears how the run went: the SMLM filter's
    # after_run turns its Copy box off for the *next* run, and reading the
    # box after that made the first filter replace the original instead of
    # copying it.
    replace = replaces_input(panel, inputs, results, logger)
    notify_param_widget(panel, results, failures, logger)

    if not results:
        panel.setStatusText(failures[0][1] if failures else no_results_status(panel))
        return

    # Safety valve: any processor (built-in or drop-in plugin) producing a
    # flood of results/layers must be confirmed before it hits napari.
    if not confirm_bulk_publish(panel, results):
        panel.setStatusText(f"Cancelled: would have created {len(results)} results.")
        return

    last_result = None
    for index, result in enumerate(results):
        display_name = (
            getattr(result, "name", "")
            or f"{getattr(inputs[0], 'name', 'result')}_{processor.id}_{index}"
        )
        if replace:
            commChannel.sigResultReplaced.emit(inputs[0], result, display_name)
        else:
            commChannel.sigResultProduced.emit(result, display_name)
        last_result = result

    if last_result is not None:
        commChannel.sigCurrentResultChanged.emit(last_result)
        panel.setCurrentResult(last_result)
    panel.setStatusText(summarize(results, failures))


class ResultProcessorController(ImProcessWidgetController):
    """Apply a registered Processor to the widget-selected result input(s).

    The run happens on a thread of its own (:class:`ProcessorRunner`), so the
    window stays alive, **Cancel** works and a processor's output can stream into
    the panel; the results are published here, on the GUI thread, when it ends.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._runner = ProcessorRunner()
        self._runInputs = None
        self._runProcessor = None
        #: Previews (``sigPreviewRequested``) run on a runner of their own, the
        #: newest request first, so a preview never holds up a run and a run
        #: never waits for a preview.
        self._previewRunner = PreviewRunner()
        self._previewRunner.sigFinished.connect(self._previewFinished)
        self._runner.sigOutput.connect(self._runOutput)
        self._runner.sigProgress.connect(self._runProgress)
        self._runner.sigFinished.connect(self._runFinished)
        self._commChannel.sigCurrentResultChanged.connect(self._widget.setCurrentResult)
        self._commChannel.sigResultsChanged.connect(self.resultsChanged)
        self._widget.sigRunRequested.connect(self.runProcessor)
        cancelRequested = getattr(self._widget, "sigCancelRequested", None)
        if cancelRequested is not None:
            cancelRequested.connect(self.cancelRun)
        previewRequested = getattr(self._widget, "sigPreviewRequested", None)
        if previewRequested is not None:
            previewRequested.connect(self.previewProcessor)
            # Tell the panel its previews are computed here, in the background;
            # without a controller a panel computes them inline.
            inBackground = getattr(self._widget, "setPreviewInBackground", None)
            if callable(inBackground):
                inBackground(True)
        previewCancelRequested = getattr(self._widget, "sigPreviewCancelRequested", None)
        if previewCancelRequested is not None:
            previewCancelRequested.connect(self.cancelPreview)
        destroyed = getattr(self._widget, "destroyed", None)
        if destroyed is not None:
            # A closed panel must not leave a preview computing for nobody.
            # A plain method of a runner, not a lambda over the controller.
            destroyed.connect(self._previewRunner.cancel)
        self.resultsChanged()

    def resultsChanged(self) -> None:
        """Push the loaded/selected results at panels that can use them."""
        setter = getattr(self._widget, "setAvailableResults", None)
        if not callable(setter):
            return
        try:
            setter(
                self._commChannel.getAllResults(),
                self._commChannel.getSelectedResults(),
            )
        except Exception:
            self._logger.debug(
                "Could not refresh available results for %s",
                getattr(self._widget, "processor", self._widget),
                exc_info=True,
            )

    def runProcessor(self, inputs, params: dict) -> None:
        processor = self._widget.processor
        inputs = list(inputs) if isinstance(inputs, (list, tuple)) else [inputs]
        if not inputs:
            self._widget.setStatusText("No processor input selected.")
            return

        # Read through __dict__: on a controller whose base __init__ has not run,
        # a plain getattr raises instead of answering None.
        runner = self.__dict__.get("_runner")
        if runner is None:
            # Nothing to run on: a headless caller, or a controller built without
            # its __init__ (tests do). The run is inline, as it always was.
            results, failures = run_processor(processor, inputs, params, self._logger)
            finish_run(self._widget, self._commChannel, processor, inputs, results, failures, self._logger)
            return

        if runner.isRunning():
            self._widget.setStatusText(f"{processor.name} is already running.")
            return
        # A real run makes a preview of the same settings pointless; the panel
        # removes its preview layer itself when it asks for the run.
        previewRunner = self.__dict__.get("_previewRunner")
        if previewRunner is not None:
            previewRunner.cancel()
        stream = callable(getattr(getattr(self._widget, "paramWidget", None), "output_appended", None))
        call_param_hook(self._widget, "before_run", logger=self._logger)
        if not runner.start(processor, inputs, params, self._logger, stream_output=stream):
            self._widget.setStatusText(f"{processor.name} is already running.")
            return
        self._runInputs = inputs
        # Remembered here: a panel whose ``processor`` follows the selection (PSF
        # resolution's fit / re-select) may change it while the run goes.
        self._runProcessor = processor
        setRunning = getattr(self._widget, "setRunning", None)
        if callable(setRunning):
            setRunning(True)
        self._widget.setStatusText(f"Running {processor.name}…")

    def previewProcessor(self, processor, inputs, params: dict) -> None:
        """Compute what ``processor`` would make of ``inputs``, off the GUI thread,
        and hand the outcome to the panel's ``previewFinished(outcome)``.

        Nothing reaches the results list and no provenance is written
        (:func:`execute_preview`). Only the newest request is answered: a
        request made while an earlier one computes supersedes it
        (:class:`PreviewRunner`). A panel whose preview is the slow first half
        of a run (the PSF panel's bead preview) declares
        ``previewUsesRunState = True`` and gets the Run/Cancel state of a run
        while it computes, with Cancel stopping it.
        """
        inputs = list(inputs) if isinstance(inputs, (list, tuple)) else [inputs]
        previewRunner = self.__dict__.get("_previewRunner")
        if previewRunner is None:
            # A controller built without its __init__ (tests do): inline.
            self._widget.previewFinished(execute_preview(processor, inputs, params, self._logger))
            return
        usesRunState = bool(getattr(self._widget, "previewUsesRunState", False))
        if usesRunState:
            runner = self.__dict__.get("_runner")
            if runner is not None and runner.isRunning():
                self._widget.setStatusText(f"{self._widget.processor.name} is already running.")
                return
        previewRunner.request(processor, inputs, params, self._logger)
        if usesRunState:
            setRunning = getattr(self._widget, "setRunning", None)
            if callable(setRunning):
                setRunning(True)
            self._widget.setStatusText(f"Running {processor.name}…")

    def cancelPreview(self) -> None:
        """Drop the outstanding preview; the panel hears nothing more about it."""
        previewRunner = self.__dict__.get("_previewRunner")
        if previewRunner is not None:
            previewRunner.cancel()
        if getattr(self._widget, "previewUsesRunState", False):
            setRunning = getattr(self._widget, "setRunning", None)
            if callable(setRunning) and not self._runner.isRunning():
                setRunning(False)

    def _previewFinished(self, _requestId: int, outcome) -> None:
        if getattr(self._widget, "previewUsesRunState", False):
            setRunning = getattr(self._widget, "setRunning", None)
            if callable(setRunning):
                setRunning(False)
        self._widget.previewFinished(outcome)

    def cancelRun(self) -> None:
        """Stop the running processor; what it had made is discarded.

        A preview shown with the run's state (``previewUsesRunState``) is
        stopped by the same Cancel and reported to the panel as cancelled.
        """
        if self._runner.cancel():
            self._widget.setStatusText("Cancelling…")
            return
        previewRunner = self.__dict__.get("_previewRunner")
        if (
            previewRunner is not None
            and getattr(self._widget, "previewUsesRunState", False)
            and previewRunner.isBusy()
        ):
            previewRunner.cancel()
            setRunning = getattr(self._widget, "setRunning", None)
            if callable(setRunning):
                setRunning(False)
            self._widget.previewFinished(RunOutcome(cancelled=True))

    def shutdown(self, wait_ms: int = 3000) -> bool:
        """Stop a running processor and a preview and wait for their threads
        (application exit)."""
        previewRunner = self.__dict__.get("_previewRunner")
        previewStopped = previewRunner.shutdown(wait_ms) if previewRunner is not None else True
        return self._runner.shutdown(wait_ms) and previewStopped

    def _runOutput(self, text: str) -> None:
        call_param_hook(self._widget, "output_appended", text, logger=self._logger)

    def _runProgress(self, event) -> None:
        """Queued GUI-thread updates; the worker never touches QWidget."""
        setter = getattr(self._widget, "setProgressEvent", None)
        if callable(setter):
            setter(event)
        call_param_hook(self._widget, "on_progress", event, logger=self._logger)

    def _runFinished(self, outcome) -> None:
        inputs, self._runInputs = self._runInputs, None
        processor, self._runProcessor = self._runProcessor, None
        if processor is None:
            processor = self._widget.processor
        setRunning = getattr(self._widget, "setRunning", None)
        if callable(setRunning):
            setRunning(False)
        if outcome.cancelled:
            notify_param_widget(self._widget, [], [(None, "Cancelled.")], self._logger)
            self._widget.setStatusText("Cancelled: nothing was published.")
            return
        finish_run(
            self._widget, self._commChannel, processor, inputs or [],
            outcome.results, outcome.failures, self._logger,
        )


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
