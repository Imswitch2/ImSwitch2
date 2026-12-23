from qtpy import QtCore, QtWidgets

from imswitch.imcontrol.view import guitools
from .basewidgets import Widget
from imswitch.imcommon.view.guitools import theme_tokens as tokens

#: (mode, label, typical object size in pixels)
FIND_MODES = (('cells', 'Cells / nuclei', 20.0), ('spots', 'Spots', 6.0), ('any', 'Any structure', 20.0))
_MUTED = tokens.statusStyle('muted')


class AutoRoiWidget(Widget):
    """ Live ROI proposals that learn what you want.

    Top: the switch, the camera, *Find* (cells/nuclei, spots, any
    structure), one *Sensitivity* slider and the object size. Middle: what
    was learned (answers, agreement, auto-accept) and the profile. Bottom,
    optional: *Suggest how to record*, which estimates the SNR of the last
    accepted ROI and plans a time-lapse's bleaching budget (suggestions
    only). Answers are given on the live view: click = yes, right-click =
    no. """

    sigEnabledToggled = QtCore.Signal(bool)
    sigCameraChanged = QtCore.Signal(str)
    sigSettingsChanged = QtCore.Signal()
    sigAskToggled = QtCore.Signal(bool)
    sigAutoAcceptToggled = QtCore.Signal(bool)
    sigUndoClicked = QtCore.Signal()
    sigNewSampleClicked = QtCore.Signal()
    sigForgetClicked = QtCore.Signal()
    sigSaveProfileClicked = QtCore.Signal()
    sigProfileChosen = QtCore.Signal(str)
    sigSaveRoisClicked = QtCore.Signal()
    sigClearRoisClicked = QtCore.Signal()
    sigAdvisorToggled = QtCore.Signal(bool)
    sigAdvisorSettingsChanged = QtCore.Signal()
    sigProposalAnswered = QtCore.Signal(int, bool)

    def __init__(self, *args, napariViewer=None, **kwargs):
        super().__init__(*args, **kwargs)

        # -- finding --------------------------------------------------------------
        self.enabledCheck = QtWidgets.QCheckBox('Propose ROIs on the live view')
        self.cameraCombo = QtWidgets.QComboBox()
        self.findCombo = QtWidgets.QComboBox()
        for mode, label, _size in FIND_MODES:
            self.findCombo.addItem(label, mode)
        self.sensitivitySlider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.sensitivitySlider.setRange(0, 100)
        self.sensitivitySlider.setValue(50)
        self.sensitivitySlider.setToolTip('Higher finds fainter objects (and more junk, which your answers '
                                          'teach it to drop).')
        self.sizeSpin = QtWidgets.QDoubleSpinBox()
        self.sizeSpin.setRange(2.0, 2000.0)
        self.sizeSpin.setDecimals(0)
        self.sizeSpin.setSuffix(' px')
        self.sizeSpin.setValue(20.0)
        self.sizeSpin.setToolTip('Typical object diameter on the camera image')
        findBox = QtWidgets.QGroupBox('Find')
        form = QtWidgets.QFormLayout(findBox)
        form.addRow(self.enabledCheck)
        form.addRow('Camera', self.cameraCombo)
        form.addRow('Find', self.findCombo)
        form.addRow('Sensitivity', self.sensitivitySlider)
        form.addRow('Object size', self.sizeSpin)

        # -- learning -------------------------------------------------------------
        self.hintLabel = QtWidgets.QLabel('On the live view: click a proposal to accept it, right-click to '
                                          'reject it. Each answer teaches the proposer what you want.')
        self.hintLabel.setWordWrap(True)
        self.hintLabel.setStyleSheet(_MUTED)
        self.learnedLabel = QtWidgets.QLabel('No answers yet')
        self.learnerLabel = QtWidgets.QLabel()
        self.learnerLabel.setStyleSheet(_MUTED)
        self.learnerLabel.setWordWrap(True)
        self.askCheck = QtWidgets.QCheckBox('Ask me about unsure proposals ("?")')
        self.askCheck.setChecked(True)
        self.autoAcceptCheck = QtWidgets.QCheckBox('Auto-accept proposals the model is sure about')
        self.autoAcceptCheck.setToolTip('Available once the model agrees with 18 of your last 20 answers; '
                                        'paused again when more than 5 of them disagree.')
        self.undoButton = QtWidgets.QPushButton('Undo answer')
        self.newSampleButton = QtWidgets.QPushButton('New sample')
        self.newSampleButton.setToolTip('Restart tracking and the agreement meter; keep the answers.')
        self.forgetButton = QtWidgets.QPushButton('Forget answers')
        self.profileCombo = QtWidgets.QComboBox()
        self.profileCombo.setToolTip('Load the answers of a saved target')
        self.saveProfileButton = QtWidgets.QPushButton('Save as…')
        learnBox = QtWidgets.QGroupBox('Learning')
        grid = QtWidgets.QGridLayout(learnBox)
        grid.addWidget(self.hintLabel, 0, 0, 1, 3)
        grid.addWidget(self.learnedLabel, 1, 0, 1, 3)
        grid.addWidget(self.learnerLabel, 2, 0, 1, 3)
        grid.addWidget(self.askCheck, 3, 0, 1, 3)
        grid.addWidget(self.autoAcceptCheck, 4, 0, 1, 3)
        grid.addWidget(self.undoButton, 5, 0)
        grid.addWidget(self.newSampleButton, 5, 1)
        grid.addWidget(self.forgetButton, 5, 2)
        grid.addWidget(QtWidgets.QLabel('Target'), 6, 0)
        grid.addWidget(self.profileCombo, 6, 1)
        grid.addWidget(self.saveProfileButton, 6, 2)

        # -- accepted ROIs --------------------------------------------------------
        self.roisLabel = QtWidgets.QLabel('No accepted ROIs')
        self.roisLabel.setWordWrap(True)
        self.saveRoisButton = QtWidgets.QPushButton('Save ROIs…')
        self.saveRoisButton.setToolTip('An ROI set file (.tif + .json) that the Smart Pipeline panel loads '
                                       'with "Load ROIs…"')
        self.clearRoisButton = QtWidgets.QPushButton('Clear')
        roisBox = QtWidgets.QGroupBox('Accepted ROIs')
        roisLayout = QtWidgets.QGridLayout(roisBox)
        roisLayout.addWidget(self.roisLabel, 0, 0, 1, 2)
        roisLayout.addWidget(self.saveRoisButton, 1, 0)
        roisLayout.addWidget(self.clearRoisButton, 1, 1)

        # -- advisor --------------------------------------------------------------
        self.advisorBox = QtWidgets.QGroupBox('Suggest how to record (suggestions only)')
        self.advisorBox.setCheckable(True)
        self.advisorBox.setChecked(False)
        self.targetSnrSpin = QtWidgets.QDoubleSpinBox()
        self.targetSnrSpin.setRange(1.0, 1000.0)
        self.targetSnrSpin.setValue(10.0)
        self.framesSpin = QtWidgets.QSpinBox()
        self.framesSpin.setRange(2, 100000)
        self.framesSpin.setValue(100)
        self.framesSpin.setToolTip('Frames of the planned time-lapse')
        self.capSpin = QtWidgets.QDoubleSpinBox()
        self.capSpin.setRange(1.0, 20.0)
        self.capSpin.setSingleStep(0.5)
        self.capSpin.setValue(2.0)
        self.capSpin.setSuffix(' x dose')
        self.capSpin.setToolTip('Most light bleaching compensation may use, as a multiple of the starting dose')
        self.gainSpin = QtWidgets.QDoubleSpinBox()
        self.gainSpin.setRange(0.001, 1000.0)
        self.gainSpin.setDecimals(3)
        self.gainSpin.setValue(1.0)
        self.gainSpin.setSuffix(' e-/ADU')
        self.gainSpin.setToolTip("The camera's conversion gain (its data sheet or a photon-transfer "
                                 'calibration). With 1 and offset 0 the SNR is relative.')
        self.offsetSpin = QtWidgets.QDoubleSpinBox()
        self.offsetSpin.setRange(0.0, 100000.0)
        self.offsetSpin.setDecimals(1)
        self.offsetSpin.setSuffix(' ADU')
        self.offsetSpin.setToolTip('What the camera reads with no light')
        self.adviceLabel = QtWidgets.QLabel('Accept a ROI to see its SNR.')
        self.adviceLabel.setWordWrap(True)
        self.adviceLabel.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        advisorForm = QtWidgets.QFormLayout(self.advisorBox)
        advisorForm.addRow('Camera gain', self.gainSpin)
        advisorForm.addRow('Camera offset', self.offsetSpin)
        advisorForm.addRow('Target SNR', self.targetSnrSpin)
        advisorForm.addRow('Time-lapse frames', self.framesSpin)
        advisorForm.addRow('Compensation cap', self.capSpin)
        advisorForm.addRow(self.adviceLabel)

        # Wrapped labels must not be squeezed below their text's height.
        for label in (self.hintLabel, self.learnedLabel, self.learnerLabel, self.roisLabel, self.adviceLabel):
            label.setWordWrap(True)
            label.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Minimum)

        self.statusLabel = QtWidgets.QLabel('Off')
        self.statusLabel.setStyleSheet(_MUTED)
        self.statusLabel.setWordWrap(True)

        layout = QtWidgets.QVBoxLayout(self)
        for box in (findBox, learnBox, roisBox, self.advisorBox):
            layout.addWidget(box)
        layout.addWidget(self.statusLabel)
        layout.addStretch(1)

        self.overlay = None
        if napariViewer is not None:
            from ._autoroi_overlay import AutoRoiOverlay

            self.overlay = AutoRoiOverlay(napariViewer, self)
            self.overlay.sigProposalAnswered.connect(self.sigProposalAnswered)

        self.enabledCheck.toggled.connect(self.sigEnabledToggled)
        self.cameraCombo.currentTextChanged.connect(self.sigCameraChanged)
        self.findCombo.currentIndexChanged.connect(self._findChanged)
        self.sensitivitySlider.valueChanged.connect(lambda _v: self.sigSettingsChanged.emit())
        self.sizeSpin.valueChanged.connect(lambda _v: self.sigSettingsChanged.emit())
        self.askCheck.toggled.connect(self.sigAskToggled)
        self.autoAcceptCheck.toggled.connect(self.sigAutoAcceptToggled)
        self.undoButton.clicked.connect(self.sigUndoClicked)
        self.newSampleButton.clicked.connect(self.sigNewSampleClicked)
        self.forgetButton.clicked.connect(self.sigForgetClicked)
        self.saveProfileButton.clicked.connect(self.sigSaveProfileClicked)
        self.profileCombo.activated.connect(lambda _i: self.sigProfileChosen.emit(self.profileCombo.currentText()))
        self.saveRoisButton.clicked.connect(self.sigSaveRoisClicked)
        self.clearRoisButton.clicked.connect(self.sigClearRoisClicked)
        self.advisorBox.toggled.connect(self.sigAdvisorToggled)
        for spin in (self.targetSnrSpin, self.framesSpin, self.capSpin, self.gainSpin, self.offsetSpin):
            spin.valueChanged.connect(lambda _v: self.sigAdvisorSettingsChanged.emit())
        self.setAutoAcceptAvailable(False)

    def _findChanged(self, _index):
        mode = self.findCombo.currentData()
        size = next(s for m, _label, s in FIND_MODES if m == mode)
        self.sizeSpin.blockSignals(True)
        self.sizeSpin.setValue(size)
        self.sizeSpin.blockSignals(False)
        self.sigSettingsChanged.emit()

    # -- what the controller reads -------------------------------------------------------

    def settings(self) -> dict:
        return {'mode': self.findCombo.currentData(), 'sensitivity': self.sensitivitySlider.value() / 100.0,
                'object_size_px': float(self.sizeSpin.value())}

    def advisorSettings(self) -> dict:
        return {'target_snr': float(self.targetSnrSpin.value()), 'frames': int(self.framesSpin.value()),
                'cap': float(self.capSpin.value()), 'gain': float(self.gainSpin.value()),
                'offset': float(self.offsetSpin.value())}

    def camera(self) -> str:
        return self.cameraCombo.currentText()

    # -- what the controller shows -------------------------------------------------------

    def setCameras(self, names):
        self.cameraCombo.blockSignals(True)
        self.cameraCombo.clear()
        self.cameraCombo.addItems(list(names))
        self.cameraCombo.blockSignals(False)

    def setProfiles(self, names, current=None):
        self.profileCombo.blockSignals(True)
        self.profileCombo.clear()
        self.profileCombo.addItems(['(new)'] + list(names))
        if current in names:
            self.profileCombo.setCurrentText(current)
        self.profileCombo.blockSignals(False)

    def setLearned(self, text, learner_text):
        self.learnedLabel.setText(text)
        self.learnerLabel.setText(learner_text)

    def setAutoAcceptAvailable(self, available):
        """Unavailable also switches auto-accept off (through the signal, so
        the session follows): it must be ticked again once available."""
        self.autoAcceptCheck.setEnabled(bool(available))
        if not available:
            self.autoAcceptCheck.setChecked(False)

    def setSettings(self, settings: dict):
        """Show a loaded target's proposer settings (no settings signal)."""
        widgets = (self.findCombo, self.sensitivitySlider, self.sizeSpin)
        for widget in widgets:
            widget.blockSignals(True)
        try:
            index = self.findCombo.findData(settings.get('mode', 'cells'))
            if index >= 0:
                self.findCombo.setCurrentIndex(index)
            self.sensitivitySlider.setValue(int(round(100 * float(settings.get('sensitivity', 0.5)))))
            self.sizeSpin.setValue(float(settings.get('object_size_px', 20.0)))
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    def setRoisSummary(self, text, has_rois):
        self.roisLabel.setText(text)
        self.saveRoisButton.setEnabled(bool(has_rois))
        self.clearRoisButton.setEnabled(bool(has_rois))

    def setAdvice(self, text):
        self.adviceLabel.setText(text)

    def setStatus(self, text):
        self.statusLabel.setText(text)

    def showProposals(self, liveLayerName, polygons, states, ids, asked):
        if self.overlay is not None:
            self.overlay.show(liveLayerName, polygons, states, ids, asked)

    def hideProposals(self):
        if self.overlay is not None:
            self.overlay.hide()

    def detachOverlay(self):
        if self.overlay is not None and hasattr(self.overlay, 'detach'):
            self.overlay.detach()

    def askForProfileName(self):
        name, ok = QtWidgets.QInputDialog.getText(self, 'Save target', 'Name of this target (e.g. "Mitotic cells")')
        return name.strip() if ok else None

    def askForRoisPath(self, defaultFolder):
        return guitools.askForFilePath(self, 'Save ROIs', defaultFolder=defaultFolder,
                                       nameFilter='ROI sets (*.tif)', isSaving=True)
