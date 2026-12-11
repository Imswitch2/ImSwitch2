"""Dialog for a stage tilt calibration from manually focused positions.

Passive: it shows the recorded points, the fit and its picture, and emits
signals; the Tiling controller reads the positions and owns the points. It
is shown non-modally so the stage and focus can be moved from their own
panels between two points.
"""

from qtpy import QtCore, QtGui, QtWidgets


class ManualTiltDialog(QtWidgets.QDialog):
    sigAddPoint = QtCore.Signal()
    sigRemovePoint = QtCore.Signal(int)    # row
    sigClearPoints = QtCore.Signal()
    sigSave = QtCore.Signal()

    def __init__(self, zActuators, defaultZActuator='', xyPositioner='', parent=None):
        super().__init__(parent)
        self.setWindowTitle('Stage tilt from manual points')
        self.resize(1020, 760)
        self.setMinimumSize(640, 520)
        layout = QtWidgets.QVBoxLayout(self)

        intro = QtWidgets.QLabel(
            'Move to a place on the sample, focus by hand, then click '
            '<b>Add current position</b>. Record about five places that enclose '
            'the area you will tile (its corners and its centre): outside them '
            'tiling asks before extrapolating. Nothing moves from this dialog.')
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QtWidgets.QHBoxLayout()
        form.addWidget(QtWidgets.QLabel('Name:'))
        self.nameEdit = QtWidgets.QLineEdit()
        self.nameEdit.setMaxLength(160)
        self.nameEdit.setPlaceholderText('Optional calibration name')
        form.addWidget(self.nameEdit, 1)
        form.addWidget(QtWidgets.QLabel('Z actuator:'))
        self.zActuatorCombo = QtWidgets.QComboBox()
        self.zActuatorCombo.addItems(list(zActuators))
        if defaultZActuator in zActuators:
            self.zActuatorCombo.setCurrentText(defaultZActuator)
        self.zActuatorCombo.setToolTip(
            'The Z positioner whose position is recorded, and which tiling will\n'
            'move when this calibration is applied. Fixed once a point is recorded.')
        form.addWidget(self.zActuatorCombo)
        self.xyLabel = QtWidgets.QLabel(f'XY: {xyPositioner}' if xyPositioner else '')
        form.addWidget(self.xyLabel)
        layout.addLayout(form)

        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            ['X (µm)', 'Y (µm)', 'Z (µm)', 'Z − plane (µm)'])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.setMaximumHeight(190)
        layout.addWidget(self.table)

        buttons = QtWidgets.QHBoxLayout()
        self.addButton = QtWidgets.QPushButton('Add current position')
        self.removeButton = QtWidgets.QPushButton('Remove selected')
        self.clearButton = QtWidgets.QPushButton('Clear')
        for button in (self.addButton, self.removeButton, self.clearButton):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.statusLabel = QtWidgets.QLabel('')
        self.statusLabel.setWordWrap(True)
        self.statusLabel.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(self.statusLabel)

        self.plot = QtWidgets.QLabel()
        self.plot.setAlignment(QtCore.Qt.AlignCenter)
        self.plot.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Ignored)
        self.plot.setMinimumHeight(200)
        self._pixmap = QtGui.QPixmap()
        layout.addWidget(self.plot, 1)

        bottom = QtWidgets.QHBoxLayout()
        self.savedLabel = QtWidgets.QLabel('')
        self.savedLabel.setWordWrap(True)
        self.savedLabel.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        bottom.addWidget(self.savedLabel, 1)
        self.saveButton = QtWidgets.QPushButton('Save calibration')
        self.saveButton.setAutoDefault(False)
        self.saveButton.setEnabled(False)
        closeButton = QtWidgets.QPushButton('Close')
        closeButton.setAutoDefault(False)
        bottom.addWidget(self.saveButton)
        bottom.addWidget(closeButton)
        layout.addLayout(bottom)

        self.addButton.clicked.connect(lambda *_: self.sigAddPoint.emit())
        self.removeButton.clicked.connect(self._removeSelected)
        self.clearButton.clicked.connect(lambda *_: self.sigClearPoints.emit())
        self.saveButton.clicked.connect(lambda *_: self.sigSave.emit())
        closeButton.clicked.connect(self.close)
        self.table.itemSelectionChanged.connect(self._updateButtons)
        self._updateButtons()

    def getName(self) -> str:
        return self.nameEdit.text().strip()

    def getZActuator(self) -> str:
        return self.zActuatorCombo.currentText()

    def setPoints(self, points, residuals=(), outliers=()) -> None:
        """``points``: objects with x_um, y_um, z_um; ``residuals`` per point
        (empty without a plane); ``outliers``: 1-based numbers the fit left out."""
        residuals = list(residuals)
        self.table.setRowCount(len(points))
        for row, point in enumerate(points):
            residual = f'{residuals[row]:+.3f}' if row < len(residuals) else '—'
            if (row + 1) in outliers:
                residual += '  (left out)'
            for column, text in enumerate((f'{point.x_um:.2f}', f'{point.y_um:.2f}',
                                           f'{point.z_um:.3f}', residual)):
                item = QtWidgets.QTableWidgetItem(text)
                item.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
                self.table.setItem(row, column, item)
        # Z values of two actuators do not share a frame.
        self.zActuatorCombo.setEnabled(not points)
        self._updateButtons()

    def setStatus(self, text: str, canSave: bool) -> None:
        self.statusLabel.setText(text)
        self.saveButton.setEnabled(bool(canSave))

    def setSavedMessage(self, text: str) -> None:
        self.savedLabel.setText(text)

    def setPlotPng(self, data) -> None:
        self._pixmap = QtGui.QPixmap()
        if data:
            self._pixmap.loadFromData(bytes(data), 'PNG')
        if self._pixmap.isNull():
            self.plot.setText('' if data is None else 'No picture available.')
        self._resizePlot()

    def _removeSelected(self, *_):
        rows = self.table.selectionModel().selectedRows()
        if rows:
            self.sigRemovePoint.emit(rows[0].row())

    def _updateButtons(self):
        has_rows = self.table.rowCount() > 0
        self.removeButton.setEnabled(bool(self.table.selectionModel().selectedRows()))
        self.clearButton.setEnabled(has_rows)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resizePlot()

    def _resizePlot(self):
        if not self._pixmap.isNull():
            self.plot.setPixmap(self._pixmap.scaled(
                max(1, self.plot.width()), max(1, self.plot.height()),
                QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation))
