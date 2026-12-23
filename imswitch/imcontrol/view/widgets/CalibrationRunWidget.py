"""The Measure calibration window (Hardware → Measure calibration…): view only.

Two tabs, one per calibration that is measured with instruments:

* **Polarisation** — step two waveplate rotators over all angle pairs, read a
  polarimeter, save the calibration; then ask for a polarisation state and the
  rotators turn there.
* **Laser power** — sweep a laser's raw drive, read a power meter, save the
  calibration into the store the Calibrations window manages.

Everything that decides something is in ``CalibrationRunController``.
"""
from __future__ import annotations

from qtpy import QtCore, QtWidgets

from .basewidgets import Widget
from imswitch.imcommon.view.guitools import theme_tokens as tokens

#: Preset states (azimuth ψ, ellipticity χ in degrees).
PRESETS = (('H', 0.0, 0.0), ('V', 90.0, 0.0), ('+45°', 45.0, 0.0), ('−45°', -45.0, 0.0),
           ('Right circ.', 0.0, 45.0), ('Left circ.', 0.0, -45.0))


def _combo():
    box = QtWidgets.QComboBox()
    box.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
    return box


def _spin(low, high, value, decimals=1, step=1.0, suffix=''):
    spin = QtWidgets.QDoubleSpinBox()
    spin.setRange(low, high)
    spin.setDecimals(decimals)
    spin.setSingleStep(step)
    spin.setValue(value)
    if suffix:
        spin.setSuffix(suffix)
    return spin


class CalibrationRunWidget(Widget):
    sigRefreshRequested = QtCore.Signal()
    sigPolarisationStart = QtCore.Signal(dict)
    sigStopRequested = QtCore.Signal()
    sigSetPolarisation = QtCore.Signal(str, float, float)       # calibration id, ψ, χ
    sigLaserStart = QtCore.Signal(dict)
    sigScaleStart = QtCore.Signal(dict)
    sigScaleApply = QtCore.Signal(bool)                         # also save to the setup file

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setWindowTitle('Measure calibration')
        self.resize(720, 640)
        layout = QtWidgets.QVBoxLayout(self)
        self.tabs = QtWidgets.QTabWidget()
        layout.addWidget(self.tabs)
        self.tabs.addTab(self._buildPolarisationTab(), 'Polarisation')
        self.tabs.addTab(self._buildLaserTab(), 'Laser power')
        self.tabs.addTab(self._buildScaleTab(), 'Positioner scale')
        self.statusLabel = QtWidgets.QLabel('')
        self.statusLabel.setWordWrap(True)
        layout.addWidget(self.statusLabel)
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        layout.addWidget(self.progress)

    # ------------------------------------------------------------ polarisation
    def _buildPolarisationTab(self):
        page = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(page)

        measure = QtWidgets.QGroupBox('1. Measure the waveplates')
        form = QtWidgets.QFormLayout(measure)
        self.rotator1Combo, self.rotator2Combo = _combo(), _combo()
        self.rotator1Combo.setToolTip('The waveplate rotator that comes first in the beam.')
        self.polarimeterCombo, self.polLaserCombo = _combo(), _combo()
        self.polLaserCombo.setToolTip('The laser that lights the polarimeter; its wavelength '
                                      'is saved with the calibration.')
        self.stepSpin = _spin(2.0, 45.0, 10.0, suffix=' °')
        self.stepSpin.setToolTip('Both rotators step over 0–180° in this step; a smaller step '
                                 'is slower and fits better.')
        self.samplesSpin = QtWidgets.QSpinBox()
        self.samplesSpin.setRange(1, 50)
        self.samplesSpin.setValue(3)
        self.unverifiedCheck = QtWidgets.QCheckBox('Accept polarimeter timing not yet verified on hardware')
        self.simulatedCheck = QtWidgets.QCheckBox('Accept simulated rotators (mock setups)')
        form.addRow('First waveplate (in beam)', self.rotator1Combo)
        form.addRow('Second waveplate', self.rotator2Combo)
        form.addRow('Polarimeter', self.polarimeterCombo)
        form.addRow('Light source (laser)', self.polLaserCombo)
        form.addRow('Angle step', self.stepSpin)
        form.addRow('Samples per angle pair', self.samplesSpin)
        form.addRow(self.unverifiedCheck)
        form.addRow(self.simulatedCheck)
        buttons = QtWidgets.QHBoxLayout()
        self.polStartButton = QtWidgets.QPushButton('Measure')
        self.stopButton = QtWidgets.QPushButton('Stop')
        self.stopButton.setEnabled(False)
        buttons.addWidget(self.polStartButton)
        buttons.addWidget(self.stopButton)
        buttons.addStretch(1)
        form.addRow(buttons)
        outer.addWidget(measure)

        use = QtWidgets.QGroupBox('2. Set a polarisation')
        uform = QtWidgets.QFormLayout(use)
        self.calibrationCombo = _combo()
        self.calibrationInfo = QtWidgets.QLabel('')
        self.calibrationInfo.setWordWrap(True)
        self.azimuthSpin = _spin(-90.0, 90.0, 0.0, suffix=' °')
        self.azimuthSpin.setToolTip('Azimuth ψ: orientation of the polarisation, 0° horizontal.')
        self.ellipticitySpin = _spin(-45.0, 45.0, 0.0, suffix=' °')
        self.ellipticitySpin.setToolTip('Ellipticity χ: 0° linear, +45° right and −45° left circular.')
        uform.addRow('Calibration', self.calibrationCombo)
        uform.addRow(self.calibrationInfo)
        uform.addRow('Azimuth ψ', self.azimuthSpin)
        uform.addRow('Ellipticity χ', self.ellipticitySpin)
        presets = QtWidgets.QHBoxLayout()
        for label, psi, chi in PRESETS:
            button = QtWidgets.QPushButton(label)
            button.clicked.connect(lambda _=False, p=psi, c=chi: (
                self.azimuthSpin.setValue(p), self.ellipticitySpin.setValue(c)))
            presets.addWidget(button)
        uform.addRow(presets)
        self.setPolButton = QtWidgets.QPushButton('Turn the waveplates')
        uform.addRow(self.setPolButton)
        self.polResultLabel = QtWidgets.QLabel('')
        self.polResultLabel.setWordWrap(True)
        uform.addRow(self.polResultLabel)
        outer.addWidget(use)
        outer.addStretch(1)

        self.polStartButton.clicked.connect(self._emitPolarisationStart)
        self.stopButton.clicked.connect(self.sigStopRequested)
        self.setPolButton.clicked.connect(self._emitSetPolarisation)
        return page

    def _emitPolarisationStart(self):
        self.sigPolarisationStart.emit({
            'rotators': [self.rotator1Combo.currentText(), self.rotator2Combo.currentText()],
            'polarimeter': self.polarimeterCombo.currentText(),
            'laser': self.polLaserCombo.currentText() or None,
            'angle_step_deg': self.stepSpin.value(),
            'samples_per_point': self.samplesSpin.value(),
            'allow_unverified_timing': self.unverifiedCheck.isChecked(),
            'allow_simulated': self.simulatedCheck.isChecked(),
        })

    def _emitSetPolarisation(self):
        self.sigSetPolarisation.emit(self.calibrationCombo.currentData() or '',
                                     self.azimuthSpin.value(), self.ellipticitySpin.value())

    # ------------------------------------------------------------- laser power
    def _buildLaserTab(self):
        page = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(page)
        box = QtWidgets.QGroupBox('Measure a laser’s power against its drive')
        form = QtWidgets.QFormLayout(box)
        self.laserCombo, self.meterCombo = _combo(), _combo()
        self.driveMinSpin = _spin(-1000.0, 1000.0, 0.0, 3, 0.1)
        self.driveMaxSpin = _spin(-1000.0, 1000.0, 1.0, 3, 0.1)
        self.driveUnitLabel = QtWidgets.QLabel('')
        self.drivePointsSpin = QtWidgets.QSpinBox()
        self.drivePointsSpin.setRange(3, 200)
        self.drivePointsSpin.setValue(11)
        self.laserSamplesSpin = QtWidgets.QSpinBox()
        self.laserSamplesSpin.setRange(1, 50)
        self.laserSamplesSpin.setValue(5)
        self.laserUnverifiedCheck = QtWidgets.QCheckBox(
            'Accept power meter timing not yet verified on hardware (no LUT is saved then)')
        form.addRow('Laser', self.laserCombo)
        form.addRow('Power meter', self.meterCombo)
        form.addRow('Drive from', self.driveMinSpin)
        form.addRow('Drive to', self.driveMaxSpin)
        form.addRow('Drive unit', self.driveUnitLabel)
        form.addRow('Number of drive values', self.drivePointsSpin)
        form.addRow('Samples per value', self.laserSamplesSpin)
        form.addRow(self.laserUnverifiedCheck)
        self.laserStartButton = QtWidgets.QPushButton('Measure')
        form.addRow(self.laserStartButton)
        self.laserHint = QtWidgets.QLabel(
            'The laser is switched off for a dark measurement first: you are asked to '
            'block the beam at the power meter. Afterwards the laser returns to the value '
            'and state it had. The result is stored in Hardware → Calibrations….')
        self.laserHint.setWordWrap(True)
        form.addRow(self.laserHint)
        outer.addWidget(box)
        outer.addStretch(1)
        self.laserStartButton.clicked.connect(self._emitLaserStart)
        return page

    def _emitLaserStart(self):
        self.sigLaserStart.emit({
            'laser': self.laserCombo.currentText(), 'meter': self.meterCombo.currentText(),
            'min': self.driveMinSpin.value(), 'max': self.driveMaxSpin.value(),
            'points': self.drivePointsSpin.value(),
            'samples_per_point': self.laserSamplesSpin.value(),
            'allow_unverified_timing': self.laserUnverifiedCheck.isChecked(),
        })

    # --------------------------------------------------------- positioner scale
    def _buildScaleTab(self):
        page = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(page)
        box = QtWidgets.QGroupBox('Distance per drive unit, measured with a camera')
        form = QtWidgets.QFormLayout(box)
        self.scalePositionerCombo, self.scaleDetectorCombo = _combo(), _combo()
        self.scaleStepSpin = _spin(0.0, 1000.0, 0.0, 3, 0.5, ' µm')
        self.scaleStepSpin.setToolTip('0 = 5 % of the field of view.')
        form.addRow('Positioner', self.scalePositionerCombo)
        form.addRow('Camera', self.scaleDetectorCombo)
        form.addRow('Step', self.scaleStepSpin)
        self.scaleStartButton = QtWidgets.QPushButton('Measure')
        form.addRow(self.scaleStartButton)
        self.scaleResultLabel = QtWidgets.QLabel('')
        self.scaleResultLabel.setWordWrap(True)
        form.addRow(self.scaleResultLabel)
        row = QtWidgets.QHBoxLayout()
        self.scaleApplyButton = QtWidgets.QPushButton('Use for this session')
        self.scaleSaveButton = QtWidgets.QPushButton('Use and save in setup file')
        for b in (self.scaleApplyButton, self.scaleSaveButton):
            b.setEnabled(False)
            row.addWidget(b)
        row.addStretch(1)
        form.addRow(row)
        hint = QtWidgets.QLabel(
            'Needs the camera’s live view on a sample with structure (beads, a test target). '
            'The positioner steps ±1× and ±2× the step and returns. Not possible with a '
            'scanning detector whose image is made by this same positioner.')
        hint.setWordWrap(True)
        form.addRow(hint)
        outer.addWidget(box)
        outer.addStretch(1)
        self.scaleStartButton.clicked.connect(lambda: self.sigScaleStart.emit({
            'positioner': self.scalePositionerCombo.currentText(),
            'detector': self.scaleDetectorCombo.currentText(),
            'step_um': self.scaleStepSpin.value()}))
        self.scaleApplyButton.clicked.connect(lambda: self.sigScaleApply.emit(False))
        self.scaleSaveButton.clicked.connect(lambda: self.sigScaleApply.emit(True))
        return page

    def setScaleResult(self, text, applicable):
        self.scaleResultLabel.setText(text)
        self.scaleApplyButton.setEnabled(applicable)
        self.scaleSaveButton.setEnabled(applicable)

    # ---------------------------------------------------------------- feeding
    @staticmethod
    def _fill(combo, items, keep=True):
        current = combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        for item in items:
            text, data = item if isinstance(item, tuple) else (item, item)
            combo.addItem(text, data)
        index = combo.findText(current) if keep else -1
        if index >= 0:
            combo.setCurrentIndex(index)
        combo.blockSignals(False)

    def setChoices(self, *, rotators, polarimeters, meters, lasers, positioners=(), detectors=()):
        self._fill(self.rotator1Combo, rotators)
        self._fill(self.rotator2Combo, rotators)
        if self.rotator2Combo.count() > 1 and \
                self.rotator1Combo.currentText() == self.rotator2Combo.currentText():
            self.rotator2Combo.setCurrentIndex(1 if self.rotator1Combo.currentIndex() == 0 else 0)
        self._fill(self.polarimeterCombo, polarimeters)
        self._fill(self.polLaserCombo, [''] + list(lasers))
        self._fill(self.laserCombo, lasers)
        self._fill(self.meterCombo, meters)
        self._fill(self.scalePositionerCombo, positioners)
        self._fill(self.scaleDetectorCombo, detectors)

    def setCalibrations(self, items):
        """``items``: ``(label, id)`` pairs, newest first."""
        self._fill(self.calibrationCombo, items)
        self.setPolButton.setEnabled(bool(items))

    def setLaserDrive(self, low, high, unit):
        self.driveMinSpin.setValue(low)
        self.driveMaxSpin.setValue(high)
        self.driveUnitLabel.setText(unit)

    def setBusy(self, busy, *, canStop=False):
        for widget in (self.polStartButton, self.laserStartButton, self.setPolButton,
                       self.scaleStartButton):
            widget.setEnabled(not busy)
        self.stopButton.setEnabled(busy and canStop)

    def setStatus(self, text, *, error=False):
        self.statusLabel.setText(text)
        self.statusLabel.setStyleSheet(tokens.statusStyle('error' if error else None))

    def setProgress(self, done, total):
        self.progress.setRange(0, max(int(total), 1))
        self.progress.setValue(int(done))

    def askBeamBlocked(self) -> bool:
        answer = QtWidgets.QMessageBox.question(
            self, 'Dark measurement',
            'The laser is off. Block any remaining light at the power meter sensor '
            '(shutter closed, no room light on it), then press Yes to zero the meter.',
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel)
        return answer == QtWidgets.QMessageBox.Yes
