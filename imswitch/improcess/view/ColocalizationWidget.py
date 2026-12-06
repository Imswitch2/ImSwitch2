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

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.view.runstate import RunState
from imswitch.improcess.processors import ColocalizationProcessor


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

        self.indexASpin = QtWidgets.QSpinBox()
        self.indexASpin.setRange(0, 999999)
        self.indexASpin.setValue(0)

        self.indexBSpin = QtWidgets.QSpinBox()
        self.indexBSpin.setRange(0, 999999)
        self.indexBSpin.setValue(1)

        self.thresholdASpin = QtWidgets.QDoubleSpinBox()
        self.thresholdASpin.setDecimals(6)
        self.thresholdASpin.setRange(-1e12, 1e12)
        self.thresholdASpin.setValue(0.0)

        self.thresholdBSpin = QtWidgets.QDoubleSpinBox()
        self.thresholdBSpin.setDecimals(6)
        self.thresholdBSpin.setRange(-1e12, 1e12)
        self.thresholdBSpin.setValue(0.0)

        self.runButton = QtWidgets.QPushButton("Run", icon=instrumentIcon('play'))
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
        self.summaryLabel.setStyleSheet("color:#888; font-size:8pt;")

        form = QtWidgets.QFormLayout()
        form.addRow("Source", self.sourceCombo)
        form.addRow("Compare axis", self.axisCombo)
        form.addRow("Index A", self.indexASpin)
        form.addRow("Index B", self.indexBSpin)
        form.addRow("Threshold A", self.thresholdASpin)
        form.addRow("Threshold B", self.thresholdBSpin)

        controls = QtWidgets.QHBoxLayout()
        controls.addLayout(form)
        controls.addWidget(self.runButton)
        controls.addStretch()
        self._runState = RunState(self.runButton, controls, self.sigCancelRequested.emit)
        self.cancelButton = self._runState.cancelButton

        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(controls)
        layout.addWidget(self.summaryLabel)
        layout.addStretch()
        self.setLayout(layout)

        self.runButton.clicked.connect(self.run)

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
        if result is None:
            self.summaryLabel.setText(self._selectText)
        elif accepted:
            self.summaryLabel.setText(self._readyText)
        else:
            self.summaryLabel.setText(self._incompatibleText)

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
