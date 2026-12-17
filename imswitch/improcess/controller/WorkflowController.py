"""Export the current result as a workflow, or run a workflow file.

Two thin hooks over :mod:`imswitch.improcess.workflows`. Export needs no
disk: the result in memory carries its provenance graph, which is the
workflow. Run happens on a worker thread and publishes each result the
workflow produced through ``sigResultProduced``, the same way every
reconstructor and processor does, so they land in the reconstruction list.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from qtpy import QtCore, QtWidgets

from imswitch.imcommon.model import (
    CancelToken, OperationCancelled, clearCurrentCancelToken, initLogger, interruptThread,
    setCurrentCancelToken,
)
from imswitch.improcess.controller.thread_release import afterThreadEnded
from imswitch.improcess.workflows.steps import Process


#: Seconds after a cancel request before a running processor step is interrupted,
#: and between repeated interruptions of one that catches it.
_ESCALATE_AFTER_S = 1.5
_REINJECT_AFTER_S = 1.0
_CANCEL_CLEANUP_BUDGET_S = 5.0


class _RunWorker(QtCore.QObject):
    """Runs a workflow once, or once per bindings dict, off the GUI thread.

    Each run reports on its own (``sigFinished`` / ``sigFailed`` per run), so
    a batch over selected results publishes each result as it is made and a
    failing row does not hide the rows that succeeded; ``sigDone`` fires once
    at the end with the counts.
    """

    sigFinished = QtCore.Signal(object)     # RunReport
    sigFailed = QtCore.Signal(str, object)  # message, RunReport or None
    sigDone = QtCore.Signal(int, int)       # runs finished, runs failed
    sigProgress = QtCore.Signal(int, int, str)  # step index, step count, step id ('done' at the end)

    def __init__(self, workflow, registry, out_dir, parent=None, *, overwrite: bool = False,
                 bindings_list=None, source_root=None):
        super().__init__(parent)
        self._workflow = workflow
        self._registry = registry
        self._out_dir = out_dir
        self._overwrite = bool(overwrite)
        self._bindings_list = list(bindings_list) if bindings_list is not None else [None]
        #: Folder relative source paths resolve against (the workflow file's);
        #: an attribute rather than a required argument so a subclass that
        #: pins the constructor keeps working.
        self.source_root = source_root
        #: Control values for every run (schema 2), from the run dialog; an
        #: attribute for the same reason.
        self.controls = None
        self._cancelled = False
        self._token = CancelToken(cleanupBudgetS=_CANCEL_CLEANUP_BUDGET_S)
        self._ident = None
        self._interruptible = False

    def cancel(self) -> None:
        """Ask the run to stop: at the next step boundary, and inside a processor
        step that calls ``checkpoint()`` (thread-safe: a flag and a token)."""
        self._cancelled = True
        self._token.requestStop()

    def interrupt(self) -> bool:
        """Inject ``OperationCancelled`` into the run, while a *processor* step runs.

        Only then: a processor is code that may never check, and what it makes is
        discarded anyway. A save, a reconstruction or a source being opened is left
        to finish, so no file is left half published and no plugin is torn down
        mid-read; the run stops after it.
        """
        ident = self._ident
        if ident is None or not self._interruptible:
            return False
        return interruptThread(ident)

    def _progress(self, index, total, step_id) -> None:
        try:
            self._interruptible = isinstance(self._workflow.step(str(step_id)), Process)
        except KeyError:
            self._interruptible = False      # "done", between steps
        self.sigProgress.emit(int(index), int(total), str(step_id))

    def _should_stop(self) -> bool:
        if self._cancelled:
            return True
        thread = QtCore.QThread.currentThread()
        return bool(thread is not None and thread.isInterruptionRequested())

    @QtCore.Slot()
    def run(self) -> None:
        self._ident = threading.get_ident()
        setCurrentCancelToken(self._token)
        try:
            self._runAll()
        except OperationCancelled:
            # An interruption that landed after the last run ended; Qt aborts on
            # an exception escaping a slot, and the batch is over anyway.
            self.sigDone.emit(0, 1)
        finally:
            self._interruptible = False
            clearCurrentCancelToken()

    def _failure(self, exc, bindings) -> str:
        """The failure message; in a batch it names the input that failed."""
        label = self._inputLabel(bindings)
        return f"{label}: {exc}" if label else str(exc)

    def _inputLabel(self, bindings) -> str:
        """The file(s) a run of a batch was bound to ('' for a single run or
        for results handed in from the list, which have names of their own)."""
        if len(self._bindings_list) < 2 or not bindings:
            return ""
        names = [os.path.basename(str(getattr(spec, "path", "") or "").replace("\\", "/"))
                 for spec in bindings.values()]
        return ", ".join(name for name in names if name)

    def _runAll(self) -> None:
        from imswitch.improcess.workflows.runner import RunError, run

        finished = failed = 0
        for index, bindings in enumerate(self._bindings_list):
            if index and self._should_stop():
                # A cancellation *inside* a run is the runner's, reported
                # with its report attached; between rows there is no report,
                # so say so once and stop the batch.
                failed += 1
                self.sigFailed.emit("cancelled", None)
                break
            try:
                report = run(
                    self._workflow, registry=self._registry, out_dir=self._out_dir,
                    bindings=bindings, overwrite=self._overwrite, cancel=self._should_stop,
                    source_root=self.source_root, progress=self._progress, controls=self.controls,
                )
            except RunError as exc:
                failed += 1
                self.sigFailed.emit(self._failure(exc, bindings), getattr(exc, "report", None))
                continue
            except Exception as exc:  # noqa: BLE001
                failed += 1
                self.sigFailed.emit(self._failure(exc, bindings), None)
                continue
            finished += 1
            report.input_label = self._inputLabel(bindings)
            self.sigFinished.emit(report)
        self.sigDone.emit(finished, failed)


class _InteractiveWorker(_RunWorker):
    """One interactive run from the workflow editor, off the GUI thread.

    The editor's :class:`RunSession` planned it; this runs it and reports each
    step as it finishes, with its previews made here, never on the GUI
    thread. Nothing is published: the editor keeps the results.
    """

    sigStep = QtCore.Signal(str, object, float, bool, object)   # step id, {port: result}, seconds, cached, previews
    sigEnded = QtCore.Signal(object, object)                    # report or None, error message or None

    def __init__(self, plan, registry, parent=None):
        super().__init__(plan.workflow, registry, plan.out_dir, parent, overwrite=plan.overwrite)
        self._plan = plan
        self.source_root = plan.source_root

    def _runAll(self) -> None:
        from imswitch.improcess.model.workfloweditor.session import execute

        report, error = execute(self._plan, self._registry, on_step=self.sigStep.emit, progress=self._progress,
                                cancel=self._should_stop, interrupts=self._allow_interrupts)
        self.sigEnded.emit(report, error)
        self.sigDone.emit(0 if error else 1, 1 if error else 0)

    def _allow_interrupts(self, allowed: bool) -> None:
        # A finished step's previews and report are not a processor to interrupt.
        self._interruptible = bool(allowed) and self._interruptible


#: Workflow threads that did not stop within the shutdown wait; referenced
#: here so they are not destroyed while running, released when they finish.
_ORPHANED_RUNS: list = []


class WorkflowController(QtCore.QObject):
    def __init__(self, commChannel, mainView, reconstructionController, *,
                 processing_config=None, registry_factory=None, parent=None):
        super().__init__(parent)
        self._logger = initLogger(self)
        self._commChannel = commChannel
        self._mainView = mainView
        self._reconstructionController = reconstructionController
        self._config = dict(processing_config or {})
        # Tests inject a factory that leaves the user's drop-in folder alone;
        # loading it caches the drop-ins process-wide, which is right for
        # the application and wrong for a test process.
        self._registry_factory = registry_factory
        self._thread = None
        self._worker = None
        self._cancelRequestedAt = None
        self._lastInterruptAt = None
        self._cancelTimer = None
        # Source handles behind published results: one entry per run,
        # ``(result uids it published, handles)``. Released when every one of
        # those results has left the reconstruction list, or at shutdown.
        self._retained: list[tuple[frozenset, list]] = []
        # Callables returning result uids some other owner still reads from
        # (napari endpoint sessions hold lazy layers over a result's data);
        # a retained source is released only when none of them holds it.
        self._holders: list = []
        self._shuttingDown = False
        self._batchFailures: list[str] = []
        # The workflow editor window, one at a time, opened on demand.
        self._editor = None
        # The raw dataset ImProcess shows, for the editor's "use the open recording".
        self._currentData = None
        for name, slot in (("sigExportWorkflowRequested", self.exportWorkflow),
                           ("sigReproducibilityRequested", self.showReproducibility),
                           ("sigRunWorkflowRequested", self.runWorkflow),
                           ("sigRunWorkflowOnResultsRequested", self.runWorkflowOnResults),
                           ("sigRunWorkflowOverFilesRequested", self.runWorkflowOverFiles),
                           ("sigOpenWorkflowEditor", self.openEditor),
                           ("sigEditWorkflowOfResultRequested", self.editWorkflowOfResult)):
            signal = getattr(mainView, name, None)
            if signal is not None:
                signal.connect(slot)
        changed = getattr(commChannel, "sigResultsChanged", None)
        if changed is not None:
            changed.connect(self.releaseUnusedSources)
        current = getattr(commChannel, "sigCurrentDataChanged", None)
        if current is not None:
            current.connect(self._onCurrentData)
        closing = getattr(mainView, "sigClosing", None)
        if closing is not None:
            closing.connect(self.shutdown)

    # -- export ---------------------------------------------------------------

    def exportWorkflow(self, path=None):
        """Write the current result's provenance as a workflow file."""
        from imswitch.improcess.model.provenance import graph_of
        from imswitch.improcess.model.save_protocol import ProvenanceDocument
        from imswitch.improcess.workflows.replay import (
            ReplayError,
            workflow_from_provenance_around_interactive_steps,
        )

        result = self._reconstructionController.getActiveResult()
        if result is None:
            self._status("No result selected.")
            return None
        graph = graph_of(result)
        if graph is None:
            self._status(f"'{getattr(result, 'name', 'result')}' carries no provenance to export.")
            return None
        try:
            replay = workflow_from_provenance_around_interactive_steps(
                ProvenanceDocument(graph=graph), registry=self._registry(),
                name=f"workflow-{_slug(getattr(result, 'name', 'result'))}",
            )
        except ReplayError as exc:
            self._status(f"Cannot export a runnable workflow: {exc.reasons[0] if exc.reasons else exc}")
            self._logger.warning("Workflow export refused:\n%s", exc)
            return None
        if path is None:
            path, _filter = QtWidgets.QFileDialog.getSaveFileName(
                self._mainView, "Export workflow", f"{replay.workflow.name}.yaml",
                "Workflow (*.yaml *.yml *.json)",
            )
            if not path:
                return None
        written = replay.workflow.save(Path(path))
        for warning in replay.warnings:
            self._logger.warning("Workflow export: %s", warning)
        steps = f"{len(replay.workflow.steps)} steps"
        if replay.inputs:
            names = ", ".join(sid for sid, _ in replay.inputs)
            steps += f"; {len(replay.inputs)} input{'' if len(replay.inputs) == 1 else 's'} to bind: {names}"
        self._status(f"Wrote workflow {written.name} ({steps}).")
        self._explainInteractiveSteps(replay.interactive, replay.inputs, "Export workflow")
        return written

    def showReproducibility(self):
        """The methods text, software, citations and a rerun check of the current result."""
        import threading

        from imswitch.improcess.model.methods_report import methods_report
        from imswitch.improcess.model.provenance import graph_of, output_node
        from imswitch.improcess.view.ReproducibilityDialog import ReproducibilityDialog
        from imswitch.improcess.workflows.verify import verify_result

        result = self._reconstructionController.getActiveResult()
        if result is None:
            self._status("No result selected.")
            return None
        graph = graph_of(result)
        node = output_node(result)
        node_id = next((key for key, value in ((graph or {}).get("nodes") or {}).items() if value is node), None)
        if graph is None or node_id is None:
            self._status(f"'{getattr(result, 'name', 'result')}' carries no provenance.")
            return None
        report = methods_report(graph, node_id)
        registry = self._registry()

        def check(deliver):
            # Off the GUI thread: a recipe can take minutes. The dialog's
            # signal brings the answer back to the GUI thread.
            def work():
                try:
                    outcome = verify_result(result, registry=registry)
                except Exception as error:  # noqa: BLE001 - the dialog must always get an answer
                    from imswitch.improcess.workflows.verify import VerifyReport

                    outcome = VerifyReport(str(getattr(result, "name", "result")), "unverifiable",
                                           reason=f"the check failed: {error}")
                try:
                    deliver(outcome)
                except RuntimeError:
                    pass        # the dialog was closed (and deleted) while the check ran

            threading.Thread(target=work, name="reproducibility-check", daemon=True).start()

        parent = self._mainView if isinstance(self._mainView, QtWidgets.QWidget) else None
        dialog = ReproducibilityDialog(str(getattr(result, "name", "result")), report, parent, check=check)
        dialog.setAttribute(QtCore.Qt.WA_DeleteOnClose)
        dialog.show()
        return dialog

    def _explainInteractiveSteps(self, warnings, inputs, title: str) -> None:
        """Tell the user what was left out of a workflow and what to bind.

        A workflow made around a Fiji or napari step is not the whole story of
        the result, and a log line or a status message is too easy to miss.
        """
        if not warnings:
            return
        text = "Part of this result was made interactively and cannot be part of a workflow:\n\n"
        text += "\n".join(f"- {line}" for line in warnings)
        if inputs:
            text += "\n\nBind these when you run it:\n" + "\n".join(f"- {sid}: {how}" for sid, how in inputs)
        QtWidgets.QMessageBox.information(
            self._mainView if isinstance(self._mainView, QtWidgets.QWidget) else None, title, text,
        )

    # -- editor -----------------------------------------------------------------

    def openEditor(self, document=None):
        """Open the workflow editor: one window, reused; ``document`` shown when given.

        Not modal: a workflow file changes nothing about the running session,
        so the panels stay usable while one is being written.
        """
        if self._editor is None:
            try:
                from imswitch.improcess.model.workfloweditor.folders import workflows_directory
                from imswitch.improcess.view.workfloweditor import MainWindow

                parent = self._mainView if isinstance(self._mainView, QtWidgets.QWidget) else None
                editor = MainWindow(self._catalog(), start_folder=workflows_directory(), parent=parent)
            except Exception as exc:  # noqa: BLE001 - reported to the operator
                self._logger.error("Failed to open the workflow editor: %s", exc, exc_info=True)
                self._status(f"Could not open the workflow editor: {exc}")
                return None
            editor.sig_run_requested.connect(self.runWorkflowObject)
            editor.sig_run_on_results_requested.connect(self.runWorkflowObjectOnResults)
            editor.sig_cancel_requested.connect(self.requestCancel)
            editor.sig_closed.connect(self._onEditorClosed)
            editor.host = self
            editor.set_running(self._thread is not None)
            self._editor = editor
        if document is not None:
            self._editor.load_document(document)
        self._editor.show()
        self._editor.raise_()
        self._editor.activateWindow()
        return self._editor

    def editWorkflowOfResult(self):
        """Open the steps that made the current result in the editor."""
        from imswitch.improcess.model.workfloweditor.document import document_from_result
        from imswitch.improcess.workflows.replay import ReplayError
        from imswitch.improcess.workflows.steps import WorkflowError

        result = self._reconstructionController.getActiveResult()
        if result is None:
            self._status("No result selected.")
            return None
        name = f"workflow-{_slug(getattr(result, 'name', 'result'))}"
        try:
            document = document_from_result(result, self._catalog(), name=name)
        except (ReplayError, WorkflowError) as exc:
            reasons = getattr(exc, "reasons", None)
            self._status(f"Cannot edit this result's workflow: {reasons[0] if reasons else exc}")
            self._logger.warning("Workflow import refused:\n%s", exc)
            return None
        for note in document.notes:
            self._logger.warning("Workflow import: %s", note)
        self._explainInteractiveSteps(document.interactive, document.inputs, "Edit workflow")
        return self.openEditor(document)

    def _catalog(self):
        if self._editor is not None:
            return self._editor.catalog
        from imswitch.improcess.model.workfloweditor import build_catalog

        return build_catalog(self._registry())

    def _onEditorClosed(self) -> None:
        editor = self._editor
        self._editor = None
        if editor is not None:
            editor.deleteLater()

    # -- the editor's interactive runs ---------------------------------------------

    def runInteractive(self, plan, registry=None) -> bool:
        """Run an editor :class:`RunPlan` on the worker: steps are reported to
        the editor as they finish; nothing is published or retained here."""
        if self._thread is not None:
            self._status("A workflow is already running.")
            return False
        editor = self._editor
        self._batchFailures = []
        self._thread = QtCore.QThread()
        self._worker = _InteractiveWorker(plan, registry if registry is not None else self._registry())
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        if editor is not None:
            self._worker.sigProgress.connect(editor.on_run_progress)
            self._worker.sigStep.connect(editor.on_run_step)
            self._worker.sigEnded.connect(editor.on_run_ended)
        self._worker.sigDone.connect(self._thread.quit)
        self._thread.finished.connect(self._clear)
        self._thread.start()
        if editor is not None:
            editor.set_running(True)
        return True

    def pinResult(self, result, name: str) -> None:
        """Add an editor result to the reconstruction list, as any result is."""
        self._commChannel.sigResultProduced.emit(result, str(name))

    def showPreview(self, result, name: str) -> bool:
        """Show an editor result in the viewer's preview slot (not the list)."""
        if not hasattr(self._commChannel, "sigWorkflowPreview"):
            return False
        self._commChannel.sigWorkflowPreview.emit(result, str(name))
        return True

    def adoptHandles(self, handover) -> None:
        """Keep the sources of the editor's pinned results open while those
        results are loaded; closes them at once if ImSwitch is shutting down."""
        handover = list(handover or [])
        if self._shuttingDown:
            for _uids, handles in handover:
                self._closeHandles(handles)
            return
        for uids, handles in handover:
            if handles:
                self._retained.append((frozenset(uids), list(handles)))
        if handover:
            self.releaseUnusedSources()

    def currentRecording(self):
        """``(path, dataset)`` of the raw dataset ImProcess shows, or ``None``."""
        data = self._currentData
        path = getattr(data, "dataPath", None) if data is not None else None
        if not path:
            return None
        dataset = getattr(data, "datasetName", None)
        return str(path), (str(dataset) if dataset else None)

    def selectedResults(self) -> list:
        return self._selectedResults(None)

    def activeResultName(self):
        """The name of the result selected in the list, when it has a history to replay."""
        from imswitch.improcess.model.provenance import graph_of

        try:
            result = self._reconstructionController.getActiveResult()
        except Exception:  # noqa: BLE001 - a stand-in controller in tests
            return None
        if result is None or graph_of(result) is None:
            return None
        return str(getattr(result, "name", "") or "result")

    def _onCurrentData(self, data) -> None:
        self._currentData = data

    def runWorkflowObject(self, workflow, source_root=None, out_dir=None, overwrite=None):
        """Run an in-memory workflow (the editor's) as ``runWorkflow`` runs a file."""
        return self._runBatch(None, [None], out_dir=out_dir, overwrite=overwrite, workflow=workflow,
                              source_root=source_root)

    def runWorkflowObjectOnResults(self, workflow, results=None, out_dir=None, overwrite=None):
        """Apply an in-memory workflow's processing to every selected result."""
        results = self._selectedResults(results)
        if not results:
            return False
        return self._runOnResults(None, workflow, results, out_dir=out_dir, overwrite=overwrite)

    def requestCancel(self) -> None:
        """Ask the running workflow to stop at its next step, without waiting.

        The GUI-thread form of :meth:`cancelRun`: the worker's completion
        then queues the ordinary clean-up, and the editor learns the run is
        over the way it learns of any other end.
        """
        worker, thread = self._worker, self._thread
        if thread is None:
            return
        if worker is not None:
            worker.cancel()
        thread.requestInterruption()
        self._cancelRequestedAt = time.monotonic()
        self._lastInterruptAt = None
        self._cancelWatchdog().start()
        self._status("Cancelling the workflow at its next step…")

    def _cancelWatchdog(self):
        """The GUI-thread timer that interrupts a processor step that will not stop.

        Created on first use. A step that never calls ``checkpoint()`` is asked
        once (by the flag), then, after ``_ESCALATE_AFTER_S``, interrupted, and
        again every ``_REINJECT_AFTER_S`` if the code caught it.
        """
        watchdog = self._cancelTimer
        if watchdog is None:
            watchdog = QtCore.QTimer(self)
            watchdog.setInterval(100)
            watchdog.timeout.connect(self._onCancelTick)
            self._cancelTimer = watchdog
        return watchdog

    def _onCancelTick(self) -> None:
        worker = self._worker
        if worker is None or self._thread is None or self._cancelRequestedAt is None:
            self._cancelWatchdog().stop()
            return
        now = time.monotonic()
        if now - self._cancelRequestedAt < _ESCALATE_AFTER_S:
            return
        if self._lastInterruptAt is None or now - self._lastInterruptAt >= _REINJECT_AFTER_S:
            self._lastInterruptAt = now
            if worker.interrupt():
                self._logger.warning("The running processor step did not stop when asked; interrupting it.")

    # -- run --------------------------------------------------------------------

    def _registry(self):
        """Every installed plugin, built-in or drop-in.

        Not narrowed by the setup file's ``processing`` block: that block
        chooses what the panels *offer at startup*, and the GUI loads any
        built-in on demand anyway (a runtime-loaded ``resize`` is as much
        part of what was done as a configured one). An exported workflow
        must describe what happened, and a run must find it.
        """
        from imswitch.improcess.workflows.runtime import bootstrap_registry

        if self._registry_factory is not None:
            return self._registry_factory()
        return bootstrap_registry()

    def _askOverwrite(self, out_dir: Path):
        """Whether saves may replace files already in ``out_dir``; None cancels.

        Only asked when the folder holds something: a save into a folder
        that already has a file of the same name is otherwise refused, and
        the refusal arrives after the reconstruction has already run.
        """
        try:
            occupied = any(out_dir.iterdir())
        except OSError:
            occupied = False
        if not occupied:
            return False
        answer = QtWidgets.QMessageBox.question(
            self._mainView, "Output folder is not empty",
            f"{out_dir} already contains files. Overwrite files of the same name?\n\n"
            "No: keep them and let a clashing save fail. Cancel: do not run.",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No | QtWidgets.QMessageBox.Cancel,
            QtWidgets.QMessageBox.No,
        )
        if answer == QtWidgets.QMessageBox.Cancel:
            return None
        return answer == QtWidgets.QMessageBox.Yes

    def _confirmPythonSteps(self, workflow, path) -> bool:
        """Whether a workflow *file* may run, when it carries Python code.

        A Python step runs its code in-process with full access, like a drop-in
        plugin, so a file from someone else can run their code. Asked once per
        run, naming the steps; the editor, which shows every step's code before
        its own Run, hands over a workflow with no ``path`` and is not asked.
        Without a window to ask in (headless, or a test's stand-in view) there
        is nobody to ask, and the run goes ahead.
        """
        if not path or not isinstance(self._mainView, QtWidgets.QWidget):
            return True
        from imswitch.improcess.workflows.steps import Process

        python_steps = [
            step.id for step in workflow.steps
            if isinstance(step, Process) and step.processor == "python"
        ]
        if not python_steps:
            return True
        from imswitch.imcommon.view import guitools

        name = Path(path).name
        listed = ", ".join(python_steps)
        if guitools.askYesNoQuestion(
            self._mainView, "Run Python code?",
            f"{name} contains Python code (in the step{'s' if len(python_steps) > 1 else ''} "
            f"{listed}). It runs on this computer with the same access as ImSwitch itself.\n\n"
            "Only run workflow files you trust. Run it?",
        ):
            return True
        self._status(f"Not run: {name} contains Python code (in {listed}) and was not confirmed.")
        return False

    def _askControlValues(self, workflow, registry, bindings_list):
        """The values a file's controls take in this run (schema 2): ``{}``
        for a file without controls or without a window to ask in (the file's
        values apply), ``None`` when the dialog was cancelled.

        Which controls can take a value is worked out for this run: on
        selected results the reconstruction they replace (and what only fed
        it) is not run, so a control on it is shown disabled, with the reason.
        """
        if not getattr(workflow, "controls", None) or not isinstance(self._mainView, QtWidgets.QWidget):
            return {}
        from imswitch.improcess.view.WorkflowControlsDialog import WorkflowControlsDialog
        from imswitch.improcess.workflows.prepare import describe_controls, prepare_run
        from imswitch.improcess.workflows.runner import is_result_binding
        from imswitch.improcess.workflows.steps import WorkflowError

        first = next((b for b in bindings_list if b), None) or {}
        bound = {sid for sid, value in first.items() if is_result_binding(value)}
        described = describe_controls(workflow, registry, bound=bound)

        def validate(values):
            try:
                prepare_run(workflow, registry=registry, values=values, bound=bound)
            except WorkflowError as exc:
                return str(exc)
            return None

        dialog = WorkflowControlsDialog(workflow.name, described, validate=validate, runs=len(bindings_list),
                                        parent=self._mainView)
        if self._execDialog(dialog) != QtWidgets.QDialog.Accepted:
            return None
        return dialog.values()

    def _execDialog(self, dialog) -> int:
        """Show a modal dialog (a seam for tests, which answer it themselves)."""
        return dialog.exec_()

    def runWorkflow(self, path=None, out_dir=None, overwrite=None):
        """Run a workflow file on a worker thread; results are published."""
        return self._runBatch(path, [None], out_dir=out_dir, overwrite=overwrite)

    def runWorkflowOnResults(self, path=None, results=None, out_dir=None, overwrite=None):
        """Apply a workflow's processing to every selected result.

        The workflow must have exactly one reconstruction step; that step is
        bound to each result in turn (its source is not opened), and every
        step after it runs on the result as it is in the list. Each run's
        outputs chain onto the result's own provenance.
        """
        results = self._selectedResults(results)
        if not results:
            return False
        loaded = self._loadWorkflow(path, title="Run workflow on selected results")
        if loaded is None:
            return False
        path, workflow = loaded
        return self._runOnResults(path, workflow, results, out_dir=out_dir, overwrite=overwrite)

    def _selectedResults(self, results) -> list:
        from imswitch.improcess.model.result import ProcessingResult

        if results is None:
            results = [
                item[1] if isinstance(item, tuple) and len(item) == 2 else item
                for item in (self._commChannel.getSelectedResults() or [])
            ]
        results = [r for r in results if isinstance(r, ProcessingResult)]
        if not results:
            self._status("Select one or more results in the reconstruction list first.")
        return results

    def _runOnResults(self, path, workflow, results, *, out_dir=None, overwrite=None):
        from imswitch.improcess.workflows.steps import WorkflowError, part_from_input, unbound_inputs

        inputs = unbound_inputs(workflow)
        if len(inputs) == 1:
            # Exported around a Fiji or napari step: the selected result is
            # what came back from it, so it fills that input, and only the
            # part that continues from there runs.
            entry = inputs[0]
            try:
                workflow = part_from_input(workflow, entry)
            except WorkflowError:
                # E.g. the Save after the input was deleted in the editor. This
                # runs from a Qt signal: raising here would show the user nothing.
                self._status(
                    f"Cannot run this workflow on results: the input {entry!r} reaches no Save step; "
                    "add a Save after it in the editor."
                )
                return False
        elif len(inputs) > 1:
            self._status(
                f"This workflow has {len(inputs)} inputs to bind ({', '.join(inputs)}); "
                "applying it to results needs exactly one."
            )
            return False
        else:
            entry = self._entryStep(workflow)
        if entry is None:
            return False
        return self._runBatch(
            path, [{entry: result} for result in results], out_dir=out_dir, overwrite=overwrite,
            workflow=workflow,
        )

    def runWorkflowOverFiles(self, path=None, files=None, out_dir=None, overwrite=None):
        """Run a workflow once per chosen recording (its single source bound to each)."""
        from imswitch.improcess.workflows.batch import bindings_for_inputs
        from imswitch.improcess.workflows.steps import WorkflowError

        loaded = self._loadWorkflow(path, title="Run workflow over files")
        if loaded is None:
            return False
        path, workflow = loaded
        if files is None:
            from imswitch.improcess.model.dataset_sources import SOURCE_SPECS, file_dialog_filter

            files = self._askRecordings(file_dialog_filter(SOURCE_SPECS))
            if not files:
                return False
        try:
            bindings_list = bindings_for_inputs(workflow, [str(f) for f in files])
        except WorkflowError as exc:
            self._status(f"Cannot bind the chosen files: {exc}")
            return False
        return self._runBatch(path, bindings_list, out_dir=out_dir, overwrite=overwrite, workflow=workflow)

    def _askRecordings(self, name_filter: str) -> list:
        """Ask for recordings: HDF5/TIFF files, or Zarr stores.

        A Zarr store is a directory, which a file dialog cannot select, so
        the question offers both and the Zarr one is a folder picker that
        takes several stores.
        """
        parent = self._mainView if isinstance(self._mainView, QtWidgets.QWidget) else None
        box = QtWidgets.QMessageBox(parent)
        box.setWindowTitle("Recordings to run the workflow over")
        box.setText("Which kind of recordings?")
        files_button = box.addButton("HDF5 / TIFF files...", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        zarr_button = box.addButton("Zarr folders...", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QtWidgets.QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is files_button:
            files, _filter = QtWidgets.QFileDialog.getOpenFileNames(
                self._mainView, "Recordings to run the workflow over", "", name_filter,
            )
            return list(files)
        if clicked is zarr_button:
            return self._askZarrFolders()
        return []

    def _askZarrFolders(self) -> list:
        dialog = QtWidgets.QFileDialog(self._mainView, "Zarr recordings to run the workflow over")
        dialog.setFileMode(QtWidgets.QFileDialog.FileMode.Directory)
        dialog.setOption(QtWidgets.QFileDialog.Option.ShowDirsOnly, True)
        dialog.setOption(QtWidgets.QFileDialog.Option.DontUseNativeDialog, True)
        for view in dialog.findChildren((QtWidgets.QListView, QtWidgets.QTreeView)):
            view.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        if not dialog.exec():
            return []
        return list(dialog.selectedFiles())

    def _loadWorkflow(self, path, *, title: str):
        from imswitch.improcess.workflows.steps import Workflow, WorkflowError

        if self._thread is not None:
            self._status("A workflow is already running.")
            return None
        if path is None:
            path, _filter = QtWidgets.QFileDialog.getOpenFileName(
                self._mainView, title, "", "Workflow (*.yaml *.yml *.json)",
            )
            if not path:
                return None
        try:
            return path, Workflow.load(path)
        except (WorkflowError, OSError, ValueError) as exc:
            self._status(f"Could not read workflow: {exc}")
            return None

    def _entryStep(self, workflow):
        """The step id an in-memory result stands in for: the one
        reconstruction, or, in a workflow of processors only, its one source."""
        from imswitch.improcess.workflows.steps import Reconstruct, Source

        candidates = [step.id for step in workflow.steps if isinstance(step, Reconstruct)]
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            sources = [step.id for step in workflow.steps if isinstance(step, Source)]
            if len(sources) == 1:
                return sources[0]
            self._status(
                "This workflow has no reconstruction step to replace with a result, and "
                + (f"{len(sources)} sources ({', '.join(sources)})" if sources else "no source")
                + "; applying it to results needs one reconstruction step or exactly one source."
            )
        else:
            self._status(
                f"This workflow has {len(candidates)} reconstruction steps ({', '.join(candidates)}); "
                "applying it to results needs exactly one."
            )
        return None

    def _runBatch(self, path, bindings_list, *, out_dir=None, overwrite=None, workflow=None,
                  source_root=None):
        from imswitch.improcess.workflows.steps import validate

        if workflow is None:
            loaded = self._loadWorkflow(path, title="Run workflow")
            if loaded is None:
                return False
            path, workflow = loaded
        elif self._thread is not None:
            self._status("A workflow is already running.")
            return False
        if source_root is None and path:
            # Relative source paths resolve against the workflow file's folder,
            # as they do on the command line, not against the process's cwd.
            source_root = str(Path(path).resolve().parent)
        registry = self._registry()
        issues = validate(workflow, registry)
        if issues:
            self._status(f"Workflow invalid: {issues[0]}")
            self._logger.warning("Workflow invalid:\n  %s", "\n  ".join(str(i) for i in issues))
            return False
        if not self._confirmPythonSteps(workflow, path):
            return False
        # A file's controls are asked for after the file is accepted; runs
        # from the editor (no path) take no values: there the value is in
        # the steps.
        controls = self._askControlValues(workflow, registry, bindings_list) if path else {}
        if controls is None:
            self._status(f"Not run: {workflow.name} was cancelled.")
            return False
        if out_dir is None:
            out_dir = QtWidgets.QFileDialog.getExistingDirectory(self._mainView, "Output directory for saves")
            if not out_dir:
                return False
        if overwrite is None:
            overwrite = self._askOverwrite(Path(out_dir))
            if overwrite is None:
                return False

        self._batchFailures = []
        self._thread = QtCore.QThread()
        self._worker = _RunWorker(
            workflow, registry, Path(out_dir), overwrite=overwrite, bindings_list=bindings_list,
        )
        self._worker.source_root = source_root
        self._worker.controls = dict(controls) or None
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.sigProgress.connect(self._onProgress)
        self._worker.sigFinished.connect(self._onFinished)
        self._worker.sigFailed.connect(self._onFailed)
        self._worker.sigDone.connect(self._onBatchDone)
        self._worker.sigDone.connect(self._thread.quit)
        self._thread.finished.connect(self._clear)
        count = len(bindings_list)
        given = ""
        if controls:
            from imswitch.improcess.workflows.prepare import format_value

            given = " with " + ", ".join(f"{name} = {format_value(value)}" for name, value in controls.items())
        self._status(f"Running workflow {workflow.name}{given}" + (f" ({count} runs)…" if count > 1 else "…"))
        self._thread.start()
        if self._editor is not None:
            self._editor.set_running(True)
        return True

    @QtCore.Slot(int, int, str)
    def _onProgress(self, index: int, total: int, step_id: str) -> None:
        if self._editor is not None:
            self._editor.set_progress(index, total, step_id)

    @QtCore.Slot(int, int)
    def _onBatchDone(self, finished: int, failed: int) -> None:
        if self._shuttingDown or finished + failed <= 1:
            return
        # The status bar shows only the last message; a batch's failures
        # would otherwise be visible only in the log.
        summary = f"Workflow batch done: {finished} run(s) succeeded, {failed} failed."
        if self._batchFailures:
            shown = self._batchFailures[:3]
            more = len(self._batchFailures) - len(shown)
            summary += " Failed: " + " | ".join(shown) + (f" | +{more} more (see log)" if more > 0 else "")
        self._status(summary)

    @QtCore.Slot(object)
    def _onFinished(self, report) -> None:
        if self._discardIfShuttingDown(report):
            return
        published = self._publish(report)
        files = [str(f) for receipt in report.receipts for f in receipt.files]
        bypassed = list(getattr(report, "bypassed", []) or [])
        self._status(
            f"Workflow {report.workflow} done: {published} result(s) added"
            + (f", wrote {len(files)} file(s)" if files else "")
            + (f"; bypassed: {', '.join(bypassed)}" if bypassed else "")
        )
        self._retain(report)

    @QtCore.Slot(str, object)
    def _onFailed(self, message: str, report) -> None:
        if self._discardIfShuttingDown(report):
            return
        published = self._publish(report) if report is not None else 0
        self._batchFailures.append(str(message))
        self._logger.error("Workflow failed: %s", message)
        self._status(f"Workflow failed: {message}" + (f" ({published} partial result(s) added)" if published else ""))
        if report is not None:
            self._retain(report)

    def _discardIfShuttingDown(self, report) -> bool:
        """A completion that lands after shutdown began is not published.

        The worker's signal is queued; it can be delivered after
        :meth:`shutdown` returned, when publishing would put a result into a
        list that is going away and retain a source nobody will release.
        The report is closed instead.
        """
        if not self._shuttingDown:
            return False
        if report is not None:
            try:
                report.close()
            except Exception:
                self._logger.debug("Could not close a late workflow report", exc_info=True)
        return True

    def _retain(self, report) -> None:
        """Keep the sources the published results may still read from.

        A view-only result is a lazy view over the file it came from; closing
        the report would close that handle under a result that is now in the
        reconstruction list. The handles are transferred to this controller
        and released once none of the results this run published is loaded
        any more (:meth:`releaseUnusedSources`), or at shutdown.
        """
        from imswitch.improcess.model.result import ProcessingResult

        uids = frozenset(
            str(getattr(result, "result_uid", "") or id(result))
            for result in report.results.values() if isinstance(result, ProcessingResult)
        )
        handles = report.detach_sources()
        if handles:
            self._retained.append((uids, handles))

    def releaseUnusedSources(self) -> int:
        """Close the handles of runs whose published results are all gone.

        Connected to the comm channel's ``sigResultsChanged``; returns how
        many runs' handles were released.
        """
        held = self._heldResultUids()
        if held is None:
            return 0
        keep, released = [], 0
        for uids, handles in self._retained:
            if uids & held:
                keep.append((uids, handles))
                continue
            self._closeHandles(handles)
            released += 1
        self._retained = keep
        return released

    def addHolder(self, holder, changed=None) -> None:
        """Register a zero-argument callable returning result uids still in use.

        The napari endpoint controller registers its sessions' result uids,
        so a source is not closed under a layer that still reads from it.
        ``changed`` is a signal (or anything with ``connect``) the holder
        emits when what it holds changes; a release check runs on it, so a
        source whose last reader was an endpoint session is closed when
        that session closes, not at the next unrelated list event.
        """
        self._holders.append(holder)
        connect = getattr(changed, "connect", None)
        if callable(connect):
            connect(self.releaseUnusedSources)

    def shutdown(self, wait_ms: int = 5000) -> bool:
        """Stop a running workflow and release the retained source handles.

        Cancellation is requested (the runner checks between steps), the
        thread is joined for at most ``wait_ms``, and only then are handles
        closed: closing them under a running step would fail that step in
        the middle of a read. Handles a registered holder still leases (an
        export that outlived the endpoint controller's own wait) stay open.
        Returns False when the run did not stop in time; the thread and
        worker are then parked so they are not destroyed while running, and
        every handle stays open.
        """
        self._shuttingDown = True
        stopped = self.cancelRun(wait_ms)
        if stopped and self._editor is not None:
            try:
                self._editor.release_session()
            except RuntimeError:  # the window is already gone
                pass
        if not stopped:
            self._logger.warning("A workflow is still running after %d ms; its sources stay open", wait_ms)
            return False
        # Two kinds of lease, with different shutdown meaning. Results loaded
        # in the reconstruction list are going away with the window: they
        # do not keep a handle open. External holders (an export thread
        # that outlived its controller's wait) may still be reading; and a
        # holder that cannot answer is *unknown*, which must count as held
        # -- closing a handle under an unknown reader is the one unsafe move.
        held = self._externalHeldUids()
        keep = []
        for uids, handles in self._retained:
            if held is None or uids & held:
                keep.append((uids, handles))
                self._logger.warning(
                    "Sources of a workflow run stay open at shutdown: %s",
                    "a holder could not be asked" if held is None else f"{sorted(uids & held)} still read",
                )
                continue
            self._closeHandles(handles)
        self._retained = keep
        return True

    def cancelRun(self, wait_ms: int = 5000) -> bool:
        """Ask a running workflow to stop and wait for its thread; True when idle.

        ``thread.quit()`` is called here directly: the worker's completion
        signal would queue it onto this (GUI) thread, which is blocked in
        ``wait()``, so relying on it would deadlock until the timeout.
        """
        thread, worker = self._thread, self._worker
        if thread is None:
            return True
        if worker is not None:
            worker.cancel()
        try:
            thread.requestInterruption()
            thread.quit()
            # A worker that can interrupt a processor step is waited for in slices,
            # so that one that will not stop can be interrupted meanwhile (the GUI
            # timer cannot fire while this blocks); a run that stops at once is
            # waited for no longer than before. Any other worker gets the one
            # bounded wait it always did.
            deadline = time.monotonic() + int(wait_ms) / 1000
            interrupt = getattr(worker, "interrupt", None)
            remainingMs = int(wait_ms)
            if callable(interrupt):
                escalateAt = time.monotonic() + min(_ESCALATE_AFTER_S, int(wait_ms) / 2000)
                lastInterrupt = None
                while thread.isRunning() and time.monotonic() < deadline:
                    now = time.monotonic()
                    if now >= escalateAt and (lastInterrupt is None or now - lastInterrupt >= _REINJECT_AFTER_S):
                        lastInterrupt = now
                        interrupt()
                    thread.wait(50)
                remainingMs = max(0, int((deadline - time.monotonic()) * 1000))
            if thread.isRunning() and not thread.wait(remainingMs):
                # Keep both alive beyond this controller: destroying a
                # running QThread takes the process down with it. Once is
                # enough, however often shutdown is asked.
                if (thread, worker) not in _ORPHANED_RUNS:
                    _ORPHANED_RUNS.append((thread, worker))
                return False
        except Exception:
            self._logger.debug("Could not join the workflow thread", exc_info=True)
            return False
        return True

    def _heldResultUids(self):
        """Uids of every result still in use, or ``None`` when that is unknown.

        Loaded results (with their lineage, since a derived result may read
        through its parent's handle) plus whatever the registered holders
        report. Unknown on either side means "keep everything open".
        """
        loaded = self._loadedUids()
        external = self._externalHeldUids()
        if loaded is None or external is None:
            return None
        return loaded | external

    def _loadedUids(self):
        """Uids (with lineage) of the results in the reconstruction list, or ``None``."""
        getter = getattr(self._commChannel, "getAllResults", None)
        if not callable(getter):
            return None
        try:
            items = getter()
        except Exception:
            return None
        uids = set()
        for item in items or []:
            result = item[1] if isinstance(item, tuple) and len(item) == 2 else item
            if result is not None:
                uids.add(str(getattr(result, "result_uid", "") or id(result)))
                uids.update(str(u) for u in (getattr(result, "lineage", ()) or ()))
        return uids

    def _externalHeldUids(self):
        """Uids the registered holders still read, or ``None`` when one cannot say."""
        uids = set()
        for holder in self._holders:
            try:
                uids.update(str(u) for u in (holder() or ()))
            except Exception:
                self._logger.debug("A result holder failed; keeping sources open", exc_info=True)
                return None
        return uids

    def _closeHandles(self, handles) -> None:
        from imswitch.improcess.workflows.sources import close_source

        for handle in handles:
            try:
                close_source(handle)
            except Exception:
                self._logger.debug("Could not close a retained source", exc_info=True)

    def _publish(self, report) -> int:
        from imswitch.improcess.model.result import ProcessingResult

        count = 0
        bound = set(getattr(report, "bound", ()) or ())
        for key, result in report.results.items():
            if key in bound:
                continue          # handed in from the list; it is already there
            if isinstance(result, ProcessingResult):
                # In a batch over files every run makes "wf:step.out"; the input
                # tells the results of the runs apart in the list.
                label = getattr(report, "input_label", "")
                name = f"{report.workflow}:{key}" + (f" ({label})" if label else "")
                self._commChannel.sigResultProduced.emit(result, name)
                count += 1
        return count

    def _clear(self) -> None:
        if self._cancelTimer is not None:
            self._cancelTimer.stop()
        self._cancelRequestedAt = self._lastInterruptAt = None
        thread, worker = self._thread, self._worker
        entry = (thread, worker)
        if entry in _ORPHANED_RUNS:
            _ORPHANED_RUNS.remove(entry)

        def release():
            if worker is not None:
                worker.deleteLater()
            if thread is not None:
                thread.deleteLater()

        # ``finished`` is emitted at the start of the thread's finish phase;
        # the last references go only once that phase has ended.
        if thread is not None:
            afterThreadEnded(thread, release)
        else:
            release()
        self._thread = None
        self._worker = None
        if self._editor is not None:
            self._editor.set_running(False)

    def _status(self, message: str) -> None:
        show = getattr(self._mainView, "showStatusMessage", None)
        if callable(show):
            show(message)
        if self._editor is not None:
            try:
                self._editor.show_status(message)
            except RuntimeError:  # the window is being destroyed
                pass
        self._logger.info(message)


def _slug(text: str) -> str:
    import re

    return re.sub(r"[^A-Za-z0-9_\-]+", "-", str(text)).strip("-") or "result"


__all__ = ["WorkflowController"]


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
