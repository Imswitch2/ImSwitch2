import numpy as np
import pyqtgraph as pg
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.framework import Signal

from imswitch.imcontrol.model.focus_lock_quality import ADVISORY_TESTS as _ADVISORY_TESTS
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcontrol.view import guitools as guitools
from .basewidgets import Widget
from .DetectorSettingsTree import DetectorSettingsTree


# Layout constants (px). The panel works in a tall narrow dock and a wide short one.
_MARGIN = 4
_SPACING = 3
_MIN_GRAPH_WIDTH = 120
_MIN_GRAPH_HEIGHT = 110
_MIN_IMAGE_WIDTH = 100
_MIN_IMAGE_HEIGHT = 80
_MIN_EDIT_WIDTH = 40
#: From this width the calibration and gain controls use two rows, not four.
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
        self.kpEdit = QtWidgets.QLineEdit('1')
        self.kpLabel = QtWidgets.QLabel('kp')
        self.kiEdit = QtWidgets.QLineEdit('0')
        self.kiLabel = QtWidgets.QLabel('ki')

        self.lockButton = guitools.BetterPushButton('Lock')
        self.lockButton.setIcon(instrumentIcon('lock'))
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
        self.focusActuatorButton.setToolTip('Focus lock settings (including Z actuator)')
        self.focusActuatorButton.setAutoRaise(True)
        self.focusActuatorMenu = QtWidgets.QMenu(self.focusActuatorButton)
        self.changeFocusActuatorAction = self.focusActuatorMenu.addAction(
            'Change focus Z actuator…'
        )
        self.focusActuatorButton.setMenu(self.focusActuatorMenu)
        self.focusActuatorButton.setPopupMode(QtWidgets.QToolButton.InstantPopup)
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

        # Rows 2-3: state, why, Re-lock, and the toggle for the rarely needed
        # settings. Always visible, so Re-lock is there exactly when needed.
        focusLayout.addLayout(self._buildStatusLine())

        # Collapsed by default; see :meth:`setRobustnessExpanded`.
        self.robustnessBox = self._buildRobustnessBox()
        self.robustnessBox.setVisible(False)
        focusLayout.addWidget(self.robustnessBox)

        # Calibration and gains: one grid so the columns line up.
        controls = QtWidgets.QGridLayout()
        controls.setHorizontalSpacing(_SPACING)
        controls.setVerticalSpacing(_SPACING)
        right = QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter
        for label in (self.calibFromLabel, self.calibToLabel, self.kpLabel, self.kiLabel):
            label.setAlignment(right)
        for edit in (self.calibFromEdit, self.calibToEdit, self.kpEdit, self.kiEdit):
            edit.setMinimumWidth(_MIN_EDIT_WIDTH)
        self._controlsGrid = controls
        self._controlsWide = None
        self._layoutControls(False)
        focusLayout.addLayout(controls)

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
        """State, confidence, the reason and Re-lock, plus the settings toggle."""
        self.lockStateLabel.setSizePolicy(QtWidgets.QSizePolicy.Ignored,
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
        self.robustnessToggle = QtWidgets.QToolButton()
        self.robustnessToggle.setText('Hold and relock')
        self.robustnessToggle.setToolTip(
            'Show the hold / relock settings and Re-engage previous lock.')
        self.robustnessToggle.setCheckable(True)
        self.robustnessToggle.setChecked(False)
        self.robustnessToggle.setAutoRaise(True)
        self.robustnessToggle.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        self.robustnessToggle.setArrowType(QtCore.Qt.RightArrow)
        self.robustnessToggle.toggled.connect(self._onRobustnessToggled)

        line = QtWidgets.QHBoxLayout()
        line.setSpacing(_SPACING)
        line.addWidget(self.lockStateLabel, 1)
        line.addWidget(self.relockButton)
        line.addWidget(self.robustnessToggle)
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
        """Calibration and gains: four short rows narrow, two rows in a wide dock."""
        if wide == self._controlsWide:
            return
        self._controlsWide = wide
        grid = self._controlsGrid
        widgets = (self.calibFromLabel, self.calibFromEdit, self.calibToLabel,
                   self.calibToEdit, self.kpLabel, self.kpEdit, self.kiLabel,
                   self.kiEdit, self.focusCalibButton, self.calibCurveButton,
                   self.calibrationDisplay, self.ScanBlock, self.twoFociBox)
        for widget in widgets:
            grid.removeWidget(widget)
        for column in range(9):
            grid.setColumnStretch(column, 0)
        if wide:
            cells = {
                self.calibFromLabel: (0, 0, 1), self.calibFromEdit: (0, 1, 1),
                self.calibToLabel: (0, 2, 1), self.calibToEdit: (0, 3, 1),
                self.kpLabel: (0, 4, 1), self.kpEdit: (0, 5, 1),
                self.kiLabel: (0, 6, 1), self.kiEdit: (0, 7, 1),
                self.focusCalibButton: (0, 8, 1),
                self.calibrationDisplay: (1, 0, 4), self.ScanBlock: (1, 4, 3),
                self.twoFociBox: (1, 7, 1), self.calibCurveButton: (1, 8, 1),
            }
            stretch = (1, 3, 5, 7)
        else:
            cells = {
                self.calibFromLabel: (0, 0, 1), self.calibFromEdit: (0, 1, 1),
                self.calibToLabel: (0, 2, 1), self.calibToEdit: (0, 3, 1),
                self.focusCalibButton: (0, 4, 1),
                self.kpLabel: (1, 0, 1), self.kpEdit: (1, 1, 1),
                self.kiLabel: (1, 2, 1), self.kiEdit: (1, 3, 1),
                self.calibCurveButton: (1, 4, 1),
                self.calibrationDisplay: (2, 0, 5), self.ScanBlock: (3, 0, 3),
                self.twoFociBox: (3, 3, 2),
            }
            stretch = (1, 3)
        for widget, (row, column, span) in cells.items():
            grid.addWidget(widget, row, column, 1, span)
        for column in stretch:
            grid.setColumnStretch(column, 1)

    def _onRobustnessToggled(self, checked):
        self.robustnessToggle.setArrowType(
            QtCore.Qt.DownArrow if checked else QtCore.Qt.RightArrow)
        self.robustnessBox.setVisible(bool(checked))
        if not self._splitterUserSized:
            QtCore.QTimer.singleShot(0, self._autoSizeSplitter)

    def setRobustnessExpanded(self, expanded):
        """Show or hide the hold / relock settings (collapsed by default)."""
        self.robustnessToggle.setChecked(bool(expanded))

    def robustnessExpanded(self):
        return self.robustnessToggle.isChecked()

    def _buildRobustnessBox(self):
        """Hold / relock settings and Re-engage; shown on demand."""
        box = QtWidgets.QFrame()
        box.setFrameShape(QtWidgets.QFrame.StyledPanel)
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

        def spin(minimum, maximum, step, decimals, suffix, tip):
            box_ = QtWidgets.QDoubleSpinBox()
            box_.setRange(minimum, maximum)
            box_.setSingleStep(step)
            box_.setDecimals(decimals)
            box_.setSuffix(suffix)
            box_.setToolTip(tip)
            box_.setKeyboardTracking(False)
            return box_

        self.goodFramesEdit = QtWidgets.QSpinBox()
        self.goodFramesEdit.setRange(1, 1000)
        self.goodFramesEdit.setToolTip('Consecutive trustworthy frames to leave holding')
        self.goodFramesEdit.setKeyboardTracking(False)
        self.holdTimeoutEdit = spin(0.1, 600, 0.5, 1, ' s', 'Hold this long, then give up '
                                    '(lost; setpoint kept)')
        self.badFramesEdit = QtWidgets.QSpinBox()
        self.badFramesEdit.setRange(1, 1000)
        self.badFramesEdit.setToolTip(
            'Consecutive untrusted frames before the lock holds. Until then an '
            'untrusted frame is skipped (not applied) and nothing else changes.')
        self.badFramesEdit.setKeyboardTracking(False)
        self.maxJumpEdit = spin(0.1, 20, 0.1, 2, ' µm', '')
        self.maxJumpEdit.setDecimals(1)
        self._maxJumpUm, self._maxJumpPx, self._calibrated = 1.0, 5.0, True
        self.holdOnImageBox = QtWidgets.QCheckBox('Also hold when the image changes')
        self.holdOnImageBox.setToolTip(
            'Off: intensity, correlation, width, second-peak and agreement only warn '
            '(shown, and lower the confidence). On: they hold the lock like a lost '
            'signal does.')
        self.relockStepEdit = spin(0.01, 10, 0.1, 2, ' µm', 'Largest single relock Z step')
        self.relockExcursionEdit = spin(0.01, 50, 0.5, 2, ' µm',
                                        'Largest total Z distance from the last good Z')
        self.relockTolEdit = spin(0.05, 50, 0.1, 2, ' px',
                                  'Error at which the loop takes over from relock')
        self.relockTimeoutEdit = spin(0.5, 600, 1, 1, ' s', 'Give up relocking after')
        self.searchBox = QtWidgets.QCheckBox('Z search')
        self.searchBox.setToolTip('When the spot is not on the camera, search ± range '
                                  'around the last good Z (bounded by the excursion '
                                  'limit). Off by default.')
        self.searchRangeEdit = spin(0.01, 50, 0.5, 2, ' µm', 'Search range ±')
        grid.addWidget(self.reengageButton, 0, 0, 1, 4)
        # The long labels sit in the first column so the pairs stay narrow.
        cells = (
            ('Good frames', self.goodFramesEdit), ('Hold', self.holdTimeoutEdit),
            ('Bad frames', self.badFramesEdit), ('Step', self.relockStepEdit),
            ('Max jump', self.maxJumpEdit), ('Max ΔZ', self.relockExcursionEdit),
            ('Tolerance', self.relockTolEdit), ('Timeout', self.relockTimeoutEdit))
        for index, (label, edit) in enumerate(cells):
            row, col = divmod(index, 2)
            text = QtWidgets.QLabel(label)
            text.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            grid.addWidget(text, 1 + row, 2 * col)
            grid.addWidget(edit, 1 + row, 2 * col + 1)
        grid.addWidget(self.searchBox, 5, 0, 1, 2)
        grid.addWidget(self.searchRangeEdit, 5, 2, 1, 2)
        grid.addWidget(self.holdOnImageBox, 6, 0, 1, 4)
        for column in (1, 3):
            grid.setColumnStretch(column, 1)
        self._robustnessEdits = (self.goodFramesEdit, self.holdTimeoutEdit, self.badFramesEdit,
                                 self.maxJumpEdit, self.relockStepEdit,
                                 self.relockExcursionEdit, self.relockTolEdit,
                                 self.relockTimeoutEdit, self.searchRangeEdit)
        self._showMaxJump()
        for edit in self._robustnessEdits:
            edit.valueChanged.connect(self._emitRobustnessSettings)
        for check in (self.searchBox, self.holdOnImageBox):
            check.toggled.connect(self._emitRobustnessSettings)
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
            'searchEnabled': bool(self.searchBox.isChecked()),
            'searchRangeUm': float(self.searchRangeEdit.value()),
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
            self.searchBox.setChecked(bool(limits['searchEnabled']))
            self.searchRangeEdit.setValue(float(limits['searchRangeUm']))
        finally:
            self._syncingRobustness = False
        self.reengageButton.setEnabled(bool(storedAvailable))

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
        self.relockButton.setEnabled(state in ('lost', 'holding', 'paused'))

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
        self.kpEdit.setText(str(kp))

    def setKi(self, ki):
        self.kiEdit.setText(str(ki))

    def setLockState(self, state):
        """Show the lifecycle state, so the button never stands alone.

        The lock button says "Unlock" whenever a lock is *wanted*, which is not
        the same as one being active: a scan can have suspended it, or
        reacquisition can have failed. Without this the operator has no way to
        tell those apart from the button.
        """
        text, colour = self._LOCK_STATE_DISPLAY.get(state, (state, 'gray'))
        self.lockStateLabel.setText(text)
        self.lockStateLabel.setStyleSheet(f'color: {colour};')

    _LOCK_STATE_DISPLAY = {
        'unlocked': ('Unlocked', 'gray'),
        'locked': ('Locked', 'limegreen'),
        'suspended': ('Suspended (scan)', 'orange'),
        'reacquiring': ('Reacquiring…', 'orange'),
        'reacquire-failed': ('Lock lost after scan', 'red'),
        'holding': ('Holding Z (frames untrusted)', 'orange'),
        'lost': ('Lost — setpoint kept', 'red'),
        'paused': ('Paused', 'orange'),
        'relocking': ('Relocking…', 'orange'),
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
