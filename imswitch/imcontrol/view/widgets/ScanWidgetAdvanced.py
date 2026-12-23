# ScanWidgetAdvanced.py

import pyqtgraph as pg
import numpy as np

from qtpy.QtWidgets import QWidget, QCheckBox, QSpinBox, QGridLayout
from qtpy import QtCore, QtWidgets
from qtpy.QtCore import Signal
from imswitch.imcommon.model import initLogger
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcontrol.view import guitools as guitools
from .ScanWidgetBase import SuperScanWidget
from imswitch.imcommon.view.guitools import theme_tokens as tokens


AXIS_ORDER_TOOLTIP = (
    'The order the axis visits its positions. Forward: 1, 2, 3, ... '
    'Serpentine: every other pass runs back. Interleave k: k cycles of '
    'every k-th position (k = 3: 1, 4, 7, ..., 2, 5, 8, ..., 3, 6, 9, ...), '
    'the planes and cycles of MS-RESOLFT. Each pixel is still placed at its '
    'own position. An order other than forward runs the scan under strict '
    'timing: a dwell, move or window off the sample clock is refused instead '
    'of rounded.'
)


class ScanWidgetAdvanced(SuperScanWidget):
    """
    Point-scan widget with:
      - line-step checkbox matrix (per device, per linestep)
      - optional advanced intra-pixel pulses per (device, linestep)
      - TTL graph (line plot for now)
    """

    # SuperScanWidget typically provides these:
    # sigSeqTimeParChanged, sigStageParChanged, sigSignalParChanged
    # We'll emit sigSignalParChanged when TTL UI changes.

    sigPlotScanClicked = Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


        # --- Scan timing params ---
        self.seqTimePar = QtWidgets.QLineEdit("0.02")  # ms
        self.phaseDelayPar = QtWidgets.QLineEdit("0")  # µs
        self._lastSeqTimeMs = 0.02
        self._lastPhaseDelayUs = 0.0
        # No D3 field: the pause before a slice is the slice positioner's
        # declared settleTimeS (GalvoScanDesigner.slice_pause_us).


        self.scanPar = {
            "seqTime": self.seqTimePar,
            "phaseDelay": self.phaseDelayPar,
        }

        # --- TTL params containers ---
        self.ttl_line_steps = {}   # device -> ScanLineWidget (checkbox row)
        self.ttl_pulses = {}       # device -> list[PulseEditor] (len = n_linesteps)
        self._ttl_axis = {}        # optional: device -> axis combo, kept for future; not used now
        self.ttl_line_powers = {}
        self._ttl_device_names = []
        self._positioner_device_names = []
        self._line_step_device_widgets = {}  # device -> (label, ScanLineWidget)
        self._advanced_lock_master = {}       # device -> bool
        self._advanced_lock_target = {}       # follower device -> master device

        # --- Line-step count ---
        self.lineProgramDevicesBox = QtWidgets.QCheckBox("Line program devices")
        self.lineProgramDevicesBox.setChecked(False)
        self._lineRepeatsLabel = QtWidgets.QLabel("#Line repeats:")
        self.linestep_counter = QSpinBox()
        self.linestep_counter.setMinimum(1)
        self.linestep_counter.setMaximum(100)
        self.linestep_counter.setSingleStep(1)

        # --- Advanced mode ---
        self.advancedOptionsBox = QtWidgets.QCheckBox("Advanced Line Program")
        self.advancedOptionsBox.setChecked(False)
        self.advancedProgramModeCombo = QtWidgets.QComboBox()
        self.advancedProgramModeCombo.addItems(["Timing windows", "Sequence builder"])
        self.advancedProgramModeCombo.setVisible(False)
        self.intraPixelPositionersBox = QtWidgets.QCheckBox("Intra-pixel positioners movement")
        self.intraPixelPositionersBox.setChecked(False)
        self.intraPixelPositionersBox.setVisible(False)

        # --- Pulse editor selection controls (advanced mode UI) ---
        self._pulseSelectDevice = QtWidgets.QComboBox()
        self._pulseSelectStep = QtWidgets.QSpinBox()
        self._pulseSelectStep.setMinimum(1)
        self._pulseSelectStep.setMaximum(100)
        self._pulseSelectStep.setSingleStep(1)
        self._pulseMasterBox = QtWidgets.QCheckBox("Lock-Master")
        self._pulseLockBox = QtWidgets.QCheckBox("Lock-with:")
        self._pulseLockTarget = QtWidgets.QComboBox()
        self._pulseDeviceLabel = QtWidgets.QLabel("Device:")
        self._pulseLineStepLabel = QtWidgets.QLabel("Line step:")

        self._pulseStartEdit = QtWidgets.QLineEdit("")  # ms list: "0.0, 0.2, ..."
        self._pulseEndEdit = QtWidgets.QLineEdit("")    # ms list
        self._positionerStepUmEdit = QtWidgets.QLineEdit("0.1")
        self._analogLevelEdit = QtWidgets.QSpinBox()
        self._analogLevelEdit.setMinimum(0)
        self._analogLevelEdit.setMaximum(100)
        self._analogLevelEdit.setSingleStep(1)
        self._analogLevelEdit.setValue(100)

        self._sequenceTable = QtWidgets.QTableWidget(0, 4)
        self._sequenceTable.setHorizontalHeaderLabels(["Device(s)", "Start delay (ms)", "Duration (ms)", "Value"])
        self._sequenceTable.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self._sequenceTable.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self._sequenceTable.verticalHeader().setVisible(False)
        self._sequenceTable.setFrameShape(QtWidgets.QFrame.NoFrame)
        self._sequenceTable.setShowGrid(False)
        self._sequenceTable.setAlternatingRowColors(False)
        self._sequenceTable.setFont(self.font())
        sequence_header_font = self.font()
        sequence_header_font.setPointSize(max(7, sequence_header_font.pointSize() - 3))
        sequence_header_font.setBold(False)
        sequence_header = self._sequenceTable.horizontalHeader()
        sequence_header.setFont(sequence_header_font)
        sequence_header.setFixedHeight(20)
        sequence_header.setStyleSheet("""
            QHeaderView {
                font-size: 9px;
                font-weight: normal;
            }
            QHeaderView::section {
                font-size: 9px;
                font-weight: normal;
                padding: 0px 3px;
                min-height: 18px;
                max-height: 18px;
                border-radius: 5px;
                margin: 1px;
            }
        """)
        for column in range(self._sequenceTable.columnCount()):
            item = self._sequenceTable.horizontalHeaderItem(column)
            if item is not None:
                item.setFont(sequence_header_font)
        self._sequenceTable.setStyleSheet("""
            QTableWidget {
                border: 0;
            }
        """)
        self._sequenceTable.setColumnWidth(1, 76)
        self._sequenceTable.setColumnWidth(2, 66)
        self._sequenceTable.setColumnWidth(3, 68)
        self._sequenceTable.horizontalHeader().setStretchLastSection(False)
        self._sequenceTable.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        self._sequenceTable.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Fixed)
        self._sequenceTable.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Fixed)
        self._sequenceTable.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.Fixed)
        self._sequenceTable.setVisible(False)
        self._sequenceAddButton = guitools.BetterPushButton("+")
        self._sequenceRemoveButton = guitools.BetterPushButton("-")
        self._sequenceUpButton = guitools.BetterPushButton("↑")
        self._sequenceDownButton = guitools.BetterPushButton("↓")
        self._dwellDeadTimeLabel = QtWidgets.QLabel("Dead time: -")
        self._dwellDeadTimeLabel.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        self._dwellDeadTimeLabel.setMinimumWidth(120)
        self._dwellDeadTimeLabel.setSizePolicy(
            QtWidgets.QSizePolicy.MinimumExpanding,
            QtWidgets.QSizePolicy.Fixed,
        )
        for button in (
            self._sequenceAddButton,
            self._sequenceRemoveButton,
            self._sequenceUpButton,
            self._sequenceDownButton,
        ):
            button.setMaximumWidth(34)
            button.setVisible(False)
        self._sequenceRowsByStep = {}

        self.graph_steps = GraphFrame()  # always visible (scatter)
        self.graph_steps.setFixedHeight(140)

        self.graph_pixel = GraphFrame()  # only visible in advanced mode
        self.graph_pixel.setFixedHeight(140)
        self.graph_pixel.setMinimumWidth(0)
        self._pixelXAxisUnitLabel = QtWidgets.QLabel("Time unit:")
        self._pixelXAxisUnitCombo = QtWidgets.QComboBox()
        self._pixelXAxisUnitCombo.addItems(["ms", "us", "samples"])
        self._pixelXAxisUnitCombo.setMaximumWidth(90)
        self._lastPixelPlotArgs = None

        self.plotScanButton = guitools.BetterPushButton("Plot", icon=instrumentIcon('graph'))
        self.plotIncludeTTLBox = QtWidgets.QCheckBox("include TTL")

        # Scan progress: shown while a scan runs, unless switched off.
        self.progressBox = QtWidgets.QCheckBox("Progress")
        self.progressBox.setChecked(True)
        self.progressBox.setToolTip("Show a progress bar while a scan runs")
        self.scanProgressBar = QtWidgets.QProgressBar()
        self.scanProgressBar.setRange(0, 1000)
        self.scanProgressBar.setTextVisible(False)
        self.scanProgressLabel = QtWidgets.QLabel()
        self.scanProgressRow = QtWidgets.QWidget()
        progressLayout = QtWidgets.QHBoxLayout(self.scanProgressRow)
        progressLayout.setContentsMargins(0, 0, 0, 0)
        progressLayout.addWidget(self.scanProgressBar, 1)
        progressLayout.addWidget(self.scanProgressLabel)
        self.scanProgressRow.setVisible(False)
        self._scanProgressActive = False
        self.progressBox.toggled.connect(self._refreshScanProgressVisibility)

        # Connect scan timing signals
        self.seqTimePar.textChanged.connect(lambda: self.sigSeqTimeParChanged.emit())
        self.seqTimePar.textChanged.connect(lambda: self._refreshDwellDeadTimeLabel())
        self.phaseDelayPar.textChanged.connect(lambda: self.sigStageParChanged.emit())

        # Connect TTL signals
        self.lineProgramDevicesBox.stateChanged.connect(self._onLineProgramDevicesChanged)
        self.linestep_counter.valueChanged.connect(self._onLineStepsChanged)
        self.advancedOptionsBox.stateChanged.connect(self._onAdvancedModeChanged)
        self.advancedProgramModeCombo.currentIndexChanged.connect(lambda: self._onAdvancedProgramModeChanged())
        self.intraPixelPositionersBox.stateChanged.connect(self._onIntraPixelPositionersChanged)
        self._pulseSelectDevice.currentIndexChanged.connect(self._syncPulseEditsFromModel)
        self._pulseSelectStep.valueChanged.connect(self._syncPulseEditsFromModel)
        self._pulseMasterBox.stateChanged.connect(lambda: self._onPulseMasterChanged())
        self._pulseLockBox.stateChanged.connect(lambda: self._onPulseLockChanged())
        self._pulseLockTarget.currentIndexChanged.connect(lambda: self._onPulseLockTargetChanged())
        self._pulseStartEdit.textChanged.connect(lambda: self._onPulseEditsChanged())
        self._pulseEndEdit.textChanged.connect(lambda: self._onPulseEditsChanged())
        self._positionerStepUmEdit.textChanged.connect(lambda: self._onPulseEditsChanged())
        self._analogLevelEdit.valueChanged.connect(lambda: self._onPulseEditsChanged())
        self._sequenceTable.itemSelectionChanged.connect(self._refreshSequenceButtonState)
        self._sequenceAddButton.clicked.connect(self._addSequenceRow)
        self._sequenceRemoveButton.clicked.connect(self._removeSelectedSequenceRow)
        self._sequenceUpButton.clicked.connect(lambda: self._moveSelectedSequenceRow(-1))
        self._sequenceDownButton.clicked.connect(lambda: self._moveSelectedSequenceRow(1))
        self._pixelXAxisUnitCombo.currentIndexChanged.connect(lambda: self._onPixelXAxisUnitChanged())
        self.plotScanButton.clicked.connect(self.sigPlotScanClicked)


        # Internal: track when we are programmatically updating the pulse edits
        self._updatingPulseEdits = False
        self._updatingLockControls = False
        self._syncingLockedDevices = False
        self._updatingSequenceTable = False
        self._advancedProgramMode = "timing"
        # Devices (laser lines) that support per-linestep analog power programming
        self._linestep_power_capable_devices = set()
        # Per-device opt-out. Missing entries intentionally mean enabled so that
        # existing scans retain the historical power-modulation behaviour.
        self._linestep_power_enabled = {}

    # -----------------------------
    # UI layout
    # -----------------------------

    def setStageTimingWarning(self, message: str = '', tooltip: str = ''):
        """Visible next to dwell controls without interrupting a scan."""
        message = str(message or '')
        self.stageTimingWarningLabel.setText(('⚠ ' + message) if message else '')
        self.stageTimingWarningLabel.setToolTip(str(tooltip or ''))
        self.stageTimingWarningLabel.setVisible(bool(message))

    def initControls(self, positionerNames, TTLDeviceNames,TTLTimeunit):
        currentRow = 0
        self._ttl_device_names = list(TTLDeviceNames)
        self._positioner_device_names = list(positionerNames)
        self.scanDims = list(positionerNames)
        self.scanDims.append("None")

        # --- Top row: buttons ---
        # Run first (with its Repeat modifier), then the file actions, and the
        # plotting controls pushed to the far right.
        # Run and its Stop share the first cell, so nothing after them moves.
        runHost = QtWidgets.QWidget()
        runLayout = QtWidgets.QHBoxLayout(runHost)
        runLayout.setContentsMargins(0, 0, 0, 0)
        runLayout.addWidget(self.scanButton)
        runLayout.addWidget(self.stopButton)
        self.grid.addWidget(runHost, currentRow, 0)
        self.grid.addWidget(self.repeatBox, currentRow, 1)
        self.grid.addWidget(self.loadScanBtn, currentRow, 2)
        self.grid.addWidget(self.saveScanBtn, currentRow, 3)
        self.grid.addWidget(self.progressBox, currentRow, 4)
        self.grid.addItem(
            QtWidgets.QSpacerItem(20, 20, QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Minimum),
            currentRow, 5
        )
        self.grid.addWidget(self.plotScanButton, currentRow, 6)
        self.grid.addWidget(self.plotIncludeTTLBox, currentRow, 7)
        currentRow += 1
        self.grid.addWidget(self.scanProgressRow, currentRow, 0, 1, -1)
        currentRow += 1

        # spacer
        self.grid.addItem(
            QtWidgets.QSpacerItem(20, 20, QtWidgets.QSizePolicy.Minimum, QtWidgets.QSizePolicy.Expanding),
            currentRow, 0, 1, -1
        )

        currentRow += 1

        # --- Scan parameter labels ---
        sizeLabel = QtWidgets.QLabel("Size (µm)")
        stepLabel = QtWidgets.QLabel("Step size (µm)")
        pixelsLabel = QtWidgets.QLabel("Pixels (#)")
        centerLabel = QtWidgets.QLabel("Center (µm)")
        scandimLabel = QtWidgets.QLabel("Scan dim")
        orderLabel = QtWidgets.QLabel("Order")
        self.orderLabel = orderLabel
        orderLabel.setToolTip(AXIS_ORDER_TOOLTIP)
        for lab in (sizeLabel, stepLabel, pixelsLabel, centerLabel, scandimLabel, orderLabel):
            lab.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignBottom)

        self.grid.addWidget(sizeLabel, currentRow, 1)
        self.grid.addWidget(stepLabel, currentRow, 2)
        self.grid.addWidget(pixelsLabel, currentRow, 3)
        self.grid.addWidget(centerLabel, currentRow, 4, 1, 2)
        self.grid.addWidget(scandimLabel, currentRow, 7)
        self.grid.addWidget(orderLabel, currentRow, 8)
        currentRow += 1

        for index, positionerName in enumerate(positionerNames):
            sizePar = QtWidgets.QDoubleSpinBox()
            sizePar.setValue(5)
            sizePar.setDecimals(3)
            sizePar.setSingleStep(1)
            sizePar.setMinimum(0)
            sizePar.setMaximum(10_000)
            self.scanPar["size" + positionerName] = sizePar

            stepSizePar = QtWidgets.QDoubleSpinBox()
            stepSizePar.setDecimals(3)
            stepSizePar.setValue(.1)
            stepSizePar.setSingleStep(.04)
            stepSizePar.setMinimum(0)
            if "mock" in positionerName.lower():
                stepSizePar.setValue(1)
                stepSizePar.setEnabled(False)
            self.scanPar["stepSize" + positionerName] = stepSizePar

            numPixelsPar = QtWidgets.QLineEdit("50")
            numPixelsPar.setEnabled(False)
            self.scanPar["pixels" + positionerName] = numPixelsPar

            centerPar = QtWidgets.QDoubleSpinBox()
            centerPar.setDecimals(3)
            centerPar.setRange(-1e9, 1e9)
            centerPar.setValue(0)
            centerPar.setSingleStep(.1)
            self.scanPar["center" + positionerName] = centerPar
            if "mock" in positionerName.lower():
                centerPar.setEnabled(False)

            self.grid.addWidget(QtWidgets.QLabel(positionerName), currentRow, 0)
            self.grid.addWidget(sizePar, currentRow, 1)
            self.grid.addWidget(stepSizePar, currentRow, 2)
            self.grid.addWidget(numPixelsPar, currentRow, 3)
            self.grid.addWidget(centerPar, currentRow, 4, 1, 2)

            dimlabel = QtWidgets.QLabel(f"dim {index + 1}:")
            dimlabel.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            self.grid.addWidget(dimlabel, currentRow, 6)
            scanDimPar = QtWidgets.QComboBox()
            scanDimPar.addItems(self.scanDims)
            scanDimPar.setCurrentIndex(index if index < 2 else self.scanDims.index("None"))
            self.scanPar["scanDim" + str(index)] = scanDimPar
            self.grid.addWidget(scanDimPar, currentRow, 7)

            orderPar = QtWidgets.QComboBox()
            orderPar.setToolTip(AXIS_ORDER_TOOLTIP)
            self.scanPar["order" + positionerName] = orderPar
            self._fillAxisOrders(orderPar, None, 'forward')
            self.grid.addWidget(orderPar, currentRow, 8)

            # Connect
            sizePar.textChanged.connect(lambda: self.sigStageParChanged.emit())
            stepSizePar.textChanged.connect(lambda: self.sigStageParChanged.emit())
            centerPar.textChanged.connect(lambda: self.sigStageParChanged.emit())
            scanDimPar.currentIndexChanged.connect(lambda: self.sigStageParChanged.emit())
            orderPar.currentIndexChanged.connect(lambda: self.sigStageParChanged.emit())

            currentRow += 1

        currentRow += 1

        # --- Timing params ---
        self._dwellLabel = QtWidgets.QLabel("Dwell time (ms):")
        self._applyScanClock()
        self.grid.addWidget(self._dwellLabel, currentRow, 0)
        self.grid.addWidget(self.seqTimePar, currentRow, 1)

        # The phase delay is a time in µs (the contract's phase_delay); the
        # D2 label said samples, which it only was at a 1 MHz detector timer.
        phaseDelayLabel = QtWidgets.QLabel("Phase delay D2 (µs):")
        phaseDelayLabel.setToolTip(
            "The galvo's response lag: the detectors read, and the laser and camera lines "
            "play, this much after the command. It changes with the scan speed.")
        self.grid.addWidget(phaseDelayLabel, currentRow, 2)
        self.grid.addWidget(self.phaseDelayPar, currentRow, 3)

        currentRow += 1
        # Realized dwell, or strict timing, when it matters (plan §2.6).
        self.timingNoteLabel = QtWidgets.QLabel('')
        self.timingNoteLabel.setWordWrap(True)
        self.timingNoteLabel.setVisible(False)
        self.grid.addWidget(self.timingNoteLabel, currentRow, 0, 1, 9)
        currentRow += 1

        # Compact, non-modal stage timing warning beside the dwell controls.
        self.stageTimingWarningLabel = QtWidgets.QLabel()
        self.stageTimingWarningLabel.setWordWrap(True)
        self.stageTimingWarningLabel.setStyleSheet(tokens.statusStyle('warn'))
        self.stageTimingWarningLabel.hide()
        self.grid.addWidget(self.stageTimingWarningLabel, currentRow, 0, 1, 8)
        currentRow += 1

        # Spacer
        self.grid.addItem(
            QtWidgets.QSpacerItem(20, 20, QtWidgets.QSizePolicy.Minimum, QtWidgets.QSizePolicy.Expanding),
            currentRow, 0, 1, -1
        )
        currentRow += 1

        # ---------------------------
        # line steps
        # ---------------------------
        self.lineProgramDevicesBox.setToolTip("Show per-repeat device enable matrix")
        self.grid.addWidget(self.lineProgramDevicesBox, currentRow, 0, 1, 2)

        self.grid.addWidget(self._lineRepeatsLabel, currentRow, 2, 1, 1)
        self.grid.addWidget(self.linestep_counter, currentRow, 3, 1, 1)

        currentRow += 1

        allAdvancedDeviceNames = self._ttl_device_names + self._positioner_device_names

        self.grid.addWidget(self.graph_steps, currentRow, 4, 1, 3)

        # Line-step matrix rows per device
        ttldevgroup = QtWidgets.QGroupBox()
        ttldevgrouplayout = QGridLayout()
        ttldevgroup.setLayout(ttldevgrouplayout)
        self._lineProgramDeviceGroup = ttldevgroup
        adv_row_counter = 0
        for deviceName in allAdvancedDeviceNames:
            deviceLabel = QtWidgets.QLabel(deviceName)
            ttldevgrouplayout.addWidget(deviceLabel, adv_row_counter, 0)
            row = ScanLineWidget(initial_count=self.linestep_counter.value())
            if deviceName in self._positioner_device_names:
                for cb in row.checkboxes:
                    cb.setChecked(False)
            row.line_steps_changed.connect(self.sigSignalParChanged)
            self.ttl_line_steps[deviceName] = row
            ttldevgrouplayout.addWidget(row, adv_row_counter, 1, 1, 3)
            self._line_step_device_widgets[deviceName] = (deviceLabel, row)

            # Build pulse editor model storage (one per step)
            self.ttl_pulses[deviceName] = [PulseEditor() for _ in range(self.linestep_counter.value())]
            self._advanced_lock_master.setdefault(deviceName, False)

            adv_row_counter += 1

        self.grid.addWidget(ttldevgroup, currentRow, 0, 1, 4)
        currentRow += 1
        self._refreshLineProgramDevicesVisibility()
        self._refreshAdvancedLineProgramDeviceVisibility()

        self.grid.addWidget(self.advancedOptionsBox, currentRow, 0, 1, 2)
        self.grid.addWidget(self.advancedProgramModeCombo, currentRow, 2, 1, 2)
        self.grid.addWidget(self.intraPixelPositionersBox, currentRow, 4, 1, 4)
        currentRow += 1

        # ---------------------------
        # Advanced pulse editor panel + graph
        # ---------------------------
        self._refreshPulseDeviceChoices()

        advGroup = QtWidgets.QGroupBox("Advanced intra-pixel pulses (per device, per line-step)")
        advLayout = QtWidgets.QGridLayout()
        advLayout.setVerticalSpacing(2)
        advGroup.setLayout(advLayout)

        advLayout.addWidget(self._pulseDeviceLabel, 0, 0)
        advLayout.addWidget(self._pulseSelectDevice, 0, 1)

        advLayout.addWidget(self._pulseLineStepLabel, 0, 2)
        advLayout.addWidget(self._pulseSelectStep, 0, 3)

        advLayout.addWidget(self._pulseMasterBox, 1, 0)
        advLayout.addWidget(self._pulseLockBox, 1, 1)
        advLayout.addWidget(self._pulseLockTarget, 1, 2, 1, 2)

        self._pulseStartLabel = QtWidgets.QLabel("Start(s) (ms, comma-separated):")
        advLayout.addWidget(self._pulseStartLabel, 2, 0, 1, 2)
        advLayout.addWidget(self._pulseStartEdit, 2, 2, 1, 2)

        self._pulseEndLabel = QtWidgets.QLabel("End(s) (ms, comma-separated):")
        advLayout.addWidget(self._pulseEndLabel, 3, 0, 1, 2)
        advLayout.addWidget(self._pulseEndEdit, 3, 2, 1, 2)

        self._positionerStepUmLabel = QtWidgets.QLabel("Step(s) (um, comma-separated):")
        advLayout.addWidget(self._positionerStepUmLabel, 4, 0, 1, 2)
        advLayout.addWidget(self._positionerStepUmEdit, 4, 2, 1, 2)

        self._analogLevelLabel = QtWidgets.QCheckBox("Power Level (%)")
        self._analogLevelLabel.setChecked(True)
        self._analogLevelLabel.toggled.connect(self._onLinestepPowerEnabledChanged)
        advLayout.addWidget(self._analogLevelLabel, 5, 0, 1, 2)
        advLayout.addWidget(self._analogLevelEdit, 5, 2, 1, 2)

        self._sequenceButtons = QtWidgets.QWidget()
        sequenceButtonLayout = QtWidgets.QHBoxLayout(self._sequenceButtons)
        sequenceButtonLayout.setContentsMargins(0, 0, 0, 0)
        sequenceButtonLayout.setSpacing(4)
        sequenceButtonLayout.addWidget(self._sequenceAddButton)
        sequenceButtonLayout.addWidget(self._sequenceRemoveButton)
        sequenceButtonLayout.addWidget(self._sequenceUpButton)
        sequenceButtonLayout.addWidget(self._sequenceDownButton)
        sequenceButtonLayout.addStretch()
        sequenceButtonLayout.addWidget(self._dwellDeadTimeLabel)
        self._sequenceButtons.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
        self._sequenceButtons.setVisible(False)

        advLayout.addWidget(self._sequenceTable, 1, 0, 4, 4)
        # Keep the dead-time footer out of row 5, which contains the timing-mode
        # analog value editor.
        advLayout.addWidget(self._sequenceButtons, 6, 0, 1, 4, QtCore.Qt.AlignBottom)
        advanced_row_height = max(18, self._pulseStartEdit.sizeHint().height() - 4)
        for widget in (
            self._pulseStartEdit,
            self._pulseEndEdit,
            self._positionerStepUmEdit,
            self._analogLevelEdit,
        ):
            widget.setMinimumHeight(advanced_row_height)
            widget.setMaximumHeight(advanced_row_height)
            widget.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
            advLayout.setAlignment(widget, QtCore.Qt.AlignVCenter)
        for row in (2, 3, 4, 5, 6):
            advLayout.setRowMinimumHeight(row, advanced_row_height + 6)

        self._pixelAxisUnitWidget = QtWidgets.QWidget()
        self._pixelAxisUnitWidget.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
        pixelAxisUnitLayout = QtWidgets.QHBoxLayout()
        pixelAxisUnitLayout.setContentsMargins(0, 0, 0, 0)
        pixelAxisUnitLayout.setSpacing(4)
        pixelAxisUnitLayout.addStretch()
        pixelAxisUnitLayout.addWidget(self._pixelXAxisUnitLabel)
        pixelAxisUnitLayout.addWidget(self._pixelXAxisUnitCombo)
        self._pixelAxisUnitWidget.setLayout(pixelAxisUnitLayout)
        advLayout.addWidget(self.graph_pixel, 0, 4, 5, 4)
        advLayout.addWidget(self._pixelAxisUnitWidget, 6, 4, 1, 4, QtCore.Qt.AlignBottom)
        for col in range(8):
            advLayout.setColumnStretch(col, 1)
            advLayout.setColumnMinimumWidth(col, 0)
        self._sequenceTable.setMinimumWidth(0)

        self._advGroup = advGroup
        self._advGroup.setVisible(False)

        self.grid.addWidget(self._advGroup, currentRow, 0, 1, 8)

        currentRow += 1

        # Why TTL parts are greyed, when the scan engine cannot drive them
        # (setTTLAvailability).
        self.ttlNoteLabel = QtWidgets.QLabel('')
        self.ttlNoteLabel.setWordWrap(True)
        self.ttlNoteLabel.setVisible(False)
        self.grid.addWidget(self.ttlNoteLabel, currentRow, 0, 1, 8)
        currentRow += 1

        # Initial sync pulse edit panel
        self._syncPulseEditsFromModel()

        # Column widths
        self.grid.setColumnMinimumWidth(7, 90)

    # -----------------------------
    # New controller-facing getters
    # -----------------------------

    def isadvancedOptionsMode(self) -> bool:
        return self.advancedOptionsBox.isChecked()

    def setadvancedOptionsMode(self, enabled: bool) -> None:
        self.advancedOptionsBox.setChecked(bool(enabled))

    def isIntraPixelPositionersMode(self) -> bool:
        return self.advancedOptionsBox.isChecked() and self.intraPixelPositionersBox.isChecked()

    def setIntraPixelPositionersMode(self, enabled: bool) -> None:
        self.intraPixelPositionersBox.setChecked(bool(enabled))

    def progressEnabled(self) -> bool:
        return bool(self.progressBox.isChecked())

    def setProgressEnabled(self, enabled: bool) -> None:
        self.progressBox.setChecked(bool(enabled))

    def showScanProgress(self, fraction, text: str) -> None:
        """Show the running scan's progress; ``fraction`` None means unknown."""
        if fraction is None:
            self.scanProgressBar.setRange(0, 0)  # busy indicator
        else:
            self.scanProgressBar.setRange(0, 1000)
            self.scanProgressBar.setValue(
                int(round(1000 * min(max(float(fraction), 0.0), 1.0)))
            )
        self.scanProgressLabel.setText(text)
        self._scanProgressActive = True
        self._refreshScanProgressVisibility()

    def hideScanProgress(self) -> None:
        self._scanProgressActive = False
        self.scanProgressBar.setRange(0, 1000)
        self.scanProgressBar.setValue(0)
        self.scanProgressLabel.clear()
        self._refreshScanProgressVisibility()

    def _refreshScanProgressVisibility(self, *_args) -> None:
        self.scanProgressRow.setVisible(
            self._scanProgressActive and self.progressBox.isChecked()
        )

    def isPlotTTLIncluded(self) -> bool:
        return bool(self.plotIncludeTTLBox.isChecked())

    def isLineProgramDevicesMode(self) -> bool:
        return bool(self.lineProgramDevicesBox.isChecked())

    def setLineProgramDevicesMode(self, enabled: bool) -> None:
        self.lineProgramDevicesBox.setChecked(bool(enabled))
        self._refreshLineProgramDevicesVisibility()

    def getAdvancedDeviceLockMaster(self):
        return {
            dev: bool(self._advanced_lock_master.get(dev, False))
            for dev in self._visibleAdvancedProgramDevices()
        }

    def getAdvancedDeviceLockTarget(self):
        return dict(self._advanced_lock_target)

    def getAdvancedProgramMode(self) -> str:
        return "sequence" if self.advancedProgramModeCombo.currentIndex() == 1 else "timing"

    def commitAdvancedProgramEdits(self):
        if self.getAdvancedProgramMode() == "sequence":
            self._storeCurrentSequenceTable()
            self._compileSequenceProgram()

    def setAdvancedProgramMode(self, mode: str) -> None:
        mode = str(mode or "timing").lower()
        self.advancedProgramModeCombo.setCurrentIndex(1 if mode == "sequence" else 0)
        self._advancedProgramMode = self.getAdvancedProgramMode()
        self._refreshAdvancedProgramMode()

    def getAdvancedSequenceRows(self):
        self._storeCurrentSequenceTable()
        rows_by_step = []
        for step in range(self.getNumLineSteps()):
            rows = []
            for row in self._sequenceRowsByStep.get(step, []):
                rows.append({
                    "devices": list(row.get("devices", []) or []),
                    "offset_ms": float(row.get("offset_ms", 0.0)),
                    "duration_ms": float(row.get("duration_ms", 0.0)),
                    "value": float(row.get("value", self._sequenceDefaultValue(row.get("devices", [])))),
                })
            rows_by_step.append(rows)
        return rows_by_step

    def setAdvancedSequenceRows(self, rows_by_step) -> None:
        self._sequenceRowsByStep = {}
        if isinstance(rows_by_step, dict):
            iterable = rows_by_step.items()
        else:
            iterable = enumerate(list(rows_by_step or []))

        for step, rows in iterable:
            try:
                step_idx = int(step)
            except Exception:
                continue
            self._sequenceRowsByStep[step_idx] = []
            for row in list(rows or []):
                self._sequenceRowsByStep[step_idx].append({
                    "devices": list(row.get("devices", []) or []),
                    "offset_ms": float(row.get("offset_ms", 0.0)),
                    "duration_ms": float(row.get("duration_ms", 0.0)),
                    "value": float(row.get("value", self._sequenceDefaultValue(row.get("devices", [])))),
                })

        self._refreshSequenceTableFromModel()
        self._compileSequenceProgram()

    def setAdvancedDeviceLockState(self, masters=None, targets=None):
        devices = set(self._visibleAdvancedProgramDevices())
        self._advanced_lock_master = {
            dev: bool((masters or {}).get(dev, False))
            for dev in devices
        }
        self._advanced_lock_target = {
            dev: target for dev, target in (targets or {}).items()
            if dev in devices and target in devices and target != dev
        }
        self._cleanupLockState()
        self._refreshLockControlsFromModel()

    def getNumLineSteps(self) -> int:
        return int(self.linestep_counter.value())

    def setNumLineSteps(self, n: int) -> None:
        n = int(n)
        self.linestep_counter.setValue(n)

    def getLineStepEnabled(self, deviceName: str, stepIdx: int) -> bool:
        # stepIdx is 0-based
        row = self.ttl_line_steps.get(deviceName)
        if row is None:
            return False
        if stepIdx < 0 or stepIdx >= len(row.checkboxes):
            return False
        return row.checkboxes[stepIdx].isChecked()

    def getPulseStarts(self, deviceName: str, stepIdx: int):
        # return seconds
        pe = self._getPulseEditor(deviceName, stepIdx)
        return pe.starts_s

    def getPulseEnds(self, deviceName: str, stepIdx: int):
        pe = self._getPulseEditor(deviceName, stepIdx)
        return pe.ends_s

    def getLineStepPowerPercent(self, deviceName: str, stepIdx: int) -> float:
        pe = self._getPulseEditor(deviceName, stepIdx)
        return float(getattr(pe, "power_percent", 100.0))

    def setLineStepPowerPercent(self, deviceName: str, stepIdx: int, value: float) -> None:
        pe = self._getPulseEditor(deviceName, stepIdx)
        pe.power_percent = float(value)

    def isLinestepPowerEnabled(self, deviceName: str) -> bool:
        return bool(self._linestep_power_enabled.get(deviceName, True))

    def setLinestepPowerEnabled(self, deviceName: str, enabled: bool) -> None:
        self._linestep_power_enabled[deviceName] = bool(enabled)
        if self._pulseSelectDevice.currentText() == deviceName:
            self._syncPulseEditsFromModel()

    def getLineStepPositionerStepUm(self, deviceName: str, stepIdx: int):
        pe = self._getPulseEditor(deviceName, stepIdx)
        return self._coerce_positioner_step_list(getattr(pe, "positioner_step_um", [0.1]))

    def setLineStepPositionerStepUm(self, deviceName: str, stepIdx: int, value) -> None:
        pe = self._getPulseEditor(deviceName, stepIdx)
        pe.positioner_step_um = self._coerce_positioner_step_list(value)

    def isAdvancedLineProgramPositioner(self, deviceName: str) -> bool:
        return deviceName in self._positioner_device_names

    def getAdvancedLineProgramDeviceNames(self):
        return self._visibleAdvancedProgramDevices()


    def getLineEnableVectorExpanded(self, deviceName: str, Ny: int, S: int):
        """
        Returns a boolean vector of length Ny*S telling whether the device should be enabled
        on each *expanded* Y line (line index = y*S + s).
        """
        Ny = int(Ny)
        S = int(S)
        S = max(S, 1)

        out = np.zeros(Ny * S, dtype=bool)
        row = self.ttl_line_steps.get(deviceName)
        if row is None:
            return out

        # If fewer checkboxes than S (shouldn't happen, but be defensive)
        enabled_steps = [False] * S
        for s in range(S):
            if s < len(row.checkboxes):
                enabled_steps[s] = row.checkboxes[s].isChecked()

        # Expand: for each physical y, apply per-step enable
        for y in range(Ny):
            base = y * S
            for s in range(S):
                out[base + s] = enabled_steps[s]

        return out

    def getPulseSegmentsOrFull(self, deviceName: str, stepIdx: int):
        """
        Returns list of (t0_s, t1_s) pulses. If none specified, returns [(0, dwell)] sentinel
        to indicate 'full on'.
        Note: the controller can clip to dwell time.
        """
        pe = self._getPulseEditor(deviceName, stepIdx)
        if pe.starts_s and pe.ends_s and len(pe.starts_s) == len(pe.ends_s):
            return list(zip(pe.starts_s, pe.ends_s))
        return None  # meaning "full on"

    def isAdvancedTTLMode(self) -> bool:
        # controller expects this name
        return self.isadvancedOptionsMode()

    def setAdvancedTTLMode(self, enabled: bool) -> None:
        return self.setadvancedOptionsMode(enabled)

    def setTTLAvailability(self, unavailable, note=''):
        """Grey out the TTL devices the scan engine cannot drive, each with
        its reason as the tooltip. With no TTL device left (an analog-only
        scanner), the TTL parts -- line steps, the Advanced Line Program, the
        pulse editors, the plot's TTL option -- are greyed and ``note`` says
        why. The run refuses the same devices; this is the courtesy."""
        unavailable = dict(unavailable or {})
        for name, (label, row) in self._line_step_device_widgets.items():
            if name not in self._ttl_device_names:
                continue
            reason = unavailable.get(name, '')
            for widget in (label, row):
                widget.setEnabled(not reason)
                widget.setToolTip(reason)
        available = [n for n in self._ttl_device_names if n not in unavailable]
        self._ttlUnavailable = unavailable
        noTTL = not available
        for widget in (self.advancedOptionsBox, self.advancedProgramModeCombo, self._advGroup,
                       self.plotIncludeTTLBox, self.lineProgramDevicesBox,
                       self._lineRepeatsLabel, self.linestep_counter):
            widget.setEnabled(not noTTL)
            widget.setToolTip(note if noTTL else '')
        if noTTL:
            self.plotIncludeTTLBox.setChecked(False)
            self.advancedOptionsBox.setChecked(False)
        text = note if noTTL else '; '.join(f'{n}: {r}' for n, r in unavailable.items())
        self.ttlNoteLabel.setText(text)
        self.ttlNoteLabel.setVisible(bool(text))

    def ttlUnavailable(self):
        return dict(getattr(self, '_ttlUnavailable', {}))

    def setLinestepPowerCapableDevices(self, deviceNames):
        self._linestep_power_capable_devices = set(deviceNames or [])
        for deviceName in self._linestep_power_capable_devices:
            self._linestep_power_enabled.setdefault(deviceName, True)
        # refresh visibility + value when device changes
        self._syncPulseEditsFromModel()


    # -----------------------------
    # Existing scan param getters used by controller
    # -----------------------------

    def getScanStepSize(self, positionerName):
        if self.scanPar["stepSize" + positionerName].isEnabled():
            return float(self.scanPar["stepSize" + positionerName].value())
        return float(1)

    def getScanCenterPos(self, positionerName):
        if self.scanPar["center" + positionerName].isEnabled():
            return float(self.scanPar["center" + positionerName].value())
        return float(0)

    def getScanSize(self, positionerName):
        if self.scanPar["size" + positionerName].isEnabled():
            return float(self.scanPar["size" + positionerName].value())
        return float(0)

    def getScanDim(self, i: int) -> str:
        return self.scanPar["scanDim" + str(i)].currentText()

    @staticmethod
    def _typedNumber(edit, fallback):
        """The number typed in a timing field, or ``fallback`` while the text is
        not one (empty, ``-``, ``1e``, ``abc``): a field being retyped passes
        through such states, and every keystroke rebuilds the scan from it."""
        try:
            value = float(edit.text())
        except ValueError:
            return fallback
        return value if np.isfinite(value) else fallback

    def getSeqTimePar(self):
        # seconds; the last good dwell while the field holds no number
        value = self._typedNumber(self.seqTimePar, self._lastSeqTimeMs)
        self._lastSeqTimeMs = value
        return value / 1000.0

    def getPhaseDelayPar(self):
        value = self._typedNumber(self.phaseDelayPar, self._lastPhaseDelayUs)
        self._lastPhaseDelayUs = value
        return value


    # Setters used by controller
    def setScanStepSize(self, positionerName, stepSize):
        stepSizePar = self.scanPar.get("stepSize" + positionerName)
        if stepSizePar is not None:
            stepSizePar.setValue(float(stepSize))

    def setScanCenterPos(self, positionerName, centerPos):
        centerPar = self.scanPar.get("center" + positionerName)
        if centerPar is not None:
            centerPar.setValue(float(centerPos))

    def setScanSize(self, positionerName, size):
        sizePar = self.scanPar.get("size" + positionerName)
        if sizePar is not None:
            sizePar.setValue(float(size))

    def setScanDim(self, i: int, scanDimName: str):
        scanDimPar = self.scanPar.get("scanDim" + str(i))
        if scanDimPar is None:
            return
        index = scanDimPar.findText(str(scanDimName))
        if index >= 0:
            scanDimPar.setCurrentIndex(index)

    def setScanPixels(self, positionerName, pixels):
        txt = str(pixels) if pixels > 1 else "-"
        self.scanPar["pixels" + positionerName].setText(txt)
        orderPar = self.scanPar.get("order" + positionerName)
        if orderPar is not None:
            self._fillAxisOrders(orderPar, int(pixels), self.getScanAxisOrder(positionerName))

    @staticmethod
    def _fillAxisOrders(orderPar, pixels, current):
        """Forward, serpentine, and every interleave the axis's pixel count
        allows (the divisors k, 1 < k < pixels: k cycles of pixels/k planes).
        A saved choice the count no longer allows stays listed, so the scan
        says why it cannot be built instead of dropping it."""
        options = [('Forward', 'forward'), ('Serpentine', 'serpentine')]
        if pixels:
            options += [(f'Interleave {k}', f'interleave:{k}')
                        for k in range(2, pixels) if pixels % k == 0]
        if current not in [value for _, value in options]:
            options.append((str(current).replace('interleave:', 'Interleave '), current))
        if [orderPar.itemData(i) for i in range(orderPar.count())] == \
                [value for _, value in options]:
            return
        blocked = orderPar.blockSignals(True)
        orderPar.clear()
        for text, value in options:
            orderPar.addItem(text, value)
        orderPar.setCurrentIndex(orderPar.findData(current))
        orderPar.blockSignals(blocked)

    def setTimingNote(self, text):
        label = getattr(self, 'timingNoteLabel', None)
        if label is not None:
            label.setText(text)
            label.setVisible(bool(text))

    def getScanAxisOrder(self, positionerName):
        """``'forward'``, ``'serpentine'`` or ``'interleave:<k>'``."""
        orderPar = self.scanPar.get("order" + positionerName)
        if orderPar is None or not self._axisOrderAvailable or not orderPar.isEnabled():
            return 'forward'
        return orderPar.currentData() or 'forward'

    def setScanAxisOrder(self, positionerName, order):
        orderPar = self.scanPar.get("order" + positionerName)
        if orderPar is None:
            return
        order = str(order or 'forward')
        if order != 'forward' and not self._axisOrderAvailable:
            # No column to show it in and no engine to play it: forward.
            self._orderLog().info(
                "Scan order '%s' of axis %s is not played on this setup (%s); "
                "scanning it forward.", order, positionerName, self._axisOrderNote)
            order = 'forward'
        if orderPar.findData(order) < 0:
            orderPar.addItem(order.replace('interleave:', 'Interleave '), order)
        orderPar.setCurrentIndex(orderPar.findData(order))

    #: Whether this setup can play an order other than forward. Until the
    #: controller says otherwise the column is shown.
    _axisOrderAvailable = True
    _axisOrderNote = ''

    def _orderLog(self):
        if getattr(self, '_orderLogger', None) is None:
            self._orderLogger = initLogger(self, instanceName='ScanWidgetAdvanced')
        return self._orderLogger

    def setAxisOrderAvailability(self, available, note=''):
        """Whether this setup can scan an axis out of order. Where it cannot
        (a swept scan designer; ``note`` says why) the Order column is
        hidden, header and cells, and every axis is forward. The combo boxes
        stay in ``scanPar`` so that column-indexed code and saved states
        still find them."""
        available = bool(available)
        self._axisOrderAvailable = available
        self._axisOrderNote = note
        for name in self._positioner_device_names:
            orderPar = self.scanPar.get("order" + name)
            if orderPar is not None:
                orderPar.setEnabled(available)
                orderPar.setToolTip(AXIS_ORDER_TOOLTIP if available else note)
                if not available:
                    self.setScanAxisOrder(name, 'forward')
                orderPar.setVisible(available)
        orderLabel = getattr(self, 'orderLabel', None)
        if orderLabel is not None:
            orderLabel.setVisible(available)

    def setSeqTimePar(self, seqTimePar):
        self.seqTimePar.setText(str(round(float(1000 * seqTimePar), 3)))

    def setPhaseDelayPar(self, phaseDelayPar):
        self.phaseDelayPar.setText(str(round(int(phaseDelayPar))))


    def plotSignalGraph(self, signals, colors, sampleRate, labels=None):
        # labels are optional; if not provided, make something sane

        if labels is None:
            labels = [self._pulseSelectDevice.itemText(i) for i in range(self._pulseSelectDevice.count())]

        try:
            self._plotLineStepScatter(signals=signals, colors=colors, labels=labels)

            if self.isadvancedOptionsMode():
                self._lastPixelPlotArgs = (list(labels), list(colors), sampleRate)
                self._plotPerPixelProgram(labels=labels, colors=colors, sampleRate=sampleRate)
        except Exception as e:
            print(e)

    def _onPixelXAxisUnitChanged(self):
        if self._lastPixelPlotArgs is None:
            return
        labels, colors, sampleRate = self._lastPixelPlotArgs
        self._plotPerPixelProgram(labels=labels, colors=colors, sampleRate=sampleRate)

    def _plotPerPixelProgram(self, labels, colors, sampleRate):
        plot = self.graph_pixel.plot
        plot.clear()

        spp = int(round(self.getSeqTimePar() * float(sampleRate)))
        spp = max(spp, 1)
        S = self.getNumLineSteps()

        total = spp * S
        unit = self._pixelXAxisUnit()
        x = self._pixelXAxisValues(total, sampleRate, unit)

        vlines = [
            self._pixelXAxisPosition(k * spp, sampleRate, unit)
            for k in range(1, S)
        ]
        for xv in vlines:
            plot.addItem(pg.InfiniteLine(pos=xv, angle=90, movable=False))

        plot_labels = list(labels)
        plot_colors = list(colors)
        if self.isIntraPixelPositionersMode():
            for pos_idx, dev in enumerate(self._positioner_device_names):
                if dev not in plot_labels:
                    plot_labels.append(dev)
                    plot_colors.append(
                        pg.intColor(pos_idx, hues=max(1, len(self._positioner_device_names))).name()
                    )

        ymin = -0.15 * len(plot_labels) - 0.2
        ymax = 110.0
        sequence_mode = self.getAdvancedProgramMode() == "sequence"

        for dev_idx, dev in enumerate(plot_labels):
            y = np.zeros(total, dtype=float)

            for step in range(S):
                start = step * spp
                end = start + spp

                if dev in self._positioner_device_names:
                    pe = self._getPulseEditor(dev, step)
                    starts = list(pe.starts_s or [])
                    ends = list(pe.ends_s or [])
                    steps_um = self._coerce_positioner_step_list(
                        getattr(pe, "positioner_step_um", [])
                    )

                    seg = np.zeros(spp, dtype=float)
                    for window_idx, t0 in enumerate(starts):
                        if window_idx >= len(ends):
                            continue

                        if window_idx < len(steps_um):
                            step_um = float(steps_um[window_idx])
                        elif steps_um:
                            step_um = float(steps_um[-1])
                        else:
                            step_um = 0.0

                        i0 = int(round(float(t0) * sampleRate))
                        i1 = int(round(float(ends[window_idx]) * sampleRate))
                        i0 = max(0, min(spp, i0))
                        i1 = max(0, min(spp, i1))
                        if i1 > i0:
                            seg[i0:i1] = 100.0 if step_um >= 0 else -100.0
                    y[start:end] = seg
                    continue

                pe = self._getPulseEditor(dev, step)
                if not sequence_mode and not self.getLineStepEnabled(dev, step):
                    continue
                if sequence_mode and not (pe.starts_s and pe.ends_s):
                    continue

                if pe.starts_s and pe.ends_s and pe.power_percent:
                    seg = np.zeros(spp, dtype=float)
                    for t0, t1 in zip(pe.starts_s, pe.ends_s):
                        i0 = int(round(float(t0) * sampleRate))
                        i1 = int(round(float(t1) * sampleRate))
                        i0 = max(0, min(spp, i0))
                        i1 = max(0, min(spp, i1))
                        if i1 > i0:
                            seg[i0:i1] = pe.power_percent
                else:
                    seg = np.ones(spp, dtype=float)*100

                y[start:end] = seg

            # stack traces slightly
            yy = y.astype(float) - 0.15 * dev_idx
            ymin = min(ymin, float(np.min(yy)) - 5.0)
            ymax = max(ymax, float(np.max(yy)) + 5.0)
            plot.plot(x, yy, pen=pg.mkPen(plot_colors[dev_idx]), name=dev)

        plot.setYRange(ymin, ymax)
        plot.setLabel("bottom", self._pixelXAxisLabel(unit))
        plot.setLabel("left", "Power [%]")

    def _pixelXAxisUnit(self):
        if not hasattr(self, "_pixelXAxisUnitCombo"):
            return "ms"
        return self._pixelXAxisUnitCombo.currentText() or "ms"

    @staticmethod
    def _pixelXAxisValues(total, sampleRate, unit):
        samples = np.arange(total)
        if unit == "samples":
            return samples
        if unit == "us":
            return samples / float(sampleRate) * 1e6
        return samples / float(sampleRate) * 1000.0

    @staticmethod
    def _pixelXAxisPosition(sample, sampleRate, unit):
        if unit == "samples":
            return sample
        if unit == "us":
            return sample / float(sampleRate) * 1e6
        return sample / float(sampleRate) * 1000.0

    @staticmethod
    def _pixelXAxisLabel(unit):
        if unit == "samples":
            return "Samples within single dwell time"
        if unit == "us":
            return "Time within single dwell time (us)"
        return "Time within single dwell time (ms)"

    @staticmethod
    def _lockPlotXRange(plot, n_samples):
        xmax = max(1, int(n_samples))
        plot.setXRange(0, xmax, padding=0)
        try:
            plot.getViewBox().setLimits(xMin=0, xMax=xmax, minXRange=1, maxXRange=xmax)
            plot.getViewBox().setRange(xRange=(0, xmax), padding=0)
        except Exception:
            pass
        try:
            plot.disableAutoRange()
        except Exception:
            pass


    def _plotLineStepScatter(self, signals, colors,  labels, vlines=None):

        plot = self.graph_steps.plot
        plot.clear()

        for dev_idx, sig in enumerate(signals):
            sig = np.asarray(sig).astype(bool)
            on_pixels = np.where(sig)[0]
            if on_pixels.size == 0:
                continue

            x = on_pixels
            y = np.full_like(on_pixels, dev_idx, dtype=float)

            plot.addItem(
                pg.ScatterPlotItem(
                    x=x+1,
                    y=y,
                    pen=None,
                    brush=pg.mkBrush(colors[dev_idx]),
                    size=8,
                    symbol="s",
                )
            )
        if vlines:
            for xv in vlines:
                inf = pg.InfiniteLine(pos=xv+1, angle=90, movable=False)
                plot.addItem(inf)

        plot.setLabel("bottom", "Line index")
        plot.setLabel("left", "Device")

        n_devices = len(signals)
        n_samples = max((len(s) for s in signals), default=0)
        plot.setYRange(-0.5, n_devices - 0.5)
        plot.setXRange(0.5, n_samples + 0.5)

        ticks = [(i, labels[i]) for i in range(n_devices)]
        plot.getAxis("left").setTicks([ticks])

        plot.showGrid(x=True, y=True, alpha=0.3)
        plot.disableAutoRange()


    def _onLineStepsChanged(self):
        n = int(self.linestep_counter.value())
        self._pulseSelectStep.setMaximum(max(1, n))

        # Resize checkbox rows
        for dev, row in self.ttl_line_steps.items():
            row.n_checkboxes_changed(n)

        # Resize pulse editor storage
        for dev in self.ttl_pulses.keys():
            cur = self.ttl_pulses[dev]
            if len(cur) < n:
                cur.extend([PulseEditor() for _ in range(n - len(cur))])
            elif len(cur) > n:
                self.ttl_pulses[dev] = cur[:n]

        self.sigSignalParChanged.emit()
        self._syncPulseEditsFromModel()

    def _onLineProgramDevicesChanged(self):
        self._refreshLineProgramDevicesVisibility()
        self._refreshAdvancedProgramMode()

    def _refreshLineProgramDevicesVisibility(self):
        visible = self.isLineProgramDevicesMode()
        if hasattr(self, "_lineProgramDeviceGroup"):
            self._lineProgramDeviceGroup.setVisible(visible)
        self.graph_steps.setVisible(visible)

    def _onAdvancedModeChanged(self):
        enabled = self.advancedOptionsBox.isChecked()
        self._advGroup.setVisible(enabled)
        self.advancedProgramModeCombo.setVisible(enabled)
        self.intraPixelPositionersBox.setVisible(enabled)
        self._refreshAdvancedLineProgramDeviceVisibility()
        self._refreshPulseDeviceChoices()
        self._refreshAdvancedProgramMode()

        # On toggle, refresh the pulse editor panel from stored model
        self._syncPulseEditsFromModel()
        self.sigSignalParChanged.emit()

    def _onAdvancedProgramModeChanged(self):
        if self._updatingPulseEdits:
            return
        previous_mode = getattr(self, "_advancedProgramMode", "timing")
        new_mode = self.getAdvancedProgramMode()

        if previous_mode == "sequence" and new_mode == "timing":
            self._storeCurrentSequenceTable()
            self._compileSequenceProgram()
            self._deriveLocksFromSequenceRows()
        elif previous_mode == "timing" and new_mode == "sequence":
            self._buildSequenceRowsFromTimingWindows()

        self._advancedProgramMode = new_mode
        self._refreshAdvancedProgramMode()
        if new_mode == "sequence":
            self._refreshSequenceTableFromModel()
            self._compileSequenceProgram()
        self._syncPulseEditsFromModel()
        self.sigSignalParChanged.emit()

    def _refreshAdvancedProgramMode(self):
        sequence_mode = self.getAdvancedProgramMode() == "sequence"
        timing_widgets = (
            self._pulseDeviceLabel,
            self._pulseSelectDevice,
            self._pulseMasterBox,
            self._pulseLockBox,
            self._pulseLockTarget,
            self._pulseStartLabel,
            self._pulseStartEdit,
            self._pulseEndLabel,
            self._pulseEndEdit,
            self._positionerStepUmLabel,
            self._positionerStepUmEdit,
            self._analogLevelLabel,
            self._analogLevelEdit,
        )
        for widget in timing_widgets:
            widget.setVisible(not sequence_mode)

        self._pulseLineStepLabel.setVisible(True)
        self._pulseSelectStep.setVisible(True)
        self._sequenceTable.setVisible(sequence_mode)
        self._sequenceButtons.setVisible(True)
        for button in (
            self._sequenceAddButton,
            self._sequenceRemoveButton,
            self._sequenceUpButton,
            self._sequenceDownButton,
        ):
            button.setVisible(sequence_mode)

        if sequence_mode:
            self._refreshSequenceTableFromModel()
        self._refreshDwellDeadTimeLabel()

    def setScanClock(self, rate_hz):
        """Say the scan clock beside the dwell: a dwell is a whole number of
        its samples, and one between two runs as the next one up (the timing
        note says so). Kept, and shown once the timing row exists (the
        controller seeds the widget before its controls are built)."""
        self.__dict__['_scanClockHz'] = rate_hz
        self._applyScanClock()

    def _applyScanClock(self):
        label = self.__dict__.get('_dwellLabel')
        rate_hz = self.__dict__.get('_scanClockHz')
        if label is None or rate_hz is None:
            return
        try:
            step_s = 1.0 / float(rate_hz)
        except (TypeError, ValueError, ZeroDivisionError):
            return
        clock = (f'{step_s * 1e6:g} µs' if step_s >= 1e-6 else f'{step_s * 1e9:g} ns')
        self._dwellLabel.setText(f"Dwell time (ms, {clock} clock):")
        tip = (f'The pixel dwell in ms: a whole number of {clock} samples of the scan clock '
               f'(scan.sampleRate, {float(rate_hz):g} Hz). A dwell between two runs as the '
               'next one up, and the note under the timing fields says so.')
        self._dwellLabel.setToolTip(tip)
        self.seqTimePar.setToolTip(tip)

    def _onIntraPixelPositionersChanged(self):
        self._refreshAdvancedLineProgramDeviceVisibility()
        self._refreshPulseDeviceChoices()
        self._refreshSequenceTableFromModel()
        if self.getAdvancedProgramMode() == "sequence":
            self._compileSequenceProgram()
        self._syncPulseEditsFromModel()
        self.sigSignalParChanged.emit()

    def _visibleAdvancedProgramDevices(self):
        devices = list(self._ttl_device_names)
        if self.isIntraPixelPositionersMode():
            devices.extend(self._positioner_device_names)
        return devices

    def _refreshAdvancedLineProgramDeviceVisibility(self):
        for dev, widgets in self._line_step_device_widgets.items():
            visible = dev not in self._positioner_device_names
            for widget in widgets:
                widget.setVisible(visible)

    def _refreshPulseDeviceChoices(self):
        if not hasattr(self, "_pulseSelectDevice"):
            return

        current = self._pulseSelectDevice.currentText()
        devices = self._visibleAdvancedProgramDevices()
        for dev in devices:
            self._advanced_lock_master.setdefault(dev, False)
        self._cleanupLockState()

        self._pulseSelectDevice.blockSignals(True)
        try:
            self._pulseSelectDevice.clear()
            self._pulseSelectDevice.addItems(devices)
            if current in devices:
                self._pulseSelectDevice.setCurrentIndex(devices.index(current))
            elif devices:
                self._pulseSelectDevice.setCurrentIndex(0)
        finally:
            self._pulseSelectDevice.blockSignals(False)
        self._refreshLockControlsFromModel()

    def _currentSequenceStep(self):
        return max(0, int(self._pulseSelectStep.value()) - 1)

    def _selectedSequenceRow(self):
        rows = self._sequenceTable.selectionModel().selectedRows()
        if not rows:
            return -1
        return int(rows[0].row())

    def _sequenceRowsForCurrentStep(self):
        step = self._currentSequenceStep()
        if step not in self._sequenceRowsByStep:
            self._sequenceRowsByStep[step] = []
        return self._sequenceRowsByStep[step]

    def _refreshSequenceTableFromModel(self):
        if not hasattr(self, "_sequenceTable"):
            return
        if self.getAdvancedProgramMode() != "sequence":
            return

        rows = self._sequenceRowsForCurrentStep()
        self._updatingSequenceTable = True
        try:
            self._sequenceTable.setRowCount(0)
            for row_idx, row in enumerate(rows):
                self._sequenceTable.insertRow(row_idx)
                self._setSequenceRowWidgets(row_idx, row)
            self._sequenceTable.resizeRowsToContents()
        finally:
            self._updatingSequenceTable = False
        self._refreshSequenceValueColumnVisibility()
        self._refreshSequenceButtonState()

    def _setSequenceRowWidgets(self, row_idx, row):
        row_devices_text = self._formatSequenceDevices(row.get("devices", []))
        row_tooltip = f"Devices: {row_devices_text}"

        device_widget = QtWidgets.QWidget()
        device_widget.setToolTip(row_tooltip)
        layout = QtWidgets.QHBoxLayout(device_widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        add_button = QtWidgets.QToolButton()
        add_button.setText("+")
        add_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        add_button.setMenu(self._makeSequenceDeviceMenu(row_idx))
        add_button.setToolTip(row_tooltip)
        device_label = QtWidgets.QLabel(row_devices_text)
        device_label.setMinimumWidth(80)
        device_label.setFont(self.font())
        device_label.setToolTip(row_tooltip)
        layout.addWidget(add_button)
        layout.addWidget(device_label)
        layout.addStretch()
        self._sequenceTable.setCellWidget(row_idx, 0, device_widget)

        offset = QtWidgets.QDoubleSpinBox()
        offset.setDecimals(3)
        offset.setMinimum(-1e6)
        offset.setMaximum(1e6)
        offset.setSingleStep(0.1)
        offset.setValue(float(row.get("offset_ms", 0.0)))
        offset.setFont(self.font())
        offset.valueChanged.connect(lambda value, r=row_idx: self._onSequenceValueChanged(r, "offset_ms", value))
        self._sequenceTable.setCellWidget(row_idx, 1, offset)

        duration = QtWidgets.QDoubleSpinBox()
        duration.setDecimals(3)
        duration.setMinimum(0.0)
        duration.setMaximum(1e6)
        duration.setSingleStep(0.1)
        duration.setValue(float(row.get("duration_ms", 0.0)))
        duration.setFont(self.font())
        duration.valueChanged.connect(lambda value, r=row_idx: self._onSequenceValueChanged(r, "duration_ms", value))
        self._sequenceTable.setCellWidget(row_idx, 2, duration)

        value = QtWidgets.QDoubleSpinBox()
        value.setDecimals(3)
        value.setMinimum(-1e6)
        value.setMaximum(1e6)
        value.setSingleStep(0.1)
        value_devices = row.get("devices", [])
        if self._sequenceRowUsesValue(value_devices):
            display_value = float(row.get("value", self._sequenceDefaultValue(value_devices)))
        else:
            display_value = 0.0
            row["value"] = 0.0
        value.setValue(display_value)
        value.setSuffix(self._sequenceValueSuffix(value_devices))
        value.setEnabled(self._sequenceRowUsesValue(value_devices))
        value.setFont(self.font())
        value.valueChanged.connect(lambda v, r=row_idx: self._onSequenceValueChanged(r, "value", v))
        self._sequenceTable.setCellWidget(row_idx, 3, value)

    def _refreshSequenceValueColumnVisibility(self):
        if not hasattr(self, "_sequenceTable"):
            return
        rows = self._sequenceRowsForCurrentStep()
        show_value = any(
            self._sequenceRowUsesValue(row.get("devices", []))
            for row in rows
        )
        self._sequenceTable.setColumnHidden(3, not show_value)

    def _makeSequenceDeviceMenu(self, row_idx):
        menu = PersistentCheckableMenu(self)
        rows = self._sequenceRowsForCurrentStep()
        selected = set(rows[row_idx].get("devices", []) if row_idx < len(rows) else [])
        for dev in self._visibleAdvancedProgramDevices():
            action = menu.addAction(dev)
            action.setCheckable(True)
            action.setChecked(dev in selected)
            action.toggled.connect(
                lambda checked, d=dev, r=row_idx: self._onSequenceDeviceToggled(r, d, checked)
            )
        return menu

    @staticmethod
    def _formatSequenceDevices(devices):
        devices = list(devices or [])
        return ", ".join(devices) if devices else "-"

    def _onSequenceDeviceToggled(self, row_idx, device, checked):
        rows = self._sequenceRowsForCurrentStep()
        if row_idx < 0 or row_idx >= len(rows):
            return
        devices = list(rows[row_idx].get("devices", []) or [])
        old_kind = self._sequenceValueKind(devices)
        if checked and device not in devices:
            devices.append(device)
        elif not checked and device in devices:
            devices.remove(device)
        new_kind = self._sequenceValueKind(devices)
        rows[row_idx]["devices"] = devices
        if old_kind != new_kind:
            rows[row_idx]["value"] = self._sequenceDefaultValue(devices)
        self._refreshSequenceTableFromModel()
        self._selectSequenceRow(row_idx)
        self._compileSequenceProgram()
        self.sigSignalParChanged.emit()

    def _onSequenceValueChanged(self, row_idx, key, value):
        if self._updatingSequenceTable:
            return
        rows = self._sequenceRowsForCurrentStep()
        if row_idx < 0 or row_idx >= len(rows):
            return
        rows[row_idx][key] = float(value)
        self._compileSequenceProgram()
        self.sigSignalParChanged.emit()

    def _addSequenceRow(self):
        rows = self._sequenceRowsForCurrentStep()
        selected = self._selectedSequenceRow()
        insert_at = selected + 1 if selected >= 0 else len(rows)
        if insert_at == 0:
            offset_ms = 0.0
        else:
            offset_ms = 0.1
        rows.insert(insert_at, {"devices": [], "offset_ms": offset_ms, "duration_ms": 1.0, "value": 0.0})
        self._refreshSequenceTableFromModel()
        self._selectSequenceRow(insert_at)
        self._compileSequenceProgram()
        self.sigSignalParChanged.emit()

    def _removeSelectedSequenceRow(self):
        rows = self._sequenceRowsForCurrentStep()
        selected = self._selectedSequenceRow()
        if selected < 0 or selected >= len(rows):
            return
        rows.pop(selected)
        self._refreshSequenceTableFromModel()
        if rows:
            self._selectSequenceRow(min(selected, len(rows) - 1))
        self._compileSequenceProgram()
        self.sigSignalParChanged.emit()

    def _moveSelectedSequenceRow(self, direction):
        rows = self._sequenceRowsForCurrentStep()
        selected = self._selectedSequenceRow()
        new_index = selected + int(direction)
        if selected < 0 or selected >= len(rows) or new_index < 0 or new_index >= len(rows):
            return
        rows[selected], rows[new_index] = rows[new_index], rows[selected]
        self._refreshSequenceTableFromModel()
        self._selectSequenceRow(new_index)
        self._compileSequenceProgram()
        self.sigSignalParChanged.emit()

    def _selectSequenceRow(self, row_idx):
        if row_idx < 0 or row_idx >= self._sequenceTable.rowCount():
            return
        self._sequenceTable.selectRow(row_idx)

    def _refreshSequenceButtonState(self):
        if not hasattr(self, "_sequenceRemoveButton"):
            return
        selected = self._selectedSequenceRow()
        row_count = self._sequenceTable.rowCount()
        has_selection = selected >= 0
        self._sequenceRemoveButton.setEnabled(has_selection)
        self._sequenceUpButton.setEnabled(has_selection and selected > 0)
        self._sequenceDownButton.setEnabled(has_selection and selected < row_count - 1)

    def _refreshDwellDeadTimeLabel(self):
        if not hasattr(self, "_dwellDeadTimeLabel"):
            return

        try:
            dwell_ms = float(self.seqTimePar.text())
        except Exception:
            self._dwellDeadTimeLabel.setText("Dead time: -")
            return

        step = self._currentSequenceStep()
        last_end_s = 0.0
        for dev in self._visibleAdvancedProgramDevices():
            try:
                pe = self._getPulseEditor(dev, step)
                for end_s in list(pe.ends_s or []):
                    last_end_s = max(last_end_s, float(end_s))
            except Exception:
                continue

        last_end_ms = last_end_s * 1000.0
        dead_time_ms = dwell_ms - last_end_ms
        self._dwellDeadTimeLabel.setText(f"Dead time: {dead_time_ms:.3f} ms")
        self._dwellDeadTimeLabel.setToolTip(
            f"Time from latest pulse end ({last_end_ms:.3f} ms) to dwell end ({dwell_ms:.3f} ms)."
        )

    def _storeCurrentSequenceTable(self):
        if self._updatingSequenceTable or not hasattr(self, "_sequenceTable"):
            return
        rows = self._sequenceRowsForCurrentStep()
        for row_idx in range(min(self._sequenceTable.rowCount(), len(rows))):
            offset = self._sequenceTable.cellWidget(row_idx, 1)
            duration = self._sequenceTable.cellWidget(row_idx, 2)
            value = self._sequenceTable.cellWidget(row_idx, 3)
            if offset is not None:
                rows[row_idx]["offset_ms"] = float(offset.value())
            if duration is not None:
                rows[row_idx]["duration_ms"] = float(duration.value())
            if value is not None:
                rows[row_idx]["value"] = float(value.value())

    def _compileSequenceProgram(self, stepIdx=None):
        if self.getAdvancedProgramMode() != "sequence":
            return

        step_indices = [int(stepIdx)] if stepIdx is not None else range(self.getNumLineSteps())
        for step in step_indices:
            rows = self._sequenceRowsByStep.get(step, [])
            for dev in self._visibleAdvancedProgramDevices():
                pe = self._getPulseEditor(dev, step)
                pe.starts_s = []
                pe.ends_s = []
                if dev in self._positioner_device_names:
                    pe.positioner_step_um = []

            previous_end_ms = 0.0
            for row in rows:
                offset_ms = float(row.get("offset_ms", 0.0))
                start_ms = previous_end_ms + offset_ms
                duration_ms = max(0.0, float(row.get("duration_ms", 0.0)))
                value = float(row.get("value", self._sequenceDefaultValue(row.get("devices", []))))
                if duration_ms > 0:
                    start_s = start_ms / 1000.0
                    end_s = (start_ms + duration_ms) / 1000.0
                    for dev in list(row.get("devices", []) or []):
                        if dev not in self._visibleAdvancedProgramDevices():
                            continue
                        pe = self._getPulseEditor(dev, step)
                        pe.starts_s.append(start_s)
                        pe.ends_s.append(end_s)
                        if dev in self._positioner_device_names:
                            steps = self._coerce_positioner_step_list(
                                getattr(pe, "positioner_step_um", [])
                            )
                            steps.append(value)
                            pe.positioner_step_um = steps
                        elif dev in self._linestep_power_capable_devices:
                            pe.power_percent = max(0.0, min(100.0, value))
                previous_end_ms = start_ms + duration_ms
        self._refreshDwellDeadTimeLabel()

    def _deriveLocksFromSequenceRows(self):
        devices = set(self._visibleAdvancedProgramDevices())
        masters = set()
        targets = {}

        for rows in self._sequenceRowsByStep.values():
            for row in rows:
                row_devices = [
                    dev for dev in list(row.get("devices", []) or [])
                    if dev in devices
                ]
                if len(row_devices) >= 2:
                    masters.add(row_devices[0])

        for rows in self._sequenceRowsByStep.values():
            for row in rows:
                row_devices = [
                    dev for dev in list(row.get("devices", []) or [])
                    if dev in devices
                ]
                if len(row_devices) < 2:
                    continue
                master = row_devices[0]
                if master not in masters:
                    continue
                for follower in row_devices[1:]:
                    if follower in masters:
                        continue
                    targets.setdefault(follower, master)

        self._advanced_lock_master = {dev: dev in masters for dev in devices}
        self._advanced_lock_target = targets
        self._cleanupLockState()
        self._refreshLockControlsFromModel()

    def _buildSequenceRowsFromTimingWindows(self):
        devices = self._visibleAdvancedProgramDevices()
        lock_groups = self._advancedLockGroups()
        rows_by_step = {}

        for step in range(self.getNumLineSteps()):
            events = []
            used_devices = set()

            for group in lock_groups:
                group_devices = [dev for dev in group if dev in devices]
                if not group_devices:
                    continue

                source = None
                for dev in group_devices:
                    if self._pulseEditorHasTiming(dev, step):
                        source = dev
                        break
                if source is None:
                    continue

                source_pe = self._getPulseEditor(source, step)
                for idx, start_s in enumerate(list(source_pe.starts_s or [])):
                    if idx >= len(source_pe.ends_s or []):
                        continue
                    end_s = float(source_pe.ends_s[idx])
                    if end_s <= float(start_s):
                        continue
                    event_devices = [
                        dev for dev in group_devices
                        if self._pulseEditorHasTiming(dev, step)
                    ]
                    events.append({
                        "start_s": float(start_s),
                        "end_s": end_s,
                        "devices": event_devices,
                        "value": self._sequenceValueForDevices(event_devices, step, idx),
                    })
                used_devices.update(group_devices)

            for dev in devices:
                if dev in used_devices or not self._pulseEditorHasTiming(dev, step):
                    continue
                pe = self._getPulseEditor(dev, step)
                for idx, start_s in enumerate(list(pe.starts_s or [])):
                    if idx >= len(pe.ends_s or []):
                        continue
                    end_s = float(pe.ends_s[idx])
                    if end_s <= float(start_s):
                        continue
                    events.append({
                        "start_s": float(start_s),
                        "end_s": end_s,
                        "devices": [dev],
                        "value": self._sequenceValueForDevices([dev], step, idx),
                    })

            merged = {}
            for event in events:
                key = (round(event["start_s"], 9), round(event["end_s"], 9))
                if key not in merged:
                    merged[key] = {
                        "start_s": event["start_s"],
                        "end_s": event["end_s"],
                        "devices": [],
                        "value": event["value"],
                    }
                old_kind = self._sequenceValueKind(merged[key]["devices"])
                for dev in event["devices"]:
                    if dev not in merged[key]["devices"]:
                        merged[key]["devices"].append(dev)
                new_kind = self._sequenceValueKind(merged[key]["devices"])
                event_kind = self._sequenceValueKind(event["devices"])
                if old_kind is None and new_kind is not None and event_kind is not None:
                    merged[key]["value"] = event["value"]
                elif new_kind is None:
                    merged[key]["value"] = self._sequenceDefaultValue(merged[key]["devices"])

            ordered_events = sorted(
                merged.values(),
                key=lambda event: (event["start_s"], event["end_s"])
            )
            rows = []
            previous_end_ms = 0.0
            for idx, event in enumerate(ordered_events):
                start_ms = float(event["start_s"]) * 1000.0
                offset_ms = start_ms - previous_end_ms
                duration_ms = max(0.0, (event["end_s"] - event["start_s"]) * 1000.0)
                rows.append({
                    "devices": list(event["devices"]),
                    "offset_ms": offset_ms,
                    "duration_ms": duration_ms,
                    "value": event["value"],
                })
                previous_end_ms = start_ms + duration_ms
            rows_by_step[step] = rows

        self._sequenceRowsByStep = rows_by_step
        self._refreshSequenceTableFromModel()

    def _advancedLockGroups(self):
        devices = self._visibleAdvancedProgramDevices()
        groups = []
        grouped = set()
        for master in devices:
            if not self._advanced_lock_master.get(master, False):
                continue
            followers = [
                dev for dev, target in self._advanced_lock_target.items()
                if target == master and dev in devices
            ]
            group = [master] + followers
            groups.append(group)
            grouped.update(group)
        return groups

    def _pulseEditorHasTiming(self, deviceName, stepIdx):
        pe = self._getPulseEditor(deviceName, stepIdx)
        return bool(pe.starts_s and pe.ends_s)

    def _sequenceValueForDevices(self, devices, stepIdx, pulseIdx):
        for dev in list(devices or []):
            pe = self._getPulseEditor(dev, stepIdx)
            if dev in self._positioner_device_names:
                steps = self._coerce_positioner_step_list(
                    getattr(pe, "positioner_step_um", [])
                )
                if pulseIdx < len(steps):
                    return float(steps[pulseIdx])
                return self._sequenceDefaultValue([dev])
            if dev in self._linestep_power_capable_devices:
                return float(getattr(pe, "power_percent", 100.0))
        return self._sequenceDefaultValue(devices)

    def _sequenceValueKind(self, devices):
        devices = set(devices or [])
        if devices.intersection(self._positioner_device_names):
            return "positioner"
        if devices.intersection(self._linestep_power_capable_devices):
            return "power"
        return None

    def _sequenceDefaultValue(self, devices):
        kind = self._sequenceValueKind(devices)
        if kind == "positioner":
            return 0.1
        if kind == "power":
            return 100.0
        return 0.0

    def _sequenceRowUsesValue(self, devices):
        return self._sequenceValueKind(devices) is not None

    def _sequenceValueSuffix(self, devices):
        kind = self._sequenceValueKind(devices)
        if kind == "positioner":
            return " um"
        if kind == "power":
            return " %"
        return ""

    def _cleanupLockState(self):
        devices = set(self._visibleAdvancedProgramDevices())
        self._advanced_lock_master = {
            dev: bool(self._advanced_lock_master.get(dev, False))
            for dev in devices
        }

        cleaned_targets = {}
        for dev, target in self._advanced_lock_target.items():
            if dev not in devices or target not in devices or dev == target:
                continue
            if self._advanced_lock_master.get(dev, False):
                continue
            if not self._advanced_lock_master.get(target, False):
                continue
            cleaned_targets[dev] = target
        self._advanced_lock_target = cleaned_targets

    def _refreshLockControlsFromModel(self):
        if not hasattr(self, "_pulseMasterBox"):
            return
        if self._pulseSelectDevice.count() == 0:
            return

        self._cleanupLockState()
        dev = self._pulseSelectDevice.currentText()
        is_master = bool(self._advanced_lock_master.get(dev, False))
        target = self._advanced_lock_target.get(dev, None)
        master_devices = [
            name for name, enabled in self._advanced_lock_master.items()
            if enabled and name != dev
        ]

        self._updatingLockControls = True
        try:
            self._pulseMasterBox.setChecked(is_master)
            self._pulseLockTarget.blockSignals(True)
            try:
                self._pulseLockTarget.clear()
                self._pulseLockTarget.addItems(master_devices)
                if target in master_devices:
                    self._pulseLockTarget.setCurrentIndex(master_devices.index(target))
                elif master_devices:
                    self._pulseLockTarget.setCurrentIndex(0)
            finally:
                self._pulseLockTarget.blockSignals(False)

            can_lock = (not is_master) and bool(master_devices)
            locked = (not is_master) and target in master_devices
            self._pulseLockBox.setChecked(locked)
            self._pulseLockBox.setEnabled(can_lock)
            self._pulseLockTarget.setEnabled(can_lock and locked)
        finally:
            self._updatingLockControls = False

    def _onPulseMasterChanged(self):
        if self._updatingLockControls:
            return
        dev = self._pulseSelectDevice.currentText()
        if not dev:
            return

        is_master = bool(self._pulseMasterBox.isChecked())
        self._advanced_lock_master[dev] = is_master
        if is_master:
            self._advanced_lock_target.pop(dev, None)
        else:
            self._advanced_lock_target = {
                follower: target
                for follower, target in self._advanced_lock_target.items()
                if target != dev
            }

        self._cleanupLockState()
        self._refreshLockControlsFromModel()
        self._syncPulseEditsFromModel()
        self.sigSignalParChanged.emit()

    def _onPulseLockChanged(self):
        if self._updatingLockControls:
            return
        dev = self._pulseSelectDevice.currentText()
        if not dev or self._advanced_lock_master.get(dev, False):
            return

        if self._pulseLockBox.isChecked() and self._pulseLockTarget.count() > 0:
            target = self._pulseLockTarget.currentText()
            if target and target != dev:
                self._advanced_lock_target[dev] = target
                self._copyTimingFromMasterToFollower(target, dev)
        else:
            self._advanced_lock_target.pop(dev, None)

        self._cleanupLockState()
        self._refreshLockControlsFromModel()
        self._syncPulseEditsFromModel()
        self.sigSignalParChanged.emit()

    def _onPulseLockTargetChanged(self):
        if self._updatingLockControls or not self._pulseLockBox.isChecked():
            return
        dev = self._pulseSelectDevice.currentText()
        target = self._pulseLockTarget.currentText()
        if not dev or not target or dev == target:
            return

        self._advanced_lock_target[dev] = target
        self._copyTimingFromMasterToFollower(target, dev)
        self._cleanupLockState()
        self._syncPulseEditsFromModel()
        self.sigSignalParChanged.emit()

    def _copyTimingFromMasterToFollower(self, master, follower, stepIdx=None):
        if not master or not follower or master == follower:
            return

        step_indices = [int(stepIdx)] if stepIdx is not None else range(self.getNumLineSteps())
        for s in step_indices:
            mpe = self._getPulseEditor(master, s)
            fpe = self._getPulseEditor(follower, s)
            fpe.starts_s = list(mpe.starts_s or [])
            fpe.ends_s = list(mpe.ends_s or [])
            if master in self._positioner_device_names and follower in self._positioner_device_names:
                fpe.positioner_step_um = self._coerce_positioner_step_list(
                    getattr(mpe, "positioner_step_um", [0.1])
                )

    def _propagateMasterTiming(self, master, stepIdx=None):
        if self._syncingLockedDevices:
            return
        if not self._advanced_lock_master.get(master, False):
            return

        self._syncingLockedDevices = True
        try:
            for follower, target in list(self._advanced_lock_target.items()):
                if target == master:
                    self._copyTimingFromMasterToFollower(master, follower, stepIdx=stepIdx)
        finally:
            self._syncingLockedDevices = False

    def _getPulseEditor(self, deviceName: str, stepIdx: int) -> "PulseEditor":
        stepIdx = int(stepIdx)
        if stepIdx < 0:
            stepIdx = 0
        if deviceName not in self.ttl_pulses:
            self.ttl_pulses[deviceName] = []
        if stepIdx >= len(self.ttl_pulses[deviceName]):
            # Extend if needed
            need = stepIdx + 1 - len(self.ttl_pulses[deviceName])
            self.ttl_pulses[deviceName].extend([PulseEditor() for _ in range(need)])
        return self.ttl_pulses[deviceName][stepIdx]

    def _syncPulseEditsFromModel(self):
        if not self.isadvancedOptionsMode():
            return
        if self._pulseSelectDevice.count() == 0:
            return
        if self.getAdvancedProgramMode() == "sequence":
            self._refreshAdvancedProgramMode()
            self._refreshSequenceTableFromModel()
            self._refreshSequenceButtonState()
            self._refreshDwellDeadTimeLabel()
            return

        dev = self._pulseSelectDevice.currentText()
        step0 = int(self._pulseSelectStep.value()) - 1  # UI is 1-based
        lock_target = self._advanced_lock_target.get(dev, None)
        if lock_target:
            self._copyTimingFromMasterToFollower(lock_target, dev, stepIdx=step0)
        pe = self._getPulseEditor(dev, step0)
        self._refreshLockControlsFromModel()

        # Show/hide power editor depending on capability of selected device
        is_positioner = dev in self._positioner_device_names
        is_locked_follower = lock_target is not None
        power_ok = not is_positioner and dev in self._linestep_power_capable_devices
        self._pulseEndLabel.setVisible(True)
        self._pulseEndEdit.setVisible(True)
        self._pulseEndLabel.setText("End(s) (ms, comma-separated):")
        self._positionerStepUmLabel.setVisible(is_positioner)
        self._positionerStepUmEdit.setVisible(is_positioner)
        self._analogLevelLabel.setVisible(power_ok)
        self._analogLevelEdit.setVisible(power_ok)
        self._pulseStartEdit.setEnabled(not is_locked_follower)
        self._pulseEndEdit.setEnabled(not is_locked_follower)
        self._positionerStepUmEdit.setEnabled(is_positioner and not is_locked_follower)

        self._updatingPulseEdits = True
        try:
            self._analogLevelLabel.blockSignals(True)
            try:
                self._analogLevelLabel.setChecked(self.isLinestepPowerEnabled(dev))
            finally:
                self._analogLevelLabel.blockSignals(False)
            # show in ms
            self._pulseStartEdit.setText(", ".join([str(round(s * 1000.0, 4)) for s in pe.starts_s]))
            self._pulseEndEdit.setText(", ".join([str(round(s * 1000.0, 4)) for s in pe.ends_s]))
            if is_positioner:
                steps_um = self._coerce_positioner_step_list(getattr(pe, "positioner_step_um", [0.1]))
                self._positionerStepUmEdit.setText(", ".join([str(round(v, 3)) for v in steps_um]))

            # per-linestep power (percent)
            self._analogLevelEdit.setValue(int(round(float(getattr(pe, "power_percent", 100.0)))))
        finally:
            self._updatingPulseEdits = False
        self._refreshAnalogPowerControlState(power_ok)
        self._refreshDwellDeadTimeLabel()

    def _refreshAnalogPowerControlState(self, power_ok=None):
        dev = self._pulseSelectDevice.currentText()
        if power_ok is None:
            power_ok = (
                dev not in self._positioner_device_names
                and dev in self._linestep_power_capable_devices
            )
        modulation_enabled = bool(power_ok and self.isLinestepPowerEnabled(dev))
        self._analogLevelEdit.setEnabled(modulation_enabled)
        # Keep the checkbox clickable while making its text read visually like
        # a disabled label when modulation is opted out.
        self._analogLevelLabel.setStyleSheet(
            "" if modulation_enabled else "QCheckBox { color: palette(mid); }"
        )

    def _onLinestepPowerEnabledChanged(self, checked):
        if self._updatingPulseEdits:
            return
        dev = self._pulseSelectDevice.currentText()
        if not dev or dev not in self._linestep_power_capable_devices:
            return
        self._linestep_power_enabled[dev] = bool(checked)
        self._refreshAnalogPowerControlState(power_ok=True)
        self.sigSignalParChanged.emit()

    def _onPulseEditsChanged(self):
        if self._updatingPulseEdits:
            return
        if not self.isadvancedOptionsMode():
            return

        dev = self._pulseSelectDevice.currentText()
        step0 = int(self._pulseSelectStep.value()) - 1
        pe = self._getPulseEditor(dev, step0)

        is_positioner = dev in self._positioner_device_names
        is_locked_follower = dev in self._advanced_lock_target
        try:
            starts_ms = self._parse_float_list_ms(self._pulseStartEdit.text())
            ends_ms = self._parse_float_list_ms(self._pulseEndEdit.text())
            if is_positioner:
                positioner_steps = self._parse_float_list(self._positionerStepUmEdit.text())
            else:
                positioner_steps = []
        except ValueError:
            return

        if not is_locked_follower:
            if is_positioner:
                pe.starts_s = [v / 1000.0 for v in starts_ms]
                pe.ends_s = [v / 1000.0 for v in ends_ms]
            elif not starts_ms and not ends_ms:
                pe.starts_s = []
                pe.ends_s = []
            else:
                pe.starts_s = [v / 1000.0 for v in starts_ms]
                pe.ends_s = [v / 1000.0 for v in ends_ms]

            if is_positioner:
                pe.positioner_step_um = positioner_steps

        if not is_positioner:
            pe.power_percent = float(self._analogLevelEdit.value())

        self._propagateMasterTiming(dev, stepIdx=step0)
        self._refreshDwellDeadTimeLabel()
        self.sigSignalParChanged.emit()

    def getTTLIncluded(self, deviceName):
        row = self.ttl_line_steps.get(deviceName, None)
        if row is None:
            return False
        return any(cb.isChecked() for cb in row.checkboxes)

    def unsetTTL(self, deviceName):
        row = self.ttl_line_steps.get(deviceName, None)
        if row is None:
            return
        for cb in row.checkboxes:
            cb.setChecked(False)

        # also clear stored pulses for that device (optional but sensible)
        if deviceName in self.ttl_pulses:
            for pe in self.ttl_pulses[deviceName]:
                pe.starts_s = []
                pe.ends_s = []
        self._refreshDwellDeadTimeLabel()

    def setScanMode(self):
        # If you have a scan/cont toggle, set it here.
        # Otherwise, keep as a no-op to satisfy abstract API.
        if hasattr(self, "scanRadio"):
            self.scanRadio.setChecked(True)

    def setLineStepEnabled(self, deviceName: str, stepIdx: int, enabled: bool) -> None:
        row = self.ttl_line_steps.get(deviceName)
        if row is None:
            return
        if 0 <= stepIdx < len(row.checkboxes):
            row.checkboxes[stepIdx].setChecked(bool(enabled))

    def setPulseTimes(self, deviceName: str, stepIdx: int, starts_s, ends_s) -> None:
        pe = self._getPulseEditor(deviceName, stepIdx)
        pe.starts_s = list(starts_s or [])
        pe.ends_s = list(ends_s or [])
        self._refreshDwellDeadTimeLabel()

    @staticmethod
    def _parse_float_list_ms(txt: str):
        return ScanWidgetAdvanced._parse_float_list(txt)

    @staticmethod
    def _parse_float_list(txt: str):
        txt = (txt or "").strip()
        if not txt:
            return []
        parts = [p.strip() for p in txt.split(",")]
        out = []
        for p in parts:
            if not p:
                continue
            out.append(float(p))
        return out

    @staticmethod
    def _coerce_positioner_step_list(value):
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            return [float(v) for v in value]
        return [float(value)]


class PulseEditor:
    """Stores intra-pixel pulses for one (device, linestep). Times are seconds."""
    def __init__(self):
        self.starts_s = []
        self.ends_s = []
        self.power_percent = 100.0  # constant within line, used for AO-capable lasers
        self.positioner_step_um = [0.1]


class ScanLineWidget(QWidget):
    """
    N checkboxes representing if a device is on during which of the N line steps.
    """
    line_steps_changed = Signal()

    def __init__(self, parent=None, initial_count=1):
        super().__init__(parent)
        self.layout = QtWidgets.QHBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(4)
        self.checkboxes = []
        for _ in range(initial_count):
            self._add_checkbox()

    def _add_checkbox(self, checked=True):
        cb = QCheckBox()
        cb.setChecked(bool(checked))
        cb.toggled.connect(self.line_steps_changed)
        self.checkboxes.append(cb)
        self.layout.addWidget(cb)

    def n_checkboxes_changed(self, n_total: int):
        n_total = int(n_total)
        # grow
        while len(self.checkboxes) < n_total:
            # copy last state as convenience
            cb = QCheckBox()
            if len(self.checkboxes) > 0 and self.checkboxes[-1].isChecked():
                cb.setChecked(True)
            cb.toggled.connect(self.line_steps_changed)
            self.checkboxes.append(cb)
            self.layout.addWidget(cb)
        # shrink
        while len(self.checkboxes) > n_total:
            cb = self.checkboxes.pop()
            self.layout.removeWidget(cb)
            cb.setParent(None)
            cb.deleteLater()


class PersistentCheckableMenu(QtWidgets.QMenu):
    """Keep the menu open while checkable actions are toggled."""

    def mouseReleaseEvent(self, event):
        action = self.actionAt(event.pos())
        if (
            action is not None
            and action.isEnabled()
            and action.isCheckable()
            and event.button() == QtCore.Qt.LeftButton
        ):
            action.setChecked(not action.isChecked())
            event.accept()
            return

        super().mouseReleaseEvent(event)


class GraphFrame(pg.GraphicsLayoutWidget):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plot = self.addPlot(row=1, col=0)
