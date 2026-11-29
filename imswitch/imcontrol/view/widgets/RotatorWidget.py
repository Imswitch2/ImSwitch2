import math

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcontrol.model.managers.rotators.RotatorManager import RotatorCapabilities
from imswitch.imcontrol.view import guitools
from .basewidgets import Widget


class PositionFlowLayout(QtWidgets.QLayout):
    """Wrap preset buttons into equally sized, full-width rows."""

    def __init__(self, parent):
        super().__init__(parent)
        self.items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(4)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, index):
        return self.items[index] if 0 <= index < len(self.items) else None

    def takeAt(self, index):
        return self.items.pop(index) if 0 <= index < len(self.items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QtCore.QRect(0, 0, width, 0), False)

    def minimumSize(self):
        size = QtCore.QSize(0, 0)
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        return size

    def sizeHint(self):
        return self.minimumSize()

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _arrange(self, rect, apply):
        # A row must fit its widest label at equal button widths. Distribute
        # the remaining pixels too, so there is no unused space on the right.
        width = max(0, rect.width())
        spacing = self.spacing()
        rows = []
        row = []
        widest = 0
        for item in self.items:
            size = item.sizeHint().expandedTo(item.minimumSize())
            candidate = max(widest, size.width())
            if row and candidate * (len(row) + 1) + spacing * len(row) > width:
                rows.append(row)
                row, widest = [], 0
            row.append((item, size))
            widest = max(widest, size.width())
        if row:
            rows.append(row)

        y = rect.y()
        for row in rows:
            height = max(size.height() for _, size in row)
            available = max(0, width - spacing * (len(row) - 1))
            button_width, remainder = divmod(available, len(row))
            x = rect.x()
            for index, (item, _) in enumerate(row):
                w = button_width + (index < remainder)
                if apply:
                    item.setGeometry(QtCore.QRect(x, y, w, height))
                x += w + spacing
            y += height + spacing
        return y - rect.y() - spacing if rows else 0


class RotatorControlRow(QtWidgets.QWidget):
    """One device, with independent controls and explicitly supported operations."""

    def __init__(self, name, capabilities, panel):
        super().__init__(panel)
        self.capabilities = capabilities
        self.controls = {}
        self._usable = True
        self._moving = False
        self._fullView = False
        self._physical = False
        self._positions = {}
        self._buttons = {}
        self._selected = None
        self._reached = None
        self._name = name
        self._panel = panel
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = QtWidgets.QHBoxLayout()
        label = self._add('Label', QtWidgets.QLabel(name), header)
        label.setTextFormat(QtCore.Qt.PlainText)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        header.addStretch(1)
        self._add('Position', QtWidgets.QLabel('—°'), header)
        self.menuButton = QtWidgets.QToolButton(self)
        self.menuButton.setText('…')
        self.menuButton.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.menu = QtWidgets.QMenu(self.menuButton)
        self.menuButton.setMenu(self.menu)
        self.menu.aboutToShow.connect(self._populateMenu)
        header.addWidget(self.menuButton)
        layout.addLayout(header)
        self.positionPanel = QtWidgets.QWidget(self)
        self.positionLayout = PositionFlowLayout(self.positionPanel)
        layout.addWidget(self.positionPanel)
        self.positionPanel.hide()

        self.manualPanel = QtWidgets.QWidget(self)
        manualLayout = QtWidgets.QVBoxLayout(self.manualPanel)
        manualLayout.setContentsMargins(0, 0, 0, 0)
        manual = QtWidgets.QHBoxLayout()
        self._add('BackButton', guitools.BetterPushButton('−'), manual)
        self._add('ForwButton', guitools.BetterPushButton('+'), manual)
        manual.addWidget(QtWidgets.QLabel('Step'))
        self._angle('RelStepEdit', manual, nonnegative=True)
        manual.addWidget(QtWidgets.QLabel('°'))
        manual.addWidget(QtWidgets.QLabel('Abs.'))
        self._angle('AbsPosEdit', manual)
        manual.addWidget(QtWidgets.QLabel('°'))
        self._add('AbsButton', guitools.BetterPushButton('Move'), manual)
        manualLayout.addLayout(manual)
        self.controls['BackButton'].clicked.connect(lambda: panel.sigMoveRelClicked.emit(name, -1))
        self.controls['ForwButton'].clicked.connect(lambda: panel.sigMoveRelClicked.emit(name, 1))
        self.controls['AbsButton'].clicked.connect(lambda: panel.sigMoveAbsClicked.emit(name))

        if capabilities.setSpeed or capabilities.setZero or capabilities.continuousRotation:
            advanced = QtWidgets.QHBoxLayout()
            if capabilities.setSpeed:
                advanced.addWidget(QtWidgets.QLabel('Speed'))
                speed = self._add('SpeedEdit', QtWidgets.QLineEdit('100'), advanced)
                validator = QtGui.QIntValidator(0, 2147483647, speed)
                validator.setLocale(self._numberLocale())
                speed.setValidator(validator)
                speed.setMaximumWidth(85)
                advanced.addWidget(QtWidgets.QLabel('mrpm'))
                self._add('SetSpeedButton', guitools.BetterPushButton('Set'), advanced)
                self.controls['SetSpeedButton'].clicked.connect(lambda: panel.sigSetSpeedClicked.emit(name))
            if capabilities.setZero:
                self._add('SetZeroButton', guitools.BetterPushButton('Zero'), advanced)
                self.controls['SetZeroButton'].clicked.connect(lambda: panel.sigSetZeroClicked.emit(name))
            if capabilities.continuousRotation:
                self._add('StartMoveButton', guitools.BetterPushButton('Start'), advanced)
                self._add('StopMoveButton', guitools.BetterPushButton('Stop'), advanced)
                self.controls['StartMoveButton'].clicked.connect(lambda: panel.sigStartContMovClicked.emit(name))
                self.controls['StopMoveButton'].clicked.connect(lambda: panel.sigStopContMovClicked.emit(name))
            advanced.addStretch(1)
            manualLayout.addLayout(advanced)
        layout.addWidget(self.manualPanel)

        for key in ('RelStepEdit', 'AbsPosEdit', 'SpeedEdit'):
            if key in self.controls:
                self.controls[key].textChanged.connect(self.refreshEnabled)
        self.refreshEnabled()
        self._refreshView()

    def setFullView(self, full):
        self._fullView = bool(full)
        self._refreshView()

    def _refreshView(self):
        # Unconfigured devices remain fully usable. During continuous motion,
        # never hide Stop even if a configured device is in Focused View.
        show_manual = self._fullView or not self._positions or self._moving
        show_edit = self._fullView or not self._positions
        self.manualPanel.setVisible(show_manual)
        self.menuButton.setVisible(show_edit)
        self.positionPanel.setVisible(bool(self._positions))
        for button in self._buttons.values():
            button.setContextMenuPolicy(QtCore.Qt.CustomContextMenu if show_edit
                                        else QtCore.Qt.NoContextMenu)

    def setNamedPositions(self, positions):
        self._positions = dict(positions)
        if self._selected not in self._positions:
            self._selected = None
        self._reached = None
        while self.positionLayout.count():
            item = self.positionLayout.takeAt(0)
            item.widget().hide()
            item.widget().deleteLater()
        self._buttons.clear()
        for key, pos in self._positions.items():
            button = QtWidgets.QPushButton(pos.label, self.positionPanel)
            button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            button.setMinimumHeight(32)
            button.clicked.connect(lambda checked=False, key=key: self._choose(key))
            button.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
            button.customContextMenuRequested.connect(lambda point, key=key: self._positionMenu(key))
            self.positionLayout.addWidget(button)
            self._buttons[key] = button
        self._refreshView()
        self._refreshPositions()

    def _choose(self, key):
        self._selected = key
        self._refreshPositions()
        self._panel.sigNamedPositionClicked.emit(self._name, key)

    def setReachedPosition(self, key, *, physical):
        self._reached = key if physical else None
        self._physical = physical
        self._refreshPositions()

    def _refreshPositions(self):
        for key, button in self._buttons.items():
            selected, reached = key == self._selected, key == self._reached
            style = 'font-weight: bold; border: 2px solid #4488cc;' if selected else ''
            if reached:
                style += 'background-color: #397447; color: white;'
            button.setStyleSheet(style)
            pos = self._positions[key]
            button.setToolTip(f'{pos.angleDeg:g}°' + (' — selected' if selected else '')
                              + (' — reached' if reached else ''))
            button.setEnabled(self._usable and self._physical and not self._moving)

    def _positionMenu(self, key):
        if not self._fullView:
            return
        # Selecting for calibration management must not move hardware.
        self._selected = key
        self._refreshPositions()
        self._populateMenu()
        self.menu.exec_(QtGui.QCursor.pos())

    def _populateMenu(self):
        self.menu.clear()
        key = self._selected
        label = self._positions[key].label if key in self._positions else 'selected position'
        for command, title, enabled in (
                ('save', 'Save current as new position…', self._physical),
                ('update', f'Update {label}…', key is not None and self._physical),
                ('rename', f'Rename {label}…', key is not None),
                ('delete', f'Delete {label}…', key is not None)):
            action = self.menu.addAction(title)
            action.setEnabled(enabled and not self._moving)
            action.triggered.connect(lambda checked=False, cmd=command, key=key:
                                     self._panel.sigNamedPositionEdit.emit(self._name, cmd, key or ''))

    def _add(self, key, widget, layout):
        self.controls[key] = widget
        layout.addWidget(widget)
        return widget

    @staticmethod
    def _numberLocale():
        locale = QtCore.QLocale.c()
        locale.setNumberOptions(QtCore.QLocale.RejectGroupSeparator)
        return locale

    def _angle(self, key, layout, *, nonnegative=False):
        edit = self._add(key, QtWidgets.QLineEdit('0'), layout)
        validator = QtGui.QDoubleValidator(edit)
        validator.setLocale(self._numberLocale())
        if nonnegative:
            validator.setBottom(0)
        edit.setValidator(validator)
        edit.setMaximumWidth(95)
        return edit

    def refreshEnabled(self, *_):
        for key, control in self.controls.items():
            if key in ('Label', 'Position'):
                control.setEnabled(self._usable)
            elif key == 'StopMoveButton':
                control.setEnabled(self._usable)
            else:
                control.setEnabled(self._usable and not self._moving)
        for button, entry in (('BackButton', 'RelStepEdit'), ('ForwButton', 'RelStepEdit'),
                              ('AbsButton', 'AbsPosEdit'), ('SetSpeedButton', 'SpeedEdit')):
            if button in self.controls:
                self.controls[button].setEnabled(
                    self._usable and not self._moving and self.controls[entry].hasAcceptableInput())

        self._refreshPositions()

    def setUsable(self, usable, reason):
        self._usable = bool(usable)
        for key in ('Label', 'Position'):
            self.controls[key].setToolTip('' if usable else reason)
        self.refreshEnabled()

    def updatePosition(self, position, *, verified=True, simulated=False, moving=False):
        self._moving = moving
        self._refreshView()
        label = 'Moving' if moving else ('—°' if position is None else f'{position:.2f}°')
        if simulated:
            label += ' (MOCK)'
        elif position is not None and not verified and not moving:
            label += ' (cached)'
        self.controls['Position'].setText(label)
        self.refreshEnabled()


class RotatorWidget(Widget):
    """Capability-driven controls for the configured rotation mounts."""

    sigNamedPositionClicked = QtCore.Signal(str, str)
    sigNamedPositionEdit = QtCore.Signal(str, str, str)
    sigMoveRelClicked = QtCore.Signal(str, int)
    sigMoveAbsClicked = QtCore.Signal(str)
    sigSetZeroClicked = QtCore.Signal(str)
    sigSetSpeedClicked = QtCore.Signal(str)
    sigStartContMovClicked = QtCore.Signal(str)
    sigStopContMovClicked = QtCore.Signal(str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.rows = {}
        # Compatibility for code inspecting individual controls. Operational
        # lookup uses the exact device name, not suffixes in this flat mapping.
        self.pars = {}
        self._rowsLayout = QtWidgets.QVBoxLayout(self)
        self._fullView = False
        header = QtWidgets.QHBoxLayout()
        header.addStretch(1)
        self.viewButton = QtWidgets.QPushButton('Full View', self)
        self.viewButton.setToolTip('Switch between named-position controls and full manual/calibration controls.')
        self.viewButton.clicked.connect(lambda: self.setFullView(not self._fullView))
        header.addWidget(self.viewButton)
        self._rowsLayout.addLayout(header)
        self._rowsLayout.addStretch(1)

    def setFullView(self, full):
        self._fullView = bool(full)
        # Button text describes the destination view, not the current view.
        self.viewButton.setText('Focused View' if self._fullView else 'Full View')
        for row in self.rows.values():
            row.setFullView(self._fullView)

    def addRotator(self, name, capabilities=None):
        row = RotatorControlRow(name, capabilities or RotatorCapabilities(), self)
        row.setFullView(self._fullView)
        self.rows[name] = row
        self.pars.update({key + name: control for key, control in row.controls.items()})
        self._rowsLayout.insertWidget(self._rowsLayout.count() - 1, row)

    def setNamedPositions(self, name, positions):
        self.rows[name].setNamedPositions(positions)

    def setReachedPosition(self, name, key, *, physical):
        self.rows[name].setReachedPosition(key, physical=physical)

    def setRotatorUsable(self, name, usable, reason=''):
        self.rows[name].setUsable(usable, reason)

    def _entry(self, name, key):
        return self.rows[name].controls[key]

    def _number(self, name, key, convert):
        entry = self._entry(name, key)
        if not entry.hasAcceptableInput():
            raise ValueError(f'Invalid {key} for rotator {name}')
        value = convert(entry.text())
        if not math.isfinite(value):
            raise ValueError(f'Non-finite {key} for rotator {name}')
        return value

    def _setNumber(self, name, key, value, convert):
        entry = self._entry(name, key)
        text = str(value)
        state, _, _ = entry.validator().validate(text, len(text))
        if state != QtGui.QValidator.Acceptable or not math.isfinite(convert(text)):
            raise ValueError(f'Invalid {key} for rotator {name}: {value}')
        entry.setText(text)

    def getRelStepSize(self, name):
        return self._number(name, 'RelStepEdit', float)

    def setRelStepSize(self, name, stepSize):
        self._setNumber(name, 'RelStepEdit', stepSize, float)

    def getAbsPos(self, name):
        return self._number(name, 'AbsPosEdit', float)

    def getSpeed(self, name):
        return self._number(name, 'SpeedEdit', int)

    def setSpeed(self, name, speed):
        self._setNumber(name, 'SpeedEdit', speed, int)

    def setAbsPos(self, name, absPos):
        self._setNumber(name, 'AbsPosEdit', absPos, float)

    def updatePosition(self, name, position, **kwargs):
        self.rows[name].updatePosition(position, **kwargs)


# Copyright (C) 2020-2022 ImSwitch developers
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
