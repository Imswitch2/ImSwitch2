"""The Lifetime widget: FLIM, tau-STED and the card's signals in one panel.

Layout (see the Lifetime 2.0 plan, section 5): a detector picker and a mode
switch on top; the aggregated decay of the last ready frame, always
visible; a settings group shared by the FLIM and Tau STED modes; a mode
panel; a status strip with the card's live rates; and a footer with Run
once / Live / Stop, the software accumulate count, a name and Save.

The widget holds no device logic: every control emits a signal the
``LifetimeController`` acts on, and every display is fed by it. ``FLIMHist``,
the panel's old key, is renamed to ``Lifetime`` when a setup file loads.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from .basewidgets import Widget

MODES = ('FLIM', 'Gated STED', 'Tau STED', 'Signals')
GATE_REFERENCES = ('peak', 'absolute')
#: Gate colours, by row: the decay regions and the viewer layers share them.
GATE_COLOURS = ((255, 90, 90), (90, 160, 255), (90, 210, 120), (240, 190, 60),
                (200, 110, 230), (90, 220, 220))
GATE_COLORMAPS = ('red', 'blue', 'green', 'yellow', 'magenta', 'cyan')
FIT_METHODS = ('moment', 'phasor', 'exp1')
KEEP_HISTOGRAMS_TOOLTIP = (
    'Keep the per-pixel TCSPC histograms (the cube) of the last Run once / Live\n'
    'scan in RAM, for every time-resolved detector that takes part, so Save\n'
    'writes them too (HDF5 time_resolved/cube_counts). Each Run replaces them;\n'
    'unticking frees them. Only the runs of this panel: a scan started from\n'
    'the Scan panel is not kept (that would need a product session left armed).')
#: "Show all detectors": a colour-blind-friendly cycle (Okabe-Ito) for the
#: detectors that have no usable default colormap, and the pen colour of the
#: simple colormap names a detector may carry (``detectorsManager[name].colormap``).
OVERLAY_CYCLE = ((230, 159, 0), (86, 180, 233), (0, 158, 115), (240, 228, 66),
                 (0, 114, 178), (213, 94, 0), (204, 121, 167), (120, 120, 120))
OVERLAY_COLORMAP_PENS = {'green': (0, 158, 115), 'red': (213, 94, 0), 'blue': (0, 114, 178),
                         'cyan': (86, 180, 233), 'magenta': (204, 121, 167),
                         'yellow': (240, 228, 66)}


def overlayColours(colormaps: dict) -> dict:
    """``{detector: (r, g, b)}`` for "Show all detectors", from ``{detector:
    colormap name or None}`` in the combo's order: a detector whose colormap is
    one of ``OVERLAY_COLORMAP_PENS`` (and not already taken by an earlier one)
    gets that colour, the others the first free colour of ``OVERLAY_CYCLE``
    from their own position on. Depends on the setup only, never on which
    detector is selected."""
    colours, taken = {}, set()
    for name, colormap in colormaps.items():
        pen = OVERLAY_COLORMAP_PENS.get(colormap.strip().lower()) if isinstance(colormap, str) else None
        if pen is not None and pen not in taken:
            colours[name] = pen
            taken.add(pen)
    for index, name in enumerate(colormaps):
        if name in colours:
            continue
        for step in range(len(OVERLAY_CYCLE)):
            pen = OVERLAY_CYCLE[(index + step) % len(OVERLAY_CYCLE)]
            if pen not in taken:
                break
        colours[name] = pen
        taken.add(pen)
    return colours


#: What the panel shows of a frame; the first is the default: the photons
#: (the intensity image), which every frame has, before the lifetime a fit
#: makes of them.
DISPLAYS = (('intensity', 'Intensity image'), ('lifetime', 'Lifetime image'),
            ('overlay', 'Intensity-weighted lifetime overlay'), ('none', 'No layer'))
#: The fields of the settings group, in the order they are laid out, with
#: their detector parameter (None: widget-only) and spin-box setup.
SETTING_FIELDS = (
    # key, label, detector parameter, (min, max, step, decimals, suffix)
    ('fit_method', 'Fit', 'fit_method', None),
    ('min_counts', 'Min counts / px', 'min_counts_per_pixel', (1, 1_000_000, 1, 0, '')),
    ('rep_rate_mhz', 'Rep rate', 'laser_rep_rate_mhz', (0.001, 10_000.0, 0.1, 4, ' MHz')),
    ('binwidth_ps', 'Bin width', 'binwidth_ps', (1, 1_000_000, 1, 0, ' ps')),
    ('n_bins', 'Bins', 'n_bins', (1, 1_000_000, 1, 0, '')),
    ('t0_ps', 't0', 't0_ps', (-10_000_000, 10_000_000, 10, 0, ' ps')),
    ('background_hz', 'Background', 'background_rate_hz', (0.0, 1e9, 100.0, 0, ' Hz')),
    ('tau_min_ns', 'Colour range min', None, (0.0, 1000.0, 0.1, 2, ' ns')),
    ('tau_max_ns', 'Colour range max', None, (0.0, 1000.0, 0.1, 2, ' ns')),
)


class LifetimeWidget(Widget):
    """See the module docstring."""

    #: The mode the panel opens on.
    initialMode = 'FLIM'

    sigDetectorChanged = QtCore.Signal(str)
    sigShowAllToggled = QtCore.Signal(bool)  # "Show all detectors"
    sigModeChanged = QtCore.Signal(str)
    sigSettingChanged = QtCore.Signal(str, object)  # (key, value)
    sigDisplayChanged = QtCore.Signal(str)
    sigMeasureRepRate = QtCore.Signal()
    sigFindT0 = QtCore.Signal()
    sigRunOnce = QtCore.Signal()
    sigLiveToggled = QtCore.Signal(bool)
    sigStop = QtCore.Signal()
    sigSave = QtCore.Signal()
    #: "Keep histograms (per-pixel)": keep the last Run's per-pixel TCSPC
    #: histograms of every detector in RAM for Save.
    sigKeepHistogramsToggled = QtCore.Signal(bool)
    sigPileupMapToggled = QtCore.Signal(bool)
    sigTriggerLevelEdited = QtCore.Signal(str, float)  # (role, volts)
    sigGatesChanged = QtCore.Signal()
    sigPresetSelected = QtCore.Signal(str)  # (preset name)
    sigGateLayersToggled = QtCore.Signal(bool)
    sigRatioToggled = QtCore.Signal(bool)
    sigMeasureStedPulse = QtCore.Signal()
    sigFindLevel = QtCore.Signal(str)  # (role): find a trigger level for its input
    sigApplyLevel = QtCore.Signal(bool)  # the last found level; True = also keep it in the setup file
    sigCopyLevel = QtCore.Signal()  # the last found level's setup-file line, to the clipboard
    sigScopeSnapshot = QtCore.Signal()
    sigPreflight = QtCore.Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._roleRows = {}
        self._regions = []
        self._peakNs = None
        self._syncingGates = False
        self._detectorColours = {}
        self._overlayDecay = {}   # detector -> its decay curve ("Show all detectors")
        self._overlayHist = {}    # detector -> its lifetime-histogram curve
        self._overlaySelected = None
        self._legends = {}        # 'decay' / 'hist' -> LegendItem
        self._buildTop()
        self._buildDecay()
        self._buildSettings()
        self._buildModePanels()
        self._buildStatusAndFooter()

        vbox = QtWidgets.QVBoxLayout()
        self.setLayout(vbox)
        vbox.addLayout(self._topRow)
        vbox.addWidget(self._decayPlot, stretch=2)
        vbox.addWidget(self._decayInfo)
        vbox.addWidget(self._settingsGroup)
        vbox.addWidget(self._modeStack, stretch=2)
        vbox.addWidget(self._statusStrip)
        vbox.addLayout(self._footer)

        self.setMode(self.initialMode)
        self.setRunning(False)

    # ------------------------------------------------------------------ #
    # Building                                                             #
    # ------------------------------------------------------------------ #

    def _buildTop(self):
        self._topRow = QtWidgets.QHBoxLayout()
        self._topRow.addWidget(QtWidgets.QLabel('Detector'))
        self.detectorCombo = QtWidgets.QComboBox()
        self.detectorCombo.currentTextChanged.connect(self.sigDetectorChanged)
        self._topRow.addWidget(self.detectorCombo)
        # Only with more than one time-resolved detector (setDetectors).
        self.showAllCheck = QtWidgets.QCheckBox('Show all detectors')
        self.showAllCheck.setToolTip(
            'Draw the decay and the lifetime histogram of every time-resolved detector, '
            'one colour each; everything else stays on the selected detector')
        self.showAllCheck.setVisible(False)
        self.showAllCheck.toggled.connect(self._onShowAllToggled)
        self._topRow.addWidget(self.showAllCheck)
        self._topRow.addSpacing(12)
        self._topRow.addWidget(QtWidgets.QLabel('Mode:'))
        self.modeButtons = {}
        self._modeGroup = QtWidgets.QButtonGroup(self)
        for mode in MODES:
            button = QtWidgets.QRadioButton(mode)
            self.modeButtons[mode] = button
            self._modeGroup.addButton(button)
            self._topRow.addWidget(button)
            button.toggled.connect(lambda checked, m=mode: checked and self._onModeToggled(m))
        self._topRow.addStretch()

    def _buildDecay(self):
        self._decayPlot = pg.PlotWidget()
        self._decayPlot.setLabel('bottom', 'Arrival time (ns)')
        self._decayPlot.setLabel('left', 'Photons')
        self._decayPlot.showGrid(x=True, y=True, alpha=0.3)
        self._decayCurve = self._decayPlot.plot([], [], pen=pg.mkPen((70, 130, 180), width=1.5),
                                                stepMode=False)
        self._peakLine = pg.InfiniteLine(angle=90, movable=False,
                                         pen=pg.mkPen('r', width=1.2, style=QtCore.Qt.DashLine))
        self._backgroundLine = pg.InfiniteLine(angle=0, movable=False,
                                               pen=pg.mkPen((200, 200, 60), width=1.0,
                                                            style=QtCore.Qt.DotLine))
        self._stedLine = pg.InfiniteLine(angle=90, movable=False,
                                         pen=pg.mkPen((255, 140, 0), width=1.2,
                                                      style=QtCore.Qt.DashDotLine))
        for line in (self._peakLine, self._backgroundLine, self._stedLine):
            line.setVisible(False)
            self._decayPlot.addItem(line)
        self._decayInfo = QtWidgets.QLabel('decay: no frame yet')
        self._decayInfo.setStyleSheet('color: grey;')
        self.logCheck = QtWidgets.QCheckBox('log')
        self.logCheck.toggled.connect(self._onLogToggled)
        self._topRow.addWidget(self.logCheck)

    def _buildSettings(self):
        self._settingsGroup = QtWidgets.QGroupBox('Fit and display')
        grid = QtWidgets.QGridLayout()
        self._settingsGroup.setLayout(grid)
        self.settingFields = {}
        row = col = 0
        for key, label, _param, spec in SETTING_FIELDS:
            grid.addWidget(QtWidgets.QLabel(label), row, col)
            if spec is None:
                field = QtWidgets.QComboBox()
                field.addItems(FIT_METHODS)
                field.currentTextChanged.connect(lambda v, k=key: self.sigSettingChanged.emit(k, v))
            else:
                lo, hi, step, decimals, suffix = spec
                real = decimals or any(isinstance(v, float) for v in (lo, hi, step))
                field = QtWidgets.QDoubleSpinBox() if real else QtWidgets.QSpinBox()
                field.setRange(lo, hi)
                field.setSingleStep(step)
                if decimals:
                    field.setDecimals(decimals)
                if suffix:
                    field.setSuffix(suffix)
                field.setKeyboardTracking(False)
                field.valueChanged.connect(lambda v, k=key: self.sigSettingChanged.emit(k, v))
            self.settingFields[key] = field
            grid.addWidget(field, row, col + 1)
            col += 2
            if col >= 6:
                row, col = row + 1, 0
        self.measureRepRateButton = QtWidgets.QPushButton('Measure rep rate', icon=instrumentIcon('measure'))
        self.measureRepRateButton.setToolTip('The laser sync, divided and unfiltered, inside a '
                                             'calibration transaction (tutorial 04)')
        self.measureRepRateButton.clicked.connect(self.sigMeasureRepRate)
        self.findT0Button = QtWidgets.QPushButton('Find t0 from decay', icon=instrumentIcon('fit'))
        self.findT0Button.setToolTip('Move t0 by where the last decay peaks')
        self.findT0Button.clicked.connect(self.sigFindT0)
        if col >= 6:
            row, col = row + 1, 0
        grid.addWidget(self.measureRepRateButton, row + 1, 0, 1, 2)
        grid.addWidget(self.findT0Button, row + 1, 2, 1, 2)
        grid.addWidget(QtWidgets.QLabel('Show'), row + 1, 4)
        self.displayCombo = QtWidgets.QComboBox()
        for key, label in DISPLAYS:
            self.displayCombo.addItem(label, userData=key)
        self.displayCombo.currentIndexChanged.connect(
            lambda _i: self.sigDisplayChanged.emit(self.getDisplay()))
        grid.addWidget(self.displayCombo, row + 1, 5)

    def _buildModePanels(self):
        self._modeStack = QtWidgets.QStackedWidget()
        # FLIM: the per-pixel lifetime distribution and the phasor readout.
        flim = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(flim)
        self._histPlot = pg.PlotWidget()
        self._histPlot.setLabel('bottom', 'Lifetime (ns)')
        self._histPlot.setLabel('left', 'Pixels')
        self._histBars = pg.BarGraphItem(x=[], height=[], width=0.1,
                                         brush=pg.mkBrush(70, 130, 180, 200), pen=pg.mkPen(None))
        self._histPlot.addItem(self._histBars)
        self._histMean = pg.InfiniteLine(angle=90, movable=False,
                                         pen=pg.mkPen('r', width=1.5, style=QtCore.Qt.DashLine))
        self._histMean.setVisible(False)
        self._histPlot.addItem(self._histMean)
        layout.addWidget(self._histPlot, stretch=1)
        controls = QtWidgets.QHBoxLayout()
        controls.addWidget(QtWidgets.QLabel('Bins'))
        self.histBinsSpin = QtWidgets.QSpinBox()
        self.histBinsSpin.setRange(2, 1000)
        self.histBinsSpin.setValue(50)
        controls.addWidget(self.histBinsSpin)
        self.accumulateHistCheck = QtWidgets.QCheckBox('Pool scans')
        self.accumulateHistCheck.setToolTip('Pool the final lifetimes of every scan since ticked')
        controls.addWidget(self.accumulateHistCheck)
        controls.addStretch()
        self.phasorLabel = QtWidgets.QLabel('phasor (g, s): —')
        controls.addWidget(self.phasorLabel)
        layout.addLayout(controls)
        self.histStatLabel = QtWidgets.QLabel('Valid pixels: —   Mean: — ns')
        self.histStatLabel.setStyleSheet('color: grey;')
        layout.addWidget(self.histStatLabel)
        self._modeStack.addWidget(flim)

        self._modeStack.addWidget(self._buildGatedPanel())

        # Tau STED: lifetime against intensity per pixel, the pile-up map.
        tau = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tau)
        self._scatterPlot = pg.PlotWidget()
        self._scatterPlot.setLabel('bottom', 'Intensity (photons)')
        self._scatterPlot.setLabel('left', 'Lifetime (ns)')
        self._scatter = pg.ScatterPlotItem(size=3, pen=pg.mkPen(None),
                                           brush=pg.mkBrush(70, 130, 180, 120))
        self._scatterPlot.addItem(self._scatter)
        layout.addWidget(self._scatterPlot, stretch=1)
        controls = QtWidgets.QHBoxLayout()
        self.pileupMapCheck = QtWidgets.QCheckBox('Pile-up map layer')
        self.pileupMapCheck.setToolTip('Photons per excitation pulse, per pixel; red above 10 %')
        self.pileupMapCheck.toggled.connect(self.sigPileupMapToggled)
        controls.addWidget(self.pileupMapCheck)
        controls.addStretch()
        self.tauStatLabel = QtWidgets.QLabel('τ: —')
        controls.addWidget(self.tauStatLabel)
        layout.addLayout(controls)
        self._modeStack.addWidget(tau)

        # Signals: the card, live.
        signals = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(signals)
        self.ratesTable = QtWidgets.QTableWidget(0, 5)
        self.ratesTable.setHorizontalHeaderLabels(['input', 'rate', 'trigger (V)', '', 'check'])
        self.ratesTable.horizontalHeader().setStretchLastSection(True)
        self.ratesTable.verticalHeader().setVisible(False)
        self.ratesTable.setMaximumHeight(190)
        layout.addWidget(self.ratesTable)
        self.signalsInfo = QtWidgets.QLabel('direction: —   filter: —   overflows: —')
        layout.addWidget(self.signalsInfo)
        buttons = QtWidgets.QHBoxLayout()
        self.sweepRoleCombo = QtWidgets.QComboBox()
        buttons.addWidget(self.sweepRoleCombo)
        self.sweepButton = QtWidgets.QPushButton('Find level', icon=instrumentIcon('sweep'))
        self.sweepButton.setToolTip(
            'Sweep the input\'s trigger level, from the noise to the input\'s range, and '
            'find the middle of the plateau. Nothing is changed until you apply it.')
        self.sweepButton.clicked.connect(lambda: self.sigFindLevel.emit(self.sweepRoleCombo.currentText()))
        buttons.addWidget(self.sweepButton)
        self.scopeButton = QtWidgets.QPushButton('Scope snapshot', icon=instrumentIcon('camera'))
        self.scopeButton.clicked.connect(self.sigScopeSnapshot)
        buttons.addWidget(self.scopeButton)
        self.preflightButton = QtWidgets.QPushButton('Pre-flight', icon=instrumentIcon('checklist'))
        self.preflightButton.clicked.connect(self.sigPreflight)
        buttons.addWidget(self.preflightButton)
        buttons.addStretch()
        layout.addLayout(buttons)
        # The last level found: what it is, and what may be done with it.
        self.levelResultLabel = QtWidgets.QLabel('')
        self.levelResultLabel.setWordWrap(True)
        layout.addWidget(self.levelResultLabel)
        levelButtons = QtWidgets.QHBoxLayout()
        self.applyLevelButton = QtWidgets.QPushButton('Apply')
        self.applyLevelButton.setToolTip('Set the found level on the card (until restart)')
        self.applyLevelButton.clicked.connect(lambda: self.sigApplyLevel.emit(False))
        self.keepLevelButton = QtWidgets.QPushButton('Apply and keep in setup file')
        self.keepLevelButton.setToolTip(
            'Set the found level on the card and write it into the timeTagger block of '
            'the active setup file, so it holds after a restart')
        self.keepLevelButton.clicked.connect(lambda: self.sigApplyLevel.emit(True))
        self.copyLevelButton = QtWidgets.QPushButton('Copy setup line')
        self.copyLevelButton.setToolTip('Copy the timeTagger block line for this level')
        self.copyLevelButton.clicked.connect(self.sigCopyLevel)
        for button in (self.applyLevelButton, self.keepLevelButton, self.copyLevelButton):
            button.setEnabled(False)
            levelButtons.addWidget(button)
        levelButtons.addStretch()
        layout.addLayout(levelButtons)
        self.signalsText = QtWidgets.QPlainTextEdit()
        self.signalsText.setReadOnly(True)
        self.signalsText.setPlaceholderText('Sweep, scope and pre-flight results appear here.')
        layout.addWidget(self.signalsText, stretch=1)
        self._modeStack.addWidget(signals)

    def _buildGatedPanel(self):
        panel = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(panel)
        self.gateTable = QtWidgets.QTableWidget(0, 5)
        self.gateTable.setHorizontalHeaderLabels(['gate', 'from (ns)', 'to (ns)', 'ref', ''])
        self.gateTable.horizontalHeader().setStretchLastSection(True)
        self.gateTable.verticalHeader().setVisible(False)
        self.gateTable.setMaximumHeight(170)
        self.gateTable.itemChanged.connect(self._onGateItemChanged)
        layout.addWidget(self.gateTable)
        row = QtWidgets.QHBoxLayout()
        self.addGateButton = QtWidgets.QPushButton('+')
        self.addGateButton.setFixedWidth(28)
        self.addGateButton.clicked.connect(self._onAddGate)
        self.removeGateButton = QtWidgets.QPushButton('−')
        self.removeGateButton.setFixedWidth(28)
        self.removeGateButton.clicked.connect(self._onRemoveGate)
        row.addWidget(self.addGateButton)
        row.addWidget(self.removeGateButton)
        row.addWidget(QtWidgets.QLabel('presets'))
        self.presetCombo = QtWidgets.QComboBox()
        self.presetCombo.setMinimumWidth(140)
        row.addWidget(self.presetCombo)
        self.loadPresetButton = QtWidgets.QPushButton('Load', icon=instrumentIcon('open-folder'))
        self.loadPresetButton.clicked.connect(
            lambda: self.sigPresetSelected.emit(self.presetCombo.currentText()))
        row.addWidget(self.loadPresetButton)
        row.addStretch()
        self.measureStedButton = QtWidgets.QPushButton('Measure STED pulse', icon=instrumentIcon('sweep'))
        self.measureStedButton.setToolTip('The STED photodiode against the laser sync: a dashed '
                                          'marker on the decay (needs the sted_pulse role)')
        self.measureStedButton.clicked.connect(self.sigMeasureStedPulse)
        row.addWidget(self.measureStedButton)
        layout.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.gateLayersCheck = QtWidgets.QCheckBox('Gate layers in viewer')
        self.gateLayersCheck.setChecked(True)
        self.gateLayersCheck.toggled.connect(self.sigGateLayersToggled)
        row.addWidget(self.gateLayersCheck)
        self.ratioCheck = QtWidgets.QCheckBox('Ratio layer (last / first gate)')
        self.ratioCheck.toggled.connect(self.sigRatioToggled)
        row.addWidget(self.ratioCheck)
        row.addStretch()
        layout.addLayout(row)
        self.gateStatusLabel = QtWidgets.QLabel('Gates apply on the next Run; the decay regions '
                                                'can be dragged.')
        self.gateStatusLabel.setStyleSheet('color: grey;')
        layout.addWidget(self.gateStatusLabel)
        layout.addStretch()
        return panel

    def _buildStatusAndFooter(self):
        self._statusStrip = QtWidgets.QLabel('● no card')
        self._statusStrip.setStyleSheet('color: grey;')
        self._footer = QtWidgets.QHBoxLayout()
        self.runButton = QtWidgets.QPushButton('Run once', icon=instrumentIcon('play'))
        self.runButton.clicked.connect(self.sigRunOnce)
        self.liveButton = QtWidgets.QPushButton('Live ▶')
        self.liveButton.setCheckable(True)
        self.liveButton.toggled.connect(self.sigLiveToggled)
        self.stopButton = QtWidgets.QPushButton('Stop', icon=instrumentIcon('stop'))
        self.stopButton.setProperty('scanAction', 'stop')
        self.stopButton.clicked.connect(self.sigStop)
        for button in (self.runButton, self.liveButton, self.stopButton):
            self._footer.addWidget(button)
        self._footer.addSpacing(8)
        self._footer.addWidget(QtWidgets.QLabel('accumulate'))
        self.accumulateSpin = QtWidgets.QSpinBox()
        self.accumulateSpin.setRange(1, 1000)
        self.accumulateSpin.setValue(1)
        self.accumulateSpin.setToolTip('Scans summed per Run once / per Live frame')
        self._footer.addWidget(self.accumulateSpin)
        self._footer.addWidget(QtWidgets.QLabel('scans   name'))
        self.nameEdit = QtWidgets.QLineEdit('lifetime')
        self.nameEdit.setMaximumWidth(160)
        self._footer.addWidget(self.nameEdit)
        self.saveButton = QtWidgets.QPushButton('Save', icon=instrumentIcon('save'))
        self.saveButton.setToolTip("Save the last products into the Recording widget's folder")
        self.saveButton.clicked.connect(self.sigSave)
        self._footer.addWidget(self.saveButton)
        self.keepHistogramsCheck = QtWidgets.QCheckBox('Keep histograms (per-pixel)')
        self.keepHistogramsCheck.setChecked(False)
        self.keepHistogramsCheck.setToolTip(KEEP_HISTOGRAMS_TOOLTIP)
        self.keepHistogramsCheck.toggled.connect(self.sigKeepHistogramsToggled)
        self._footer.addWidget(self.keepHistogramsCheck)
        #: What the kept histograms hold ("histograms kept: 2 detectors, 12 MiB").
        self.keptStatusLabel = QtWidgets.QLabel('')
        self.keptStatusLabel.setStyleSheet('color: grey;')
        self._footer.addWidget(self.keptStatusLabel)
        self._footer.addStretch()
        self.footerStatus = QtWidgets.QLabel('')
        self.footerStatus.setStyleSheet('color: grey;')
        self._footer.addWidget(self.footerStatus)

    # ------------------------------------------------------------------ #
    # Mode, detectors, settings                                            #
    # ------------------------------------------------------------------ #

    def _onModeToggled(self, mode):
        self._applyMode(mode)
        self.sigModeChanged.emit(mode)

    def _applyMode(self, mode):
        self._modeStack.setCurrentIndex(MODES.index(mode))
        self._settingsGroup.setVisible(mode != 'Signals')
        # The gate regions belong to the Gated STED view.
        for region in self._regions:
            region.setVisible(mode == 'Gated STED')

    def setMode(self, mode: str):
        if mode not in MODES:
            mode = 'FLIM'
        self.modeButtons[mode].setChecked(True)
        self._applyMode(mode)

    def getMode(self) -> str:
        return next((m for m, b in self.modeButtons.items() if b.isChecked()), 'FLIM')

    def setDetectors(self, names, current=None):
        self.detectorCombo.blockSignals(True)
        self.detectorCombo.clear()
        self.detectorCombo.addItems(list(names))
        if current in names:
            self.detectorCombo.setCurrentText(current)
        self.detectorCombo.blockSignals(False)
        self.detectorCombo.setEnabled(len(names) > 1)
        self.showAllCheck.setVisible(len(names) > 1)

    def getDetector(self) -> str:
        return self.detectorCombo.currentText()

    def setSetting(self, key: str, value):
        field = self.settingFields[key]
        field.blockSignals(True)
        try:
            if isinstance(field, QtWidgets.QComboBox):
                field.setCurrentText(str(value))
            else:
                field.setValue(type(field.value())(value))
        finally:
            field.blockSignals(False)

    def getSetting(self, key: str):
        field = self.settingFields[key]
        return field.currentText() if isinstance(field, QtWidgets.QComboBox) else field.value()

    def getSettings(self) -> dict:
        return {key: self.getSetting(key) for key in self.settingFields}

    def getDisplay(self) -> str:
        return str(self.displayCombo.currentData() or 'intensity')

    def setDisplay(self, key: str):
        index = self.displayCombo.findData(key)
        if index >= 0:
            self.displayCombo.setCurrentIndex(index)

    def getColourRange(self):
        lo, hi = self.getSetting('tau_min_ns'), self.getSetting('tau_max_ns')
        return (lo, hi) if hi > lo else (0.0, max(1.0, hi))

    def _onLogToggled(self, enabled):
        self._decayPlot.setLogMode(x=False, y=bool(enabled))

    def setStopState(self, state, message=''):
        """The common Stop's stage on Stop (docs/gui.rst, "Stop")."""
        from imswitch.imcontrol.view.stop_button import showStopStateOn
        showStopStateOn(self.stopButton, state, message)

    def setRunning(self, running: bool, live: bool = False):
        self.runButton.setEnabled(not running)
        self.stopButton.setEnabled(running)
        self.saveButton.setEnabled(not running)
        self.accumulateSpin.setEnabled(not running)
        self.keepHistogramsCheck.setEnabled(not running)
        if not running and self.liveButton.isChecked():
            self.liveButton.blockSignals(True)
            self.liveButton.setChecked(False)
            self.liveButton.blockSignals(False)
        self.liveButton.setEnabled(not running or live)

    def setFooterStatus(self, text: str, error: bool = False):
        self.footerStatus.setText(text)
        self.footerStatus.setStyleSheet('color: #c33;' if error else 'color: grey;')

    def setKeepHistogramsHint(self, detail: str):
        """The checkbox's tooltip: what it does, then ``detail`` (the memory
        it costs for the current scan)."""
        self.keepHistogramsCheck.setToolTip(
            KEEP_HISTOGRAMS_TOOLTIP + (f'\n\n{detail}' if detail else ''))

    def setKeptStatus(self, text: str, error: bool = False):
        self.keptStatusLabel.setText(text)
        self.keptStatusLabel.setStyleSheet('color: #c33;' if error else 'color: grey;')

    def setStatusStrip(self, text: str, warn: bool = False):
        self._statusStrip.setText(text)
        self._statusStrip.setStyleSheet('color: #c60;' if warn else 'color: grey;')

    # ------------------------------------------------------------------ #
    # Displays                                                             #
    # ------------------------------------------------------------------ #

    def updateDecay(self, t_axis_ns, counts, *, peak_ns=None, background_per_bin=0.0,
                    direction='forward', tau_ns=0.0, sted_ns=None, binwidth_ps=None,
                    detector=None):
        t = np.asarray(t_axis_ns, dtype=float)
        c = np.asarray(counts, dtype=float)
        if t.size == 0 or c.size != t.size:
            self.clearDecay(detector)
            return
        shown = np.maximum(c, 0.5) if self.logCheck.isChecked() else c
        self._decayCurve.setData(t, shown)
        if detector is not None:
            self.updateOverlayDecay(detector, t, c)
        if peak_ns is not None:
            self._peakLine.setValue(float(peak_ns))
            self._peakNs = float(peak_ns)
            self._moveRegionsToPeak()
        self._peakLine.setVisible(peak_ns is not None)
        if background_per_bin > 0:
            self._backgroundLine.setValue(float(background_per_bin))
        self._backgroundLine.setVisible(background_per_bin > 0)
        if sted_ns is not None:
            self.setStedMarker(sted_ns)
        bins = f'{t.size}×{binwidth_ps:g} ps' if binwidth_ps else f'{t.size} bins'
        self._decayInfo.setText(
            f'{direction} · peak {peak_ns:.2f} ns · τ {tau_ns:.2f} ns · {int(c.sum()):,} photons '
            f'· {bins} · bg {background_per_bin:.3g}/bin'
            if peak_ns is not None else f'{direction} · {int(c.sum()):,} photons · {bins}')
        self._decayInfo.setStyleSheet('')

    def clearDecay(self, detector=None):
        """The decay plot's empty state: no curve, no markers, no frame yet."""
        self._decayCurve.setData([], [])
        for line in (self._peakLine, self._backgroundLine):
            line.setVisible(False)
        self._decayInfo.setText('decay: no frame yet')
        if detector is not None:
            self.updateOverlayDecay(detector, [], [])

    def updateLifetimeHistogram(self, lifetimes_ns, detector=None):
        values = np.asarray(lifetimes_ns, dtype=float).ravel()
        values = values[np.isfinite(values) & (values > 0)]
        lo, hi = self.getColourRange()
        if values.size == 0:
            self._histBars.setOpts(x=[], height=[], width=0.1)
            self._histMean.setVisible(False)
            self.histStatLabel.setText('Valid pixels: 0   Mean: — ns')
            if detector is not None:
                self.updateOverlayHistogram(detector, [])
            return
        counts, edges = np.histogram(values, bins=int(self.histBinsSpin.value()), range=(lo, hi))
        if detector is not None:
            self._setOverlayHist(detector, edges, counts)
        centres = 0.5 * (edges[:-1] + edges[1:])
        self._histBars.setOpts(x=centres, height=counts.astype(float), width=(edges[1] - edges[0]) * 0.85)
        self._histPlot.setXRange(lo, hi, padding=0.02)
        mean = float(values.mean())
        self._histMean.setValue(mean)
        self._histMean.setVisible(True)
        self.histStatLabel.setText(f'Valid pixels: {values.size}   Mean: {mean:.2f} ns')
        self.histStatLabel.setStyleSheet('')

    # "Show all detectors": one curve per detector on the decay and the
    # lifetime-histogram plots, each on its own time axis and in its own colour.

    def isShowAll(self) -> bool:
        return self.showAllCheck.isVisibleTo(self) and self.showAllCheck.isChecked()

    def setDetectorColours(self, colours: dict):
        """``{detector: (r, g, b)}`` (see ``overlayColours``)."""
        self._detectorColours = dict(colours)
        self._restyleOverlay()

    def setOverlaySelected(self, name):
        """The selected detector's curve is the thick one, drawn on top."""
        self._overlaySelected = name
        self._restyleOverlay()

    def overlayDetectors(self) -> list:
        """The detectors that have a curve on the decay plot now."""
        return list(self._overlayDecay)

    def overlayLegendNames(self) -> list:
        legend = self._legends.get('decay')
        return [] if legend is None else [label.text for _sample, label in legend.items]

    def overlayColour(self, name):
        return self._overlayColour(name)

    def _overlayColour(self, name):
        colour = self._detectorColours.get(name)
        return colour if colour is not None else OVERLAY_CYCLE[len(self._detectorColours) % len(OVERLAY_CYCLE)]

    def _overlayPen(self, name):
        selected = name == self._overlaySelected
        return pg.mkPen(self._overlayColour(name), width=3.0 if selected else 1.5)

    def _restyleOverlay(self):
        for curves in (self._overlayDecay, self._overlayHist):
            for name, curve in curves.items():
                curve.setPen(self._overlayPen(name))
                curve.setZValue(10 if name == self._overlaySelected else 0)
        for legend in self._legends.values():
            for sample, _label in legend.items:
                sample.update()

    def _legendFor(self, key, plot):
        legend = self._legends.get(key)
        if legend is None:
            legend = pg.LegendItem(offset=(-10, 10))
            legend.setParentItem(plot.getPlotItem().getViewBox())
            self._legends[key] = legend
        return legend

    def _overlayCurve(self, store, key, plot, name, **options):
        curve = store.get(name)
        if curve is None:
            # A step curve has one more x than y: empty is one edge and no count.
            empty = ([0.0], []) if options.get('stepMode') else ([], [])
            curve = pg.PlotCurveItem(*empty, pen=self._overlayPen(name), **options)
            curve.setZValue(10 if name == self._overlaySelected else 0)
            plot.addItem(curve)
            self._legendFor(key, plot).addItem(curve, name)
            store[name] = curve
        return curve

    def ensureOverlayCurves(self, names):
        """A (maybe empty) curve and legend entry per detector, in this order."""
        if not self.isShowAll():
            return
        for name in names:
            self._overlayCurve(self._overlayDecay, 'decay', self._decayPlot, name)
            self._overlayCurve(self._overlayHist, 'hist', self._histPlot, name, stepMode='center')

    def updateOverlayDecay(self, name, t_axis_ns, counts):
        """One detector's curve on the decay plot, on its own time axis (the
        arrays may differ in bin width and range from the other detectors').
        A no-op unless "Show all detectors" is on."""
        if not self.isShowAll():
            return
        t = np.asarray(t_axis_ns, dtype=float)
        c = np.asarray(counts, dtype=float)
        curve = self._overlayCurve(self._overlayDecay, 'decay', self._decayPlot, name)
        if t.size == 0 or c.size != t.size:
            curve.setData([], [])
            return
        curve.setData(t, np.maximum(c, 0.5) if self.logCheck.isChecked() else c)

    def updateOverlayHistogram(self, name, lifetimes_ns):
        """One detector's lifetime histogram as a step curve over the same bins
        as the selected one's. A no-op unless "Show all detectors" is on."""
        if not self.isShowAll():
            return
        values = np.asarray(lifetimes_ns, dtype=float).ravel()
        values = values[np.isfinite(values) & (values > 0)]
        if values.size == 0:
            self._overlayCurve(self._overlayHist, 'hist', self._histPlot, name,
                               stepMode='center').setData([0.0], [])
            return
        lo, hi = self.getColourRange()
        counts, edges = np.histogram(values, bins=int(self.histBinsSpin.value()), range=(lo, hi))
        self._setOverlayHist(name, edges, counts)

    def _setOverlayHist(self, name, edges, counts):
        if not self.isShowAll():
            return
        curve = self._overlayCurve(self._overlayHist, 'hist', self._histPlot, name, stepMode='center')
        curve.setData(edges, counts.astype(float))

    def _onShowAllToggled(self, checked):
        # The single-detector curve and bars are replaced by the overlay's.
        self._decayCurve.setVisible(not checked)
        self._histBars.setVisible(not checked)
        if not checked:
            self._clearOverlay()
        self.sigShowAllToggled.emit(bool(checked))

    def _clearOverlay(self):
        for store, key, plot in ((self._overlayDecay, 'decay', self._decayPlot),
                                 (self._overlayHist, 'hist', self._histPlot)):
            legend = self._legends.get(key)
            for curve in store.values():
                if legend is not None:
                    legend.removeItem(curve)
                plot.removeItem(curve)
            store.clear()

    def updatePhasor(self, g, s):
        if g is None:
            self.phasorLabel.setText('phasor (g, s): —')
        else:
            self.phasorLabel.setText(f'phasor (g, s): ({g:.3f}, {s:.3f})')

    def updateScatter(self, intensity, lifetime_ns, max_points=5000):
        x = np.asarray(intensity, dtype=float).ravel()
        y = np.asarray(lifetime_ns, dtype=float).ravel()
        good = np.isfinite(y) & (y > 0)
        x, y = x[good], y[good]
        if x.size > max_points:
            pick = np.linspace(0, x.size - 1, max_points).astype(int)
            x, y = x[pick], y[pick]
        self._scatter.setData(x, y)
        if y.size:
            self.tauStatLabel.setText(f'τ: median {np.median(y):.2f} ns over {y.size} px')
        else:
            self.tauStatLabel.setText('τ: —')

    # ------------------------------------------------------------------ #
    # Gates                                                                #
    # ------------------------------------------------------------------ #

    def getGates(self):
        """``[{'name', 'start_ns', 'stop_ns', 'reference'}, ...]`` from the table,
        in row order; rows that do not parse are skipped."""
        gates = []
        for row in range(self.gateTable.rowCount()):
            try:
                name = self.gateTable.item(row, 0).text().strip()
                start = float(self.gateTable.item(row, 1).text())
                stop = float(self.gateTable.item(row, 2).text())
            except (AttributeError, ValueError):
                continue
            combo = self.gateTable.cellWidget(row, 3)
            reference = combo.currentText() if combo is not None else 'peak'
            if name and stop > start:
                gates.append(dict(name=name, start_ns=start, stop_ns=stop, reference=reference))
        return gates

    def setGates(self, gates):
        """Fill the table (and the decay regions) from ``getGates``-shaped dicts
        or ``GateSpec``-like objects; silent (no ``sigGatesChanged``)."""
        self._syncingGates = True
        try:
            self.gateTable.setRowCount(0)
            for gate in gates:
                get = (lambda k, g=gate: g[k]) if isinstance(gate, dict) else \
                      (lambda k, g=gate: getattr(g, k))
                self._appendGateRow(str(get('name')), float(get('start_ns')), float(get('stop_ns')),
                                    str(get('reference')))
        finally:
            self._syncingGates = False
        self._rebuildRegions()

    def _appendGateRow(self, name, start, stop, reference='peak'):
        row = self.gateTable.rowCount()
        self.gateTable.insertRow(row)
        self.gateTable.setItem(row, 0, QtWidgets.QTableWidgetItem(name))
        self.gateTable.setItem(row, 1, QtWidgets.QTableWidgetItem(f'{start:g}'))
        self.gateTable.setItem(row, 2, QtWidgets.QTableWidgetItem(f'{stop:g}'))
        combo = QtWidgets.QComboBox()
        combo.addItems(GATE_REFERENCES)
        combo.setCurrentText(reference if reference in GATE_REFERENCES else 'peak')
        combo.currentTextChanged.connect(lambda _t: self._onGateEdited())
        self.gateTable.setCellWidget(row, 3, combo)
        swatch = QtWidgets.QTableWidgetItem('')
        colour = GATE_COLOURS[row % len(GATE_COLOURS)]
        swatch.setBackground(QtGui.QColor(*colour))
        swatch.setFlags(QtCore.Qt.ItemIsEnabled)
        self.gateTable.setItem(row, 4, swatch)

    def _onAddGate(self):
        n = self.gateTable.rowCount()
        last_stop = max([g['stop_ns'] for g in self.getGates()] or [0.5])
        self._syncingGates = True
        try:
            self._appendGateRow(f'gate{n + 1}', last_stop, last_stop + 2.0)
        finally:
            self._syncingGates = False
        self._onGateEdited()

    def _onRemoveGate(self):
        row = self.gateTable.currentRow()
        if row < 0:
            row = self.gateTable.rowCount() - 1
        if row >= 0:
            self.gateTable.removeRow(row)
            self._onGateEdited()

    def _onGateItemChanged(self, _item):
        if not self._syncingGates:
            self._onGateEdited()

    def _onGateEdited(self):
        if self._syncingGates:
            return
        self._rebuildRegions()
        self.sigGatesChanged.emit()

    def _regionBounds(self, gate):
        """Where a gate sits on the decay axis (peak-relative ones need the
        last decay's peak; without it they are drawn from 0)."""
        offset = (self._peakNs or 0.0) if gate['reference'] == 'peak' else 0.0
        return gate['start_ns'] + offset, gate['stop_ns'] + offset

    def _rebuildRegions(self):
        for region in self._regions:
            self._decayPlot.removeItem(region)
        self._regions = []
        for row, gate in enumerate(self.getGates()):
            colour = GATE_COLOURS[row % len(GATE_COLOURS)]
            region = pg.LinearRegionItem(values=self._regionBounds(gate), movable=True,
                                         brush=pg.mkBrush(*colour, 50),
                                         pen=pg.mkPen(*colour, width=1.2))
            region.setZValue(-10)
            region.setVisible(self.getMode() == 'Gated STED')
            region.sigRegionChangeFinished.connect(lambda r=region, i=row: self._onRegionDragged(i, r))
            self._decayPlot.addItem(region)
            self._regions.append(region)

    def _onRegionDragged(self, row, region):
        if self._syncingGates or row >= self.gateTable.rowCount():
            return
        lo, hi = region.getRegion()
        combo = self.gateTable.cellWidget(row, 3)
        offset = (self._peakNs or 0.0) if combo is not None and combo.currentText() == 'peak' else 0.0
        self._syncingGates = True
        try:
            self.gateTable.item(row, 1).setText(f'{lo - offset:.3f}')
            self.gateTable.item(row, 2).setText(f'{hi - offset:.3f}')
        finally:
            self._syncingGates = False
        self.sigGatesChanged.emit()

    def _moveRegionsToPeak(self):
        if not self._regions:
            return
        self._syncingGates = True
        try:
            for region, gate in zip(self._regions, self.getGates()):
                region.setRegion(self._regionBounds(gate))
        finally:
            self._syncingGates = False

    def setPresets(self, names):
        self.presetCombo.clear()
        self.presetCombo.addItems(list(names))
        self.loadPresetButton.setEnabled(bool(names))

    def setStedMarker(self, ns):
        if ns is None:
            self._stedLine.setVisible(False)
            return
        self._stedLine.setValue(float(ns))
        self._stedLine.setVisible(True)

    def setGateStatus(self, text, error=False):
        self.gateStatusLabel.setText(text)
        self.gateStatusLabel.setStyleSheet('color: #c33;' if error else 'color: grey;')

    def setRoles(self, roles, channels=None):
        """One row per configured input (``roles``), labelled by role;
        ``channels`` ({role: signed channel}) adds the input number."""
        channels = dict(channels or {})
        self.sweepRoleCombo.clear()
        self.sweepRoleCombo.addItems(list(roles))
        self.ratesTable.setRowCount(len(roles))
        self._roleRows = {}
        for row, role in enumerate(roles):
            label = f'{role} ({channels[role]:+d})' if role in channels else role
            self.ratesTable.setItem(row, 0, QtWidgets.QTableWidgetItem(label))
            self.ratesTable.setItem(row, 1, QtWidgets.QTableWidgetItem('—'))
            spin = QtWidgets.QDoubleSpinBox()
            spin.setRange(-2.5, 2.5)
            spin.setDecimals(3)
            spin.setSingleStep(0.01)
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(lambda v, r=role: self.sigTriggerLevelEdited.emit(r, float(v)))
            self.ratesTable.setCellWidget(row, 2, spin)
            find = QtWidgets.QPushButton('Find')
            find.setToolTip(f'Find a trigger level for {label}')
            find.clicked.connect(lambda _c=False, r=role: self.sigFindLevel.emit(r))
            self.ratesTable.setCellWidget(row, 3, find)
            self.ratesTable.setItem(row, 4, QtWidgets.QTableWidgetItem(''))
            self._roleRows[role] = row

    def setLevelWarnings(self, role, warnings):
        """What is wrong with a role's level (``[]``: nothing), in the row's
        check column: a short mark, the sentences in the tooltip."""
        row = self._roleRows.get(role)
        if row is None:
            return
        item = self.ratesTable.item(row, 4)
        warnings = list(warnings or [])
        item.setText(('⚠ ' + warnings[0]) if warnings else 'ok')
        item.setToolTip('\n'.join(warnings))
        item.setForeground(QtGui.QColor('#c60' if warnings else '#2a2'))

    def levelWarnings(self, role):
        row = self._roleRows.get(role)
        if row is None:
            return []
        tip = self.ratesTable.item(row, 4).toolTip()
        return [line for line in tip.split('\n') if line]

    def triggerLevel(self, role):
        row = self._roleRows.get(role)
        return None if row is None else float(self.ratesTable.cellWidget(row, 2).value())

    def setLevelResult(self, text, *, can_apply=False, can_keep=False, can_copy=False,
                       warn=False):
        self.levelResultLabel.setText(text)
        self.levelResultLabel.setStyleSheet('color: #c60;' if warn else '')
        self.applyLevelButton.setEnabled(bool(can_apply))
        self.keepLevelButton.setEnabled(bool(can_keep))
        self.copyLevelButton.setEnabled(bool(can_copy))

    def setTriggerLevel(self, role, volts):
        row = self._roleRows.get(role)
        if row is None:
            return
        spin = self.ratesTable.cellWidget(row, 2)
        spin.blockSignals(True)
        spin.setValue(float(volts))
        spin.blockSignals(False)

    def updateRates(self, rates_hz: dict, *, direction='forward', filter_on=False, overflows=0):
        for role, row in self._roleRows.items():
            rate = rates_hz.get(role)
            text = '—' if rate is None else (f'{rate / 1e6:.3f} MHz' if rate >= 1e6 else f'{rate:,.0f} Hz')
            self.ratesTable.item(row, 1).setText(text)
        self.signalsInfo.setText(
            f'direction: {direction}   filter: {"on" if filter_on else "off"}   overflows: {overflows}')

    def setSignalsText(self, text: str):
        self.signalsText.setPlainText(text)

    def appendSignalsText(self, text: str):
        self.signalsText.appendPlainText(text)

    def setPreflight(self, items):
        """``items``: ``(status, line)`` pairs; status ok/warn/fail/skipped."""
        colours = {'ok': '#2a2', 'warn': '#c60', 'fail': '#c33', 'skipped': 'grey'}
        self.signalsText.clear()
        cursor = self.signalsText.textCursor()
        for status, line in items:
            fmt = QtGui.QTextCharFormat()
            fmt.setForeground(QtGui.QColor(colours.get(status, 'grey')))
            cursor.insertText(line + '\n', fmt)
        cursor.movePosition(QtGui.QTextCursor.Start)
        self.signalsText.setTextCursor(cursor)
