"""Generic panel for applying result-based ImProcess processors.

A processor that opts in (``supports_preview = True`` with ``preserves_grid =
True``) also gets the **Preview** / **Clear** / *Live* row the Segmentation
panel has: Preview runs the processor on the plane the viewer shows, in the
background (the shared ``sigPreviewRequested`` path), and draws the output as
a temporary ``Preview: <processor>`` layer over the image.
"""

import weakref

from qtpy import QtCore, QtWidgets

from imswitch.improcess.analysis.preview_plane import (
    can_preview,
    displayed_plane,
    find_display_layer,
    preview_instance,
    preview_plane_data,
)
from imswitch.improcess.processors.execution import execute_preview
from imswitch.improcess.view.preview_controls import (
    COMPUTING_PREVIEW_TEXT,
    PREVIEW_CLEARED_TEXT,
    VIEW_CHANGED_TEXT,
    PreviewControls,
)
from imswitch.improcess.view.processor_preview import PREVIEW_LAYER_NAME_FORMAT, PreviewLayer
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.view.ResultInputList import ResultInputListWidget
from imswitch.improcess.view.runstate import RunState

#: "Apply to" scopes offered for single-input processors.
SCOPE_CURRENT = "current"
SCOPE_SELECTED = "selected"
SCOPE_ALL = "all"


class ResultProcessorWidget(QtWidgets.QWidget):
    """Run one registered Processor over one or several results.

    Two shapes, chosen from the processor's declared arity:

    * single-input (``max_inputs == 1``) — pick the input component, then an
      "Apply to" scope so the same operation can sweep the selected or all
      loaded results instead of only the current one;
    * multi-input — a checkable, ordered picker over every loaded result,
      because the processor consumes them together (merge, stack, calculator,
      two-image FRC). Incompatible picks disable Run and show the processor's
      own reason rather than failing on click.
    """

    sigRunRequested = QtCore.Signal(object, dict)
    """``(inputs, params)`` — ``inputs`` is the ordered list of results to run
    on. A list is always emitted, even for one result, so the controller has a
    single code path; it still accepts a bare result from custom panels."""

    sigCancelRequested = QtCore.Signal()
    """**Cancel** was pressed while a run was going."""
    sigPreviewRequested = QtCore.Signal(object, object, dict)
    """``(processor, [plane], params)``: compute this preview off the GUI
    thread, then call ``previewFinished(outcome)``; only the newest is answered."""
    sigPreviewCancelRequested = QtCore.Signal()
    """The outstanding preview is no longer wanted."""

    def __init__(self, processor, parent=None, napariViewer=None):
        super().__init__(parent)
        self.processor = processor
        self._viewer = None
        self._dimsConnected = False
        #: The preview asked for and not answered yet, and the one on screen.
        self._pendingPreview = None
        self._shownPreview = None
        #: A controller computes previews in the background; otherwise inline.
        self._previewInBackground = False
        #: True while the panel adds or removes its own preview layer, so that
        #: is not taken for "the view changed".
        self._changingOwnLayers = False
        self._currentResult = None
        self._allResults = []
        self._selectedResults = []
        # Building the per-display-layer wrapper results in
        # processor_input_choices() is non-trivial, so cache the filtered
        # choices per result object (weak-keyed to avoid retaining results).
        self._choicesCache = weakref.WeakKeyDictionary()

        self.statusLabel = QtWidgets.QLabel("No result selected.")
        self.statusLabel.setWordWrap(True)
        self.runButton = QtWidgets.QPushButton(
            getattr(processor, "run_label", None) or f"Run {processor.name}",
            icon=instrumentIcon("play"),
        )
        self.runButton.setEnabled(False)

        self.paramWidget = processor.make_param_widget(self)
        # The widget exists now, on the GUI thread: the one safe place to
        # compare it with the plugin's headless declaration. A mismatch is
        # remembered on the class, so results made here record why they
        # cannot be replayed.
        from imswitch.imcommon.model import initLogger
        from imswitch.improcess.model.plugin_contract import warn_contract_problems

        warn_contract_problems(initLogger(self, tryInheritParent=False), processor, self.paramWidget)

        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(4, 4, 4, 4)

        if self.isMultiInput():
            self.inputCombo = None
            self.scopeCombo = None
            self.inputWidget = ResultInputListWidget(
                [], self, accepts=self.processor.accepts
            )
            self.inputWidget.sigInputsChanged.connect(self._refreshMultiInput)
            layout.addWidget(QtWidgets.QLabel("Inputs (checked, in run order):"))
            layout.addWidget(self.inputWidget)
        else:
            self.inputWidget = None
            self.inputCombo = QtWidgets.QComboBox()
            self.inputCombo.setToolTip(
                "Processor input: whole result or a named result component"
            )
            self.scopeCombo = QtWidgets.QComboBox()
            self.scopeCombo.addItem("Current result", SCOPE_CURRENT)
            self.scopeCombo.addItem("Selected results", SCOPE_SELECTED)
            self.scopeCombo.addItem("All results", SCOPE_ALL)
            self.scopeCombo.setToolTip(
                "Run once on the current result, or once per selected/loaded "
                "result"
            )
            self.scopeCombo.currentIndexChanged.connect(self._scopeChanged)
            form = QtWidgets.QFormLayout()
            form.addRow("Input", self.inputCombo)
            form.addRow("Apply to", self.scopeCombo)
            layout.addLayout(form)

        layout.addWidget(self.paramWidget)

        # ROI restriction (P-R). Offered only to processors that declared they
        # accept one, so a processor that ignores ROIs can never be handed a
        # cropped input by a UI that guessed.
        self.roiCombo = None
        self.roiModeCombo = None
        if getattr(processor, "accepts_roi", False):
            self.roiCombo = QtWidgets.QComboBox()
            self.roiCombo.setToolTip(
                "Run over a region instead of the whole image. The ROIs come "
                "from the ROI manager's active set."
            )
            self.roiModeCombo = QtWidgets.QComboBox()
            for mode in getattr(processor, "roi_modes", ("crop", "mask")):
                self.roiModeCombo.addItem(
                    {
                        "crop": "Crop to the region",
                        "mask": "Mask outside the region",
                    }.get(mode, mode),
                    mode,
                )
            self.roiModeCombo.setToolTip(
                "Crop puts the region on its own smaller grid; Mask keeps the "
                "whole frame so the output stays pixel-aligned with the input."
            )
            roiForm = QtWidgets.QFormLayout()
            roiForm.addRow("Region", self.roiCombo)
            roiForm.addRow("", self.roiModeCombo)
            layout.addLayout(roiForm)
            self._refreshROIChoices()

        # Preview (P-V): offered only to processors that opted in and keep the
        # pixel grid, so the output of one plane can be drawn over that plane.
        self.previewControls = None
        self.previewButton = self.previewClearButton = self.liveCheck = None
        if can_preview(processor)[0]:
            self.previewControls = PreviewControls(
                self,
                preview_tooltip=(
                    f"Run {processor.name} on the plane on screen with these settings and "
                    "show the output over the image. Nothing is added to the results. "
                    "Nothing recomputes until this is pressed again, unless Live is on."
                ),
            )
            self.previewButton = self.previewControls.previewButton
            self.previewClearButton = self.previewControls.clearButton
            self.liveCheck = self.previewControls.liveCheck
            self.previewControls.sigPreview.connect(self.preview)
            self.previewControls.sigClear.connect(self.clearPreview)
            layout.addLayout(self.previewControls.row())
            self._connectParameterChanges()

        layout.addWidget(self.statusLabel)
        self.progressBar = QtWidgets.QProgressBar(self)
        self.progressBar.setRange(0, 0)
        self.progressBar.hide()
        self.progressLabel = QtWidgets.QLabel(self)
        self.progressLabel.setWordWrap(True)
        self.progressLabel.hide()
        layout.addWidget(self.progressBar)
        layout.addWidget(self.progressLabel)
        layout.addWidget(self.runButton)
        self._runState = RunState(self.runButton, layout, self.sigCancelRequested.emit)
        self.cancelButton = self._runState.cancelButton
        if getattr(processor, "cooperative_cancel_only", False):
            self.cancelButton.setToolTip(
                "Stop after the current inference operation finishes. "
                "Nothing from a cancelled run is published."
            )
        layout.addStretch()
        self.setLayout(layout)

        self.runButton.clicked.connect(self._run)

        # A parameter widget whose readiness, or whose idea of what Run does,
        # can change on its own (an optional package found on "Check again";
        # a count made that turns "Estimate" into "Run") asks for Run to be
        # re-decided. Opt-in, like its other hooks.
        self.runButton.setText(self._runLabel())
        runStateChanged = getattr(self.paramWidget, "sigRunStateChanged", None)
        if callable(getattr(runStateChanged, "connect", None)):
            runStateChanged.connect(self.refreshRunState)
        # A parameter widget with a button of its own for one stage of the
        # run (COMET's "Detect" fiducials) asks for that run through the
        # panel, so it goes the way every run goes: off the GUI thread,
        # with Cancel. Opt-in.
        stageRunRequested = getattr(self.paramWidget, "sigStageRunRequested", None)
        if callable(getattr(stageRunRequested, "connect", None)):
            stageRunRequested.connect(self._run)

        if napariViewer is not None:
            self.setNapariViewer(napariViewer)

    def _runLabel(self) -> str:
        """What the Run button says: the widget's word for it, else the processor's."""
        hook = getattr(self.paramWidget, "run_label", None)
        if callable(hook):
            try:
                label = hook()
            except Exception:
                label = None
            if label:
                return str(label)
        return getattr(self.processor, "run_label", None) or f"Run {self.processor.name}"

    # -- arity ------------------------------------------------------------

    def isMultiInput(self) -> bool:
        """True when the processor consumes several results in one run."""
        return getattr(self.processor, "max_inputs", 1) != 1

    # -- inputs -----------------------------------------------------------

    def setCurrentResult(self, result) -> None:
        # A preview describes the previous result's plane, not this one's.
        self._invalidatePreview()
        self._currentResult = result
        self._retargetParamWidget(result)
        if self.isMultiInput():
            self._refreshMultiInput()
            return

        self.inputCombo.blockSignals(True)
        self.inputCombo.clear()

        if result is None or not hasattr(result, "processor_input_choices"):
            self.statusLabel.setText("No compatible result selected.")
            self._setRunEnabled(False)
            self.inputCombo.blockSignals(False)
            return

        choices = self._choicesCache.get(result)
        if choices is None:
            choices = []
            for choice in result.processor_input_choices():
                try:
                    # accepts() = semantic kind + shape gate; a table result
                    # with a 2D data array must not be offered to an image
                    # processor.
                    applies = bool(self.processor.accepts(choice.result))
                except Exception:
                    applies = False
                if applies:
                    choices.append(choice)
            try:
                self._choicesCache[result] = choices
            except TypeError:
                pass  # result not weak-referenceable; skip caching

        for choice in choices:
            self.inputCombo.addItem(choice.label, userData=choice)

        self.inputCombo.blockSignals(False)
        self._refreshSingleInput(bool(choices))

    def setAvailableResults(self, results, selected=None) -> None:
        """Tell the panel which results exist, and which are selected.

        ``results``/``selected`` are ``(displayName, result)`` pairs — the
        shape the reconstruction list publishes through the communication
        channel — or bare results.
        """
        self._allResults = _results_of(results)
        self._selectedResults = _results_of(selected)
        if self.isMultiInput():
            preselected = self._selectedResults or None
            self.inputWidget.setResults(
                self._allResults,
                preselected=preselected,
                accepts=self.processor.accepts,
            )
        else:
            self._refreshSingleInput(self.inputCombo.count() > 0)

    def selectedInputChoice(self):
        if self.inputCombo is None:
            return None
        index = self.inputCombo.currentIndex()
        if index < 0:
            return None
        return self.inputCombo.itemData(index)

    def selectedInputs(self) -> list:
        """The results this panel would run on, in order."""
        if self.isMultiInput():
            return self.inputWidget.checked_results()

        choice = self.selectedInputChoice()
        scope = self.scope()
        if scope == SCOPE_CURRENT:
            return [choice.result] if choice is not None else []

        pool = self._selectedResults if scope == SCOPE_SELECTED else self._allResults
        # A batch runs on whole results: the input-component choice describes
        # the current result and has no meaning for the others.
        inputs = [result for result in pool if _accepts(self.processor, result)]
        if not inputs and choice is not None:
            return [choice.result]
        return inputs

    def scope(self) -> str:
        if self.scopeCombo is None:
            return SCOPE_CURRENT
        return str(self.scopeCombo.currentData() or SCOPE_CURRENT)

    def setParameterValues(self, values: dict) -> bool:
        """Put ``values`` in the parameter widget, if it lets them be set.

        Opt-in, like ``setResult``: a widget that declares ``set_values(dict)``
        takes the keys it is given and leaves the rest (the console uses it to
        hand code to the Python step). Returns whether the widget took them.
        """
        setter = getattr(self.paramWidget, "set_values", None)
        if not callable(setter):
            return False
        setter(dict(values))
        return True

    def parameterValues(self) -> dict:
        getter = getattr(self.paramWidget, "get_values", None)
        values = dict(getter() if callable(getter) else {})
        restriction = self.roiRestriction()
        if restriction is not None:
            from imswitch.improcess.analysis.roi_restriction import ROI_PARAM

            values[ROI_PARAM] = restriction
        return values

    # -- ROI restriction (P-R) --------------------------------------------

    def setROIManagerWidget(self, panel) -> None:
        """The ROI manager whose active set this panel may restrict to.

        Late-bound and optional: both panels are runtime-loaded, in either
        order, and a processor must still run without one.
        """
        previous = getattr(self, "_roiManagerWidget", None)
        self._roiManagerWidget = panel
        self._refreshROIChoices()
        self._refreshParamROIs()
        if panel is previous:
            return      # wired again by a later panel opening; already listening
        # A region drawn after this panel opened is a region the person expects
        # to find here. The manager's state signal is debounced, which is soon
        # enough for a list the person looks at next.
        changed = getattr(panel, "sigStateChanged", None)
        if changed is not None:
            changed.connect(self._roiSetChanged)

    def _roiSetChanged(self) -> None:
        self._refreshROIChoices()
        self._refreshParamROIs()

    def _refreshParamROIs(self) -> None:
        """Re-offer the manager's ROIs to a parameter widget that lists them."""
        setter = getattr(self.paramWidget, "setROIs", None)
        if callable(setter):
            setter(self._visibleROIs())

    def _retargetParamWidget(self, result) -> None:
        """Tell a parameter widget which result it is now editing.

        Most parameter widgets are the same whatever the input, so this is
        opt-in: a widget that needs the result -- one showing a row per axis,
        say -- declares ``setResult`` and gets told. Without it such a widget
        would keep showing the previous result's axes, and a crop typed
        against those would apply to the wrong extent.
        """
        setter = getattr(self.paramWidget, "setResult", None)
        if not callable(setter):
            return
        try:
            setter(result, self._visibleROIs())
        except Exception:
            # A parameter widget that cannot show this result leaves the panel
            # usable; the status line and the run itself still report properly.
            # This is a view with no logger of its own, and raising here would
            # take down every result switch.
            self.statusLabel.setText(
                "Could not show parameters for this result."
            )

    def _visibleROIs(self) -> list:
        panel = getattr(self, "_roiManagerWidget", None)
        if panel is None:
            return []
        try:
            return [roi for roi in panel.rois() if roi.visible]
        except Exception:
            return []

    def _refreshROIChoices(self) -> None:
        if self.roiCombo is None:
            return
        panel = getattr(self, "_roiManagerWidget", None)
        rois = []
        if panel is not None:
            try:
                rois = [roi for roi in panel.rois() if roi.visible]
            except Exception:
                rois = []

        current = self.roiCombo.currentData()
        self.roiCombo.blockSignals(True)
        self.roiCombo.clear()
        self.roiCombo.addItem("Whole image", None)
        if rois:
            self.roiCombo.addItem(f"All {len(rois)} ROIs", "*")
        for roi in rois:
            self.roiCombo.addItem(roi.name, roi.uid)
        index = self.roiCombo.findData(current)
        self.roiCombo.setCurrentIndex(max(0, index))
        self.roiCombo.blockSignals(False)
        self.roiCombo.setEnabled(bool(rois))
        if not rois:
            self.roiCombo.setToolTip(
                "No ROIs available. Draw some in the ROI manager, or leave "
                "this as Whole image."
            )

    def roiRestriction(self):
        """The restriction this panel is configured for, or None."""
        if self.roiCombo is None:
            return None
        choice = self.roiCombo.currentData()
        if choice is None:
            return None
        panel = getattr(self, "_roiManagerWidget", None)
        if panel is None:
            return None
        try:
            rois = [roi for roi in panel.rois() if roi.visible]
            roi_set = panel.active_set()
        except Exception:
            return None
        if choice != "*":
            rois = [roi for roi in rois if roi.uid == choice]
        if not rois:
            return None

        from imswitch.improcess.analysis.roi_restriction import ROIRestriction

        return ROIRestriction(
            rois=tuple(rois),
            mode=str(self.roiModeCombo.currentData() or "crop"),
            set_uid=getattr(roi_set, "uid", ""),
            set_name=getattr(roi_set, "name", ""),
            set_revision=int(getattr(roi_set, "revision", 0) or 0),
        )

    def setStatusText(self, text: str) -> None:
        self.statusLabel.setText(text)

    # -- a run in progress --------------------------------------------------------

    def isRunning(self) -> bool:
        return self._runState.running

    def setRunning(self, running: bool) -> None:
        """Show that a run is going (Run off, Cancel on) or that it ended."""
        self._runState.setRunning(running)
        show_progress = bool(running and getattr(self.processor, "reports_progress", False))
        self.progressBar.setVisible(show_progress)
        self.progressLabel.setVisible(show_progress)
        if show_progress:
            self.progressBar.setRange(0, 0)
            self.progressLabel.setText(
                getattr(self.processor, "progress_start_text", None) or "Preparing inference…"
            )

    def setProgressEvent(self, event) -> None:
        """Display the active worker's structured progress event."""
        if not self._runState.running or not getattr(self.processor, "reports_progress", False):
            return
        stage = str(getattr(event, "stage", "inference"))
        total = getattr(event, "total", None)
        if total is None or total <= 0:
            self.progressBar.setRange(0, 0)
        else:
            # QProgressBar uses signed 32-bit integers; a normalized range
            # handles very large stacks without overflow.
            self.progressBar.setRange(0, 1000)
            self.progressBar.setValue(min(1000, max(0, round(1000 * event.completed / total))))
        text = getattr(event, "text", None)
        if text:
            # The processor's own sentence (COMET: step, kernel width, ETA).
            self.progressLabel.setText(str(text))
        elif stage == "inference":
            parts = []
            for label, field, total_field in (
                ("Frame", "frame_index", "frame_total"),
                ("Tile", "tile_index", "tile_total"),
                ("HDN sample", "sample_index", "sample_total"),
            ):
                index = getattr(event, field, None)
                n = getattr(event, total_field, None)
                if index is not None and n is not None and (n > 1 or label == "Frame"):
                    parts.append(f"{label} {index}/{n}")
            self.progressLabel.setText(" · ".join(parts) if parts else "Inference running…")
        else:
            self.progressLabel.setText({
                "loading": "Loading model…", "preparing": "Preparing input…",
                "finalizing": "Finalizing prediction…", "done": "Inference complete",
            }.get(stage, stage.replace("_", " ").capitalize()))

    def _setRunEnabled(self, allowed: bool) -> None:
        self._runState.setRunEnabled(allowed)

    def refreshRunState(self) -> None:
        """Re-decide whether Run may be pressed, and say why not.

        The inputs and the processor's own gate (``check_inputs``) are asked
        again; the parameter widget calls this through ``sigRunStateChanged``
        when something it knows about has changed.
        """
        self.runButton.setText(self._runLabel())
        if self.isMultiInput():
            self._refreshMultiInput()
        else:
            self._refreshSingleInput(self.inputCombo.count() > 0)

    # -- preview (P-V) ----------------------------------------------------

    def supportsPreview(self) -> bool:
        return self.previewControls is not None

    def setNapariViewer(self, viewer) -> None:
        """The viewer whose plane on screen a preview computes on and is drawn in."""
        self._disconnectViewer()
        self._viewer = viewer
        if viewer is None or not self.supportsPreview():
            return
        try:
            viewer.dims.events.current_step.connect(self._onDimsChanged)
            self._dimsConnected = True
        except Exception:
            self._dimsConnected = False

    def setPreviewInBackground(self, on: bool) -> None:
        """A controller computes this panel's previews off the GUI thread."""
        self._previewInBackground = bool(on)

    def isPreviewPending(self) -> bool:
        return self._pendingPreview is not None

    def previewLayer(self):
        """The preview layer on screen, or None."""
        return self._previewLayer().layer() if self._viewer is not None else None

    def preview(self) -> None:
        """**Preview**: run the processor on the plane on screen, show the output.

        The plane is the one the sliders show now (for multi-channel data, the
        channel on screen), copied on the GUI thread; the run happens off it
        when a controller is attached. Nothing reaches the results list, no
        provenance is written and the panel's processor is not touched (a
        fresh instance runs). The *Region* chooser does not apply: the
        preview covers the whole plane.
        """
        if not self.supportsPreview():
            return
        if self._viewer is None:
            self.setStatusText("Preview needs the image viewer.")
            return
        choice = self.selectedInputChoice()
        source = getattr(choice, "result", None)
        if source is None:
            self.setStatusText("Choose a result input to preview.")
            return
        layer = find_display_layer(self._viewer, source, exclude_names=(self._previewLayerName(),))
        if layer is None:
            self.setStatusText("Show the input in the viewer to preview it.")
            return
        try:
            snapshot = displayed_plane(source, layer, self._viewer.dims.current_step)
        except ValueError as exc:
            self.setStatusText(str(exc))
            return
        ok, reason = _check_inputs(self.processor, [snapshot.result])
        if not ok:
            self.setStatusText(reason or f"{self.processor.name} does not apply to one plane.")
            return
        params = self.parameterValues()
        from imswitch.improcess.analysis.roi_restriction import ROI_PARAM

        params.pop(ROI_PARAM, None)
        job = preview_instance(self.processor)
        self._pendingPreview = (snapshot, layer, job)
        if self._previewInBackground:
            self.setStatusText(COMPUTING_PREVIEW_TEXT)
            self.sigPreviewRequested.emit(job, [snapshot.result], params)
            return
        self.previewFinished(execute_preview(job, [snapshot.result], params, None))

    def previewFinished(self, outcome) -> None:
        """The answer to the newest ``sigPreviewRequested``: draw it on the GUI thread."""
        pending, self._pendingPreview = self._pendingPreview, None
        if pending is None:
            return  # dropped: the view, the result or the settings moved on
        snapshot, layer, job = pending
        if outcome.cancelled:
            self.setStatusText("Preview cancelled.")
            return
        if outcome.failures:
            self.setStatusText(f"Preview failed: {outcome.failures[0][1]}")
            return
        if not outcome.results:
            self.setStatusText("The preview produced nothing.")
            return
        output = outcome.results[0]
        try:
            data = preview_plane_data(output, snapshot)
        except ValueError as exc:
            self.setStatusText(str(exc))
            return
        labels = _is_labels(output, job)
        colormap = None
        try:
            colormap = layer.colormap.name
        except Exception:
            colormap = None
        self._changingOwnLayers = True
        try:
            self._previewLayer().show(
                data,
                labels=labels,
                scale=snapshot.scale,
                translate=snapshot.translate,
                colormap=colormap,
                metadata={"preview_of": getattr(self.processor, "id", ""), **snapshot.metadata},
            )
        finally:
            self._changingOwnLayers = False
        self._shownPreview = snapshot
        where = snapshot.describe()
        of = f" of {where}" if where else ""
        if labels:
            self.setStatusText(f"Preview{of} shown as an overlay. Not saved.")
        else:
            self.setStatusText(f"Preview{of} shown over the image; hide its layer to compare. Not saved.")

    def clearPreview(self) -> None:
        """**Clear**: remove the preview and stop *Live* from bringing it back."""
        if self.previewControls is not None and self.liveCheck.isChecked():
            self.liveCheck.setChecked(False)
        self._removePreview()
        self.setStatusText(PREVIEW_CLEARED_TEXT)

    def closeEvent(self, event) -> None:
        # A closed panel must not leave a preview computing, or drawn, for nobody.
        self._removePreview()
        if self.previewControls is not None:
            self.previewControls.liveTimer.stop()
        super().closeEvent(event)

    def _previewLayerName(self) -> str:
        return PREVIEW_LAYER_NAME_FORMAT.format(name=getattr(self.processor, "name", "processor"))

    def _previewLayer(self) -> PreviewLayer:
        return PreviewLayer(self._viewer, self._previewLayerName())

    def _removePreview(self) -> bool:
        """Drop a pending preview and remove the one on screen; whether there was one."""
        had = self._pendingPreview is not None or self._shownPreview is not None
        if self._pendingPreview is not None:
            self._pendingPreview = None
            if self._previewInBackground:
                self.sigPreviewCancelRequested.emit()
        self._shownPreview = None
        if self._viewer is not None and self.supportsPreview():
            self._changingOwnLayers = True
            try:
                had = self._previewLayer().remove() or had
            finally:
                self._changingOwnLayers = False
        return had

    def _invalidatePreview(self) -> None:
        """The plane or the result changed: a preview of the old one must go."""
        if not self.supportsPreview():
            return
        if self._removePreview():
            self.setStatusText(VIEW_CHANGED_TEXT)
        self._scheduleLivePreview()

    def _onDimsChanged(self, _event=None) -> None:
        if self._changingOwnLayers:
            return
        shown = self._pendingPreview[0] if self._pendingPreview is not None else self._shownPreview
        if shown is not None:
            try:
                step = tuple(int(value) for value in self._viewer.dims.current_step)
            except Exception:
                step = ()
            if step == tuple(shown.step):
                return  # napari re-announced the same plane
            self._invalidatePreview()
            return
        self._scheduleLivePreview()

    def _scheduleLivePreview(self, *_args) -> None:
        if self.previewControls is not None:
            self.previewControls.scheduleLive()

    def _connectParameterChanges(self) -> None:
        """*Live* follows every edit in the parameter widget and the input choice.

        Generic, so a drop-in plugin's widget needs nothing extra: the change
        signal of each spin box, combo box, check box and line edit inside it.
        A widget that knows better declares ``sigParamsChanged``.
        """
        declared = getattr(self.paramWidget, "sigParamsChanged", None)
        if callable(getattr(declared, "connect", None)):
            declared.connect(self._scheduleLivePreview)
        children = self.paramWidget.findChildren(QtWidgets.QWidget) if self.paramWidget is not None else []
        for child in children:
            for signal_name in _change_signals_for(child):
                signal = getattr(child, signal_name, None)
                if callable(getattr(signal, "connect", None)):
                    signal.connect(self._scheduleLivePreview)
        if self.inputCombo is not None:
            self.inputCombo.currentIndexChanged.connect(self._inputChoiceChanged)

    def _inputChoiceChanged(self, _index: int) -> None:
        self._invalidatePreview()

    def _disconnectViewer(self) -> None:
        if self._viewer is not None and self._dimsConnected:
            try:
                self._viewer.dims.events.current_step.disconnect(self._onDimsChanged)
            except Exception:
                pass
        self._dimsConnected = False

    # -- internals --------------------------------------------------------

    def _scopeChanged(self, _index: int) -> None:
        if self.inputCombo is not None:
            self.inputCombo.setEnabled(self.scope() == SCOPE_CURRENT)
        self._refreshSingleInput(self.inputCombo.count() > 0)

    def _refreshSingleInput(self, has_choices: bool) -> None:
        inputs = self.selectedInputs()
        ok, reason = _check_each(self.processor, inputs)
        self._setRunEnabled(ok)
        if not has_choices and not inputs:
            self.statusLabel.setText(
                f"{self.processor.name} does not apply to the current result."
            )
        elif inputs and not ok:
            # The processor's own reason, shown where the user looks for it,
            # rather than a Run button that is simply off.
            self.statusLabel.setText(reason)
        elif self.scope() == SCOPE_CURRENT:
            self.statusLabel.setText("Choose a result input and run the processor.")
        else:
            noun = "result" if len(inputs) == 1 else "results"
            self.statusLabel.setText(f"Will run on {len(inputs)} {noun}.")

    def _refreshMultiInput(self) -> None:
        inputs = self.inputWidget.checked_results()
        ok, reason = _check_inputs(self.processor, inputs)
        self._setRunEnabled(ok)
        if ok:
            self.statusLabel.setText(f"Will run on {len(inputs)} results.")
        else:
            self.statusLabel.setText(reason)

    def _run(self) -> None:
        if self._runState.running:
            return
        inputs = self.selectedInputs()
        if not inputs:
            self.setStatusText("No processor input selected.")
            return
        if self.isMultiInput():
            ok, reason = _check_inputs(self.processor, inputs)
        else:
            ok, reason = _check_each(self.processor, inputs)
        if not ok:
            self.setStatusText(reason)
            return
        # A parameter widget may hold the run back (COMET over its memory
        # budget asks first). Opt-in; a widget that fails to answer does not
        # block the run.
        confirm = getattr(self.paramWidget, "confirm_run", None)
        if callable(confirm):
            try:
                confirmed = bool(confirm())
            except Exception:
                confirmed = True
            if not confirmed:
                return
        # Running for real replaces the preview with the result itself.
        self._removePreview()
        self.sigRunRequested.emit(inputs, self.parameterValues())


def _change_signals_for(widget) -> tuple:
    """The change signal names of ``widget``'s editor kind, or ``()``."""
    if isinstance(widget, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
        names = ("valueChanged",)
    elif isinstance(widget, QtWidgets.QComboBox):
        names = ("currentIndexChanged",)
    elif isinstance(widget, QtWidgets.QAbstractButton) and widget.isCheckable():
        names = ("toggled",)
    elif isinstance(widget, QtWidgets.QLineEdit):
        names = ("textChanged",)
    elif isinstance(widget, QtWidgets.QAbstractSlider):
        names = ("valueChanged",)
    else:
        names = ()
    return names


def _is_labels(output, processor) -> bool:
    """Whether a preview's output is a mask or labels (an overlay), not an image."""
    kind = str(getattr(output, "kind", "") or "")
    if kind:
        return kind == "labels"
    return str(getattr(processor, "output_kind", "") or "") == "labels"


def _results_of(entries) -> list:
    """Normalize ``(name, result)`` pairs or bare results to a result list."""
    results = []
    for entry in entries or []:
        if isinstance(entry, tuple) and len(entry) == 2:
            results.append(entry[1])
        else:
            results.append(entry)
    return [result for result in results if result is not None]


def _accepts(processor, result) -> bool:
    try:
        return bool(processor.accepts(result))
    except Exception:
        return False


def _check_inputs(processor, results) -> tuple[bool, str]:
    checker = getattr(processor, "check_inputs", None)
    if not callable(checker):
        return bool(results), "" if results else "Select at least one result."
    try:
        return checker(results)
    except Exception as exc:  # a processor's own gate must not break the panel
        return False, str(exc)


def _check_each(processor, results) -> tuple[bool, str]:
    """A single-input processor's gate over a batch: one result per run.

    The "Apply to" scopes run such a processor once per result, so the
    inputs are not one run's worth and are checked one at a time; the first
    refusal is the reason shown.
    """
    if not results:
        return False, ""
    for result in results:
        ok, reason = _check_inputs(processor, [result])
        if not ok:
            return False, reason
    return True, ""
