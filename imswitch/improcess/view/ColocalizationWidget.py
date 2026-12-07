"""Interactive colocalization panel for ImProcess.

Producing panel: the Run button runs ColocalizationProcessor on the selected
result via the generic run->publish pipeline (sigRunRequested ->
ResultProcessorController -> sigResultProduced). The published
ColocalizationResult renders in the results table dock (with CSV export) and
its intensity scatter in the graph dock; this panel only holds the inputs
the generic parameter widget cannot offer, most importantly ROI Manager
sourcing.
"""

from __future__ import annotations

from qtpy import QtCore, QtWidgets

import numpy as np

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.view.runstate import RunState
from imswitch.improcess.processors import ColocalizationProcessor
from imswitch.improcess.processors._extraction import resolve_axis

#: The axes "Auto" looks for, in this order (the processor's own list).
AUTO_AXIS_CANDIDATES = ("C", "T", "Z")

#: Style of the small grey explanation lines.
HINT_STYLE = "color:#888; font-size:8pt;"


class ColocalizationWidget(QtWidgets.QWidget):
    """Compute channel colocalization on the selected result."""

    sigRunRequested = QtCore.Signal(object, dict)
    sigCancelRequested = QtCore.Signal()
    """**Cancel** was pressed while a run was going."""

    def __init__(self, napariViewer, roiManagerWidget=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._viewer = napariViewer
        self._roiManagerWidget = roiManagerWidget
        self._currentResult = None
        self.processor = ColocalizationProcessor()

        self.sourceCombo = QtWidgets.QComboBox()
        self.sourceCombo.addItems(["Full image", "ROI Manager"])

        self.axisCombo = QtWidgets.QComboBox()
        self.axisCombo.addItems(["Auto", "C", "T", "Z", "D0", "D1", "D2"])
        self.axisCombo.setToolTip(
            "The axis whose planes are compared. Auto takes C, else T, else Z "
            "(the first with at least two planes)."
        )
        self.sourceCombo.setToolTip(
            "Compare the whole image, or only inside the ROIs of the ROI Manager"
        )
        self.axisHintLabel = QtWidgets.QLabel("")
        self.axisHintLabel.setWordWrap(True)
        self.axisHintLabel.setStyleSheet(HINT_STYLE)

        self.indexASpin = QtWidgets.QSpinBox()
        self.indexASpin.setRange(0, 999999)
        self.indexASpin.setValue(0)
        self.indexASpin.setToolTip("Plane A along the compare axis; 0 is the first plane")

        self.indexBSpin = QtWidgets.QSpinBox()
        self.indexBSpin.setRange(0, 999999)
        self.indexBSpin.setValue(1)
        self.indexBSpin.setToolTip("Plane B along the compare axis; 0 is the first plane")

        self.thresholdASpin = QtWidgets.QDoubleSpinBox()
        self.thresholdASpin.setDecimals(6)
        self.thresholdASpin.setRange(-1e12, 1e12)
        self.thresholdASpin.setValue(0.0)
        self.thresholdASpin.setToolTip(
            "Pixels of plane A at or below this value (in the image's own "
            "intensity units) do not count as signal"
        )

        self.thresholdBSpin = QtWidgets.QDoubleSpinBox()
        self.thresholdBSpin.setDecimals(6)
        self.thresholdBSpin.setRange(-1e12, 1e12)
        self.thresholdBSpin.setValue(0.0)
        self.thresholdBSpin.setToolTip(
            "Pixels of plane B at or below this value (in the image's own "
            "intensity units) do not count as signal"
        )

        self.runButton = QtWidgets.QPushButton("Run colocalization", icon=instrumentIcon('play'))
        self.runButton.setToolTip(
            "Measure the overlap of the two planes and publish the metrics "
            "to the Results table and the Graph panel"
        )
        self.runButton.setEnabled(False)

        self._selectText = (
            "Select a result stack, then run colocalization. "
            "The metrics appear in the results list and table."
        )
        self._readyText = "Ready to run colocalization."
        self._incompatibleText = (
            "Selected result is not compatible with colocalization."
        )
        self.summaryLabel = QtWidgets.QLabel(
            self._selectText
        )
        self.summaryLabel.setWordWrap(True)
        self.summaryLabel.setStyleSheet(HINT_STYLE)

        form = QtWidgets.QFormLayout()
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QtWidgets.QFormLayout.WrapLongRows)
        form.addRow("Source", self.sourceCombo)
        form.addRow("Compare axis", self.axisCombo)
        form.addRow("", self.axisHintLabel)
        form.addRow("Index A", self.indexASpin)
        form.addRow("Index B", self.indexBSpin)
        form.addRow("Threshold A", self.thresholdASpin)
        form.addRow("Threshold B", self.thresholdBSpin)
        # The inputs grey out together while there is nothing to run on.
        self.formWidget = QtWidgets.QWidget()
        self.formWidget.setLayout(form)
        form.setContentsMargins(0, 0, 0, 0)

        # Same shape as the generic processor panels: the form on top, the
        # status line, then Run across the full width at the bottom.
        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.formWidget)
        layout.addWidget(self.summaryLabel)
        layout.addWidget(self.runButton)
        self._runState = RunState(self.runButton, layout, self.sigCancelRequested.emit)
        self.cancelButton = self._runState.cancelButton
        layout.addStretch()
        self.setLayout(layout)

        self.runButton.clicked.connect(self.run)
        self.axisCombo.currentIndexChanged.connect(self._updateAxisHint)
        self.formWidget.setEnabled(False)
        self._updateAxisHint()

    def run(self) -> None:
        if self._currentResult is None:
            self.summaryLabel.setText(
                "No result selected. Load or create a result first."
            )
            return
        if not self._acceptsResult(self._currentResult):
            self.summaryLabel.setText(self._incompatibleText)
            return
        try:
            self.sigRunRequested.emit(self._currentResult, self.parameterValues())
        except Exception as exc:
            self.summaryLabel.setText(str(exc))

    def parameterValues(self) -> dict:
        """Conform to result-processor widget contract: return current params.

        Keys MUST match ColocalizationProcessor.apply()'s param contract
        (compare_axis/index_a/index_b/threshold_a/threshold_b/rois)."""
        params = {
            "compare_axis": self.axisCombo.currentText(),
            "index_a": self.indexASpin.value(),
            "index_b": self.indexBSpin.value(),
            "threshold_a": self.thresholdASpin.value(),
            "threshold_b": self.thresholdBSpin.value(),
        }
        if self.sourceCombo.currentText() == "ROI Manager":
            if self._roiManagerWidget is None:
                raise ValueError("ROI Manager panel is not enabled.")
            rois = self._roiManagerWidget.rois()
            if not rois:
                raise ValueError("ROI Manager has no ROIs.")
            params["rois"] = rois
        return params

    def setCurrentResult(self, result) -> None:
        """Conform to result-processor widget contract: store the current result."""
        self._currentResult = result
        accepted = self._acceptsResult(result)
        self._allowRun(accepted)
        self.formWidget.setEnabled(accepted)
        self._updateAxisHint()
        if result is None:
            self.summaryLabel.setText(self._selectText)
        elif accepted:
            self.summaryLabel.setText(self._readyText)
        else:
            self.summaryLabel.setText(self._incompatibleText)

    def _updateAxisHint(self, *_args) -> None:
        """Say which axis the planes are compared along, and how many there are."""
        result = self._currentResult
        if result is None or not self._acceptsResult(result):
            self.axisHintLabel.setText("")
            return
        try:
            label = resolve_axis(
                result,
                AUTO_AXIS_CANDIDATES,
                requested=self.axisCombo.currentText(),
            )
            labels = list(result.axis_labels)
            planes = int(np.asarray(result.data).shape[labels.index(label)])
        except Exception as exc:
            self.axisHintLabel.setText(str(exc))
            return
        prefix = "Auto: " if self.axisCombo.currentText() == "Auto" else ""
        self.axisHintLabel.setText(f"{prefix}axis {label}, {planes} planes (0 to {planes - 1})")

    def _allowRun(self, allowed: bool) -> None:
        """Whether Run may be pressed, were nothing running."""
        # Read through __dict__: a widget built without its __init__ (tests do)
        # has no run state, and a plain getattr on it raises.
        state = self.__dict__.get("_runState")
        if state is None:
            self.runButton.setEnabled(allowed)
        else:
            state.setRunEnabled(allowed)

    def isRunning(self) -> bool:
        return self._runState.running

    def setRunning(self, running: bool) -> None:
        """Show that a run is going (Run off, Cancel on) or that it ended."""
        self._runState.setRunning(running)

    def setStatusText(self, text: str) -> None:
        """Conform to result-processor widget contract: forward to summaryLabel."""
        self.summaryLabel.setText(text)

    def setRoiManagerWidget(self, roiManagerWidget) -> None:
        """Wire (or rewire) the ROI Manager dependency at runtime."""
        self._roiManagerWidget = roiManagerWidget

    def _acceptsResult(self, result) -> bool:
        if result is None:
            return False
        try:
            return bool(self.processor.accepts(result))
        except Exception:
            return False
