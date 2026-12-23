from qtpy import QtCore, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.model.shortcut import shortcut
from imswitch.imcontrol.view import guitools
from .basewidgets import Widget
from imswitch.imcommon.view.guitools import theme_tokens as tokens


class _ElidedLabel(QtWidgets.QLabel):
    """QLabel that keeps its full text in a tooltip and elides on resize."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._fullText = ''

    def setFullText(self, text):
        self._fullText = str(text or '')
        self.setToolTip(self._fullText)
        self._refreshElidedText()

    def clearFullText(self):
        self._fullText = ''
        self.clear()
        self.setToolTip('')

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refreshElidedText()

    def _refreshElidedText(self):
        if not self._fullText:
            super().setText('')
            return
        width = max(0, self.contentsRect().width())
        text = self.fontMetrics().elidedText(
            self._fullText, QtCore.Qt.ElideMiddle, width
        )
        super().setText(text)


#: Text colour of the status line by level, the colours the scan panels use
#: for their own error and warning lines (the style sheet has no roles).
_STATUS_COLOURS = {'error': tokens.DANGER, 'warning': tokens.WARN}


def _breakablePath(text):
    """``text`` with a break opportunity after every path separator, so a
    long path wraps inside the panel instead of widening it."""
    return text.replace('/', '/\u200b').replace('\\', '\\\u200b')


class _RecButton(guitools.BetterPushButton):
    """REC, whose click while recording is the common Stop.

    While ``stopClicked`` is set and the button is checked, a click does not
    uncheck it: it calls ``stopClicked()`` instead, and the recording ends --
    after its current timepoint, or now on a second click -- when the
    controller switches REC off. Unchecking it from code is the immediate
    stop it always was.
    """

    stopClicked = None

    def nextCheckState(self):
        if self.isChecked() and callable(self.stopClicked):
            self.stopClicked()
            return
        super().nextCheckState()


class RecordingWidget(Widget):
    """ Widget to control image or sequence recording. """

    #: Valueless first entry of the scan-source chooser. Selecting it is not a
    #: choice, and a timelapse scan is refused while it is showing.
    SCAN_SOURCE_PLACEHOLDER = 'Select scan source...'

    sigDetectorModeChanged = QtCore.Signal()
    sigDetectorSpecificChanged = QtCore.Signal()
    sigOpenRecFolderClicked = QtCore.Signal()
    sigSpecFileToggled = QtCore.Signal(bool)  # (enabled)

    sigSpecFramesPicked = QtCore.Signal()
    sigSpecTimePicked = QtCore.Signal()
    sigSpecLapsePicked = QtCore.Signal()
    sigScanOncePicked = QtCore.Signal()
    sigScanLapsePicked = QtCore.Signal()
    sigUntilStopPicked = QtCore.Signal()

    sigsaveFormatChanged = QtCore.Signal()
    sigsaveSnapFormatChanged = QtCore.Signal()
    #: (profile name) the operator picked a storage profile in the combo.
    sigStorageProfileChanged = QtCore.Signal(str)
    sigSnapSaveModeChanged = QtCore.Signal()
    sigRecSaveModeChanged = QtCore.Signal()

    sigSnapRequested = QtCore.Signal()
    sigRecToggled = QtCore.Signal(bool)  # (enabled)
    # REC clicked while recording, when the controller takes that as the
    # common Stop (setRecStopIntercepted); REC is then left checked.
    sigRecStopClicked = QtCore.Signal()
    sigScanSourceChanged = QtCore.Signal()
    sigScanSeriesSettingsEdited = QtCore.Signal()
    # A status update asked for from another thread, applied on this one.
    _sigRecordingStatusRequested = QtCore.Signal(str, str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._acquisitionControlsLocked = False
        self._acquisitionControlTooltips = {}

        # Graphical elements
        recTitle = QtWidgets.QLabel('<h2><strong>Recording settings</strong></h2>')
        recTitle.setTextFormat(QtCore.Qt.RichText)

        # Detector list
        self.detectorModeList = QtWidgets.QComboBox()
        self.detectorList = guitools.CheckableComboBox()
        self.detectorList.setItemTypeName(singular='detector', plural='detectors')
        self.detectorList.setVisible(False)
        self.singleFileMultiDetectorBox = QtWidgets.QCheckBox('Save recordings in a single file')
        self.singleFileMultiDetectorBox.setVisible(False)

        # Folder and filename fields
        self.initialDir = self._options.recording.folderFor()

        self.folderEdit = QtWidgets.QLineEdit(self.initialDir)
        self.openFolderButton = guitools.BetterPushButton('Open', icon=instrumentIcon('open-folder'))
        self.specifyfile = QtWidgets.QCheckBox('Specify file name')
        self.filenameEdit = QtWidgets.QLineEdit('Current time')
        self.scanFilenameSuffixLabel = _ElidedLabel()
        self.scanFilenameSuffixLabel.setVisible(False)
        self.scanFilenameSuffixLabel.setStyleSheet(tokens.statusStyle('warn'))

        # Snap and recording buttons
        self.snapTIFFButton = guitools.BetterPushButton('Snap', icon=instrumentIcon('camera'))
        self.snapTIFFButton.setStyleSheet("font-size:16px")
        self.snapTIFFButton.setSizePolicy(QtWidgets.QSizePolicy.Preferred,
                                          QtWidgets.QSizePolicy.Expanding)
        self.recButton = _RecButton('REC', icon=instrumentIcon('record'))
        self.recButton.setStyleSheet("font-size:16px")
        self.recButton.setProperty('recordAction', 'rec')  # midnight.qss: fill while recording
        self.recButton.setCheckable(True)
        self.recButton.setSizePolicy(QtWidgets.QSizePolicy.Preferred,
                                     QtWidgets.QSizePolicy.Expanding)

        # Number of frames and measurement timing
        modeTitle = QtWidgets.QLabel('<strong>Recording mode</strong>')
        modeTitle.setTextFormat(QtCore.Qt.RichText)

        self.specifyFrames = QtWidgets.QRadioButton('Number of frames')
        self.currentFrame = QtWidgets.QLabel('0 /')
        self.currentFrame.setAlignment((QtCore.Qt.AlignRight |
                                        QtCore.Qt.AlignVCenter))
        self.numExpositionsEdit = QtWidgets.QLineEdit('100')

        self.specifyTime = QtWidgets.QRadioButton('Time (s)')
        self.currentTime = QtWidgets.QLabel('0 / ')
        self.currentTime.setAlignment((QtCore.Qt.AlignRight |
                                       QtCore.Qt.AlignVCenter))
        self.timeToRec = QtWidgets.QLineEdit('1')
        
        self.recTimelapseBtn = QtWidgets.QRadioButton('Camera timelapse')
        self.currentTimelapseFrame = QtWidgets.QLabel('0 / ')
        self.timelapseFramesEdit = QtWidgets.QLineEdit('5')
        self.timelapseFrameTimeLabel = QtWidgets.QLabel('Interval [s]')
        self.timelapseFrameTimeEdit = QtWidgets.QLineEdit('0')
        self.lasersList = QtWidgets.QComboBox()

        self.recScanOnceBtn = QtWidgets.QRadioButton('Scan once')

        # Which scan widget a timelapse scan drives. Scan-once needs no choice:
        # it is armed and then started from a scan widget, so the operator's
        # own button press identifies the scanner. A timelapse scan is started
        # by the recording itself and therefore has to be told.
        self.scanSourceLabel = QtWidgets.QLabel('Scan source')
        self.scanSourceList = QtWidgets.QComboBox()
        _scanSourceTip = (
            'Scan widget that a timelapse scan drives. Only shown when the '
            'setup has more than one scan widget capable of driving a '
            'recording.'
        )
        self.scanSourceLabel.setToolTip(_scanSourceTip)
        self.scanSourceList.setToolTip(_scanSourceTip)

        self.recScanLapseBtn = QtWidgets.QRadioButton('Timelapse scan')
        self.currentLapse = QtWidgets.QLabel('0 / ')
        self.timeLapseEdit = QtWidgets.QLineEdit('5')
        self.freqLabel = QtWidgets.QLabel('Interval [s]')
        self.freqEdit = QtWidgets.QLineEdit('0')

        self.singleFileLapseBox = QtWidgets.QCheckBox(
            'Save all timepoints in a single file'
        )

        self.untilSTOPbtn = QtWidgets.QRadioButton('Run until STOP')

        self.saveFormatLabel = QtWidgets.QLabel('<strong>File format:</strong>')
        self.saveFormatList = QtWidgets.QComboBox()
        self.saveFormatList.addItems(['HDF5', 'TIFF', 'ZARR'])

        self.storageProfileLabel = QtWidgets.QLabel('<strong>Storage:</strong>')
        self.storageProfileList = QtWidgets.QComboBox()
        self.storageProfileList.setToolTip(
            'How the image data is compressed and chunked. Edit the list with'
            ' Preferences > Storage profiles…')

        self.saveSnapFormatLabel = QtWidgets.QLabel('<strong>Snap format:</strong>')
        self.saveSnapFormatList = QtWidgets.QComboBox()
        self.saveSnapFormatList.addItems(['HDF5', 'TIFF', 'ZARR'])

        self.snapSaveModeLabel = QtWidgets.QLabel('<strong>Snap save mode:</strong>')
        self.snapSaveModeList = QtWidgets.QComboBox()
        self.snapSaveModeList.addItems(['Save on disk',
                                        'Save to image display',
                                        'Save on disk and to image display'])

        self.recSaveModeLabel = QtWidgets.QLabel('<strong>Rec save mode:</strong>')
        self.recSaveModeList = QtWidgets.QComboBox()
        self.recSaveModeList.addItems(['Save on disk',
                                       'Save in memory for reconstruction',
                                       'Save on disk and keep in memory'])

        # Add items to GridLayout
        buttonWidget = QtWidgets.QWidget()
        buttonGrid = QtWidgets.QGridLayout()
        buttonWidget.setLayout(buttonGrid)
        buttonGrid.addWidget(self.snapTIFFButton, 0, 0)
        buttonWidget.setSizePolicy(QtWidgets.QSizePolicy.Preferred,
                                   QtWidgets.QSizePolicy.Fixed)
        buttonGrid.addWidget(self.recButton, 0, 2)

        layout = QtWidgets.QVBoxLayout()
        self.setLayout(layout)

        recGrid = QtWidgets.QGridLayout()
        gridRow = 0

        recGrid.addWidget(recTitle, gridRow, 0, 1, 3)
        gridRow += 1

        recGrid.addWidget(QtWidgets.QLabel('Detector(s) to capture'), gridRow, 0)
        recGrid.addWidget(self.detectorModeList, gridRow, 1, 1, 4)
        gridRow += 1
        recGrid.addWidget(self.detectorList, gridRow, 1, 1, 4)
        gridRow += 1
        recGrid.addWidget(self.singleFileMultiDetectorBox, gridRow, 1, 1, 4)
        gridRow += 1

        recGrid.addWidget(QtWidgets.QLabel('Folder'), gridRow, 0)
        recGrid.addWidget(self.folderEdit, gridRow, 1, 1, 3)
        recGrid.addWidget(self.openFolderButton, gridRow, 4)
        gridRow += 1

        recGrid.addWidget(self.filenameEdit, gridRow, 1, 1, 3)
        recGrid.addWidget(self.specifyfile, gridRow, 0)
        gridRow += 1
        recGrid.addWidget(self.scanFilenameSuffixLabel, gridRow, 0, 1, -1)
        gridRow += 1

        recGrid.addWidget(modeTitle, gridRow, 0)
        gridRow += 1

        recGrid.addWidget(self.specifyFrames, gridRow, 0, 1, 5)
        recGrid.addWidget(self.currentFrame, gridRow, 1)
        recGrid.addWidget(self.numExpositionsEdit, gridRow, 2)
        gridRow += 1

        recGrid.addWidget(self.specifyTime, gridRow, 0, 1, 5)
        recGrid.addWidget(self.currentTime, gridRow, 1)
        recGrid.addWidget(self.timeToRec, gridRow, 2)
        gridRow += 1
        
        recGrid.addWidget(self.recTimelapseBtn, gridRow, 0, 1, 5)
        recGrid.addWidget(self.currentTimelapseFrame, gridRow, 1)
        recGrid.addWidget(self.timelapseFramesEdit, gridRow, 2)
        recGrid.addWidget(self.timelapseFrameTimeLabel, gridRow, 3)
        recGrid.addWidget(self.timelapseFrameTimeEdit, gridRow, 4)
        recGrid.addWidget(self.lasersList, gridRow, 5)
        # Automatic illumination switching was part of the abandoned legacy
        # prototype but never had a safe implementation. Camera timelapse uses
        # the illumination state selected elsewhere in ImControl.
        self.lasersList.setVisible(False)
        gridRow += 1

        recGrid.addWidget(self.recScanOnceBtn, gridRow, 0, 1, 5)
        gridRow += 1

        recGrid.addWidget(self.recScanLapseBtn, gridRow, 0, 1, 5)
        recGrid.addWidget(self.currentLapse, gridRow, 1)
        recGrid.addWidget(self.timeLapseEdit, gridRow, 2)
        recGrid.addWidget(self.freqLabel, gridRow, 3)
        recGrid.addWidget(self.freqEdit, gridRow, 4)
        gridRow += 1
        recGrid.addWidget(self.singleFileLapseBox, gridRow, 1, 1, -1)
        gridRow += 1
        recGrid.addWidget(self.scanSourceLabel, gridRow, 0)
        recGrid.addWidget(self.scanSourceList, gridRow, 1, 1, -1)
        self.setScanSourceVisible(False)
        gridRow += 1

        recGrid.addWidget(self.untilSTOPbtn, gridRow, 0, 1, -1)
        gridRow += 1

        recGrid.addWidget(self.saveFormatLabel, gridRow, 0)
        recGrid.addWidget(self.saveFormatList, gridRow, 1, 1, -1)
        gridRow += 1

        recGrid.addWidget(self.storageProfileLabel, gridRow, 0)
        recGrid.addWidget(self.storageProfileList, gridRow, 1, 1, -1)
        gridRow += 1

        recGrid.addWidget(self.saveSnapFormatLabel, gridRow, 0)
        recGrid.addWidget(self.saveSnapFormatList, gridRow, 1, 1, -1)
        gridRow += 1

        recGrid.addWidget(self.snapSaveModeLabel, gridRow, 0)
        recGrid.addWidget(self.snapSaveModeList, gridRow, 1, 1, -1)
        gridRow += 1

        recGrid.addWidget(self.recSaveModeLabel, gridRow, 0)
        recGrid.addWidget(self.recSaveModeList, gridRow, 1, 1, -1)
        gridRow += 1

        self.recGridContainer = QtWidgets.QWidget()
        self.recGridContainer.setLayout(recGrid)

        self.scrollArea = QtWidgets.QScrollArea()
        self.scrollArea.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.scrollArea.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self.scrollArea.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self.scrollArea.setMinimumSize(0, 0)
        self.scrollArea.setWidget(self.recGridContainer)
        self.scrollArea.setWidgetResizable(True)

        self.setMinimumSize(0, 0)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Preferred,
            QtWidgets.QSizePolicy.Expanding,
        )

        # Why the last recording did not start, failed or stopped early (and
        # where a finished one went). Word-wrapped under REC; it never sets
        # the panel's width: a long path wraps at its separators.
        self.recStatusLabel = QtWidgets.QLabel()
        self.recStatusLabel.setObjectName('recStatusLabel')
        self.recStatusLabel.setWordWrap(True)
        self.recStatusLabel.setTextFormat(QtCore.Qt.PlainText)
        self.recStatusLabel.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.recStatusLabel.setSizePolicy(QtWidgets.QSizePolicy.Ignored,
                                          QtWidgets.QSizePolicy.Minimum)
        self.recStatusLabel.setVisible(False)
        self._recordingStatus = ('', '')
        self._sigRecordingStatusRequested.connect(self._applyRecordingStatus)

        layout.addWidget(self.scrollArea)
        layout.addWidget(buttonWidget)
        layout.addWidget(self.recStatusLabel)

        # Initial condition of fields and checkboxes.
        self.filenameEdit.setEnabled(False)
        self.untilSTOPbtn.setChecked(True)

        # Connect signals
        self.detectorModeList.currentIndexChanged.connect(self.sigDetectorModeChanged)
        self.scanSourceList.currentIndexChanged.connect(self.sigScanSourceChanged)
        self.detectorList.sigCheckedChanged.connect(self.sigDetectorSpecificChanged)
        self.openFolderButton.clicked.connect(self.sigOpenRecFolderClicked)
        self.specifyfile.toggled.connect(self.sigSpecFileToggled)

        self.specifyFrames.clicked.connect(self.sigSpecFramesPicked)
        self.specifyTime.clicked.connect(self.sigSpecTimePicked)
        self.recTimelapseBtn.clicked.connect(self.sigSpecLapsePicked)
        self.recScanOnceBtn.clicked.connect(self.sigScanOncePicked)
        self.recScanLapseBtn.clicked.connect(self.sigScanLapsePicked)
        self.untilSTOPbtn.clicked.connect(self.sigUntilStopPicked)

        self.saveFormatList.currentIndexChanged.connect(self.sigsaveFormatChanged)
        self.saveSnapFormatList.currentIndexChanged.connect(self.sigsaveSnapFormatChanged)
        # activated: only the operator's choice, not setStorageProfiles().
        self.storageProfileList.activated.connect(self._storageProfileActivated)
        self.snapSaveModeList.currentIndexChanged.connect(self.sigSnapSaveModeChanged)
        self.recSaveModeList.currentIndexChanged.connect(self.sigRecSaveModeChanged)

        self.snapTIFFButton.clicked.connect(self.sigSnapRequested)
        self.recButton.toggled.connect(self.sigRecToggled)

        # A mode's "n /" progress shows only while that mode is chosen: four
        # idle "0 /" read as four counters that had not started.
        for radio, counter in ((self.specifyFrames, self.currentFrame),
                               (self.specifyTime, self.currentTime),
                               (self.recTimelapseBtn, self.currentTimelapseFrame),
                               (self.recScanLapseBtn, self.currentLapse)):
            policy = counter.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            counter.setSizePolicy(policy)
            counter.setVisible(radio.isChecked())
            radio.toggled.connect(counter.setVisible)
        self.timeLapseEdit.editingFinished.connect(
            self.sigScanSeriesSettingsEdited.emit
        )
        self.freqEdit.editingFinished.connect(
            self.sigScanSeriesSettingsEdited.emit
        )
        self.singleFileLapseBox.toggled.connect(
            self.sigScanSeriesSettingsEdited.emit
        )

    def getDetectorMode(self):
        """ Returns -1 if "current detector at start" is selected, -2 if "all
        acquisition detectors" is selected, and -3 if "specific detector(s)" is
        selected. """
        return self.detectorModeList.itemData(self.detectorModeList.currentIndex())

    def getSelectedSpecificDetectors(self):
        """ Returns the names of the selected items in the "select specific
        detectors" list. """
        return self.detectorList.getCheckedItems()

    def getMultiDetectorSingleFile(self):
        return self.singleFileMultiDetectorBox.isChecked()

    def setStorageProfiles(self, choices, current):
        """Fill the Storage combo from ``choices`` (objects with ``name``,
        ``enabled`` and ``tooltip``) and show ``current``. A choice that is not
        enabled stays listed, greyed, with its reason as tooltip; if it is the
        current one it stays selected (the recording is refused at start)."""
        combo = self.storageProfileList
        combo.blockSignals(True)
        try:
            combo.clear()
            for index, choice in enumerate(choices):
                combo.addItem(choice.name, choice.name)
                combo.setItemData(index, choice.tooltip, QtCore.Qt.ToolTipRole)
                combo.model().item(index).setEnabled(bool(choice.enabled))
            index = combo.findData(current)
            combo.setCurrentIndex(index)
        finally:
            combo.blockSignals(False)
        selected = [c for c in choices if c.name == current]
        combo.setToolTip(selected[0].tooltip if selected else '')

    def getStorageProfile(self):
        """The name shown in the Storage combo ('' when it is empty)."""
        return self.storageProfileList.currentData() or ''

    def _storageProfileActivated(self, index):
        name = self.storageProfileList.itemData(index)
        if name:
            self.sigStorageProfileChanged.emit(str(name))

    def getSaveFormat(self):
        return self.saveFormatList.currentIndex() + 1

    def getSaveSnapFormat(self):
        return self.saveSnapFormatList.currentIndex() + 1

    def setSaveSnapFormat(self, formatName):
        """ Selects the snap file format by name, ignoring case ('tiff' finds
        'TIFF'). Returns False, changing nothing, for an unknown name. """
        index = self.saveSnapFormatList.findText(
            str(formatName), QtCore.Qt.MatchFixedString
        )
        if index < 0:
            return False
        self.saveSnapFormatList.setCurrentIndex(index)
        return True

    def setSaveSnapFormatEnabled(self, enabled):
        """ The snap format applies only to snaps written to a file. """
        self.saveSnapFormatList.setEnabled(bool(enabled))
        self.saveSnapFormatList.setToolTip(
            '' if enabled else 'Snaps go to the image display only: no file is written, so no format applies.')

    def getSnapSaveMode(self):
        return self.snapSaveModeList.currentIndex() + 1

    def getRecSaveMode(self):
        return self.recSaveModeList.currentIndex() + 1

    def getRecFolder(self):
        return self.folderEdit.text()

    def getCustomFilename(self):
        return self.filenameEdit.text() if self.specifyfile.isChecked() else None

    def isRecButtonChecked(self):
        return self.recButton.isChecked()

    def getNumExpositions(self):
        return int(float(self.numExpositionsEdit.text()))

    def getTimeToRec(self):
        return float(self.timeToRec.text())

    def getTimelapseTime(self):
        value = float(self.timeLapseEdit.text())
        if not value.is_integer():
            raise ValueError(
                f'Timelapse timepoints must be a whole number, not {self.timeLapseEdit.text()!r}.'
            )
        return int(value)

    def getTimelapseFreq(self):
        return float(self.freqEdit.text())

    def getTimelapseSingleFile(self):
        return self.singleFileLapseBox.isChecked()

    def getTimelapseNumFrames(self):
        return int(float(self.timelapseFramesEdit.text()))

    def getSpecTimelapseFrameTime(self):
        return float(self.timelapseFrameTimeEdit.text())

    def getSpecTimelapseLaser(self):
        return self.lasersList.currentText()

    def getScanSource(self):
        """Widget key of the chosen timelapse-scan source, or '' if none."""
        return self.scanSourceList.currentData() or ''

    def setScanSourceOptions(self, sourceKeys, current=None):
        """Populate the chooser, preserving the current pick where possible.

        Entries are labelled with the widget key, which is what titles the
        scan dock the operator picks between. The first entry is always a
        valueless placeholder: repopulating a combo box selects index zero, so
        without it a saved choice that disappeared — or a rig seen for the
        first time — would silently arm whichever scanner happens to be
        registered first, and a timelapse would then drive that hardware.
        """
        previous = current if current else self.getScanSource()
        self.scanSourceList.blockSignals(True)
        try:
            self.scanSourceList.clear()
            self.scanSourceList.addItem(self.SCAN_SOURCE_PLACEHOLDER, '')
            for key in sourceKeys:
                self.scanSourceList.addItem(key, key)
            index = self.scanSourceList.findData(previous) if previous else -1
            self.scanSourceList.setCurrentIndex(index if index >= 0 else 0)
        finally:
            self.scanSourceList.blockSignals(False)

    def setScanSourceVisible(self, visible):
        self.scanSourceLabel.setVisible(visible)
        self.scanSourceList.setVisible(visible)

    def setScanFilenameSuffix(self, suffix):
        suffix = str(suffix or '').strip('_')
        if not suffix:
            self.scanFilenameSuffixLabel.clearFullText()
            self.scanFilenameSuffixLabel.setVisible(False)
            return
        self.scanFilenameSuffixLabel.setFullText(f'Simple scan suffix: _{suffix}')
        self.scanFilenameSuffixLabel.setVisible(True)

    def setDetectorList(self, detectorModels):
        self.detectorModeList.addItem('Current detector at start', -1)

        if len(detectorModels) > 1:
            self.detectorModeList.addItem(
                'Auto (detectors that are acquiring)', -4)
            self.detectorModeList.setItemData(
                self.detectorModeList.count() - 1,
                'In a scan recording (Scan once, Scan lapse): the detectors '
                'the scan drives, not other live ones. Otherwise the '
                'detectors that are acquiring now (live view or a recording '
                'using them); with live view off, those ticked under '
                '"Acquire with"; failing that, the current detector.',
                QtCore.Qt.ToolTipRole)
            self.detectorModeList.addItem('All acquisition detectors', -2)
            self.detectorModeList.addItem('Specific detector(s)', -3)
            # Auto is the default whenever there is a choice to make.
            self.setDetectorMode(-4)

        for detectorName, detectorModel in detectorModels.items():
            self.detectorList.addItem(f'{detectorModel} ({detectorName})', detectorName)

    def updateDetectorLabel(self, detectorName, detectorModel):
        """Refresh the label without replacing the item or its selection state."""
        index = self.detectorList.findData(detectorName)
        if index >= 0:
            self.detectorList.setItemText(index, f'{detectorModel} ({detectorName})')

    def setLasersList(self, laserModels):
        for laserName, _ in laserModels.items():
            self.lasersList.addItem(f'{laserName}', laserName)

    def setSpecificDetectorListVisible(self, visible):
        """ Sets whether the "select specific detectors" list is visible. """
        self.detectorList.setVisible(visible)

    def setDetectorMode(self, detectorMode):
        """ Sets the detector capture mode. The value -1  corresponds to
        "current detector at start", the value -2 corresponds to "all
        acquisition detectors", the value -3 corresponds to "specific
        detector(s)", and the value -4 corresponds to "Auto (detectors that
        are acquiring)". """
        for i in range(self.detectorModeList.count()):
            if self.detectorModeList.itemData(i) == detectorMode:
                self.detectorModeList.setCurrentIndex(i)
                return

    def setSelectedSpecificDetectors(self, detectors):
        """ Sets the selected items in the "select specific detectors" list.
        """
        self.detectorList.setCheckedItems(detectors)

    def setMultiDetectorSingleFile(self, singleFile):
        self.singleFileMultiDetectorBox.setChecked(singleFile)

    def setMultiDetectorSingleFileVisible(self, visible):
        self.singleFileMultiDetectorBox.setVisible(visible)

    def setsaveFormat(self, saveMode):
        self.saveFormatList.setCurrentIndex(saveMode - 1)

    def setsaveFormatEnabled(self, value):
        self.saveFormatList.setEnabled(value)

    def setSaveFormatByName(self, formatName):
        """ Selects the recording file format by name, ignoring case. Returns
        False, changing nothing, for an unknown name. """
        index = self.saveFormatList.findText(
            str(formatName), QtCore.Qt.MatchFixedString
        )
        if index < 0:
            return False
        self.saveFormatList.setCurrentIndex(index)
        return True

    def isSaveFormatEditable(self):
        return self.saveFormatList.isEnabled()

    def setSnapSaveMode(self, saveMode):
        self.snapSaveModeList.setCurrentIndex(saveMode - 1)

    def setSnapSaveModeVisible(self, value):
        self.snapSaveModeLabel.setVisible(value)
        self.snapSaveModeList.setVisible(value)

    def setRecSaveMode(self, saveMode):
        self.recSaveModeList.setCurrentIndex(saveMode - 1)

    def setRecSaveModeVisible(self, value):
        self.recSaveModeLabel.setVisible(value)
        self.recSaveModeList.setVisible(value)

    def setCustomFilenameEnabled(self, enabled):
        """ Enables the ability to type a specific filename for the data to. """
        self.filenameEdit.setEnabled(enabled)
        self.filenameEdit.setText('Filename' if enabled else 'Current time')

    def setCustomFilename(self, filename):
        """ Names the next recordings ``filename``. Ticks "Specify file name"
        too: getCustomFilename() reads the name only while it is ticked. """
        self.specifyfile.setChecked(True)
        self.setCustomFilenameEnabled(True)
        self.filenameEdit.setText(filename)

    def clearCustomFilename(self):
        """ Goes back to time-based filenames. """
        self.specifyfile.setChecked(False)
        self.setCustomFilenameEnabled(False)

    def setRecFolder(self, folderPath):
        self.folderEdit.setText(folderPath)

    def checkSpecFrames(self):
        self.specifyFrames.setChecked(True)

    def checkSpecTime(self):
        self.specifyTime.setChecked(True)

    def checkSpecLapse(self):
        self.recTimelapseBtn.setChecked(True)

    def checkScanOnce(self):
        self.recScanOnceBtn.setChecked(True)

    def checkScanLapse(self):
        self.recScanLapseBtn.setChecked(True)

    def checkUntilStop(self):
        self.untilSTOPbtn.setChecked(True)

    def setFieldsEnabled(self, enabled):
        self.recGridContainer.setEnabled(enabled)

    def setAcquisitionControlsLocked(self, locked: bool, tooltip: str = ''):
        """Lock only controls that define how a recording acquisition runs.

        Folder/name/format/save-mode and Snap controls intentionally remain
        editable while a scan widget owns acquisition.
        """
        locked = bool(locked)
        controls = (
            self.recButton,
            self.detectorModeList, self.detectorList,
            self.singleFileMultiDetectorBox,
            self.specifyFrames, self.numExpositionsEdit,
            self.specifyTime, self.timeToRec,
            self.recTimelapseBtn, self.timelapseFramesEdit,
            self.timelapseFrameTimeEdit,
            self.recScanOnceBtn, self.recScanLapseBtn,
            self.timeLapseEdit, self.freqEdit,
            self.scanSourceLabel, self.scanSourceList,
            self.untilSTOPbtn,
        )
        if locked and not self._acquisitionControlsLocked:
            self._acquisitionControlTooltips = {
                control: control.toolTip() for control in controls
            }
        self._acquisitionControlsLocked = locked
        for control in controls:
            control.setEnabled(not locked)
            if locked:
                control.setToolTip(str(tooltip or ''))
            elif control in self._acquisitionControlTooltips:
                control.setToolTip(self._acquisitionControlTooltips[control])
        # Timepoint grouping is a storage choice, not an acquisition-mode
        # control. Keep it editable while a scan widget owns acquisition.
        if locked:
            self.singleFileLapseBox.setEnabled(True)
        if not locked:
            self._acquisitionControlTooltips = {}

    def setEnabledParams(self, specFrames=False, specTime=False,
                         scanLapse=False, specLapse=False):
        editable = not self._acquisitionControlsLocked
        self.numExpositionsEdit.setEnabled(editable and specFrames)
        self.timeToRec.setEnabled(editable and specTime)
        self.timeLapseEdit.setEnabled(editable and scanLapse)
        self.freqEdit.setEnabled(editable and scanLapse)
        self.scanSourceList.setEnabled(editable and scanLapse)
        self.singleFileLapseBox.setEnabled(
            self._acquisitionControlsLocked or (editable and (scanLapse or specLapse))
        )
        self.timelapseFramesEdit.setEnabled(editable and specLapse)
        self.timelapseFrameTimeEdit.setEnabled(editable and specLapse)
        self.lasersList.setEnabled(False)

    def setRecButtonChecked(self, checked):
        self.recButton.setChecked(checked)
        if not checked:
            self.setStopState('idle')

    def setRecStopIntercepted(self, intercepted):
        """Make a click on REC while recording emit ``sigRecStopClicked``
        (the common Stop) instead of switching REC off."""
        self.recButton.stopClicked = (
            self.sigRecStopClicked.emit if intercepted else None)

    def setStopState(self, state, message=''):
        """What REC says about the common Stop: ``'graceful'`` (``message``,
        e.g. "Stopping after this timepoint... (click again to stop now)") or
        ``'idle'``."""
        shown = self.__dict__.get('_recStopTooltip')
        if state == 'graceful':
            if shown is None:
                self._recStopTooltip = self.recButton.toolTip()
            self.recButton.setText(message or 'Stopping\u2026 (click again to stop now)')
            self.recButton.setToolTip(
                'The recording stops when its current timepoint is complete. '
                'Click again to stop it now.')
        elif shown is not None:
            self._recStopTooltip = None
            self.recButton.setText('REC')
            self.recButton.setToolTip(shown)

    def setRecordingStatus(self, text, level='error'):
        """Show ``text`` in the status line under REC; empty text hides it.

        ``level`` is ``'error'``, ``'warning'`` or ``'info'`` (neutral). Safe
        from any thread: the label is only touched on the widget's own.
        """
        text, level = str(text or ''), str(level or 'info')
        if QtCore.QThread.currentThread() is not self.thread():
            self._sigRecordingStatusRequested.emit(text, level)
            return
        self._applyRecordingStatus(text, level)

    def clearRecordingStatus(self):
        self.setRecordingStatus('')

    def getRecordingStatus(self):
        """(text, level) shown in the status line; ``('', '')`` when hidden."""
        return self._recordingStatus

    def _applyRecordingStatus(self, text, level):
        self._recordingStatus = (text, level) if text else ('', '')
        self.recStatusLabel.setText(_breakablePath(text))
        self.recStatusLabel.setToolTip(text)
        colour = _STATUS_COLOURS.get(level)
        self.recStatusLabel.setStyleSheet(f'color: {colour};' if colour else '')
        self.recStatusLabel.setVisible(bool(text))

    def setNumExpositions(self, numExpositions):
        self.numExpositionsEdit.setText(str(numExpositions))

    def setTimeToRec(self, secondsToRec):
        self.timeToRec.setText(str(secondsToRec))

    def setTimelapseTime(self, secondsToRec):
        self.timeLapseEdit.setText(str(secondsToRec))

    def setTimelapseFreq(self, freqSeconds):
        self.freqEdit.setText(str(freqSeconds))

    def setTimelapseSingleFile(self, singleFile):
        self.singleFileLapseBox.setChecked(singleFile)

    def setCameraTimelapseNumFrames(self, numFrames):
        self.timelapseFramesEdit.setText(str(numFrames))

    def setCameraTimelapseInterval(self, intervalSeconds):
        self.timelapseFrameTimeEdit.setText(str(intervalSeconds))

    def updateRecFrameNum(self, recFrameNum):
        self.currentFrame.setText(str(recFrameNum) + ' /')

    def updateRecTime(self, recTime):
        self.currentTime.setText(str(recTime) + ' /')

    def updateRecLapseNum(self, lapseNum):
        self.currentLapse.setText(str(lapseNum) + ' /')

    def updateCameraLapseNum(self, lapseNum):
        self.currentTimelapseFrame.setText(str(lapseNum) + ' /')

    @shortcut(actionId="recording.toggleRecord", defaultKey="Ctrl+R",
              displayName="Record", initiallyBound=True)
    def toggleRecButton(self):
        if self.recButton.isEnabled():
            if self.recButton.isChecked() and callable(self.recButton.stopClicked):
                self.recButton.stopClicked()
                return
            self.recButton.toggle()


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
