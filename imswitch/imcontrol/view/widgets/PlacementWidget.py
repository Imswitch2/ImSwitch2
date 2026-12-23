"""The Detector placement window (Transforms → Detector placement…): view only.

Shows what ``PlacementController`` hands it -- which detector is the
reference, the scanner axes, and for every detector the calibration that
connects it to the reference with the placement that results -- and reports
Save and Reload. It decides nothing and never talks to the placement service.
"""
from __future__ import annotations

from qtpy import QtCore, QtWidgets

from .basewidgets import Widget
from imswitch.imcommon.view.guitools import theme_tokens as tokens

_NONE = '(none)'

_COL_DETECTOR, _COL_CALIBRATION, _COL_STATUS, _COL_CONVERSION, _COL_NOTES = range(5)


class PlacementWidget(Widget):
    """Which calibration places each detector in the sample."""

    #: ``{"reference": str, "scannerAxes": [str, ...], "calibrations": {detector: id}}``
    sigSaveRequested = QtCore.Signal(dict)
    sigReloadRequested = QtCore.Signal()
    #: The window is about to be shown: the controller fills it afresh.
    sigRefreshRequested = QtCore.Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setWindowTitle('Detector placement')
        self.resize(900, 420)
        self._calibrationIds = []

        self.referenceCombo = QtWidgets.QComboBox()
        self.referenceCombo.setToolTip(
            'The detector whose own frame is the sample frame. Every other'
            ' detector is placed relative to it.')
        self.axisRowEdit = QtWidgets.QLineEdit()
        self.axisRowEdit.setPlaceholderText('automatic')
        self.axisColEdit = QtWidgets.QLineEdit()
        self.axisColEdit.setPlaceholderText('automatic')
        self.axisRowEdit.setToolTip('Scan device of the scanner frame\'s rows; empty = automatic.')
        self.axisColEdit.setToolTip('Scan device of the scanner frame\'s columns; empty = automatic.')

        form = QtWidgets.QHBoxLayout()
        form.addWidget(QtWidgets.QLabel('Reference detector:'))
        form.addWidget(self.referenceCombo)
        form.addSpacing(16)
        form.addWidget(QtWidgets.QLabel('Scanner axes (row, column):'))
        form.addWidget(self.axisRowEdit)
        form.addWidget(self.axisColEdit)
        form.addStretch(1)

        self.table = QtWidgets.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ['Detector', 'Calibration', 'Status', 'Conversion', 'Notes / problem'])
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        self.table.setColumnWidth(_COL_DETECTOR, 150)
        self.table.setColumnWidth(_COL_CALIBRATION, 220)
        self.table.setColumnWidth(_COL_STATUS, 190)
        self.table.setColumnWidth(_COL_CONVERSION, 90)

        self.saveButton = QtWidgets.QPushButton('Save')
        self.saveButton.setToolTip('Write the choices for this setup and use them now.')
        self.reloadButton = QtWidgets.QPushButton('Reload')
        self.reloadButton.setToolTip('Read the saved choices and the calibration records again.')
        self.closeButton = QtWidgets.QPushButton('Close')
        self.saveButton.clicked.connect(self._save)
        self.reloadButton.clicked.connect(self.sigReloadRequested)
        self.closeButton.clicked.connect(self.hide)

        self.statusLabel = QtWidgets.QLabel('')
        self.statusLabel.setWordWrap(True)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(self.statusLabel, 1)
        buttons.addWidget(self.saveButton)
        buttons.addWidget(self.reloadButton)
        buttons.addWidget(self.closeButton)

        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)

    # -- setters ---------------------------------------------------------------

    def setDetectors(self, names, reference=''):
        """Offer ``names`` as the reference (and select ``reference``)."""
        self.referenceCombo.clear()
        self.referenceCombo.addItem(_NONE, '')
        for name in names:
            self.referenceCombo.addItem(str(name), str(name))
        self._selectData(self.referenceCombo, reference)

    def setScannerAxes(self, axes):
        axes = list(axes or [])
        self.axisRowEdit.setText(axes[0] if len(axes) > 0 else '')
        self.axisColEdit.setText(axes[1] if len(axes) > 1 else '')

    def setCalibrationIds(self, ids):
        """The calibration records the combos offer."""
        self._calibrationIds = [str(i) for i in ids]

    def setRows(self, rows):
        """One row per detector: dicts with ``detector``, ``calibration`` (id
        or ''), ``status``, ``conversion``, ``notes``, ``locked`` (no
        calibration for this row)."""
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            item = QtWidgets.QTableWidgetItem(row['detector'])
            item.setFlags(QtCore.Qt.ItemIsEnabled)
            self.table.setItem(index, _COL_DETECTOR, item)
            combo = QtWidgets.QComboBox()
            combo.addItem(_NONE, '')
            for record in self._calibrationIds:
                combo.addItem(record, record)
            chosen = row.get('calibration', '')
            if chosen and chosen not in self._calibrationIds:
                combo.addItem(f'{chosen} (no such record)', chosen)
            self._selectData(combo, chosen)
            combo.setEnabled(not row.get('locked', False))
            self.table.setCellWidget(index, _COL_CALIBRATION, combo)
        self.updateRows(rows)

    def updateRows(self, rows):
        """Refresh the Status, Conversion and Notes cells only; a choice the
        user has made in a combo and not saved yet stays."""
        for index, row in enumerate(rows):
            if index >= self.table.rowCount():
                break
            for column, key in ((_COL_STATUS, 'status'), (_COL_CONVERSION, 'conversion'),
                                (_COL_NOTES, 'notes')):
                text = row.get(key, '')
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(QtCore.Qt.ItemIsEnabled)
                item.setToolTip(text)
                self.table.setItem(index, column, item)

    def setStatus(self, text, error=False):
        self.statusLabel.setText(text)
        self.statusLabel.setStyleSheet(tokens.statusStyle('error' if error else None))

    def setEditable(self, editable):
        """Greyed out when there is no placement service."""
        for widget in (self.referenceCombo, self.axisRowEdit, self.axisColEdit, self.saveButton,
                       self.reloadButton):
            widget.setEnabled(bool(editable))

    # -- what the user chose ---------------------------------------------------

    def values(self):
        calibrations = {}
        for index in range(self.table.rowCount()):
            combo = self.table.cellWidget(index, _COL_CALIBRATION)
            chosen = combo.currentData() if combo is not None else ''
            if chosen:
                calibrations[self.table.item(index, _COL_DETECTOR).text()] = chosen
        return {'reference': self.referenceCombo.currentData() or '',
                'scannerAxes': [self.axisRowEdit.text().strip(), self.axisColEdit.text().strip()],
                'calibrations': calibrations}

    def _save(self):
        self.sigSaveRequested.emit(self.values())

    @staticmethod
    def _selectData(combo, data):
        for index in range(combo.count()):
            if combo.itemData(index) == (data or ''):
                combo.setCurrentIndex(index)
                return
        combo.setCurrentIndex(0)
