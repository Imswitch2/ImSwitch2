import numpy as np
import pyqtgraph as pg
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.framework import Signal

from imswitch.imcontrol.model.focus_lock_quality import ADVISORY_TESTS as _ADVISORY_TESTS
from imswitch.imcontrol.model import focus_lock_quality as _flq
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcontrol.view import guitools as guitools
from .basewidgets import Widget
from .DetectorSettingsTree import DetectorSettingsTree
from imswitch.imcommon.view.guitools import theme_tokens as tokens


# Layout constants (px). The panel works in a tall narrow dock and a wide short one.
_MARGIN = 4
_SPACING = 3
_MIN_GRAPH_WIDTH = 120
_MIN_GRAPH_HEIGHT = 110
_MIN_IMAGE_WIDTH = 100
_MIN_IMAGE_HEIGHT = 80
_MIN_EDIT_WIDTH = 40
#: From this width the gain controls share one row instead of two.
_WIDE_WIDTH = 640
_WIDE_HYSTERESIS = 40  # px either side: wider than any scroll bar
_IMAGE_SHARE = 0.5  # of the height left once the controls have theirs


class FocusLockWidget(Widget):
    """Widget containing focus lock interface."""

    #: dict of the hold / relock settings after an edit (controller validates).
    sigRobustnessSettingsChanged = Signal(dict)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Focus lock
        # The boxes show the gains in the units that suit the moment: the loop's
        # own (nm/px, signed) without a calibration, normalised and positive with
        # one. The loop's gains are kept here as numbers in its own units and are
        # what :meth:`internalGains` returns; see :meth:`setCalibrationSlope`.
        self.kpEdit = QtWidgets.QLineEdit('1')
        self.kpLabel = QtWidgets.QLabel('kp')
        self.kpUnitLabel = QtWidgets.QLabel()
        self.kiEdit = QtWidgets.QLineEdit('0')
        self.kiLabel = QtWidgets.QLabel('ki')
        self.kiUnitLabel = QtWidgets.QLabel()
        self._gainSlope = None          # px per µm of the calibration, None without
        self._kpInternal, self._kiInternal = 1.0, 0.0
        self._syncingGains = False
        self.kpEdit.textChanged.connect(self._onGainEdited)
        self.kiEdit.textChanged.connect(self._onGainEdited)
        self.calibrationSummaryLabel = QtWidgets.QLabel('No calibration')
        self.saveGainsButton = QtWidgets.QToolButton()
        self.saveGainsButton.setText('Save defaults')
        self.saveGainsButton.setToolTip('Save the current uncalibrated PI gains as defaults.')

        self.lockButton = guitools.BetterPushButton('Lock')
        self.lockButton.setIcon(instrumentIcon('lock'))
        self.lockButton.setCheckable(True)
        self.lockButton.setSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                      QtWidgets.QSizePolicy.Fixed)

        # Checked by default: this is an opt-*out*. It used to be an unchecked,
        # unpersisted opt-in, so every fresh session silently allowed an active
        # focus lock to fight a hardware Z scan on the same piezo.
        self.ScanBlock = QtWidgets.QCheckBox('Pause during scans')
        self.ScanBlock.setChecked(True)
        self.ScanBlock.setToolTip(
            'Suspend focus correction while a scan drives the focus axis, and '
            'wait for the signal to come back before resuming.\n'
            'Unchecking this lets the lock oppose the scan waveform when both '
            'reach the same actuator.'
        )
        self.twoFociBox = QtWidgets.QCheckBox('Two foci')

        self.lockStateLabel = QtWidgets.QLabel('Unlocked')
        self.lockStateLabel.setProperty('lockState', 'neutral')
        self.lockStateLabel.setStyleSheet(self._LOCK_STATE_CHIP['neutral'])
        self.lockStateLabel.setToolTip(
            'Focus-lock state. "Suspended" means a scan currently owns the '
            'focus axis; "Reacquiring" means it is waiting for the focus '
            'signal to return before correcting again.'
        )

        # Focus-camera acquisition is an explicit runtime resource, just like
        # the main View widget's live acquisition. It defaults ON to preserve
        # the historical focus-lock behaviour, but can now be stopped when the
        # focus camera is not needed (for example before reconnecting it).
        self.cameraAcqButton = guitools.BetterPushButton('Stop Cam', icon=instrumentIcon('camera'))
        self.cameraAcqButton.setCheckable(True)
        self.cameraAcqButton.setChecked(True)
        self.cameraAcqButton.setSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                           QtWidgets.QSizePolicy.Fixed)
        self.cameraAcqButton.setToolTip(
            'Start/stop camera live acquisition.'
        )

        # Focus lock calibration
        self.calibFromLabel = QtWidgets.QLabel('From (µm)')
        self.calibFromEdit = QtWidgets.QLineEdit('-1')
        self.calibToLabel = QtWidgets.QLabel('To (µm)')
        self.calibToEdit = QtWidgets.QLineEdit('1')
        self.focusCalibButton = guitools.BetterPushButton('Calib', icon=instrumentIcon('focus'))
        self.focusCalibButton.setSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                            QtWidgets.QSizePolicy.Fixed)
        self.calibCurveButton = guitools.BetterPushButton('See calib', icon=instrumentIcon('graph'))
        self.focusActuatorButton = QtWidgets.QToolButton()
        self.focusActuatorButton.setText('⚙')
        self.focusActuatorButton.setToolTip('Focus lock settings (calibration, hold and '
                                            'relock, options, Z actuator)')
        self.focusActuatorButton.setAutoRaise(True)
        # What the gear's menu offered. The action stays (the controller connects to
        # it); the settings window has a button that triggers it.
        self.changeFocusActuatorAction = QtWidgets.QAction('Change focus Z actuator…', self)
        self.changeFocusActuatorButton = guitools.BetterPushButton('Change focus Z actuator…')
        # (a bound method of the action, not a lambda over self: no reference cycle)
        self.changeFocusActuatorButton.clicked.connect(self.changeFocusActuatorAction.trigger)
        self.calibrationDisplay = QtWidgets.QLineEdit('No calibration')
        self.calibrationDisplay.setReadOnly(True)
        self.focusCalibrationWindow = FocusCalibrationWindow()

        # Focus lock graph
        self.focusLockGraph = pg.GraphicsLayoutWidget()
        self.focusLockGraph.setAntialiasing(True)
        # Readable down to a short dock: the splitter never squeezes it below
        # this, and the tab (hence the whole panel) reports it as its floor.
        self.focusLockGraph.setMinimumSize(_MIN_GRAPH_WIDTH, _MIN_GRAPH_HEIGHT)
        self.focusLockGraph.setSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                          QtWidgets.QSizePolicy.Expanding)
        self.focusPlot = self.focusLockGraph.addPlot(row=1, col=0)
        self.focusPlot.setLabels(bottom=('Time', 's'), left=('Position', 'px'))
        self.focusPlot.showGrid(x=True, y=True)
        self.focusPlotCurve = self.focusPlot.plot(pen='y')  # updated by controller

        # Focus-camera image stays permanently visible, below both tabs.
        self.webcamGraph = pg.GraphicsLayoutWidget()
        self.webcamGraph.setMinimumSize(_MIN_IMAGE_WIDTH, _MIN_IMAGE_HEIGHT)
        self.webcamGraph.setSizePolicy(QtWidgets.QSizePolicy.Expanding,
                                       QtWidgets.QSizePolicy.Expanding)
        # No frame or padding around the image: it fills whatever the splitter
        # gives it, limited only by its aspect ratio.
        self.webcamGraph.ci.layout.setContentsMargins(0, 0, 0, 0)
        self.camImg = pg.ImageItem(border='w')
        self.camImg.setImage(np.zeros((100, 100)))
        self.vb = self.webcamGraph.addViewBox(invertY=True, invertX=False)
        self.vb.setAspectLocked(True)
        self.vb.setDefaultPadding(0.0)
        self.vb.addItem(self.camImg)
        self.center = pg.InfiniteLine()
        self.vb.addItem(self.center)
        self.center.setVisible(True)
        self.focusCameraROI = None
        self._focusCameraCroppable = False

        # The left side switches between the focus-lock controls and the
        # settings of the dedicated focus camera. The camera settings tree is
        # inserted later by FocusLockController once focusLock.camera is known.
        self.tabs = QtWidgets.QTabWidget()
        self.focusLockTab = QtWidgets.QWidget()
        self.cameraTab = QtWidgets.QWidget()
        self.tabs.addTab(self.focusLockTab, 'Focus lock')
        self.tabs.addTab(self.cameraTab, 'Camera')

        focusLayout = QtWidgets.QVBoxLayout(self.focusLockTab)
        focusLayout.setContentsMargins(_MARGIN, _MARGIN, _MARGIN, _MARGIN)
        focusLayout.setSpacing(_SPACING)

        # Row 1: the two things the operator presses most.
        buttonRow = QtWidgets.QHBoxLayout()
        buttonRow.setSpacing(_SPACING)
        buttonRow.addWidget(self.lockButton, 1)
        buttonRow.addWidget(self.cameraAcqButton, 1)
        buttonRow.addWidget(self.focusActuatorButton)
        focusLayout.addLayout(buttonRow)

        # Rows 2-3: state, why and lock recovery / clearing actions.
        focusLayout.addLayout(self._buildStatusLine())

        # Everything that is set up once lives in the settings window behind the
        # gear: calibration, hold and relock, options.
        self.settingsDialog = self._buildSettingsDialog()
        self.focusActuatorButton.clicked.connect(self._toggleSettings)

        # The gains and the scan option: one grid so the columns line up.
        controls = QtWidgets.QGridLayout()
        controls.setHorizontalSpacing(_SPACING)
        controls.setVerticalSpacing(_SPACING)
        right = QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter
        for label in (self.kpLabel, self.kiLabel):
            label.setAlignment(right)
        for edit in (self.kpEdit, self.kiEdit):
            edit.setMinimumWidth(_MIN_EDIT_WIDTH)
        self.calibrationSummaryLabel.setStyleSheet(tokens.statusStyle('muted'))
        self.calibrationSummaryLabel.setSizePolicy(QtWidgets.QSizePolicy.Ignored,
                                                   QtWidgets.QSizePolicy.Preferred)
        self._showGains()
        self._controlsGrid = controls
        self._controlsWide = None
        self._layoutControls(False)
        focusLayout.addLayout(controls)

        self.actuatorPositionLabel = QtWidgets.QLabel('Focus actuator: —')
        self.actuatorPositionLabel.setSizePolicy(QtWidgets.QSizePolicy.Ignored,
                                                 QtWidgets.QSizePolicy.Preferred)
        self.actuatorPositionLabel.setWordWrap(True)
        self.actuatorPositionLabel.setToolTip(
            'Last tracked position, not a new hardware measurement. '
            'Updates pause during scans.'
        )
        self.actuatorResetButton = guitools.BetterPushButton('Reset position')
        self.actuatorResetButton.setEnabled(False)
        actuatorRow = QtWidgets.QHBoxLayout()
        actuatorRow.addWidget(self.actuatorPositionLabel, 1)
        actuatorRow.addWidget(self.actuatorResetButton)
        actuatorRow.setSpacing(_SPACING)
        focusLayout.addLayout(actuatorRow)

        # What is left is the graph: it takes the tab's remaining height.
        focusLayout.addWidget(self.focusLockGraph, 1)

        self._cameraTabLayout = QtWidgets.QVBoxLayout()
        self.cameraTab.setLayout(self._cameraTabLayout)
        self.cameraSettingsTree = None
        self._cameraSettingsPlaceholder = QtWidgets.QLabel(
            'Focus camera settings unavailable.'
        )
        self._cameraSettingsPlaceholder.setWordWrap(True)
        self._cameraTabLayout.addWidget(self._cameraSettingsPlaceholder)
        self._cameraTabLayout.addStretch(1)

        # Graph (inside the Focus lock tab) above, camera image below, in one
        # vertical splitter the user can drag. The image sits outside the tabs
        # so it stays visible on the Camera tab, where the ROI is drawn on it.
        self.plotSplitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.plotSplitter.setChildrenCollapsible(False)
        self.plotSplitter.setHandleWidth(6)
        self.plotSplitter.addWidget(self.tabs)
        self.plotSplitter.addWidget(self.webcamGraph)
        self.plotSplitter.setStretchFactor(0, 3)
        self.plotSplitter.setStretchFactor(1, 2)
        # Until the user drags the handle, the image gets the height its
        # frame needs at the full width (bounded); then their choice stands.
        self._splitterUserSized = False
        self.plotSplitter.splitterMoved.connect(self._onSplitterMoved)

        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(_MARGIN, _MARGIN, _MARGIN, _MARGIN)
        self.setLayout(layout)
        layout.addWidget(self.plotSplitter)

    def setActuatorPosition(self, name, axis, position):
        value = '—' if position is None else f'{position:.2f} µm'
        text = f'Focus actuator: {name} ({axis}) · {value}'
        if self.actuatorPositionLabel.text() != text:
            self.actuatorPositionLabel.setText(text)

    def setActuatorResetState(self, target, reason):
        enabled = reason is None
        tooltip = reason or f'Move to configured reference: {target:.2f} µm.'
        if self.actuatorResetButton.isEnabled() != enabled:
            self.actuatorResetButton.setEnabled(enabled)
        if self.actuatorResetButton.toolTip() != tooltip:
            self.actuatorResetButton.setToolTip(tooltip)

    def showActuatorResetError(self, message):
        QtWidgets.QMessageBox.warning(self, 'Focus actuator reset failed', message)

    def _onSplitterMoved(self, *_):
        self._splitterUserSized = True

    def _autoSizeSplitter(self):
        """Initial proportions: image as tall as its frame needs, within bounds."""
        total = self.plotSplitter.height()
        if total <= 0:
            return
        image = self.camImg.image
        aspect = 0.75
        if image is not None and getattr(image, 'ndim', 0) >= 2 and image.shape[0] > 0:
            aspect = image.shape[1] / image.shape[0]
        wanted = int(self.plotSplitter.width() * aspect)
        # Height left for graph + image once the controls have what they need.
        spare = total - (self.tabs.minimumSizeHint().height() - _MIN_GRAPH_HEIGHT)
        imageHeight = max(_MIN_IMAGE_HEIGHT, min(wanted, int(spare * _IMAGE_SHARE)))
        self.plotSplitter.setSizes([total - imageHeight, imageHeight])

    def _wantsWideControls(self, width):
        """ Whether the controls take the two-row layout at this width.

        With a margin on either side of the threshold: the two layouts differ
        in height, which can show or hide the scroll bar of the panel's scroll
        area, which changes the width by the bar's. At a single threshold the
        panel then flips between its layouts for ever and the window stops
        responding. """
        if self._controlsWide is None:
            return width >= _WIDE_WIDTH
        if self._controlsWide:
            return width >= _WIDE_WIDTH - _WIDE_HYSTERESIS
        return width >= _WIDE_WIDTH + _WIDE_HYSTERESIS

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layoutControls(self._wantsWideControls(self.width()))
        if not self._splitterUserSized:
            self._autoSizeSplitter()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._splitterUserSized:
            QtCore.QTimer.singleShot(0, self._autoSizeSplitter)

    def _buildStatusLine(self):
        """State, confidence, the reason and recovery / clearing actions."""
        # Maximum: a chip as wide as its text, never wider; word-wrapped, so
        # a long state does not widen the panel.
        self.lockStateLabel.setSizePolicy(QtWidgets.QSizePolicy.Maximum,
                                          QtWidgets.QSizePolicy.Preferred)
        self.lockStateLabel.setWordWrap(True)
        self.confidenceLabel = QtWidgets.QLabel('Confidence: –')
        self.confidenceLabel.setToolTip(
            'How far the current frame is from the nearest trust limit: 1 = far '
            'from all of them, 0.5 = exactly at one, lower = a test failed (Z is '
            'held). The test nearest its limit is named beside it.')
        self.reasonLabel = QtWidgets.QLabel('')
        self.reasonLabel.setToolTip('Trust test(s) the last frame failed, or why the '
                                    'lock is held / lost.')
        self.reasonLabel.setWordWrap(True)
        self.reasonLabel.setSizePolicy(QtWidgets.QSizePolicy.Ignored,
                                       QtWidgets.QSizePolicy.Preferred)
        self.relockButton = guitools.BetterPushButton('Re-lock')
        self.relockButton.setToolTip(
            'Step Z back toward the kept setpoint in bounded steps (needs a '
            'calibration), then lock again.')
        self.relockButton.setEnabled(False)
        self.clearLockButton = guitools.BetterPushButton('Clear lock')
        self.clearLockButton.setToolTip(
            'Abandon the held or lost lock and forget its saved setpoint and spot '
            'reference without moving Z. Keep calibration, gains and settings.')
        self.clearLockButton.setEnabled(False)

        line = QtWidgets.QHBoxLayout()
        line.setSpacing(_SPACING)
        line.addWidget(self.lockStateLabel)
        line.addStretch(1)
        line.addWidget(self.relockButton)
        line.addWidget(self.clearLockButton)
        detail = QtWidgets.QHBoxLayout()
        detail.setSpacing(_SPACING)
        detail.addWidget(self.confidenceLabel)
        detail.addWidget(self.reasonLabel, 1)
        column = QtWidgets.QVBoxLayout()
        column.setSpacing(_SPACING)
        column.addLayout(line)
        column.addLayout(detail)
        return column

    def _layoutControls(self, wide):
        """Gains and scan option: two short rows plus one narrow, one row in a wide dock."""
        if wide == self._controlsWide:
            return
        self._controlsWide = wide
        grid = self._controlsGrid
        widgets = (self.kpLabel, self.kpEdit, self.kpUnitLabel, self.kiLabel, self.kiEdit,
                   self.kiUnitLabel, self.ScanBlock, self.calibrationSummaryLabel, self.saveGainsButton)
        for widget in widgets:
            grid.removeWidget(widget)
        for column in range(9):
            grid.setColumnStretch(column, 0)
        if wide:
            cells = {
                self.kpLabel: (0, 0, 1), self.kpEdit: (0, 1, 1), self.kpUnitLabel: (0, 2, 1),
                self.kiLabel: (0, 3, 1), self.kiEdit: (0, 4, 1), self.kiUnitLabel: (0, 5, 1),
                self.ScanBlock: (0, 6, 1), self.calibrationSummaryLabel: (1, 0, 6),
                self.saveGainsButton: (1, 6, 1),
            }
            stretch = (1, 4)
        else:
            cells = {
                self.kpLabel: (0, 0, 1), self.kpEdit: (0, 1, 1), self.kpUnitLabel: (0, 2, 1),
                self.kiLabel: (1, 0, 1), self.kiEdit: (1, 1, 1), self.kiUnitLabel: (1, 2, 1),
                self.ScanBlock: (2, 0, 3), self.calibrationSummaryLabel: (3, 0, 2),
                self.saveGainsButton: (3, 2, 1),
            }
            stretch = (1,)
        for widget, (row, column, span) in cells.items():
            grid.addWidget(widget, row, column, 1, span)
        for column in stretch:
            grid.setColumnStretch(column, 1)

    # ---- gains: shown per calibration, kept in the loop's units ----------------

    @staticmethod
    def _formatGain(value):
        return f'{float(value):.6g}'

    def setCalibrationSlope(self, slope):
        """Tell the panel the calibration (signal px per Z µm, signed; None, 0 or NaN for
        none). Switches the gain boxes and the calibration status; the gains
        themselves (what :meth:`internalGains` returns) do not change."""
        try:
            slope = float(slope) if slope is not None else None
        except (TypeError, ValueError):
            slope = None
        if not _flq.has_calibration(slope):
            slope = None
        self._gainSlope = slope
        self._showGains()
        if slope is None:
            self.calibrationSummaryLabel.setText('No calibration')
            self.calibrationSummaryLabel.setToolTip(
                'No calibration: gains are in the loop\'s own units, Max jump in px, and '
                'Re-lock cannot step Z. Open the settings (gear) and run Calib.')
        else:
            self.calibrationSummaryLabel.setText(f'Calibrated: {abs(slope):.4g} px/µm')
            self.calibrationSummaryLabel.setToolTip(
                f'Spot position changes by {slope:.4g} px per µm of Z. Gains are shown '
                'relative to it; Re-lock and the µm limits use it.')

    def calibrationSlope(self):
        return self._gainSlope

    def _gainDisplayed(self, internal):
        return _flq.gain_to_display(internal, self._gainSlope)

    def _showGains(self):
        """Fill the boxes for the present calibration. Changing the units must not
        look like an edit, so nothing is emitted."""
        self._syncingGains = True
        try:
            for edit, internal in ((self.kpEdit, self._kpInternal),
                                   (self.kiEdit, self._kiInternal)):
                blocked = edit.blockSignals(True)
                try:
                    edit.setText(self._formatGain(self._gainDisplayed(internal)))
                finally:
                    edit.blockSignals(blocked)
        finally:
            self._syncingGains = False
        self._updateGainMarks()

    def _updateGainMarks(self):
        """Units, tooltips and the wrong-sign marking; the typed text is left alone."""
        slope = self._gainSlope
        self.saveGainsButton.setToolTip('Save the current ' +
            ('uncalibrated (nm/px)' if slope is None else 'normalized (fraction of error)') +
            ' PI gains as defaults for this actuator and axis. The other gain mode is unchanged.')
        if slope is None:
            self.kpUnitLabel.setText('nm/px')
            self.kiUnitLabel.setText('nm/(px·update)')
            kpTip = ('Proportional gain: Z correction per pixel of spot error. The loop moves '
                     'Z by kp × 0.001 µm per px, so the unit is nm/px. The sign sets the '
                     'direction. With a calibration it is shown as a fraction of the '
                     'measured Z error.')
            kiTip = ('Integral gain: Z correction per pixel of error added at each update '
                     '(nm per px per update). With a calibration it is shown as a fraction '
                     'of the measured Z error per update.')
        else:
            self.kpUnitLabel.setText('× error')
            self.kiUnitLabel.setText('× error/update')
            kpTip = ('1 = correct the whole measured error at once. Relative to the '
                     f'calibration ({abs(slope):.4g} px/µm); the sign is taken from it.')
            kiTip = ('Fraction of the measured Z error added to the correction at each '
                     'update (1 = the whole error every update).')
        for edit, label, base, internal in (
                (self.kpEdit, self.kpUnitLabel, kpTip, self._kpInternal),
                (self.kiEdit, self.kiUnitLabel, kiTip, self._kiInternal)):
            away = _flq.gain_points_away(internal, slope)
            tip = base
            if away:
                tip = ('WRONG SIGN: this gain pushes Z away from the setpoint (the '
                       'calibration says the loop needs the opposite sign). It is shown '
                       'negative and has not been changed.\n') + base
            edit.setToolTip(tip)
            label.setToolTip(tip)
            if bool(edit.property('wrongSign')) != away:
                edit.setProperty('wrongSign', away)
                edit.setStyleSheet(f'QLineEdit {{ color: {tokens.DANGER}; }}' if away else '')

    def _onGainEdited(self, *_):
        """The user typed a gain: keep it in the loop's units."""
        if self._syncingGains:
            return
        for edit, name in ((self.kpEdit, '_kpInternal'), (self.kiEdit, '_kiInternal')):
            try:
                shown = float(edit.text())
            except ValueError:
                continue
            setattr(self, name, _flq.gain_from_display(shown, self._gainSlope))
        self._updateGainMarks()

    def internalGains(self):
        """``(kp, ki)`` as the loop takes them (panel numbers of an uncalibrated
        panel: nm/px and nm/px per update), whatever the boxes show. Raises
        ValueError when a box holds no number."""
        float(self.kpEdit.text())
        float(self.kiEdit.text())
        return float(self._kpInternal), float(self._kiInternal)

    # ---- settings window --------------------------------------------------------

    def _buildSettingsDialog(self):
        """One non-modal window for what is set up once: calibration, hold and
        relock, options. A window rather than a popup because a popup closes at the
        first click outside it (calibrating takes a while and the graph is watched
        meanwhile) and a collapsible block would take the graph's height; owned by
        the panel, so it follows it and is gone with it."""
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle('Focus lock settings')
        dialog.setModal(False)
        dialog.setWindowFlag(QtCore.Qt.Tool, True)
        dialog.setSizeGripEnabled(True)
        self.calibrationBox = self._buildCalibrationBox()
        self.robustnessBox = self._buildRobustnessBox()
        self.plannedRecoveryBox = self._buildPlannedRecoveryBox()
        self.optionsBox = self._buildOptionsBox()
        content = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(content)
        column.setContentsMargins(_MARGIN, _MARGIN, _MARGIN, _MARGIN)
        column.setSpacing(_SPACING * 2)
        for box in (self.calibrationBox, self.robustnessBox, self.plannedRecoveryBox, self.optionsBox):
            column.addWidget(box)
        column.addStretch(1)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidget(content)
        outer = QtWidgets.QVBoxLayout(dialog)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        self._settingsContent = content
        self._settingsPlaced = False
        return dialog

    def _buildCalibrationBox(self):
        box = QtWidgets.QGroupBox('Calibration')
        grid = QtWidgets.QGridLayout(box)
        grid.setHorizontalSpacing(_SPACING)
        grid.setVerticalSpacing(_SPACING)
        right = QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter
        for label in (self.calibFromLabel, self.calibToLabel):
            label.setAlignment(right)
        for edit in (self.calibFromEdit, self.calibToEdit):
            edit.setMinimumWidth(_MIN_EDIT_WIDTH)
        grid.addWidget(self.calibFromLabel, 0, 0)
        grid.addWidget(self.calibFromEdit, 0, 1)
        grid.addWidget(self.calibToLabel, 0, 2)
        grid.addWidget(self.calibToEdit, 0, 3)
        grid.addWidget(self.focusCalibButton, 1, 0, 1, 2)
        grid.addWidget(self.calibCurveButton, 1, 2, 1, 2)
        self.calibrationMenuButton = QtWidgets.QToolButton()
        self.calibrationMenuButton.setText('⋯')
        self.calibrationMenuButton.setToolTip('Calibration defaults and preferences')
        self.calibrationMenuButton.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        menu = QtWidgets.QMenu(self.calibrationMenuButton)
        self.saveCalibrationAction = menu.addAction('Save as default')
        self.loadCalibrationAction = menu.addAction('Load default')
        self.deactivateCalibrationAction = menu.addAction('Deactivate')
        menu.addSeparator()
        self.autoLoadCalibrationAction = menu.addAction('Load default calibration at startup')
        self.autoLoadCalibrationAction.setCheckable(True)
        self.autoLoadCalibrationAction.setChecked(True)
        self.calibrationAgeAction = menu.addAction('Maximum calibration age: 7 days…')
        menu.addSeparator()
        self.savedCalibrationInfoAction = menu.addAction('No saved calibration')
        self.savedCalibrationInfoAction.setEnabled(False)
        self.calibrationMenuButton.setMenu(menu)
        self.saveCalibrationAction.setEnabled(False)
        self.loadCalibrationAction.setEnabled(False)
        self.deactivateCalibrationAction.setEnabled(False)
        grid.addWidget(self.calibrationDisplay, 2, 0, 1, 3)
        grid.addWidget(self.calibrationMenuButton, 2, 3)
        for column in (1, 3):
            grid.setColumnStretch(column, 1)
        return box

    def setCalibrationPreferences(self, active, saved, savedError, autoLoad, maxAgeDays, editable):
        self.saveCalibrationAction.setEnabled(bool(active) and editable)
        self.loadCalibrationAction.setEnabled(bool(saved) and editable)
        self.deactivateCalibrationAction.setEnabled(bool(active) and editable)
        self.autoLoadCalibrationAction.setChecked(bool(autoLoad))
        age = f'{maxAgeDays} days' if maxAgeDays else 'no expiry'
        self.calibrationAgeAction.setText(f'Maximum calibration age: {age}…')
        status = ('No saved calibration' if not saved else
                  f'Saved: {savedError}' if savedError else 'Saved calibration: available')
        self.savedCalibrationInfoAction.setText(status)
        self.calibrationMenuButton.setToolTip(status)

    def _buildOptionsBox(self):
        box = QtWidgets.QGroupBox('Options')
        column = QtWidgets.QVBoxLayout(box)
        column.setSpacing(_SPACING)
        column.addWidget(self.twoFociBox)
        column.addWidget(self.changeFocusActuatorButton)
        return box

    def openSettings(self):
        """Show the settings window (first time: under the gear, on screen)."""
        dialog = self.settingsDialog
        if not self._settingsPlaced:
            self._settingsPlaced = True
            hint = self._settingsContent.sizeHint()
            width, height = hint.width() + 24, hint.height() + 4
            try:
                available = self.screen().availableGeometry()
                height = min(height, max(300, available.height() - 80))
            except Exception:
                available = None
            dialog.resize(width, height)
            gear = self.focusActuatorButton
            point = gear.mapToGlobal(QtCore.QPoint(gear.width() - width, gear.height()))
            if available is not None:
                point.setX(max(available.left(), min(point.x(), available.right() - width)))
                point.setY(max(available.top(), min(point.y(), available.bottom() - height)))
            dialog.move(point)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def closeSettings(self):
        self.settingsDialog.hide()

    def _toggleSettings(self, *_):
        if self.settingsDialog.isVisible():
            self.closeSettings()
        else:
            self.openSettings()

    def setRobustnessExpanded(self, expanded):
        """Show or hide the settings window (which holds the hold / relock settings)."""
        if expanded:
            self.openSettings()
        else:
            self.closeSettings()

    def robustnessExpanded(self):
        return self.settingsDialog.isVisible()

    @staticmethod
    def _settingsSpin(minimum, maximum, step, decimals, suffix, tip):
        edit = QtWidgets.QDoubleSpinBox()
        edit.setRange(minimum, maximum)
        edit.setSingleStep(step)
        edit.setDecimals(decimals)
        edit.setSuffix(suffix)
        edit.setToolTip(tip)
        edit.setKeyboardTracking(False)
        return edit

    def _buildRobustnessBox(self):
        """Hold / relock settings and Re-engage, a group of the settings window."""
        box = QtWidgets.QGroupBox('Hold and relock')
        grid = QtWidgets.QGridLayout(box)
        grid.setContentsMargins(_MARGIN, _MARGIN, _MARGIN, _MARGIN)
        grid.setHorizontalSpacing(_SPACING)
        grid.setVerticalSpacing(_SPACING)
        self.reengageButton = guitools.BetterPushButton('Re-engage previous lock')
        self.reengageButton.setToolTip(
            'Load the setpoint, reference and calibration saved for this setup and '
            'focus actuator, and relock to it from the current Z (bounded). Never '
            'happens by itself.')
        self.reengageButton.setEnabled(False)

        self.goodFramesEdit = QtWidgets.QSpinBox()
        self.goodFramesEdit.setRange(1, 1000)
        self.goodFramesEdit.setToolTip('Consecutive trustworthy frames to leave holding')
        self.goodFramesEdit.setKeyboardTracking(False)
        self.holdTimeoutEdit = self._settingsSpin(0.1, 600, 0.5, 1, ' s', 'Hold this long, then declare lost or try automatic planned recovery if enabled.')
        self.badFramesEdit = QtWidgets.QSpinBox()
        self.badFramesEdit.setRange(1, 1000)
        self.badFramesEdit.setToolTip(
            'Consecutive untrusted frames before the lock holds. Until then an '
            'untrusted frame is skipped (not applied) and nothing else changes.')
        self.badFramesEdit.setKeyboardTracking(False)
        self.maxJumpEdit = self._settingsSpin(0.1, 20, 0.1, 2, ' µm', '')
        self.maxJumpEdit.setDecimals(1)
        self._maxJumpUm, self._maxJumpPx, self._calibrated = 1.0, 5.0, True
        self.holdOnImageBox = QtWidgets.QCheckBox('Also hold when the image changes')
        self.holdOnImageBox.setToolTip(
            'Off: intensity, correlation, width, second-peak and agreement only warn '
            '(shown, and lower the confidence). On: they hold the lock like a lost '
            'signal does.')
        self.relockStepEdit = self._settingsSpin(0.01, 10, 0.1, 2, ' µm', 'Largest single relock Z step')
        self.relockExcursionEdit = self._settingsSpin(0.01, 50, 0.5, 2, ' µm',
                                        'Largest total Z distance from the last good Z')
        self.relockTolEdit = self._settingsSpin(0.05, 50, 0.1, 2, ' px',
                                  'Fine relock error required before PI feedback resumes (not the relative recovery tolerance).')
        self.relockTimeoutEdit = self._settingsSpin(0.5, 600, 1, 1, ' s', 'Give up relocking after')
        self.relockCorrelationEdit = self._settingsSpin(0.0, 1.0, 0.05, 2, '',
            'Minimum normalized cross-correlation with the saved spot for relock. '
            '0: use the normal focus signal instead, without correlation checks '
            'during relock. Other quality and Z limits still apply.')
        self.relockCorrelationEdit.setValue(0.7)
        self.searchBox = QtWidgets.QCheckBox('Z search')
        self.searchBox.setToolTip('When the spot is not on the camera, search ± range '
                                  'around the last good Z (bounded by the excursion '
                                  'limit). Off by default.')
        self.searchRangeEdit = self._settingsSpin(0.01, 50, 0.5, 2, ' µm', 'Search range ±')
        grid.addWidget(self.reengageButton, 0, 0, 1, 4)
        # The long labels sit in the first column so the pairs stay narrow.
        cells = (
            ('Good frames', self.goodFramesEdit), ('Hold', self.holdTimeoutEdit),
            ('Bad frames', self.badFramesEdit), ('Step', self.relockStepEdit),
            ('Max jump', self.maxJumpEdit), ('Max ΔZ', self.relockExcursionEdit),
            ('Relock tolerance', self.relockTolEdit), ('Timeout', self.relockTimeoutEdit),
            ('Min. correlation', self.relockCorrelationEdit))
        for index, (label, edit) in enumerate(cells):
            row, col = divmod(index, 2)
            text = QtWidgets.QLabel(label)
            text.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            grid.addWidget(text, 1 + row, 2 * col)
            grid.addWidget(edit, 1 + row, 2 * col + 1)
        grid.addWidget(self.searchBox, 6, 0, 1, 2)
        grid.addWidget(self.searchRangeEdit, 6, 2, 1, 2)
        grid.addWidget(self.holdOnImageBox, 7, 0, 1, 4)
        for column in (1, 3):
            grid.setColumnStretch(column, 1)
        self._robustnessEdits = (self.goodFramesEdit, self.holdTimeoutEdit, self.badFramesEdit,
                                 self.maxJumpEdit, self.relockStepEdit,
                                 self.relockExcursionEdit, self.relockTolEdit,
                                 self.relockTimeoutEdit, self.relockCorrelationEdit,
                                 self.searchRangeEdit)
        self._showMaxJump()
        for edit in self._robustnessEdits:
            edit.valueChanged.connect(self._emitRobustnessSettings)
        for check in (self.searchBox, self.holdOnImageBox):
            check.toggled.connect(self._emitRobustnessSettings)
        return box

    def _buildPlannedRecoveryBox(self):
        box = QtWidgets.QGroupBox('Planned recovery (experimental)')
        grid = QtWidgets.QGridLayout(box)
        grid.setHorizontalSpacing(_SPACING)
        grid.setVerticalSpacing(_SPACING)
        self.recoveryBox = QtWidgets.QCheckBox('Enable planned recovery')
        self.recoveryBox.setToolTip(
            'Recover a visible, clipped or poorly correlated spot using calibrated '
            'Z corrections. Evaluate only the settled endpoint of each complete '
            'correction; repeat only if closer to the original setpoint.')
        self.recoveryAutoBox = QtWidgets.QCheckBox('Automatically recover after hold timeout')
        self.recoveryAutoBox.setToolTip(
            'Opt-in: after a timed-out hold, start one bounded relock if a usable '
            'calibration and visible spot are available. Never start automatically '
            'while paused or lost; no blind Z search. Requires planned recovery.')
        self.recoveryStepEdit = self._settingsSpin(0.01, 10, 0.1, 2, ' µm',
            'Largest recovery increment, also limited by the ordinary relock Step.')
        self.recoveryStepEdit.setValue(0.5)
        self.recoveryMaxStepsEdit = QtWidgets.QSpinBox()
        self.recoveryMaxStepsEdit.setRange(1, 1000)
        self.recoveryMaxStepsEdit.setValue(8)
        self.recoveryMaxStepsEdit.setKeyboardTracking(False)
        self.recoveryMaxStepsEdit.setToolTip('Maximum increments per planned correction.')
        self.recoveryMaxAttemptsEdit = QtWidgets.QSpinBox()
        self.recoveryMaxAttemptsEdit.setRange(1, 1000)
        self.recoveryMaxAttemptsEdit.setValue(3)
        self.recoveryMaxAttemptsEdit.setKeyboardTracking(False)
        self.recoveryMaxAttemptsEdit.setToolTip('Maximum complete corrections, including the first.')
        self.recoveryToleranceEdit = self._settingsSpin(0, 100, 1, 1, ' %',
            'Allowed remaining error as a percentage of the initial error of the '
            'entire recovery series. At 10%, at least 90% of the original error '
            'must be removed before handoff to fine relock. Never stricter than '
            'Relock tolerance. A usable spot is still required.')
        self.recoveryToleranceEdit.setValue(10.)
        grid.addWidget(self.recoveryBox, 0, 0, 1, 4)
        grid.addWidget(self.recoveryAutoBox, 1, 0, 1, 4)
        cells = (('Recovery step', self.recoveryStepEdit),
                 ('Max steps', self.recoveryMaxStepsEdit),
                 ('Tolerance', self.recoveryToleranceEdit),
                 ('Max attempts', self.recoveryMaxAttemptsEdit))
        for index, (label, edit) in enumerate(cells):
            row, col = divmod(index, 2)
            text = QtWidgets.QLabel(label)
            text.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            grid.addWidget(text, 2 + row, 2 * col)
            grid.addWidget(edit, 2 + row, 2 * col + 1)
            edit.setEnabled(False)
            self.recoveryBox.toggled.connect(edit.setEnabled)
            edit.valueChanged.connect(self._emitRobustnessSettings)
        self.recoveryAutoBox.setEnabled(False)
        self.recoveryBox.toggled.connect(self.recoveryAutoBox.setEnabled)
        for check in (self.recoveryBox, self.recoveryAutoBox):
            check.toggled.connect(self._emitRobustnessSettings)
        tip = QtWidgets.QLabel('Uses the shared relock Step, Max ΔZ and Timeout limits. '
                               'Settings apply to the next relock.')
        tip.setWordWrap(True)
        grid.addWidget(tip, 4, 0, 1, 4)
        for column in (1, 3):
            grid.setColumnStretch(column, 1)
        return box

    def robustnessSettings(self):
        return {
            'goodFramesToResume': int(self.goodFramesEdit.value()),
            'holdTimeoutS': float(self.holdTimeoutEdit.value()),
            'badFramesToHold': int(self.badFramesEdit.value()),
            'maxJumpUm': float(self.maxJumpEdit.value()) if self._calibrated else self._maxJumpUm,
            'maxJumpPx': self._maxJumpPx if self._calibrated else float(self.maxJumpEdit.value()),
            'holdOnImageChange': bool(self.holdOnImageBox.isChecked()),
            'maxStepUm': float(self.relockStepEdit.value()),
            'maxExcursionUm': float(self.relockExcursionEdit.value()),
            'tolerancePx': float(self.relockTolEdit.value()),
            'timeoutS': float(self.relockTimeoutEdit.value()),
            'minCorrelation': float(self.relockCorrelationEdit.value()),
            'searchEnabled': bool(self.searchBox.isChecked()),
            'searchRangeUm': float(self.searchRangeEdit.value()),
            'recoveryEnabled': bool(self.recoveryBox.isChecked()),
            'recoveryStepUm': float(self.recoveryStepEdit.value()),
            'recoveryMaxSteps': int(self.recoveryMaxStepsEdit.value()),
            'recoveryMaxAttempts': int(self.recoveryMaxAttemptsEdit.value()),
            'recoveryTolerancePercent': float(self.recoveryToleranceEdit.value()),
            'recoveryAutoAfterHold': bool(self.recoveryAutoBox.isChecked()),
        }

    def _emitRobustnessSettings(self, *_):
        if not self.__dict__.get('_syncingRobustness', False):
            self.sigRobustnessSettingsChanged.emit(self.robustnessSettings())

    def _showMaxJump(self):
        """Max jump in µm with a calibration, in px without one."""
        if self._calibrated:
            self.maxJumpEdit.setRange(0.1, 20)
            self.maxJumpEdit.setSuffix(' µm')
            self.maxJumpEdit.setValue(self._maxJumpUm)
            tip = ('A frame-to-frame spot movement larger than this (as Z, using the '
                   'calibration), beyond what the last correction explains, is not '
                   'followed: that frame is not applied.')
        else:
            self.maxJumpEdit.setRange(0.1, 200)
            self.maxJumpEdit.setSuffix(' px')
            self.maxJumpEdit.setValue(self._maxJumpPx)
            tip = ('A frame-to-frame spot movement larger than this many camera rows, '
                   'beyond what the last correction explains, is not followed: that '
                   'frame is not applied. In px because there is no calibration; run '
                   'Calib to set it in µm.')
        self.maxJumpEdit.setToolTip(tip)

    def setRobustnessSettings(self, hold, limits, *, storedAvailable=False, calibrated=True):
        """Show the controller's values without echoing them back."""
        self._syncingRobustness = True
        try:
            self._maxJumpUm = float(hold['maxJumpUm'])
            self._maxJumpPx = float(hold['maxJumpPx'])
            self._calibrated = bool(calibrated)
            self._showMaxJump()
            self.goodFramesEdit.setValue(int(hold['goodFramesToResume']))
            self.holdTimeoutEdit.setValue(float(hold['holdTimeoutS']))
            self.badFramesEdit.setValue(int(hold['badFramesToHold']))
            self.holdOnImageBox.setChecked(bool(hold['holdOnImageChange']))
            self.relockStepEdit.setValue(float(limits['maxStepUm']))
            self.relockExcursionEdit.setValue(float(limits['maxExcursionUm']))
            self.relockTolEdit.setValue(float(limits['tolerancePx']))
            self.relockTimeoutEdit.setValue(float(limits['timeoutS']))
            self.relockCorrelationEdit.setValue(float(limits.get('minCorrelation', 0.7)))
            self.searchBox.setChecked(bool(limits['searchEnabled']))
            self.searchRangeEdit.setValue(float(limits['searchRangeUm']))
            self.recoveryBox.setChecked(bool(limits.get('recoveryEnabled', False)))
            self.recoveryStepEdit.setValue(float(limits.get('recoveryStepUm', 0.5)))
            self.recoveryMaxStepsEdit.setValue(int(limits.get('recoveryMaxSteps', 8)))
            self.recoveryMaxAttemptsEdit.setValue(int(limits.get('recoveryMaxAttempts', 3)))
            self.recoveryToleranceEdit.setValue(float(limits.get('recoveryTolerancePercent', 10.)))
            self.recoveryAutoBox.setChecked(bool(limits.get('recoveryAutoAfterHold', False)))
        finally:
            self._syncingRobustness = False
        self.reengageButton.setEnabled(bool(storedAvailable))

    def setStoredLockError(self, reason):
        self.reengageButton.setToolTip(
            f'Cannot re-engage: {reason}' if reason else
            'Load the saved setpoint, reference and validated calibration, then relock.')

    def setLockQuality(self, status):
        """Live confidence and the failed test(s), from the controller."""
        confidence = status.get('confidence')
        self.confidenceLabel.setText(
            'Confidence: –' if confidence is None else f'Confidence: {confidence:.3f}')
        state = status.get('state')
        if state == 'lost':
            text = status.get('lostReason') or 'lost'
        elif state == 'holding':
            text = 'held: ' + (', '.join(status.get('heldFor') or status.get('reasons') or [])
                               or 'untrusted frame')
            if status.get('warnings'):
                text += '; image changed: ' + ', '.join(status['warnings'])
        elif status.get('reasons'):
            text = 'last frame: ' + ', '.join(status['reasons'])
        elif status.get('warnings'):
            text = 'image changed: ' + ', '.join(status['warnings']) + ' (warning)'
        elif confidence is not None and confidence < 0.9 and (status.get('metrics') or {}).get('limiting'):
            limiting = str(status['metrics']['limiting'])
            text = ('image changing: ' if limiting in _ADVISORY_TESTS else 'nearest limit: ') + limiting
        else:
            text = ''
        if self.reasonLabel.text() != text:
            self.reasonLabel.setText(text)
        self._setLockActions(state)

    def _setLockActions(self, state):
        self.relockButton.setEnabled(state in ('lost', 'holding', 'paused'))
        self.clearLockButton.setEnabled(state in ('lost', 'holding'))

    def setFocusCameraSettings(self, detectorName, detectorModel, detectorParameters,
                               detectorActions, supportedBinnings, roiInfos,
                               croppable=True):
        """Create the reusable settings tree for ``focusLock.camera``.

        Focus Lock owns its ROI workflow instead of reusing SettingsController:
        the focus camera must be stopped at the worker/lease boundary before a
        crop is changed. Binning and saved frame modes therefore stay read-only
        here, while custom X/Y/width/height plus Apply/New ROI/Abort ROI are
        available when the detector reports that it is croppable.
        """
        if self.cameraSettingsTree is not None:
            self._cameraTabLayout.removeWidget(self.cameraSettingsTree)
            self.cameraSettingsTree.deleteLater()

        if self._cameraSettingsPlaceholder is not None:
            self._cameraTabLayout.removeWidget(self._cameraSettingsPlaceholder)
            self._cameraSettingsPlaceholder.deleteLater()
            self._cameraSettingsPlaceholder = None

        tree = DetectorSettingsTree(
            detectorParameters,
            detectorActions,
            supportedBinnings,
            roiInfos,
        )
        self.cameraSettingsTree = tree
        self._focusCameraCroppable = bool(croppable)

        modelParam = tree.p.param('Model')
        modelParam.setValue(detectorModel)
        modelParam.setOpts(tip=f'Focus camera: {detectorName}')

        frameParam = tree.p.param('Image frame')
        frameParam.addChild({
            'name': 'Full chip', 'type': 'action', 'title': 'Full chip'
        })
        frameParam.setOpts(
            tip=(
                'Focus-camera ROI. Applying a crop safely stops the dedicated '
                'focus acquisition first, reads the camera geometry back, and '
                'then restores acquisition when appropriate.'
            )
        )
        frameParam.param('Binning').setOpts(enabled=False)
        frameParam.param('Mode').setOpts(enabled=False)
        for name in (
            'X0', 'Y0', 'Width', 'Height', 'Apply', 'New ROI', 'Abort ROI',
            'Full chip',
        ):
            frameParam.param(name).setOpts(enabled=self._focusCameraCroppable)

        # These are global Settings-widget concepts, not part of the dedicated
        # focus-camera workflow. Keeping them hidden avoids implying that Focus
        # Lock can edit shared ROI presets or other detectors.
        for name in ('Save mode', 'Delete mode', 'Update all detectors'):
            frameParam.param(name).hide()

        self._cameraTabLayout.insertWidget(0, tree)
        return tree

    def updateFocusCameraFrameReadback(self, *, detectorModel, binning,
                                       frameStart, shape, fullShape):
        """Show the current (or pending edit) focus-camera frame geometry."""
        tree = self.cameraSettingsTree
        if tree is None:
            return

        tree.p.param('Model').setValue(detectorModel)
        frameParam = tree.p.param('Image frame')
        frameParam.param('Binning').setValue(binning)
        frameParam.param('Mode').setValue('Custom')
        frameParam.param('X0').setLimits((0, max(0, int(fullShape[0]) - 1)))
        frameParam.param('Y0').setLimits((0, max(0, int(fullShape[1]) - 1)))
        frameParam.param('X0').setValue(int(frameStart[0]))
        frameParam.param('Y0').setValue(int(frameStart[1]))
        frameParam.param('Width').setLimits((1, max(1, int(fullShape[0]))))
        frameParam.param('Width').setValue(int(shape[0]))
        frameParam.param('Height').setLimits((1, max(1, int(fullShape[1]))))
        frameParam.param('Height').setValue(int(shape[1]))

    def setFocusCameraRoiEditing(self, editing):
        """Reflect whether the graphical full-frame ROI editor is active."""
        tree = self.cameraSettingsTree
        if tree is None:
            return
        frameParam = tree.p.param('Image frame')
        enabled = self._focusCameraCroppable
        frameParam.param('New ROI').setOpts(enabled=enabled and not editing)
        frameParam.param('Apply').setOpts(enabled=enabled)
        frameParam.param('Abort ROI').setOpts(enabled=enabled)

    def showFocusCameraROI(self, position, size, bounds):
        """Show the graphical focus-camera ROI in focus-image coordinates."""
        if self.focusCameraROI is None:
            self.focusCameraROI = pg.RectROI(
                position,
                size,
                maxBounds=QtCore.QRectF(0, 0, float(bounds[0]), float(bounds[1])),
            )
            self.vb.addItem(self.focusCameraROI)
        else:
            self.focusCameraROI.maxBounds = QtCore.QRectF(
                0, 0, float(bounds[0]), float(bounds[1])
            )
            self.focusCameraROI.blockSignals(True)
            try:
                self.focusCameraROI.setPos(position)
                self.focusCameraROI.setSize(size)
            finally:
                self.focusCameraROI.blockSignals(False)
        self.focusCameraROI.show()
        return self.focusCameraROI

    def setFocusCameraROISelection(self, position, size):
        roi = self.focusCameraROI
        if roi is None:
            return
        roi.blockSignals(True)
        try:
            roi.setPos(position)
            roi.setSize(size)
        finally:
            roi.blockSignals(False)

    def getFocusCameraROISelection(self):
        roi = self.focusCameraROI
        if roi is None:
            return None
        pos = roi.pos()
        size = roi.size()
        return ((float(pos.x()), float(pos.y())),
                (float(size.x()), float(size.y())))

    def hideFocusCameraROI(self):
        if self.focusCameraROI is None:
            return
        try:
            self.vb.removeItem(self.focusCameraROI)
        finally:
            self.focusCameraROI = None

    def setFocusCameraActive(self, active):
        """Sync the acquisition button without re-triggering the controller."""
        self.cameraAcqButton.blockSignals(True)
        try:
            self.cameraAcqButton.setChecked(bool(active))
        finally:
            self.cameraAcqButton.blockSignals(False)
            self._setCamAcqButtonLabel()

    def _setCamAcqButtonLabel(self):
        if self.cameraAcqButton.isChecked():
            self.cameraAcqButton.setText('Stop Cam')
        else:
            self.cameraAcqButton.setText('Start Cam')

    def setKp(self, kp):
        """Set the proportional gain in the loop's units (the setup file's ``piKp``)."""
        self._setGain(self.kpEdit, '_kpInternal', kp)

    def setKi(self, ki):
        """Set the integral gain in the loop's units (the setup file's ``piKi``)."""
        self._setGain(self.kiEdit, '_kiInternal', ki)

    def _setGain(self, edit, name, value):
        setattr(self, name, float(value))
        self._syncingGains = True        # the edit is not echoed back as a user edit
        blocked = edit.blockSignals(True)
        try:
            edit.setText(self._formatGain(self._gainDisplayed(float(value))))
        finally:
            edit.blockSignals(blocked)
            self._syncingGains = False
        self._updateGainMarks()

    def setLockState(self, state):
        """Show the lifecycle state, so the button never stands alone.

        The lock button says "Unlock" whenever a lock is *wanted*, which is not
        the same as one being active: a scan can have suspended it, or
        reacquisition can have failed. Without this the operator has no way to
        tell those apart from the button.
        """
        text, kind = self._LOCK_STATE_DISPLAY.get(state, (state, 'neutral'))
        self.lockStateLabel.setText(text)
        self.lockStateLabel.setProperty('lockState', kind)
        self.lockStateLabel.setStyleSheet(self._LOCK_STATE_CHIP[kind])
        self._setLockActions(state)

    # The state as a chip: a fill per kind, so locked / needs attention /
    # lost read at a glance, not only from the word.
    _LOCK_STATE_DISPLAY = {
        'unlocked': ('Unlocked', 'neutral'),
        'locked': ('Locked', 'ok'),
        'suspended': ('Suspended (scan)', 'warn'),
        'reacquiring': ('Reacquiring…', 'warn'),
        'reacquire-failed': ('Lock lost after scan', 'danger'),
        'holding': ('Holding Z (frames untrusted)', 'warn'),
        'lost': ('Lost — setpoint kept', 'danger'),
        'paused': ('Paused', 'warn'),
        'relocking': ('Relocking…', 'warn'),
    }
    _LOCK_STATE_CHIP = {
        kind: f'QLabel {{ background-color: {fill}; color: {text};'
              ' border-radius: 3px; padding: 2px 8px; font-weight: bold; }'
        for kind, fill, text in (
            ('neutral', tokens.NEUTRAL_FILL, tokens.TEXT),
            ('ok', tokens.OK_FILL, tokens.BACKGROUND),
            ('warn', tokens.WARN_FILL, tokens.TEXT_STRONG),
            ('danger', tokens.DANGER_FILL, tokens.TEXT_STRONG),
        )
    }

    def showCalibrationCurve(self, data):
        self.focusCalibrationWindow.run(data)
        self.focusCalibrationWindow.show()


class FocusCalibrationWindow(QtWidgets.QFrame):
    def __init__(self):
        super().__init__()
        self.__focusCalibGraph = FocusCalibrationGraph()
        grid = QtWidgets.QGridLayout()
        self.setLayout(grid)
        grid.addWidget(self.__focusCalibGraph, 0, 0)

    def run(self, data):
        self.__focusCalibGraph.draw(data)


class FocusCalibrationGraph(pg.GraphicsLayoutWidget):
    def __init__(self):
        super().__init__()
        self.plot = self.addPlot(row=1, col=0)
        self.plot.setLabels(bottom=('Set z position', 'µm'),
                            left=('Laser spot position', 'px'))
        self.plot.showGrid(x=True, y=True)

    def draw(self, data):
        self.plot.clear()
        self.positionData = data['positionData']
        self.signalData = data['signalData']
        self.poly = data['poly']
        self.plot.plot(self.positionData,
                       self.signalData, pen=None, symbol='o')
        self.plot.plot(self.positionData,
                       np.polyval(self.poly, self.positionData), pen='r')


# Copyright (C) 2020-2021 ImSwitch developers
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
